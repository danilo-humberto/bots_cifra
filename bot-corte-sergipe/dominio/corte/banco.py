"""Camada analítica persistente em DuckDB (Modelo Estrela em 3 Tabelas).

Arquitetura (definida em `migrations/001_schema_inicial.sql`):
1. `equipes`          — Dimensão de colaboradores/equipes vinda da aba `'Códigos TOA'`
                        de `Valores__Igua.xlsx` (código numérico normalizado, colaborador,
                        função, contrato, cidade e tipo de veículo Moto/Carro).
2. `servicos_valores` — Dimensão sem duplicidades dos tipos de serviço (`descricao_servico`)
                        e seus valores unitários (`valor_concluido` e `valor_nao_concluido`),
                        extraída da própria base de fechamento e editável no sistema.
3. `fechamento`       — Tabela fato contendo todas as 46 colunas originais da base de
                        fechamento (`base_fechamento.xlsx`, abas numéricas de ciclo como
                        `'07'`, `'8'`, `'9'`, `'10'`) + colunas auxiliares `_*`.

Privacidade (LGPD):
- A tabela `fechamento` é 100% local (mesmo perímetro seguro do `.xlsx`).
- TODAS as consultas analíticas expostas ao agente Gemini e aos gráficos leem
  exclusivamente da view `vw_fechamento_enriquecido`, `equipes`, `servicos_valores`
  e `vw_pendencias_cadastro`, que NUNCA expõem as 9 colunas pessoais de moradores.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO, Iterator, Sequence

import duckdb
import pandas as pd
from openpyxl import Workbook
from python_calamine import CalamineWorkbook

from dominio.corte.cadastros_padrao import (
    EQUIPES_CORTE_PADRAO,
    SERVICOS_VALORES_CORTE_PADRAO,
)
from core.config import (
    META_CARRO_PADRAO,
    META_MOTO_PADRAO,
    MODO_CONTAGEM_LINHAS,
    MODO_CONTAGEM_UNICA,
    VEICULO_PADRAO,
)
from core.dados import (
    COLUNAS_LGPD_PROIBIDAS,
    DIMENSOES_GRAFICO_PERMITIDAS,
    ROTULOS_STATUS_CANONICOS,
    STATUS_CONCLUIDO_CHAVE,
    _erro_ciclo_payload,
    normalizar_chave_texto,
    ordenar_ciclos,
    padronizar_rotulo_status,
    resolver_nome_ciclo,
)
from core.geo import (
    ORDEM_CATEGORIAS,
    ORDEM_CATEGORIAS_CADASTRO,
    classificar_marcador_cadastro,
    classificar_marcador_operacao,
    construir_rota_cronologica_dia,
    gerar_link_google_maps,
    normalizar_coordenada_sergipe,
    obter_cor_categoria,
    obter_rotulo_categoria,
)

from core.config import RAIZ_PROJETO
BANCO_PADRAO_PATH: Path = RAIZ_PROJETO / "producao_corte.duckdb"
MIGRATIONS_DIR: Path = RAIZ_PROJETO / "migrations"
MIGRATION_001_PATH: Path = MIGRATIONS_DIR / "001_schema_inicial.sql"
MIGRATION_002_PATH: Path = MIGRATIONS_DIR / "002_tempos_e_sla.sql"

TABELA_FECHAMENTO: str = "fechamento"
TABELA_EQUIPES: str = "equipes"
TABELA_SERVICOS: str = "servicos_valores"
VIEW_ENRIQUECIDA: str = "vw_fechamento_enriquecido"
VIEW_PENDENCIAS: str = "vw_pendencias_cadastro"
TABELA_METADADOS: str = "_metadados_carga"

# -----------------------------------------------------------------------------
# Guardrails do Text-to-SQL Seguro (`consultar_sql_analitico_banco`)
# -----------------------------------------------------------------------------
OBJETOS_SQL_ANALITICO_PERMITIDOS: frozenset[str] = frozenset(
    {
        VIEW_ENRIQUECIDA,
        TABELA_EQUIPES,
        TABELA_SERVICOS,
        VIEW_PENDENCIAS,
    }
)
LIMITE_LINHAS_SQL_PADRAO: int = 100
LIMITE_LINHAS_SQL_MAXIMO: int = 200
TIMEOUT_SQL_ANALITICO_SEGUNDOS: float = 5.0
TIMEOUT_SQL_ANALITICO_MAXIMO_SEGUNDOS: float = 15.0
MAX_TAMANHO_SQL_CARACTERES: int = 8000

PALAVRAS_SQL_PROIBIDAS: frozenset[str] = frozenset(
    {
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "create",
        "truncate",
        "merge",
        "copy",
        "attach",
        "detach",
        "pragma",
        "call",
        "exec",
        "execute",
        "load",
        "install",
        "export",
        "import",
        "vacuum",
        "checkpoint",
        "grant",
        "revoke",
        "set",
        "reset",
        "use",
        "pivot",
        "unpivot",
        "summarize",
        "describe",
        "show",
        "explain",
    }
)

FUNCOES_SQL_PROIBIDAS: frozenset[str] = frozenset(
    {
        "read_text",
        "read_blob",
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_ndjson_auto",
        "read_xlsx",
        "st_read",
        "glob",
        "query",
        "query_table",
        "getenv",
        "current_setting",
        "current_database",
        "current_catalog",
        "current_schema",
        "current_schemas",
        "version",
        "txid_current",
        "sqlite_scan",
        "sqlite_attach",
        "postgres_scan",
        "mysql_scan",
        "iceberg_scan",
        "delta_scan",
        "parquet_scan",
        "parquet_metadata",
        "parquet_schema",
        "parquet_file_metadata",
        "csv_scan",
        "json_scan",
        "sniff_csv",
    }
)

PREFIXOS_FUNCAO_SQL_PROIBIDOS: tuple[str, ...] = (
    "read_",
    "write_",
    "copy_",
    "duckdb_",
    "pragma_",
    "pg_",
    "sqlite_",
    "http_",
    "s3_",
    "azure_",
    "gcs_",
    "load_",
    "install_",
    "extension_",
)

TIPOS_NO_CONSULTA_SQL_PERMITIDOS: frozenset[str] = frozenset(
    {
        "SELECT_NODE",
        "SET_OPERATION_NODE",
        "CTE_NODE",
    }
)


class ErroSegurancaSQL(ValueError):
    """Erro disparado quando uma consulta SQL viola regras de segurança ou LGPD."""

# Exatamente as 46 colunas originais de `base_fechamento.xlsx` (na ordem da migration 001)
COLUNAS_FECHAMENTO_ORIGINAIS: tuple[str, ...] = (
    "id",
    "data",
    "status_atividade",
    "nome_morador",
    "endereco",
    "bairro",
    "cidade",
    "inicio_fim",
    "inicio_sla",
    "fim_sla",
    "duracao",
    "tempo_deslocamento",
    "descricao_solicitacao",
    "tipo_atividade",
    "ordem_servico",
    "descricao_servico",
    "matricula_unidade_comercial",
    "hidrometro",
    "motivo_nao_execucao",
    "motivo_nao_execucao_padronizado",
    "referencia",
    "coordenada_x",
    "coordenada_y",
    "imovel_conectado_esgoto",
    "imovel_possui_caixa_gordura",
    "imovel_separacao_pluvial_sanitario",
    "imovel_caixa_inspecao_til",
    "cliente_possui_fossa_septica",
    "cliente_possui_ete_privada",
    "historico_movimentacao",
    "parecer",
    "equipe",
    "solicitante",
    "telemetria_servicos",
    "telemetria_retirar_lacre",
    "telemetria_problema_equipamento",
    "telemetria_lacre_novo",
    "telemetria_serie_antigo",
    "telemetria_numero_equipamento_novo",
    "id_geral",
    "origem",
    "ciclo",
    "capex",
    "opex",
    "asd",
    "valor_item",
)

# Mapeamento de variações de cabeçalho encontradas nas abas de `base_fechamento.xlsx`
ALIASES_COLUNAS_FECHAMENTO: dict[str, str] = {
    "motivo_nao_execucao (padronizado)": "motivo_nao_execucao_padronizado",
    "motivo nao execucao (padronizado)": "motivo_nao_execucao_padronizado",
    "valor item": "valor_item",
    "valor iten": "valor_item",
    "valor": "valor_item",
    "odem_sevico": "ordem_servico",
    "ordem de servico": "ordem_servico",
    "status da atividade": "status_atividade",
    "nome morador": "nome_morador",
    "inicio - fim": "inicio_fim",
    "inicio do sla": "inicio_sla",
    "fim do sla": "fim_sla",
    "tempo de deslocamento": "tempo_deslocamento",
    "descricao solicitacao": "descricao_solicitacao",
    "tipo de atividade": "tipo_atividade",
    "descricao do servico": "descricao_servico",
    "matricula unidade comercial": "matricula_unidade_comercial",
    "motivo nao execucao": "motivo_nao_execucao",
    "coordenada x": "coordenada_x",
    "coordenada y": "coordenada_y",
    "historico de movimentacao": "historico_movimentacao",
    "arquivo de origem": "origem",
}

COLUNAS_FECHAMENTO_COMPLETAS: tuple[str, ...] = (
    *COLUNAS_FECHAMENTO_ORIGINAIS,
    "_data_atividade",
    "_ciclo_norm",
    "_status_norm",
    "_codigo_equipe_norm",
    "_descricao_servico_norm",
    "_aba_origem",
)


# -----------------------------------------------------------------------------
# Normalizadores determinísticos
# -----------------------------------------------------------------------------
def normalizar_codigo_equipe(valor: Any) -> str | None:
    """Extrai apenas dígitos sem zeros à esquerda para casar `fechamento` com `equipes`.

    Exemplos:
    - "'-> SER078T" -> '78'
    - "SER108T"     -> '108'
    - 104.0         -> '104'
    - "Cifra - Sul" -> None
    """
    if valor is None:
        return None
    if isinstance(valor, float) and pd.isna(valor):
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    if re.fullmatch(r"\d+\.0", texto):
        texto = texto[:-2]
    digitos = "".join(re.findall(r"\d+", texto))
    if not digitos:
        return None
    return digitos.lstrip("0") or "0"


def extrair_codigo_servico(descricao: Any) -> str | None:
    """Extrai o código numérico inicial de `descricao_servico` (ex.: '513902 - ...' -> '513902')."""
    if descricao is None:
        return None
    m = re.match(r"^\s*(\d{4,10})\b", str(descricao))
    return m.group(1) if m else None


def normalizar_veiculo(valor: Any, fallback: str = VEICULO_PADRAO) -> str:
    """Normaliza o texto de veículo da coluna sem cabeçalho do Sheets para 'Moto' ou 'Carro'."""
    if valor is None:
        return fallback
    chave = normalizar_chave_texto(valor)
    if "carro" in chave:
        return "Carro"
    if "moto" in chave:
        return "Moto"
    return fallback


def parsear_data_excel(valor: Any) -> date | None:
    """Converte data em formatos DD/MM/AAAA, ISO YYYY-MM-DD, datetime ou serial Excel para date."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, (int, float)):
        if pd.isna(valor):
            return None
        if 20000 <= float(valor) <= 80000:
            return date(1899, 12, 30) + timedelta(days=int(float(valor)))
        return None

    texto = str(valor).strip()
    if not texto:
        return None

    # Serial Excel como texto (ex.: '46275.0')
    if re.fullmatch(r"\d{5}(?:\.0+)?", texto):
        num = int(float(texto))
        if 20000 <= num <= 80000:
            return date(1899, 12, 30) + timedelta(days=num)

    # ISO YYYY-MM-DD (opcionalmente seguido de hora HH:MM[:SS])
    m_iso = re.fullmatch(
        r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?)?",
        texto,
    )
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None

    # Brasileiro DD/MM/YYYY ou DD/MM/YY (sem permitir barra adicional como '13/11-14/12')
    m_br = re.fullmatch(
        r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?",
        texto,
    )
    if m_br:
        dia, mes, ano = int(m_br.group(1)), int(m_br.group(2)), int(m_br.group(3))
        if ano < 100:
            ano += 2000
        try:
            return date(ano, mes, dia)
        except ValueError:
            return None

    return None


def normalizar_ciclo_br(valor: Any) -> str | None:
    """Padroniza qualquer formato de ciclo ('2026-07-10', '46275.0', '10/09/2026') para 'DD/MM/AAAA'."""
    if valor is None or valor == "":
        return None
    dt = parsear_data_excel(valor)
    if dt is not None:
        return dt.strftime("%d/%m/%Y")
    texto = str(valor).strip()
    return texto if texto else None


def parsear_decimal_br(valor: Any, *, casas: int = 2) -> float | None:
    """Converte valor monetário (float, int ou texto BR 'R$ 26,00') em float com `casas` decimais."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float)):
        if pd.isna(valor):
            return None
        num = float(valor)
        return round(num, casas) if num >= 0 else None

    texto = str(valor).strip()
    if not texto or texto in {"-", "R$ -", "R$-"}:
        return None
    limpo = re.sub(r"[R$\s]", "", texto)
    if not limpo or limpo == "-":
        return None

    # Trata formato BR '1.234,56' ou '26,00' vs formato US '26.00'
    if "," in limpo and "." in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    elif "," in limpo:
        limpo = limpo.replace(",", ".")

    try:
        dec = Decimal(limpo)
    except InvalidOperation:
        return None
    if dec < 0:
        return None
    quanta = Decimal("1." + ("0" * casas)) if casas > 0 else Decimal("1")
    return float(dec.quantize(quanta))


def _limpar_str(valor: Any) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, float):
        if pd.isna(valor):
            return None
        # No Excel (.xlsx), todo número inteiro é armazenado como float (ex.: 367939.0).
        # Converte inteiros exatos sem sufixo '.0', preservando decimais reais (ex.: -37.0948).
        if valor.is_integer():
            return str(int(valor))
        return str(valor)
    if isinstance(valor, bool):
        return str(valor)
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, datetime):
        return valor.strftime("%d/%m/%Y %H:%M:%S")
    if isinstance(valor, date):
        return valor.strftime("%d/%m/%Y")
    texto = str(valor).strip()
    if not texto:
        return None
    if re.fullmatch(r"-?\d+\.0", texto):
        return texto[:-2]
    return texto


def _limpar_ordem_servico(valor: Any) -> str | None:
    s = _limpar_str(valor)
    if s is None:
        return None
    if re.fullmatch(r"\d+\.0", s):
        return s[:-2]
    return s


def _identificador_sql_seguro(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


# -----------------------------------------------------------------------------
# Conexão e Migration
# -----------------------------------------------------------------------------
@contextmanager
def _usar_conexao(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    read_only: bool = True,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Abre conexão curta com o DuckDB (evita file lock no Windows) ou reutiliza conexão aberta."""
    if isinstance(fonte, duckdb.DuckDBPyConnection):
        yield fonte
        return

    caminho = Path(fonte)
    if read_only and not caminho.exists():
        raise FileNotFoundError(f"Banco DuckDB não encontrado em: {caminho}")

    con = duckdb.connect(str(caminho), read_only=read_only)
    try:
        yield con
    finally:
        con.close()


def _listar_arquivos_migration() -> list[Path]:
    """Retorna os arquivos `.sql` da pasta `migrations/` em ordem crescente de versão."""
    if not MIGRATIONS_DIR.exists():
        return [MIGRATION_001_PATH] if MIGRATION_001_PATH.exists() else []
    return sorted(MIGRATIONS_DIR.glob("*.sql"), key=lambda p: p.name)


def _aplicar_migration_001(con: duckdb.DuckDBPyConnection) -> None:
    """Executa o arquivo oficial `migrations/001_schema_inicial.sql` na conexão."""
    sql = MIGRATION_001_PATH.read_text(encoding="utf-8")
    con.execute(sql)


def _obter_migrations_aplicadas(con: duckdb.DuckDBPyConnection) -> set[str]:
    """Retorna o conjunto de versões já registradas em `_schema_migrations`."""
    tabelas = {
        str(r[0])
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
        ).fetchall()
    }
    if "_schema_migrations" not in tabelas:
        return set()
    return {
        str(r[0])
        for r in con.execute("SELECT versao FROM _schema_migrations").fetchall()
    }


