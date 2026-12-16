"""Camada de persistência e regras de negócio do contrato Cadastro & Vistoria.

Reaproveita o schema estrela de 3 tabelas (`fechamento`, `equipes`, `servicos_valores`),
views LGPD-safe (`vw_fechamento_enriquecido`, `vw_pendencias_cadastro`) e motor atômico
de `dominio.corte.banco`, aplicando as regras específicas de Cadastro:
- Tabela oficial de preços unitários dos serviços concluídos (aba `'Cadastro'` de
  `Valores__Igua.xlsx` + itens mapeados em `SERVICOS_VALORES_CADASTRO_PADRAO`).
- Visitas improdutivas (`status_atividade == 'Não Concluído'`) remuneradas a **R$ 11,82**,
  exceto quando `motivo_nao_execucao` normalizado for `'inexistencia de rede - postergar'`
  (R$ 0,00).
- Planilhas futuras que já tragam coluna `Valor Item` preenchida preservam seus valores
  originais centavo a centavo (`COALESCE(t.valor_item, ...)`).
"""

from __future__ import annotations

import time
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import duckdb
import pandas as pd

from core.config import RAIZ_PROJETO
from core.dados import normalizar_chave_texto
from dominio.cadastro.cadastros_padrao import (
    CONTRATO_CADASTRO_NOME_PADRAO,
    EQUIPES_CADASTRO_PADRAO,
    MOTIVOS_IMPRODUTIVA_NAO_REMUNERADOS_CADASTRO,
    SERVICOS_VALORES_CADASTRO_PADRAO,
    VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
    df_servicos_valores_cadastro_padrao,
)
from dominio.corte.banco import (
    TABELA_EQUIPES,
    TABELA_SERVICOS,
    _abrir_workbook_calamine,
    _aplicar_migrations_pendentes,
    _inserir_equipes,
    _inserir_servicos,
    _registrar_carga,
    _usar_conexao,
    adicionar_ou_atualizar_ciclo_fechamento,
    extrair_codigo_servico,
    ler_equipes_codigos_toa,
    parsear_decimal_br,
    reconstruir_banco_completo,
    resumo_banco,
)

BANCO_CADASTRO_PADRAO_PATH: Path = RAIZ_PROJETO / "producao_cadastro.duckdb"


