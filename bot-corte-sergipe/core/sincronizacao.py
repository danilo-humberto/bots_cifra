"""Sincronização Automática com Fontes Externas (Google Sheets, Banco Corporativo e Pasta Monitorada — Fase 11).

Permite agendar ou disparar manualmente a atualização dos bancos locais DuckDB
(`producao_corte.duckdb` e `producao_fte_recadastro.duckdb`) mantendo:
- Persistência atômica de configurações e histórico em `sync_config.json`.
- Idempotência por hash SHA-256 (evita reimportar planilhas/consultas inalteradas).
- Blindagem de leitura em bancos corporativos (apenas `SELECT`/`WITH` único, conexão read-only).
- Execução via CLI (`python sincronizacao.py --executar-todas`) para Task Scheduler / cron.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import duckdb
import requests
import sqlglot
from sqlglot import exp

from dominio.cadastro.banco import (
    BANCO_CADASTRO_PADRAO_PATH,
    adicionar_ou_atualizar_ciclo_cadastro,
)
from dominio.corte.banco import (
    BANCO_PADRAO_PATH,
    adicionar_ou_atualizar_ciclo_fechamento,
    atualizar_equipes_banco,
)
from dominio.fte.banco import (
    BANCO_FTE_PADRAO_PATH,
    carregar_arquivos_fte,
)
from core.contratos import (
    CONTRATO_CADASTRO,
    CONTRATO_CORTE,
    CONTRATO_FTE,
    CONTRATOS_VALIDOS,
)

from core.config import RAIZ_PROJETO
SYNC_CONFIG_PADRAO_PATH: Path = RAIZ_PROJETO / "sync_config.json"

TIPOS_FONTE_SYNC: tuple[str, ...] = (
    "google_sheets",
    "banco_corporativo",
    "pasta_monitorada",
)
ALVOS_CORTE_VALIDOS: tuple[str, ...] = ("fechamento", "equipes")
TIPOS_BANCO_CORP_VALIDOS: tuple[str, ...] = ("sqlite", "duckdb", "postgres")

_SHEETS_ID_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]+)")
_COMANDOS_PROIBIDOS_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|ATTACH|DETACH|COPY|PRAGMA|CALL|EXEC|GRANT|REVOKE|VACUUM)\b",
    re.IGNORECASE,
)


def _agora_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _config_padrao_sync() -> dict[str, Any]:
    return {
        "versao": 1,
        "fontes": [],
        "historico": [],
    }


def _escrever_json_atomico(destino: Path, dados: dict[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=destino.parent, prefix=".sync_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            json.dump(dados, arq, ensure_ascii=False, indent=2)
        os.replace(tmp_path, destino)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def carregar_sync_config(caminho: Path | str | None = None) -> dict[str, Any]:
    """Lê `sync_config.json` do disco com fallback seguro."""
    destino = Path(caminho) if caminho is not None else SYNC_CONFIG_PADRAO_PATH
    if not destino.exists():
        return _config_padrao_sync()
    try:
        dados = json.loads(destino.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _config_padrao_sync()
    if not isinstance(dados, dict):
        return _config_padrao_sync()

    fontes = dados.get("fontes")
    historico = dados.get("historico")
    return {
        "versao": 1,
        "fontes": [f for f in fontes if isinstance(f, dict)] if isinstance(fontes, list) else [],
        "historico": [h for h in historico if isinstance(h, dict)] if isinstance(historico, list) else [],
    }


def salvar_sync_config(
    cfg: dict[str, Any],
    caminho: Path | str | None = None,
) -> dict[str, Any]:
    """Salva `sync_config.json` de forma atômica limitando o histórico a 100 execuções."""
    destino = Path(caminho) if caminho is not None else SYNC_CONFIG_PADRAO_PATH
    copia = deepcopy(cfg)
    copia["historico"] = list(copia.get("historico") or [])[:100]
    _escrever_json_atomico(destino, copia)
    return copia


# -----------------------------------------------------------------------------
# Normalização de URLs Google Sheets & Validação SQL Corporativa
# -----------------------------------------------------------------------------
def normalizar_url_google_sheets(url: str, formato: str = "xlsx") -> str:
    """Converte URLs compartilhadas do Google Sheets para link direto de exportação XLSX/CSV."""
    bruto = str(url or "").strip()
    if not bruto:
        raise ValueError("Informe a URL da planilha.")
    parsed = urlparse(bruto)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Apenas URLs HTTP/HTTPS são permitidas para sincronização.")

    fmt = str(formato or "xlsx").strip().lower()
    if fmt not in {"xlsx", "csv"}:
        raise ValueError("Formato de exportação deve ser 'xlsx' ou 'csv'.")

    match = _SHEETS_ID_RE.search(parsed.path)
    if "docs.google.com" in parsed.netloc.lower() and match:
        sheet_id = match.group(1)
        if "/export" in parsed.path:
            return bruto
        qs = parse_qs(parsed.query)
        gid = (qs.get("gid") or [""])[0]
        if not gid and parsed.fragment:
            frag_qs = parse_qs(parsed.fragment)
            gid = (frag_qs.get("gid") or [""])[0]
        if fmt == "csv" and gid:
            return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format={fmt}"

    return bruto


def validar_query_somente_leitura(sql: str) -> str:
    """Garante que a consulta em banco corporativo seja estritamente 1 SELECT/WITH somente leitura."""
    texto = str(sql or "").strip().rstrip(";").strip()
    if not texto:
        raise ValueError("A consulta SQL corporativa não pode estar vazia.")

    if _COMANDOS_PROIBIDOS_SQL_RE.search(texto):
        raise ValueError("Consulta bloqueada: comando potencialmente destrutivo detectado.")

    try:
        arvore = sqlglot.parse(texto)
    except Exception as exc:
        raise ValueError(f"SQL inválido: {exc}") from exc

    if len(arvore) != 1 or arvore[0] is None:
        raise ValueError("A consulta deve conter exatamente uma única instrução SELECT/WITH.")

    raiz = arvore[0]
    if not isinstance(raiz, (exp.Select, exp.Union, exp.Subquery)):
        raise ValueError("Apenas consultas de leitura (SELECT / WITH) são permitidas.")

    return texto


# -----------------------------------------------------------------------------
# CRUD de Fontes e Histórico
# -----------------------------------------------------------------------------
def cadastrar_fonte_sync(
    *,
    nome: str,
    tipo: str,
    contrato_id: str,
    configuracao: dict[str, Any],
    alvo: str = "fechamento",
    modo_fte: str = "acumular",
    ativa: bool = True,
    fonte_id: str | None = None,
    caminho: Path | str | None = None,
) -> dict[str, Any]:
    """Cadastra ou atualiza uma fonte externa de sincronização."""
    tipo_norm = str(tipo or "").strip().lower()
    if tipo_norm not in TIPOS_FONTE_SYNC:
        raise ValueError(f"Tipo de fonte inválido: '{tipo}'. Use: {', '.join(TIPOS_FONTE_SYNC)}.")

    cid = str(contrato_id or "").strip().lower()
    if cid not in CONTRATOS_VALIDOS:
        raise ValueError(f"Contrato inválido: '{contrato_id}'.")

    alvo_norm = str(alvo or "fechamento").strip().lower()
    if cid in {CONTRATO_CORTE, CONTRATO_CADASTRO} and alvo_norm not in ALVOS_CORTE_VALIDOS:
        raise ValueError(f"Alvo inválido para {cid}: '{alvo}'. Use 'fechamento' ou 'equipes'.")

    modo_fte_norm = str(modo_fte or "acumular").strip().lower()
    if modo_fte_norm not in {"acumular", "substituir"}:
        raise ValueError("modo_fte deve ser 'acumular' ou 'substituir'.")

    cfg_limpa = dict(configuracao or {})
    if tipo_norm == "google_sheets":
        fmt = str(cfg_limpa.get("formato") or "xlsx").strip().lower()
        cfg_limpa["formato"] = fmt if fmt in {"xlsx", "csv"} else "xlsx"
        cfg_limpa["url"] = normalizar_url_google_sheets(
            str(cfg_limpa.get("url") or ""),
            formato=cfg_limpa["formato"],
        )
    elif tipo_norm == "banco_corporativo":
        tb = str(cfg_limpa.get("tipo_banco") or "sqlite").strip().lower()
        if tb not in TIPOS_BANCO_CORP_VALIDOS:
            raise ValueError(f"Tipo de banco inválido: '{tb}'.")
        cfg_limpa["tipo_banco"] = tb
        cfg_limpa["conexao"] = str(cfg_limpa.get("conexao") or "").strip()
        if not cfg_limpa["conexao"]:
            raise ValueError("Informe a string/caminho de conexão do banco corporativo.")
        cfg_limpa["query_sql"] = validar_query_somente_leitura(str(cfg_limpa.get("query_sql") or ""))
    elif tipo_norm == "pasta_monitorada":
        pasta_str = str(cfg_limpa.get("pasta") or "").strip()
        if not pasta_str:
            raise ValueError("Informe o caminho da pasta monitorada.")
        cfg_limpa["pasta"] = pasta_str
        cfg_limpa["padrao"] = str(cfg_limpa.get("padrao") or "*.xlsx;*.csv").strip()

    store = carregar_sync_config(caminho)
    fid = (fonte_id or "").strip() or f"sync_{uuid.uuid4().hex[:8]}"
    registro = {
        "id": fid,
        "nome": str(nome or fid).strip(),
        "tipo": tipo_norm,
        "contrato_id": cid,
        "alvo": alvo_norm,
        "modo_fte": modo_fte_norm,
        "ativa": bool(ativa),
        "configuracao": cfg_limpa,
        "ultimo_hash": None,
        "ultima_execucao": None,
        "ultimo_status": "nunca_executado",
        "ultima_mensagem": "",
        "atualizado_em": _agora_iso(),
    }

    substituido = False
    for idx, item in enumerate(store["fontes"]):
        if item.get("id") == fid:
            registro["ultimo_hash"] = item.get("ultimo_hash")
            registro["ultima_execucao"] = item.get("ultima_execucao")
            registro["ultimo_status"] = item.get("ultimo_status", "nunca_executado")
            registro["ultima_mensagem"] = item.get("ultima_mensagem", "")
            store["fontes"][idx] = registro
            substituido = True
            break
    if not substituido:
        store["fontes"].append(registro)

    salvar_sync_config(store, caminho)
    return registro


def listar_fontes_sync(caminho: Path | str | None = None) -> list[dict[str, Any]]:
    return carregar_sync_config(caminho)["fontes"]


def listar_historico_sync(
    limite: int = 30,
    caminho: Path | str | None = None,
) -> list[dict[str, Any]]:
    return carregar_sync_config(caminho)["historico"][: max(1, int(limite))]


def remover_fonte_sync(
    fonte_id: str,
    caminho: Path | str | None = None,
) -> bool:
    store = carregar_sync_config(caminho)
    antes = len(store["fontes"])
    store["fontes"] = [f for f in store["fontes"] if f.get("id") != fonte_id]
    if len(store["fontes"]) == antes:
        return False
    salvar_sync_config(store, caminho)
    return True


# -----------------------------------------------------------------------------
# Extração de Bytes / Arquivos das Fontes Externas
# -----------------------------------------------------------------------------
def _executar_query_corporativa_para_csv(
    tipo_banco: str,
    conexao: str,
    query_sql: str,
) -> bytes:
    sql_seguro = validar_query_somente_leitura(query_sql)
    tb = tipo_banco.strip().lower()

    colunas: list[str] = []
    linhas: list[tuple[Any, ...]] = []

    if tb == "sqlite":
        caminho_db = Path(conexao)
        if not caminho_db.exists():
            raise FileNotFoundError(f"Banco SQLite não encontrado: {conexao}")
        uri = f"file:{caminho_db.resolve().as_posix()}?mode=ro"
        con_sq = sqlite3.connect(uri, uri=True)
        try:
            cur = con_sq.execute(sql_seguro)
            colunas = [str(d[0]) for d in (cur.description or [])]
            linhas = cur.fetchall()
        finally:
            con_sq.close()
    elif tb == "duckdb":
        caminho_dk = Path(conexao)
        if not caminho_dk.exists():
            raise FileNotFoundError(f"Banco DuckDB não encontrado: {conexao}")
        con_dk = duckdb.connect(str(caminho_dk), read_only=True)
        try:
            cur = con_dk.execute(sql_seguro)
            colunas = [str(d[0]) for d in (cur.description or [])]
            linhas = cur.fetchall()
        finally:
            con_dk.close()
    elif tb == "postgres":
        con_pg = duckdb.connect(":memory:")
        try:
            con_pg.execute("INSTALL postgres; LOAD postgres;")
            con_pg.execute(f"ATTACH '{conexao.replace(chr(39), chr(39)*2)}' AS pg_ext (TYPE POSTGRES, READ_ONLY);")
            cur = con_pg.execute(sql_seguro)
            colunas = [str(d[0]) for d in (cur.description or [])]
            linhas = cur.fetchall()
        finally:
            con_pg.close()
    else:
        raise ValueError(f"Tipo de banco corporativo não suportado: '{tb}'.")

    if not colunas:
        raise ValueError("A consulta corporativa não retornou colunas.")

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow(colunas)
    for row in linhas:
        writer.writerow(["" if v is None else str(v) for v in row])
    return buf.getvalue().encode("utf-8")


def _coletar_arquivos_pasta(pasta_str: str, padrao: str) -> list[tuple[str, bytes]]:
    pasta = Path(pasta_str)
    if not pasta.exists() or not pasta.is_dir():
        raise FileNotFoundError(f"Pasta monitorada não encontrada: {pasta_str}")

    globs = [p.strip() for p in re.split(r"[;,]", padrao or "*.xlsx;*.csv") if p.strip()]
    encontrados: dict[Path, Path] = {}
    for g in globs:
        for arq in pasta.glob(g):
            if arq.is_file() and not arq.name.startswith("~$"):
                encontrados[arq.resolve()] = arq

    arquivos_ordenados = sorted(encontrados.values(), key=lambda p: p.name.casefold())
    if not arquivos_ordenados:
        raise ValueError(f"Nenhum arquivo compatível ({padrao}) encontrado em: {pasta_str}")

    return [(arq.name, arq.read_bytes()) for arq in arquivos_ordenados]


def _hash_lote(arquivos: list[tuple[str, bytes]]) -> str:
    h = hashlib.sha256()
    for nome, conteudo in sorted(arquivos, key=lambda x: x[0].casefold()):
        h.update(nome.encode("utf-8"))
        h.update(b":")
        h.update(conteudo)
        h.update(b"\n")
    return h.hexdigest()


# -----------------------------------------------------------------------------
# Motor de Execução da Sincronização
# -----------------------------------------------------------------------------
def executar_sincronizacao_fonte(
    fonte_id: str,
    *,
    caminho: Path | str | None = None,
    caminho_banco_corte: Path | str | None = None,
    caminho_banco_fte: Path | str | None = None,
    caminho_banco_cadastro: Path | str | None = None,
    forcar: bool = False,
    http_get: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Executa a sincronização de 1 fonte configurada (idempotente por SHA-256)."""
    store = carregar_sync_config(caminho)
    fonte = next((f for f in store["fontes"] if f.get("id") == fonte_id), None)
    if fonte is None:
        raise KeyError(f"Fonte de sincronização '{fonte_id}' não encontrada.")

    cfg = fonte.get("configuracao") or {}
    tipo = fonte["tipo"]
    cid = fonte["contrato_id"]
    alvo = fonte.get("alvo", "fechamento")
    modo_fte = fonte.get("modo_fte", "acumular")
    db_corte = Path(caminho_banco_corte) if caminho_banco_corte else BANCO_PADRAO_PATH
    db_fte = Path(caminho_banco_fte) if caminho_banco_fte else BANCO_FTE_PADRAO_PATH
    db_cadastro = Path(caminho_banco_cadastro) if caminho_banco_cadastro else BANCO_CADASTRO_PADRAO_PATH

    lote: list[tuple[str, bytes]] = []
    try:
        if tipo == "google_sheets":
            fmt = str(cfg.get("formato") or "xlsx").lower()
            url = normalizar_url_google_sheets(str(cfg.get("url") or ""), formato=fmt)
            if http_get is not None:
                conteudo = bytes(http_get(url))
            else:
                resp = requests.get(url, timeout=30)
                resp.raise_for_status()
                conteudo = resp.content
            ext = "csv" if fmt == "csv" else "xlsx"
            lote = [(f"sheets_{fonte_id}.{ext}", conteudo)]

        elif tipo == "banco_corporativo":
            csv_bytes = _executar_query_corporativa_para_csv(
                str(cfg.get("tipo_banco") or "sqlite"),
                str(cfg.get("conexao") or ""),
                str(cfg.get("query_sql") or ""),
            )
            lote = [(f"corp_{fonte_id}.csv", csv_bytes)]

        elif tipo == "pasta_monitorada":
            lote = _coletar_arquivos_pasta(
                str(cfg.get("pasta") or ""),
                str(cfg.get("padrao") or "*.xlsx;*.csv"),
            )
        else:
            raise ValueError(f"Tipo de fonte não suportado: {tipo}")

        hash_atual = _hash_lote(lote)
        if not forcar and fonte.get("ultimo_hash") == hash_atual:
            resultado = {
                "fonte_id": fonte_id,
                "nome": fonte.get("nome"),
                "contrato_id": cid,
                "status": "sem_alteracoes",
                "mensagem": "Conteúdo idêntico ao da última sincronização (hash SHA-256 inalterado).",
                "hash": hash_atual,
                "executado_em": _agora_iso(),
            }
            fonte["ultima_execucao"] = resultado["executado_em"]
            fonte["ultimo_status"] = "sem_alteracoes"
            fonte["ultima_mensagem"] = resultado["mensagem"]
            store["historico"].insert(0, resultado)
            salvar_sync_config(store, caminho)
            return resultado

        detalhes_carga: dict[str, Any]
        if cid in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
            db_destino = db_cadastro if cid == CONTRATO_CADASTRO else db_corte
            rotulo_contrato = "Cadastro & Vistoria" if cid == CONTRATO_CADASTRO else "Corte & Religação"
            if alvo == "equipes":
                nome_arq, raw = lote[0]
                info = atualizar_equipes_banco(
                    BytesIO(raw),
                    caminho_banco=db_destino,
                    nome_arquivo=nome_arq,
                )
                detalhes_carga = {"total_equipes": info["total_equipes"]}
                msg = f"{info['total_equipes']} equipe(s) sincronizada(s) em {rotulo_contrato}."
            else:
                fn_ciclo = (
                    adicionar_ou_atualizar_ciclo_cadastro
                    if cid == CONTRATO_CADASTRO
                    else adicionar_ou_atualizar_ciclo_fechamento
                )
                total_linhas = 0
                ciclos_totais: list[str] = []
                for nome_arq, raw in lote:
                    info = fn_ciclo(
                        BytesIO(raw),
                        caminho_banco=db_destino,
                        nome_arquivo=nome_arq,
                    )
                    total_linhas += int(info.get("linhas_inseridas", 0))
                    ciclos_totais.extend(info.get("ciclos_carregados") or [])
                detalhes_carga = {
                    "linhas_inseridas": total_linhas,
                    "ciclos_carregados": ciclos_totais,
                }
                msg = f"{total_linhas} registro(s) sincronizado(s) em {rotulo_contrato} ({len(lote)} arquivo(s))."
        else:
            info_fte = carregar_arquivos_fte(
                lote,
                caminho_banco=db_fte,
                modo=modo_fte,
                deduplicar_nr_visita=True,
            )
            detalhes_carga = {
                "total_inseridos": int(info_fte["total_inseridos"]),
                "duplicados_ignorados": int(info_fte["duplicados_ignorados"]),
                "total_arquivos": int(info_fte["total_arquivos"]),
            }
            msg = (
                f"{info_fte['total_inseridos']} visita(s) inserida(s) em FTE "
                f"({info_fte['duplicados_ignorados']} duplicado(s) ignorado(s))."
            )

        resultado = {
            "fonte_id": fonte_id,
            "nome": fonte.get("nome"),
            "contrato_id": cid,
            "status": "sucesso",
            "mensagem": msg,
            "hash": hash_atual,
            "detalhes": detalhes_carga,
            "executado_em": _agora_iso(),
        }
        fonte["ultimo_hash"] = hash_atual
        fonte["ultima_execucao"] = resultado["executado_em"]
        fonte["ultimo_status"] = "sucesso"
        fonte["ultima_mensagem"] = msg
        store["historico"].insert(0, resultado)
        salvar_sync_config(store, caminho)
        return resultado

    except Exception as exc:
        resultado_erro = {
            "fonte_id": fonte_id,
            "nome": fonte.get("nome"),
            "contrato_id": cid,
            "status": "erro",
            "mensagem": str(exc),
            "executado_em": _agora_iso(),
        }
        fonte["ultima_execucao"] = resultado_erro["executado_em"]
        fonte["ultimo_status"] = "erro"
        fonte["ultima_mensagem"] = str(exc)
        store["historico"].insert(0, resultado_erro)
        salvar_sync_config(store, caminho)
        return resultado_erro