def _aplicar_migrations_pendentes(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Aplica em ordem todas as migrations `.sql` ainda não registradas em `_schema_migrations`."""
    aplicadas = _obter_migrations_aplicadas(con)
    executadas_agora: list[str] = []
    for arquivo in _listar_arquivos_migration():
        versao = arquivo.stem
        if versao in aplicadas:
            continue
        sql = arquivo.read_text(encoding="utf-8")
        con.execute(sql)
        executadas_agora.append(versao)
        aplicadas.add(versao)
    return executadas_agora


def aplicar_migrations_banco(
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
) -> list[str]:
    """Garante que o banco DuckDB existente esteja atualizado com todas as migrations `.sql`.

    Faz primeiro uma checagem rápida em `read_only=True`; só abre escrita e executa
    `CHECKPOINT` quando há de fato alguma migration pendente.
    """
    destino = Path(caminho_banco)
    if not destino.exists() or not destino.is_file():
        return []

    arquivos = _listar_arquivos_migration()
    versoes_esperadas = [a.stem for a in arquivos]
    with _usar_conexao(destino, read_only=True) as con_ro:
        aplicadas = _obter_migrations_aplicadas(con_ro)
    pendentes = [v for v in versoes_esperadas if v not in aplicadas]
    if not pendentes:
        return []

    with _usar_conexao(destino, read_only=False) as con_rw:
        executadas = _aplicar_migrations_pendentes(con_rw)
        if executadas:
            con_rw.execute("CHECKPOINT")
    return executadas


def _abrir_workbook_calamine(fonte: str | Path | BinaryIO | BytesIO) -> CalamineWorkbook:
    if isinstance(fonte, (str, Path)):
        return CalamineWorkbook.from_path(str(fonte))
    if hasattr(fonte, "seek"):
        fonte.seek(0)
    return CalamineWorkbook.from_filelike(fonte)


# -----------------------------------------------------------------------------
# Leitores das 3 Fontes (Equipes, Fechamento multi-aba e Serviços/Valores)
# -----------------------------------------------------------------------------
def ler_equipes_codigos_toa(
    fonte: str | Path | BinaryIO | BytesIO,
    aba: str = "Códigos TOA",
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Lê a tabela `equipes` exclusivamente da aba `'Códigos TOA'` de `Valores__Igua.xlsx`.

    Regras aplicadas:
    - Ignora linhas sem `CÓDIGO` numérico (ex.: linhas de FTE).
    - Ignora coluna `META` e a 8ª coluna de data.
    - Lê a 7ª coluna sem cabeçalho como `tipo_veiculo` ('Moto' ou 'Carro', padrão 'Moto').
    """
    wb = _abrir_workbook_calamine(fonte)
    if aba not in wb.sheet_names:
        # Fallback tolerante a acentos/caixa no nome da aba
        mapa_abas = {normalizar_chave_texto(s): s for s in wb.sheet_names}
        chave_alvo = normalizar_chave_texto(aba)
        if chave_alvo in mapa_abas:
            aba = mapa_abas[chave_alvo]
        else:
            raise ValueError(
                f"Aba '{aba}' não encontrada no arquivo de equipes. "
                f"Abas disponíveis: {', '.join(wb.sheet_names)}"
            )

    rows = wb.get_sheet_by_name(aba).to_python()
    if len(rows) < 2:
        raise ValueError(f"Aba '{aba}' está vazia ou sem dados.")

    header = [normalizar_chave_texto(c) for c in rows[0]]
    idx_cod = header.index("codigo") if "codigo" in header else 0
    idx_colab = header.index("colaborador") if "colaborador" in header else 1
    idx_func = header.index("funcao") if "funcao" in header else 2
    idx_contr = header.index("contrato") if "contrato" in header else 3
    idx_cid = header.index("cidade") if "cidade" in header else 4
    # 7ª coluna (índice 6) é a coluna sem cabeçalho que informa MOTO/CARRO
    idx_veic = 6

    por_codigo: dict[str, dict[str, Any]] = {}
    ignoradas_sem_codigo = 0
    duplicadas_substituidas = 0

    for r in rows[1:]:
        if not r or not any(x not in (None, "") for x in r):
            continue
        cod_raw = r[idx_cod] if idx_cod < len(r) else None
        cod_norm = normalizar_codigo_equipe(cod_raw)
        if cod_norm is None:
            ignoradas_sem_codigo += 1
            continue

        colab = _limpar_str(r[idx_colab] if idx_colab < len(r) else None)
        if not colab:
            ignoradas_sem_codigo += 1
            continue

        cod_orig = _limpar_ordem_servico(cod_raw) or cod_norm
        funcao = _limpar_str(r[idx_func] if idx_func < len(r) else None)
        contrato = _limpar_str(r[idx_contr] if idx_contr < len(r) else None)
        cidade = _limpar_str(r[idx_cid] if idx_cid < len(r) else None)
        veic_raw = r[idx_veic] if idx_veic < len(r) else None
        tipo_veiculo = normalizar_veiculo(veic_raw, fallback=VEICULO_PADRAO)

        if cod_norm in por_codigo:
            duplicadas_substituidas += 1

        por_codigo[cod_norm] = {
            "codigo_equipe_norm": cod_norm,
            "codigo_equipe_original": cod_orig,
            "colaborador": colab,
            "funcao": funcao,
            "contrato": contrato,
            "cidade": cidade,
            "tipo_veiculo": tipo_veiculo,
        }

    df_equipes = pd.DataFrame(list(por_codigo.values()))
    if df_equipes.empty:
        df_equipes = pd.DataFrame(
            columns=[
                "codigo_equipe_norm",
                "codigo_equipe_original",
                "colaborador",
                "funcao",
                "contrato",
                "cidade",
                "tipo_veiculo",
            ]
        )

    stats = {
        "total_equipes_validas": int(len(df_equipes)),
        "ignoradas_sem_codigo": ignoradas_sem_codigo,
        "duplicadas_substituidas": duplicadas_substituidas,
    }
    return df_equipes, stats


def detectar_abas_ciclo(nomes_abas: list[str]) -> list[str]:
    """Seleciona abas numéricas de ciclo (ex.: '07', '8') ou aba padrão de dados (ex.: 'Base')."""
    numericas = [s for s in nomes_abas if re.fullmatch(r"\d{1,2}", str(s).strip())]
    if numericas:
        return sorted(numericas, key=lambda s: int(str(s).strip()))
    nomes_base_prioritarios = {
        "base",
        "base dados",
        "base_dados",
        "dados",
        "fechamento",
        "base fechamento",
        "base_fechamento",
        "producao",
    }
    for aba in nomes_abas:
        if normalizar_chave_texto(aba).replace("_", " ") in nomes_base_prioritarios:
            return [aba]
    # Se o arquivo tiver apenas 1 aba (ou layout simples sem tabela dinâmica), usa a primeira
    return [nomes_abas[0]] if nomes_abas else []


def _mapear_cabecalho_fechamento(header_raw: list[Any]) -> dict[int, str]:
    """Mapeia índices de coluna da aba para os nomes canônicos das 46 colunas de `fechamento`."""
    permitidas = set(COLUNAS_FECHAMENTO_ORIGINAIS)
    mapeamento: dict[int, str] = {}
    usados: set[str] = set()

    for idx, col_raw in enumerate(header_raw):
        texto_raw = str(col_raw).strip().lower() if col_raw is not None else ""
        if not texto_raw:
            continue
        chave_sem_acento = normalizar_chave_texto(col_raw)

        destino: str | None = None
        if texto_raw in permitidas:
            destino = texto_raw
        elif texto_raw in ALIASES_COLUNAS_FECHAMENTO:
            destino = ALIASES_COLUNAS_FECHAMENTO[texto_raw]
        elif chave_sem_acento in ALIASES_COLUNAS_FECHAMENTO:
            destino = ALIASES_COLUNAS_FECHAMENTO[chave_sem_acento]
        elif chave_sem_acento.replace(" ", "_") in permitidas:
            destino = chave_sem_acento.replace(" ", "_")

        if destino and destino not in usados:
            mapeamento[idx] = destino
            usados.add(destino)

    return mapeamento


def ler_abas_fechamento(
    fonte: str | Path | BinaryIO | BytesIO,
    *,
    abas: list[str] | None = None,
    nome_arquivo: str | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    """Lê e empilha as abas de ciclo de `base_fechamento.xlsx` (ou um `.csv` de ciclo único)."""
    eh_csv = False
    if nome_arquivo and Path(nome_arquivo).suffix.lower() in {".csv", ".txt"}:
        eh_csv = True
    elif isinstance(fonte, (str, Path)) and Path(fonte).suffix.lower() in {".csv", ".txt"}:
        eh_csv = True

    if eh_csv:
        if isinstance(fonte, (str, Path)):
            with open(fonte, "rb") as f:
                amostra = f.read(4096).decode("utf-8", errors="ignore")
        else:
            pos = fonte.tell() if hasattr(fonte, "tell") else None
            raw = fonte.read(4096)
            amostra = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
            if pos is not None and hasattr(fonte, "seek"):
                fonte.seek(pos)
        sep = ";" if amostra.splitlines()[0].count(";") > amostra.splitlines()[0].count(",") else ","
        df_csv = pd.read_csv(fonte, sep=sep, dtype=str, low_memory=False)
        rows_csv = [df_csv.columns.tolist(), *df_csv.values.tolist()]
        dfs_abas = [_processar_linhas_aba_fechamento(rows_csv, aba_nome="csv")]
        return pd.concat(dfs_abas, ignore_index=True), ["csv"]

    wb = _abrir_workbook_calamine(fonte)
    abas_alvo = list(abas) if abas else detectar_abas_ciclo(wb.sheet_names)
    if not abas_alvo:
        raise ValueError("Nenhuma aba encontrada na planilha de fechamento.")

    dfs_abas: list[pd.DataFrame] = []
    abas_lidas: list[str] = []

    for aba in abas_alvo:
        if aba not in wb.sheet_names:
            raise ValueError(
                f"Aba '{aba}' não encontrada na planilha. Abas disponíveis: {', '.join(wb.sheet_names)}"
            )
        rows = wb.get_sheet_by_name(aba).to_python()
        if len(rows) < 2:
            continue
        df_aba = _processar_linhas_aba_fechamento(rows, aba_nome=aba)
        if not df_aba.empty:
            dfs_abas.append(df_aba)
            abas_lidas.append(aba)

    if not dfs_abas:
        raise ValueError("Nenhum registro válido encontrado nas abas selecionadas.")

    return pd.concat(dfs_abas, ignore_index=True), abas_lidas


def _processar_linhas_aba_fechamento(rows: list[list[Any]], aba_nome: str) -> pd.DataFrame:
    """Converte as linhas cruas de uma aba para o DataFrame padronizado de `fechamento`."""
    mapa_cols = _mapear_cabecalho_fechamento(rows[0])
    obrigatorias = {"equipe", "ciclo", "status_atividade", "ordem_servico"}
    encontradas = set(mapa_cols.values())
    faltantes = sorted(obrigatorias - encontradas)
    if faltantes:
        raise ValueError(
            f"Aba '{aba_nome}' inválida: colunas obrigatórias ausentes: {', '.join(faltantes)}"
        )

    # Prepara vetores coluna a coluna para alta performance em 100k+ linhas
    colunas_dados: dict[str, list[Any]] = {col: [] for col in COLUNAS_FECHAMENTO_ORIGINAIS}
    idx_por_col = {col: idx for idx, col in mapa_cols.items()}
    # Opção A: quando a planilha já possui a coluna Valor Item (ciclo fechado),
    # células em branco representam R$ 0,00 (não cobrável/glosado); quando a coluna
    # NÃO existe no arquivo (ciclo futuro), segue como None no DataFrame para que
    # `_inserir_fechamento` carimbe e congele o preço vigente de `servicos_valores`.
    tem_coluna_valor = "valor_item" in idx_por_col

    for r in rows[1:]:
        if not r or not any(x not in (None, "") for x in r):
            continue
        r_len = len(r)
        for col in COLUNAS_FECHAMENTO_ORIGINAIS:
            idx = idx_por_col.get(col)
            val = r[idx] if (idx is not None and idx < r_len) else None
            if col == "valor_item":
                if not tem_coluna_valor:
                    colunas_dados[col].append(None)
                else:
                    parsed = parsear_decimal_br(val, casas=4)
                    colunas_dados[col].append(0.0 if parsed is None else parsed)
            elif col == "ordem_servico":
                colunas_dados[col].append(_limpar_ordem_servico(val))
            elif col == "ciclo":
                colunas_dados[col].append(normalizar_ciclo_br(val))
            else:
                colunas_dados[col].append(_limpar_str(val))

    df = pd.DataFrame(colunas_dados)
    if df.empty:
        return df

    # Preenche células de `ciclo` em branco com o ciclo predominante da mesma aba
    # (salva as 131 linhas reais de julho/2026 da aba '07' que vieram sem ciclo preenchido)
    ciclos_validos = df["ciclo"].dropna()
    if len(ciclos_validos) > 0:
        ciclo_predominante = str(ciclos_validos.mode().iloc[0])
        df["ciclo"] = df["ciclo"].fillna(ciclo_predominante)
    else:
        df["ciclo"] = f"aba_{aba_nome}"

    # Colunas técnicas auxiliares calculadas sobre valores únicos (ultrarrápido!)
    unicos_data = df["data"].dropna().unique()
    mapa_data = {v: parsear_data_excel(v) for v in unicos_data}
    df["_data_atividade"] = df["data"].map(mapa_data)

    unicos_ciclo = df["ciclo"].dropna().unique()
    mapa_ciclo = {v: normalizar_chave_texto(v) for v in unicos_ciclo}
    df["_ciclo_norm"] = df["ciclo"].map(mapa_ciclo).fillna("")

    unicos_status = df["status_atividade"].dropna().unique()
    mapa_status = {v: normalizar_chave_texto(v) for v in unicos_status}
    df["_status_norm"] = df["status_atividade"].map(mapa_status).fillna("")
    mapa_status_canon = {v: padronizar_rotulo_status(v) for v in unicos_status}
    df["status_atividade"] = df["status_atividade"].map(mapa_status_canon)

    unicos_eq = df["equipe"].dropna().unique()
    mapa_eq = {v: normalizar_codigo_equipe(v) for v in unicos_eq}
    df["_codigo_equipe_norm"] = df["equipe"].map(mapa_eq)

    unicos_sv = df["descricao_servico"].dropna().unique()
    mapa_sv = {v: normalizar_chave_texto(v) for v in unicos_sv}
    df["_descricao_servico_norm"] = df["descricao_servico"].map(mapa_sv)

    df["_aba_origem"] = str(aba_nome)
    return df[list(COLUNAS_FECHAMENTO_COMPLETAS)]


def extrair_servicos_valores_do_fechamento(df_fechamento: pd.DataFrame) -> pd.DataFrame:
    """Extrai a dimensão `servicos_valores` sem duplicidades direto da base de fechamento.

    Para cada `descricao_servico_norm`:
    - Usa o valor unitário predominante (moda) do ciclo mais recente com preço preenchido,
      separando `valor_concluido` e `valor_nao_concluido` (ex.: R$ 13,37 em improdutiva).
    - Marca `possui_valor_variavel = True` se houver múltiplos valores distintos em concluídas.
    """
    valido = df_fechamento.loc[
        df_fechamento["_descricao_servico_norm"].notna()
        & (df_fechamento["_descricao_servico_norm"] != "")
    ]
    if valido.empty:
        return pd.DataFrame(
            columns=[
                "descricao_servico_norm",
                "codigo_servico",
                "descricao_servico",
                "tipo_atividade_ref",
                "valor_concluido",
                "valor_nao_concluido",
                "possui_valor_variavel",
                "ativo",
            ]
        )

    ciclos_ordenados = ordenar_ciclos(valido["ciclo"].dropna().unique().tolist())
    rank_ciclo = {c: i for i, c in enumerate(ciclos_ordenados)}

    # Agrega em passagem limpa por serviço
    registros: list[dict[str, Any]] = []
    for sv_norm, grupo in valido.groupby("_descricao_servico_norm", sort=True):
        desc_canonica = str(grupo["descricao_servico"].dropna().mode().iloc[0])
        cod_sv = extrair_codigo_servico(desc_canonica)

        tipos = grupo["tipo_atividade"].dropna()
        tipo_ref = str(tipos.mode().iloc[0]) if len(tipos) > 0 else None

        def _valor_vigente(status_alvo: str) -> tuple[float | None, bool]:
            sub = grupo.loc[
                (grupo["_status_norm"] == status_alvo) & grupo["valor_item"].notna()
            ]
            if sub.empty:
                return None, False
            # Prioriza valores > 0 para que células vazias convertidas em 0.0 (Opção A)
            # não sobrescrevam o preço real do serviço na tabela `servicos_valores`.
            sub_pos = sub.loc[sub["valor_item"] > 0]
            base_calc = sub_pos if not sub_pos.empty else sub

            ciclos_sub = base_calc["ciclo"].map(lambda c: rank_ciclo.get(c, -1))
            max_rank = int(ciclos_sub.max())
            sub_recente = base_calc.loc[ciclos_sub == max_rank]
            valores_recentes = [round(float(v), 2) for v in sub_recente["valor_item"].tolist()]
            contagem = Counter(valores_recentes)
            valor_predominante = contagem.most_common(1)[0][0]
            todos_valores_distintos = {round(float(v), 2) for v in base_calc["valor_item"].tolist()}
            return valor_predominante, len(todos_valores_distintos) > 1

        val_conc, var_conc = _valor_vigente("concluido")
        val_nao_conc, _ = _valor_vigente("nao concluido")

        registros.append(
            {
                "descricao_servico_norm": str(sv_norm),
                "codigo_servico": cod_sv,
                "descricao_servico": desc_canonica,
                "tipo_atividade_ref": tipo_ref,
                "valor_concluido": val_conc,
                "valor_nao_concluido": val_nao_conc,
                "possui_valor_variavel": bool(var_conc),
                "ativo": True,
            }
        )

    return pd.DataFrame(registros)


# -----------------------------------------------------------------------------
# Persistência Atômica (Reconstrução Completa e Cargas Incrementais)
# -----------------------------------------------------------------------------
def _sql_valor_fechamento(
    *,
    valor_improdutiva_fallback: float | None = None,
    motivos_improdutiva_zerados: Sequence[str] | None = None,
) -> tuple[str, list[Any]]:
    """Preço por linha compartilhado pela prévia diária e pela gravação do fechamento."""
    motivos_zerados_norm = [
        normalizar_chave_texto(m) for m in (motivos_improdutiva_zerados or []) if normalizar_chave_texto(m)
    ]
    if valor_improdutiva_fallback is not None:
        expr_improd_base = (
            f"CAST(COALESCE(sv.valor_nao_concluido, {float(valor_improdutiva_fallback):.4f}) "
            "AS DECIMAL(12, 4))"
        )
    else:
        expr_improd_base = "CAST(COALESCE(sv.valor_nao_concluido, 0.00) AS DECIMAL(12, 4))"

    params_sql: list[Any] = []
    if motivos_zerados_norm:
        placeholders = ", ".join(["?"] * len(motivos_zerados_norm))
        expr_nao_concluido = (
            f"WHEN t._status_norm = 'nao concluido' AND "
            r"regexp_replace(LOWER(strip_accents(TRIM(COALESCE(t.motivo_nao_execucao_padronizado, t.motivo_nao_execucao, '')))), '\s+', ' ', 'g') "
            f"IN ({placeholders}) THEN CAST(0.00 AS DECIMAL(12, 4)) "
            f"WHEN t._status_norm = 'nao concluido' THEN {expr_improd_base}"
        )
        params_sql.extend(motivos_zerados_norm)
    else:
        expr_nao_concluido = f"WHEN t._status_norm = 'nao concluido' THEN {expr_improd_base}"

    return f"""COALESCE(
        CAST(t.valor_item AS DECIMAL(12, 4)),
        CASE
            WHEN t._status_norm = 'concluido' THEN CAST(sv.valor_concluido AS DECIMAL(12, 4))
            {expr_nao_concluido}
            ELSE CAST(0.00 AS DECIMAL(12, 4))
        END
    )""", params_sql


def _inserir_fechamento(
    con: duckdb.DuckDBPyConnection,
    df_fech: pd.DataFrame,
    *,
    valor_improdutiva_fallback: float | None = None,
    motivos_improdutiva_zerados: Sequence[str] | None = None,
) -> None:
    if df_fech.empty:
        return
    cols_sql = ", ".join(_identificador_sql_seguro(c) for c in COLUNAS_FECHAMENTO_COMPLETAS)
    valor_sql, params_sql = _sql_valor_fechamento(
        valor_improdutiva_fallback=valor_improdutiva_fallback,
        motivos_improdutiva_zerados=motivos_improdutiva_zerados,
    )
    select_exprs = [
        f"{valor_sql} AS valor_item" if c == "valor_item" else f"t.{_identificador_sql_seguro(c)}"
        for c in COLUNAS_FECHAMENTO_COMPLETAS
    ]
    select_sql = ",\n            ".join(select_exprs)
    con.register("_tmp_fechamento", df_fech[list(COLUNAS_FECHAMENTO_COMPLETAS)])
    try:
        con.execute(
            f"""
            INSERT INTO {TABELA_FECHAMENTO} ({cols_sql})
            SELECT
                {select_sql}
            FROM _tmp_fechamento AS t
            LEFT JOIN {TABELA_SERVICOS} AS sv
                ON t._descricao_servico_norm = sv.descricao_servico_norm
            """,
            params_sql,
        )
    finally:
        con.unregister("_tmp_fechamento")


def _inserir_equipes(con: duckdb.DuckDBPyConnection, df_eq: pd.DataFrame) -> None:
    if df_eq.empty:
        return
    cols = [
        "codigo_equipe_norm",
        "codigo_equipe_original",
        "colaborador",
        "funcao",
        "contrato",
        "cidade",
        "tipo_veiculo",
    ]
    cols_sql = ", ".join(cols)
    con.register("_tmp_equipes", df_eq[cols])
    con.execute(f"INSERT INTO {TABELA_EQUIPES} ({cols_sql}) SELECT {cols_sql} FROM _tmp_equipes")
    con.unregister("_tmp_equipes")


def _inserir_servicos(
    con: duckdb.DuckDBPyConnection,
    df_sv: pd.DataFrame,
    *,
    ignorar_existentes: bool = False,
    atualizar_existentes: bool = False,
) -> None:
    if df_sv.empty:
        return
    cols = [
        "descricao_servico_norm",
        "codigo_servico",
        "descricao_servico",
        "tipo_atividade_ref",
        "valor_concluido",
        "valor_nao_concluido",
        "possui_valor_variavel",
        "ativo",
    ]
    cols_sql = ", ".join(cols)
    cols_insert_sql = ", ".join([*cols, "atualizado_em"])
    con.register("_tmp_servicos", df_sv[cols])
    try:
        if atualizar_existentes:
            con.execute(
                f"""
                INSERT INTO {TABELA_SERVICOS} ({cols_insert_sql})
                SELECT
                    descricao_servico_norm,
                    codigo_servico,
                    descricao_servico,
                    tipo_atividade_ref,
                    CAST(valor_concluido AS DECIMAL(12, 2)),
                    CAST(valor_nao_concluido AS DECIMAL(12, 2)),
                    CAST(possui_valor_variavel AS BOOLEAN),
                    CAST(ativo AS BOOLEAN),
                    CURRENT_TIMESTAMP
                FROM _tmp_servicos
                ON CONFLICT (descricao_servico_norm) DO UPDATE SET
                    codigo_servico = COALESCE(EXCLUDED.codigo_servico, {TABELA_SERVICOS}.codigo_servico),
                    tipo_atividade_ref = COALESCE(EXCLUDED.tipo_atividade_ref, {TABELA_SERVICOS}.tipo_atividade_ref),
                    valor_concluido = CASE
                        WHEN EXCLUDED.valor_concluido IS NOT NULL
                             AND (
                                 EXCLUDED.valor_concluido > 0
                                 OR {TABELA_SERVICOS}.valor_concluido IS NULL
                                 OR {TABELA_SERVICOS}.valor_concluido = 0
                             )
                        THEN EXCLUDED.valor_concluido
                        ELSE {TABELA_SERVICOS}.valor_concluido
                    END,
                    valor_nao_concluido = CASE
                        WHEN EXCLUDED.valor_nao_concluido IS NOT NULL
                             AND (
                                 EXCLUDED.valor_nao_concluido > 0
                                 OR {TABELA_SERVICOS}.valor_nao_concluido IS NULL
                                 OR {TABELA_SERVICOS}.valor_nao_concluido = 0
                             )
                        THEN EXCLUDED.valor_nao_concluido
                        ELSE {TABELA_SERVICOS}.valor_nao_concluido
                    END,
                    possui_valor_variavel = ({TABELA_SERVICOS}.possui_valor_variavel OR EXCLUDED.possui_valor_variavel),
                    atualizado_em = EXCLUDED.atualizado_em
                """
            )
        else:
            verbo = "INSERT OR IGNORE INTO" if ignorar_existentes else "INSERT INTO"
            con.execute(
                f"{verbo} {TABELA_SERVICOS} ({cols_sql}) SELECT {cols_sql} FROM _tmp_servicos"
            )
    finally:
        con.unregister("_tmp_servicos")


def _registrar_carga(
    con: duckdb.DuckDBPyConnection,
    *,
    tabela_destino: str,
    arquivo_origem: str,
    aba_origem: str | None,
    ciclo_referencia: str | None,
    total_linhas: int,
    duracao_segundos: float,
) -> None:
    con.execute(
        f"""
        INSERT INTO {TABELA_METADADOS}
            (id_carga, tabela_destino, arquivo_origem, aba_origem, ciclo_referencia, total_linhas, duracao_segundos)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            str(uuid.uuid4())[:12],
            tabela_destino,
            arquivo_origem,
            aba_origem,
            ciclo_referencia,
            int(total_linhas),
            round(float(duracao_segundos), 2),
        ],
    )


def inicializar_banco_corte(
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
    *,
    popular_cadastros_padrao: bool = True,
) -> dict[str, Any]:
    """Garante a existência do banco Corte com schema atualizado e cadastros padrão.

    Quando `popular_cadastros_padrao=True` e as tabelas auxiliares `equipes` ou
    `servicos_valores` estiverem vazias, popula com os cadastros oficiais de
    `cadastros_corte_padrao.py` (sem nenhum dado de morador, 100% LGPD-safe).
    """
    inicio = time.perf_counter()
    destino = Path(caminho_banco).resolve()
    destino.parent.mkdir(parents=True, exist_ok=True)

    equipes_inseridas = 0
    servicos_inseridos = 0
    with _usar_conexao(destino, read_only=False) as con:
        migrations = _aplicar_migrations_pendentes(con)
        if popular_cadastros_padrao:
            qtd_eq = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_EQUIPES}").fetchall()[0][0])
            if qtd_eq == 0 and EQUIPES_CORTE_PADRAO:
                df_eq_padrao = pd.DataFrame(EQUIPES_CORTE_PADRAO)
                _inserir_equipes(con, df_eq_padrao)
                equipes_inseridas = len(df_eq_padrao)
                _registrar_carga(
                    con,
                    tabela_destino=TABELA_EQUIPES,
                    arquivo_origem="cadastros_corte_padrao.py",
                    aba_origem="padrao",
                    ciclo_referencia=None,
                    total_linhas=equipes_inseridas,
                    duracao_segundos=time.perf_counter() - inicio,
                )

            qtd_sv = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_SERVICOS}").fetchall()[0][0])
            if qtd_sv == 0 and SERVICOS_VALORES_CORTE_PADRAO:
                df_sv_padrao = pd.DataFrame(SERVICOS_VALORES_CORTE_PADRAO)
                _inserir_servicos(con, df_sv_padrao)
                servicos_inseridos = len(df_sv_padrao)
                _registrar_carga(
                    con,
                    tabela_destino=TABELA_SERVICOS,
                    arquivo_origem="cadastros_corte_padrao.py",
                    aba_origem="padrao",
                    ciclo_referencia=None,
                    total_linhas=servicos_inseridos,
                    duracao_segundos=time.perf_counter() - inicio,
                )

        con.execute("CHECKPOINT")
        resumo = resumo_banco(con)

    return {
        "caminho_banco": str(destino),
        "migrations_aplicadas": migrations,
        "equipes_inseridas": equipes_inseridas,
        "servicos_inseridos": servicos_inseridos,
        "duracao_segundos": round(time.perf_counter() - inicio, 2),
        "resumo": resumo,
    }


def reconstruir_banco_completo(
    fonte_fechamento: str | Path | BinaryIO | BytesIO,
    *,
    fonte_equipes: str | Path | BinaryIO | BytesIO | None = None,
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
    abas_fechamento: list[str] | None = None,
    aba_equipes: str = "Códigos TOA",
    nome_arquivo_fechamento: str | None = None,
    nome_arquivo_equipes: str | None = None,
    usar_cadastros_padrao_fallback: bool = False,
    valor_improdutiva_fallback: float | None = None,
    motivos_improdutiva_zerados: Sequence[str] | None = None,
    df_equipes_padrao_custom: pd.DataFrame | None = None,
    df_servicos_padrao_custom: pd.DataFrame | None = None,
    garantir_valor_nao_concluido_padrao: float | None = None,
) -> dict[str, Any]:
    """Derruba/recria o banco DuckDB do zero usando `001_schema_inicial.sql` com as 3 tabelas."""
    inicio_total = time.perf_counter()

    # 1. Lê fechamento (abas 07, 8, 9, 10 ou especificadas)
    t0 = time.perf_counter()
    origem_fech_nome = (
        nome_arquivo_fechamento
        or (Path(fonte_fechamento).name if isinstance(fonte_fechamento, (str, Path)) else "upload_fechamento")
    )
    df_fechamento, abas_lidas = ler_abas_fechamento(
        fonte_fechamento,
        abas=abas_fechamento,
        nome_arquivo=origem_fech_nome,
    )
    dur_fech = time.perf_counter() - t0

    # 2. Extrai `servicos_valores` sem duplicidades direto do fechamento
    t1 = time.perf_counter()
    df_servicos = extrair_servicos_valores_do_fechamento(df_fechamento)
    if garantir_valor_nao_concluido_padrao is not None and not df_servicos.empty:
        df_servicos["valor_nao_concluido"] = df_servicos["valor_nao_concluido"].apply(
            lambda v: float(garantir_valor_nao_concluido_padrao)
            if v is None or pd.isna(v)
            else v
        )
    dur_sv = time.perf_counter() - t1

    # 3. Lê `equipes` da aba 'Códigos TOA' (se fornecida)
    df_equipes = pd.DataFrame()
    stats_equipes = {"total_equipes_validas": 0, "ignoradas_sem_codigo": 0, "duplicadas_substituidas": 0}
    dur_eq = 0.0
    origem_eq_nome = None
    if fonte_equipes is not None:
        t2 = time.perf_counter()
        origem_eq_nome = (
            nome_arquivo_equipes
            or (Path(fonte_equipes).name if isinstance(fonte_equipes, (str, Path)) else "upload_equipes")
        )
        df_equipes, stats_equipes = ler_equipes_codigos_toa(fonte_equipes, aba=aba_equipes)
        dur_eq = time.perf_counter() - t2
    elif df_equipes_padrao_custom is not None and not df_equipes_padrao_custom.empty:
        df_equipes = df_equipes_padrao_custom.copy()
        origem_eq_nome = "cadastros_contrato_padrao.py"
        stats_equipes = {
            "total_equipes_validas": len(df_equipes),
            "ignoradas_sem_codigo": 0,
            "duplicadas_substituidas": 0,
        }
    elif usar_cadastros_padrao_fallback and EQUIPES_CORTE_PADRAO:
        df_equipes = pd.DataFrame(EQUIPES_CORTE_PADRAO)
        origem_eq_nome = "cadastros_corte_padrao.py"
        stats_equipes = {
            "total_equipes_validas": len(df_equipes),
            "ignoradas_sem_codigo": 0,
            "duplicadas_substituidas": 0,
        }

    # 4. Grava atomicamente em arquivo temporário e troca com os.replace
    destino = Path(caminho_banco).resolve()
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(dir=destino.parent, prefix=".tmp_duck_", suffix=".duckdb")
    os.close(fd)
    os.unlink(tmp_str)
    tmp_path = Path(tmp_str)
    tmp_wal = Path(f"{tmp_str}.wal")
    destino_wal = Path(f"{destino}.wal")

    try:
        con = duckdb.connect(str(tmp_path), read_only=False)
        try:
            _aplicar_migrations_pendentes(con)
            _inserir_equipes(con, df_equipes)
            if df_servicos_padrao_custom is not None and not df_servicos_padrao_custom.empty:
                _inserir_servicos(con, df_servicos_padrao_custom)
                _inserir_servicos(con, df_servicos, atualizar_existentes=True)
            elif usar_cadastros_padrao_fallback and SERVICOS_VALORES_CORTE_PADRAO:
                _inserir_servicos(con, pd.DataFrame(SERVICOS_VALORES_CORTE_PADRAO))
                _inserir_servicos(con, df_servicos, atualizar_existentes=True)
            else:
                _inserir_servicos(con, df_servicos)
            _inserir_fechamento(
                con,
                df_fechamento,
                valor_improdutiva_fallback=valor_improdutiva_fallback,
                motivos_improdutiva_zerados=motivos_improdutiva_zerados,
            )

            _registrar_carga(
                con,
                tabela_destino=TABELA_FECHAMENTO,
                arquivo_origem=origem_fech_nome,
                aba_origem=", ".join(abas_lidas),
                ciclo_referencia=None,
                total_linhas=len(df_fechamento),
                duracao_segundos=dur_fech,
            )
            _registrar_carga(
                con,
                tabela_destino=TABELA_SERVICOS,
                arquivo_origem=origem_fech_nome,
                aba_origem=", ".join(abas_lidas),
                ciclo_referencia=None,
                total_linhas=len(df_servicos),
                duracao_segundos=dur_sv,
            )
            if origem_eq_nome is not None:
                _registrar_carga(
                    con,
                    tabela_destino=TABELA_EQUIPES,
                    arquivo_origem=origem_eq_nome,
                    aba_origem=aba_equipes,
                    ciclo_referencia=None,
                    total_linhas=len(df_equipes),
                    duracao_segundos=dur_eq,
                )

            con.execute("CHECKPOINT")
            resumo = resumo_banco(con)
        finally:
            con.close()

        if tmp_wal.exists():
            tmp_wal.unlink()
        if destino_wal.exists():
            destino_wal.unlink()
        os.replace(tmp_path, destino)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        if tmp_wal.exists():
            tmp_wal.unlink()
        raise

    tamanho_mb = round(destino.stat().st_size / (1024 * 1024), 2)
    return {
        "caminho_banco": str(destino),
        "abas_fechamento": abas_lidas,
        "total_linhas_fechamento": int(len(df_fechamento)),
        "total_equipes_cadastradas": int(len(df_equipes)),
        "stats_equipes": stats_equipes,
        "total_servicos_valores": int(len(df_servicos)),
        "tamanho_banco_mb": tamanho_mb,
        "duracao_segundos": round(time.perf_counter() - inicio_total, 2),
        "resumo": resumo,
    }


def ciclo_aprovado(con, ciclo: str) -> bool:
    if not con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='fechamento_cliente'").fetchone():
        return False
    return bool(con.execute("SELECT 1 FROM fechamento_cliente WHERE ciclo=? LIMIT 1", [ciclo]).fetchone())


def adicionar_ou_atualizar_ciclo_fechamento(
    fonte_ciclo: str | Path | BinaryIO | BytesIO,
    *,
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
    abas: list[str] | None = None,
    nome_arquivo: str | None = None,
    valor_improdutiva_fallback: float | None = None,
    motivos_improdutiva_zerados: Sequence[str] | None = None,
    garantir_valor_nao_concluido_padrao: float | None = None,
) -> dict[str, Any]:
    """Adiciona (ou substitui) um ou mais ciclos no banco DuckDB preservando o restante do histórico.

    Os novos registros já passam automaticamente a cruzar com `equipes` e `servicos_valores`.
    Quando o arquivo não traz `Valor Item`, o preço vigente em `servicos_valores` é carimbado
    e congelado diretamente na linha (`fechamento.valor_item`) no momento da carga, blindando
    o passado contra edições futuras na tabela de preços.
    Se o novo ciclo trouxer serviços inéditos, eles são adicionados em `servicos_valores`; se um
    serviço já existente vier com novo valor preenchido (`> 0`), a tabela `servicos_valores` é
    atualizada para os próximos ciclos, sem alterar os ciclos passados já carregados.
    """
    inicio = time.perf_counter()
    origem_nome = (
        nome_arquivo
        or (Path(fonte_ciclo).name if isinstance(fonte_ciclo, (str, Path)) else "upload_ciclo")
    )
    df_novo, abas_lidas = ler_abas_fechamento(
        fonte_ciclo,
        abas=abas,
        nome_arquivo=origem_nome,
    )
    ciclos_novos = ordenar_ciclos(df_novo["ciclo"].dropna().unique().tolist())
    chaves_ciclos = [normalizar_chave_texto(c) for c in ciclos_novos]
    df_sv_novos = extrair_servicos_valores_do_fechamento(df_novo)
    if garantir_valor_nao_concluido_padrao is not None and not df_sv_novos.empty:
        df_sv_novos["valor_nao_concluido"] = df_sv_novos["valor_nao_concluido"].apply(
            lambda v: float(garantir_valor_nao_concluido_padrao)
            if v is None or pd.isna(v)
            else v
        )

    with _usar_conexao(caminho_banco, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            for ch in chaves_ciclos:
                if ciclo_aprovado(con, ch):
                    raise ValueError("Ciclo já aprovado. Use o fechamento oficial do cliente para corrigir.")
                con.execute(f"DELETE FROM {TABELA_FECHAMENTO} WHERE _ciclo_norm = ?", [ch])
            # Ao fechar o ciclo, retirar também as prévias operacionais desse período.
            if con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='_corte_diarias'").fetchone():
                for ciclo in ciclos_novos:
                    con.execute("DELETE FROM _corte_auxiliares WHERE ciclo=?", [ciclo])
                    con.execute("DELETE FROM _corte_diarias WHERE ciclo=?", [ciclo])
            _inserir_servicos(con, df_sv_novos, atualizar_existentes=True)
            _inserir_fechamento(
                con,
                df_novo,
                valor_improdutiva_fallback=valor_improdutiva_fallback,
                motivos_improdutiva_zerados=motivos_improdutiva_zerados,
            )
            _registrar_carga(
                con,
                tabela_destino=TABELA_FECHAMENTO,
                arquivo_origem=origem_nome,
                aba_origem=", ".join(abas_lidas),
                ciclo_referencia=", ".join(ciclos_novos),
                total_linhas=len(df_novo),
                duracao_segundos=time.perf_counter() - inicio,
            )
            con.execute("COMMIT")
            con.execute("CHECKPOINT")
            resumo = resumo_banco(con)
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "ciclos_carregados": ciclos_novos,
        "abas_lidas": abas_lidas,
        "linhas_inseridas": int(len(df_novo)),
        "duracao_segundos": round(time.perf_counter() - inicio, 2),
        "resumo": resumo,
    }


def atualizar_equipes_banco(
    fonte_equipes: str | Path | BinaryIO | BytesIO,
    *,
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
    aba: str = "Códigos TOA",
    nome_arquivo: str | None = None,
) -> dict[str, Any]:
    """Substitui a tabela `equipes` a partir de uma nova exportação da aba `'Códigos TOA'`."""
    inicio = time.perf_counter()
    origem_nome = (
        nome_arquivo
        or (Path(fonte_equipes).name if isinstance(fonte_equipes, (str, Path)) else "upload_equipes")
    )
    df_eq, stats = ler_equipes_codigos_toa(fonte_equipes, aba=aba)

    with _usar_conexao(caminho_banco, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(f"DELETE FROM {TABELA_EQUIPES}")
            _inserir_equipes(con, df_eq)
            _registrar_carga(
                con,
                tabela_destino=TABELA_EQUIPES,
                arquivo_origem=origem_nome,
                aba_origem=aba,
                ciclo_referencia=None,
                total_linhas=len(df_eq),
                duracao_segundos=time.perf_counter() - inicio,
            )
            con.execute("COMMIT")
            con.execute("CHECKPOINT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "total_equipes": int(len(df_eq)),
        "stats": stats,
        "duracao_segundos": round(time.perf_counter() - inicio, 2),
    }


def atualizar_valores_servicos_banco(
    registros: list[dict[str, Any]],
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
) -> int:
    """Atualiza `valor_concluido` e `valor_nao_concluido` editados na interface.

    Altera apenas a tabela `servicos_valores` (válido para os próximos ciclos importados
    sem coluna `Valor Item`), sem modificar retroativamente o histórico em `fechamento`.
    """
    atualizados = 0
    with _usar_conexao(caminho_banco, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            for item in registros:
                chave = normalizar_chave_texto(
                    item.get("descricao_servico_norm") or item.get("descricao_servico")
                )
                if not chave:
                    continue
                v_conc = parsear_decimal_br(item.get("valor_concluido"))
                v_nao = parsear_decimal_br(item.get("valor_nao_concluido"))
                con.execute(
                    f"""
                    UPDATE {TABELA_SERVICOS}
                    SET valor_concluido = ?,
                        valor_nao_concluido = ?,
                        atualizado_em = CURRENT_TIMESTAMP
                    WHERE descricao_servico_norm = ?
                    """,
                    [v_conc, v_nao, chave],
                )
                atualizados += 1
            con.execute("COMMIT")
            con.execute("CHECKPOINT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return atualizados


def atualizar_veiculos_equipes_banco(
    alteracoes: list[dict[str, Any]],
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
) -> dict[str, Any]:
    """Atualiza `tipo_veiculo` ('Moto'/'Carro') diretamente na tabela `equipes` do DuckDB.

    Aceita registros contendo `tipo_veiculo` e `codigo_equipe_norm` (preferencial) e/ou
    `colaborador`/`equipe` (fallback por correspondência normalizada sem acentos).
    Retorna quantas equipes foram atualizadas no banco e quais não existem em `equipes`
    (equipes ainda sem cadastro em `'Códigos TOA'`, que podem continuar usando fallback
    em `config.json`).
    """
    atualizadas_codigos: list[str] = []
    nao_encontradas: list[str] = []

    with _usar_conexao(caminho_banco, read_only=False) as con:
        rows_eq = con.execute(
            f"SELECT codigo_equipe_norm, colaborador, tipo_veiculo FROM {TABELA_EQUIPES}"
        ).fetchall()
        por_codigo: dict[str, str] = {str(r[0]): str(r[2]) for r in rows_eq}
        por_nome_norm: dict[str, list[str]] = {}
        for r in rows_eq:
            cod = str(r[0])
            chave_nome = normalizar_chave_texto(r[1])
            if chave_nome:
                por_nome_norm.setdefault(chave_nome, []).append(cod)

        con.execute("BEGIN TRANSACTION")
        try:
            for item in alteracoes:
                veic_raw = item.get("tipo_veiculo")
                veic_limpo = normalizar_veiculo(veic_raw, fallback="")
                if veic_limpo not in {"Moto", "Carro"}:
                    continue

                cod_norm = normalizar_codigo_equipe(item.get("codigo_equipe_norm"))
                nome_ref = str(
                    item.get("colaborador") or item.get("equipe") or cod_norm or ""
                ).strip()

                codigos_alvo: list[str] = []
                if cod_norm and cod_norm in por_codigo:
                    codigos_alvo = [cod_norm]
                else:
                    chave_nome = normalizar_chave_texto(nome_ref)
                    if chave_nome and chave_nome in por_nome_norm:
                        codigos_alvo = list(por_nome_norm[chave_nome])

                if not codigos_alvo:
                    if nome_ref:
                        nao_encontradas.append(nome_ref)
                    continue

                for cod_alvo in codigos_alvo:
                    if por_codigo.get(cod_alvo) == veic_limpo:
                        continue
                    con.execute(
                        f"""
                        UPDATE {TABELA_EQUIPES}
                        SET tipo_veiculo = ?,
                            atualizado_em = CURRENT_TIMESTAMP
                        WHERE codigo_equipe_norm = ?
                        """,
                        [veic_limpo, cod_alvo],
                    )
                    por_codigo[cod_alvo] = veic_limpo
                    atualizadas_codigos.append(cod_alvo)

            con.execute("COMMIT")
            if atualizadas_codigos:
                con.execute("CHECKPOINT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "atualizadas_banco": len(atualizadas_codigos),
        "codigos_atualizados": atualizadas_codigos,
        "nao_encontradas_banco": nao_encontradas,
    }


def sincronizar_mapa_veiculos_para_banco(
    mapa_veiculos: dict[str, str],
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
) -> dict[str, Any]:
    """Aplica sobrescritas manuais de `config.json['mapa_veiculos']` diretamente em `equipes`.

    Retorna o `mapa_restante` contendo apenas equipes que não existem na tabela `equipes`
    (equipes sem cadastro em `'Códigos TOA'`), eliminando divergências entre `config.json`,
    SQL analítico e exportação consolidada.
    """
    if not mapa_veiculos:
        return {
            "atualizadas_banco": 0,
            "codigos_atualizados": [],
            "mapa_restante": {},
        }

    alteracoes = [
        {"colaborador": nome, "tipo_veiculo": veiculo}
        for nome, veiculo in mapa_veiculos.items()
        if str(nome).strip()
    ]
    res = atualizar_veiculos_equipes_banco(alteracoes, caminho_banco=caminho_banco)
    nao_encontradas_set = {normalizar_chave_texto(n) for n in res["nao_encontradas_banco"]}
    mapa_restante = {
        nome: veiculo
        for nome, veiculo in mapa_veiculos.items()
        if normalizar_chave_texto(nome) in nao_encontradas_set
    }
    return {
        "atualizadas_banco": res["atualizadas_banco"],
        "codigos_atualizados": res["codigos_atualizados"],
        "mapa_restante": mapa_restante,
    }


# -----------------------------------------------------------------------------
# Inspeção de Saúde e Metadados do Banco
# -----------------------------------------------------------------------------
def banco_existe_e_valido(caminho_banco: Path | str = BANCO_PADRAO_PATH) -> bool:
    """Verifica se o banco DuckDB existe e possui o schema de 3 tabelas + view enriquecida."""
    destino = Path(caminho_banco)
    if not destino.exists() or not destino.is_file():
        return False
    try:
        with _usar_conexao(destino, read_only=True) as con:
            tabelas = {
                str(r[0])
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables"
                ).fetchall()
            }
            return {TABELA_FECHAMENTO, TABELA_EQUIPES, TABELA_SERVICOS, VIEW_ENRIQUECIDA}.issubset(
                tabelas
            )
    except Exception:
        return False


def obter_metadados_banco(caminho_banco: Path | str = BANCO_PADRAO_PATH) -> dict[str, Any] | None:
    """Retorna metadados consolidados das 3 tabelas e das últimas cargas."""
    destino = Path(caminho_banco)
    if not banco_existe_e_valido(destino):
        return None
    try:
        with _usar_conexao(destino, read_only=True) as con:
            tot_fech = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_FECHAMENTO}").fetchone()[0])
            tot_eq = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_EQUIPES}").fetchone()[0])
            tot_sv = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_SERVICOS}").fetchone()[0])

            cargas_rows = con.execute(
                f"""
                SELECT tabela_destino, arquivo_origem, aba_origem, ciclo_referencia, total_linhas, importado_em
                FROM {TABELA_METADADOS}
                ORDER BY importado_em DESC
                LIMIT 10
                """
            ).fetchall()

            ultima_fech = next((r for r in cargas_rows if r[0] == TABELA_FECHAMENTO), None)
            ultima_eq = next((r for r in cargas_rows if r[0] == TABELA_EQUIPES), None)

            return {
                "caminho_banco": str(destino.resolve()),
                "tamanho_banco_mb": round(destino.stat().st_size / (1024 * 1024), 2),
                "total_linhas": tot_fech,
                "total_equipes_cadastro": tot_eq,
                "total_servicos_valores": tot_sv,
                "arquivo_origem": str(ultima_fech[1]) if ultima_fech else "desconhecido",
                "abas_fechamento": str(ultima_fech[2]) if ultima_fech and ultima_fech[2] else "",
                "importado_em": str(ultima_fech[5])[:19] if ultima_fech else "",
                "arquivo_equipes": str(ultima_eq[1]) if ultima_eq else None,
            }
    except Exception:
        return None


def listar_equipes_banco(fonte: Path | str | duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Lista todas as equipes cadastradas na tabela `equipes`."""
    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT codigo_equipe_norm, codigo_equipe_original, colaborador, funcao, contrato, cidade, tipo_veiculo
            FROM {TABELA_EQUIPES}
            ORDER BY CAST(codigo_equipe_norm AS BIGINT), colaborador
            """
        ).fetchall()
    return [
        {
            "codigo_equipe_norm": str(r[0]),
            "codigo_equipe_original": str(r[1]),
            "colaborador": str(r[2]),
            "funcao": str(r[3]) if r[3] is not None else "",
            "contrato": str(r[4]) if r[4] is not None else "",
            "cidade": str(r[5]) if r[5] is not None else "",
            "tipo_veiculo": str(r[6]),
        }
        for r in rows
    ]


def listar_servicos_valores_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
) -> list[dict[str, Any]]:
    """Lista a tabela `servicos_valores` (sem duplicidades) ordenada por código/descrição."""
    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT descricao_servico_norm, codigo_servico, descricao_servico, tipo_atividade_ref,
                   valor_concluido, valor_nao_concluido, possui_valor_variavel
            FROM {TABELA_SERVICOS}
            ORDER BY descricao_servico
            """
        ).fetchall()
    return [
        {
            "descricao_servico_norm": str(r[0]),
            "codigo_servico": str(r[1]) if r[1] is not None else "",
            "descricao_servico": str(r[2]),
            "tipo_atividade_ref": str(r[3]) if r[3] is not None else "",
            "valor_concluido": float(r[4]) if r[4] is not None else None,
            "valor_nao_concluido": float(r[5]) if r[5] is not None else None,
            "possui_valor_variavel": bool(r[6]),
        }
        for r in rows
    ]


def consultar_pendencias_cadastro_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
) -> dict[str, Any]:
    """Lê `vw_pendencias_cadastro` apontando códigos sem cadastro em `equipes` e serviços sem preço."""
    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT tipo_pendencia, chave_norm, descricao_referencia, total_registros, registros_concluidos
            FROM {VIEW_PENDENCIAS}
            ORDER BY tipo_pendencia, registros_concluidos DESC, total_registros DESC
            """
        ).fetchall()

    equipes_sem_cad = []
    servicos_sem_val = []
    for r in rows:
        item = {
            "chave_norm": str(r[1]),
            "referencia": str(r[2]) if r[2] is not None else "",
            "total_registros": int(r[3]),
            "registros_concluidos": int(r[4]),
        }
        if r[0] == "equipe_sem_cadastro":
            equipes_sem_cad.append(item)
        else:
            servicos_sem_val.append(item)

    return {
        "total_equipes_sem_cadastro": len(equipes_sem_cad),
        "total_servicos_sem_valor": len(servicos_sem_val),
        "equipes_sem_cadastro": equipes_sem_cad[:30],
        "servicos_sem_valor": servicos_sem_val[:30],
    }


# -----------------------------------------------------------------------------
# Consultas Analíticas Determinísticas (Lendo SEMPRE de `vw_fechamento_enriquecido`)
# -----------------------------------------------------------------------------
def _resolver_ciclo_sql(
    con: duckdb.DuckDBPyConnection,
    ciclo: str,
) -> tuple[str | None, str, dict[str, Any]]:
    ciclos_raw = [
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT ciclo FROM {VIEW_ENRIQUECIDA} WHERE ciclo IS NOT NULL"
        ).fetchall()
    ]
    ciclos_ordenados = ordenar_ciclos(ciclos_raw)
    resolucao = resolver_nome_ciclo(ciclo, ciclos_ordenados)
    if not resolucao["encontrado"] or not resolucao["ciclo"]:
        return None, "", resolucao

    nome_canonico = str(resolucao["ciclo"])
    return nome_canonico, normalizar_chave_texto(nome_canonico), resolucao


def listar_ciclos_banco(fonte: Path | str | duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Lista todos os ciclos distintos presentes no banco em ordem cronológica."""
    with _usar_conexao(fonte, read_only=True) as con:
        ciclos = ordenar_ciclos(
            [
                str(r[0])
                for r in con.execute(
                    f"SELECT DISTINCT ciclo FROM {VIEW_ENRIQUECIDA} WHERE ciclo IS NOT NULL"
                ).fetchall()
            ]
        )
    return {
        "total_ciclos": len(ciclos),
        "ciclos": ciclos,
    }


def obter_dias_operacao_por_ciclo_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
) -> dict[str, dict[str, Any]]:
    """Retorna a quantidade de dias de operação (e dias úteis seg-sex) por ciclo em ordem cronológica."""
    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT
                ciclo,
                COUNT(DISTINCT data_atividade) AS dias_operacao,
                COUNT(
                    DISTINCT CASE
                        WHEN DAYOFWEEK(data_atividade) BETWEEN 1 AND 5 THEN data_atividade
                    END
                ) AS dias_uteis_seg_sex,
                MIN(data_atividade) AS data_inicio,
                MAX(data_atividade) AS data_fim
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo IS NOT NULL AND data_atividade IS NOT NULL
            GROUP BY ciclo
            """
        ).fetchall()

    bruto: dict[str, dict[str, Any]] = {}
    for row in rows:
        nome_ciclo = str(row[0])
        bruto[nome_ciclo] = {
            "dias_operacao": int(row[1] or 0),
            "dias_uteis_seg_sex": int(row[2] or 0),
            "data_inicio": row[3].isoformat() if isinstance(row[3], date) else (str(row[3]) if row[3] else None),
            "data_fim": row[4].isoformat() if isinstance(row[4], date) else (str(row[4]) if row[4] else None),
        }

    return {c: bruto[c] for c in ordenar_ciclos(list(bruto.keys()))}


def resumo_banco(fonte: Path | str | duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Retorna indicadores de sanidade do banco de 3 tabelas (100% LGPD-safe)."""
    with _usar_conexao(fonte, read_only=True) as con:
        total_linhas = int(con.execute(f"SELECT COUNT(*) FROM {VIEW_ENRIQUECIDA}").fetchone()[0])

        ciclos = ordenar_ciclos(
            [
                str(r[0])
                for r in con.execute(
                    f"SELECT DISTINCT ciclo FROM {VIEW_ENRIQUECIDA} WHERE ciclo IS NOT NULL"
                ).fetchall()
            ]
        )
        equipes = [
            str(r[0])
            for r in con.execute(
                f"SELECT DISTINCT nome_equipe FROM {VIEW_ENRIQUECIDA} "
                f"WHERE nome_equipe IS NOT NULL ORDER BY nome_equipe"
            ).fetchall()
        ]

        status_rows = con.execute(
            f"SELECT COALESCE(status_atividade, '(Sem status)') AS st, COUNT(*) AS qtd "
            f"FROM {VIEW_ENRIQUECIDA} GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        status_encontrados = {str(r[0]): int(r[1]) for r in status_rows}

        total_linhas_concluidas = int(
            con.execute(
                f"SELECT COUNT(*) FROM {VIEW_ENRIQUECIDA} WHERE status_norm = ?",
                [STATUS_CONCLUIDO_CHAVE],
            ).fetchone()[0]
        )

        pares_unicos = int(
            con.execute(
                f"""
                SELECT COALESCE(SUM(unicas), 0)
                FROM (
                    SELECT ciclo_norm, COUNT(DISTINCT ordem_servico) AS unicas
                    FROM {VIEW_ENRIQUECIDA}
                    WHERE status_norm = ? AND ordem_servico IS NOT NULL
                    GROUP BY ciclo_norm
                )
                """,
                [STATUS_CONCLUIDO_CHAVE],
            ).fetchone()[0]
        )

        tot_eq_cad = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_EQUIPES}").fetchone()[0])
        tot_sv_val = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_SERVICOS}").fetchone()[0])
        row_fin = con.execute(
            f"""
            SELECT
                COALESCE(SUM(valor_final), 0) AS total_valor,
                SUM(CASE WHEN equipe_cadastrada THEN 1 ELSE 0 END) AS linhas_com_equipe
            FROM {VIEW_ENRIQUECIDA}
            """
        ).fetchone()
        valor_total = round(float(row_fin[0]), 2)
        linhas_com_equipe = int(row_fin[1] or 0)

    return {
        "total_linhas": total_linhas,
        "total_ciclos": len(ciclos),
        "ciclos": ciclos,
        "total_equipes": len(equipes),
        "equipes": equipes,
        "total_equipes_cadastradas_sheets": tot_eq_cad,
        "total_servicos_valores": tot_sv_val,
        "taxa_casamento_equipes_pct": round((linhas_com_equipe / total_linhas) * 100, 1)
        if total_linhas > 0
        else 0.0,
        "valor_total_base": valor_total,
        "status_encontrados": status_encontrados,
        "total_linhas_concluidas": total_linhas_concluidas,
        "total_os_concluidas_unicas_por_ciclo": pares_unicos,
        "ha_os_concluidas_duplicadas_no_mesmo_ciclo": total_linhas_concluidas > pares_unicos,
        "diferenca_duplicidades_concluidas": max(total_linhas_concluidas - pares_unicos, 0),
    }


