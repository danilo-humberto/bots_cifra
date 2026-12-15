"""Motor de Auditoria de Campo, Detector de Anomalias & Monitoramento Híbrido (Fase 6 — LGPD-Safe).

Responsabilidades:
- Detectar automaticamente 5 desvios operacionais de campo via SQL no DuckDB local:
  1. `sem_gps`: registros sem coordenada válida em ciclos com cobertura de GPS.
  2. `coord_repetida`: 3+ baixas do mesmo operador na mesma coordenada exata no mesmo dia.
  3. `rajada_temporal`: 3+ OS finalizadas no mesmo minuto ou com duração zerada.
  4. `deslocamento_suspeito`: distância geodésica (Haversine) incompatível com o intervalo
     de tempo entre duas OS consecutivas do mesmo operador no mesmo dia.
  5. `seq_improdutivas`: 5+ `Não Concluído` consecutivas do mesmo operador.
- Paginação determinística, filtros por tipo de anomalia e busca textual por OS/equipe/bairro,
  com link clicável do Google Maps e exportação CSV 100% LGPD-safe.
- **Monitoramento Híbrido** com semáforo de atenção (Verde / Amarelo / Vermelho):
  - *Modo Tempo Real* (extração parcial do dia do TOA `.xlsx`/`.csv` ou dia do DuckDB):
    ociosidade desde o último apontamento (`< 15 min`, `15m–1h`, `> 1h / sem registro`)
    com relógio de referência configurável.
  - *Modo Ritmo do Ciclo* (base de fechamento DuckDB): alertas proativos para equipes em
    risco de não bater a meta no meio do ciclo (projeção por dias trabalhados e média diária).

Privacidade (LGPD):
- Todas as consultas rodam estritamente no DuckDB local (`read_only=True`) ou em memória.
- Nenhuma das colunas pessoais de moradores (`nome_morador`, `endereco`, `hidrometro`,
  `referencia`, `historico_movimentacao`, `parecer`) é lida, retornada ou exportada.
- A coluna `matricula_unidade_comercial` é exibida exclusivamente na auditoria local
  (tabela paginada e CSV local), sem jamais trafegar para a API da IA ou relatórios executivos.
- Nenhuma coordenada ou registro operacional trafega para a API da IA.
"""

from __future__ import annotations

import csv
import io
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, BinaryIO, Sequence

import duckdb
import pandas as pd

from dominio.corte.banco import (
    STATUS_CONCLUIDO_CHAVE,
    TABELA_EQUIPES,
    TABELA_FECHAMENTO,
    TABELA_SERVICOS,
    _EXPR_REGIONAL_FECHAMENTO_SQL,
    _ordenar_regionais,
    _usar_conexao,
    listar_ciclos_banco,
    normalizar_chave_texto,
    normalizar_codigo_equipe,
    normalizar_veiculo,
)
from core.config import META_CARRO_PADRAO, META_MOTO_PADRAO, VEICULO_PADRAO
from core.dados import resolver_nome_ciclo
from core.geo import (
    SERGIPE_LAT_MAX,
    SERGIPE_LAT_MIN,
    SERGIPE_LON_MAX,
    SERGIPE_LON_MIN,
    extrair_horario_inicio_fim,
    gerar_link_google_maps,
    normalizar_coordenada_sergipe,
)

# -----------------------------------------------------------------------------
# Constantes e Metadados das Anomalias e Semáforo
# -----------------------------------------------------------------------------
ANOMALIA_SEM_GPS: str = "sem_gps"
ANOMALIA_COORD_REPETIDA: str = "coord_repetida"
ANOMALIA_RAJADA_TEMPORAL: str = "rajada_temporal"
ANOMALIA_DESLOCAMENTO_SUSPEITO: str = "deslocamento_suspeito"
ANOMALIA_SEQ_IMPRODUTIVAS: str = "seq_improdutivas"

ORDEM_ANOMALIAS: tuple[str, ...] = (
    ANOMALIA_SEM_GPS,
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_SEQ_IMPRODUTIVAS,
)

METADADOS_ANOMALIAS: dict[str, dict[str, Any]] = {
    ANOMALIA_SEM_GPS: {
        "rotulo": "Sem GPS",
        "icone": "📡",
        "rotulo_completo": "📡 Sem GPS",
        "severidade": "Média",
        "cor": "#F59E0B",
        "descricao": "Registros sem coordenada válida em Sergipe em ciclos com cobertura de GPS.",
    },
    ANOMALIA_COORD_REPETIDA: {
        "rotulo": "Coordenada Repetida",
        "icone": "📍",
        "rotulo_completo": "📍 Coordenada Repetida",
        "severidade": "Alta",
        "cor": "#EF4444",
        "descricao": "3+ baixas do mesmo operador na mesma coordenada exata no mesmo dia.",
    },
    ANOMALIA_RAJADA_TEMPORAL: {
        "rotulo": "Rajada Temporal",
        "icone": "⚡",
        "rotulo_completo": "⚡ Rajada Temporal",
        "severidade": "Alta",
        "cor": "#EC4899",
        "descricao": "3+ OS finalizadas no mesmo minuto ou OS com duração zerada.",
    },
    ANOMALIA_DESLOCAMENTO_SUSPEITO: {
        "rotulo": "Deslocamento Suspeito",
        "icone": "🚀",
        "rotulo_completo": "🚀 Deslocamento Suspeito",
        "severidade": "Alta",
        "cor": "#8B5CF6",
        "descricao": "Distância incompatível com o intervalo de tempo entre duas OS consecutivas.",
    },
    ANOMALIA_SEQ_IMPRODUTIVAS: {
        "rotulo": "Sequência de Improdutivas",
        "icone": "🔁",
        "rotulo_completo": "🔁 Sequência de Improdutivas",
        "severidade": "Média",
        "cor": "#F97316",
        "descricao": "5+ registros consecutivos de Não Concluído do mesmo operador.",
    },
}

SEMAFORO_VERDE: str = "verde"
SEMAFORO_AMARELO: str = "amarelo"
SEMAFORO_VERMELHO: str = "vermelho"

ORDEM_SEMAFORO: tuple[str, ...] = (
    SEMAFORO_VERMELHO,
    SEMAFORO_AMARELO,
    SEMAFORO_VERDE,
)

METADADOS_SEMAFORO: dict[str, dict[str, str]] = {
    SEMAFORO_VERDE: {
        "rotulo": "Verde",
        "badge": "🟢 Verde",
        "cor": "#10B981",
    },
    SEMAFORO_AMARELO: {
        "rotulo": "Amarelo",
        "badge": "🟡 Amarelo",
        "cor": "#F59E0B",
    },
    SEMAFORO_VERMELHO: {
        "rotulo": "Vermelho",
        "badge": "🔴 Vermelho",
        "cor": "#EF4444",
    },
}

