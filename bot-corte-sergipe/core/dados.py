"""Camada determinística de leitura, higienização e análise da planilha de produção.

Segurança e LGPD:
- Todas as colunas com dados pessoais/sensíveis de moradores são descartadas
  já na leitura (`usecols`) e garantidas por whitelist em `preparar_dataframe`.
- Apenas resultados agregados e estatísticos são retornados para consumo pelo
  agente de IA e pela interface Streamlit.

Performance para bases grandes (500k–1M+ linhas):
- Usa o motor `calamine` (escrito em Rust) para leitura de `.xlsx` (15x–40x mais
  rápido que `openpyxl`), lendo apenas as colunas necessárias (`usecols`).
- Suporta `.csv` (com detecção automática de separador `,` ou `;`) e cache local
  sanitizado em `.parquet` para recarregamentos quase instantâneos (< 1s).
- Normalização aplicada apenas sobre valores únicos e avaliação de metas via
  `groupby` vetorizado (O(N) em vez de O(N * equipes)).
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import unicodedata
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import pandas as pd

from core.config import (
    META_CARRO_PADRAO,
    META_MOTO_PADRAO,
    MODO_CONTAGEM_LINHAS,
    MODO_CONTAGEM_UNICA,
    VEICULO_PADRAO,
)

COLUNAS_OBRIGATORIAS_MVP: tuple[str, ...] = (
    "equipe",
    "ciclo",
    "status_atividade",
    "ordem_servico",
)

# Colunas restritas por LGPD — NUNCA mantidas na camada analítica nem enviadas ao LLM.
COLUNAS_LGPD_PROIBIDAS: frozenset[str] = frozenset(
    {
        "nome_morador",
        "endereco",
        "matricula_unidade_comercial",
        "hidrometro",
        "referencia",
        "coordenada_x",
        "coordenada_y",
        "parecer",
        "historico_movimentacao",
    }
)

# Whitelist de colunas operacionais seguras que podem permanecer no DataFrame em memória.
COLUNAS_ANALITICAS_PERMITIDAS: frozenset[str] = frozenset(
    {
        "equipe",
        "ciclo",
        "status_atividade",
        "ordem_servico",
        "tipo_atividade",
        "descricao_servico",
        "motivo_nao_execucao",
        "data",
        "bairro",
        "cidade",
        "solicitante",
        "origem",
        "duracao",
        "tempo_deslocamento",
        "inicio_sla",
        "fim_sla",
    }
)

STATUS_CONCLUIDO_CHAVE: str = "concluido"
ROTULOS_STATUS_CANONICOS: dict[str, str] = {
    "concluido": "Concluído",
    "nao concluido": "Não Concluído",
    "cancelado": "Cancelado",
    "pendente": "Pendente",
    "em rota": "Em rota",
    "iniciado": "Iniciado",
}
from core.config import RAIZ_PROJETO

CACHE_PARQUET_DIR: Path = RAIZ_PROJETO / ".cache_planilhas"


def padronizar_rotulo_status(valor: Any) -> str | None:
    """Padroniza capitalização/acentos de status conhecidos (ex.: 'concluído' -> 'Concluído')."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return None
    if pd.isna(valor):
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    chave = normalizar_chave_texto(texto)
    return ROTULOS_STATUS_CANONICOS.get(chave, texto)

DIMENSOES_GRAFICO_PERMITIDAS: tuple[str, ...] = (
    "motivo_nao_execucao",
    "cidade",
    "bairro",
    "tipo_atividade",
    "origem",
)

MESES_PT: dict[str, int] = {
    "jan": 1,
    "janeiro": 1,
    "fev": 2,
    "fevereiro": 2,
    "mar": 3,
    "marco": 3,
    "abr": 4,
    "abril": 4,
    "mai": 5,
    "maio": 5,
    "jun": 6,
    "junho": 6,
    "jul": 7,
    "julho": 7,
    "ago": 8,
    "agosto": 8,
    "set": 9,
    "setembro": 9,
    "out": 10,
    "outubro": 10,
    "nov": 11,
    "novembro": 11,
    "dez": 12,
    "dezembro": 12,
}


def _normalizar_ano(ano_str: str) -> int:
    """Converte ano de 2 dígitos (ex.: '26') em 4 dígitos (2026)."""
    ano = int(ano_str)
    return 2000 + ano if ano < 100 else ano