def contar_operadores_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str | None = None,
) -> dict[str, Any]:
    """Conta operadores distintos (já exibindo o nome real do colaborador quando cadastrado)."""
    with _usar_conexao(fonte, read_only=True) as con:
        if ciclo is not None and str(ciclo).strip() != "":
            nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
            if nome_ciclo is None:
                return _erro_ciclo_payload(resolucao)
            rows = con.execute(
                f"""
                SELECT DISTINCT
                    nome_equipe,
                    COALESCE(codigo_equipe_norm, ''),
                    tipo_veiculo,
                    equipe_cadastrada
                FROM {VIEW_ENRIQUECIDA}
                WHERE ciclo_norm = ? AND nome_equipe IS NOT NULL
                ORDER BY nome_equipe
                """,
                [chave_ciclo],
            ).fetchall()
            operadores = [str(r[0]) for r in rows]
            detalhes = [
                {
                    "nome_equipe": str(r[0]),
                    "codigo": str(r[1]),
                    "tipo_veiculo": str(r[2]),
                    "cadastrada": bool(r[3]),
                }
                for r in rows
            ]
            retorno: dict[str, Any] = {
                "encontrado": True,
                "ciclo": nome_ciclo,
                "total_operadores": len(operadores),
                "operadores": operadores,
                "detalhes_operadores": detalhes[:50],
            }
            if resolucao.get("observacao"):
                retorno["observacao_ciclo"] = resolucao["observacao"]
            return retorno

        rows = con.execute(
            f"""
            SELECT DISTINCT
                nome_equipe,
                COALESCE(codigo_equipe_norm, ''),
                tipo_veiculo,
                equipe_cadastrada
            FROM {VIEW_ENRIQUECIDA}
            WHERE nome_equipe IS NOT NULL
            ORDER BY nome_equipe
            """
        ).fetchall()
        operadores = [str(r[0]) for r in rows]
        return {
            "encontrado": True,
            "ciclo": "Todos os ciclos",
            "total_operadores": len(operadores),
            "operadores": operadores,
        }


def contar_os_ciclo_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Conta OS realizadas (Concluído), resumo de status e valor financeiro no ciclo."""
    with _usar_conexao(fonte, read_only=True) as con:
        nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
        if nome_ciclo is None:
            return _erro_ciclo_payload(resolucao)

        row_conc = con.execute(
            f"""
            SELECT
                COUNT(*) AS linhas_concluidas,
                COUNT(DISTINCT ordem_servico) AS os_unicas,
                COALESCE(SUM(CASE WHEN ordem_servico IS NULL THEN 1 ELSE 0 END), 0) AS sem_os,
                COALESCE(SUM(valor_final), 0) AS valor_concluidas
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm = ? AND status_norm = ?
            """,
            [chave_ciclo, STATUS_CONCLUIDO_CHAVE],
        ).fetchone()

        linhas_concluidas = int(row_conc[0])
        os_unicas = int(row_conc[1])
        linhas_sem_os = int(row_conc[2])
        valor_concluidas = round(float(row_conc[3]), 2)

        valor_total_ciclo = round(
            float(
                con.execute(
                    f"SELECT COALESCE(SUM(valor_final), 0) FROM {VIEW_ENRIQUECIDA} WHERE ciclo_norm = ?",
                    [chave_ciclo],
                ).fetchone()[0]
            ),
            2,
        )

        status_rows = con.execute(
            f"""
            SELECT COALESCE(status_atividade, '(Sem status)') AS st, COUNT(*) AS qtd
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm = ?
            GROUP BY 1
            ORDER BY 2 DESC, 1
            """,
            [chave_ciclo],
        ).fetchall()
        resumo_status = {str(r[0]): int(r[1]) for r in status_rows}
        total_registros = sum(resumo_status.values())

    diferenca = max(linhas_concluidas - os_unicas, 0)
    os_realizadas = os_unicas if deduplicar_os else linhas_concluidas

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": nome_ciclo,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "os_realizadas": os_realizadas,
        "os_realizadas_unicas": os_unicas,
        "linhas_concluidas": linhas_concluidas,
        "ha_os_concluidas_repetidas": diferenca > 0,
        "diferenca_duplicidades": diferenca,
        "linhas_concluidas_sem_numero_os": linhas_sem_os,
        "total_registros_ciclo": int(total_registros),
        "valor_total_ciclo": valor_total_ciclo,
        "valor_concluidas": valor_concluidas,
        "resumo_por_status": resumo_status,
    }
    if resolucao.get("observacao"):
        retorno["observacao_ciclo"] = resolucao["observacao"]
    return retorno


def _normalizar_tipo_meta(tipo_meta: str | None) -> str:
    return "faturamento" if str(tipo_meta or "").strip().lower() == "faturamento" else "os"


def _normalizar_valor_meta_banco(valor: Any, tipo_meta_norm: str) -> int | float:
    if tipo_meta_norm == "faturamento":
        return round(float(valor), 2)
    return int(round(float(valor)))


def avaliar_metas_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str,
    metas_config: dict[str, int | float] | None = None,
    mapa_veiculos: dict[str, str] | None = None,
    veiculo_padrao: str = VEICULO_PADRAO,
    deduplicar_os: bool = True,
    tipo_meta: str = "os",
) -> dict[str, Any]:
    """Avalia metas por equipe usando automaticamente o nome e o tipo de veículo da tabela `equipes`."""
    tipo_meta_norm = _normalizar_tipo_meta(tipo_meta)
    eh_fat = tipo_meta_norm == "faturamento"

    with _usar_conexao(fonte, read_only=True) as con:
        nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
        if nome_ciclo is None:
            return _erro_ciclo_payload(resolucao)

        dias_op_row = con.execute(
            f"""
            SELECT COUNT(DISTINCT data_atividade)
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm = ? AND data_atividade IS NOT NULL
            """,
            [chave_ciclo],
        ).fetchone()
        dias_operacao_ciclo = int(dias_op_row[0] or 0)

        linhas_equipes = con.execute(
            f"""
            SELECT
                nome_equipe,
                COALESCE(MIN(codigo_equipe_norm), '') AS codigo_equipe,
                MIN(equipe_original) AS equipe_original,
                MIN(tipo_veiculo) AS tipo_veiculo_banco,
                BOOL_OR(equipe_cadastrada) AS cadastrada,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas,
                COALESCE(SUM(valor_final), 0) AS valor_total,
                COUNT(DISTINCT data_atividade) AS dias_trabalhados,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN data_atividade END) AS dias_com_concluidas,
                MIN(data_atividade) AS primeiro_dia_ativo,
                MAX(data_atividade) AS ultimo_dia_ativo
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm = ? AND nome_equipe IS NOT NULL
            GROUP BY nome_equipe
            ORDER BY nome_equipe
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, chave_ciclo],
        ).fetchall()

    metas: dict[str, int | float] = {
        "Moto": META_MOTO_PADRAO,
        "Carro": META_CARRO_PADRAO,
    }
    if metas_config:
        metas.update(
            {
                k: _normalizar_valor_meta_banco(v, tipo_meta_norm)
                for k, v in metas_config.items()
                if k in metas and v is not None
            }
        )

    mapa_normalizado: dict[str, str] = {}
    if mapa_veiculos:
        for equipe_nome, veiculo in mapa_veiculos.items():
            chave_eq = normalizar_chave_texto(equipe_nome)
            if chave_eq:
                mapa_normalizado[chave_eq] = veiculo

    bateram: list[dict[str, Any]] = []
    nao_bateram: list[dict[str, Any]] = []
    equipes_usando_padrao = 0
    equipes_ciclo_parcial_abaixo_meta = 0
    soma_dias_trabalhados = 0

    for row in linhas_equipes:
        equipe = str(row[0])
        codigo_eq = str(row[1])
        eq_orig = str(row[2]) if row[2] is not None else equipe
        veic_banco = str(row[3]) if row[3] is not None else veiculo_padrao
        cadastrada = bool(row[4])
        linhas_conc = int(row[5])
        os_unicas = int(row[6])
        valor_total = round(float(row[7]), 2)
        dias_trabalhados = int(row[8] or 0)
        dias_com_concluidas = int(row[9] or 0)
        primeiro_dia_ativo = row[10].isoformat() if isinstance(row[10], date) else (str(row[10]) if row[10] else None)
        ultimo_dia_ativo = row[11].isoformat() if isinstance(row[11], date) else (str(row[11]) if row[11] else None)
        soma_dias_trabalhados += dias_trabalhados

        chave_eq = normalizar_chave_texto(equipe)
        chave_orig = normalizar_chave_texto(eq_orig)
        if chave_eq in mapa_normalizado:
            tipo_veiculo = mapa_normalizado[chave_eq]
            usou_padrao = False
        elif chave_orig in mapa_normalizado:
            tipo_veiculo = mapa_normalizado[chave_orig]
            usou_padrao = False
        elif cadastrada:
            tipo_veiculo = veic_banco
            usou_padrao = False
        else:
            tipo_veiculo = veiculo_padrao
            usou_padrao = True
            equipes_usando_padrao += 1

        meta = _normalizar_valor_meta_banco(metas.get(tipo_veiculo, metas["Moto"]), tipo_meta_norm)
        os_realizadas = os_unicas if deduplicar_os else linhas_conc
        realizado_meta = valor_total if eh_fat else os_realizadas

        bateu = realizado_meta >= meta if meta > 0 else True
        percentual = round((realizado_meta / meta) * 100, 2) if meta > 0 else 100.0
        saldo_faltante = round(max(meta - realizado_meta, 0.0), 2) if eh_fat else int(max(meta - os_realizadas, 0))
        excedente = round(max(realizado_meta - meta, 0.0), 2) if eh_fat else int(max(os_realizadas - meta, 0))
        media_diaria_os = round(os_realizadas / dias_trabalhados, 2) if dias_trabalhados > 0 else 0.0
        media_diaria_faturamento = round(valor_total / dias_trabalhados, 2) if dias_trabalhados > 0 else 0.0
        media_referencia = media_diaria_faturamento if eh_fat else media_diaria_os
        projecao_ciclo_cheio = (
            round(media_referencia * dias_operacao_ciclo, 2 if eh_fat else 1)
            if dias_trabalhados > 0 and dias_operacao_ciclo > 0
            else 0.0
        )
        ciclo_parcial = bool(
            dias_operacao_ciclo >= 4 and dias_trabalhados < round(dias_operacao_ciclo * 0.75)
        )
        ritmo_compativel_meta = bool(projecao_ciclo_cheio >= meta) if meta > 0 else True

        item = {
            "equipe": equipe,
            "codigo_equipe": codigo_eq,
            "equipe_cadastrada": cadastrada,
            "tipo_veiculo": tipo_veiculo,
            "usando_veiculo_padrao": usou_padrao,
            "os_realizadas": os_realizadas,
            "os_realizadas_unicas": os_unicas,
            "linhas_concluidas": linhas_conc,
            "realizado_meta": realizado_meta,
            "meta": meta,
            "percentual_atingido": percentual,
            "bateu_meta": bateu,
            "saldo_faltante": saldo_faltante,
            "excedente": excedente,
            "valor_total": valor_total,
            "dias_trabalhados": dias_trabalhados,
            "dias_com_concluidas": dias_com_concluidas,
            "media_diaria_os": media_diaria_os,
            "media_diaria_faturamento": media_diaria_faturamento,
            "primeiro_dia_ativo": primeiro_dia_ativo,
            "ultimo_dia_ativo": ultimo_dia_ativo,
            "projecao_ciclo_cheio": projecao_ciclo_cheio,
            "ciclo_parcial": ciclo_parcial,
            "ritmo_compativel_meta": ritmo_compativel_meta,
        }
        if bateu:
            bateram.append(item)
        else:
            nao_bateram.append(item)
            if ciclo_parcial:
                equipes_ciclo_parcial_abaixo_meta += 1

    chave_desempate = "valor_total" if eh_fat else "os_realizadas"
    bateram.sort(key=lambda x: (-x["percentual_atingido"], -x[chave_desempate], x["equipe"]))
    nao_bateram.sort(key=lambda x: (-x["percentual_atingido"], -x[chave_desempate], x["equipe"]))

    media_dias_trabalhados = (
        round(soma_dias_trabalhados / len(linhas_equipes), 1) if linhas_equipes else 0.0
    )

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": nome_ciclo,
        "tipo_meta": tipo_meta_norm,
        "unidade_meta": "R$" if eh_fat else "OS",
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "metas_aplicadas": metas,
        "veiculo_padrao": veiculo_padrao,
        "dias_operacao_ciclo": dias_operacao_ciclo,
        "media_dias_trabalhados": media_dias_trabalhados,
        "total_equipes": len(linhas_equipes),
        "total_bateram_meta": len(bateram),
        "total_nao_bateram_meta": len(nao_bateram),
        "equipes_ciclo_parcial_abaixo_meta": equipes_ciclo_parcial_abaixo_meta,
        "equipes_usando_veiculo_padrao": equipes_usando_padrao,
        "bateram_meta": bateram,
        "nao_bateram_meta": nao_bateram,
    }
    if resolucao.get("observacao"):
        retorno["observacao_ciclo"] = resolucao["observacao"]
    return retorno