COLUNAS_EXPORTACAO_ANOMALIAS: tuple[tuple[str, str], ...] = (
    ("tipo_rotulo", "Tipo de Anomalia"),
    ("severidade", "Severidade"),
    ("ciclo", "Ciclo"),
    ("data", "Data"),
    ("inicio_fim", "Horário (Início - Fim)"),
    ("ordem_servico", "Ordem de Serviço"),
    ("matricula", "Matrícula"),
    ("equipe", "Equipe / Colaborador"),
    ("codigo_equipe", "Código Equipe"),
    ("tipo_veiculo", "Veículo"),
    ("regional", "Regional"),
    ("cidade", "Cidade"),
    ("bairro", "Bairro"),
    ("tipo_atividade", "Tipo de Atividade"),
    ("tipo_servico", "Tipo de Serviço"),
    ("status_atividade", "Status"),
    ("detalhe", "Detalhe do Desvio"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    ("google_maps_url", "Link Google Maps"),
)

# Colunas LGPD estritamente proibidas em qualquer retorno ou leitura de extração TOA
_COLUNAS_LGPD_BLOQUEADAS: frozenset[str] = frozenset(
    {
        "nome_morador",
        "endereco",
        "matricula_unidade_comercial",
        "hidrometro",
        "referencia",
        "historico_movimentacao",
        "parecer",
    }
)


@dataclass(frozen=True)
class ParametrosAuditoria:
    """Limiares configuráveis para os 5 detectores de anomalia em campo."""

    cobertura_gps_min_pct: float = 50.0
    min_coord_repetida: int = 3
    min_rajada_mesmo_minuto: int = 3
    incluir_duracao_zero_rajada: bool = True
    velocidade_max_kmh: float = 110.0
    distancia_min_deslocamento_km: float = 1.5
    min_seq_improdutivas: int = 5


# -----------------------------------------------------------------------------
# Helpers SQL para Normalização Geográfica (Paridade 100% com `geo.py`)
# -----------------------------------------------------------------------------
def _expr_normalizar_eixo_sql(col_sql: str, vmin: float, vmax: float) -> str:
    """Gera expressão DuckDB SQL equivalente a `geo._normalizar_eixo(raw, vmin, vmax)`.

    Regras preservadas:
    - Aceita ponto ou vírgula decimal.
    - Rejeita nulos, vazios, zeros e valores não finitos.
    - Só reescalona por `10^k` (`k=1..9`) quando o valor veio sem ponto decimal
      ou com artefato `.0` de Excel para `|v| > 90`.
    - Nunca distorce coordenadas decimais reais fora da caixa geográfica de Sergipe.
    """
    s = f"REPLACE(REPLACE(TRIM(COALESCE(CAST({col_sql} AS VARCHAR), '')), ' ', ''), ',', '.')"
    v = f"TRY_CAST({s} AS DOUBLE)"
    eh_int_ou_excel = (
        f"(POSITION('.' IN {s}) = 0 "
        f"OR (regexp_matches({s}, '^[+-]?[0-9]+\\.0+$') AND ABS({v}) > 90.0))"
    )

    ramos: list[str] = [
        f"WHEN {v} IS NULL OR NOT isfinite({v}) OR {v} = 0.0 THEN NULL",
        f"WHEN {v} BETWEEN {vmin} AND {vmax} THEN ROUND({v}, 6)",
        f"WHEN (-({v})) BETWEEN {vmin} AND {vmax} THEN ROUND(-({v}), 6)",
    ]
    for k in range(1, 10):
        div = float(10**k)
        ramos.append(
            f"WHEN {eh_int_ou_excel} AND ({v} / {div}) BETWEEN {vmin} AND {vmax} "
            f"THEN ROUND({v} / {div}, 6)"
        )
        ramos.append(
            f"WHEN {eh_int_ou_excel} AND (-({v}) / {div}) BETWEEN {vmin} AND {vmax} "
            f"THEN ROUND(-({v}) / {div}, 6)"
        )
    ramos.append("ELSE NULL")
    return "CASE " + " ".join(ramos) + " END"


def _normalizar_busca(texto: Any) -> str:
    if texto is None:
        return ""
    s = unicodedata.normalize("NFKD", str(texto).strip())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(s.casefold().split())


def _formatar_data_br(data_iso: str | None, fallback: str = "") -> str:
    if not data_iso:
        return fallback
    try:
        return datetime.strptime(str(data_iso)[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return fallback or str(data_iso)


def _formatar_ociosidade_texto(minutos: int | None) -> str:
    if minutos is None:
        return "Sem registro no dia"
    m = max(0, int(minutos))
    if m < 60:
        return f"{m} min"
    horas = m // 60
    resto = m % 60
    if resto == 0:
        return f"{horas}h"
    return f"{horas}h {resto:02d}min"


def _parse_hora_para_minutos(valor: str | time | datetime | None) -> int | None:
    """Converte `HH:MM`, `HH:MM:SS`, `time` ou `datetime` em minutos desde 00:00."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.hour * 60 + valor.minute
    if isinstance(valor, time):
        return valor.hour * 60 + valor.minute
    s = str(valor).strip()
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$", s)
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _minutos_para_hhmm(minutos: int | None) -> str:
    if minutos is None:
        return ""
    m = int(minutos) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _formatar_numero_ptbr(valor: float, casas: int = 1) -> str:
    return f"{float(valor):.{casas}f}".replace(".", ",")


# -----------------------------------------------------------------------------
# 1. Opções de Filtros da Visão de Auditoria & Monitoramento
# -----------------------------------------------------------------------------
def obter_opcoes_filtros_auditoria_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
) -> dict[str, Any]:
    """Retorna ciclos (com cobertura GPS), regionais, veículos, equipes e datas do DuckDB."""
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
                ) AS com_coord,
                COUNT(DISTINCT _data_atividade) AS dias_op
            FROM {TABELA_FECHAMENTO}
            GROUP BY ciclo
            """
        ).fetchall()

        cobertura_por_ciclo: dict[str, dict[str, Any]] = {}
        for r in rows_cov:
            c_nome = str(r[0])
            tot = int(r[1] or 0)
            com_c = int(r[2] or 0)
            dias_op = int(r[3] or 0)
            pct = round((com_c / tot) * 100.0, 1) if tot > 0 else 0.0
            cobertura_por_ciclo[c_nome] = {
                "total": tot,
                "com_coord": com_c,
                "pct": pct,
                "dias_operacao": dias_op,
            }

        ciclo_sugerido = ciclos[-1] if ciclos else None
        for c in reversed(ciclos):
            if cobertura_por_ciclo.get(c, {}).get("pct", 0.0) >= 50.0:
                ciclo_sugerido = c
                break

        where_sql = ""
        params: list[Any] = []
        if ciclo_resolvido:
            where_sql = "WHERE f.ciclo = ?"
            params.append(ciclo_resolvido)
        and_prefix = "AND" if where_sql else "WHERE"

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
        datas_raw = con.execute(
            f"""
            SELECT
                CAST(f._data_atividade AS VARCHAR) AS data_iso,
                COUNT(*) AS total,
                COUNT(DISTINCT TRIM(COALESCE(e.colaborador, f.equipe))) AS equipes
            FROM {TABELA_FECHAMENTO} AS f
            LEFT JOIN {TABELA_EQUIPES} AS e ON f._codigo_equipe_norm = e.codigo_equipe_norm
            {where_sql}
            {and_prefix} f._data_atividade IS NOT NULL
            GROUP BY 1
            ORDER BY 1 DESC
            """,
            params,
        ).fetchall()

    datas_fmt = [
        {
            "data_iso": str(r[0]),
            "rotulo": _formatar_data_br(str(r[0])),
            "total": int(r[1] or 0),
            "equipes": int(r[2] or 0),
        }
        for r in datas_raw
    ]
    veiculos_ord = [v for v in ("Moto", "Carro") if v in veiculos_raw]
    for v in veiculos_raw:
        if v not in veiculos_ord:
            veiculos_ord.append(v)

    return {
        "ciclos": ciclos,
        "ciclo_selecionado": ciclo_resolvido,
        "ciclo_sugerido": ciclo_sugerido,
        "cobertura_gps_por_ciclo": cobertura_por_ciclo,
        "regionais": _ordenar_regionais(regionais_raw),
        "veiculos": veiculos_ord or ["Moto", "Carro"],
        "equipes": equipes_raw,
        "datas": datas_fmt,
    }


# -----------------------------------------------------------------------------
# 2. Detector Automático das 5 Anomalias de Campo via SQL no DuckDB
# -----------------------------------------------------------------------------
def detectar_anomalias_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
    regionais: Sequence[str] | None = None,
    veiculos: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    tipos_anomalia: Sequence[str] | None = None,
    busca_texto: str | None = None,
    mapa_veiculos: dict[str, str] | None = None,
    parametros: ParametrosAuditoria | None = None,
    pagina: int = 1,
    tamanho_pagina: int = 50,
) -> dict[str, Any]:
    """Executa os 5 detectores de anomalias operacionais diretamente via SQL no DuckDB.

    Privacidade (LGPD): consulta estritamente local (`read_only=True`); jamais lê colunas
    pessoais de moradores (`nome_morador`, `endereco`, `hidrometro`, `referencia`,
    `historico_movimentacao`, `parecer`). A coluna `matricula_unidade_comercial` é exposta
    exclusivamente na auditoria local (tabela e CSV), sem trafegar para a API da IA.
    """
    cfg = parametros or ParametrosAuditoria()
    ciclos_disp = listar_ciclos_banco(fonte)["ciclos"]
    ciclo_resolvido: str | None = None
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos_disp)
        if not res_c.get("encontrado"):
            return {
                "encontrado": False,
                "erro": f"Ciclo '{ciclo}' não encontrado na base.",
                "ciclos_disponiveis": ciclos_disp,
                "resumo": {
                    "total_registros_analisados": 0,
                    "total_anomalias_escopo": 0,
                    "total_filtrado": 0,
                    "equipes_com_anomalias": 0,
                    "contagem_por_tipo": {t: 0 for t in ORDEM_ANOMALIAS},
                    "ciclos_sem_cobertura_gps": [],
                },
                "anomalias": [],
                "itens_pagina": [],
                "paginacao": {
                    "pagina": 1,
                    "tamanho_pagina": max(1, int(tamanho_pagina)),
                    "total_itens": 0,
                    "total_paginas": 1,
                },
                "ranking_equipes": [],
            }
        ciclo_resolvido = res_c["ciclo"]

    mapa_fallback = {
        normalizar_chave_texto(k): normalizar_veiculo(v, fallback=VEICULO_PADRAO)
        for k, v in (mapa_veiculos or {}).items()
        if normalizar_chave_texto(k)
    }
    veiculos_filtro = {
        normalizar_veiculo(v, fallback="")
        for v in (veiculos or [])
        if normalizar_veiculo(v, fallback="") in {"Moto", "Carro"}
    }
    tipos_filtro = {str(t).strip() for t in (tipos_anomalia or []) if str(t).strip() in METADADOS_ANOMALIAS}
    termo_busca = _normalizar_busca(busca_texto)

    condicoes: list[str] = ["1 = 1"]
    params_base: list[Any] = []
    if ciclo_resolvido:
        condicoes.append("f.ciclo = ?")
        params_base.append(ciclo_resolvido)
    if regionais:
        regs_limpos = [str(r).strip() for r in regionais if str(r).strip()]
        if regs_limpos:
            ph = ", ".join(["?"] * len(regs_limpos))
            condicoes.append(f"({_EXPR_REGIONAL_FECHAMENTO_SQL}) IN ({ph})")
            params_base.extend(regs_limpos)
    if equipes:
        eqs_limpos = [str(e).strip() for e in equipes if str(e).strip()]
        if eqs_limpos:
            ph = ", ".join(["?"] * len(eqs_limpos))
            condicoes.append(f"TRIM(COALESCE(e.colaborador, f.equipe)) IN ({ph})")
            params_base.extend(eqs_limpos)

    where_base = " AND ".join(condicoes)

    expr_lon_dir = _expr_normalizar_eixo_sql("f.coordenada_x", SERGIPE_LON_MIN, SERGIPE_LON_MAX)
    expr_lat_dir = _expr_normalizar_eixo_sql("f.coordenada_y", SERGIPE_LAT_MIN, SERGIPE_LAT_MAX)
    expr_lat_inv = _expr_normalizar_eixo_sql("f.coordenada_x", SERGIPE_LAT_MIN, SERGIPE_LAT_MAX)
    expr_lon_inv = _expr_normalizar_eixo_sql("f.coordenada_y", SERGIPE_LON_MIN, SERGIPE_LON_MAX)

    where_ciclo_global = "f.ciclo = ?" if ciclo_resolvido else "1 = 1"
    params_ciclo_global: list[Any] = [ciclo_resolvido] if ciclo_resolvido else []

    # CTE compartilhada: projeção 100% operacional (LGPD-safe) + GPS/tempos normalizados em SQL
    cte_base = f"""
        WITH cobertura_ciclo_raw AS (
            SELECT
                f.ciclo,
                {expr_lon_dir} AS _lon_dir,
                {expr_lat_dir} AS _lat_dir,
                {expr_lat_inv} AS _lat_inv,
                {expr_lon_inv} AS _lon_inv
            FROM {TABELA_FECHAMENTO} AS f
            WHERE {where_ciclo_global}
        ),
        cobertura_ciclo AS (
            SELECT
                ciclo,
                COUNT(*) AS total_ciclo,
                COUNT(*) FILTER (
                    WHERE (_lat_dir IS NOT NULL AND _lon_dir IS NOT NULL)
                       OR (_lat_inv IS NOT NULL AND _lon_inv IS NOT NULL)
                ) AS com_gps_ciclo,
                ROUND(
                    COUNT(*) FILTER (
                        WHERE (_lat_dir IS NOT NULL AND _lon_dir IS NOT NULL)
                           OR (_lat_inv IS NOT NULL AND _lon_inv IS NOT NULL)
                    ) * 100.0
                    / NULLIF(COUNT(*), 0),
                    2
                ) AS cobertura_gps_pct
            FROM cobertura_ciclo_raw
            GROUP BY ciclo
        ),
        raw_op AS (
            SELECT
                ROW_NUMBER() OVER () AS row_seq,
                COALESCE(NULLIF(TRIM(CAST(f.id AS VARCHAR)), ''), '') AS id_reg,
                f.ciclo,
                CAST(f._data_atividade AS VARCHAR) AS data_iso,
                f.data AS data_original,
                TRIM(COALESCE(f.inicio_fim, '')) AS inicio_fim,
                TRIM(COALESCE(f.duracao, '')) AS duracao,
                TRIM(COALESCE(f.ordem_servico, '')) AS ordem_servico,
                TRIM(COALESCE(CAST(f.matricula_unidade_comercial AS VARCHAR), '')) AS matricula,
                TRIM(COALESCE(f.status_atividade, '')) AS status_atividade,
                TRIM(COALESCE(f._status_norm, '')) AS status_norm,
                TRIM(COALESCE(f.tipo_atividade, '')) AS tipo_atividade,
                TRIM(COALESCE(f.descricao_servico, '')) AS descricao_servico,
                TRIM(COALESCE(f.motivo_nao_execucao_padronizado, f.motivo_nao_execucao, '')) AS motivo_nao_execucao,
                TRIM(COALESCE(f.bairro, '')) AS bairro,
                TRIM(COALESCE(f.cidade, '')) AS cidade,
                {_EXPR_REGIONAL_FECHAMENTO_SQL} AS regional,
                COALESCE(NULLIF(TRIM(f._codigo_equipe_norm), ''), '') AS codigo_equipe,
                TRIM(COALESCE(e.colaborador, f.equipe, '')) AS equipe,
                (e.codigo_equipe_norm IS NOT NULL) AS equipe_cadastrada,
                COALESCE(NULLIF(TRIM(e.tipo_veiculo), ''), '{VEICULO_PADRAO}') AS tipo_veiculo,
                (TRIM(COALESCE(f.coordenada_x, '')) <> '' AND TRIM(COALESCE(f.coordenada_y, '')) <> '') AS tem_coord_bruta,
                {expr_lon_dir} AS _lon_dir,
                {expr_lat_dir} AS _lat_dir,
                {expr_lat_inv} AS _lat_inv,
                {expr_lon_inv} AS _lon_inv,
                CASE
                    WHEN regexp_matches(TRIM(COALESCE(f.inicio_fim, '')), '^([01]?[0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?\\s*-\\s*([01]?[0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$')
                    THEN CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 1)), ':', 1) AS INTEGER) * 60
                       + CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 1)), ':', 2) AS INTEGER)
                    ELSE NULL
                END AS min_ini,
                CASE
                    WHEN regexp_matches(TRIM(COALESCE(f.inicio_fim, '')), '^([01]?[0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?\\s*-\\s*([01]?[0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$')
                    THEN CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 1) AS INTEGER) * 60
                       + CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 2) AS INTEGER)
                    ELSE NULL
                END AS _min_fim_raw,
                CASE
                    WHEN regexp_matches(TRIM(COALESCE(f.duracao, '')), '^[0-9]{{1,3}}:[0-5][0-9]:[0-5][0-9]$') THEN
                        ROUND(
                            CAST(split_part(TRIM(f.duracao), ':', 1) AS DOUBLE) * 60.0
                            + CAST(split_part(TRIM(f.duracao), ':', 2) AS DOUBLE)
                            + CAST(split_part(TRIM(f.duracao), ':', 3) AS DOUBLE) / 60.0,
                            2
                        )
                    WHEN regexp_matches(TRIM(COALESCE(f.duracao, '')), '^[0-9]{{1,3}}:[0-5][0-9]$') THEN
                        ROUND(
                            CAST(split_part(TRIM(f.duracao), ':', 1) AS DOUBLE) * 60.0
                            + CAST(split_part(TRIM(f.duracao), ':', 2) AS DOUBLE),
                            2
                        )
                    ELSE NULL
                END AS duracao_min
            FROM {TABELA_FECHAMENTO} AS f
            LEFT JOIN {TABELA_EQUIPES} AS e
                ON f._codigo_equipe_norm = e.codigo_equipe_norm
            WHERE {where_base}
        ),
        base AS (
            SELECT
                *,
                CASE
                    WHEN _lat_dir IS NOT NULL AND _lon_dir IS NOT NULL THEN _lat_dir
                    WHEN _lat_inv IS NOT NULL AND _lon_inv IS NOT NULL THEN _lat_inv
                    ELSE NULL
                END AS lat,
                CASE
                    WHEN _lat_dir IS NOT NULL AND _lon_dir IS NOT NULL THEN _lon_dir
                    WHEN _lat_inv IS NOT NULL AND _lon_inv IS NOT NULL THEN _lon_inv
                    ELSE NULL
                END AS lon,
                CASE
                    WHEN min_ini IS NOT NULL AND _min_fim_raw IS NOT NULL AND _min_fim_raw < min_ini
                        THEN _min_fim_raw + 1440
                    ELSE _min_fim_raw
                END AS min_fim,
                CASE
                    WHEN _min_fim_raw IS NOT NULL THEN
                        LPAD(CAST((_min_fim_raw // 60) % 24 AS VARCHAR), 2, '0')
                        || ':'
                        || LPAD(CAST(_min_fim_raw % 60 AS VARCHAR), 2, '0')
                    ELSE NULL
                END AS hora_fim_hhmm
            FROM raw_op
        ),
        -- 1. Sem GPS (somente em ciclos com cobertura >= cobertura_gps_min_pct)
        anom_sem_gps AS (
            SELECT
                '{ANOMALIA_SEM_GPS}' AS tipo_anomalia,
                b.row_seq, b.ciclo, b.data_iso, b.data_original, b.inicio_fim, b.ordem_servico,
                b.equipe, b.codigo_equipe, b.equipe_cadastrada, b.tipo_veiculo, b.regional,
                b.cidade, b.bairro, b.tipo_atividade, b.status_atividade, b.lat, b.lon,
                CASE
                    WHEN b.tem_coord_bruta THEN 'Coordenada inválida ou fora de Sergipe (ciclo com ' || CAST(c.cobertura_gps_pct AS VARCHAR) || '% GPS)'
                    ELSE 'Registro sem coordenada GPS (ciclo com ' || CAST(c.cobertura_gps_pct AS VARCHAR) || '% GPS)'
                END AS detalhe,
                CAST(c.cobertura_gps_pct AS DOUBLE) AS metrica_valor,
                b.matricula,
                b.descricao_servico
            FROM base AS b
            JOIN cobertura_ciclo AS c ON b.ciclo = c.ciclo
            WHERE (b.lat IS NULL OR b.lon IS NULL)
              AND c.cobertura_gps_pct >= ?
        ),
        -- 2. Coordenada Repetida (3+ baixas do mesmo operador na mesma coordenada exata no mesmo dia)
        coord_cnt AS (
            SELECT
                *,
                COUNT(*) OVER (
                    PARTITION BY equipe, data_iso, ROUND(lat, 6), ROUND(lon, 6)
                ) AS qtd_mesma_coord
            FROM base
            WHERE lat IS NOT NULL AND lon IS NOT NULL
              AND data_iso IS NOT NULL AND equipe <> ''
        ),
        anom_coord_rep AS (
            SELECT
                '{ANOMALIA_COORD_REPETIDA}' AS tipo_anomalia,
                row_seq, ciclo, data_iso, data_original, inicio_fim, ordem_servico,
                equipe, codigo_equipe, equipe_cadastrada, tipo_veiculo, regional,
                cidade, bairro, tipo_atividade, status_atividade, lat, lon,
                CAST(qtd_mesma_coord AS VARCHAR) || ' baixas na mesma coordenada exata no dia ('
                    || CAST(ROUND(lat, 5) AS VARCHAR) || ', ' || CAST(ROUND(lon, 5) AS VARCHAR) || ')' AS detalhe,
                CAST(qtd_mesma_coord AS DOUBLE) AS metrica_valor,
                matricula,
                descricao_servico
            FROM coord_cnt
            WHERE qtd_mesma_coord >= ?
        ),
        -- 3. Rajada Temporal (3+ OS finalizadas no mesmo minuto OU duração zerada)
        rajada_cnt AS (
            SELECT
                *,
                CASE
                    WHEN hora_fim_hhmm IS NOT NULL AND data_iso IS NOT NULL AND equipe <> ''
                    THEN COUNT(*) OVER (PARTITION BY equipe, data_iso, hora_fim_hhmm)
                    ELSE 0
                END AS qtd_mesmo_minuto,
                (
                    (duracao_min IS NOT NULL AND duracao_min = 0.0)
                    OR (min_ini IS NOT NULL AND min_fim IS NOT NULL AND min_fim = min_ini)
                ) AS eh_duracao_zero
            FROM base
        ),
        anom_rajada AS (
            SELECT
                '{ANOMALIA_RAJADA_TEMPORAL}' AS tipo_anomalia,
                row_seq, ciclo, data_iso, data_original, inicio_fim, ordem_servico,
                equipe, codigo_equipe, equipe_cadastrada, tipo_veiculo, regional,
                cidade, bairro, tipo_atividade, status_atividade, lat, lon,
                CASE
                    WHEN qtd_mesmo_minuto >= ? AND (? AND eh_duracao_zero) THEN
                        CAST(qtd_mesmo_minuto AS VARCHAR) || ' OS finalizadas às ' || hora_fim_hhmm || ' + duração zerada (00:00)'
                    WHEN qtd_mesmo_minuto >= ? THEN
                        CAST(qtd_mesmo_minuto AS VARCHAR) || ' OS finalizadas no mesmo minuto (' || hora_fim_hhmm || ')'
                    ELSE
                        'OS registrada com duração zerada (00:00)'
                END AS detalhe,
                CAST(GREATEST(qtd_mesmo_minuto, CASE WHEN eh_duracao_zero THEN 1 ELSE 0 END) AS DOUBLE) AS metrica_valor,
                matricula,
                descricao_servico
            FROM rajada_cnt
            WHERE qtd_mesmo_minuto >= ?
               OR (? AND eh_duracao_zero)
        ),
        -- 4. Deslocamento Suspeito (Haversine SQL entre OS consecutivas do mesmo operador no dia)
        desl_seq AS (
            SELECT
                *,
                LAG(lat) OVER (
                    PARTITION BY equipe, data_iso
                    ORDER BY min_ini, min_fim, ordem_servico, row_seq
                ) AS prev_lat,
                LAG(lon) OVER (
                    PARTITION BY equipe, data_iso
                    ORDER BY min_ini, min_fim, ordem_servico, row_seq
                ) AS prev_lon,
                LAG(min_fim) OVER (
                    PARTITION BY equipe, data_iso
                    ORDER BY min_ini, min_fim, ordem_servico, row_seq
                ) AS prev_min_fim,
                LAG(ordem_servico) OVER (
                    PARTITION BY equipe, data_iso
                    ORDER BY min_ini, min_fim, ordem_servico, row_seq
                ) AS prev_os
            FROM base
            WHERE lat IS NOT NULL AND lon IS NOT NULL
              AND min_ini IS NOT NULL AND min_fim IS NOT NULL
              AND data_iso IS NOT NULL AND equipe <> ''
        ),
        desl_calc AS (
            SELECT
                *,
                (min_ini - prev_min_fim) AS intervalo_min,
                ROUND(
                    2.0 * 6371.0088 * ASIN(SQRT(
                        LEAST(
                            1.0,
                            POWER(SIN(RADIANS(lat - prev_lat) / 2.0), 2)
                            + COS(RADIANS(prev_lat)) * COS(RADIANS(lat))
                            * POWER(SIN(RADIANS(lon - prev_lon) / 2.0), 2)
                        )
                    )),
                    2
                ) AS dist_km
            FROM desl_seq
            WHERE prev_lat IS NOT NULL AND prev_lon IS NOT NULL AND prev_min_fim IS NOT NULL
        ),
        anom_deslocamento AS (
            SELECT
                '{ANOMALIA_DESLOCAMENTO_SUSPEITO}' AS tipo_anomalia,
                row_seq, ciclo, data_iso, data_original, inicio_fim, ordem_servico,
                equipe, codigo_equipe, equipe_cadastrada, tipo_veiculo, regional,
                cidade, bairro, tipo_atividade, status_atividade, lat, lon,
                CASE
                    WHEN intervalo_min <= 0 THEN
                        REPLACE(CAST(dist_km AS VARCHAR), '.', ',') || ' km em '
                        || CAST(intervalo_min AS VARCHAR) || ' min (horário simultâneo/sobreposto desde OS '
                        || COALESCE(NULLIF(prev_os, ''), 'anterior') || ')'
                    ELSE
                        REPLACE(CAST(dist_km AS VARCHAR), '.', ',') || ' km em '
                        || CAST(intervalo_min AS VARCHAR) || ' min ('
                        || REPLACE(CAST(ROUND(dist_km / (intervalo_min / 60.0), 1) AS VARCHAR), '.', ',')
                        || ' km/h em linha reta desde OS ' || COALESCE(NULLIF(prev_os, ''), 'anterior') || ')'
                END AS detalhe,
                CASE
                    WHEN intervalo_min <= 0 THEN 999.0 + dist_km
                    ELSE ROUND(dist_km / (intervalo_min / 60.0), 1)
                END AS metrica_valor,
                matricula,
                descricao_servico
            FROM desl_calc
            WHERE dist_km >= ?
              AND (
                  intervalo_min <= 0
                  OR (dist_km / (intervalo_min / 60.0)) > ?
              )
        ),
        -- 5. Sequência de Improdutivas (5+ Não Concluído consecutivas via Gaps-and-Islands)
        seq_ord AS (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY ciclo, equipe
                    ORDER BY data_iso NULLS LAST, COALESCE(min_ini, 999999), COALESCE(min_fim, 999999), ordem_servico, row_seq
                ) AS rn_geral,
                ROW_NUMBER() OVER (
                    PARTITION BY ciclo, equipe, status_norm
                    ORDER BY data_iso NULLS LAST, COALESCE(min_ini, 999999), COALESCE(min_fim, 999999), ordem_servico, row_seq
                ) AS rn_status
            FROM base
            WHERE equipe <> ''
        ),
        seq_ilhas AS (
            SELECT
                *,
                (rn_geral - rn_status) AS id_ilha
            FROM seq_ord
            WHERE status_norm = 'nao concluido'
        ),
        seq_contagem AS (
            SELECT
                *,
                COUNT(*) OVER (PARTITION BY ciclo, equipe, id_ilha) AS tam_seq,
                ROW_NUMBER() OVER (
                    PARTITION BY ciclo, equipe, id_ilha
                    ORDER BY rn_geral
                ) AS pos_seq
            FROM seq_ilhas
        ),
        anom_seq_improd AS (
            SELECT
                '{ANOMALIA_SEQ_IMPRODUTIVAS}' AS tipo_anomalia,
                row_seq, ciclo, data_iso, data_original, inicio_fim, ordem_servico,
                equipe, codigo_equipe, equipe_cadastrada, tipo_veiculo, regional,
                cidade, bairro, tipo_atividade, status_atividade, lat, lon,
                'Sequência de ' || CAST(tam_seq AS VARCHAR) || ' improdutivas consecutivas (item '
                    || CAST(pos_seq AS VARCHAR) || '/' || CAST(tam_seq AS VARCHAR) || ')' AS detalhe,
                CAST(tam_seq AS DOUBLE) AS metrica_valor,
                matricula,
                descricao_servico
            FROM seq_contagem
            WHERE tam_seq >= ?
        ),
        todas_anomalias AS (
            SELECT * FROM anom_sem_gps
            UNION ALL
            SELECT * FROM anom_coord_rep
            UNION ALL
            SELECT * FROM anom_rajada
            UNION ALL
            SELECT * FROM anom_deslocamento
            UNION ALL
            SELECT * FROM anom_seq_improd
        )
    """

    sql_anomalias = (
        cte_base
        + """
        SELECT
            tipo_anomalia,
            ciclo,
            data_iso,
            data_original,
            inicio_fim,
            ordem_servico,
            equipe,
            codigo_equipe,
            equipe_cadastrada,
            tipo_veiculo,
            regional,
            cidade,
            bairro,
            tipo_atividade,
            status_atividade,
            lat,
            lon,
            detalhe,
            metrica_valor,
            matricula,
            descricao_servico
        FROM todas_anomalias
        ORDER BY
            data_iso DESC NULLS LAST,
            equipe ASC,
            inicio_fim ASC,
            tipo_anomalia ASC,
            ordem_servico ASC
        """
    )

    sql_cobertura = f"""
        WITH raw_c AS (
            SELECT
                f.ciclo,
                {expr_lon_dir} AS _lon_dir,
                {expr_lat_dir} AS _lat_dir,
                {expr_lat_inv} AS _lat_inv,
                {expr_lon_inv} AS _lon_inv,
                TRIM(COALESCE(e.colaborador, f.equipe, '')) AS equipe,
                (e.codigo_equipe_norm IS NOT NULL) AS equipe_cadastrada,
                COALESCE(NULLIF(TRIM(e.tipo_veiculo), ''), '{VEICULO_PADRAO}') AS tipo_veiculo
            FROM {TABELA_FECHAMENTO} AS f
            LEFT JOIN {TABELA_EQUIPES} AS e
                ON f._codigo_equipe_norm = e.codigo_equipe_norm
            WHERE {where_base}
        )
        SELECT
            ciclo,
            equipe,
            equipe_cadastrada,
            tipo_veiculo,
            COUNT(*) AS total,
            COUNT(*) FILTER (
                WHERE (_lat_dir IS NOT NULL AND _lon_dir IS NOT NULL)
                   OR (_lat_inv IS NOT NULL AND _lon_inv IS NOT NULL)
            ) AS com_gps
        FROM raw_c
        GROUP BY 1, 2, 3, 4
    """

    params_anomalias: list[Any] = [
        *params_ciclo_global,
        *params_base,
        float(cfg.cobertura_gps_min_pct),
        int(cfg.min_coord_repetida),
        int(cfg.min_rajada_mesmo_minuto),
        bool(cfg.incluir_duracao_zero_rajada),
        int(cfg.min_rajada_mesmo_minuto),
        int(cfg.min_rajada_mesmo_minuto),
        bool(cfg.incluir_duracao_zero_rajada),
        float(cfg.distancia_min_deslocamento_km),
        float(cfg.velocidade_max_kmh),
        int(cfg.min_seq_improdutivas),
    ]

    with _usar_conexao(fonte, read_only=True) as con:
        rows_anom = con.execute(sql_anomalias, params_anomalias).fetchall()
        rows_cov = con.execute(sql_cobertura, params_base).fetchall()

    # Calcula total analisado e cobertura por ciclo respeitando override de veículo
    totais_por_ciclo: dict[str, list[int]] = {}
    total_registros_analisados = 0
    for r_c in rows_cov:
        ciclo_r = str(r_c[0] or "")
        eq_r = str(r_c[1] or "")
        cad_r = bool(r_c[2])
        veic_db = normalizar_veiculo(r_c[3], fallback=VEICULO_PADRAO)
        veic_ef = veic_db if cad_r else mapa_fallback.get(normalizar_chave_texto(eq_r), veic_db)
        if veiculos_filtro and veic_ef not in veiculos_filtro:
            continue
        tot_r = int(r_c[4] or 0)
        gps_r = int(r_c[5] or 0)
        total_registros_analisados += tot_r
        acc = totais_por_ciclo.setdefault(ciclo_r, [0, 0])
        acc[0] += tot_r
        acc[1] += gps_r

    ciclos_sem_cobertura_gps: list[dict[str, Any]] = []
    for c_nome, (tot_c, gps_c) in sorted(totais_por_ciclo.items()):
        pct_c = round((gps_c / tot_c) * 100.0, 1) if tot_c > 0 else 0.0
        if pct_c < float(cfg.cobertura_gps_min_pct):
            ciclos_sem_cobertura_gps.append(
                {"ciclo": c_nome, "total": tot_c, "com_gps": gps_c, "cobertura_gps_pct": pct_c}
            )

    # Monta apontamentos estruturados (escopo completo p/ KPIs + filtro de tipo/busca p/ tabela)
    contagem_escopo: dict[str, int] = {t: 0 for t in ORDEM_ANOMALIAS}
    anomalias_filtradas: list[dict[str, Any]] = []
    equipes_escopo: set[str] = set()
    ranking_map: dict[str, dict[str, Any]] = {}

    for r in rows_anom:
        tipo = str(r[0])
        ciclo_r = str(r[1] or "")
        data_iso = str(r[2] or "")
        data_orig = str(r[3] or "")
        inicio_fim = str(r[4] or "")
        ordem_servico = str(r[5] or "")
        equipe_nome = str(r[6] or "")
        cod_eq = str(r[7] or "")
        cadastrada = bool(r[8])
        veic_db = normalizar_veiculo(r[9], fallback=VEICULO_PADRAO)
        veic_ef = veic_db if cadastrada else mapa_fallback.get(normalizar_chave_texto(equipe_nome), veic_db)

        if veiculos_filtro and veic_ef not in veiculos_filtro:
            continue

        contagem_escopo[tipo] = contagem_escopo.get(tipo, 0) + 1
        if equipe_nome:
            equipes_escopo.add(equipe_nome)

        # Agrega ranking por equipe no escopo
        if equipe_nome:
            rk = ranking_map.get(equipe_nome)
            if rk is None:
                rk = {
                    "equipe": equipe_nome,
                    "codigo_equipe": cod_eq,
                    "tipo_veiculo": veic_ef,
                    "regional": str(r[10] or ""),
                    "total_anomalias": 0,
                    "ultimo_dia_anomalia_iso": data_iso,
                    "ultimo_dia_anomalia": _formatar_data_br(data_iso, data_orig),
                    "ciclo_ref": ciclo_r,
                    **{t: 0 for t in ORDEM_ANOMALIAS},
                }
                ranking_map[equipe_nome] = rk
            rk["total_anomalias"] += 1
            rk[tipo] += 1
            if data_iso and (not rk["ultimo_dia_anomalia_iso"] or data_iso > rk["ultimo_dia_anomalia_iso"]):
                rk["ultimo_dia_anomalia_iso"] = data_iso
                rk["ultimo_dia_anomalia"] = _formatar_data_br(data_iso, data_orig)
                rk["ciclo_ref"] = ciclo_r

        if tipos_filtro and tipo not in tipos_filtro:
            continue

        meta_t = METADADOS_ANOMALIAS[tipo]
        lat = float(r[15]) if r[15] is not None else None
        lon = float(r[16]) if r[16] is not None else None
        maps_url = gerar_link_google_maps(lat, lon) if (lat is not None and lon is not None) else ""
        detalhe = str(r[17] or "")
        cidade = str(r[11] or "")
        bairro = str(r[12] or "")
        tipo_atividade = str(r[13] or "")
        matricula = str(r[19] or "")
        descricao_servico = str(r[20] or "")
        tipo_servico = descricao_servico or tipo_atividade

        if termo_busca:
            palheiro = _normalizar_busca(
                f"{ordem_servico} {matricula} {equipe_nome} {cod_eq} {bairro} {cidade} "
                f"{tipo_atividade} {descricao_servico} {detalhe} {meta_t['rotulo']}"
            )
            if termo_busca not in palheiro:
                continue

        anomalias_filtradas.append(
            {
                "tipo_anomalia": tipo,
                "tipo_rotulo": meta_t["rotulo"],
                "tipo_badge": meta_t["rotulo_completo"],
                "severidade": meta_t["severidade"],
                "cor": meta_t["cor"],
                "ciclo": ciclo_r,
                "data_iso": data_iso,
                "data": _formatar_data_br(data_iso, data_orig),
                "inicio_fim": inicio_fim,
                "ordem_servico": ordem_servico or "—",
                "matricula": matricula or "—",
                "equipe": equipe_nome or "Sem equipe",
                "codigo_equipe": cod_eq,
                "tipo_veiculo": veic_ef,
                "regional": str(r[10] or ""),
                "cidade": cidade,
                "bairro": bairro,
                "tipo_atividade": tipo_atividade,
                "descricao_servico": descricao_servico,
                "tipo_servico": tipo_servico or "—",
                "status_atividade": str(r[14] or ""),
                "lat": lat,
                "lon": lon,
                "google_maps_url": maps_url,
                "detalhe": detalhe,
                "metrica_valor": float(r[18]) if r[18] is not None else None,
            }
        )

    ranking_equipes = sorted(
        ranking_map.values(),
        key=lambda x: (-x["total_anomalias"], x["equipe"]),
    )

    pag = paginar_apontamentos(anomalias_filtradas, pagina=pagina, tamanho_pagina=tamanho_pagina)

    return {
        "encontrado": True,
        "ciclo_selecionado": ciclo_resolvido or "Todos os ciclos",
        "ciclos_disponiveis": ciclos_disp,
        "parametros": {
            "cobertura_gps_min_pct": cfg.cobertura_gps_min_pct,
            "min_coord_repetida": cfg.min_coord_repetida,
            "min_rajada_mesmo_minuto": cfg.min_rajada_mesmo_minuto,
            "incluir_duracao_zero_rajada": cfg.incluir_duracao_zero_rajada,
            "velocidade_max_kmh": cfg.velocidade_max_kmh,
            "distancia_min_deslocamento_km": cfg.distancia_min_deslocamento_km,
            "min_seq_improdutivas": cfg.min_seq_improdutivas,
        },
        "resumo": {
            "total_registros_analisados": total_registros_analisados,
            "total_anomalias_escopo": sum(contagem_escopo.values()),
            "total_filtrado": len(anomalias_filtradas),
            "equipes_com_anomalias": len(equipes_escopo),
            "contagem_por_tipo": contagem_escopo,
            "ciclos_sem_cobertura_gps": ciclos_sem_cobertura_gps,
        },
        "anomalias": anomalias_filtradas,
        "itens_pagina": pag["itens"],
        "paginacao": {
            "pagina": pag["pagina"],
            "tamanho_pagina": pag["tamanho_pagina"],
            "total_itens": pag["total_itens"],
            "total_paginas": pag["total_paginas"],
            "inicio_item": pag["inicio_item"],
            "fim_item": pag["fim_item"],
        },
        "ranking_equipes": ranking_equipes,
    }