def ler_servicos_valores_cadastro(
    fonte: str | Path | BinaryIO | BytesIO,
    aba: str = "Cadastro",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Lê a tabela de preços de Cadastro da aba `'Cadastro'` de `Valores__Igua.xlsx`."""
    wb = _abrir_workbook_calamine(fonte)
    aba_alvo = aba
    if aba_alvo not in wb.sheet_names:
        mapa_abas = {normalizar_chave_texto(s): s for s in wb.sheet_names}
        chave_alvo = normalizar_chave_texto(aba_alvo)
        if chave_alvo in mapa_abas:
            aba_alvo = mapa_abas[chave_alvo]
        else:
            raise ValueError(
                f"Aba '{aba}' não encontrada no arquivo de valores do Cadastro. "
                f"Abas disponíveis: {', '.join(wb.sheet_names)}"
            )

    rows = wb.get_sheet_by_name(aba_alvo).to_python()
    if len(rows) < 2:
        raise ValueError(f"Aba '{aba_alvo}' está vazia ou sem dados.")

    header = [normalizar_chave_texto(c) for c in rows[0]]
    idx_desc = header.index("descricao_servico") if "descricao_servico" in header else 0
    idx_tipo = header.index("tipo de atividade") if "tipo de atividade" in header else 1
    idx_val = header.index("valores") if "valores" in header else 2

    por_chave: dict[str, dict[str, Any]] = {}
    ignoradas_vazias = 0

    for r in rows[1:]:
        if not r or not any(x not in (None, "") for x in r):
            continue
        desc_raw = r[idx_desc] if idx_desc < len(r) else None
        if desc_raw is None or not str(desc_raw).strip():
            ignoradas_vazias += 1
            continue

        desc_limpa = " ".join(str(desc_raw).strip().split())
        chave = normalizar_chave_texto(desc_limpa)
        if not chave:
            ignoradas_vazias += 1
            continue

        tipo_raw = r[idx_tipo] if idx_tipo < len(r) else None
        tipo_limpo = " ".join(str(tipo_raw).strip().split()) if tipo_raw not in (None, "") else None
        val_raw = r[idx_val] if idx_val < len(r) else None
        val_conc = parsear_decimal_br(val_raw)

        por_chave[chave] = {
            "descricao_servico_norm": chave,
            "codigo_servico": extrair_codigo_servico(desc_limpa),
            "descricao_servico": desc_limpa,
            "tipo_atividade_ref": tipo_limpo,
            "valor_concluido": val_conc,
            "valor_nao_concluido": float(VALOR_IMPRODUTIVA_CADASTRO_PADRAO),
            "possui_valor_variavel": False,
            "ativo": True,
        }

    # Garante inclusão de serviços extras mapeados fora da aba padrão (ex.: 934001 / 931735)
    complementados = 0
    for item in SERVICOS_VALORES_CADASTRO_PADRAO:
        chave = item["descricao_servico_norm"]
        if chave not in por_chave:
            por_chave[chave] = dict(item)
            complementados += 1

    df_sv = pd.DataFrame(list(por_chave.values()))
    stats = {
        "aba_lida": aba_alvo,
        "total_servicos_validos": int(len(df_sv)),
        "ignoradas_vazias": int(ignoradas_vazias),
        "complementados_padrao": int(complementados),
    }
    return df_sv, stats


def inicializar_banco_cadastro(
    caminho_banco: Path | str = BANCO_CADASTRO_PADRAO_PATH,
    *,
    fonte_equipes: str | Path | BinaryIO | BytesIO | None = None,
    fonte_valores: str | Path | BinaryIO | BytesIO | None = None,
    popular_cadastros_padrao: bool = True,
) -> dict[str, Any]:
    """Garante a existência do banco de Cadastro com schema atualizado e catálogos iniciais."""
    inicio = time.perf_counter()
    destino = Path(caminho_banco).resolve()
    destino.parent.mkdir(parents=True, exist_ok=True)

    equipes_inseridas = 0
    servicos_inseridos = 0
    with _usar_conexao(destino, read_only=False) as con:
        migrations = _aplicar_migrations_pendentes(con)
        if popular_cadastros_padrao:
            # Consumir o resultado inteiro antes de registrar DataFrames na mesma conexão.
            qtd_eq = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_EQUIPES}").fetchall()[0][0])
            if qtd_eq == 0:
                if fonte_equipes is not None:
                    df_eq, _ = ler_equipes_codigos_toa(fonte_equipes)
                else:
                    df_eq = pd.DataFrame(EQUIPES_CADASTRO_PADRAO)
                if not df_eq.empty:
                    _inserir_equipes(con, df_eq)
                    equipes_inseridas = len(df_eq)
                    _registrar_carga(
                        con,
                        tabela_destino=TABELA_EQUIPES,
                        arquivo_origem="cadastros_cadastro_padrao.py" if fonte_equipes is None else "upload_equipes",
                        aba_origem="Códigos TOA",
                        ciclo_referencia=None,
                        total_linhas=equipes_inseridas,
                        duracao_segundos=0.0,
                    )

            qtd_sv = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_SERVICOS}").fetchall()[0][0])
            if qtd_sv == 0:
                if fonte_valores is not None:
                    df_sv, _ = ler_servicos_valores_cadastro(fonte_valores)
                else:
                    df_sv = df_servicos_valores_cadastro_padrao()
                if not df_sv.empty:
                    _inserir_servicos(con, df_sv, ignorar_existentes=True)
                    servicos_inseridos = len(df_sv)
                    _registrar_carga(
                        con,
                        tabela_destino=TABELA_SERVICOS,
                        arquivo_origem="cadastros_cadastro_padrao.py" if fonte_valores is None else "upload_valores_cadastro",
                        aba_origem="Cadastro",
                        ciclo_referencia=None,
                        total_linhas=servicos_inseridos,
                        duracao_segundos=0.0,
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


def reconstruir_banco_cadastro_completo(
    fonte_fechamento: str | Path | BinaryIO | BytesIO,
    *,
    fonte_equipes: str | Path | BinaryIO | BytesIO | None = None,
    fonte_valores: str | Path | BinaryIO | BytesIO | None = None,
    caminho_banco: Path | str = BANCO_CADASTRO_PADRAO_PATH,
    abas_fechamento: list[str] | None = None,
    aba_equipes: str = "Códigos TOA",
    aba_valores: str = "Cadastro",
    nome_arquivo_fechamento: str | None = None,
    nome_arquivo_equipes: str | None = None,
) -> dict[str, Any]:
    """Reconstrói `producao_cadastro.duckdb` do zero com regras de preços e improdutivas do Cadastro."""
    if fonte_valores is not None:
        df_servicos_padrao, _ = ler_servicos_valores_cadastro(fonte_valores, aba=aba_valores)
    else:
        df_servicos_padrao = df_servicos_valores_cadastro_padrao()

    df_equipes_padrao = pd.DataFrame(EQUIPES_CADASTRO_PADRAO)

    return reconstruir_banco_completo(
        fonte_fechamento,
        fonte_equipes=fonte_equipes,
        caminho_banco=caminho_banco,
        abas_fechamento=abas_fechamento,
        aba_equipes=aba_equipes,
        nome_arquivo_fechamento=nome_arquivo_fechamento,
        nome_arquivo_equipes=nome_arquivo_equipes,
        df_equipes_padrao_custom=df_equipes_padrao,
        df_servicos_padrao_custom=df_servicos_padrao,
        valor_improdutiva_fallback=VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
        motivos_improdutiva_zerados=MOTIVOS_IMPRODUTIVA_NAO_REMUNERADOS_CADASTRO,
        garantir_valor_nao_concluido_padrao=VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
    )


def adicionar_ou_atualizar_ciclo_cadastro(
    fonte_ciclo: str | Path | BinaryIO | BytesIO,
    *,
    caminho_banco: Path | str = BANCO_CADASTRO_PADRAO_PATH,
    abas: list[str] | None = None,
    nome_arquivo: str | None = None,
) -> dict[str, Any]:
    """Adiciona ou substitui ciclos no banco de Cadastro preservando histórico e regras de valor."""
    destino = Path(caminho_banco).resolve()
    if not destino.exists() or destino.stat().st_size == 0:
        inicializar_banco_cadastro(destino, popular_cadastros_padrao=True)

    return adicionar_ou_atualizar_ciclo_fechamento(
        fonte_ciclo,
        caminho_banco=destino,
        abas=abas,
        nome_arquivo=nome_arquivo,
        valor_improdutiva_fallback=VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
        motivos_improdutiva_zerados=MOTIVOS_IMPRODUTIVA_NAO_REMUNERADOS_CADASTRO,
        garantir_valor_nao_concluido_padrao=VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
    )


def atualizar_valores_servicos_cadastro_planilha(
    fonte_valores: str | Path | BinaryIO | BytesIO,
    *,
    caminho_banco: Path | str = BANCO_CADASTRO_PADRAO_PATH,
    aba: str = "Cadastro",
    nome_arquivo: str | None = None,
) -> dict[str, Any]:
    """Atualiza a tabela `servicos_valores` do Cadastro a partir de uma nova aba `'Cadastro'`."""
    inicio = time.perf_counter()
    origem_nome = (
        nome_arquivo
        or (Path(fonte_valores).name if isinstance(fonte_valores, (str, Path)) else "upload_valores_cadastro")
    )
    df_sv, stats = ler_servicos_valores_cadastro(fonte_valores, aba=aba)
    destino = Path(caminho_banco).resolve()
    if not destino.exists() or destino.stat().st_size == 0:
        inicializar_banco_cadastro(destino, popular_cadastros_padrao=True)

    with _usar_conexao(destino, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            _inserir_servicos(con, df_sv, atualizar_existentes=True)
            _registrar_carga(
                con,
                tabela_destino=TABELA_SERVICOS,
                arquivo_origem=origem_nome,
                aba_origem=stats["aba_lida"],
                ciclo_referencia=None,
                total_linhas=len(df_sv),
                duracao_segundos=time.perf_counter() - inicio,
            )
            con.execute("COMMIT")
            con.execute("CHECKPOINT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "total_servicos": int(len(df_sv)),
        "stats": stats,
        "duracao_segundos": round(time.perf_counter() - inicio, 2),
    }