def consultar_faturamento_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str | None = None,
    top_n: int = 10,
) -> dict[str, Any]:
    """Apura faturamento (valor_final) total, por status, por serviço e por equipe."""
    limite = max(1, min(int(top_n), 50))
    with _usar_conexao(fonte, read_only=True) as con:
        where_ciclo = ""
        params: list[Any] = []
        rotulo_ciclo = "Todos os ciclos"
        observacao = None

        if ciclo is not None and str(ciclo).strip() != "":
            nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
            if nome_ciclo is None:
                return _erro_ciclo_payload(resolucao)
            rotulo_ciclo = nome_ciclo
            observacao = resolucao.get("observacao")
            where_ciclo = "WHERE ciclo_norm = ?"
            params = [chave_ciclo]

        tot_row = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_registros,
                COALESCE(SUM(valor_final), 0) AS valor_total,
                COALESCE(SUM(CASE WHEN status_norm = 'concluido' THEN valor_final ELSE 0 END), 0) AS valor_concluido,
                COALESCE(SUM(CASE WHEN status_norm = 'nao concluido' THEN valor_final ELSE 0 END), 0) AS valor_nao_concluido,
                SUM(CASE WHEN NOT registro_com_valor AND status_norm IN ('concluido', 'nao concluido') THEN 1 ELSE 0 END) AS registros_sem_valor
            FROM {VIEW_ENRIQUECIDA}
            {where_ciclo}
            """,
            params,
        ).fetchone()

        serv_rows = con.execute(
            f"""
            SELECT
                COALESCE(descricao_servico, '(Sem descrição)') AS servico,
                COUNT(*) AS qtd_registros,
                COALESCE(SUM(valor_final), 0) AS valor_total
            FROM {VIEW_ENRIQUECIDA}
            {where_ciclo}
            GROUP BY 1
            ORDER BY valor_total DESC, qtd_registros DESC
            LIMIT ?
            """,
            [*params, limite],
        ).fetchall()

        eq_rows = con.execute(
            f"""
            SELECT
                COALESCE(nome_equipe, '(Sem equipe)') AS equipe,
                MIN(tipo_veiculo) AS tipo_veiculo,
                COUNT(*) AS qtd_registros,
                COALESCE(SUM(valor_final), 0) AS valor_total
            FROM {VIEW_ENRIQUECIDA}
            {where_ciclo}
            GROUP BY 1
            ORDER BY valor_total DESC, qtd_registros DESC
            LIMIT ?
            """,
            [*params, limite],
        ).fetchall()

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": rotulo_ciclo,
        "total_registros": int(tot_row[0]),
        "valor_total": round(float(tot_row[1]), 2),
        "valor_concluido": round(float(tot_row[2]), 2),
        "valor_nao_concluido": round(float(tot_row[3]), 2),
        "registros_sem_valor": int(tot_row[4] or 0),
        "top_servicos": [
            {
                "servico": str(r[0]),
                "quantidade": int(r[1]),
                "valor_total": round(float(r[2]), 2),
            }
            for r in serv_rows
        ],
        "top_equipes": [
            {
                "equipe": str(r[0]),
                "tipo_veiculo": str(r[1]) if r[1] else VEICULO_PADRAO,
                "quantidade": int(r[2]),
                "valor_total": round(float(r[3]), 2),
            }
            for r in eq_rows
        ],
    }
    if observacao:
        retorno["observacao_ciclo"] = observacao
    return retorno


def os_por_ciclo_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Retorna OS realizadas (Concluído) e valor financeiro agrupados por ciclo em ordem cronológica."""
    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT
                ciclo,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas,
                COALESCE(SUM(valor_final), 0) AS valor_total
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo IS NOT NULL
            GROUP BY ciclo
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE],
        ).fetchall()

    por_ciclo = {str(r[0]): (int(r[1]), int(r[2]), round(float(r[3]), 2)) for r in rows}
    itens = []
    for ciclo in ordenar_ciclos(list(por_ciclo.keys())):
        linhas_c, unicas_c, valor_c = por_ciclo[ciclo]
        itens.append(
            {
                "ciclo": ciclo,
                "os_realizadas": unicas_c if deduplicar_os else linhas_c,
                "os_realizadas_unicas": unicas_c,
                "linhas_concluidas": linhas_c,
                "valor_total": valor_c,
            }
        )

    return {
        "encontrado": True,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "total_ciclos": len(itens),
        "itens": itens,
    }


def ranking_equipes_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str | None = None,
    top_n: int = 15,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Retorna o ranking das top N equipes por OS realizadas (usando nome real do colaborador)."""
    limite = max(1, min(int(top_n), 100))

    with _usar_conexao(fonte, read_only=True) as con:
        if ciclo is not None and str(ciclo).strip() != "":
            nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
            if nome_ciclo is None:
                return _erro_ciclo_payload(resolucao)
            rotulo_ciclo = nome_ciclo
            rows = con.execute(
                f"""
                SELECT
                    nome_equipe,
                    COUNT(*) AS linhas_concluidas,
                    COUNT(DISTINCT ordem_servico) AS os_unicas,
                    COALESCE(SUM(valor_final), 0) AS valor_total
                FROM {VIEW_ENRIQUECIDA}
                WHERE ciclo_norm = ? AND status_norm = ? AND nome_equipe IS NOT NULL
                GROUP BY nome_equipe
                """,
                [chave_ciclo, STATUS_CONCLUIDO_CHAVE],
            ).fetchall()
        else:
            rotulo_ciclo = "Todos os ciclos"
            rows = con.execute(
                f"""
                SELECT
                    nome_equipe,
                    CAST(SUM(linhas_c) AS BIGINT) AS linhas_concluidas,
                    CAST(SUM(unicas_c) AS BIGINT) AS os_unicas,
                    COALESCE(SUM(valor_c), 0) AS valor_total
                FROM (
                    SELECT
                        nome_equipe,
                        ciclo_norm,
                        COUNT(*) AS linhas_c,
                        COUNT(DISTINCT ordem_servico) AS unicas_c,
                        COALESCE(SUM(valor_final), 0) AS valor_c
                    FROM {VIEW_ENRIQUECIDA}
                    WHERE status_norm = ? AND nome_equipe IS NOT NULL
                    GROUP BY nome_equipe, ciclo_norm
                )
                GROUP BY nome_equipe
                """,
                [STATUS_CONCLUIDO_CHAVE],
            ).fetchall()

    itens = []
    for row in rows:
        linhas_c = int(row[1])
        unicas_c = int(row[2])
        itens.append(
            {
                "equipe": str(row[0]),
                "os_realizadas": unicas_c if deduplicar_os else linhas_c,
                "os_realizadas_unicas": unicas_c,
                "linhas_concluidas": linhas_c,
                "valor_total": round(float(row[3]), 2),
            }
        )

    itens.sort(key=lambda x: (-x["os_realizadas"], x["equipe"]))
    return {
        "encontrado": True,
        "ciclo": rotulo_ciclo,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "total_equipes": len(itens),
        "itens": itens[:limite],
    }


def agrupar_por_dimensao_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    dimensao: str,
    ciclo: str | None = None,
    *,
    apenas_concluidas: bool = True,
    top_n: int = 15,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Agrupa registros ou OS concluídas por uma dimensão analítica segura da whitelist."""
    dim = normalizar_chave_texto(dimensao).replace(" ", "_")
    if dim not in DIMENSOES_GRAFICO_PERMITIDAS:
        return {
            "encontrado": False,
            "erro": (
                f"Dimensão '{dimensao}' não permitida. "
                f"Opções válidas: {', '.join(DIMENSOES_GRAFICO_PERMITIDAS)}."
            ),
        }

    # Para motivo_nao_execucao, usa automaticamente a versão efetiva (padronizada + fallback)
    coluna_view = "motivo_nao_execucao_efetivo" if dim == "motivo_nao_execucao" else dim
    limite = max(1, min(int(top_n), 50))
    col_sql = _identificador_sql_seguro(coluna_view)

    with _usar_conexao(fonte, read_only=True) as con:
        colunas_existentes = {
            str(r[0]) for r in con.execute(f"DESCRIBE {VIEW_ENRIQUECIDA}").fetchall()
        }
        if coluna_view not in colunas_existentes:
            return {
                "encontrado": False,
                "erro": f"A coluna '{dim}' não está disponível na view analítica.",
            }

        filtros = [f"{col_sql} IS NOT NULL", f"TRIM(CAST({col_sql} AS VARCHAR)) <> ''"]
        params: list[Any] = []

        if ciclo is not None and str(ciclo).strip() != "":
            nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
            if nome_ciclo is None:
                return _erro_ciclo_payload(resolucao)
            rotulo_ciclo = nome_ciclo
            filtros.append("ciclo_norm = ?")
            params.append(chave_ciclo)
        else:
            rotulo_ciclo = "Todos os ciclos"

        if apenas_concluidas:
            filtros.append("status_norm = ?")
            params.append(STATUS_CONCLUIDO_CHAVE)

        where_sql = " AND ".join(filtros)

        if apenas_concluidas and deduplicar_os:
            rows = con.execute(
                f"""
                SELECT
                    categoria,
                    CAST(SUM(unicas_c) AS BIGINT) AS qtd
                FROM (
                    SELECT
                        TRIM(CAST({col_sql} AS VARCHAR)) AS categoria,
                        ciclo_norm,
                        COUNT(DISTINCT ordem_servico) AS unicas_c
                    FROM {VIEW_ENRIQUECIDA}
                    WHERE {where_sql} AND ordem_servico IS NOT NULL
                    GROUP BY 1, 2
                )
                GROUP BY categoria
                ORDER BY qtd DESC, categoria ASC
                """,
                params,
            ).fetchall()
        else:
            rows = con.execute(
                f"""
                SELECT
                    TRIM(CAST({col_sql} AS VARCHAR)) AS categoria,
                    COUNT(*) AS qtd
                FROM {VIEW_ENRIQUECIDA}
                WHERE {where_sql}
                GROUP BY 1
                ORDER BY qtd DESC, categoria ASC
                """,
                params,
            ).fetchall()

    total = sum(int(r[1]) for r in rows)
    itens = [
        {
            "categoria": str(r[0]),
            "quantidade": int(r[1]),
            "percentual": round((int(r[1]) / total) * 100, 2) if total > 0 else 0.0,
        }
        for r in rows[:limite]
    ]

    return {
        "encontrado": True,
        "dimensao": dim,
        "ciclo": rotulo_ciclo,
        "apenas_concluidas": apenas_concluidas,
        "total_registros": int(total),
        "total_categorias": len(rows),
        "itens": itens,
    }


def _view_possui_colunas_tempos_sla(con: duckdb.DuckDBPyConnection) -> bool:
    """Verifica se a migration 002 (tempos, SLA e dia da semana) já foi aplicada na view."""
    cols = {str(r[0]) for r in con.execute(f"DESCRIBE {VIEW_ENRIQUECIDA}").fetchall()}
    return {"duracao_minutos", "deslocamento_minutos", "dentro_do_sla", "dia_semana", "dia_semana_num"}.issubset(cols)


def consultar_tempos_e_sla_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str | None = None,
    tipo_veiculo: str | None = None,
) -> dict[str, Any]:
    """Apura tempos padronizados (duração e deslocamento em min), cumprimento de SLA e dia da semana."""
    with _usar_conexao(fonte, read_only=True) as con:
        if not _view_possui_colunas_tempos_sla(con):
            return {
                "encontrado": False,
                "erro": (
                    "As colunas padronizadas de tempos e SLA ainda não estão presentes na view. "
                    "Aplique a migration `002_tempos_e_sla.sql` para habilitar este indicador."
                ),
            }

        filtros: list[str] = []
        params: list[Any] = []
        rotulo_ciclo = "Todos os ciclos"
        observacao = None

        if ciclo is not None and str(ciclo).strip() != "":
            nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
            if nome_ciclo is None:
                return _erro_ciclo_payload(resolucao)
            rotulo_ciclo = nome_ciclo
            observacao = resolucao.get("observacao")
            filtros.append("ciclo_norm = ?")
            params.append(chave_ciclo)

        veiculo_filtro: str | None = None
        if tipo_veiculo is not None and str(tipo_veiculo).strip() != "":
            veic_norm = normalizar_veiculo(tipo_veiculo, fallback="")
            if veic_norm not in {"Moto", "Carro"}:
                return {
                    "encontrado": False,
                    "erro": f"Tipo de veículo inválido: '{tipo_veiculo}'. Use 'Moto' ou 'Carro'.",
                }
            veiculo_filtro = veic_norm
            filtros.append("tipo_veiculo = ?")
            params.append(veic_norm)

        where_sql = f"WHERE {' AND '.join(filtros)}" if filtros else ""

        resumo_row = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_registros,
                COUNT(duracao_minutos) AS registros_com_duracao,
                ROUND(AVG(duracao_minutos), 2) AS duracao_media_min,
                ROUND(MEDIAN(duracao_minutos), 2) AS duracao_mediana_min,
                ROUND(MIN(duracao_minutos), 2) AS duracao_min_min,
                ROUND(MAX(duracao_minutos), 2) AS duracao_max_min,
                COUNT(deslocamento_minutos) AS registros_com_deslocamento,
                ROUND(AVG(deslocamento_minutos), 2) AS deslocamento_medio_min,
                ROUND(MEDIAN(deslocamento_minutos), 2) AS deslocamento_mediano_min,
                ROUND(MIN(deslocamento_minutos), 2) AS deslocamento_min_min,
                ROUND(MAX(deslocamento_minutos), 2) AS deslocamento_max_min,
                COUNT(dentro_do_sla) AS total_avaliados_sla,
                COALESCE(SUM(CASE WHEN dentro_do_sla THEN 1 ELSE 0 END), 0) AS total_dentro_sla,
                COALESCE(SUM(CASE WHEN dentro_do_sla = FALSE THEN 1 ELSE 0 END), 0) AS total_fora_sla,
                COALESCE(SUM(CASE WHEN precisao_sla = 'timestamp' THEN 1 ELSE 0 END), 0) AS avaliados_por_timestamp,
                COALESCE(SUM(CASE WHEN precisao_sla = 'data' THEN 1 ELSE 0 END), 0) AS avaliados_por_data
            FROM {VIEW_ENRIQUECIDA}
            {where_sql}
            """,
            params,
        ).fetchone()

        veic_rows = con.execute(
            f"""
            SELECT
                tipo_veiculo,
                COUNT(*) AS total_registros,
                ROUND(AVG(duracao_minutos), 2) AS duracao_media_min,
                ROUND(AVG(deslocamento_minutos), 2) AS deslocamento_medio_min,
                COUNT(dentro_do_sla) AS avaliados_sla,
                COALESCE(SUM(CASE WHEN dentro_do_sla THEN 1 ELSE 0 END), 0) AS dentro_sla
            FROM {VIEW_ENRIQUECIDA}
            {where_sql}
            GROUP BY tipo_veiculo
            ORDER BY tipo_veiculo
            """,
            params,
        ).fetchall()

        dia_rows = con.execute(
            f"""
            SELECT
                dia_semana_num,
                dia_semana,
                COUNT(*) AS total_registros,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas_concluidas,
                COUNT(DISTINCT data_atividade) AS datas_distintas,
                ROUND(AVG(duracao_minutos), 2) AS duracao_media_min,
                ROUND(AVG(deslocamento_minutos), 2) AS deslocamento_medio_min,
                COUNT(dentro_do_sla) AS avaliados_sla,
                COALESCE(SUM(CASE WHEN dentro_do_sla THEN 1 ELSE 0 END), 0) AS dentro_sla
            FROM {VIEW_ENRIQUECIDA}
            {where_sql}
            GROUP BY dia_semana_num, dia_semana
            ORDER BY dia_semana_num NULLS LAST
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, *params],
        ).fetchall()

    total_reg = int(resumo_row[0] or 0)
    avaliados_sla = int(resumo_row[11] or 0)
    dentro_sla = int(resumo_row[12] or 0)
    fora_sla = int(resumo_row[13] or 0)
    sem_dados_sla = max(total_reg - avaliados_sla, 0)
    taxa_sla = round((dentro_sla / avaliados_sla) * 100, 2) if avaliados_sla > 0 else None

    por_veiculo = []
    for r in veic_rows:
        av = int(r[4] or 0)
        den = int(r[5] or 0)
        por_veiculo.append(
            {
                "tipo_veiculo": str(r[0]),
                "total_registros": int(r[1]),
                "duracao_media_minutos": float(r[2]) if r[2] is not None else None,
                "deslocamento_medio_minutos": float(r[3]) if r[3] is not None else None,
                "avaliados_sla": av,
                "dentro_do_sla": den,
                "taxa_dentro_sla_pct": round((den / av) * 100, 2) if av > 0 else None,
            }
        )

    por_dia_semana = []
    for r in dia_rows:
        if r[1] is None:
            continue
        av = int(r[8] or 0)
        den = int(r[9] or 0)
        datas_dist = int(r[5] or 0)
        os_conc = int(r[4] or 0)
        por_dia_semana.append(
            {
                "dia_semana_num": int(r[0]),
                "dia_semana": str(r[1]),
                "total_registros": int(r[2]),
                "linhas_concluidas": int(r[3]),
                "os_concluidas_unicas": os_conc,
                "datas_distintas": datas_dist,
                "media_os_por_data": round(os_conc / datas_dist, 1) if datas_dist > 0 else 0.0,
                "duracao_media_minutos": float(r[6]) if r[6] is not None else None,
                "deslocamento_medio_minutos": float(r[7]) if r[7] is not None else None,
                "avaliados_sla": av,
                "taxa_dentro_sla_pct": round((den / av) * 100, 2) if av > 0 else None,
            }
        )

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": rotulo_ciclo,
        "tipo_veiculo_filtro": veiculo_filtro,
        "total_registros": total_reg,
        "tempos": {
            "registros_com_duracao": int(resumo_row[1] or 0),
            "duracao_media_minutos": float(resumo_row[2]) if resumo_row[2] is not None else None,
            "duracao_mediana_minutos": float(resumo_row[3]) if resumo_row[3] is not None else None,
            "duracao_min_minutos": float(resumo_row[4]) if resumo_row[4] is not None else None,
            "duracao_max_minutos": float(resumo_row[5]) if resumo_row[5] is not None else None,
            "registros_com_deslocamento": int(resumo_row[6] or 0),
            "deslocamento_medio_minutos": float(resumo_row[7]) if resumo_row[7] is not None else None,
            "deslocamento_mediano_minutos": float(resumo_row[8]) if resumo_row[8] is not None else None,
            "deslocamento_min_minutos": float(resumo_row[9]) if resumo_row[9] is not None else None,
            "deslocamento_max_minutos": float(resumo_row[10]) if resumo_row[10] is not None else None,
        },
        "sla": {
            "total_avaliados_sla": avaliados_sla,
            "sem_dados_sla": sem_dados_sla,
            "cobertura_sla_pct": round((avaliados_sla / total_reg) * 100, 2) if total_reg > 0 else 0.0,
            "dentro_do_sla": dentro_sla,
            "fora_do_sla": fora_sla,
            "taxa_dentro_sla_pct": taxa_sla,
            "avaliados_por_timestamp": int(resumo_row[14] or 0),
            "avaliados_por_data": int(resumo_row[15] or 0),
        },
        "por_veiculo": por_veiculo,
        "por_dia_semana": por_dia_semana,
    }
    if observacao:
        retorno["observacao_ciclo"] = observacao
    return retorno