def executar_todas_sincronizacoes(
    *,
    caminho: Path | str | None = None,
    caminho_banco_corte: Path | str | None = None,
    caminho_banco_fte: Path | str | None = None,
    caminho_banco_cadastro: Path | str | None = None,
    forcar: bool = False,
    http_get: Callable[[str], bytes] | None = None,
) -> list[dict[str, Any]]:
    """Executa todas as fontes marcadas como ativas."""
    fontes = [f for f in listar_fontes_sync(caminho) if f.get("ativa", True)]
    resultados: list[dict[str, Any]] = []
    for f in fontes:
        resultados.append(
            executar_sincronizacao_fonte(
                f["id"],
                caminho=caminho,
                caminho_banco_corte=caminho_banco_corte,
                caminho_banco_fte=caminho_banco_fte,
                caminho_banco_cadastro=caminho_banco_cadastro,
                forcar=forcar,
                http_get=http_get,
            )
        )
    return resultados


def _main_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sincronização automática de fontes externas (Google Sheets, Banco Corporativo, Pasta)."
    )
    parser.add_argument("--config", type=Path, default=SYNC_CONFIG_PADRAO_PATH)
    parser.add_argument("--fonte", type=str, default=None, help="ID de uma fonte específica.")
    parser.add_argument("--executar-todas", action="store_true", help="Executa todas as fontes ativas.")
    parser.add_argument("--forcar", action="store_true", help="Ignora cache de hash SHA-256.")
    args = parser.parse_args(argv)

    if args.fonte:
        res = executar_sincronizacao_fonte(args.fonte, caminho=args.config, forcar=args.forcar)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] != "erro" else 1

    if args.executar_todas:
        res_lista = executar_todas_sincronizacoes(caminho=args.config, forcar=args.forcar)
        print(json.dumps(res_lista, ensure_ascii=False, indent=2))
        return 0 if all(r["status"] != "erro" for r in res_lista) else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main_cli())