def _parsear_data_ciclo(texto: str) -> date | None:
    """Extrai a data de referência de um rótulo de ciclo para ordenação cronológica."""
    limpo = str(texto).strip()
    if not limpo:
        return None

    # Formato DD/MM/YYYY ou DD-MM-YYYY ou DD.MM.YYYY
    m_dmy = re.fullmatch(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", limpo)
    if m_dmy:
        dia, mes, ano = int(m_dmy.group(1)), int(m_dmy.group(2)), _normalizar_ano(m_dmy.group(3))
        try:
            return date(ano, mes, dia)
        except ValueError:
            return None

    # Formato ISO YYYY-MM-DD ou YYYY/MM/DD
    m_ymd = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", limpo)
    if m_ymd:
        ano, mes, dia = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        try:
            return date(ano, mes, dia)
        except ValueError:
            return None

    # Formato MM/YYYY
    m_my = re.fullmatch(r"(\d{1,2})[/\-.](\d{4})", limpo)
    if m_my:
        mes, ano = int(m_my.group(1)), int(m_my.group(2))
        try:
            return date(ano, mes, 1)
        except ValueError:
            return None

    return None


def ordenar_ciclos(ciclos: list[str]) -> list[str]:
    """Ordena ciclos cronologicamente quando representam datas (ex.: DD/MM/AAAA)."""
    unicos = list(dict.fromkeys(str(c).strip() for c in ciclos if c is not None and str(c).strip()))

    def _chave(c: str) -> tuple[int, date, str]:
        dt = _parsear_data_ciclo(c)
        if dt is not None:
            return (0, dt, c)
        return (1, date.max, c)

    return sorted(unicos, key=_chave)


def resolver_nome_ciclo(
    ciclo_informado: str,
    ciclos_disponiveis: list[str],
) -> dict[str, Any]:
    """Resolve o ciclo informado de forma inteligente (exato, data, mês/ano, relativo ou intervalo).

    Retorna dicionário estruturado:
    - encontrado (bool)
    - ciclo (str | None): nome canônico exato existente na base
    - ciclos_disponiveis (list[str]): ordenados cronologicamente
    - observacao (str | None): nota quando o ciclo foi interpretado a partir de formato alternativo
    - erro (str | None) e ciclos_sugeridos (list[str]) quando não encontrado ou ambíguo
    """
    ordenados = ordenar_ciclos(ciclos_disponiveis)
    chave_raw = normalizar_chave_texto(ciclo_informado)

    if not chave_raw:
        return {
            "encontrado": False,
            "ciclo": None,
            "erro": "Nenhum ciclo foi informado.",
            "ciclos_disponiveis": ordenados,
        }

    # 1. Match exato (tolerante a caixa/espaços)
    mapa_exato = {normalizar_chave_texto(c): c for c in ordenados}
    if chave_raw in mapa_exato:
        return {
            "encontrado": True,
            "ciclo": mapa_exato[chave_raw],
            "ciclos_disponiveis": ordenados,
        }

    # Remove prefixos/sufixos conversacionais comuns ("ciclo de ", "último ciclo", "mes de ")
    texto = re.sub(r"^(?:ciclo|mes|periodo)\s+(?:de\s+|do\s+|da\s+)?", "", chave_raw).strip()
    texto = re.sub(r"\s+(?:ciclo|periodo)$", "", texto).strip()
    if texto in mapa_exato:
        return {
            "encontrado": True,
            "ciclo": mapa_exato[texto],
            "ciclos_disponiveis": ordenados,
        }

    # 2. Expressões relativas (usando a ordem cronológica real)
    if ordenados:
        if texto in {"ultimo", "mais recente", "atual", "corrente", "recente"}:
            return {
                "encontrado": True,
                "ciclo": ordenados[-1],
                "ciclos_disponiveis": ordenados,
                "observacao": f"Interpretado '{ciclo_informado}' como o ciclo mais recente ({ordenados[-1]}).",
            }
        if texto in {"penultimo", "anterior", "mes passado", "ultimo fechado"}:
            alvo = ordenados[-2] if len(ordenados) >= 2 else ordenados[-1]
            return {
                "encontrado": True,
                "ciclo": alvo,
                "ciclos_disponiveis": ordenados,
                "observacao": f"Interpretado '{ciclo_informado}' como o ciclo anterior ({alvo}).",
            }
        if texto in {"primeiro", "mais antigo", "inicial"}:
            return {
                "encontrado": True,
                "ciclo": ordenados[0],
                "ciclos_disponiveis": ordenados,
                "observacao": f"Interpretado '{ciclo_informado}' como o primeiro ciclo ({ordenados[0]}).",
            }

    # Pré-parseia datas dos ciclos disponíveis
    ciclos_com_data: list[tuple[str, date]] = []
    for c in ordenados:
        dt = _parsear_data_ciclo(c)
        if dt is not None:
            ciclos_com_data.append((c, dt))

    # 3. Data completa em formato alternativo (ex.: 2026-10-10, 10-10-2026, 10/10/26)
    dt_informada = _parsear_data_ciclo(texto)
    if dt_informada is not None:
        # Match exato de dia/mês/ano
        matches_exatos_dt = [c for c, dt in ciclos_com_data if dt == dt_informada]
        if len(matches_exatos_dt) == 1:
            return {
                "encontrado": True,
                "ciclo": matches_exatos_dt[0],
                "ciclos_disponiveis": ordenados,
                "observacao": f"Data '{ciclo_informado}' convertida para o ciclo '{matches_exatos_dt[0]}'.",
            }
        # Match por mês/ano (ex.: '10/2026' parseado como 01/10/2026 ou '15/10/2026')
        matches_mes_ano = [
            c for c, dt in ciclos_com_data if dt.year == dt_informada.year and dt.month == dt_informada.month
        ]
        if len(matches_mes_ano) == 1:
            return {
                "encontrado": True,
                "ciclo": matches_mes_ano[0],
                "ciclos_disponiveis": ordenados,
                "observacao": f"Referência '{ciclo_informado}' associada ao ciclo '{matches_mes_ano[0]}'.",
            }

    # 4. Formato MM/YYYY, MM/YY ou YYYY-MM (ex.: "10/2026", "10/26", "2026-10")
    m_my = re.fullmatch(r"(\d{1,2})[/\-.](\d{2,4})", texto)
    m_ym = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})", texto)
    mes_alvo: int | None = None
    ano_alvo: int | None = None
    if m_my:
        p1, p2 = int(m_my.group(1)), int(m_my.group(2))
        if 1 <= p1 <= 12 and (p2 >= 2000 or (20 <= p2 <= 99)):
            mes_alvo, ano_alvo = p1, _normalizar_ano(m_my.group(2))
    elif m_ym:
        p1, p2 = int(m_ym.group(1)), int(m_ym.group(2))
        if 1 <= p2 <= 12:
            ano_alvo, mes_alvo = p1, p2

    # 5. Nome do mês em português com ou sem ano (ex.: "outubro de 2026", "out/26", "novembro")
    if mes_alvo is None:
        m_mes_pt = re.fullmatch(
            r"([a-z]+)(?:\s*(?:de|/|-|\.)\s*(\d{2,4})|\s+(\d{2,4}))?",
            texto,
        )
        if m_mes_pt and m_mes_pt.group(1) in MESES_PT:
            mes_alvo = MESES_PT[m_mes_pt.group(1)]
            ano_grp = m_mes_pt.group(2) or m_mes_pt.group(3)
            if ano_grp:
                ano_alvo = _normalizar_ano(ano_grp)

    if mes_alvo is not None:
        if ano_alvo is not None:
            candidatos = [c for c, dt in ciclos_com_data if dt.month == mes_alvo and dt.year == ano_alvo]
        else:
            candidatos = [c for c, dt in ciclos_com_data if dt.month == mes_alvo]

        if len(candidatos) == 1:
            return {
                "encontrado": True,
                "ciclo": candidatos[0],
                "ciclos_disponiveis": ordenados,
                "observacao": f"Referência '{ciclo_informado}' associada ao ciclo '{candidatos[0]}'.",
            }
        if len(candidatos) > 1:
            return {
                "encontrado": False,
                "ambiguo": True,
                "ciclo": None,
                "erro": (
                    f"Encontrei mais de um ciclo correspondente a '{ciclo_informado}': "
                    f"{', '.join(candidatos)}. Informe o ano desejado."
                ),
                "ciclos_sugeridos": candidatos,
                "ciclos_disponiveis": ordenados,
            }

    # 6. Formato de intervalo (ex.: "13/11-14/12", "10/11/2025 a 09/12/2025", "10/11-09/12/2026")
    m_intervalo = re.fullmatch(
        r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\s*(?:-|a|ate)\s*(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?",
        texto,
    )
    if m_intervalo:
        mes_ini = int(m_intervalo.group(2))
        ano_ini_str = m_intervalo.group(3)
        mes_fim = int(m_intervalo.group(5))
        ano_fim_str = m_intervalo.group(6)

        ano_ref: int | None = None
        if ano_ini_str:
            ano_ref = _normalizar_ano(ano_ini_str)
        elif ano_fim_str:
            ano_fim = _normalizar_ano(ano_fim_str)
            ano_ref = ano_fim - 1 if mes_ini > mes_fim else ano_fim

        if ano_ref is not None:
            candidatos_int = [
                c for c, dt in ciclos_com_data if dt.month == mes_ini and dt.year == ano_ref
            ]
        else:
            candidatos_int = [c for c, dt in ciclos_com_data if dt.month == mes_ini]

        if len(candidatos_int) == 1:
            return {
                "encontrado": True,
                "ciclo": candidatos_int[0],
                "ciclos_disponiveis": ordenados,
                "observacao": (
                    f"Intervalo '{ciclo_informado}' associado ao ciclo '{candidatos_int[0]}' "
                    "(nesta base, os ciclos são identificados pela data de início no formato DD/MM/AAAA)."
                ),
            }
        if len(candidatos_int) > 1:
            return {
                "encontrado": False,
                "ambiguo": True,
                "ciclo": None,
                "erro": (
                    f"Nesta base, os ciclos são identificados pela data de início (formato DD/MM/AAAA, "
                    f"ex.: {ordenados[-1]}) e não por intervalo '{ciclo_informado}'. "
                    f"Para o mês inicial informado, existem os ciclos: {', '.join(candidatos_int)}. "
                    "Informe qual deles deseja consultar."
                ),
                "ciclos_sugeridos": candidatos_int,
                "ciclos_disponiveis": ordenados,
            }

    return {
        "encontrado": False,
        "ciclo": None,
        "erro": f"Ciclo '{ciclo_informado}' não encontrado na base.",
        "ciclos_disponiveis": ordenados,
    }


def normalizar_chave_texto(valor: Any) -> str:
    """Normaliza string para comparação tolerante (sem acentos, minúscula, sem espaços extras)."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    if pd.isna(valor):
        return ""
    texto = str(valor).strip()
    if not texto:
        return ""
    sem_acentos = "".join(
        ch for ch in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(ch)
    )
    return " ".join(sem_acentos.casefold().split())


def _normalizar_serie_por_unicos(serie: pd.Series) -> pd.Series:
    """Normaliza apenas os valores distintos da série (evita milhões de chamadas Python)."""
    unicos = serie.dropna().unique()
    mapa = {val: normalizar_chave_texto(val) for val in unicos}
    return serie.map(mapa).fillna("")


def _limpar_serie_texto(serie: pd.Series) -> pd.Series:
    """Remove espaços nas pontas e converte strings vazias ou nulas em pd.NA."""
    limpa = serie.astype("string").str.strip()
    limpa = limpa.replace("", pd.NA)
    return limpa


def preparar_dataframe(df_bruto: pd.DataFrame) -> pd.DataFrame:
    """Valida schema mínimo, aplica filtro estrito de LGPD e normaliza colunas-chave."""
    if df_bruto is None or (df_bruto.empty and len(df_bruto.columns) == 0):
        raise ValueError("A planilha fornecida está vazia ou sem colunas.")

    df = df_bruto.copy()
    df.columns = [str(col).strip().lower() for col in df.columns]

    faltantes = [col for col in COLUNAS_OBRIGATORIAS_MVP if col not in df.columns]
    if faltantes:
        raise ValueError(
            "Planilha inválida: colunas obrigatórias ausentes: "
            + ", ".join(faltantes)
        )

    # Whitelist estrita: descarta qualquer coluna LGPD ou não autorizada antes de operar.
    colunas_seguras = [
        col
        for col in df.columns
        if col in COLUNAS_ANALITICAS_PERMITIDAS and col not in COLUNAS_LGPD_PROIBIDAS
    ]
    df = df[colunas_seguras].copy()

    for col in ("equipe", "ciclo", "status_atividade", "ordem_servico"):
        df[col] = _limpar_serie_texto(df[col])

    # Remove sufixo ".0" apenas se existir (evita regex em 750k+ linhas quando não há ".0").
    if df["ordem_servico"].str.endswith(".0", na=False).any():
        df["ordem_servico"] = df["ordem_servico"].str.replace(r"\.0$", "", regex=True)

    df["_status_norm"] = _normalizar_serie_por_unicos(df["status_atividade"])
    unicos_st = df["status_atividade"].dropna().unique()
    mapa_st_canon = {v: padronizar_rotulo_status(v) for v in unicos_st}
    df["status_atividade"] = df["status_atividade"].map(mapa_st_canon).astype("string")
    df["_ciclo_norm"] = _normalizar_serie_por_unicos(df["ciclo"])
    return df


def _motor_excel_disponivel() -> str:
    """Prefere o motor `calamine` (Rust) por ser 15x–40x mais rápido que `openpyxl`."""
    try:
        import python_calamine  # noqa: F401

        return "calamine"
    except ImportError:
        return "openpyxl"


def _detectar_formato(fonte: str | Path | BinaryIO | BytesIO, nome_arquivo: str | None) -> str:
    """Identifica o formato do arquivo (.xlsx, .csv, .parquet)."""
    candidato = nome_arquivo
    if not candidato and isinstance(fonte, (str, Path)):
        candidato = str(fonte)
    if not candidato and hasattr(fonte, "name"):
        candidato = str(getattr(fonte, "name"))

    ext = Path(candidato).suffix.lower() if candidato else ".xlsx"
    if ext in {".csv", ".txt"}:
        return "csv"
    if ext == ".parquet":
        return "parquet"
    return "excel"


def _detectar_separador_csv(fonte: str | Path | BinaryIO | BytesIO) -> str:
    """Detecta se o CSV usa ponto-e-vírgula (padrão Excel BR) ou vírgula."""
    amostra = ""
    if isinstance(fonte, (str, Path)):
        with open(fonte, "rb") as f:
            amostra = f.read(4096).decode("utf-8", errors="ignore")
    else:
        pos = fonte.tell() if hasattr(fonte, "tell") else None
        raw = fonte.read(4096)
        if isinstance(raw, bytes):
            amostra = raw.decode("utf-8", errors="ignore")
        else:
            amostra = str(raw)
        if pos is not None and hasattr(fonte, "seek"):
            fonte.seek(pos)

    primeira_linha = amostra.splitlines()[0] if amostra else ""
    return ";" if primeira_linha.count(";") > primeira_linha.count(",") else ","


def carregar_planilha(
    fonte: str | Path | BinaryIO | BytesIO,
    sheet_name: int | str = 0,
    header: int = 0,
    *,
    nome_arquivo: str | None = None,
    apenas_colunas_mvp: bool = True,
) -> pd.DataFrame:
    """Lê a planilha (.xlsx, .csv ou .parquet) e retorna o DataFrame higienizado e seguro para LGPD."""
    colunas_alvo = (
        frozenset(COLUNAS_OBRIGATORIAS_MVP)
        if apenas_colunas_mvp
        else COLUNAS_ANALITICAS_PERMITIDAS
    )
    filtro_colunas = lambda col: str(col).strip().lower() in colunas_alvo
    formato = _detectar_formato(fonte, nome_arquivo)

    if formato == "parquet":
        df_bruto = pd.read_parquet(fonte)
        return preparar_dataframe(df_bruto)

    if formato == "csv":
        sep = _detectar_separador_csv(fonte)
        try:
            df_bruto = pd.read_csv(
                fonte,
                sep=sep,
                usecols=filtro_colunas,
                dtype=str,
                low_memory=False,
            )
        except UnicodeDecodeError:
            if hasattr(fonte, "seek"):
                fonte.seek(0)
            df_bruto = pd.read_csv(
                fonte,
                sep=sep,
                usecols=filtro_colunas,
                dtype=str,
                encoding="latin1",
                low_memory=False,
            )
        return preparar_dataframe(df_bruto)

    engine = _motor_excel_disponivel()
    try:
        df_bruto = pd.read_excel(
            fonte,
            sheet_name=sheet_name,
            header=header,
            engine=engine,
            usecols=filtro_colunas,
        )
    except Exception:
        if engine == "openpyxl":
            raise
        if hasattr(fonte, "seek"):
            fonte.seek(0)
        df_bruto = pd.read_excel(
            fonte,
            sheet_name=sheet_name,
            header=header,
            engine="openpyxl",
            usecols=filtro_colunas,
        )

    return preparar_dataframe(df_bruto)


def carregar_arquivo_local_com_cache(
    caminho: str | Path,
    *,
    cache_dir: Path | None = None,
    apenas_colunas_mvp: bool = True,
) -> tuple[pd.DataFrame, bool]:
    """Lê um arquivo local usando cache Parquet sanitizado (sem dados LGPD).

    Retorna `(df, veio_do_cache)`. Se o arquivo original for alterado (tamanho
    ou data de modificação), o cache é invalidado automaticamente.
    """
    origem = Path(caminho).expanduser().resolve()
    if not origem.exists() or not origem.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado: {origem}")

    stat = origem.stat()
    assinatura = f"{origem}|{stat.st_size}|{stat.st_mtime_ns}|mvp={apenas_colunas_mvp}"
    chave_cache = hashlib.sha256(assinatura.encode("utf-8")).hexdigest()[:20]

    diretorio = cache_dir if cache_dir is not None else CACHE_PARQUET_DIR
    arquivo_cache = diretorio / f"{chave_cache}.parquet"

    if arquivo_cache.exists():
        try:
            df_cache = pd.read_parquet(arquivo_cache)
            return preparar_dataframe(df_cache), True
        except Exception:
            pass

    df = carregar_planilha(origem, apenas_colunas_mvp=apenas_colunas_mvp)

    try:
        diretorio.mkdir(parents=True, exist_ok=True)
        colunas_salvar = [c for c in df.columns if not c.startswith("_")]
        fd, tmp_path = tempfile.mkstemp(dir=diretorio, prefix=".cache_", suffix=".parquet")
        os.close(fd)
        try:
            df[colunas_salvar].to_parquet(tmp_path, index=False)
            os.replace(tmp_path, arquivo_cache)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    except Exception:
        # Cache em disco é apenas aceleração; falha de I/O não deve impedir o uso.
        pass

    return df, False


def _garantir_preparado(df: pd.DataFrame) -> pd.DataFrame:
    """Assegura que o DataFrame possui as colunas auxiliares de normalização."""
    if "_status_norm" in df.columns and "_ciclo_norm" in df.columns:
        return df
    return preparar_dataframe(df)


def _resolver_ciclo(df: pd.DataFrame, ciclo: str) -> tuple[str | None, pd.DataFrame, dict[str, Any]]:
    """Localiza o ciclo no DataFrame de forma inteligente (exato, mês/ano, relativo ou intervalo)."""
    ciclos_disponiveis = ordenar_ciclos(df["ciclo"].dropna().unique().tolist())
    resolucao = resolver_nome_ciclo(ciclo, ciclos_disponiveis)
    if not resolucao["encontrado"] or not resolucao["ciclo"]:
        return None, df.iloc[0:0], resolucao

    nome_canonico = str(resolucao["ciclo"])
    chave = normalizar_chave_texto(nome_canonico)
    filtrado = df.loc[df["_ciclo_norm"] == chave]
    return nome_canonico, filtrado, resolucao


def _erro_ciclo_payload(resolucao: dict[str, Any]) -> dict[str, Any]:
    """Monta payload padronizado quando um ciclo não é encontrado ou é ambíguo."""
    payload: dict[str, Any] = {
        "encontrado": False,
        "erro": resolucao.get("erro") or "Ciclo não encontrado na planilha.",
        "ciclos_disponiveis": resolucao.get("ciclos_disponiveis", []),
    }
    if resolucao.get("ambiguo"):
        payload["ambiguo"] = True
    if resolucao.get("ciclos_sugeridos"):
        payload["ciclos_sugeridos"] = resolucao["ciclos_sugeridos"]
    return payload


def _contar_concluidas(df_concluidas: pd.DataFrame, deduplicar_os: bool) -> dict[str, int]:
    """Calcula métricas de contagem sobre um recorte já filtrado por status Concluído."""
    linhas_concluidas = int(len(df_concluidas))
    os_validas = df_concluidas["ordem_servico"].dropna()
    os_unicas = int(os_validas.nunique())
    linhas_sem_os = int(df_concluidas["ordem_servico"].isna().sum())

    total_contabilizado = os_unicas if deduplicar_os else linhas_concluidas
    return {
        "os_realizadas": total_contabilizado,
        "os_realizadas_unicas": os_unicas,
        "linhas_concluidas": linhas_concluidas,
        "diferenca_duplicidades": max(linhas_concluidas - os_unicas, 0),
        "linhas_concluidas_sem_numero_os": linhas_sem_os,
    }


def listar_ciclos(df: pd.DataFrame) -> dict[str, Any]:
    """Lista todos os ciclos distintos encontrados na planilha em ordem cronológica."""
    dados = _garantir_preparado(df)
    ciclos = ordenar_ciclos(dados["ciclo"].dropna().unique().tolist())
    return {
        "total_ciclos": len(ciclos),
        "ciclos": ciclos,
    }


def resumo_planilha(df: pd.DataFrame) -> dict[str, Any]:
    """Retorna indicadores de sanidade da planilha carregada (sem dados pessoais)."""
    dados = _garantir_preparado(df)
    ciclos = ordenar_ciclos(dados["ciclo"].dropna().unique().tolist())
    equipes = sorted(dados["equipe"].dropna().unique().tolist())

    status_counts_series = dados["status_atividade"].fillna("(Sem status)").value_counts()
    status_encontrados = {str(k): int(v) for k, v in status_counts_series.items()}

    df_concluidas = dados.loc[dados["_status_norm"] == STATUS_CONCLUIDO_CHAVE]
    # Deduplicação por par (ciclo, ordem_servico) via groupby vetorizado
    pares_unicos = int(
        df_concluidas.dropna(subset=["ordem_servico"])
        .groupby("_ciclo_norm", observed=True)["ordem_servico"]
        .nunique()
        .sum()
    )
    total_linhas_concluidas = int(len(df_concluidas))

    return {
        "total_linhas": int(len(dados)),
        "total_ciclos": len(ciclos),
        "ciclos": ciclos,
        "total_equipes": len(equipes),
        "equipes": equipes,
        "status_encontrados": status_encontrados,
        "total_linhas_concluidas": total_linhas_concluidas,
        "total_os_concluidas_unicas_por_ciclo": pares_unicos,
        "ha_os_concluidas_duplicadas_no_mesmo_ciclo": total_linhas_concluidas > pares_unicos,
        "diferenca_duplicidades_concluidas": max(total_linhas_concluidas - pares_unicos, 0),
    }


def contar_operadores(df: pd.DataFrame, ciclo: str | None = None) -> dict[str, Any]:
    """Conta operadores (equipes distintas) no total da planilha ou filtrando por ciclo."""
    dados = _garantir_preparado(df)

    if ciclo is not None and str(ciclo).strip() != "":
        nome_ciclo, filtrado, resolucao = _resolver_ciclo(dados, ciclo)
        if nome_ciclo is None:
            return _erro_ciclo_payload(resolucao)
        operadores = sorted(filtrado["equipe"].dropna().unique().tolist())
        retorno: dict[str, Any] = {
            "encontrado": True,
            "ciclo": nome_ciclo,
            "total_operadores": len(operadores),
            "operadores": operadores,
        }
        if resolucao.get("observacao"):
            retorno["observacao_ciclo"] = resolucao["observacao"]
        return retorno

    operadores = sorted(dados["equipe"].dropna().unique().tolist())
    return {
        "encontrado": True,
        "ciclo": "Todos os ciclos",
        "total_operadores": len(operadores),
        "operadores": operadores,
    }


def contar_os_ciclo(
    df: pd.DataFrame,
    ciclo: str,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Conta quantas OS foram realizadas (status 'Concluído') em um ciclo específico."""
    dados = _garantir_preparado(df)
    nome_ciclo, filtrado, resolucao = _resolver_ciclo(dados, ciclo)
    if nome_ciclo is None:
        return _erro_ciclo_payload(resolucao)

    df_concluidas = filtrado.loc[filtrado["_status_norm"] == STATUS_CONCLUIDO_CHAVE]
    metricas = _contar_concluidas(df_concluidas, deduplicar_os=deduplicar_os)

    status_counts = filtrado["status_atividade"].fillna("(Sem status)").value_counts()
    resumo_status = {str(k): int(v) for k, v in status_counts.items()}

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": nome_ciclo,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "os_realizadas": metricas["os_realizadas"],
        "os_realizadas_unicas": metricas["os_realizadas_unicas"],
        "linhas_concluidas": metricas["linhas_concluidas"],
        "ha_os_concluidas_repetidas": metricas["diferenca_duplicidades"] > 0,
        "diferenca_duplicidades": metricas["diferenca_duplicidades"],
        "linhas_concluidas_sem_numero_os": metricas["linhas_concluidas_sem_numero_os"],
        "total_registros_ciclo": int(len(filtrado)),
        "resumo_por_status": resumo_status,
    }
    if resolucao.get("observacao"):
        retorno["observacao_ciclo"] = resolucao["observacao"]
    return retorno