def consultar_ritmo_diario_equipes_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo: str | None = None,
    equipe: str | None = None,
    *,
    metas_config: dict[str, int | float] | None = None,
    mapa_veiculos: dict[str, str] | None = None,
    veiculo_padrao: str = VEICULO_PADRAO,
    deduplicar_os: bool = True,
    top_n: int = 30,
    ordenar_por: str = "media_diaria_os",
    tipo_meta: str = "os",
) -> dict[str, Any]:
    """Calcula dias trabalhados, média diária de OS/R$, projeção de ciclo cheio e tempos/SLA por equipe.

    Permite diferenciar baixa performance real de férias, afastamentos ou admissões recentes.
    - Se `equipe` for informada e `ciclo` for omitido: traz o histórico daquela equipe em cada ciclo.
    - Se `ciclo` for informado: compara todas as equipes (ou a equipe filtrada) dentro daquele ciclo.
    """
    tipo_meta_norm = _normalizar_tipo_meta(tipo_meta)
    eh_fat = tipo_meta_norm == "faturamento"
    limite = max(1, min(int(top_n), 150))
    metas: dict[str, int | float] = {
        "Moto": META_MOTO_PADRAO,
        "Carro": META_CARRO_PADRAO,
    }
    if metas_config:
        metas.update(
            {
                k: _normalizar_valor_meta_banco(v, tipo_meta_norm)
                for k, v in metas_config.items()
                if k in metas and v is not None
            }
        )

    mapa_normalizado: dict[str, str] = {}
    if mapa_veiculos:
        for eq_nome, veic in mapa_veiculos.items():
            chave_eq = normalizar_chave_texto(eq_nome)
            if chave_eq:
                mapa_normalizado[chave_eq] = veic

    with _usar_conexao(fonte, read_only=True) as con:
        tem_tempos_sla = _view_possui_colunas_tempos_sla(con)
        filtros: list[str] = ["nome_equipe IS NOT NULL"]
        params_where: list[Any] = []
        rotulo_ciclo = "Todos os ciclos"
        observacao = None

        if ciclo is not None and str(ciclo).strip() != "":
            nome_ciclo, chave_ciclo, resolucao = _resolver_ciclo_sql(con, ciclo)
            if nome_ciclo is None:
                return _erro_ciclo_payload(resolucao)
            rotulo_ciclo = nome_ciclo
            observacao = resolucao.get("observacao")
            filtros.append("ciclo_norm = ?")
            params_where.append(chave_ciclo)

        if equipe is not None and str(equipe).strip() != "":
            termo_eq = normalizar_chave_texto(equipe)
            cod_eq_busca = normalizar_codigo_equipe(equipe)
            if cod_eq_busca and re.fullmatch(r"\d+", termo_eq):
                filtros.append(
                    "(codigo_equipe_norm = ? OR LOWER(strip_accents(nome_equipe)) LIKE ?)"
                )
                params_where.extend([cod_eq_busca, f"%{termo_eq}%"])
            else:
                filtros.append(
                    "(LOWER(strip_accents(nome_equipe)) LIKE ? OR LOWER(strip_accents(COALESCE(equipe_original, ''))) LIKE ?)"
                )
                params_where.extend([f"%{termo_eq}%", f"%{termo_eq}%"])

        where_sql = " AND ".join(filtros)

        # Dias de operação de cada ciclo (denominador para detectar ciclo parcial e projeção)
        dias_ciclo_rows = con.execute(
            f"""
            SELECT ciclo, COUNT(DISTINCT data_atividade) AS dias_op
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo IS NOT NULL AND data_atividade IS NOT NULL
            GROUP BY ciclo
            """
        ).fetchall()
        dias_por_ciclo = {str(r[0]): int(r[1] or 0) for r in dias_ciclo_rows}

        cols_tempos_sql = (
            """
                ROUND(AVG(duracao_minutos), 2) AS duracao_media_min,
                ROUND(AVG(deslocamento_minutos), 2) AS deslocamento_medio_min,
                COUNT(dentro_do_sla) AS avaliados_sla,
                COALESCE(SUM(CASE WHEN dentro_do_sla THEN 1 ELSE 0 END), 0) AS dentro_sla
            """
            if tem_tempos_sla
            else """
                CAST(NULL AS DOUBLE) AS duracao_media_min,
                CAST(NULL AS DOUBLE) AS deslocamento_medio_min,
                CAST(0 AS BIGINT) AS avaliados_sla,
                CAST(0 AS BIGINT) AS dentro_sla
            """
        )

        rows = con.execute(
            f"""
            SELECT
                ciclo,
                nome_equipe,
                COALESCE(MIN(codigo_equipe_norm), '') AS codigo_equipe,
                MIN(equipe_original) AS equipe_original,
                MIN(tipo_veiculo) AS tipo_veiculo_banco,
                BOOL_OR(equipe_cadastrada) AS cadastrada,
                COUNT(*) AS total_registros,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas,
                COUNT(DISTINCT data_atividade) AS dias_trabalhados,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN data_atividade END) AS dias_com_concluidas,
                MIN(data_atividade) AS primeiro_dia_ativo,
                MAX(data_atividade) AS ultimo_dia_ativo,
                COALESCE(SUM(valor_final), 0) AS valor_total,
                {cols_tempos_sql}
            FROM {VIEW_ENRIQUECIDA}
            WHERE {where_sql}
            GROUP BY ciclo, nome_equipe
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, *params_where],
        ).fetchall()

    ordem_ciclos = {c: i for i, c in enumerate(ordenar_ciclos(list(dias_por_ciclo.keys())))}

    itens: list[dict[str, Any]] = []
    for r in rows:
        ciclo_row = str(r[0])
        nome_eq = str(r[1])
        cod_eq = str(r[2])
        eq_orig = str(r[3]) if r[3] is not None else nome_eq
        veic_banco = str(r[4]) if r[4] is not None else veiculo_padrao
        cadastrada = bool(r[5])
        total_reg = int(r[6])
        linhas_conc = int(r[7])
        os_unicas = int(r[8])
        dias_trab = int(r[9] or 0)
        dias_conc = int(r[10] or 0)
        primeiro_dia = r[11].isoformat() if isinstance(r[11], date) else (str(r[11]) if r[11] else None)
        ultimo_dia = r[12].isoformat() if isinstance(r[12], date) else (str(r[12]) if r[12] else None)
        valor_total = round(float(r[13]), 2)
        dur_media = float(r[14]) if r[14] is not None else None
        desl_medio = float(r[15]) if r[15] is not None else None
        av_sla = int(r[16] or 0)
        den_sla = int(r[17] or 0)

        chave_eq = normalizar_chave_texto(nome_eq)
        chave_orig = normalizar_chave_texto(eq_orig)
        if chave_eq in mapa_normalizado:
            tipo_veiculo = mapa_normalizado[chave_eq]
        elif chave_orig in mapa_normalizado:
            tipo_veiculo = mapa_normalizado[chave_orig]
        elif cadastrada:
            tipo_veiculo = veic_banco
        else:
            tipo_veiculo = veiculo_padrao

        meta = _normalizar_valor_meta_banco(metas.get(tipo_veiculo, metas["Moto"]), tipo_meta_norm)
        os_realizadas = os_unicas if deduplicar_os else linhas_conc
        dias_op = dias_por_ciclo.get(ciclo_row, 0)
        media_diaria = round(os_realizadas / dias_trab, 2) if dias_trab > 0 else 0.0
        media_diaria_fat = round(valor_total / dias_trab, 2) if dias_trab > 0 else 0.0
        participacao_dias_pct = round((dias_trab / dias_op) * 100, 1) if dias_op > 0 else 0.0
        media_ref = media_diaria_fat if eh_fat else media_diaria
        realizado_ref = valor_total if eh_fat else os_realizadas
        projecao_cheio = (
            round(media_ref * dias_op, 2 if eh_fat else 1)
            if dias_trab > 0 and dias_op > 0
            else 0.0
        )
        ciclo_parcial = bool(dias_op >= 4 and dias_trab < round(dias_op * 0.75))
        bateu_meta = realizado_ref >= meta if meta > 0 else True
        ritmo_compativel = bool(projecao_cheio >= meta) if meta > 0 else True

        if bateu_meta:
            diagnostico = "Bateu a meta"
        elif ciclo_parcial and ritmo_compativel:
            diagnostico = "Ciclo parcial com ritmo diário compatível com a meta (possível férias/afastamento/admissão)"
        elif ciclo_parcial:
            diagnostico = "Ciclo parcial e ritmo diário abaixo da meta"
        else:
            diagnostico = "Ciclo regular com ritmo diário abaixo da meta"

        itens.append(
            {
                "ciclo": ciclo_row,
                "equipe": nome_eq,
                "codigo_equipe": cod_eq,
                "tipo_veiculo": tipo_veiculo,
                "meta": meta,
                "os_realizadas": os_realizadas,
                "total_registros": total_reg,
                "dias_trabalhados": dias_trab,
                "dias_com_concluidas": dias_conc,
                "dias_operacao_ciclo": dias_op,
                "participacao_dias_pct": participacao_dias_pct,
                "media_diaria_os": media_diaria,
                "media_diaria_faturamento": media_diaria_fat,
                "projecao_ciclo_cheio": projecao_cheio,
                "bateu_meta": bateu_meta,
                "ciclo_parcial": ciclo_parcial,
                "ritmo_compativel_meta": ritmo_compativel,
                "diagnostico_ritmo": diagnostico,
                "primeiro_dia_ativo": primeiro_dia,
                "ultimo_dia_ativo": ultimo_dia,
                "valor_total": valor_total,
                "duracao_media_minutos": dur_media,
                "deslocamento_medio_minutos": desl_medio,
                "taxa_dentro_sla_pct": round((den_sla / av_sla) * 100, 2) if av_sla > 0 else None,
            }
        )

    chave_ord = normalizar_chave_texto(ordenar_por).replace(" ", "_")
    if equipe and not ciclo:
        itens.sort(key=lambda x: (ordem_ciclos.get(x["ciclo"], 9999), x["equipe"]))
    elif chave_ord == "dias_trabalhados_asc":
        itens.sort(key=lambda x: (x["dias_trabalhados"], -x["media_diaria_os"], x["equipe"]))
    elif chave_ord == "dias_trabalhados_desc":
        itens.sort(key=lambda x: (-x["dias_trabalhados"], -x["media_diaria_os"], x["equipe"]))
    elif chave_ord == "os_realizadas":
        itens.sort(key=lambda x: (-x["os_realizadas"], -x["media_diaria_os"], x["equipe"]))
    elif eh_fat:
        itens.sort(key=lambda x: (-x["media_diaria_faturamento"], -x["valor_total"], x["equipe"]))
    else:
        itens.sort(key=lambda x: (-x["media_diaria_os"], -x["os_realizadas"], x["equipe"]))

    total_parciais = sum(1 for i in itens if i["ciclo_parcial"])
    parciais_ritmo_ok = sum(
        1 for i in itens if (not i["bateu_meta"]) and i["ciclo_parcial"] and i["ritmo_compativel_meta"]
    )
    media_geral_diaria = (
        round(sum(i["media_diaria_os"] for i in itens) / len(itens), 2) if itens else 0.0
    )
    media_geral_diaria_fat = (
        round(sum(i["media_diaria_faturamento"] for i in itens) / len(itens), 2) if itens else 0.0
    )
    media_geral_dias = (
        round(sum(i["dias_trabalhados"] for i in itens) / len(itens), 1) if itens else 0.0
    )

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": rotulo_ciclo,
        "tipo_meta": tipo_meta_norm,
        "equipe_filtro": equipe.strip() if isinstance(equipe, str) and equipe.strip() else None,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "total_registros_equipe_ciclo": len(itens),
        "media_dias_trabalhados": media_geral_dias,
        "media_diaria_os_geral": media_geral_diaria,
        "media_diaria_faturamento_geral": media_geral_diaria_fat,
        "total_ciclo_parcial": total_parciais,
        "nao_bateram_mas_ritmo_ok_ciclo_parcial": parciais_ritmo_ok,
        "itens": itens[:limite],
    }
    if observacao:
        retorno["observacao_ciclo"] = observacao
    return retorno


def _variacao_percentual(base: float, atual: float) -> float | None:
    """Calcula variação percentual segura entre `base` e `atual` (retorna None se base == 0 e atual != 0)."""
    if base == 0:
        return 0.0 if atual == 0 else None
    return round(((atual - base) / base) * 100.0, 2)


def comparar_ciclos_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    ciclo_base: str | None = None,
    ciclo_comparado: str | None = None,
    *,
    top_n: int = 10,
    deduplicar_os: bool = True,
    tipo_veiculo: str | None = None,
    apenas_equipes_em_ambos_ciclos: bool = True,
) -> dict[str, Any]:
    """Compara dois ciclos de fechamento (produção, faturamento, improdutividade e equipes).

    - Se `ciclo_base` e `ciclo_comparado` forem omitidos, compara automaticamente o
      penúltimo ciclo com o último ciclo (em ordem cronológica).
    - Identifica quem mais subiu e quem mais caiu em produção (OS) e em faturamento (R$),
      além da variação da taxa de improdutividade (em pontos percentuais, p.p.) por equipe,
      por veículo e por motivo de não execução.
    - Por padrão (`apenas_equipes_em_ambos_ciclos=True`), os rankings de altas e quedas
      comparam equipes ativas nos dois ciclos (evitando distorção por admissões/saídas),
      listando separadamente `equipes_novas` e `equipes_ausentes_no_comparado`.
    """
    limite = max(1, min(int(top_n), 50))

    veiculo_filtro: str | None = None
    if tipo_veiculo is not None and str(tipo_veiculo).strip() != "":
        veic_norm = normalizar_veiculo(tipo_veiculo, fallback="")
        if veic_norm not in {"Moto", "Carro"}:
            return {
                "encontrado": False,
                "erro": f"Tipo de veículo inválido: '{tipo_veiculo}'. Use 'Moto' ou 'Carro'.",
            }
        veiculo_filtro = veic_norm

    with _usar_conexao(fonte, read_only=True) as con:
        ciclos_ord = ordenar_ciclos(
            [
                str(r[0])
                for r in con.execute(
                    f"SELECT DISTINCT ciclo FROM {VIEW_ENRIQUECIDA} WHERE ciclo IS NOT NULL"
                ).fetchall()
            ]
        )
        if len(ciclos_ord) < 2:
            return {
                "encontrado": False,
                "erro": (
                    "São necessários pelo menos 2 ciclos carregados no banco para realizar "
                    "uma análise comparativa."
                ),
                "ciclos_disponiveis": ciclos_ord,
            }

        observacoes: list[str] = []
        base_informado = ciclo_base is not None and str(ciclo_base).strip() != ""
        comp_informado = ciclo_comparado is not None and str(ciclo_comparado).strip() != ""

        if not base_informado and not comp_informado:
            nome_base = ciclos_ord[-2]
            chave_base = normalizar_chave_texto(nome_base)
            nome_comp = ciclos_ord[-1]
            chave_comp = normalizar_chave_texto(nome_comp)
            observacoes.append(
                f"Comparando automaticamente os dois ciclos mais recentes: {nome_base} → {nome_comp}."
            )
        else:
            if comp_informado:
                nome_comp, chave_comp, res_comp = _resolver_ciclo_sql(con, str(ciclo_comparado))
                if nome_comp is None:
                    return _erro_ciclo_payload(res_comp)
                if res_comp.get("observacao"):
                    observacoes.append(f"Ciclo comparado: {res_comp['observacao']}")
            else:
                nome_comp, chave_comp = None, ""

            if base_informado:
                nome_base, chave_base, res_base = _resolver_ciclo_sql(con, str(ciclo_base))
                if nome_base is None:
                    return _erro_ciclo_payload(res_base)
                if res_base.get("observacao"):
                    observacoes.append(f"Ciclo base: {res_base['observacao']}")
            else:
                # Só `ciclo_comparado` foi informado -> usa o ciclo imediatamente anterior
                idx_comp = ciclos_ord.index(str(nome_comp))
                if idx_comp == 0:
                    return {
                        "encontrado": False,
                        "erro": (
                            f"Não há ciclo anterior a '{nome_comp}' para usar como base de comparação. "
                            "Informe explicitamente `ciclo_base` e `ciclo_comparado`."
                        ),
                        "ciclos_disponiveis": ciclos_ord,
                    }
                nome_base = ciclos_ord[idx_comp - 1]
                chave_base = normalizar_chave_texto(nome_base)
                observacoes.append(
                    f"Ciclo base inferido automaticamente como imediatamente anterior a {nome_comp}: {nome_base}."
                )

            if nome_comp is None:
                # Só `ciclo_base` foi informado -> usa o ciclo imediatamente posterior
                idx_base = ciclos_ord.index(str(nome_base))
                if idx_base >= len(ciclos_ord) - 1:
                    return {
                        "encontrado": False,
                        "erro": (
                            f"Não há ciclo posterior a '{nome_base}' para comparar. "
                            "Informe explicitamente os dois ciclos desejados."
                        ),
                        "ciclos_disponiveis": ciclos_ord,
                    }
                nome_comp = ciclos_ord[idx_base + 1]
                chave_comp = normalizar_chave_texto(nome_comp)
                observacoes.append(
                    f"Ciclo comparado inferido automaticamente como imediatamente posterior a {nome_base}: {nome_comp}."
                )

        if chave_base == chave_comp:
            return {
                "encontrado": False,
                "erro": (
                    f"Os dois ciclos informados apontam para o mesmo ciclo ('{nome_base}'). "
                    "Informe dois ciclos distintos para comparação."
                ),
                "ciclos_disponiveis": ciclos_ord,
            }

        tem_tempos_sla = _view_possui_colunas_tempos_sla(con)
        filtro_veic_sql = " AND tipo_veiculo = ?" if veiculo_filtro else ""
        params_veic = [veiculo_filtro] if veiculo_filtro else []

        cols_sla_sql = (
            """
                ROUND(AVG(duracao_minutos), 2) AS duracao_media_min,
                ROUND(AVG(deslocamento_minutos), 2) AS deslocamento_medio_min,
                COUNT(dentro_do_sla) AS avaliados_sla,
                COALESCE(SUM(CASE WHEN dentro_do_sla THEN 1 ELSE 0 END), 0) AS dentro_sla
            """
            if tem_tempos_sla
            else """
                CAST(NULL AS DOUBLE) AS duracao_media_min,
                CAST(NULL AS DOUBLE) AS deslocamento_medio_min,
                CAST(0 AS BIGINT) AS avaliados_sla,
                CAST(0 AS BIGINT) AS dentro_sla
            """
        )

        # 1. KPIs gerais dos dois ciclos
        rows_geral = con.execute(
            f"""
            SELECT
                ciclo_norm,
                COUNT(*) AS total_registros,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas,
                COALESCE(SUM(CASE WHEN status_norm = 'nao concluido' THEN 1 ELSE 0 END), 0) AS linhas_nao_concluidas,
                COALESCE(SUM(valor_final), 0) AS valor_total,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN valor_final ELSE 0 END), 0) AS valor_concluido,
                COALESCE(SUM(CASE WHEN status_norm = 'nao concluido' THEN valor_final ELSE 0 END), 0) AS valor_nao_concluido,
                COUNT(DISTINCT nome_equipe) AS total_equipes,
                COUNT(DISTINCT data_atividade) AS dias_operacao,
                {cols_sla_sql}
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm IN (?, ?){filtro_veic_sql}
            GROUP BY ciclo_norm
            """,
            [
                STATUS_CONCLUIDO_CHAVE,
                STATUS_CONCLUIDO_CHAVE,
                STATUS_CONCLUIDO_CHAVE,
                chave_base,
                chave_comp,
                *params_veic,
            ],
        ).fetchall()

        # 2. Comparativo por tipo de veículo
        rows_veic = con.execute(
            f"""
            SELECT
                tipo_veiculo,
                ciclo_norm,
                COUNT(*) AS total_registros,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas,
                COALESCE(SUM(CASE WHEN status_norm = 'nao concluido' THEN 1 ELSE 0 END), 0) AS linhas_nao_concluidas,
                COALESCE(SUM(valor_final), 0) AS valor_total,
                COUNT(DISTINCT nome_equipe) AS total_equipes
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm IN (?, ?){filtro_veic_sql}
            GROUP BY tipo_veiculo, ciclo_norm
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, chave_base, chave_comp, *params_veic],
        ).fetchall()

        # 3. Comparativo por equipe
        rows_equipes = con.execute(
            f"""
            SELECT
                nome_equipe,
                ciclo_norm,
                COALESCE(MIN(codigo_equipe_norm), '') AS codigo_equipe,
                MIN(tipo_veiculo) AS tipo_veiculo,
                COUNT(*) AS total_registros,
                COALESCE(SUM(CASE WHEN status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN status_norm = ? THEN ordem_servico END) AS os_unicas,
                COALESCE(SUM(CASE WHEN status_norm = 'nao concluido' THEN 1 ELSE 0 END), 0) AS linhas_nao_concluidas,
                COALESCE(SUM(valor_final), 0) AS valor_total,
                COUNT(DISTINCT data_atividade) AS dias_trabalhados
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm IN (?, ?) AND nome_equipe IS NOT NULL{filtro_veic_sql}
            GROUP BY nome_equipe, ciclo_norm
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, chave_base, chave_comp, *params_veic],
        ).fetchall()

        # 4. Comparativo de motivos de não execução
        rows_motivos = con.execute(
            f"""
            SELECT
                TRIM(CAST(motivo_nao_execucao_efetivo AS VARCHAR)) AS motivo,
                ciclo_norm,
                COUNT(*) AS qtd
            FROM {VIEW_ENRIQUECIDA}
            WHERE ciclo_norm IN (?, ?)
              AND motivo_nao_execucao_efetivo IS NOT NULL
              AND TRIM(CAST(motivo_nao_execucao_efetivo AS VARCHAR)) <> ''{filtro_veic_sql}
            GROUP BY 1, 2
            """,
            [chave_base, chave_comp, *params_veic],
        ).fetchall()

    def _montar_resumo_ciclo(row: tuple[Any, ...] | None, nome_ciclo: str) -> dict[str, Any]:
        if row is None:
            return {
                "ciclo": nome_ciclo,
                "total_registros": 0,
                "os_realizadas": 0,
                "os_realizadas_unicas": 0,
                "linhas_concluidas": 0,
                "linhas_nao_concluidas": 0,
                "taxa_improdutividade_pct": 0.0,
                "valor_total": 0.0,
                "valor_concluido": 0.0,
                "valor_nao_concluido": 0.0,
                "ticket_medio_os": 0.0,
                "total_equipes": 0,
                "dias_operacao": 0,
                "duracao_media_minutos": None,
                "deslocamento_medio_minutos": None,
                "taxa_dentro_sla_pct": None,
            }
        tot_reg = int(row[1])
        linhas_conc = int(row[2])
        os_unicas = int(row[3])
        linhas_nao_conc = int(row[4])
        valor_tot = round(float(row[5]), 2)
        valor_conc = round(float(row[6]), 2)
        valor_nao = round(float(row[7]), 2)
        tot_eq = int(row[8])
        dias_op = int(row[9] or 0)
        dur_med = float(row[10]) if row[10] is not None else None
        desl_med = float(row[11]) if row[11] is not None else None
        av_sla = int(row[12] or 0)
        den_sla = int(row[13] or 0)

        os_real = os_unicas if deduplicar_os else linhas_conc
        taxa_improd = round((linhas_nao_conc / tot_reg) * 100, 2) if tot_reg > 0 else 0.0
        ticket_med = round(valor_tot / os_real, 2) if os_real > 0 else 0.0
        taxa_sla = round((den_sla / av_sla) * 100, 2) if av_sla > 0 else None

        return {
            "ciclo": nome_ciclo,
            "total_registros": tot_reg,
            "os_realizadas": os_real,
            "os_realizadas_unicas": os_unicas,
            "linhas_concluidas": linhas_conc,
            "linhas_nao_concluidas": linhas_nao_conc,
            "taxa_improdutividade_pct": taxa_improd,
            "valor_total": valor_tot,
            "valor_concluido": valor_conc,
            "valor_nao_concluido": valor_nao,
            "ticket_medio_os": ticket_med,
            "total_equipes": tot_eq,
            "dias_operacao": dias_op,
            "duracao_media_minutos": dur_med,
            "deslocamento_medio_minutos": desl_med,
            "taxa_dentro_sla_pct": taxa_sla,
        }

    mapa_geral = {str(r[0]): r for r in rows_geral}
    kpis_base = _montar_resumo_ciclo(mapa_geral.get(chave_base), str(nome_base))
    kpis_comp = _montar_resumo_ciclo(mapa_geral.get(chave_comp), str(nome_comp))

    delta_sla_pp = (
        round(kpis_comp["taxa_dentro_sla_pct"] - kpis_base["taxa_dentro_sla_pct"], 2)
        if kpis_comp["taxa_dentro_sla_pct"] is not None
        and kpis_base["taxa_dentro_sla_pct"] is not None
        else None
    )

    variacao_geral = {
        "delta_os": kpis_comp["os_realizadas"] - kpis_base["os_realizadas"],
        "variacao_os_pct": _variacao_percentual(kpis_base["os_realizadas"], kpis_comp["os_realizadas"]),
        "delta_valor_total": round(kpis_comp["valor_total"] - kpis_base["valor_total"], 2),
        "variacao_valor_pct": _variacao_percentual(kpis_base["valor_total"], kpis_comp["valor_total"]),
        "delta_valor_concluido": round(kpis_comp["valor_concluido"] - kpis_base["valor_concluido"], 2),
        "delta_valor_nao_concluido": round(
            kpis_comp["valor_nao_concluido"] - kpis_base["valor_nao_concluido"], 2
        ),
        "delta_linhas_nao_concluidas": (
            kpis_comp["linhas_nao_concluidas"] - kpis_base["linhas_nao_concluidas"]
        ),
        "variacao_nao_concluidas_pct": _variacao_percentual(
            kpis_base["linhas_nao_concluidas"], kpis_comp["linhas_nao_concluidas"]
        ),
        "delta_taxa_improdutividade_pp": round(
            kpis_comp["taxa_improdutividade_pct"] - kpis_base["taxa_improdutividade_pct"], 2
        ),
        "delta_ticket_medio_os": round(
            kpis_comp["ticket_medio_os"] - kpis_base["ticket_medio_os"], 2
        ),
        "delta_equipes": kpis_comp["total_equipes"] - kpis_base["total_equipes"],
        "delta_dias_operacao": kpis_comp["dias_operacao"] - kpis_base["dias_operacao"],
        "delta_taxa_sla_pp": delta_sla_pp,
    }

    # Monta comparativo por tipo de veículo
    veic_acc: dict[str, dict[str, dict[str, Any]]] = {}
    for r in rows_veic:
        tv = str(r[0]) if r[0] else VEICULO_PADRAO
        c_norm = str(r[1])
        tot_r = int(r[2])
        lin_c = int(r[3])
        os_u = int(r[4])
        nao_c = int(r[5])
        val_t = round(float(r[6]), 2)
        tot_e = int(r[7])
        os_r = os_u if deduplicar_os else lin_c
        veic_acc.setdefault(tv, {})[c_norm] = {
            "total_registros": tot_r,
            "os_realizadas": os_r,
            "linhas_nao_concluidas": nao_c,
            "taxa_improdutividade_pct": round((nao_c / tot_r) * 100, 2) if tot_r > 0 else 0.0,
            "valor_total": val_t,
            "total_equipes": tot_e,
        }

    vazio_veic = {
        "total_registros": 0,
        "os_realizadas": 0,
        "linhas_nao_concluidas": 0,
        "taxa_improdutividade_pct": 0.0,
        "valor_total": 0.0,
        "total_equipes": 0,
    }
    por_tipo_veiculo = []
    for tv in sorted(veic_acc.keys()):
        vb = veic_acc[tv].get(chave_base, vazio_veic)
        vc = veic_acc[tv].get(chave_comp, vazio_veic)
        por_tipo_veiculo.append(
            {
                "tipo_veiculo": tv,
                "os_base": vb["os_realizadas"],
                "os_comparado": vc["os_realizadas"],
                "delta_os": vc["os_realizadas"] - vb["os_realizadas"],
                "variacao_os_pct": _variacao_percentual(vb["os_realizadas"], vc["os_realizadas"]),
                "valor_base": vb["valor_total"],
                "valor_comparado": vc["valor_total"],
                "delta_valor": round(vc["valor_total"] - vb["valor_total"], 2),
                "variacao_valor_pct": _variacao_percentual(vb["valor_total"], vc["valor_total"]),
                "taxa_improdutividade_base_pct": vb["taxa_improdutividade_pct"],
                "taxa_improdutividade_comparado_pct": vc["taxa_improdutividade_pct"],
                "delta_improdutividade_pp": round(
                    vc["taxa_improdutividade_pct"] - vb["taxa_improdutividade_pct"], 2
                ),
                "equipes_base": vb["total_equipes"],
                "equipes_comparado": vc["total_equipes"],
            }
        )

    # Monta comparativo por equipe
    eq_acc: dict[str, dict[str, Any]] = {}
    for r in rows_equipes:
        nome_eq = str(r[0])
        c_norm = str(r[1])
        cod_eq = str(r[2])
        tv = str(r[3]) if r[3] else VEICULO_PADRAO
        tot_r = int(r[4])
        lin_c = int(r[5])
        os_u = int(r[6])
        nao_c = int(r[7])
        val_t = round(float(r[8]), 2)
        dias_t = int(r[9] or 0)
        os_r = os_u if deduplicar_os else lin_c

        entry = eq_acc.setdefault(
            nome_eq,
            {
                "codigo_equipe": cod_eq,
                "tipo_veiculo": tv,
                "ciclos": {},
            },
        )
        if cod_eq and not entry["codigo_equipe"]:
            entry["codigo_equipe"] = cod_eq
        # Prevalece tipo_veiculo do ciclo comparado caso haja registro nele
        if c_norm == chave_comp:
            entry["tipo_veiculo"] = tv

        entry["ciclos"][c_norm] = {
            "total_registros": tot_r,
            "os_realizadas": os_r,
            "linhas_nao_concluidas": nao_c,
            "taxa_improdutividade_pct": round((nao_c / tot_r) * 100, 2) if tot_r > 0 else 0.0,
            "valor_total": val_t,
            "dias_trabalhados": dias_t,
            "media_diaria_os": round(os_r / dias_t, 2) if dias_t > 0 else 0.0,
        }

    vazio_eq = {
        "total_registros": 0,
        "os_realizadas": 0,
        "linhas_nao_concluidas": 0,
        "taxa_improdutividade_pct": 0.0,
        "valor_total": 0.0,
        "dias_trabalhados": 0,
        "media_diaria_os": 0.0,
    }

    todas_equipes_comp: list[dict[str, Any]] = []
    equipes_ambos: list[dict[str, Any]] = []
    equipes_novas: list[dict[str, Any]] = []
    equipes_ausentes: list[dict[str, Any]] = []

    for nome_eq, info_eq in eq_acc.items():
        tem_base = chave_base in info_eq["ciclos"]
        tem_comp = chave_comp in info_eq["ciclos"]
        eb = info_eq["ciclos"].get(chave_base, vazio_eq)
        ec = info_eq["ciclos"].get(chave_comp, vazio_eq)

        if tem_base and tem_comp:
            status_presenca = "ambos_ciclos"
        elif tem_comp:
            status_presenca = "nova_no_ciclo_comparado"
        else:
            status_presenca = "ausente_no_ciclo_comparado"

        item_eq = {
            "equipe": nome_eq,
            "codigo_equipe": info_eq["codigo_equipe"],
            "tipo_veiculo": info_eq["tipo_veiculo"],
            "status_presenca": status_presenca,
            "os_base": eb["os_realizadas"],
            "os_comparado": ec["os_realizadas"],
            "delta_os": ec["os_realizadas"] - eb["os_realizadas"],
            "variacao_os_pct": _variacao_percentual(eb["os_realizadas"], ec["os_realizadas"]),
            "valor_base": eb["valor_total"],
            "valor_comparado": ec["valor_total"],
            "delta_valor": round(ec["valor_total"] - eb["valor_total"], 2),
            "variacao_valor_pct": _variacao_percentual(eb["valor_total"], ec["valor_total"]),
            "total_registros_base": eb["total_registros"],
            "nao_concluidas_base": eb["linhas_nao_concluidas"],
            "taxa_improdutividade_base_pct": eb["taxa_improdutividade_pct"],
            "total_registros_comparado": ec["total_registros"],
            "nao_concluidas_comparado": ec["linhas_nao_concluidas"],
            "taxa_improdutividade_comparado_pct": ec["taxa_improdutividade_pct"],
            "delta_improdutividade_pp": round(
                ec["taxa_improdutividade_pct"] - eb["taxa_improdutividade_pct"], 2
            ),
            "dias_trabalhados_base": eb["dias_trabalhados"],
            "dias_trabalhados_comparado": ec["dias_trabalhados"],
            "media_diaria_base": eb["media_diaria_os"],
            "media_diaria_comparado": ec["media_diaria_os"],
            "delta_media_diaria": round(ec["media_diaria_os"] - eb["media_diaria_os"], 2),
        }
        todas_equipes_comp.append(item_eq)
        if status_presenca == "ambos_ciclos":
            equipes_ambos.append(item_eq)
        elif status_presenca == "nova_no_ciclo_comparado":
            equipes_novas.append(item_eq)
        else:
            equipes_ausentes.append(item_eq)

    base_rankings = equipes_ambos if apenas_equipes_em_ambos_ciclos else todas_equipes_comp

    maiores_altas_producao = sorted(
        [e for e in base_rankings if e["delta_os"] > 0],
        key=lambda x: (-x["delta_os"], -x["delta_valor"], x["equipe"]),
    )[:limite]
    maiores_quedas_producao = sorted(
        [e for e in base_rankings if e["delta_os"] < 0],
        key=lambda x: (x["delta_os"], x["delta_valor"], x["equipe"]),
    )[:limite]
    maiores_altas_faturamento = sorted(
        [e for e in base_rankings if e["delta_valor"] > 0],
        key=lambda x: (-x["delta_valor"], -x["delta_os"], x["equipe"]),
    )[:limite]
    maiores_quedas_faturamento = sorted(
        [e for e in base_rankings if e["delta_valor"] < 0],
        key=lambda x: (x["delta_valor"], x["delta_os"], x["equipe"]),
    )[:limite]
    maiores_altas_improdutividade = sorted(
        [e for e in equipes_ambos if e["delta_improdutividade_pp"] > 0],
        key=lambda x: (-x["delta_improdutividade_pp"], -x["nao_concluidas_comparado"], x["equipe"]),
    )[:limite]
    maiores_reducoes_improdutividade = sorted(
        [e for e in equipes_ambos if e["delta_improdutividade_pp"] < 0],
        key=lambda x: (x["delta_improdutividade_pp"], x["equipe"]),
    )[:limite]

    equipes_novas.sort(key=lambda x: (-x["os_comparado"], -x["valor_comparado"], x["equipe"]))
    equipes_ausentes.sort(key=lambda x: (-x["os_base"], -x["valor_base"], x["equipe"]))

    # Monta comparativo de motivos de não execução
    motivos_acc: dict[str, dict[str, int]] = {}
    for r in rows_motivos:
        mot = str(r[0])
        c_norm = str(r[1])
        motivos_acc.setdefault(mot, {})[c_norm] = int(r[2])

    variacao_motivos = []
    for mot, mapa_m in motivos_acc.items():
        qb = mapa_m.get(chave_base, 0)
        qc = mapa_m.get(chave_comp, 0)
        variacao_motivos.append(
            {
                "motivo": mot,
                "qtd_base": qb,
                "qtd_comparado": qc,
                "delta_qtd": qc - qb,
                "variacao_pct": _variacao_percentual(qb, qc),
            }
        )
    variacao_motivos.sort(key=lambda x: (-abs(x["delta_qtd"]), -x["qtd_comparado"], x["motivo"]))

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo_base": str(nome_base),
        "ciclo_comparado": str(nome_comp),
        "tipo_veiculo_filtro": veiculo_filtro,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "apenas_equipes_em_ambos_ciclos": apenas_equipes_em_ambos_ciclos,
        "resumo_geral": {
            "base": kpis_base,
            "comparado": kpis_comp,
            "variacao": variacao_geral,
        },
        "resumo_equipes": {
            "total_equipes_unicas_periodo": len(todas_equipes_comp),
            "equipes_em_ambos_ciclos": len(equipes_ambos),
            "equipes_novas_no_comparado": len(equipes_novas),
            "equipes_ausentes_no_comparado": len(equipes_ausentes),
        },
        "por_tipo_veiculo": por_tipo_veiculo,
        "maiores_altas_producao": maiores_altas_producao,
        "maiores_quedas_producao": maiores_quedas_producao,
        "maiores_altas_faturamento": maiores_altas_faturamento,
        "maiores_quedas_faturamento": maiores_quedas_faturamento,
        "maiores_altas_improdutividade": maiores_altas_improdutividade,
        "maiores_reducoes_improdutividade": maiores_reducoes_improdutividade,
        "equipes_novas": equipes_novas[:limite],
        "equipes_ausentes_no_comparado": equipes_ausentes[:limite],
        "variacao_motivos_nao_execucao": variacao_motivos[:limite],
    }
    if observacoes:
        retorno["observacao_ciclo"] = " | ".join(observacoes)
    return retorno


# -----------------------------------------------------------------------------
# Text-to-SQL Seguro (Somente Leitura + Whitelist AST + Blindagem LGPD + Timeout)
# -----------------------------------------------------------------------------
def _limpar_cerca_markdown_sql(sql: str) -> str:
    """Remove eventual bloco ```sql ... ``` caso o LLM envie a consulta cercada em Markdown."""
    texto = sql.strip()
    m = re.fullmatch(r"```(?:sql)?\s*\r?\n(.*?)\r?\n?```", texto, flags=re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else texto


def _remover_comentarios_e_strings_sql(sql: str) -> str:
    """Retorna uma cópia do SQL com comentários removidos e literais '...' substituídos por espaço.

    Usada exclusivamente na pré-validação lexical para detectar múltiplos comandos (`;`)
    e palavras-chave destrutivas sem gerar falsos positivos em textos dentro de aspas simples.
    """
    resultado: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        prox = sql[i + 1] if i + 1 < n else ""

        # Comentário de linha: -- ... \n
        if ch == "-" and prox == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            resultado.append(" ")
            continue

        # Comentário de bloco: /* ... */ (suportando aninhamento do padrão SQL/DuckDB)
        if ch == "/" and prox == "*":
            profundidade = 1
            i += 2
            while i < n and profundidade > 0:
                if i + 1 < n and sql[i] == "/" and sql[i + 1] == "*":
                    profundidade += 1
                    i += 2
                elif i + 1 < n and sql[i] == "*" and sql[i + 1] == "/":
                    profundidade -= 1
                    i += 2
                else:
                    i += 1
            if profundidade != 0:
                raise ErroSegurancaSQL("Comentário de bloco SQL não fechado.")
            resultado.append(" ")
            continue

        # Literal de string com aspas simples ('...' com escape '')
        if ch == "'":
            i += 1
            fechado = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    fechado = True
                    break
                i += 1
            if not fechado:
                raise ErroSegurancaSQL("Literal de string SQL não fechado.")
            resultado.append(" '' ")
            continue

        # Dollar-quoted strings ($$...$$ ou $tag$...$tag$) não são necessárias em consultas analíticas
        if ch == "$":
            m_dollar = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            if m_dollar:
                raise ErroSegurancaSQL(
                    "Delimitadores dollar-quoted ($...$) não são permitidos em consultas analíticas."
                )

        resultado.append(ch)
        i += 1

    return "".join(resultado)


def _validar_ast_sql_recursivo(
    no: Any,
    ctes_em_escopo: frozenset[str],
) -> None:
    """Percorre a AST JSON gerada pelo DuckDB aplicando lista branca estrita de objetos e funções."""
    if isinstance(no, list):
        for item in no:
            _validar_ast_sql_recursivo(item, ctes_em_escopo)
        return

    if not isinstance(no, dict):
        return

    tipo = no.get("type")
    classe = no.get("class")

    # 1. Bloqueia comandos administrativos disfarçados de SELECT (DESCRIBE / SUMMARIZE / SHOW)
    if tipo == "SHOW_REF":
        raise ErroSegurancaSQL(
            "Comandos DESCRIBE, SUMMARIZE e SHOW não são permitidos. Utilize apenas SELECT ou WITH."
        )

    # 2. Bloqueia qualquer table function (read_csv, read_parquet, glob, duckdb_tables, query_table, etc.)
    if tipo == "TABLE_FUNCTION":
        fn_nome = str((no.get("function") or {}).get("function_name") or "desconhecida")
        raise ErroSegurancaSQL(
            f"Função de tabela '{fn_nome}' não é permitida por segurança. "
            "Consulte apenas as tabelas/views analíticas autorizadas."
        )

    # 3. Bloqueia tipos de nó de consulta fora do conjunto SELECT/UNION/CTE
    if isinstance(tipo, str) and tipo.endswith("_NODE") and tipo not in TIPOS_NO_CONSULTA_SQL_PERMITIDOS:
        raise ErroSegurancaSQL(f"Operação SQL '{tipo}' não é permitida. Utilize apenas SELECT/WITH.")

    # 4. Valida funções escalares / de sistema / leitura de arquivo
    if classe == "FUNCTION" or tipo == "FUNCTION":
        fn_nome = str(no.get("function_name") or "").strip().lower()
        fn_schema = str(no.get("schema") or "").strip().lower()
        fn_catalog = str(no.get("catalog") or "").strip().lower()
        if fn_catalog or (fn_schema and fn_schema != "main"):
            raise ErroSegurancaSQL(
                f"Chamada de função qualificada por catálogo/schema externo ('{fn_catalog}.{fn_schema}.{fn_nome}') não é permitida."
            )
        if fn_nome in FUNCOES_SQL_PROIBIDAS or any(
            fn_nome.startswith(pref) for pref in PREFIXOS_FUNCAO_SQL_PROIBIDOS
        ):
            raise ErroSegurancaSQL(
                f"Função SQL '{fn_nome}' bloqueada por segurança (acesso externo ou metadados de sistema)."
            )

    # 5. Bloqueia explicitamente referências a qualquer coluna restrita por LGPD
    if classe == "COLUMN_REF" or tipo == "COLUMN_REF":
        nomes_col = no.get("column_names") or []
        for nome_col in nomes_col:
            col_lower = str(nome_col).strip().lower()
            if col_lower in COLUNAS_LGPD_PROIBIDAS:
                raise ErroSegurancaSQL(
                    f"Acesso negado por política de privacidade (LGPD): a coluna '{col_lower}' "
                    "contém dado pessoal/sensível e nunca pode ser consultada pela IA."
                )

    # 6. Valida toda referência de tabela/view (`BASE_TABLE`) contra lista branca + CTEs em escopo
    if tipo == "BASE_TABLE":
        catalog = str(no.get("catalog_name") or "").strip().lower()
        schema = str(no.get("schema_name") or "").strip().lower()
        tabela = str(no.get("table_name") or "").strip().lower()

        if catalog:
            raise ErroSegurancaSQL(
                f"Acesso a catálogo externo '{catalog}' não é permitido."
            )
        if schema and schema != "main":
            raise ErroSegurancaSQL(
                f"Acesso ao schema '{schema}' não é permitido (apenas objetos analíticos do schema principal)."
            )

        eh_cte_local = (not schema) and (tabela in ctes_em_escopo)
        if not eh_cte_local and tabela not in OBJETOS_SQL_ANALITICO_PERMITIDOS:
            if tabela == TABELA_FECHAMENTO:
                raise ErroSegurancaSQL(
                    "Acesso bloqueado por LGPD: a tabela bruta `fechamento` contém dados pessoais "
                    "de moradores. Consulte exclusivamente a view `vw_fechamento_enriquecido`."
                )
            permitidos_txt = ", ".join(sorted(OBJETOS_SQL_ANALITICO_PERMITIDOS))
            raise ErroSegurancaSQL(
                f"Objeto '{tabela}' não autorizado. Objetos permitidos: {permitidos_txt}."
            )

    # 7. Processa `cte_map` mantendo escopo léxico de CTEs (evita mascaramento ou acesso indevido)
    novo_escopo = set(ctes_em_escopo)
    cte_map = no.get("cte_map")
    if isinstance(cte_map, dict) and isinstance(cte_map.get("map"), list):
        for entrada in cte_map["map"]:
            if not isinstance(entrada, dict):
                continue
            nome_cte = str(entrada.get("key") or "").strip().lower()
            if nome_cte == TABELA_FECHAMENTO or nome_cte.startswith("_"):
                raise ErroSegurancaSQL(
                    f"Nome de CTE '{nome_cte}' reservado/proibido por segurança."
                )
            # Valida o corpo da CTE antes/com o escopo vigente (permite CTE anterior e recursiva segura)
            novo_escopo.add(nome_cte)
            _validar_ast_sql_recursivo(entrada.get("value"), frozenset(novo_escopo))

    escopo_filhos = frozenset(novo_escopo)
    for chave, valor in no.items():
        if chave == "cte_map":
            continue
        _validar_ast_sql_recursivo(valor, escopo_filhos)


def validar_sql_analitico(sql: str) -> str:
    """Valida uma consulta SQL em múltiplas camadas (lexical + AST nativo do DuckDB + LGPD).

    Regras inegociáveis:
    - Apenas 1 único comando `SELECT` ou `WITH ... SELECT`.
    - Proibidos comandos DML/DDL/administrativos (`INSERT`, `UPDATE`, `DELETE`, `DROP`,
      `ALTER`, `CREATE`, `COPY`, `ATTACH`, `PRAGMA`, `SET`, `CALL`, etc.).
    - Lista branca estrita de objetos: `vw_fechamento_enriquecido`, `equipes`,
      `servicos_valores` e `vw_pendencias_cadastro` (bloqueia `fechamento` por LGPD).
    - Proibidas funções de leitura de arquivos, catálogo ou ambiente.
    - Proibida qualquer referência a colunas LGPD.

    Retorna o SQL sanitizado (sem ponto e vírgula final), pronto para execução somente leitura.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ErroSegurancaSQL("A consulta SQL não pode estar vazia.")

    sql_limpo = _limpar_cerca_markdown_sql(sql)
    if len(sql_limpo) > MAX_TAMANHO_SQL_CARACTERES:
        raise ErroSegurancaSQL(
            f"Consulta SQL excede o tamanho máximo permitido ({MAX_TAMANHO_SQL_CARACTERES} caracteres)."
        )

    # Camada 1: Pré-validação lexical fora de strings e comentários
    sem_strings = _remover_comentarios_e_strings_sql(sql_limpo).strip()
    if not sem_strings:
        raise ErroSegurancaSQL("A consulta SQL não contém instruções executáveis.")

    # Permite no máximo um ponto e vírgula opcional no final; rejeita múltiplos comandos
    if sem_strings.endswith(";"):
        sem_strings = sem_strings[:-1].rstrip()
        sql_limpo = re.sub(r";\s*$", "", sql_limpo).rstrip()
    if ";" in sem_strings:
        raise ErroSegurancaSQL(
            "Múltiplos comandos SQL separados por ';' não são permitidos."
        )

    # Primeiro token obrigatoriamente SELECT ou WITH
    m_inicio = re.match(r"^\s*([A-Za-z_]+)\b", sem_strings)
    primeiro_token = m_inicio.group(1).lower() if m_inicio else ""
    if primeiro_token not in {"select", "with"}:
        raise ErroSegurancaSQL(
            f"Comando '{primeiro_token or 'desconhecido'}' não permitido. "
            "Apenas consultas de leitura iniciadas com SELECT ou WITH são aceitas."
        )

    # Verifica tokens proibidos fora de literais
    tokens = {t.lower() for t in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", sem_strings)}
    proibidos_encontrados = sorted(tokens & PALAVRAS_SQL_PROIBIDAS)
    if proibidos_encontrados:
        raise ErroSegurancaSQL(
            f"Palavra-chave SQL proibida detectada: {', '.join(proibidos_encontrados).upper()}. "
            "Apenas consultas SELECT/WITH de leitura são permitidas."
        )

    # Camada 2: Parseamento oficial pela AST do próprio DuckDB em memória isolada
    con_parser = duckdb.connect(":memory:", config={"enable_external_access": "false"})
    try:
        ast_json_str = con_parser.execute("SELECT json_serialize_sql(?)", [sql_limpo]).fetchone()[0]
    except Exception as exc:
        raise ErroSegurancaSQL(f"Não foi possível analisar a sintaxe SQL: {exc}") from exc
    finally:
        con_parser.close()

    ast = json.loads(ast_json_str)
    if ast.get("error"):
        msg = str(ast.get("error_message") or "Erro de sintaxe SQL.")
        if "only select statements" in msg.lower():
            raise ErroSegurancaSQL(
                "Apenas instruções SELECT/WITH são permitidas (comandos de escrita ou sistema bloqueados)."
            )
        raise ErroSegurancaSQL(f"Consulta SQL inválida: {msg}")

    statements = ast.get("statements") or []
    if len(statements) != 1:
        raise ErroSegurancaSQL(
            "Apenas uma única consulta SELECT por chamada é permitida."
        )

    _validar_ast_sql_recursivo(statements[0], frozenset())
    return sql_limpo


def _serializar_valor_sql(valor: Any) -> Any:
    """Converte valores retornados pelo DuckDB para tipos JSON-safe sem perda numérica."""
    if valor is None:
        return None
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, Decimal):
        return round(float(valor), 4)
    if isinstance(valor, float):
        if math.isnan(valor) or math.isinf(valor):
            return None
        return round(valor, 4)
    if isinstance(valor, int):
        return valor
    if isinstance(valor, datetime):
        return valor.isoformat(sep=" ", timespec="seconds")
    if isinstance(valor, date):
        return valor.isoformat()
    if isinstance(valor, (bytes, bytearray)):
        return valor.decode("utf-8", errors="replace")
    if pd.isna(valor):
        return None
    return str(valor)


def _desambiguar_colunas_sql(nomes_brutos: list[str]) -> list[str]:
    """Garante nomes únicos nas colunas de saída (ex.: `cidade`, `cidade_2`) sem perda silenciosa."""
    vistos: dict[str, int] = {}
    nomes_unicos: list[str] = []
    for idx, nome in enumerate(nomes_brutos, start=1):
        base = str(nome or f"col_{idx}").strip() or f"col_{idx}"
        if base not in vistos:
            vistos[base] = 1
            nomes_unicos.append(base)
        else:
            vistos[base] += 1
            nomes_unicos.append(f"{base}_{vistos[base]}")
    return nomes_unicos


@contextmanager
def _usar_conexao_sql_segura(
    fonte: Path | str | duckdb.DuckDBPyConnection,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Abre conexão DuckDB blindada (`read_only=True`, sem acesso externo e config travada)."""
    if isinstance(fonte, duckdb.DuckDBPyConnection):
        yield fonte
        return

    caminho = Path(fonte)
    if not caminho.exists():
        raise FileNotFoundError(f"Banco DuckDB não encontrado em: {caminho}")

    con = duckdb.connect(
        str(caminho),
        read_only=True,
        config={
            "enable_external_access": "false",
            "lock_configuration": "true",
        },
    )
    try:
        yield con
    finally:
        con.close()


def consultar_sql_analitico_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    sql: str,
    *,
    limite_linhas: int = LIMITE_LINHAS_SQL_PADRAO,
    timeout_segundos: float = TIMEOUT_SQL_ANALITICO_SEGUNDOS,
) -> dict[str, Any]:
    """Executa uma consulta SQL analítica segura sobre as views/tabelas autorizadas (LGPD-safe).

    Camadas de blindagem:
    1. Validação lexical + AST nativo do DuckDB (`validar_sql_analitico`) permitindo apenas
       `SELECT`/`WITH` sobre `vw_fechamento_enriquecido`, `equipes`, `servicos_valores` e
       `vw_pendencias_cadastro`, bloqueando `fechamento`, colunas LGPD, DDL/DML e I/O externo.
    2. Conexão estritamente `read_only=True` com `enable_external_access=false` e
       `lock_configuration=true`.
    3. Limite automático de linhas (`LIMIT` máximo de 200 linhas) e interrupção real por
       timeout (`watchdog` em thread dedicada + `con.interrupt()`).
    4. Pós-verificação dos nomes de colunas retornados contra `COLUNAS_LGPD_PROIBIDAS`.
    """
    inicio = time.perf_counter()
    try:
        sql_validado = validar_sql_analitico(sql)
    except ErroSegurancaSQL as exc:
        return {
            "encontrado": False,
            "bloqueado_seguranca": True,
            "erro": str(exc),
            "sql_solicitado": str(sql or "").strip(),
        }

    limite_efetivo = max(1, min(int(limite_linhas), LIMITE_LINHAS_SQL_MAXIMO))
    timeout_efetivo = max(0.05, min(float(timeout_segundos), TIMEOUT_SQL_ANALITICO_MAXIMO_SEGUNDOS))

    # Encapsula a consulta com LIMIT + 1 para detectar truncamento sem precisar de 2ª query
    sql_encapsulado = (
        f"SELECT * FROM (\n{sql_validado}\n) AS _consulta_analitica\n"
        f"LIMIT {limite_efetivo + 1}"
    )

    try:
        with _usar_conexao_sql_segura(fonte) as con:
            concluido = threading.Event()

            def _watchdog_timeout() -> None:
                # Aguarda o prazo; se a consulta ainda estiver ativa, sinaliza `con.interrupt()`
                # periodicamente até encerrar (evita race condition de disparo único durante o bind).
                if concluido.wait(timeout_efetivo):
                    return
                while not concluido.is_set():
                    try:
                        con.interrupt()
                    except Exception:
                        break
                    if concluido.wait(0.05):
                        break

            watchdog = threading.Thread(target=_watchdog_timeout, daemon=True)
            watchdog.start()
            try:
                cursor = con.execute(sql_encapsulado)
                desc = cursor.description or []
                colunas_brutas = [str(d[0]) for d in desc]
                linhas_raw = cursor.fetchall()
            finally:
                concluido.set()
                watchdog.join(timeout=1.0)
    except duckdb.InterruptException:
        return {
            "encontrado": False,
            "bloqueado_seguranca": False,
            "timeout_excedido": True,
            "erro": (
                f"A consulta excedeu o tempo máximo permitido ({timeout_efetivo:.1f}s) e foi interrompida. "
                "Simplifique a consulta, adicione filtros (ex.: por ciclo) ou agregue os dados."
            ),
            "sql_executado": sql_validado,
        }
    except Exception as exc:
        return {
            "encontrado": False,
            "bloqueado_seguranca": False,
            "erro": f"Erro ao executar consulta SQL analítica: {exc}",
            "sql_executado": sql_validado,
        }

    # Barreira final LGPD pós-execução: nenhuma coluna proibida pode sair na resposta
    for col_bruta in colunas_brutas:
        if col_bruta.strip().lower() in COLUNAS_LGPD_PROIBIDAS:
            return {
                "encontrado": False,
                "bloqueado_seguranca": True,
                "erro": (
                    f"Bloqueio LGPD pós-execução: coluna restrita '{col_bruta}' detectada no resultado."
                ),
                "sql_executado": sql_validado,
            }

    truncado = len(linhas_raw) > limite_efetivo
    linhas_finais = linhas_raw[:limite_efetivo]
    colunas = _desambiguar_colunas_sql(colunas_brutas)

    linhas_serializadas = [
        {col: _serializar_valor_sql(val) for col, val in zip(colunas, row)}
        for row in linhas_finais
    ]

    duracao_ms = round((time.perf_counter() - inicio) * 1000, 1)
    return {
        "encontrado": True,
        "bloqueado_seguranca": False,
        "sql_executado": sql_validado,
        "limite_aplicado": limite_efetivo,
        "colunas": colunas,
        "total_linhas_retornadas": len(linhas_serializadas),
        "truncado": truncado,
        "duracao_ms": duracao_ms,
        "linhas": linhas_serializadas,
    }


# -----------------------------------------------------------------------------
# Exportação Consolidada (SELECT * fechamento + colaborador + valores)
# -----------------------------------------------------------------------------
def _montar_sql_exportacao_consolidada(anonimizar_lgpd: bool = False) -> str:
    """Monta SELECT de todas as colunas de `fechamento` enriquecidas com dados da equipe.

    A coluna `valor_item` já traz o valor consolidado (`COALESCE(f.valor_item, valor da tabela)`),
    evitando colunas duplicadas de valor na planilha exportada.
    """
    expr_valor_item = """COALESCE(
        f.valor_item,
        CAST(
            CASE
                WHEN f._status_norm = 'concluido'     THEN sv.valor_concluido
                WHEN f._status_norm = 'nao concluido' THEN sv.valor_nao_concluido
                ELSE CAST(0.00 AS DECIMAL(12, 2))
            END AS DECIMAL(12, 4)
        )
    ) AS valor_item"""

    cols_fech = []
    for col in COLUNAS_FECHAMENTO_ORIGINAIS:
        if anonimizar_lgpd and col in COLUNAS_LGPD_PROIBIDAS:
            continue
        if col == "valor_item":
            cols_fech.append(expr_valor_item)
        else:
            cols_fech.append(f"f.{_identificador_sql_seguro(col)}")

    cols_enriquecidas = [
        "COALESCE(e.colaborador, f.equipe) AS colaborador",
        "e.funcao AS funcao_equipe",
        "e.contrato AS contrato_equipe",
        "e.cidade AS cidade_equipe",
        "COALESCE(e.tipo_veiculo, 'Moto') AS tipo_veiculo",
        """CASE
            WHEN COALESCE(e.tipo_veiculo, 'Moto') = 'Carro' THEN CAST(? AS INTEGER)
            ELSE CAST(? AS INTEGER)
        END AS meta""",
    ]
    select_sql = ",\n    ".join([*cols_fech, *cols_enriquecidas])
    return f"""
SELECT
    {select_sql}
FROM {TABELA_FECHAMENTO} AS f
LEFT JOIN {TABELA_EQUIPES} AS e
    ON f._codigo_equipe_norm = e.codigo_equipe_norm
LEFT JOIN {TABELA_SERVICOS} AS sv
    ON f._descricao_servico_norm = sv.descricao_servico_norm
"""


def obter_dataframe_consolidado_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclos: list[str] | None = None,
    anonimizar_lgpd: bool = False,
    metas_config: dict[str, int] | None = None,
) -> pd.DataFrame:
    """Retorna DataFrame consolidado (`fechamento` + colaborador + tipo_veiculo + meta)."""
    meta_moto = int((metas_config or {}).get("Moto", META_MOTO_PADRAO))
    meta_carro = int((metas_config or {}).get("Carro", META_CARRO_PADRAO))
    sql = _montar_sql_exportacao_consolidada(anonimizar_lgpd=anonimizar_lgpd)
    params: list[Any] = [meta_carro, meta_moto]

    with _usar_conexao(fonte, read_only=True) as con:
        if ciclos:
            chaves_validas: list[str] = []
            for c in ciclos:
                nome_c, chave_c, _ = _resolver_ciclo_sql(con, c)
                if nome_c is not None:
                    chaves_validas.append(chave_c)
            if not chaves_validas:
                return pd.DataFrame()
            placeholders = ", ".join("?" for _ in chaves_validas)
            sql += f"\nWHERE f._ciclo_norm IN ({placeholders})"
            params.extend(chaves_validas)

        sql += "\nORDER BY f._data_atividade NULLS LAST, f.ciclo, f.ordem_servico"
        return con.execute(sql, params).df()


def _limpar_celula_xlsx(valor: Any) -> Any:
    """Garante compatibilidade de tipos (Decimal/NaN/pd.NA) com openpyxl write_only."""
    if valor is None:
        return None
    if isinstance(valor, Decimal):
        return float(valor)
    if isinstance(valor, float) and pd.isna(valor):
        return None
    if valor is pd.NA:
        return None
    return valor


def exportar_consolidado_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    formato: str = "csv",
    ciclos: list[str] | None = None,
    anonimizar_lgpd: bool = False,
    metas_config: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Exporta a base consolidada (fechamento + colaborador + tipo_veiculo + meta) em `.csv` ou `.xlsx`.

    - CSV: UTF-8 com BOM (`utf-8-sig`), separador `;` e decimal `,` (padrão Excel Brasil).
    - XLSX: geração em modo streaming (`openpyxl.Workbook(write_only=True)`), reduzindo RAM.
    """
    fmt = formato.strip().lower().lstrip(".")
    if fmt not in {"csv", "xlsx"}:
        raise ValueError("Formato inválido. Utilize 'csv' ou 'xlsx'.")

    inicio = time.perf_counter()
    df = obter_dataframe_consolidado_banco(
        fonte,
        ciclos=ciclos,
        anonimizar_lgpd=anonimizar_lgpd,
        metas_config=metas_config,
    )
    if df.empty:
        raise ValueError("Nenhum registro encontrado para os filtros de exportação selecionados.")

    sufixo_ciclo = "todos_ciclos"
    if ciclos:
        limpos = [re.sub(r"[^0-9A-Za-z]+", "_", c).strip("_") for c in ciclos]
        sufixo_ciclo = "_".join(limpos[:3]) if len(limpos) <= 3 else f"{len(limpos)}_ciclos"
    sufixo_lgpd = "_sem_lgpd" if anonimizar_lgpd else ""
    base_nome = f"fechamento_consolidado_{sufixo_ciclo}{sufixo_lgpd}"

    if fmt == "csv":
        csv_texto = df.to_csv(
            index=False,
            sep=";",
            decimal=",",
        )
        conteudo = csv_texto.encode("utf-8-sig")
        nome_arquivo = f"{base_nome}.csv"
        mime = "text/csv; charset=utf-8"
    else:
        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title="fechamento_consolidado")
        ws.append(df.columns.tolist())
        for linha in df.itertuples(index=False, name=None):
            ws.append([_limpar_celula_xlsx(v) for v in linha])
        buffer = BytesIO()
        wb.save(buffer)
        conteudo = buffer.getvalue()
        nome_arquivo = f"{base_nome}.xlsx"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    duracao = round(time.perf_counter() - inicio, 2)
    tamanho_mb = round(len(conteudo) / (1024 * 1024), 2)
    return {
        "bytes": conteudo,
        "nome_arquivo": nome_arquivo,
        "mime": mime,
        "total_linhas": int(len(df)),
        "total_colunas": int(len(df.columns)),
        "tamanho_mb": tamanho_mb,
        "duracao_segundos": duracao,
    }


# -----------------------------------------------------------------------------
# Fase 4 — Painel de Produção, Metas & Cadastro Rápido de Equipes
# -----------------------------------------------------------------------------
_ORDEM_REGIONAIS_PADRAO: tuple[str, ...] = (
    "Metropolitana",
    "Norte",
    "Sul",
    "Sertaneja",
    "Sem Regional",
)

_EXPR_REGIONAL_SQL: str = """
CASE
    WHEN UPPER(TRIM(COALESCE(origem, ''))) IN ('METROPOLITANO', 'METROPOLITANA') THEN 'Metropolitana'
    WHEN UPPER(TRIM(COALESCE(origem, ''))) = 'NORTE' THEN 'Norte'
    WHEN UPPER(TRIM(COALESCE(origem, ''))) = 'SUL' THEN 'Sul'
    WHEN UPPER(TRIM(COALESCE(origem, ''))) = 'SERTANEJA' THEN 'Sertaneja'
    ELSE 'Sem Regional'
END
""".strip()


def ranking_producao_diaria_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    dia: date,
    dimensao: str,
    *,
    os_unicas: bool = True,
) -> dict[str, Any]:
    """Usa a mesma definição de regional do painel, independente do município da OS."""
    expressoes = {
        "regional": _EXPR_REGIONAL_SQL,
        "cidade": "NULLIF(UPPER(TRIM(cidade)), '')",
    }
    expressao = expressoes[dimensao]
    contagem = "COUNT(DISTINCT ordem_servico)" if os_unicas else "COUNT(*)"
    with _usar_conexao(fonte) as con:
        linhas = con.execute(f"""
            SELECT {expressao} AS grupo,
                   {contagem} FILTER (WHERE status_norm = 'concluido') AS concluidas,
                   MAX(fim_execucao_ts) FILTER (WHERE status_norm = 'concluido') AS ultima
            FROM {VIEW_ENRIQUECIDA}
            WHERE data_atividade = ? AND ordem_servico IS NOT NULL AND TRIM(ordem_servico) <> ''
            GROUP BY 1 ORDER BY 2 DESC, 1
        """, [dia]).fetchall()
    ultima = max((hora for _, _, hora in linhas if hora), default=None)
    return {
        "data": dia.strftime("%d/%m/%Y"),
        "dimensao": dimensao,
        "os_unicas": os_unicas,
        "tem_dados": bool(linhas),
        "ultima_conclusao": ultima.strftime("%H:%M") if ultima else None,
        "sem_identificacao": sum(n for nome, n, _ in linhas if nome in (None, "Sem Regional")),
        "ranking": [{"nome": nome, "concluidas": n} for nome, n, _ in linhas
                    if nome not in (None, "Sem Regional") and n],
    }