def paginar_apontamentos(
    itens: Sequence[dict[str, Any]],
    *,
    pagina: int = 1,
    tamanho_pagina: int = 50,
) -> dict[str, Any]:
    """Pagina deterministicamente uma sequência de apontamentos de auditoria."""
    tam = max(1, min(int(tamanho_pagina), 500))
    total = len(itens)
    total_paginas = max(1, math.ceil(total / tam))
    pag_segura = max(1, min(int(pagina), total_paginas))
    ini = (pag_segura - 1) * tam
    fim = min(ini + tam, total)
    return {
        "pagina": pag_segura,
        "tamanho_pagina": tam,
        "total_itens": total,
        "total_paginas": total_paginas,
        "inicio_item": ini + 1 if total > 0 else 0,
        "fim_item": fim,
        "itens": list(itens[ini:fim]),
    }


def gerar_csv_anomalias(anomalias: Sequence[dict[str, Any]]) -> bytes:
    """Exporta apontamentos de anomalias em CSV (`;`, UTF-8 BOM, 100% LGPD-safe)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([rotulo for _, rotulo in COLUNAS_EXPORTACAO_ANOMALIAS])

    for item in anomalias:
        row: list[Any] = []
        for chave, _ in COLUNAS_EXPORTACAO_ANOMALIAS:
            val = item.get(chave, "")
            row.append("" if val is None else val)
        writer.writerow(row)

    return buffer.getvalue().encode("utf-8-sig")


# -----------------------------------------------------------------------------
# 3. Monitoramento Híbrido — Modo Ritmo do Ciclo (Base de Fechamento DuckDB)
# -----------------------------------------------------------------------------
def _formatar_brl_ptbr(valor: float) -> str:
    txt = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {txt}"


def consultar_monitoramento_ritmo_ciclo_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
    regionais: Sequence[str] | None = None,
    veiculos: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    metas_config: dict[str, int | float] | None = None,
    mapa_veiculos: dict[str, str] | None = None,
    veiculo_padrao: str = VEICULO_PADRAO,
    deduplicar_os: bool = True,
    dias_uteis_ciclo_esperados: int | None = None,
    limiar_amarelo_pct: float = 80.0,
    tipo_meta: str = "os",
) -> dict[str, Any]:
    """Avalia o ritmo diário e projeta o risco de cada equipe não bater a meta do ciclo.

    Semáforo (Modo Ritmo do Ciclo):
    - `verde`: meta já batida OU projeção de fechamento >= 100% da meta.
    - `amarelo`: projeção entre `limiar_amarelo_pct` (padrão 80%) e 99,9% da meta,
      OU equipe em ciclo parcial (férias/afastamento) cujo ritmo diário é compatível com a meta.
    - `vermelho`: projeção < `limiar_amarelo_pct` (risco alto de não atingir a meta)
      ou produção zerada.
    """
    eh_fat = str(tipo_meta or "").strip().lower() == "faturamento"
    tipo_meta_norm = "faturamento" if eh_fat else "os"
    ciclos_disp = listar_ciclos_banco(fonte)["ciclos"]
    if not ciclos_disp:
        return {
            "encontrado": False,
            "erro": "Nenhum ciclo encontrado na base.",
            "tipo_meta": tipo_meta_norm,
            "equipes": [],
            "resumo": {
                "total_equipes": 0,
                "verde": 0,
                "amarelo": 0,
                "vermelho": 0,
                "dias_operacao_ciclo": 0,
                "dias_ciclo_alvo": 0,
                "dias_restantes": 0,
                "em_andamento": False,
            },
        }

    ciclo_alvo: str
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos_disp)
        if not res_c.get("encontrado"):
            return {
                "encontrado": False,
                "erro": f"Ciclo '{ciclo}' não encontrado na base.",
                "ciclos_disponiveis": ciclos_disp,
                "tipo_meta": tipo_meta_norm,
                "equipes": [],
                "resumo": {
                    "total_equipes": 0,
                    "verde": 0,
                    "amarelo": 0,
                    "vermelho": 0,
                    "dias_operacao_ciclo": 0,
                    "dias_ciclo_alvo": 0,
                    "dias_restantes": 0,
                    "em_andamento": False,
                },
            }
        ciclo_alvo = res_c["ciclo"]
    else:
        ciclo_alvo = ciclos_disp[-1]

    metas: dict[str, int | float] = {
        "Moto": META_MOTO_PADRAO,
        "Carro": META_CARRO_PADRAO,
    }
    if metas_config:
        metas.update(
            {
                k: (round(float(v), 2) if eh_fat else int(round(float(v))))
                for k, v in metas_config.items()
                if k in metas and v is not None
            }
        )

    mapa_fallback = {
        normalizar_chave_texto(k): normalizar_veiculo(v, fallback=veiculo_padrao)
        for k, v in (mapa_veiculos or {}).items()
        if normalizar_chave_texto(k)
    }
    veiculos_filtro = {
        normalizar_veiculo(v, fallback="")
        for v in (veiculos or [])
        if normalizar_veiculo(v, fallback="") in {"Moto", "Carro"}
    }

    condicoes: list[str] = ["f.ciclo = ?"]
    params: list[Any] = [ciclo_alvo]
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
    where_sql = " AND ".join(condicoes)

    with _usar_conexao(fonte, read_only=True) as con:
        dias_op_row = con.execute(
            f"""
            SELECT COUNT(DISTINCT _data_atividade), MIN(_data_atividade), MAX(_data_atividade)
            FROM {TABELA_FECHAMENTO}
            WHERE ciclo = ? AND _data_atividade IS NOT NULL
            """,
            [ciclo_alvo],
        ).fetchone()
        dias_operacao_ciclo = int(dias_op_row[0] or 0)
        data_inicio_ciclo = str(dias_op_row[1]) if dias_op_row[1] else None
        data_fim_ciclo = str(dias_op_row[2]) if dias_op_row[2] else None

        rows = con.execute(
            f"""
            SELECT
                TRIM(COALESCE(e.colaborador, f.equipe, '')) AS equipe,
                COALESCE(MIN(NULLIF(TRIM(f._codigo_equipe_norm), '')), '') AS codigo_equipe,
                BOOL_OR(e.codigo_equipe_norm IS NOT NULL) AS equipe_cadastrada,
                COALESCE(MIN(NULLIF(TRIM(e.tipo_veiculo), '')), '{veiculo_padrao}') AS tipo_veiculo,
                COALESCE(MIN({_EXPR_REGIONAL_FECHAMENTO_SQL}), 'Sem Regional') AS regional,
                COUNT(*) AS total_registros,
                COALESCE(SUM(CASE WHEN f._status_norm = ? THEN 1 ELSE 0 END), 0) AS linhas_concluidas,
                COUNT(DISTINCT CASE WHEN f._status_norm = ? THEN f.ordem_servico END) AS os_unicas,
                COALESCE(SUM(CASE WHEN f._status_norm = 'nao concluido' THEN 1 ELSE 0 END), 0) AS improdutivas,
                COUNT(DISTINCT f._data_atividade) AS dias_trabalhados,
                MIN(f._data_atividade) AS primeiro_dia,
                MAX(f._data_atividade) AS ultimo_dia,
                MAX(CASE
                    WHEN TRIM(COALESCE(f.coordenada_x, '')) <> '' AND TRIM(COALESCE(f.coordenada_y, '')) <> ''
                    THEN f._data_atividade
                    ELSE NULL
                END) AS ultimo_dia_com_gps,
                COALESCE(SUM(COALESCE(
                    f.valor_item,
                    CAST(
                        CASE
                            WHEN f._status_norm = 'concluido'     THEN sv.valor_concluido
                            WHEN f._status_norm = 'nao concluido' THEN sv.valor_nao_concluido
                            ELSE CAST(0.00 AS DECIMAL(12, 2))
                        END AS DECIMAL(12, 4)
                    )
                )), 0) AS valor_total
            FROM {TABELA_FECHAMENTO} AS f
            LEFT JOIN {TABELA_EQUIPES} AS e
                ON f._codigo_equipe_norm = e.codigo_equipe_norm
            LEFT JOIN {TABELA_SERVICOS} AS sv
                ON f._descricao_servico_norm = sv.descricao_servico_norm
            WHERE {where_sql}
              AND TRIM(COALESCE(e.colaborador, f.equipe, '')) <> ''
            GROUP BY 1
            ORDER BY 1
            """,
            [STATUS_CONCLUIDO_CHAVE, STATUS_CONCLUIDO_CHAVE, *params],
        ).fetchall()

    # Define janela alvo do ciclo (permite detectar meio de ciclo vs ciclo fechado)
    if dias_uteis_ciclo_esperados is not None and int(dias_uteis_ciclo_esperados) > 0:
        dias_ciclo_alvo = max(dias_operacao_ciclo, int(dias_uteis_ciclo_esperados))
    else:
        dias_ciclo_alvo = max(dias_operacao_ciclo, 1)

    dias_restantes = max(dias_ciclo_alvo - dias_operacao_ciclo, 0)
    em_andamento = dias_restantes > 0

    itens: list[dict[str, Any]] = []
    cont_sem = {SEMAFORO_VERDE: 0, SEMAFORO_AMARELO: 0, SEMAFORO_VERMELHO: 0}

    for r in rows:
        equipe_nome = str(r[0])
        cod_eq = str(r[1])
        cadastrada = bool(r[2])
        veic_db = normalizar_veiculo(r[3], fallback=veiculo_padrao)
        veic_ef = veic_db if cadastrada else mapa_fallback.get(normalizar_chave_texto(equipe_nome), veic_db)

        if veiculos_filtro and veic_ef not in veiculos_filtro:
            continue

        regional = str(r[4] or "Sem Regional")
        total_reg = int(r[5] or 0)
        linhas_conc = int(r[6] or 0)
        os_unicas = int(r[7] or 0)
        improd = int(r[8] or 0)
        dias_trab = int(r[9] or 0)
        primeiro_dia_iso = r[10].isoformat() if isinstance(r[10], date) else (str(r[10]) if r[10] else "")
        ultimo_dia_iso = r[11].isoformat() if isinstance(r[11], date) else (str(r[11]) if r[11] else "")
        ultimo_dia_gps_iso = r[12].isoformat() if isinstance(r[12], date) else (str(r[12]) if r[12] else "")
        valor_total = round(float(r[13] or 0.0), 2)

        meta = round(float(metas.get(veic_ef, metas["Moto"])), 2) if eh_fat else int(metas.get(veic_ef, metas["Moto"]))
        os_realizadas = os_unicas if deduplicar_os else linhas_conc
        realizado_meta = valor_total if eh_fat else os_realizadas
        pct_meta = round((realizado_meta / meta) * 100.0, 1) if meta > 0 else 100.0
        saldo_faltante = round(max(float(meta) - float(realizado_meta), 0.0), 2) if eh_fat else max(int(meta) - os_realizadas, 0)
        media_diaria = round(os_realizadas / dias_trab, 2) if dias_trab > 0 else 0.0
        media_diaria_fat = round(valor_total / dias_trab, 2) if dias_trab > 0 else 0.0
        media_ref = media_diaria_fat if eh_fat else media_diaria

        # Projeção de fechamento do ciclo:
        # - Em ciclo em andamento: realizado + ritmo diário * dias restantes do ciclo.
        # - Em ciclo fechado: realizado atual (e projeção de ciclo cheio p/ detectar férias/parcial).
        if em_andamento:
            projecao_fechamento = round(realizado_meta + media_ref * dias_restantes, 2 if eh_fat else 1)
        else:
            projecao_fechamento = float(realizado_meta)

        projecao_ciclo_cheio = round(media_ref * dias_ciclo_alvo, 2 if eh_fat else 1) if dias_trab > 0 else 0.0
        pct_projecao = round((projecao_fechamento / meta) * 100.0, 1) if meta > 0 else 100.0
        pct_projecao_cheio = round((projecao_ciclo_cheio / meta) * 100.0, 1) if meta > 0 else 100.0

        ciclo_parcial = bool(dias_operacao_ciclo >= 4 and dias_trab < round(dias_operacao_ciclo * 0.75))
        ritmo_necessario = (
            round(saldo_faltante / dias_restantes, 2 if eh_fat else 1)
            if (em_andamento and dias_restantes > 0 and saldo_faltante > 0)
            else 0.0
        )

        # Classificação do Semáforo
        if realizado_meta >= meta and meta > 0:
            semaforo = SEMAFORO_VERDE
            diagnostico = "Meta batida"
        elif eh_fat:
            if em_andamento:
                if pct_projecao >= 100.0:
                    semaforo = SEMAFORO_VERDE
                    diagnostico = f"No ritmo p/ bater a meta (proj. {_formatar_brl_ptbr(projecao_fechamento)})"
                elif pct_projecao >= float(limiar_amarelo_pct):
                    semaforo = SEMAFORO_AMARELO
                    diagnostico = (
                        f"Atenção: precisa de {_formatar_brl_ptbr(ritmo_necessario)}/dia "
                        f"nos {dias_restantes} dia(s) restante(s)"
                    )
                else:
                    semaforo = SEMAFORO_VERMELHO
                    diagnostico = (
                        f"Risco alto: proj. {_formatar_numero_ptbr(pct_projecao, 1)}% — "
                        f"precisa de {_formatar_brl_ptbr(ritmo_necessario)}/dia"
                    )
            else:
                if ciclo_parcial and pct_projecao_cheio >= 100.0:
                    semaforo = SEMAFORO_AMARELO
                    diagnostico = (
                        f"Ciclo parcial ({dias_trab}/{dias_operacao_ciclo} dias) com ritmo compatível "
                        f"(proj. cheio {_formatar_brl_ptbr(projecao_ciclo_cheio)})"
                    )
                elif pct_meta >= float(limiar_amarelo_pct):
                    semaforo = SEMAFORO_AMARELO
                    diagnostico = f"Próximo da meta ({_formatar_numero_ptbr(pct_meta, 1)}% — faltaram {_formatar_brl_ptbr(saldo_faltante)})"
                else:
                    semaforo = SEMAFORO_VERMELHO
                    diagnostico = (
                        f"Abaixo da meta ({_formatar_numero_ptbr(pct_meta, 1)}% — ritmo {_formatar_brl_ptbr(media_diaria_fat)}/dia)"
                    )
        elif em_andamento:
            if pct_projecao >= 100.0:
                semaforo = SEMAFORO_VERDE
                diagnostico = f"No ritmo p/ bater a meta (proj. {_formatar_numero_ptbr(projecao_fechamento, 0)} OS)"
            elif pct_projecao >= float(limiar_amarelo_pct):
                semaforo = SEMAFORO_AMARELO
                diagnostico = (
                    f"Atenção: precisa de {_formatar_numero_ptbr(ritmo_necessario, 1)} OS/dia "
                    f"nos {dias_restantes} dia(s) restante(s)"
                )
            else:
                semaforo = SEMAFORO_VERMELHO
                diagnostico = (
                    f"Risco alto: proj. {_formatar_numero_ptbr(pct_projecao, 1)}% — "
                    f"precisa de {_formatar_numero_ptbr(ritmo_necessario, 1)} OS/dia"
                )
        else:
            if ciclo_parcial and pct_projecao_cheio >= 100.0:
                semaforo = SEMAFORO_AMARELO
                diagnostico = (
                    f"Ciclo parcial ({dias_trab}/{dias_operacao_ciclo} dias) com ritmo compatível "
                    f"(proj. cheio {_formatar_numero_ptbr(projecao_ciclo_cheio, 0)} OS)"
                )
            elif pct_meta >= float(limiar_amarelo_pct):
                semaforo = SEMAFORO_AMARELO
                diagnostico = f"Próximo da meta ({_formatar_numero_ptbr(pct_meta, 1)}% — faltaram {saldo_faltante} OS)"
            else:
                semaforo = SEMAFORO_VERMELHO
                diagnostico = (
                    f"Abaixo da meta ({_formatar_numero_ptbr(pct_meta, 1)}% — ritmo {_formatar_numero_ptbr(media_diaria, 1)} OS/dia)"
                )

        cont_sem[semaforo] += 1
        taxa_exec = round((linhas_conc / total_reg) * 100.0, 1) if total_reg > 0 else 0.0
        dia_rota_iso = ultimo_dia_gps_iso or ultimo_dia_iso

        itens.append(
            {
                "semaforo": semaforo,
                "semaforo_badge": METADADOS_SEMAFORO[semaforo]["badge"],
                "equipe": equipe_nome,
                "codigo_equipe": cod_eq,
                "tipo_veiculo": veic_ef,
                "regional": regional,
                "ciclo": ciclo_alvo,
                "os_realizadas": os_realizadas,
                "valor_total": valor_total,
                "meta": meta,
                "pct_meta": pct_meta,
                "saldo_faltante": saldo_faltante,
                "improdutivas": improd,
                "taxa_execucao_pct": taxa_exec,
                "dias_trabalhados": dias_trab,
                "dias_operacao_ciclo": dias_operacao_ciclo,
                "media_diaria_os": media_diaria,
                "media_diaria_faturamento": media_diaria_fat,
                "projecao_fechamento": projecao_fechamento,
                "pct_projecao": pct_projecao,
                "projecao_ciclo_cheio": projecao_ciclo_cheio,
                "ritmo_necessario_os_dia": ritmo_necessario,
                "ritmo_necessario_faturamento_dia": ritmo_necessario if eh_fat else None,
                "ciclo_parcial": ciclo_parcial,
                "primeiro_dia_iso": primeiro_dia_iso,
                "ultimo_dia_iso": ultimo_dia_iso,
                "ultimo_dia": _formatar_data_br(ultimo_dia_iso),
                "dia_rota_sugerido_iso": dia_rota_iso,
                "dia_rota_sugerido": _formatar_data_br(dia_rota_iso),
                "tem_gps_rota": bool(ultimo_dia_gps_iso),
                "diagnostico": diagnostico,
            }
        )

    prioridade = {SEMAFORO_VERMELHO: 0, SEMAFORO_AMARELO: 1, SEMAFORO_VERDE: 2}
    itens.sort(key=lambda x: (prioridade[x["semaforo"]], x["pct_projecao"], x["pct_meta"], x["equipe"]))

    return {
        "encontrado": True,
        "modo": "ritmo_ciclo",
        "tipo_meta": tipo_meta_norm,
        "ciclo": ciclo_alvo,
        "metas_aplicadas": metas,
        "resumo": {
            "total_equipes": len(itens),
            "verde": cont_sem[SEMAFORO_VERDE],
            "amarelo": cont_sem[SEMAFORO_AMARELO],
            "vermelho": cont_sem[SEMAFORO_VERMELHO],
            "dias_operacao_ciclo": dias_operacao_ciclo,
            "dias_ciclo_alvo": dias_ciclo_alvo,
            "dias_restantes": dias_restantes,
            "em_andamento": em_andamento,
            "data_inicio_ciclo": _formatar_data_br(data_inicio_ciclo),
            "data_fim_ciclo": _formatar_data_br(data_fim_ciclo),
        },
        "equipes": itens,
    }


# -----------------------------------------------------------------------------
# 4. Monitoramento Híbrido — Modo Tempo Real (Ociosidade TOA / Dia do Banco)
# -----------------------------------------------------------------------------
def _classificar_semaforo_ociosidade(
    ociosidade_min: int | None,
    *,
    limite_amarelo_min: int = 15,
    limite_vermelho_min: int = 60,
) -> str:
    """Classifica ociosidade em minutos no semáforo: <15m Verde, 15m-1h Amarelo, >1h/sem reg Vermelho."""
    if ociosidade_min is None:
        return SEMAFORO_VERMELHO
    if ociosidade_min < int(limite_amarelo_min):
        return SEMAFORO_VERDE
    if ociosidade_min <= int(limite_vermelho_min):
        return SEMAFORO_AMARELO
    return SEMAFORO_VERMELHO


def analisar_monitoramento_tempo_real_registros(
    registros: Sequence[dict[str, Any]],
    *,
    relogio_referencia: str | time | datetime | None = None,
    equipes_esperadas: Sequence[dict[str, Any]] | None = None,
    data_referencia_iso: str | None = None,
    ciclo_referencia: str | None = None,
    limite_amarelo_min: int = 15,
    limite_vermelho_min: int = 60,
) -> dict[str, Any]:
    """Calcula ociosidade desde o último apontamento de cada equipe com semáforo de atenção.

    Regras:
    - `< limite_amarelo_min` (padrão `< 15 min`): `verde`
    - `limite_amarelo_min` a `limite_vermelho_min` (padrão `15m–1h`): `amarelo`
    - `> limite_vermelho_min` (padrão `> 1h`) ou equipe esperada sem registro no dia: `vermelho`
    """
    por_equipe: dict[str, dict[str, Any]] = {}
    max_min_observado: int | None = None
    datas_obs: set[str] = set()

    for reg in registros:
        equipe_nome = str(reg.get("equipe") or "").strip()
        if not equipe_nome:
            continue

        d_iso = str(reg.get("data_iso") or "").strip()
        if d_iso:
            datas_obs.add(d_iso)

        min_ini, min_fim, h_ini, h_fim = extrair_horario_inicio_fim(reg.get("inicio_fim"))
        min_ref_reg = min_fim if min_fim is not None else min_ini
        if min_ref_reg is None and reg.get("hora_apontamento"):
            min_ref_reg = _parse_hora_para_minutos(str(reg.get("hora_apontamento")))
            h_fim = _minutos_para_hhmm(min_ref_reg)

        if min_ref_reg is not None:
            min_norm = min_ref_reg % 1440
            if max_min_observado is None or min_norm > max_min_observado:
                max_min_observado = min_norm

        st_norm = normalizar_chave_texto(reg.get("status_norm") or reg.get("status_atividade"))
        eh_conc = st_norm == STATUS_CONCLUIDO_CHAVE
        eh_improd = st_norm == "nao concluido"

        lat = reg.get("lat")
        lon = reg.get("lon")
        if (lat is None or lon is None) and reg.get("coordenada_x") is not None and reg.get("coordenada_y") is not None:
            norm = normalizar_coordenada_sergipe(reg.get("coordenada_x"), reg.get("coordenada_y"))
            if norm is not None:
                lat, lon = norm

        info = por_equipe.get(equipe_nome)
        if info is None:
            info = {
                "equipe": equipe_nome,
                "codigo_equipe": str(reg.get("codigo_equipe") or ""),
                "tipo_veiculo": normalizar_veiculo(reg.get("tipo_veiculo"), fallback=VEICULO_PADRAO),
                "regional": str(reg.get("regional") or "Sem Regional"),
                "os_no_dia": 0,
                "concluidas_no_dia": 0,
                "improdutivas_no_dia": 0,
                "ultimo_min": None,
                "ultimo_horario": "",
                "ultima_os": "",
                "ultimo_status": "",
                "ultimo_bairro": "",
                "ultimo_cidade": "",
                "ultima_lat": None,
                "ultima_lon": None,
                "tem_gps": False,
            }
            por_equipe[equipe_nome] = info

        info["os_no_dia"] += 1
        if eh_conc:
            info["concluidas_no_dia"] += 1
        elif eh_improd:
            info["improdutivas_no_dia"] += 1

        if lat is not None and lon is not None:
            info["tem_gps"] = True

        atualizar_ultimo = False
        if min_ref_reg is not None:
            min_norm = min_ref_reg % 1440
            if info["ultimo_min"] is None or min_norm >= info["ultimo_min"]:
                atualizar_ultimo = True
                info["ultimo_min"] = min_norm
                info["ultimo_horario"] = h_fim or h_ini or _minutos_para_hhmm(min_norm)
        elif info["ultimo_min"] is None and not info["ultima_os"]:
            atualizar_ultimo = True

        if atualizar_ultimo:
            info["ultima_os"] = str(reg.get("ordem_servico") or "—")
            info["ultimo_status"] = str(reg.get("status_atividade") or "")
            info["ultimo_bairro"] = str(reg.get("bairro") or "")
            info["ultimo_cidade"] = str(reg.get("cidade") or "")
            if lat is not None and lon is not None:
                info["ultima_lat"] = float(lat)
                info["ultima_lon"] = float(lon)

    # Adiciona equipes esperadas que ficaram sem nenhum apontamento no dia
    for esp in equipes_esperadas or []:
        eq_esp = str(esp.get("equipe") or "").strip()
        if not eq_esp or eq_esp in por_equipe:
            continue
        por_equipe[eq_esp] = {
            "equipe": eq_esp,
            "codigo_equipe": str(esp.get("codigo_equipe") or ""),
            "tipo_veiculo": normalizar_veiculo(esp.get("tipo_veiculo"), fallback=VEICULO_PADRAO),
            "regional": str(esp.get("regional") or "Sem Regional"),
            "os_no_dia": 0,
            "concluidas_no_dia": 0,
            "improdutivas_no_dia": 0,
            "ultimo_min": None,
            "ultimo_horario": "",
            "ultima_os": "",
            "ultimo_status": "Sem registro",
            "ultimo_bairro": "",
            "ultimo_cidade": "",
            "ultima_lat": None,
            "ultima_lon": None,
            "tem_gps": False,
        }

    # Determina relógio de referência (informado pelo gestor ou último apontamento observado)
    ref_min = _parse_hora_para_minutos(relogio_referencia)
    if ref_min is None:
        ref_min = max_min_observado if max_min_observado is not None else (datetime.now().hour * 60 + datetime.now().minute)
    relogio_hhmm = _minutos_para_hhmm(ref_min)

    data_iso_final = data_referencia_iso or (max(datas_obs) if datas_obs else "")
    data_br_final = _formatar_data_br(data_iso_final)

    itens: list[dict[str, Any]] = []
    cont_sem = {SEMAFORO_VERDE: 0, SEMAFORO_AMARELO: 0, SEMAFORO_VERMELHO: 0}

    for info in por_equipe.values():
        ultimo_min = info["ultimo_min"]
        if info["os_no_dia"] == 0 or ultimo_min is None:
            ociosidade_min: int | None = None
            diagnostico = (
                "Sem apontamento no dia até o momento"
                if info["os_no_dia"] == 0
                else "Registros sem horário de início/fim"
            )
        else:
            diff = ref_min - ultimo_min
            ociosidade_min = max(0, diff)
            if diff < 0:
                diagnostico = f"Atividade registrada após {relogio_hhmm} ({info['ultimo_horario']})"
            elif ociosidade_min < limite_amarelo_min:
                diagnostico = f"Ativa — último apontamento há {ociosidade_min} min"
            elif ociosidade_min <= limite_vermelho_min:
                diagnostico = f"Atenção — sem baixa há {_formatar_ociosidade_texto(ociosidade_min)}"
            else:
                diagnostico = f"Ociosidade alta — sem baixa há {_formatar_ociosidade_texto(ociosidade_min)}"

        semaforo = _classificar_semaforo_ociosidade(
            ociosidade_min,
            limite_amarelo_min=limite_amarelo_min,
            limite_vermelho_min=limite_vermelho_min,
        )
        cont_sem[semaforo] += 1

        maps_url = (
            gerar_link_google_maps(info["ultima_lat"], info["ultima_lon"])
            if info["ultima_lat"] is not None and info["ultima_lon"] is not None
            else ""
        )
        local_txt = " - ".join(p for p in (info["ultimo_bairro"], info["ultimo_cidade"]) if p) or "—"

        itens.append(
            {
                "semaforo": semaforo,
                "semaforo_badge": METADADOS_SEMAFORO[semaforo]["badge"],
                "equipe": info["equipe"],
                "codigo_equipe": info["codigo_equipe"],
                "tipo_veiculo": info["tipo_veiculo"],
                "regional": info["regional"],
                "ciclo": ciclo_referencia or "",
                "data_iso": data_iso_final,
                "data": data_br_final,
                "ultimo_horario": info["ultimo_horario"] or "—",
                "ociosidade_minutos": ociosidade_min,
                "ociosidade_texto": _formatar_ociosidade_texto(ociosidade_min),
                "os_no_dia": info["os_no_dia"],
                "concluidas_no_dia": info["concluidas_no_dia"],
                "improdutivas_no_dia": info["improdutivas_no_dia"],
                "ultima_os": info["ultima_os"] or "—",
                "ultimo_status": info["ultimo_status"] or "—",
                "ultimo_local": local_txt,
                "google_maps_url": maps_url,
                "tem_gps_rota": bool(info["tem_gps"]),
                "diagnostico": diagnostico,
            }
        )

    prioridade = {SEMAFORO_VERMELHO: 0, SEMAFORO_AMARELO: 1, SEMAFORO_VERDE: 2}
    itens.sort(
        key=lambda x: (
            prioridade[x["semaforo"]],
            -(x["ociosidade_minutos"] if x["ociosidade_minutos"] is not None else 999999),
            x["equipe"],
        )
    )

    return {
        "encontrado": True,
        "modo": "tempo_real",
        "relogio_referencia": relogio_hhmm,
        "data_iso": data_iso_final,
        "data": data_br_final,
        "ciclo": ciclo_referencia or "",
        "limites": {
            "amarelo_min": int(limite_amarelo_min),
            "vermelho_min": int(limite_vermelho_min),
        },
        "resumo": {
            "total_equipes": len(itens),
            "verde": cont_sem[SEMAFORO_VERDE],
            "amarelo": cont_sem[SEMAFORO_AMARELO],
            "vermelho": cont_sem[SEMAFORO_VERMELHO],
            "equipes_sem_registro": sum(1 for i in itens if i["os_no_dia"] == 0),
            "total_os_dia": sum(i["os_no_dia"] for i in itens),
        },
        "equipes": itens,
    }


def consultar_monitoramento_tempo_real_banco(
    fonte: Path | str | duckdb.DuckDBPyConnection,
    *,
    ciclo: str | None = None,
    data_unica: date | datetime | str | None = None,
    relogio_referencia: str | time | datetime | None = None,
    regionais: Sequence[str] | None = None,
    veiculos: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    incluir_equipes_sem_registro: bool = True,
    mapa_veiculos: dict[str, str] | None = None,
    limite_amarelo_min: int = 15,
    limite_vermelho_min: int = 60,
) -> dict[str, Any]:
    """Executa o monitoramento em Modo Tempo Real sobre um dia do DuckDB local."""
    ciclos_disp = listar_ciclos_banco(fonte)["ciclos"]
    ciclo_resolvido: str | None = None
    if ciclo and str(ciclo).strip().casefold() not in {"todos", "todos os ciclos", ""}:
        res_c = resolver_nome_ciclo(str(ciclo), ciclos_disp)
        if res_c.get("encontrado"):
            ciclo_resolvido = res_c["ciclo"]
    elif ciclos_disp:
        ciclo_resolvido = ciclos_disp[-1]

    data_iso_alvo: str | None = None
    if isinstance(data_unica, datetime):
        data_iso_alvo = data_unica.date().isoformat()
    elif isinstance(data_unica, date):
        data_iso_alvo = data_unica.isoformat()
    elif data_unica and str(data_unica).strip():
        txt = str(data_unica).strip()
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
            try:
                data_iso_alvo = datetime.strptime(txt, fmt).date().isoformat()
                break
            except ValueError:
                continue

    mapa_fallback = {
        normalizar_chave_texto(k): normalizar_veiculo(v, fallback=VEICULO_PADRAO)
        for k, v in (mapa_veiculos or {}).items()
        if normalizar_chave_texto(k)
    }
    veiculos_filtro = {
        normalizar_veiculo(v, fallback="")
        for v in (veiculos or [])
        if normalizar_veiculo(v, fallback="") in {"Moto", "Carro"}
    }

    with _usar_conexao(fonte, read_only=True) as con:
        if not data_iso_alvo:
            if ciclo_resolvido:
                row_d = con.execute(
                    f"SELECT CAST(MAX(_data_atividade) AS VARCHAR) FROM {TABELA_FECHAMENTO} WHERE ciclo = ?",
                    [ciclo_resolvido],
                ).fetchone()
            else:
                row_d = con.execute(
                    f"SELECT CAST(MAX(_data_atividade) AS VARCHAR) FROM {TABELA_FECHAMENTO}"
                ).fetchone()
            data_iso_alvo = str(row_d[0]) if (row_d and row_d[0]) else None

        if not data_iso_alvo:
            return analisar_monitoramento_tempo_real_registros(
                [],
                relogio_referencia=relogio_referencia,
                ciclo_referencia=ciclo_resolvido,
                limite_amarelo_min=limite_amarelo_min,
                limite_vermelho_min=limite_vermelho_min,
            )

        conds: list[str] = ["f._data_atividade = CAST(? AS DATE)"]
        params: list[Any] = [data_iso_alvo]
        if ciclo_resolvido:
            conds.append("f.ciclo = ?")
            params.append(ciclo_resolvido)
        if regionais:
            regs_limpos = [str(r).strip() for r in regionais if str(r).strip()]
            if regs_limpos:
                ph = ", ".join(["?"] * len(regs_limpos))
                conds.append(f"({_EXPR_REGIONAL_FECHAMENTO_SQL}) IN ({ph})")
                params.extend(regs_limpos)
        if equipes:
            eqs_limpos = [str(e).strip() for e in equipes if str(e).strip()]
            if eqs_limpos:
                ph = ", ".join(["?"] * len(eqs_limpos))
                conds.append(f"TRIM(COALESCE(e.colaborador, f.equipe)) IN ({ph})")
                params.extend(eqs_limpos)

        rows_dia = con.execute(
            f"""
            SELECT
                CAST(f._data_atividade AS VARCHAR) AS data_iso,
                f.inicio_fim,
                f.ordem_servico,
                f.status_atividade,
                f._status_norm,
                f.bairro,
                f.cidade,
                {_EXPR_REGIONAL_FECHAMENTO_SQL} AS regional,
                COALESCE(NULLIF(TRIM(f._codigo_equipe_norm), ''), '') AS codigo_equipe,
                TRIM(COALESCE(e.colaborador, f.equipe, '')) AS equipe,
                (e.codigo_equipe_norm IS NOT NULL) AS cadastrada,
                COALESCE(NULLIF(TRIM(e.tipo_veiculo), ''), '{VEICULO_PADRAO}') AS tipo_veiculo,
                f.coordenada_x,
                f.coordenada_y
            FROM {TABELA_FECHAMENTO} AS f
            LEFT JOIN {TABELA_EQUIPES} AS e
                ON f._codigo_equipe_norm = e.codigo_equipe_norm
            WHERE {' AND '.join(conds)}
            """,
            params,
        ).fetchall()

        equipes_esperadas: list[dict[str, Any]] = []
        if incluir_equipes_sem_registro and ciclo_resolvido:
            conds_esp: list[str] = ["f.ciclo = ?"]
            params_esp: list[Any] = [ciclo_resolvido]
            if regionais:
                regs_limpos = [str(r).strip() for r in regionais if str(r).strip()]
                if regs_limpos:
                    ph = ", ".join(["?"] * len(regs_limpos))
                    conds_esp.append(f"({_EXPR_REGIONAL_FECHAMENTO_SQL}) IN ({ph})")
                    params_esp.extend(regs_limpos)
            if equipes:
                eqs_limpos = [str(e).strip() for e in equipes if str(e).strip()]
                if eqs_limpos:
                    ph = ", ".join(["?"] * len(eqs_limpos))
                    conds_esp.append(f"TRIM(COALESCE(e.colaborador, f.equipe)) IN ({ph})")
                    params_esp.extend(eqs_limpos)

            rows_esp = con.execute(
                f"""
                SELECT
                    TRIM(COALESCE(e.colaborador, f.equipe, '')) AS equipe,
                    COALESCE(MIN(NULLIF(TRIM(f._codigo_equipe_norm), '')), '') AS codigo_equipe,
                    BOOL_OR(e.codigo_equipe_norm IS NOT NULL) AS cadastrada,
                    COALESCE(MIN(NULLIF(TRIM(e.tipo_veiculo), '')), '{VEICULO_PADRAO}') AS tipo_veiculo,
                    COALESCE(MIN({_EXPR_REGIONAL_FECHAMENTO_SQL}), 'Sem Regional') AS regional
                FROM {TABELA_FECHAMENTO} AS f
                LEFT JOIN {TABELA_EQUIPES} AS e
                    ON f._codigo_equipe_norm = e.codigo_equipe_norm
                WHERE {' AND '.join(conds_esp)}
                  AND TRIM(COALESCE(e.colaborador, f.equipe, '')) <> ''
                GROUP BY 1
                """,
                params_esp,
            ).fetchall()

            for re_row in rows_esp:
                eq_n = str(re_row[0])
                cad = bool(re_row[2])
                v_db = normalizar_veiculo(re_row[3], fallback=VEICULO_PADRAO)
                v_ef = v_db if cad else mapa_fallback.get(normalizar_chave_texto(eq_n), v_db)
                if veiculos_filtro and v_ef not in veiculos_filtro:
                    continue
                equipes_esperadas.append(
                    {
                        "equipe": eq_n,
                        "codigo_equipe": str(re_row[1]),
                        "tipo_veiculo": v_ef,
                        "regional": str(re_row[4] or "Sem Regional"),
                    }
                )

    registros: list[dict[str, Any]] = []
    for r in rows_dia:
        eq_n = str(r[9] or "").strip()
        if not eq_n:
            continue
        cad = bool(r[10])
        v_db = normalizar_veiculo(r[11], fallback=VEICULO_PADRAO)
        v_ef = v_db if cad else mapa_fallback.get(normalizar_chave_texto(eq_n), v_db)
        if veiculos_filtro and v_ef not in veiculos_filtro:
            continue
        registros.append(
            {
                "data_iso": str(r[0] or ""),
                "inicio_fim": str(r[1] or ""),
                "ordem_servico": str(r[2] or ""),
                "status_atividade": str(r[3] or ""),
                "status_norm": str(r[4] or ""),
                "bairro": str(r[5] or ""),
                "cidade": str(r[6] or ""),
                "regional": str(r[7] or "Sem Regional"),
                "codigo_equipe": str(r[8] or ""),
                "equipe": eq_n,
                "tipo_veiculo": v_ef,
                "coordenada_x": r[12],
                "coordenada_y": r[13],
            }
        )

    return analisar_monitoramento_tempo_real_registros(
        registros,
        relogio_referencia=relogio_referencia,
        equipes_esperadas=equipes_esperadas,
        data_referencia_iso=data_iso_alvo,
        ciclo_referencia=ciclo_resolvido,
        limite_amarelo_min=limite_amarelo_min,
        limite_vermelho_min=limite_vermelho_min,
    )


def carregar_extracao_parcial_toa(
    arquivo: Path | str | bytes | BinaryIO,
    *,
    nome_arquivo: str = "extracao_toa.xlsx",
    fonte_banco: Path | str | duckdb.DuckDBPyConnection | None = None,
    mapa_veiculos: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Carrega extração parcial do dia do TOA (`.xlsx` ou `.csv`) em memória de forma 100% LGPD-safe.

    Descarta imediatamente todas as colunas pessoais de moradores (`nome_morador`, `endereco`,
    `matricula_unidade_comercial`, `hidrometro`, `referencia`, `historico_movimentacao`, `parecer`)
    e enriquece códigos de equipe (`SER108T` -> colaborador + Moto/Carro) via tabela `equipes` local.
    """
    nome_lower = str(nome_arquivo or "").casefold()
    if isinstance(arquivo, (str, Path)):
        caminho = Path(arquivo)
        nome_lower = caminho.name.casefold()
        if nome_lower.endswith(".csv"):
            df = pd.read_csv(caminho, sep=None, engine="python", dtype=str)
        else:
            df = pd.read_excel(caminho, dtype=str, engine="openpyxl")
    else:
        raw_bytes = arquivo if isinstance(arquivo, (bytes, bytearray)) else arquivo.read()
        bio = io.BytesIO(raw_bytes)
        if nome_lower.endswith(".csv"):
            df = pd.read_csv(bio, sep=None, engine="python", dtype=str)
        else:
            df = pd.read_excel(bio, dtype=str, engine="openpyxl")

    if df.empty:
        return []

    # Normaliza cabeçalhos e descarta colunas LGPD imediatamente
    mapa_cols: dict[str, str] = {}
    for col in df.columns:
        chave = normalizar_chave_texto(col).replace(" ", "_")
        if chave in _COLUNAS_LGPD_BLOQUEADAS:
            continue
        mapa_cols[chave] = col

    # Carrega dicionário local da tabela `equipes` para enriquecer códigos TOA
    cadastro_equipes: dict[str, tuple[str, str]] = {}
    if fonte_banco is not None:
        try:
            with _usar_conexao(fonte_banco, read_only=True) as con:
                for cod, colab, veic in con.execute(
                    f"SELECT codigo_equipe_norm, colaborador, tipo_veiculo FROM {TABELA_EQUIPES}"
                ).fetchall():
                    if cod:
                        cadastro_equipes[str(cod)] = (
                            str(colab),
                            normalizar_veiculo(veic, fallback=VEICULO_PADRAO),
                        )
        except Exception:
            pass

    mapa_fallback = {
        normalizar_chave_texto(k): normalizar_veiculo(v, fallback=VEICULO_PADRAO)
        for k, v in (mapa_veiculos or {}).items()
        if normalizar_chave_texto(k)
    }

    def _pegar(row: pd.Series, *chaves: str) -> str:
        for ch in chaves:
            col_real = mapa_cols.get(ch)
            if col_real is not None:
                val = row.get(col_real)
                if pd.notna(val):
                    s = str(val).strip()
                    if s and s.casefold() not in {"nan", "none", "null"}:
                        return s
        return ""

    registros: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        eq_bruta = _pegar(row, "equipe", "recurso", "tecnico", "colaborador", "operador")
        if not eq_bruta:
            continue
        cod_norm = normalizar_codigo_equipe(eq_bruta) or ""
        if cod_norm and cod_norm in cadastro_equipes:
            eq_nome, veic = cadastro_equipes[cod_norm]
        else:
            eq_nome = eq_bruta
            veic = mapa_fallback.get(normalizar_chave_texto(eq_nome), VEICULO_PADRAO)

        data_raw = _pegar(row, "data", "data_atividade")
        data_iso = ""
        if data_raw:
            dt_parsed = pd.to_datetime(data_raw, dayfirst=True, errors="coerce")
            if pd.notna(dt_parsed):
                data_iso = dt_parsed.strftime("%Y-%m-%d")

        inicio_fim = _pegar(row, "inicio_fim", "inicio_-_fim", "horario")
        hora_apont = _pegar(row, "hora_fim", "hora", "fim", "hora_apontamento")
        status_raw = _pegar(row, "status_atividade", "status")

        registros.append(
            {
                "data_iso": data_iso,
                "inicio_fim": inicio_fim,
                "hora_apontamento": hora_apont,
                "ordem_servico": _pegar(row, "ordem_servico", "os", "numero_os"),
                "status_atividade": status_raw,
                "status_norm": normalizar_chave_texto(status_raw),
                "bairro": _pegar(row, "bairro"),
                "cidade": _pegar(row, "cidade"),
                "regional": _pegar(row, "origem", "regional") or "Sem Regional",
                "codigo_equipe": cod_norm,
                "equipe": eq_nome,
                "tipo_veiculo": veic,
                "coordenada_x": _pegar(row, "coordenada_x", "longitude", "lon") or None,
                "coordenada_y": _pegar(row, "coordenada_y", "latitude", "lat") or None,
            }
        )

    return registros