def avaliar_metas(
    df: pd.DataFrame,
    ciclo: str,
    metas_config: dict[str, int] | None = None,
    mapa_veiculos: dict[str, str] | None = None,
    veiculo_padrao: str = VEICULO_PADRAO,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Avalia quem bateu e quem não bateu a meta no ciclo (cálculo vetorizado em O(N))."""
    dados = _garantir_preparado(df)
    nome_ciclo, filtrado, resolucao = _resolver_ciclo(dados, ciclo)
    if nome_ciclo is None:
        return _erro_ciclo_payload(resolucao)

    metas = {
        "Moto": META_MOTO_PADRAO,
        "Carro": META_CARRO_PADRAO,
    }
    if metas_config:
        metas.update({k: int(v) for k, v in metas_config.items() if k in metas})

    mapa_normalizado: dict[str, str] = {}
    if mapa_veiculos:
        for equipe_nome, veiculo in mapa_veiculos.items():
            chave_eq = normalizar_chave_texto(equipe_nome)
            if chave_eq:
                mapa_normalizado[chave_eq] = veiculo

    # Considera todas as equipes presentes no ciclo (mesmo as com 0 OS concluídas).
    equipes_ciclo = sorted(filtrado["equipe"].dropna().unique().tolist())
    df_concluidas = filtrado.loc[filtrado["_status_norm"] == STATUS_CONCLUIDO_CHAVE]

    # Agrega todas as equipes em uma única passagem vetorizada
    if len(df_concluidas) > 0:
        agrupado = (
            df_concluidas.dropna(subset=["equipe"])
            .groupby("equipe", observed=True)["ordem_servico"]
            .agg(linhas_concluidas="size", os_unicas="nunique")
        )
        linhas_por_equipe = agrupado["linhas_concluidas"].to_dict()
        unicas_por_equipe = agrupado["os_unicas"].to_dict()
    else:
        linhas_por_equipe = {}
        unicas_por_equipe = {}

    bateram: list[dict[str, Any]] = []
    nao_bateram: list[dict[str, Any]] = []
    equipes_usando_padrao = 0

    for equipe in equipes_ciclo:
        chave_eq = normalizar_chave_texto(equipe)
        if chave_eq in mapa_normalizado:
            tipo_veiculo = mapa_normalizado[chave_eq]
            usou_padrao = False
        else:
            tipo_veiculo = veiculo_padrao
            usou_padrao = True
            equipes_usando_padrao += 1

        meta = int(metas.get(tipo_veiculo, metas["Moto"]))
        os_unicas = int(unicas_por_equipe.get(equipe, 0))
        linhas_conc = int(linhas_por_equipe.get(equipe, 0))
        os_realizadas = os_unicas if deduplicar_os else linhas_conc

        bateu = os_realizadas >= meta
        percentual = round((os_realizadas / meta) * 100, 2) if meta > 0 else 100.0
        saldo_faltante = max(meta - os_realizadas, 0)
        excedente = max(os_realizadas - meta, 0)

        item = {
            "equipe": equipe,
            "tipo_veiculo": tipo_veiculo,
            "usando_veiculo_padrao": usou_padrao,
            "os_realizadas": os_realizadas,
            "os_realizadas_unicas": os_unicas,
            "linhas_concluidas": linhas_conc,
            "meta": meta,
            "percentual_atingido": percentual,
            "bateu_meta": bateu,
            "saldo_faltante": saldo_faltante,
            "excedente": excedente,
        }
        if bateu:
            bateram.append(item)
        else:
            nao_bateram.append(item)

    bateram.sort(key=lambda x: (-x["percentual_atingido"], -x["os_realizadas"], x["equipe"]))
    nao_bateram.sort(key=lambda x: (-x["percentual_atingido"], -x["os_realizadas"], x["equipe"]))

    retorno: dict[str, Any] = {
        "encontrado": True,
        "ciclo": nome_ciclo,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "metas_aplicadas": metas,
        "veiculo_padrao": veiculo_padrao,
        "total_equipes": len(equipes_ciclo),
        "total_bateram_meta": len(bateram),
        "total_nao_bateram_meta": len(nao_bateram),
        "equipes_usando_veiculo_padrao": equipes_usando_padrao,
        "bateram_meta": bateram,
        "nao_bateram_meta": nao_bateram,
    }
    if resolucao.get("observacao"):
        retorno["observacao_ciclo"] = resolucao["observacao"]
    return retorno


def os_por_ciclo(df: pd.DataFrame, deduplicar_os: bool = True) -> dict[str, Any]:
    """Retorna a quantidade de OS realizadas (Concluído) agrupada por ciclo em ordem cronológica."""
    dados = _garantir_preparado(df)
    ciclos = ordenar_ciclos(dados["ciclo"].dropna().unique().tolist())
    df_conc = dados.loc[(dados["_status_norm"] == STATUS_CONCLUIDO_CHAVE) & dados["ciclo"].notna()]

    if len(df_conc) > 0:
        agrupado = df_conc.groupby("ciclo", observed=True)["ordem_servico"].agg(
            linhas_concluidas="size",
            os_unicas="nunique",
        )
        linhas_map = agrupado["linhas_concluidas"].to_dict()
        unicas_map = agrupado["os_unicas"].to_dict()
    else:
        linhas_map = {}
        unicas_map = {}

    itens = []
    for ciclo in ciclos:
        linhas_c = int(linhas_map.get(ciclo, 0))
        unicas_c = int(unicas_map.get(ciclo, 0))
        itens.append(
            {
                "ciclo": ciclo,
                "os_realizadas": unicas_c if deduplicar_os else linhas_c,
                "os_realizadas_unicas": unicas_c,
                "linhas_concluidas": linhas_c,
            }
        )

    return {
        "encontrado": True,
        "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
        "total_ciclos": len(itens),
        "itens": itens,
    }


def ranking_equipes(
    df: pd.DataFrame,
    ciclo: str | None = None,
    top_n: int = 15,
    deduplicar_os: bool = True,
) -> dict[str, Any]:
    """Retorna o ranking das top N equipes por OS realizadas (geral ou por ciclo)."""
    dados = _garantir_preparado(df)
    limite = max(1, min(int(top_n), 100))

    if ciclo is not None and str(ciclo).strip() != "":
        nome_ciclo, filtrado, resolucao = _resolver_ciclo(dados, ciclo)
        if nome_ciclo is None:
            return _erro_ciclo_payload(resolucao)
        rotulo_ciclo = nome_ciclo
    else:
        filtrado = dados
        rotulo_ciclo = "Todos os ciclos"

    df_conc = filtrado.loc[
        (filtrado["_status_norm"] == STATUS_CONCLUIDO_CHAVE) & filtrado["equipe"].notna()
    ]
    if len(df_conc) == 0:
        return {
            "encontrado": True,
            "ciclo": rotulo_ciclo,
            "criterio_contagem": MODO_CONTAGEM_UNICA if deduplicar_os else MODO_CONTAGEM_LINHAS,
            "total_equipes": 0,
            "itens": [],
        }

    if rotulo_ciclo == "Todos os ciclos" and deduplicar_os:
        # Deduplica por (equipe, ciclo, ordem_servico) para não colidir OS iguais de ciclos distintos
        unicas_por_eq = (
            df_conc.dropna(subset=["ordem_servico"])
            .drop_duplicates(subset=["equipe", "_ciclo_norm", "ordem_servico"])
            .groupby("equipe", observed=True)
            .size()
            .to_dict()
        )
        linhas_por_eq = df_conc.groupby("equipe", observed=True).size().to_dict()
    else:
        agrupado = df_conc.groupby("equipe", observed=True)["ordem_servico"].agg(
            linhas_concluidas="size",
            os_unicas="nunique",
        )
        linhas_por_eq = agrupado["linhas_concluidas"].to_dict()
        unicas_por_eq = agrupado["os_unicas"].to_dict()

    itens = []
    for eq in linhas_por_eq:
        unicas_c = int(unicas_por_eq.get(eq, 0))
        linhas_c = int(linhas_por_eq.get(eq, 0))
        itens.append(
            {
                "equipe": str(eq),
                "os_realizadas": unicas_c if deduplicar_os else linhas_c,
                "os_realizadas_unicas": unicas_c,
                "linhas_concluidas": linhas_c,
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


def agrupar_por_dimensao(
    df: pd.DataFrame,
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

    dados = _garantir_preparado(df)
    if dim not in dados.columns:
        return {
            "encontrado": False,
            "erro": (
                f"A coluna '{dim}' não está presente na base carregada. "
                "Reimporte a planilha com a opção de incluir colunas analíticas extras."
            ),
        }

    limite = max(1, min(int(top_n), 50))
    if ciclo is not None and str(ciclo).strip() != "":
        nome_ciclo, filtrado, resolucao = _resolver_ciclo(dados, ciclo)
        if nome_ciclo is None:
            return _erro_ciclo_payload(resolucao)
        rotulo_ciclo = nome_ciclo
    else:
        filtrado = dados
        rotulo_ciclo = "Todos os ciclos"

    if apenas_concluidas:
        filtrado = filtrado.loc[filtrado["_status_norm"] == STATUS_CONCLUIDO_CHAVE]

    serie_dim = _limpar_serie_texto(filtrado[dim])
    valido = filtrado.loc[serie_dim.notna()].copy()
    valido["_dim_limpa"] = serie_dim.loc[serie_dim.notna()]

    if len(valido) == 0:
        return {
            "encontrado": True,
            "dimensao": dim,
            "ciclo": rotulo_ciclo,
            "apenas_concluidas": apenas_concluidas,
            "total_registros": 0,
            "itens": [],
        }

    if apenas_concluidas and deduplicar_os:
        contagens = (
            valido.dropna(subset=["ordem_servico"])
            .drop_duplicates(subset=["_dim_limpa", "_ciclo_norm", "ordem_servico"])
            .groupby("_dim_limpa", observed=True)
            .size()
        )
    else:
        contagens = valido.groupby("_dim_limpa", observed=True).size()

    total = int(contagens.sum())
    ordenado = sorted(
        ((str(k), int(v)) for k, v in contagens.items()),
        key=lambda x: (-x[1], x[0]),
    )

    itens = [
        {
            "categoria": cat,
            "quantidade": qtd,
            "percentual": round((qtd / total) * 100, 2) if total > 0 else 0.0,
        }
        for cat, qtd in ordenado[:limite]
    ]

    return {
        "encontrado": True,
        "dimensao": dim,
        "ciclo": rotulo_ciclo,
        "apenas_concluidas": apenas_concluidas,
        "total_registros": total,
        "total_categorias": len(ordenado),
        "itens": itens,
    }