def cadastrar_equipe_banco(
    codigo_equipe: str,
    colaborador: str,
    *,
    tipo_veiculo: str = VEICULO_PADRAO,
    contrato: str | None = None,
    cidade: str | None = None,
    funcao: str | None = None,
    caminho_banco: Path | str = BANCO_PADRAO_PATH,
) -> dict[str, Any]:
    """Cadastra ou atualiza uma equipe diretamente na tabela `equipes` do DuckDB.

    Usada pelo alerta proativo de Equipes Fora da Lista (`vw_pendencias_cadastro`)
    na visão Produção & Metas para resolver pendências sem editar planilhas externas.
    """
    cod_original = str(codigo_equipe or "").strip()
    cod_norm = normalizar_codigo_equipe(cod_original)
    if not cod_norm:
        raise ValueError("Informe um código de equipe válido (ex.: 739 ou SER739T).")

    colab_limpo = str(colaborador or "").strip()
    if not colab_limpo:
        raise ValueError("Informe o nome do colaborador / equipe.")

    veic_limpo = normalizar_veiculo(tipo_veiculo, fallback=VEICULO_PADRAO)
    contrato_limpo = str(contrato or "").strip() or None
    cidade_limpa = str(cidade or "").strip() or None
    funcao_limpa = str(funcao or "").strip() or None

    with _usar_conexao(caminho_banco, read_only=False) as con:
        existe = (
            con.execute(
                f"SELECT 1 FROM {TABELA_EQUIPES} WHERE codigo_equipe_norm = ? LIMIT 1",
                [cod_norm],
            ).fetchone()
            is not None
        )
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"""
                INSERT INTO {TABELA_EQUIPES} (
                    codigo_equipe_norm,
                    codigo_equipe_original,
                    colaborador,
                    funcao,
                    contrato,
                    cidade,
                    tipo_veiculo,
                    atualizado_em
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (codigo_equipe_norm) DO UPDATE SET
                    codigo_equipe_original = EXCLUDED.codigo_equipe_original,
                    colaborador = EXCLUDED.colaborador,
                    funcao = COALESCE(EXCLUDED.funcao, {TABELA_EQUIPES}.funcao),
                    contrato = COALESCE(EXCLUDED.contrato, {TABELA_EQUIPES}.contrato),
                    cidade = COALESCE(EXCLUDED.cidade, {TABELA_EQUIPES}.cidade),
                    tipo_veiculo = EXCLUDED.tipo_veiculo,
                    atualizado_em = EXCLUDED.atualizado_em
                """,
                [
                    cod_norm,
                    cod_original or cod_norm,
                    colab_limpo,
                    funcao_limpa,
                    contrato_limpo,
                    cidade_limpa,
                    veic_limpo,
                ],
            )
            con.execute("COMMIT")
            con.execute("CHECKPOINT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "codigo_equipe_norm": cod_norm,
        "codigo_equipe_original": cod_original or cod_norm,
        "colaborador": colab_limpo,
        "tipo_veiculo": veic_limpo,
        "contrato": contrato_limpo or "",
        "cidade": cidade_limpa or "",
        "funcao": funcao_limpa or "",
        "ja_existia": existe,
    }


def _ordenar_regionais(lista: list[str]) -> list[str]:
    ordem_idx = {nome: i for i, nome in enumerate(_ORDEM_REGIONAIS_PADRAO)}
    return sorted(lista, key=lambda r: (ordem_idx.get(r, 99), r))


def _chave_ordenacao_tipo_atividade(texto: str) -> tuple[int, str]:
    limpo = texto.strip()
    eh_numero = bool(re.fullmatch(r"\d+([.,]\d+)?", limpo))
    return (1 if eh_numero else 0, limpo.casefold())


def obter_opcoes_filtros_painel_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
) -> dict[str, Any]:
    """Retorna opções de filtros (ciclos, regionais, veículos, equipes, cidades, atividades)
    lendo exclusivamente `vw_fechamento_enriquecido` (100% LGPD-safe)."""
    ciclos = listar_ciclos_banco(fonte)["ciclos"]
    ciclo_resolvido: str | None = None
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos)
        if res_c.get("encontrado"):
            ciclo_resolvido = res_c["ciclo"]

    where_sql = ""
    params: list[Any] = []
    if ciclo_resolvido:
        where_sql = "WHERE ciclo = ?"
        params.append(ciclo_resolvido)

    with _usar_conexao(fonte, read_only=True) as con:
        dias = [str(r[0]) for r in con.execute(
            f"SELECT DISTINCT data_atividade FROM {VIEW_ENRIQUECIDA} {where_sql} ORDER BY 1 DESC",
            params,
        ).fetchall() if r[0]]
        regionais_raw = [
            str(r[0])
            for r in con.execute(
                f"SELECT DISTINCT {_EXPR_REGIONAL_SQL} AS reg FROM {VIEW_ENRIQUECIDA} {where_sql}",
                params,
            ).fetchall()
            if r[0] is not None
        ]
        veiculos_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT COALESCE(NULLIF(TRIM(tipo_veiculo), ''), '{VEICULO_PADRAO}') AS v
                FROM {VIEW_ENRIQUECIDA}
                {where_sql}
                ORDER BY 1
                """,
                params,
            ).fetchall()
            if r[0] is not None
        ]
        equipes_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(nome_equipe) AS eq
                FROM {VIEW_ENRIQUECIDA}
                {where_sql}
                {"AND" if where_sql else "WHERE"} nome_equipe IS NOT NULL AND TRIM(nome_equipe) <> ''
                ORDER BY 1
                """,
                params,
            ).fetchall()
        ]
        cidades_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(cidade) AS cid
                FROM {VIEW_ENRIQUECIDA}
                {where_sql}
                {"AND" if where_sql else "WHERE"} cidade IS NOT NULL AND TRIM(cidade) <> ''
                ORDER BY 1
                """,
                params,
            ).fetchall()
        ]
        atividades_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(tipo_atividade) AS ta
                FROM {VIEW_ENRIQUECIDA}
                {where_sql}
                {"AND" if where_sql else "WHERE"} tipo_atividade IS NOT NULL AND TRIM(tipo_atividade) <> ''
                """,
                params,
            ).fetchall()
        ]
        contratos_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(contrato) AS c
                FROM {TABELA_EQUIPES}
                WHERE contrato IS NOT NULL AND TRIM(contrato) <> ''
                ORDER BY 1
                """
            ).fetchall()
        ]

    veiculos_ordenados = [v for v in ("Moto", "Carro") if v in veiculos_raw]
    for v in veiculos_raw:
        if v not in veiculos_ordenados:
            veiculos_ordenados.append(v)

    return {
        "ciclos": ciclos,
        "ciclo_selecionado": ciclo_resolvido,
        "dias": dias,
        "regionais": _ordenar_regionais(regionais_raw),
        "veiculos": veiculos_ordenados or ["Moto", "Carro"],
        "equipes": equipes_raw,
        "cidades": cidades_raw,
        "tipos_atividade": sorted(atividades_raw, key=_chave_ordenacao_tipo_atividade),
        "contratos": contratos_raw,
    }


def consultar_painel_producao_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
    dia: str | None = None,
    regionais: list[str] | None = None,
    veiculos: list[str] | None = None,
    equipes: list[str] | None = None,
    cidades: list[str] | None = None,
    tipos_atividade: list[str] | None = None,
    metas_config: dict[str, int | float] | None = None,
    mapa_veiculos: dict[str, str] | None = None,
    modo_contagem_os: str = MODO_CONTAGEM_UNICA,
    ocultar_zerados: bool = False,
    tipo_meta: str = "os",
) -> dict[str, Any]:
    """Consulta agregada LGPD-safe para a visão `Produção & Metas` (Fase 4).

    Retorna:
    - `kpis`: Total OS, Concluídas, Improdutivas, Taxa de Execução %, SLA %, Faturamento R$,
      equipes ativas e equipes que bateram a meta.
    - `regionais`: estrutura hierárquica Regional -> Equipes com subtotais e progresso de meta.
    - `equipes`: lista plana das linhas (Regional + Equipe) para tabela ordenável/exportação.
    - `detalhes_equipe_unica`: quando exatamente 1 equipe está no resultado, traz top serviços
      concluídos e top motivos de improdutiva para o resumo de equipe única.
    """
    tipo_meta_norm = _normalizar_tipo_meta(tipo_meta)
    eh_fat = tipo_meta_norm == "faturamento"
    ciclos_disp = listar_ciclos_banco(fonte)["ciclos"]
    ciclo_resolvido: str | None = None
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos_disp)
        ciclo_resolvido = res_c["ciclo"] if res_c.get("encontrado") else None
        if ciclo_resolvido is None:
            return {
                "encontrado": False,
                "erro": f"Ciclo '{ciclo}' não encontrado na base.",
                "ciclo_selecionado": ciclo,
                "ciclos_disponiveis": ciclos_disp,
                "tipo_meta": tipo_meta_norm,
                "kpis": {
                    "total_os": 0,
                    "concluidas": 0,
                    "improdutivas": 0,
                    "taxa_execucao_pct": 0.0,
                    "sla_pct": None,
                    "sla_avaliados": 0,
                    "faturamento_total": 0.0,
                    "total_equipes": 0,
                    "equipes_bateram_meta": 0,
                },
                "regionais": [],
                "equipes": [],
                "detalhes_equipe_unica": None,
            }

    metas: dict[str, int | float] = {
        "Moto": _normalizar_valor_meta_banco((metas_config or {}).get("Moto", META_MOTO_PADRAO), tipo_meta_norm),
        "Carro": _normalizar_valor_meta_banco((metas_config or {}).get("Carro", META_CARRO_PADRAO), tipo_meta_norm),
    }
    mapa_fallback = {
        str(k).strip(): normalizar_veiculo(v, fallback=VEICULO_PADRAO)
        for k, v in (mapa_veiculos or {}).items()
        if str(k).strip()
    }
    eh_os_unica = modo_contagem_os == MODO_CONTAGEM_UNICA

    condicoes: list[str] = ["nome_equipe IS NOT NULL", "TRIM(nome_equipe) <> ''"]
    params: list[Any] = []
    if dia:
        condicoes.append("data_atividade = CAST(? AS DATE)")
        params.append(dia)

    if ciclo_resolvido:
        condicoes.append("ciclo = ?")
        params.append(ciclo_resolvido)

    if regionais:
        regs_limpos = [str(r).strip() for r in regionais if str(r).strip()]
        if regs_limpos:
            placeholders = ", ".join(["?"] * len(regs_limpos))
            condicoes.append(f"({_EXPR_REGIONAL_SQL}) IN ({placeholders})")
            params.extend(regs_limpos)

    if equipes:
        eqs_limpos = [str(e).strip() for e in equipes if str(e).strip()]
        if eqs_limpos:
            placeholders = ", ".join(["?"] * len(eqs_limpos))
            condicoes.append(f"TRIM(nome_equipe) IN ({placeholders})")
            params.extend(eqs_limpos)

    if cidades:
        cids_limpos = [str(c).strip() for c in cidades if str(c).strip()]
        if cids_limpos:
            placeholders = ", ".join(["?"] * len(cids_limpos))
            condicoes.append(f"TRIM(cidade) IN ({placeholders})")
            params.extend(cids_limpos)

    if tipos_atividade:
        tas_limpos = [str(t).strip() for t in tipos_atividade if str(t).strip()]
        if tas_limpos:
            placeholders = ", ".join(["?"] * len(tas_limpos))
            condicoes.append(f"TRIM(tipo_atividade) IN ({placeholders})")
            params.extend(tas_limpos)

    veiculos_filtro = {
        normalizar_veiculo(v, fallback="")
        for v in (veiculos or [])
        if normalizar_veiculo(v, fallback="") in {"Moto", "Carro"}
    }

    where_clause = " AND ".join(condicoes)
    expr_os_chave = "COALESCE(NULLIF(TRIM(ordem_servico), ''), CAST(id AS VARCHAR))"
    expr_concluidas = (
        f"COUNT(DISTINCT CASE WHEN status_norm = 'concluido' THEN {expr_os_chave} END)"
        if eh_os_unica
        else "COUNT(*) FILTER (WHERE status_norm = 'concluido')"
    )
    expr_improdutivas = "COUNT(*) FILTER (WHERE status_norm = 'nao concluido')"

    sql_equipes = f"""
        SELECT
            {_EXPR_REGIONAL_SQL} AS regional,
            COALESCE(NULLIF(TRIM(codigo_equipe_norm), ''), '') AS codigo_equipe_norm,
            TRIM(nome_equipe) AS nome_equipe,
            MAX(COALESCE(equipe_cadastrada, FALSE)) AS equipe_cadastrada,
            COALESCE(MAX(NULLIF(TRIM(tipo_veiculo), '')), '{VEICULO_PADRAO}') AS tipo_veiculo,
            COALESCE(MAX(NULLIF(TRIM(cidade_equipe), '')), '') AS cidade_equipe,
            COALESCE(MAX(NULLIF(TRIM(contrato_equipe), '')), '') AS contrato_equipe,
            COUNT(*) AS total_linhas,
            {expr_concluidas} AS concluidas,
            {expr_improdutivas} AS improdutivas,
            COUNT(*) FILTER (WHERE dentro_do_sla IS TRUE) AS sla_ok,
            COUNT(dentro_do_sla) AS sla_avaliados,
            COALESCE(SUM(valor_final), 0) AS faturamento,
            COUNT(DISTINCT data_atividade) AS dias_trabalhados,
            COUNT(DISTINCT ciclo) AS ciclos_ativos,
            COUNT(DISTINCT ordem_servico) FILTER (
                WHERE aba_origem LIKE 'diaria-%' AND status_norm IN ('pendente', 'em rota', 'iniciado')
            ) AS abertas_diarias
        FROM {VIEW_ENRIQUECIDA}
        WHERE {where_clause}
        GROUP BY 1, 2, 3
        ORDER BY 1, concluidas DESC, nome_equipe
    """

    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(sql_equipes, params).fetchall()

        linhas_equipes: list[dict[str, Any]] = []
        for r in rows:
            reg = str(r[0])
            cod_norm = str(r[1] or "")
            nome_eq = str(r[2])
            cadastrada = bool(r[3])
            veic_db = normalizar_veiculo(r[4], fallback=VEICULO_PADRAO)
            veic_efetivo = veic_db if cadastrada else mapa_fallback.get(nome_eq, veic_db)

            if veiculos_filtro and veic_efetivo not in veiculos_filtro:
                continue

            concluidas = int(r[8] or 0)
            improdutivas = int(r[9] or 0)
            total_os = concluidas + improdutivas + int(r[15]) if eh_os_unica else int(r[7] or 0)
            if ocultar_zerados and concluidas <= 0:
                continue

            denom_exec = concluidas + improdutivas
            taxa_exec = round((concluidas / denom_exec) * 100.0, 1) if denom_exec > 0 else 0.0
            sla_ok = int(r[10] or 0)
            sla_aval = int(r[11] or 0)
            sla_pct = round((sla_ok / sla_aval) * 100.0, 1) if sla_aval > 0 else None
            fat = round(float(r[12] or 0.0), 2)
            dias_trab = int(r[13] or 0)
            ciclos_at = max(1, int(r[14] or 1))
            media_dia = round(concluidas / dias_trab, 1) if dias_trab > 0 else 0.0
            media_dia_fat = round(fat / dias_trab, 2) if dias_trab > 0 else 0.0

            meta_base = metas.get(veic_efetivo, metas["Moto"])
            meta_aplicada = (
                _normalizar_valor_meta_banco(meta_base if ciclo_resolvido else meta_base * ciclos_at, tipo_meta_norm)
            )
            realizado_meta = fat if eh_fat else concluidas
            pct_meta = round((realizado_meta / meta_aplicada) * 100.0, 1) if meta_aplicada > 0 else 0.0
            saldo_meta = (
                round(max(0.0, float(meta_aplicada) - float(realizado_meta)), 2)
                if eh_fat
                else int(max(0, int(meta_aplicada) - concluidas))
            )
            bateu = realizado_meta >= meta_aplicada if meta_aplicada > 0 else True

            linhas_equipes.append(
                {
                    "regional": reg,
                    "codigo_equipe_norm": cod_norm,
                    "nome_equipe": nome_eq,
                    "equipe_cadastrada": cadastrada,
                    "tipo_veiculo": veic_efetivo,
                    "cidade_equipe": str(r[5] or ""),
                    "contrato_equipe": str(r[6] or ""),
                    "total_os": total_os,
                    "concluidas": concluidas,
                    "improdutivas": improdutivas,
                    "taxa_execucao_pct": taxa_exec,
                    "sla_ok": sla_ok,
                    "sla_avaliados": sla_aval,
                    "sla_pct": sla_pct,
                    "faturamento": fat,
                    "dias_trabalhados": dias_trab,
                    "media_diaria": media_dia,
                    "media_diaria_faturamento": media_dia_fat,
                    "ciclos_ativos": ciclos_at,
                    "meta": meta_aplicada,
                    "pct_meta": pct_meta,
                    "saldo_meta": saldo_meta,
                    "bateu_meta": bateu,
                }
            )

        # Agrupamento hierárquico Regional -> Equipes
        por_regional: dict[str, list[dict[str, Any]]] = {}
        for item in linhas_equipes:
            por_regional.setdefault(item["regional"], []).append(item)

        regionais_estruturadas: list[dict[str, Any]] = []
        for nome_reg in _ordenar_regionais(list(por_regional.keys())):
            eqs_reg = por_regional[nome_reg]
            tot_os_r = sum(e["total_os"] for e in eqs_reg)
            conc_r = sum(e["concluidas"] for e in eqs_reg)
            imp_r = sum(e["improdutivas"] for e in eqs_reg)
            denom_r = conc_r + imp_r
            taxa_r = round((conc_r / denom_r) * 100.0, 1) if denom_r > 0 else 0.0
            sla_ok_r = sum(e["sla_ok"] for e in eqs_reg)
            sla_av_r = sum(e["sla_avaliados"] for e in eqs_reg)
            sla_pct_r = round((sla_ok_r / sla_av_r) * 100.0, 1) if sla_av_r > 0 else None
            fat_r = round(sum(e["faturamento"] for e in eqs_reg), 2)
            meta_r = round(sum(e["meta"] for e in eqs_reg), 2) if eh_fat else sum(e["meta"] for e in eqs_reg)
            realizado_r = fat_r if eh_fat else conc_r
            pct_meta_r = round((realizado_r / meta_r) * 100.0, 1) if meta_r > 0 else 0.0
            bateram_r = sum(1 for e in eqs_reg if e["bateu_meta"])

            regionais_estruturadas.append(
                {
                    "regional": nome_reg,
                    "total_equipes": len(eqs_reg),
                    "equipes_bateram_meta": bateram_r,
                    "total_os": tot_os_r,
                    "concluidas": conc_r,
                    "improdutivas": imp_r,
                    "taxa_execucao_pct": taxa_r,
                    "sla_ok": sla_ok_r,
                    "sla_avaliados": sla_av_r,
                    "sla_pct": sla_pct_r,
                    "faturamento": fat_r,
                    "meta_total": meta_r,
                    "pct_meta": pct_meta_r,
                    "equipes": eqs_reg,
                }
            )

        # KPIs consolidados do recorte
        tot_os_g = sum(e["total_os"] for e in linhas_equipes)
        conc_g = sum(e["concluidas"] for e in linhas_equipes)
        imp_g = sum(e["improdutivas"] for e in linhas_equipes)
        denom_g = conc_g + imp_g
        taxa_g = round((conc_g / denom_g) * 100.0, 1) if denom_g > 0 else 0.0
        sla_ok_g = sum(e["sla_ok"] for e in linhas_equipes)
        sla_av_g = sum(e["sla_avaliados"] for e in linhas_equipes)
        sla_pct_g = round((sla_ok_g / sla_av_g) * 100.0, 1) if sla_av_g > 0 else None
        fat_g = round(sum(e["faturamento"] for e in linhas_equipes), 2)
        meta_g = round(sum(e["meta"] for e in linhas_equipes), 2) if eh_fat else sum(e["meta"] for e in linhas_equipes)
        realizado_g = fat_g if eh_fat else conc_g
        pct_meta_g = round((realizado_g / meta_g) * 100.0, 1) if meta_g > 0 else 0.0

        # Equipes distintas no resultado (para detectar modo 1 equipe nos relatórios)
        equipes_unicas_nomes = sorted({e["nome_equipe"] for e in linhas_equipes})
        bateram_g = sum(1 for e in linhas_equipes if e["bateu_meta"])

        detalhes_equipe_unica: dict[str, Any] | None = None
        if len(equipes_unicas_nomes) == 1:
            eq_alvo = equipes_unicas_nomes[0]
            cond_eq = list(condicoes) + ["TRIM(nome_equipe) = ?"]
            params_eq = list(params) + [eq_alvo]
            where_eq = " AND ".join(cond_eq)

            rows_srv = con.execute(
                f"""
                SELECT
                    COALESCE(NULLIF(TRIM(tipo_atividade), ''), NULLIF(TRIM(descricao_servico), ''), 'Não informado') AS servico,
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor_final), 0) AS fat
                FROM {VIEW_ENRIQUECIDA}
                WHERE {where_eq} AND status_norm = 'concluido'
                GROUP BY 1
                ORDER BY qtd DESC, fat DESC
                LIMIT 5
                """,
                params_eq,
            ).fetchall()

            rows_mot = con.execute(
                f"""
                SELECT
                    COALESCE(NULLIF(TRIM(motivo_nao_execucao_efetivo), ''), 'Sem motivo informado') AS motivo,
                    COUNT(*) AS qtd
                FROM {VIEW_ENRIQUECIDA}
                WHERE {where_eq} AND status_norm = 'nao concluido'
                GROUP BY 1
                ORDER BY qtd DESC
                LIMIT 5
                """,
                params_eq,
            ).fetchall()

            eq_itens = [e for e in linhas_equipes if e["nome_equipe"] == eq_alvo]
            prim = eq_itens[0]
            dias_eq_unico = max(1, max(e["dias_trabalhados"] for e in eq_itens))
            conc_eq_unico = sum(e["concluidas"] for e in eq_itens)
            realizado_eq_unico = fat_g if eh_fat else conc_eq_unico
            detalhes_equipe_unica = {
                "nome_equipe": eq_alvo,
                "codigo_equipe_norm": prim["codigo_equipe_norm"],
                "tipo_veiculo": prim["tipo_veiculo"],
                "cidade_equipe": prim["cidade_equipe"],
                "contrato_equipe": prim["contrato_equipe"],
                "regionais": [e["regional"] for e in eq_itens],
                "total_os": sum(e["total_os"] for e in eq_itens),
                "concluidas": conc_eq_unico,
                "improdutivas": sum(e["improdutivas"] for e in eq_itens),
                "taxa_execucao_pct": taxa_g,
                "sla_pct": sla_pct_g,
                "sla_avaliados": sla_av_g,
                "faturamento": fat_g,
                "dias_trabalhados": max(e["dias_trabalhados"] for e in eq_itens),
                "media_diaria": round(conc_eq_unico / dias_eq_unico, 1),
                "media_diaria_faturamento": round(fat_g / dias_eq_unico, 2),
                "meta": prim["meta"],
                "pct_meta": round((realizado_eq_unico / prim["meta"]) * 100.0, 1)
                if prim["meta"] > 0
                else 0.0,
                "saldo_meta": (
                    round(max(0.0, float(prim["meta"]) - float(realizado_eq_unico)), 2)
                    if eh_fat
                    else int(max(0, int(prim["meta"]) - conc_eq_unico))
                ),
                "bateu_meta": realizado_eq_unico >= prim["meta"] if prim["meta"] > 0 else True,
                "top_servicos": [
                    {"servico": str(s[0]), "qtd": int(s[1]), "faturamento": round(float(s[2] or 0.0), 2)}
                    for s in rows_srv
                ],
                "top_motivos_improd": [
                    {"motivo": str(m[0]), "qtd": int(m[1])}
                    for m in rows_mot
                ],
            }

    return {
        "encontrado": True,
        "ciclo_selecionado": ciclo_resolvido or "Todos os ciclos",
        "ciclos_disponiveis": ciclos_disp,
        "tipo_meta": tipo_meta_norm,
        "modo_contagem_os": modo_contagem_os,
        "metas_aplicadas": metas,
        "kpis": {
            "total_os": tot_os_g,
            "concluidas": conc_g,
            "improdutivas": imp_g,
            "taxa_execucao_pct": taxa_g,
            "sla_pct": sla_pct_g,
            "sla_avaliados": sla_av_g,
            "faturamento_total": fat_g,
            "total_equipes": len(equipes_unicas_nomes),
            "total_linhas_hierarquia": len(linhas_equipes),
            "equipes_bateram_meta": bateram_g,
            "meta_total": meta_g,
            "pct_meta_geral": pct_meta_g,
        },
        "regionais": regionais_estruturadas,
        "equipes": linhas_equipes,
        "detalhes_equipe_unica": detalhes_equipe_unica,
    }


# -----------------------------------------------------------------------------
# Fase 5 — Mapa de Atuação, Rota do Dia & Seleção em Laço (LGPD-Safe Local)
# -----------------------------------------------------------------------------
_EXPR_REGIONAL_FECHAMENTO_SQL: str = """
CASE
    WHEN UPPER(TRIM(COALESCE(f.origem, ''))) IN ('METROPOLITANO', 'METROPOLITANA') THEN 'Metropolitana'
    WHEN UPPER(TRIM(COALESCE(f.origem, ''))) = 'NORTE' THEN 'Norte'
    WHEN UPPER(TRIM(COALESCE(f.origem, ''))) = 'SUL' THEN 'Sul'
    WHEN UPPER(TRIM(COALESCE(f.origem, ''))) = 'SERTANEJA' THEN 'Sertaneja'
    ELSE 'Sem Regional'
END
""".strip()

_EXPR_FIM_SLA_TS_SQL: str = """
CASE
    WHEN f.fim_sla IS NULL THEN NULL
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}$')
        THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%Y %H:%M:%S')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}$')
        THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%Y %H:%M')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$')
        THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%y %H:%M:%S')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}$')
        THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%y %H:%M')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}$')
        THEN TRY_STRPTIME(REPLACE(TRIM(f.fim_sla), 'T', ' '), '%Y-%m-%d %H:%M:%S')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}$')
        THEN TRY_STRPTIME(REPLACE(TRIM(f.fim_sla), 'T', ' '), '%Y-%m-%d %H:%M')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4}$')
        THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%Y')
    WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
        THEN TRY_STRPTIME(TRIM(f.fim_sla), '%Y-%m-%d')
    ELSE NULL
END
""".strip()

_EXPR_FIM_EXECUCAO_TS_SQL: str = """
CASE
    WHEN f._data_atividade IS NOT NULL
         AND f.inicio_fim IS NOT NULL
         AND regexp_matches(
             TRIM(f.inicio_fim),
             '^([01]?[0-9]|2[0-3]):[0-5][0-9]\\s*-\\s*([01]?[0-9]|2[0-3]):[0-5][0-9]$'
         )
    THEN
        CAST(f._data_atividade AS TIMESTAMP)
        + CASE
            WHEN (
                CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 1) AS INTEGER) * 60
                + CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 2) AS INTEGER)
            ) < (
                CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 1)), ':', 1) AS INTEGER) * 60
                + CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 1)), ':', 2) AS INTEGER)
            )
            THEN INTERVAL 1 DAY
            ELSE INTERVAL 0 DAY
        END
        + INTERVAL (CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 1) AS INTEGER)) HOUR
        + INTERVAL (CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 2) AS INTEGER)) MINUTE
    ELSE NULL
END
""".strip()


def _normalizar_data_filtro_mapa(valor: date | datetime | str | None) -> str | None:
    """Converte data informada (`YYYY-MM-DD`, `DD/MM/YYYY`, `date`, `datetime`) para ISO `YYYY-MM-DD`."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    texto = str(valor).strip()
    if not texto or texto.casefold() in {"todos", "todas", "todos os dias", "todas as datas"}:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(texto, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def obter_opcoes_filtros_mapa_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
) -> dict[str, Any]:
    """Retorna filtros e cobertura de GPS por ciclo para a visão `Mapa & Rota do Dia`.

    Privacidade (LGPD): consulta estritamente local; nunca lê `nome_morador`, `endereco`,
    `matricula_unidade_comercial`, `hidrometro`, `referencia`, `historico_movimentacao` ou `parecer`,
    e nunca expõe coordenadas para a API da IA.
    """
    ciclos = listar_ciclos_banco(fonte)["ciclos"]
    ciclo_resolvido: str | None = None
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos)
        if res_c.get("encontrado"):
            ciclo_resolvido = res_c["ciclo"]

    with _usar_conexao(fonte, read_only=True) as con:
        rows_cov = con.execute(
            f"""
            SELECT
                ciclo,
                COUNT(*) AS total,
                COUNT(*) FILTER (
                    WHERE coordenada_x IS NOT NULL AND TRIM(coordenada_x) <> ''
                      AND coordenada_y IS NOT NULL AND TRIM(coordenada_y) <> ''
                ) AS com_coord
            FROM {TABELA_FECHAMENTO}
            GROUP BY ciclo
            """
        ).fetchall()

        cobertura_por_ciclo: dict[str, dict[str, Any]] = {}
        for r in rows_cov:
            c_nome = str(r[0])
            tot = int(r[1] or 0)
            com_c = int(r[2] or 0)
            pct = round((com_c / tot) * 100.0, 1) if tot > 0 else 0.0
            cobertura_por_ciclo[c_nome] = {
                "total": tot,
                "com_coord": com_c,
                "pct": pct,
            }

        ciclo_sugerido = ciclos[-1] if ciclos else None
        for c in reversed(ciclos):
            if cobertura_por_ciclo.get(c, {}).get("com_coord", 0) > 0:
                ciclo_sugerido = c
                break

        where_sql = ""
        params: list[Any] = []
        if ciclo_resolvido:
            where_sql = "WHERE f.ciclo = ?"
            params.append(ciclo_resolvido)

        and_prefix = "AND" if where_sql else "WHERE"

        datas_raw = con.execute(
            f"""
            SELECT
                CAST(f._data_atividade AS VARCHAR) AS data_iso,
                COUNT(*) AS total,
                COUNT(*) FILTER (
                    WHERE f.coordenada_x IS NOT NULL AND TRIM(f.coordenada_x) <> ''
                      AND f.coordenada_y IS NOT NULL AND TRIM(f.coordenada_y) <> ''
                ) AS com_coord
            FROM {TABELA_FECHAMENTO} AS f
            {where_sql}
            {and_prefix} f._data_atividade IS NOT NULL
            GROUP BY 1
            ORDER BY 1 DESC
            """,
            params,
        ).fetchall()

        regionais_raw = [
            str(r[0])
            for r in con.execute(
                f"SELECT DISTINCT {_EXPR_REGIONAL_FECHAMENTO_SQL} AS reg FROM {TABELA_FECHAMENTO} AS f {where_sql}",
                params,
            ).fetchall()
            if r[0] is not None
        ]
        veiculos_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT COALESCE(NULLIF(TRIM(e.tipo_veiculo), ''), '{VEICULO_PADRAO}') AS v
                FROM {TABELA_FECHAMENTO} AS f
                LEFT JOIN {TABELA_EQUIPES} AS e ON f._codigo_equipe_norm = e.codigo_equipe_norm
                {where_sql}
                ORDER BY 1
                """,
                params,
            ).fetchall()
            if r[0] is not None
        ]
        equipes_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(COALESCE(e.colaborador, f.equipe)) AS eq
                FROM {TABELA_FECHAMENTO} AS f
                LEFT JOIN {TABELA_EQUIPES} AS e ON f._codigo_equipe_norm = e.codigo_equipe_norm
                {where_sql}
                {and_prefix} COALESCE(e.colaborador, f.equipe) IS NOT NULL
                  AND TRIM(COALESCE(e.colaborador, f.equipe)) <> ''
                ORDER BY 1
                """,
                params,
            ).fetchall()
        ]
        cidades_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(f.cidade) AS cid
                FROM {TABELA_FECHAMENTO} AS f
                {where_sql}
                {and_prefix} f.cidade IS NOT NULL AND TRIM(f.cidade) <> ''
                ORDER BY 1
                """,
                params,
            ).fetchall()
        ]
        bairros_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(f.bairro) AS br
                FROM {TABELA_FECHAMENTO} AS f
                {where_sql}
                {and_prefix} f.bairro IS NOT NULL AND TRIM(f.bairro) <> ''
                ORDER BY 1
                """,
                params,
            ).fetchall()
        ]
        atividades_raw = [
            str(r[0])
            for r in con.execute(
                f"""
                SELECT DISTINCT TRIM(f.tipo_atividade) AS ta
                FROM {TABELA_FECHAMENTO} AS f
                {where_sql}
                {and_prefix} f.tipo_atividade IS NOT NULL AND TRIM(f.tipo_atividade) <> ''
                """,
                params,
            ).fetchall()
        ]

    datas_formatadas: list[dict[str, Any]] = []
    for d_iso, tot_d, com_c_d in datas_raw:
        iso_str = str(d_iso)
        try:
            rotulo_br = datetime.strptime(iso_str, "%Y-%m-%d").strftime("%d/%m/%Y")
        except ValueError:
            rotulo_br = iso_str
        datas_formatadas.append(
            {
                "data_iso": iso_str,
                "rotulo": rotulo_br,
                "total": int(tot_d or 0),
                "com_coord": int(com_c_d or 0),
            }
        )

    veiculos_ordenados = [v for v in ("Moto", "Carro") if v in veiculos_raw]
    for v in veiculos_raw:
        if v not in veiculos_ordenados:
            veiculos_ordenados.append(v)

    return {
        "ciclos": ciclos,
        "ciclo_selecionado": ciclo_resolvido,
        "ciclo_sugerido_gps": ciclo_sugerido,
        "cobertura_gps_por_ciclo": cobertura_por_ciclo,
        "datas": datas_formatadas,
        "regionais": _ordenar_regionais(regionais_raw),
        "veiculos": veiculos_ordenados or ["Moto", "Carro"],
        "equipes": equipes_raw,
        "cidades": cidades_raw,
        "bairros": bairros_raw,
        "tipos_atividade": sorted(atividades_raw, key=_chave_ordenacao_tipo_atividade),
    }


def consultar_pontos_mapa_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
    data_unica: date | datetime | str | None = None,
    regionais: list[str] | None = None,
    veiculos: list[str] | None = None,
    equipes: list[str] | None = None,
    cidades: list[str] | None = None,
    bairros: list[str] | None = None,
    tipos_atividade: list[str] | None = None,
    categorias: list[str] | None = None,
    destacar_fora_sla: bool = True,
    mapa_veiculos: dict[str, str] | None = None,
    modo_categorias: str = "corte",
) -> dict[str, Any]:
    """Consulta geoespacial estritamente local para a visão `Mapa & Rota do Dia` (Fase 5).

    Privacidade (LGPD):
    - Lê diretamente do DuckDB local sem nunca trafegar coordenadas para a API da IA.
    - NUNCA seleciona dados pessoais de moradores (`nome_morador`, `endereco`,
      `matricula_unidade_comercial`, `hidrometro`, `referencia`, `historico_movimentacao`,
      `parecer`).
    - Normaliza coordenadas sem ponto decimal e valida a caixa geográfica de Sergipe.
    - Quando o recorte contém exatamente 1 equipe e 1 dia, gera automaticamente a
      `rota_dia` cronológica numerada (`1 -> 2 -> 3...`) via `inicio_fim`.
    """
    eh_cadastro = str(modo_categorias or "").strip().lower() == "cadastro"
    ordem_cats_ativa = ORDEM_CATEGORIAS_CADASTRO if eh_cadastro else ORDEM_CATEGORIAS
    classificador_cat = classificar_marcador_cadastro if eh_cadastro else classificar_marcador_operacao
    ciclos_disp = listar_ciclos_banco(fonte)["ciclos"]
    ciclo_resolvido: str | None = None
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos_disp)
        ciclo_resolvido = res_c["ciclo"] if res_c.get("encontrado") else None
        if ciclo_resolvido is None:
            return {
                "encontrado": False,
                "erro": f"Ciclo '{ciclo}' não encontrado na base.",
                "ciclo_selecionado": ciclo,
                "ciclos_disponiveis": ciclos_disp,
                "pontos": [],
                "resumo": {
                    "total_registros_recorte": 0,
                    "total_com_gps_valido": 0,
                    "total_pontos_exibidos": 0,
                    "total_sem_gps": 0,
                    "total_fora_sergipe": 0,
                    "cobertura_gps_pct": 0.0,
                    "contagem_categorias": {c: 0 for c in ordem_cats_ativa},
                    "equipes_distintas": 0,
                    "datas_distintas": 0,
                },
                "rota_dia": None,
                "equipes_no_recorte": [],
                "datas_no_recorte": [],
            }

    data_iso_filtro = _normalizar_data_filtro_mapa(data_unica)
    mapa_fallback = {
        str(k).strip(): normalizar_veiculo(v, fallback=VEICULO_PADRAO)
        for k, v in (mapa_veiculos or {}).items()
        if str(k).strip()
    }
    veiculos_filtro = {
        normalizar_veiculo(v, fallback="")
        for v in (veiculos or [])
        if normalizar_veiculo(v, fallback="") in {"Moto", "Carro"}
    }
    categorias_filtro = {str(c).strip() for c in (categorias or []) if str(c).strip()}

    condicoes: list[str] = ["1 = 1"]
    params: list[Any] = []

    if ciclo_resolvido:
        condicoes.append("f.ciclo = ?")
        params.append(ciclo_resolvido)

    if data_iso_filtro:
        condicoes.append("f._data_atividade = CAST(? AS DATE)")
        params.append(data_iso_filtro)

    if regionais:
        regs_limpos = [str(r).strip() for r in regionais if str(r).strip()]
        if regs_limpos:
            ph = ", ".join(["?"] * len(regs_limpos))
            condicoes.append(f"({_EXPR_REGIONAL_FECHAMENTO_SQL}) IN ({ph})")
            params.extend(regs_limpos)

    if equipes:
        eqs_limpos = [str(e).strip() for e in equipes if str(e).strip()]
        if eqs_limpos:
            ph = ", ".join(["?"] * len(eqs_limpos))
            condicoes.append(f"TRIM(COALESCE(e.colaborador, f.equipe)) IN ({ph})")
            params.extend(eqs_limpos)

    if cidades:
        cids_limpos = [str(c).strip() for c in cidades if str(c).strip()]
        if cids_limpos:
            ph = ", ".join(["?"] * len(cids_limpos))
            condicoes.append(f"TRIM(f.cidade) IN ({ph})")
            params.extend(cids_limpos)

    if bairros:
        bairs_limpos = [str(b).strip() for b in bairros if str(b).strip()]
        if bairs_limpos:
            ph = ", ".join(["?"] * len(bairs_limpos))
            condicoes.append(f"TRIM(f.bairro) IN ({ph})")
            params.extend(bairs_limpos)

    if tipos_atividade:
        tas_limpos = [str(t).strip() for t in tipos_atividade if str(t).strip()]
        if tas_limpos:
            ph = ", ".join(["?"] * len(tas_limpos))
            condicoes.append(f"TRIM(f.tipo_atividade) IN ({ph})")
            params.extend(tas_limpos)

    where_clause = " AND ".join(condicoes)

    # ATENÇÃO LGPD: projeção estritamente operacional (zero colunas de dados pessoais de moradores)
    sql_mapa = f"""
        WITH base_sla AS (
            SELECT
                f.id,
                f.ciclo,
                CAST(f._data_atividade AS VARCHAR) AS data_iso,
                f.data AS data_original,
                f.inicio_fim,
                f.ordem_servico,
                f.status_atividade,
                f._status_norm AS status_norm,
                f.tipo_atividade,
                f.descricao_servico,
                COALESCE(f.motivo_nao_execucao_padronizado, f.motivo_nao_execucao) AS motivo_nao_execucao,
                f.bairro,
                f.cidade,
                {_EXPR_REGIONAL_FECHAMENTO_SQL} AS regional,
                COALESCE(NULLIF(TRIM(f._codigo_equipe_norm), ''), '') AS codigo_equipe,
                TRIM(COALESCE(e.colaborador, f.equipe, '')) AS equipe,
                (e.codigo_equipe_norm IS NOT NULL) AS equipe_cadastrada,
                COALESCE(NULLIF(TRIM(e.tipo_veiculo), ''), '{VEICULO_PADRAO}') AS tipo_veiculo,
                f.coordenada_x,
                f.coordenada_y,
                {_EXPR_FIM_SLA_TS_SQL} AS fim_sla_ts,
                {_EXPR_FIM_EXECUCAO_TS_SQL} AS fim_execucao_ts,
                f._data_atividade AS data_atividade
            FROM {TABELA_FECHAMENTO} AS f
            LEFT JOIN {TABELA_EQUIPES} AS e
                ON f._codigo_equipe_norm = e.codigo_equipe_norm
            WHERE {where_clause}
        )
        SELECT
            id,
            ciclo,
            data_iso,
            data_original,
            inicio_fim,
            ordem_servico,
            status_atividade,
            status_norm,
            tipo_atividade,
            descricao_servico,
            motivo_nao_execucao,
            bairro,
            cidade,
            regional,
            codigo_equipe,
            equipe,
            equipe_cadastrada,
            tipo_veiculo,
            coordenada_x,
            coordenada_y,
            CASE
                WHEN fim_sla_ts IS NOT NULL AND fim_execucao_ts IS NOT NULL
                    THEN (fim_execucao_ts <= fim_sla_ts)
                WHEN fim_sla_ts IS NOT NULL AND data_atividade IS NOT NULL
                    THEN (data_atividade <= CAST(fim_sla_ts AS DATE))
                ELSE NULL
            END AS dentro_do_sla
        FROM base_sla
    """

    with _usar_conexao(fonte, read_only=True) as con:
        rows = con.execute(sql_mapa, params).fetchall()

    total_recorte = 0
    total_sem_gps = 0
    total_fora_sergipe = 0
    total_gps_valido = 0
    contagem_categorias: dict[str, int] = {c: 0 for c in ordem_cats_ativa}
    pontos_filtrados: list[dict[str, Any]] = []
    equipes_set: set[str] = set()
    datas_set: set[str] = set()

    for idx, r in enumerate(rows):
        equipe_nome = str(r[15] or "").strip()
        cadastrada = bool(r[16])
        veic_db = normalizar_veiculo(r[17], fallback=VEICULO_PADRAO)
        veic_efetivo = veic_db if cadastrada else mapa_fallback.get(equipe_nome, veic_db)

        if veiculos_filtro and veic_efetivo not in veiculos_filtro:
            continue

        total_recorte += 1
        cx, cy = r[18], r[19]
        cx_str = "" if cx is None else str(cx).strip()
        cy_str = "" if cy is None else str(cy).strip()
        if not cx_str or not cy_str:
            total_sem_gps += 1
            continue

        norm = normalizar_coordenada_sergipe(cx_str, cy_str)
        if norm is None:
            total_fora_sergipe += 1
            continue

        lat, lon = norm
        total_gps_valido += 1

        status_norm = str(r[7] or "").strip()
        tipo_ativ = str(r[8] or "").strip()
        dentro_sla = None if r[20] is None else bool(r[20])
        categoria = classificador_cat(
            status_norm,
            tipo_ativ,
            dentro_sla,
            destacar_fora_sla=destacar_fora_sla,
        )
        contagem_categorias[categoria] = contagem_categorias.get(categoria, 0) + 1

        if categorias_filtro and categoria not in categorias_filtro:
            continue

        data_iso = str(r[2] or "")
        if data_iso:
            try:
                data_br = datetime.strptime(data_iso, "%Y-%m-%d").strftime("%d/%m/%Y")
            except ValueError:
                data_br = str(r[3] or data_iso)
        else:
            data_br = str(r[3] or "")

        if equipe_nome:
            equipes_set.add(equipe_nome)
        if data_iso:
            datas_set.add(data_iso)

        pontos_filtrados.append(
            {
                "idx": idx,
                "id": str(r[0] or f"row_{idx}"),
                "ciclo": str(r[1] or ""),
                "data_iso": data_iso,
                "data": data_br,
                "inicio_fim": str(r[4] or "").strip(),
                "ordem_servico": str(r[5] or "").strip(),
                "status_atividade": str(r[6] or "").strip(),
                "status_norm": status_norm,
                "tipo_atividade": tipo_ativ,
                "descricao_servico": str(r[9] or "").strip(),
                "motivo_nao_execucao": str(r[10] or "").strip(),
                "bairro": str(r[11] or "").strip(),
                "cidade": str(r[12] or "").strip(),
                "regional": str(r[13] or "").strip(),
                "codigo_equipe": str(r[14] or "").strip(),
                "equipe": equipe_nome,
                "tipo_veiculo": veic_efetivo,
                "dentro_do_sla": dentro_sla,
                "categoria": categoria,
                "categoria_rotulo": obter_rotulo_categoria(categoria),
                "cor": obter_cor_categoria(categoria),
                "lat": lat,
                "lon": lon,
                "google_maps_url": gerar_link_google_maps(lat, lon),
            }
        )

    cobertura_pct = round((total_gps_valido / total_recorte) * 100.0, 1) if total_recorte > 0 else 0.0

    # Ativa Rota Cronológica do Dia automaticamente quando há exatamente 1 equipe e 1 dia
    rota_dia: dict[str, Any] | None = None
    equipe_unica_ativa = len(equipes_set) == 1 or (equipes is not None and len(equipes) == 1)
    dia_unico_ativo = len(datas_set) == 1 or (data_iso_filtro is not None)
    if pontos_filtrados and equipe_unica_ativa and dia_unico_ativo:
        rota_dia = construir_rota_cronologica_dia(pontos_filtrados)
        pontos_filtrados = rota_dia["pontos"]

    return {
        "encontrado": True,
        "ciclo_selecionado": ciclo_resolvido or "Todos os ciclos",
        "ciclos_disponiveis": ciclos_disp,
        "data_selecionada": data_iso_filtro,
        "destacar_fora_sla": destacar_fora_sla,
        "pontos": pontos_filtrados,
        "resumo": {
            "total_registros_recorte": total_recorte,
            "total_com_gps_valido": total_gps_valido,
            "total_pontos_exibidos": len(pontos_filtrados),
            "total_sem_gps": total_sem_gps,
            "total_fora_sergipe": total_fora_sergipe,
            "cobertura_gps_pct": cobertura_pct,
            "contagem_categorias": contagem_categorias,
            "equipes_distintas": len(equipes_set),
            "datas_distintas": len(datas_set),
        },
        "rota_dia": rota_dia,
        "equipes_no_recorte": sorted(equipes_set),
        "datas_no_recorte": sorted(datas_set, reverse=True),
    }
