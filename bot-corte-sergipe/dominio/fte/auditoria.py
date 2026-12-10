"""Motor de Auditoria de Campo, Anomalias & Monitoramento Tempo Real para FTE & Recadastro (Fase 10 — LGPD-Safe).

Responsabilidades:
- Detectar automaticamente 5 desvios operacionais compatíveis com a base FTE via SQL no DuckDB local:
  1. `sem_gps`: registros sem coordenada válida em Sergipe em datas com cobertura >= limiar.
  2. `coord_repetida`: 3+ baixas do mesmo agente na mesma coordenada exata no mesmo dia.
  3. `rajada_temporal`: 3+ apontamentos do mesmo agente no mesmo minuto (`HH:MM` via `DATAHORAFIM`).
  4. `deslocamento_suspeito`: distância geodésica (Haversine) incompatível com o intervalo em
     segundos (`DATAHORAFIM`) entre duas visitas consecutivas do mesmo agente no mesmo dia.
  5. `seq_improdutivas`: 5+ visitas consecutivas de `AUSENTE` ou `RECUSA` pelo mesmo agente.
- Informar de forma amigável via matriz de capacidades (`contratos.py`) que checagens baseadas
  em `duração individual` e `SLA` não constam na base FTE & Recadastro.
- **Monitoramento em Tempo Real & Ritmo** com precisão em segundos de `DATAHORAFIM`,
  relógio de referência configurável e semáforo (`< 15 min` Verde, `15m–1h` Amarelo,
  `> 1h` / Sem registro Vermelho).
- Paginação LGPD-safe de apontamentos com link clicável do Google Maps e exportadores
  CSV, Excel (`.xlsx`) e Área de Transferência.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Sequence

import duckdb
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from dominio.corte.auditoria import (
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_SEM_GPS,
    ANOMALIA_SEQ_IMPRODUTIVAS,
    METADADOS_SEMAFORO,
    ORDEM_SEMAFORO,
    SEMAFORO_AMARELO,
    SEMAFORO_VERDE,
    SEMAFORO_VERMELHO,
    _formatar_data_br,
    _normalizar_busca,
    paginar_apontamentos,
)
from dominio.fte.banco import (
    CLASSIFICACOES_FTE,
    TABELA_AGENTES_FTE,
    TABELA_ALIASES_FTE,
    TABELA_ARQUIVOS_FTE,
    TABELA_VISITAS_FTE,
    _filtrar_regiao_fte_item,
    _normalizar_classificacao_fte,
    _normalizar_data_filtro_fte,
    _normalizar_filtro_regionais_fte,
    _obter_datas_disponiveis_con,
    _ordenar_regionais_fte,
    _resolver_caminho_banco_fte,
    abrir_conexao_fte,
    banco_fte_existe_e_valido,
    normalizar_nome_fte,
)
from core.config import META_AGENTE_FTE_PADRAO
from core.contratos import CONTRATO_FTE, ROTULOS_CAPACIDADES, mensagem_capacidade_ausente
from core.geo import (
    SERGIPE_LAT_MAX,
    SERGIPE_LAT_MIN,
    SERGIPE_LON_MAX,
    SERGIPE_LON_MIN,
    coordenada_dentro_de_sergipe,
    formatar_intervalo_segundos,
    gerar_link_google_maps,
    obter_rotulo_categoria_fte,
)

# -----------------------------------------------------------------------------
# Constantes, Metadados e Parâmetros (FTE & Recadastro)
# -----------------------------------------------------------------------------
ORDEM_ANOMALIAS_FTE: tuple[str, ...] = (
    ANOMALIA_SEM_GPS,
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_SEQ_IMPRODUTIVAS,
)

METADADOS_ANOMALIAS_FTE: dict[str, dict[str, str]] = {
    ANOMALIA_SEM_GPS: {
        "rotulo": "Sem GPS",
        "icone": "📡",
        "rotulo_completo": "📡 Sem GPS",
        "severidade": "Média",
        "cor": "#F59E0B",
        "descricao": "Visitas sem coordenada GPS válida em Sergipe em datas com cobertura >= limiar.",
    },
    ANOMALIA_COORD_REPETIDA: {
        "rotulo": "Coordenada Repetida",
        "icone": "📍",
        "rotulo_completo": "📍 Coordenada Repetida",
        "severidade": "Alta",
        "cor": "#EF4444",
        "descricao": "3+ apontamentos do mesmo agente na mesma coordenada exata no mesmo dia.",
    },
    ANOMALIA_RAJADA_TEMPORAL: {
        "rotulo": "Rajada Temporal",
        "icone": "⚡",
        "rotulo_completo": "⚡ Rajada Temporal",
        "severidade": "Alta",
        "cor": "#EC4899",
        "descricao": "3+ apontamentos do mesmo agente finalizados no mesmo minuto.",
    },
    ANOMALIA_DESLOCAMENTO_SUSPEITO: {
        "rotulo": "Deslocamento Suspeito",
        "icone": "🚀",
        "rotulo_completo": "🚀 Deslocamento Suspeito",
        "severidade": "Alta",
        "cor": "#8B5CF6",
        "descricao": "Distância em linha reta incompatível com o intervalo de tempo entre visitas consecutivas.",
    },
    ANOMALIA_SEQ_IMPRODUTIVAS: {
        "rotulo": "Sequência de Improdutivas",
        "icone": "🔁",
        "rotulo_completo": "🔁 Sequência de Improdutivas",
        "severidade": "Média",
        "cor": "#F97316",
        "descricao": "5+ visitas consecutivas de Ausente ou Recusa pelo mesmo agente.",
    },
}

COLUNAS_EXPORTACAO_ANOMALIAS_FTE: tuple[tuple[str, str], ...] = (
    ("tipo_rotulo", "Tipo de Anomalia"),
    ("severidade", "Severidade"),
    ("data", "Data"),
    ("hora_str", "Horário (HH:MM:SS)"),
    ("nr_visita", "Nr. Visita"),
    ("agente", "Agente"),
    ("equipe", "Equipe"),
    ("regional", "Regional"),
    ("classificacao_rotulo", "Classificação"),
    ("tipo_apontamento", "Tipo de Apontamento"),
    ("municipio", "Município"),
    ("bairro", "Bairro"),
    ("detalhe", "Detalhe do Desvio"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    ("google_maps_url", "Link Google Maps"),
)

COLUNAS_EXPORTACAO_APONTAMENTOS_FTE: tuple[tuple[str, str], ...] = (
    ("nr_visita", "Nr. Visita"),
    ("data", "Data"),
    ("hora_str", "Horário (HH:MM:SS)"),
    ("agente", "Agente"),
    ("equipe", "Equipe"),
    ("regional", "Regional"),
    ("classificacao_rotulo", "Classificação"),
    ("tipo_apontamento", "Tipo de Apontamento"),
    ("fase", "Fase"),
    ("sit_imovel", "Situação do Imóvel"),
    ("municipio", "Município"),
    ("bairro", "Bairro"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    ("google_maps_url", "Link Google Maps"),
)


@dataclass(frozen=True)
class ParametrosAuditoriaFTE:
    """Limiares configuráveis dos 5 detectores de anomalia compatíveis com FTE & Recadastro."""

    cobertura_gps_min_pct: float = 50.0
    min_coord_repetida: int = 3
    min_rajada_mesmo_minuto: int = 3
    velocidade_max_kmh: float = 110.0
    distancia_min_deslocamento_km: float = 1.5
    min_seq_improdutivas: int = 5


def obter_avisos_capacidades_ausentes_auditoria_fte() -> list[dict[str, str]]:
    """Retorna avisos amigáveis para checagens que não se aplicam à base FTE (duração e SLA)."""
    avisos: list[dict[str, str]] = []
    for cap in ("tem_duracao", "tem_sla"):
        msg = mensagem_capacidade_ausente(CONTRATO_FTE, cap)
        if msg:
            avisos.append(
                {
                    "capacidade": cap,
                    "rotulo": ROTULOS_CAPACIDADES.get(cap, cap),
                    "mensagem": msg,
                }
            )
    return avisos


# -----------------------------------------------------------------------------
# Helpers de Tempo (Precisão em Segundos via DATAHORAFIM)
# -----------------------------------------------------------------------------
def _parse_hora_para_segundos(valor: str | time | datetime | None) -> int | None:
    """Converte `HH:MM`, `HH:MM:SS`, `time` ou `datetime` para segundos desde 00:00:00."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.hour * 3600 + valor.minute * 60 + valor.second
    if isinstance(valor, time):
        return valor.hour * 3600 + valor.minute * 60 + valor.second
    s = str(valor).strip()
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$", s)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    ss = int(m.group(3)) if m.group(3) is not None else 0
    return hh * 3600 + mm * 60 + ss


def _segundos_para_hhmmss(segundos: int | None) -> str:
    if segundos is None:
        return ""
    s = int(segundos) % 86400
    hh = s // 3600
    mm = (s % 3600) // 60
    ss = s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def _formatar_ociosidade_segundos(segundos: int | None) -> str:
    """Formata ociosidade em segundos de forma legível para coordenação de campo."""
    if segundos is None:
        return "Sem registro no dia"
    s = max(0, int(segundos))
    if s < 60:
        return f"{s} seg"
    mins = s // 60
    if mins < 60:
        return f"{mins} min"
    horas = mins // 60
    resto_m = mins % 60
    if resto_m == 0:
        return f"{horas}h"
    return f"{horas}h {resto_m:02d}min"


def _classificar_semaforo_ociosidade_segundos(
    ociosidade_seg: int | None,
    *,
    limite_amarelo_min: int = 15,
    limite_vermelho_min: int = 60,
) -> str:
    """Semáforo em segundos: `< 15 min` Verde, `15m–1h` Amarelo, `> 1h` ou sem registro Vermelho."""
    if ociosidade_seg is None:
        return SEMAFORO_VERMELHO
    if ociosidade_seg < int(limite_amarelo_min) * 60:
        return SEMAFORO_VERDE
    if ociosidade_seg <= int(limite_vermelho_min) * 60:
        return SEMAFORO_AMARELO
    return SEMAFORO_VERMELHO


def _formatar_num_ptbr(valor: float, casas: int = 1) -> str:
    return f"{float(valor):.{casas}f}".replace(".", ",")


# -----------------------------------------------------------------------------
# 1. Opções de Filtros da Visão Auditoria & Monitoramento FTE
# -----------------------------------------------------------------------------
def obter_opcoes_filtros_auditoria_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
) -> dict[str, Any]:
    """Retorna datas, cobertura GPS, regionais, equipes, agentes e arquivos do banco FTE."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    vazio = {
        "datas": [],
        "datas_disponiveis": [],
        "data_min": None,
        "data_max": None,
        "nomes_arquivos": [],
        "regionais": [],
        "equipes": [],
        "equipes_por_regional": {},
        "agentes": [],
        "classificacoes": list(CLASSIFICACOES_FTE),
        "cobertura_gps_por_data": {},
    }
    if not banco_fte_existe_e_valido(destino):
        return vazio

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None

        conds: list[str] = ["v._data_iso IS NOT NULL", "v._data_iso <> ''"]
        params: list[Any] = []
        if di:
            conds.append("v._data_iso >= ?")
            params.append(di)
        if df_:
            conds.append("v._data_iso <= ?")
            params.append(df_)
        where_sql = f"WHERE {' AND '.join(conds)}"

        datas_rows = con.execute(
            f"""
            SELECT
                v._data_iso,
                COUNT(*) AS total,
                COUNT(*) FILTER (
                    WHERE COALESCE(v._possui_gps, FALSE) = TRUE
                      AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                      AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                ) AS com_gps_se,
                COUNT(DISTINCT COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente)) AS agentes
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            {where_sql}
            GROUP BY 1
            ORDER BY 1 DESC
            """,
            params,
        ).fetchall()

        arquivos_rows = con.execute(
            f"SELECT DISTINCT nome_arquivo FROM {TABELA_ARQUIVOS_FTE} ORDER BY nome_arquivo ASC"
        ).fetchall()

        ag_cad_rows = con.execute(
            f"""
            SELECT regional, equipe, nome_oficial
            FROM {TABELA_AGENTES_FTE}
            WHERE COALESCE(ativo, TRUE) = TRUE
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """
        ).fetchall()

        ag_vis_rows = con.execute(
            f"""
            SELECT DISTINCT
                COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente_oficial
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            {where_sql}
            """,
            params,
        ).fetchall()

    datas_fmt: list[dict[str, Any]] = []
    cobertura_por_data: dict[str, dict[str, Any]] = {}
    for r in datas_rows:
        d_iso = str(r[0])
        tot = int(r[1] or 0)
        com_g = int(r[2] or 0)
        ag_qtd = int(r[3] or 0)
        pct = round((com_g / tot) * 100.0, 1) if tot > 0 else 0.0
        datas_fmt.append(
            {
                "data_iso": d_iso,
                "rotulo": _formatar_data_br(d_iso),
                "total": tot,
                "com_coord": com_g,
                "cobertura_gps_pct": pct,
                "agentes": ag_qtd,
            }
        )
        cobertura_por_data[d_iso] = {"total": tot, "com_gps": com_g, "pct": pct}

    reg_set: set[str] = set()
    eq_set: set[str] = set()
    eq_por_reg: dict[str, set[str]] = {}
    ag_set: set[str] = set()

    for reg, eq, ag in [*ag_cad_rows, *ag_vis_rows]:
        r_s = str(reg or "").strip() or "SEM CADASTRO"
        e_s = str(eq or "").strip() or "SEM CADASTRO"
        a_s = str(ag or "").strip()
        reg_set.add(r_s)
        eq_set.add(e_s)
        eq_por_reg.setdefault(r_s, set()).add(e_s)
        if a_s:
            ag_set.add(a_s)

    regionais_ord = _ordenar_regionais_fte(list(reg_set))
    eq_por_reg_ord = {reg: sorted(eq_por_reg.get(reg, set())) for reg in regionais_ord}

    return {
        "datas": datas_fmt,
        "datas_disponiveis": datas_disp,
        "data_min": datas_disp[0] if datas_disp else None,
        "data_max": datas_disp[-1] if datas_disp else None,
        "nomes_arquivos": [str(r[0]) for r in arquivos_rows if r[0]],
        "regionais": regionais_ord,
        "equipes": sorted(eq_set),
        "equipes_por_regional": eq_por_reg_ord,
        "agentes": sorted(ag_set, key=lambda s: normalizar_nome_fte(s)),
        "classificacoes": list(CLASSIFICACOES_FTE),
        "cobertura_gps_por_data": cobertura_por_data,
    }


# -----------------------------------------------------------------------------
# 2. Detector Automático das 5 Anomalias de Campo FTE (SQL no DuckDB Local)
# -----------------------------------------------------------------------------
def detectar_anomalias_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    data_unica: date | datetime | str | None = None,
    arquivos: Sequence[str] | None = None,
    regionais: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    agentes: Sequence[str] | None = None,
    classificacoes: Sequence[str] | None = None,
    tipos_anomalia: Sequence[str] | None = None,
    busca_texto: str | None = None,
    parametros: ParametrosAuditoriaFTE | None = None,
    pagina: int = 1,
    tamanho_pagina: int = 50,
) -> dict[str, Any]:
    """Executa os 5 detectores de anomalias compatíveis com a base FTE via SQL no DuckDB local.

    Privacidade (LGPD): consulta estritamente local (`read_only=True`); jamais lê CPF/CNPJ,
    nomes/contatos de moradores, endereços, hidrômetros, `ligacao` ou observações livres.
    """
    cfg = parametros or ParametrosAuditoriaFTE()
    destino = _resolver_caminho_banco_fte(caminho_banco)
    avisos_ausentes = obter_avisos_capacidades_ausentes_auditoria_fte()

    retorno_vazio = {
        "encontrado": False,
        "parametros": {
            "cobertura_gps_min_pct": cfg.cobertura_gps_min_pct,
            "min_coord_repetida": cfg.min_coord_repetida,
            "min_rajada_mesmo_minuto": cfg.min_rajada_mesmo_minuto,
            "velocidade_max_kmh": cfg.velocidade_max_kmh,
            "distancia_min_deslocamento_km": cfg.distancia_min_deslocamento_km,
            "min_seq_improdutivas": cfg.min_seq_improdutivas,
        },
        "avisos_capacidades_ausentes": avisos_ausentes,
        "resumo": {
            "total_registros_analisados": 0,
            "total_anomalias_escopo": 0,
            "total_filtrado": 0,
            "agentes_com_anomalias": 0,
            "contagem_por_tipo": {t: 0 for t in ORDEM_ANOMALIAS_FTE},
            "datas_sem_cobertura_gps": [],
        },
        "anomalias": [],
        "itens_pagina": [],
        "paginacao": {
            "pagina": 1,
            "tamanho_pagina": max(1, int(tamanho_pagina)),
            "total_itens": 0,
            "total_paginas": 1,
            "inicio_item": 0,
            "fim_item": 0,
        },
        "ranking_agentes": [],
    }

    if not banco_fte_existe_e_valido(destino):
        return retorno_vazio

    tipos_filtro = {
        str(t).strip()
        for t in (tipos_anomalia or ())
        if str(t).strip() in METADADOS_ANOMALIAS_FTE
    }
    termo_busca = _normalizar_busca(busca_texto)
    cls_filtro_set: set[str] = set()
    for c in (classificacoes or ()):
        c_norm = _normalizar_classificacao_fte(c)
        if c_norm:
            cls_filtro_set.add(c_norm)

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        data_unica_iso = _normalizar_data_filtro_fte(data_unica, datas_disp) if data_unica else None
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None
        if di and df_ and di > df_:
            raise ValueError(f"Período inválido: data inicial ({di}) é posterior à data final ({df_}).")

        conds_data: list[str] = ["1 = 1"]
        params_data: list[Any] = []
        if data_unica_iso:
            conds_data.append("v._data_iso = ?")
            params_data.append(data_unica_iso)
        else:
            if di:
                conds_data.append("v._data_iso >= ?")
                params_data.append(di)
            if df_:
                conds_data.append("v._data_iso <= ?")
                params_data.append(df_)

        conds_escopo: list[str] = list(conds_data)
        params_escopo: list[Any] = list(params_data)

        arqs_limpos = [str(a).strip() for a in (arquivos or ()) if str(a or "").strip()]
        if arqs_limpos:
            ph = ", ".join(["?"] * len(arqs_limpos))
            conds_escopo.append(f"(ac.nome_arquivo IN ({ph}) OR v.id_arquivo IN ({ph}))")
            params_escopo.extend(arqs_limpos)
            params_escopo.extend(arqs_limpos)

        reg_filtro_set = _normalizar_filtro_regionais_fte(regionais)
        eq_filtro_set = {normalizar_nome_fte(e) for e in (equipes or ()) if normalizar_nome_fte(e)}
        ag_filtro_set = {normalizar_nome_fte(a) for a in (agentes or ()) if normalizar_nome_fte(a)}

        where_data_global = " AND ".join(conds_data)
        where_escopo_sql = " AND ".join(conds_escopo)

        # Nota: filtros de regional/equipe/agente em Python/SQL sobre agente_oficial resolvido
        # garantem suporte a aliases de regionais (ex.: "Sul" -> "REGIONAL SUL") e aliases de agentes.
        sql_anomalias = f"""
            WITH cobertura_data AS (
                SELECT
                    COALESCE(v._data_iso, '') AS data_iso,
                    COUNT(*) AS total_dia,
                    COUNT(*) FILTER (
                        WHERE COALESCE(v._possui_gps, FALSE) = TRUE
                          AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                          AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                    ) AS com_gps_dia,
                    ROUND(
                        COUNT(*) FILTER (
                            WHERE COALESCE(v._possui_gps, FALSE) = TRUE
                              AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                              AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                        ) * 100.0 / NULLIF(COUNT(*), 0),
                        2
                    ) AS cobertura_gps_pct
                FROM {TABELA_VISITAS_FTE} AS v
                WHERE {where_data_global}
                GROUP BY 1
            ),
            raw_op AS (
                SELECT
                    ROW_NUMBER() OVER () AS row_seq,
                    v.id_registro,
                    COALESCE(NULLIF(TRIM(v.nr_visita), ''), '') AS nr_visita,
                    COALESCE(NULLIF(TRIM(v._data_iso), ''), '') AS data_iso,
                    COALESCE(NULLIF(TRIM(v._hora_str), ''), '') AS hora_str,
                    COALESCE(NULLIF(TRIM(v._minuto_key), ''), '') AS minuto_key,
                    v._segundos_dia AS segundos_dia,
                    COALESCE(v._ts_ordem, '') AS ts_ordem,
                    COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente,
                    COALESCE(a_dir.nome_oficial_norm, a_al.nome_oficial_norm, v._agente_norm) AS agente_chave,
                    COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                    COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                    (a_dir.nome_oficial_norm IS NOT NULL OR a_al.nome_oficial_norm IS NOT NULL) AS agente_cadastrado,
                    v.classificacao,
                    COALESCE(v.tipo_apontamento_detalhado, '') AS tipo_apontamento,
                    COALESCE(v.fase, '') AS fase,
                    COALESCE(v.sit_imovel, '') AS sit_imovel,
                    COALESCE(v.municipio, '') AS municipio,
                    COALESCE(v.bairro, '') AS bairro,
                    COALESCE(ac.nome_arquivo, '') AS nome_arquivo,
                    COALESCE(v._possui_gps, FALSE) AS possui_gps_raw,
                    CASE
                        WHEN COALESCE(v._possui_gps, FALSE) = TRUE
                         AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                         AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                        THEN ROUND(v._lat_norm, 6)
                        ELSE NULL
                    END AS lat,
                    CASE
                        WHEN COALESCE(v._possui_gps, FALSE) = TRUE
                         AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                         AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                        THEN ROUND(v._lon_norm, 6)
                        ELSE NULL
                    END AS lon
                FROM {TABELA_VISITAS_FTE} AS v
                LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
                LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
                LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
                LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
                WHERE {where_escopo_sql}
            ),
            -- 1. Sem GPS (somente em datas com cobertura >= cobertura_gps_min_pct)
            anom_sem_gps AS (
                SELECT
                    '{ANOMALIA_SEM_GPS}' AS tipo_anomalia,
                    b.row_seq, b.data_iso, b.hora_str, b.nr_visita,
                    b.agente, b.equipe, b.regional, b.agente_cadastrado,
                    b.classificacao, b.tipo_apontamento, b.municipio, b.bairro,
                    b.lat, b.lon,
                    CASE
                        WHEN b.possui_gps_raw THEN 'Coordenada fora de Sergipe (dia com ' || CAST(c.cobertura_gps_pct AS VARCHAR) || '% GPS)'
                        ELSE 'Visita sem coordenada GPS (dia com ' || CAST(c.cobertura_gps_pct AS VARCHAR) || '% GPS)'
                    END AS detalhe,
                    CAST(c.cobertura_gps_pct AS DOUBLE) AS metrica_valor
                FROM raw_op AS b
                JOIN cobertura_data AS c ON b.data_iso = c.data_iso
                WHERE (b.lat IS NULL OR b.lon IS NULL)
                  AND c.cobertura_gps_pct >= ?
            ),
            -- 2. Coordenada Repetida (3+ baixas do mesmo agente no mesmo ponto/dia)
            coord_cnt AS (
                SELECT
                    *,
                    COUNT(*) OVER (
                        PARTITION BY agente_chave, data_iso, ROUND(lat, 6), ROUND(lon, 6)
                    ) AS qtd_mesma_coord
                FROM raw_op
                WHERE lat IS NOT NULL AND lon IS NOT NULL
                  AND data_iso <> '' AND agente_chave <> ''
            ),
            anom_coord_rep AS (
                SELECT
                    '{ANOMALIA_COORD_REPETIDA}' AS tipo_anomalia,
                    row_seq, data_iso, hora_str, nr_visita,
                    agente, equipe, regional, agente_cadastrado,
                    classificacao, tipo_apontamento, municipio, bairro,
                    lat, lon,
                    CAST(qtd_mesma_coord AS VARCHAR) || ' baixas na mesma coordenada exata no dia ('
                        || CAST(ROUND(lat, 5) AS VARCHAR) || ', ' || CAST(ROUND(lon, 5) AS VARCHAR) || ')' AS detalhe,
                    CAST(qtd_mesma_coord AS DOUBLE) AS metrica_valor
                FROM coord_cnt
                WHERE qtd_mesma_coord >= ?
            ),
            -- 3. Rajada Temporal (3+ apontamentos no mesmo minuto HH:MM via DATAHORAFIM)
            rajada_cnt AS (
                SELECT
                    *,
                    CASE
                        WHEN minuto_key <> '' AND data_iso <> '' AND agente_chave <> ''
                        THEN COUNT(*) OVER (PARTITION BY agente_chave, data_iso, minuto_key)
                        ELSE 0
                    END AS qtd_mesmo_minuto
                FROM raw_op
            ),
            anom_rajada AS (
                SELECT
                    '{ANOMALIA_RAJADA_TEMPORAL}' AS tipo_anomalia,
                    row_seq, data_iso, hora_str, nr_visita,
                    agente, equipe, regional, agente_cadastrado,
                    classificacao, tipo_apontamento, municipio, bairro,
                    lat, lon,
                    CAST(qtd_mesmo_minuto AS VARCHAR) || ' apontamentos finalizados no mesmo minuto ('
                        || minuto_key || ' via DATAHORAFIM)' AS detalhe,
                    CAST(qtd_mesmo_minuto AS DOUBLE) AS metrica_valor
                FROM rajada_cnt
                WHERE qtd_mesmo_minuto >= ?
            ),
            -- 4. Deslocamento Suspeito (Haversine vs intervalo em segundos de DATAHORAFIM)
            desl_seq AS (
                SELECT
                    *,
                    LAG(lat) OVER (
                        PARTITION BY agente_chave, data_iso
                        ORDER BY segundos_dia, nr_visita, row_seq
                    ) AS prev_lat,
                    LAG(lon) OVER (
                        PARTITION BY agente_chave, data_iso
                        ORDER BY segundos_dia, nr_visita, row_seq
                    ) AS prev_lon,
                    LAG(segundos_dia) OVER (
                        PARTITION BY agente_chave, data_iso
                        ORDER BY segundos_dia, nr_visita, row_seq
                    ) AS prev_segundos_dia,
                    LAG(nr_visita) OVER (
                        PARTITION BY agente_chave, data_iso
                        ORDER BY segundos_dia, nr_visita, row_seq
                    ) AS prev_nr_visita
                FROM raw_op
                WHERE lat IS NOT NULL AND lon IS NOT NULL
                  AND segundos_dia IS NOT NULL
                  AND data_iso <> '' AND agente_chave <> ''
            ),
            desl_calc AS (
                SELECT
                    *,
                    (segundos_dia - prev_segundos_dia) AS intervalo_seg,
                    ROUND(
                        2.0 * 6371.0088 * ASIN(SQRT(
                            LEAST(
                                1.0,
                                GREATEST(
                                    0.0,
                                    POWER(SIN(RADIANS(lat - prev_lat) / 2.0), 2)
                                    + COS(RADIANS(prev_lat)) * COS(RADIANS(lat))
                                    * POWER(SIN(RADIANS(lon - prev_lon) / 2.0), 2)
                                )
                            )
                        )),
                        2
                    ) AS dist_km
                FROM desl_seq
                WHERE prev_lat IS NOT NULL AND prev_lon IS NOT NULL AND prev_segundos_dia IS NOT NULL
            ),
            anom_deslocamento AS (
                SELECT
                    '{ANOMALIA_DESLOCAMENTO_SUSPEITO}' AS tipo_anomalia,
                    row_seq, data_iso, hora_str, nr_visita,
                    agente, equipe, regional, agente_cadastrado,
                    classificacao, tipo_apontamento, municipio, bairro,
                    lat, lon,
                    CASE
                        WHEN intervalo_seg <= 0 THEN
                            REPLACE(CAST(dist_km AS VARCHAR), '.', ',') || ' km em '
                            || CAST(intervalo_seg AS VARCHAR) || 's (horário simultâneo desde visita '
                            || COALESCE(NULLIF(prev_nr_visita, ''), 'anterior') || ')'
                        ELSE
                            REPLACE(CAST(dist_km AS VARCHAR), '.', ',') || ' km em '
                            || CAST(intervalo_seg AS VARCHAR) || 's ('
                            || REPLACE(CAST(ROUND(dist_km / (intervalo_seg / 3600.0), 1) AS VARCHAR), '.', ',')
                            || ' km/h em linha reta desde visita ' || COALESCE(NULLIF(prev_nr_visita, ''), 'anterior') || ')'
                    END AS detalhe,
                    CASE
                        WHEN intervalo_seg <= 0 THEN 999.0 + dist_km
                        ELSE ROUND(dist_km / (intervalo_seg / 3600.0), 1)
                    END AS metrica_valor
                FROM desl_calc
                WHERE dist_km >= ?
                  AND (
                      intervalo_seg <= 0
                      OR (dist_km / (intervalo_seg / 3600.0)) > ?
                  )
            ),
            -- 5. Sequência de Improdutivas (5+ AUSENTE/RECUSA consecutivas sobre fluxo completo)
            seq_ord AS (
                SELECT
                    *,
                    (classificacao IN ('AUSENTE', 'RECUSA')) AS eh_improdutiva,
                    ROW_NUMBER() OVER (
                        PARTITION BY agente_chave
                        ORDER BY data_iso NULLS LAST, COALESCE(segundos_dia, 999999), nr_visita, row_seq
                    ) AS rn_geral,
                    ROW_NUMBER() OVER (
                        PARTITION BY agente_chave, (classificacao IN ('AUSENTE', 'RECUSA'))
                        ORDER BY data_iso NULLS LAST, COALESCE(segundos_dia, 999999), nr_visita, row_seq
                    ) AS rn_estado
                FROM raw_op
                WHERE agente_chave <> ''
            ),
            seq_ilhas AS (
                SELECT
                    *,
                    (rn_geral - rn_estado) AS id_ilha
                FROM seq_ord
                WHERE eh_improdutiva = TRUE
            ),
            seq_contagem AS (
                SELECT
                    *,
                    COUNT(*) OVER (PARTITION BY agente_chave, id_ilha) AS tam_seq,
                    ROW_NUMBER() OVER (
                        PARTITION BY agente_chave, id_ilha
                        ORDER BY rn_geral
                    ) AS pos_seq
                FROM seq_ilhas
            ),
            anom_seq_improd AS (
                SELECT
                    '{ANOMALIA_SEQ_IMPRODUTIVAS}' AS tipo_anomalia,
                    row_seq, data_iso, hora_str, nr_visita,
                    agente, equipe, regional, agente_cadastrado,
                    classificacao, tipo_apontamento, municipio, bairro,
                    lat, lon,
                    'Sequência de ' || CAST(tam_seq AS VARCHAR)
                        || ' improdutivas (Ausente/Recusa) consecutivas (item '
                        || CAST(pos_seq AS VARCHAR) || '/' || CAST(tam_seq AS VARCHAR) || ')' AS detalhe,
                    CAST(tam_seq AS DOUBLE) AS metrica_valor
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
            SELECT
                tipo_anomalia, data_iso, hora_str, nr_visita,
                agente, equipe, regional, agente_cadastrado,
                classificacao, tipo_apontamento, municipio, bairro,
                lat, lon, detalhe, metrica_valor
            FROM todas_anomalias
            ORDER BY
                data_iso DESC,
                agente ASC,
                hora_str ASC,
                tipo_anomalia ASC,
                nr_visita ASC
        """

        params_sql: list[Any] = [
            *params_data,
            *params_escopo,
            float(cfg.cobertura_gps_min_pct),
            int(cfg.min_coord_repetida),
            int(cfg.min_rajada_mesmo_minuto),
            float(cfg.distancia_min_deslocamento_km),
            float(cfg.velocidade_max_kmh),
            int(cfg.min_seq_improdutivas),
        ]
        rows_anom = con.execute(sql_anomalias, params_sql).fetchall()

        sql_totais = f"""
            SELECT
                COALESCE(v._data_iso, '') AS data_iso,
                COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente,
                COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                COUNT(*) AS total,
                COUNT(*) FILTER (
                    WHERE COALESCE(v._possui_gps, FALSE) = TRUE
                      AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                      AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                ) AS com_gps
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            WHERE {where_escopo_sql}
            GROUP BY 1, 2, 3, 4
        """
        rows_totais = con.execute(sql_totais, params_escopo).fetchall()

        rows_cov_global = con.execute(
            f"""
            SELECT
                COALESCE(v._data_iso, '') AS data_iso,
                COUNT(*) AS total,
                COUNT(*) FILTER (
                    WHERE COALESCE(v._possui_gps, FALSE) = TRUE
                      AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                      AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                ) AS com_gps
            FROM {TABELA_VISITAS_FTE} AS v
            WHERE {where_data_global}
            GROUP BY 1
            ORDER BY 1 DESC
            """,
            params_data,
        ).fetchall()

    total_registros_analisados = 0
    for r_t in rows_totais:
        ag_t = str(r_t[1] or "").strip()
        eq_t = str(r_t[2] or "SEM CADASTRO").strip()
        reg_t = str(r_t[3] or "SEM CADASTRO").strip()
        if not _filtrar_regiao_fte_item(reg_t, reg_filtro_set):
            continue
        if eq_filtro_set and normalizar_nome_fte(eq_t) not in eq_filtro_set:
            continue
        if ag_filtro_set and normalizar_nome_fte(ag_t) not in ag_filtro_set:
            continue
        total_registros_analisados += int(r_t[4] or 0)

    datas_sem_cobertura_gps: list[dict[str, Any]] = []
    for r_cg in rows_cov_global:
        d_iso = str(r_cg[0] or "")
        tot_d = int(r_cg[1] or 0)
        gps_d = int(r_cg[2] or 0)
        pct_d = round((gps_d / tot_d) * 100.0, 1) if tot_d > 0 else 0.0
        if d_iso and pct_d < float(cfg.cobertura_gps_min_pct):
            datas_sem_cobertura_gps.append(
                {
                    "data_iso": d_iso,
                    "data": _formatar_data_br(d_iso),
                    "total": tot_d,
                    "com_gps": gps_d,
                    "cobertura_gps_pct": pct_d,
                }
            )

    contagem_escopo: dict[str, int] = {t: 0 for t in ORDEM_ANOMALIAS_FTE}
    anomalias_filtradas: list[dict[str, Any]] = []
    agentes_escopo: set[str] = set()
    ranking_map: dict[str, dict[str, Any]] = {}

    for r in rows_anom:
        tipo = str(r[0])
        data_iso = str(r[1] or "")
        hora_str = str(r[2] or "")
        nr_visita = str(r[3] or "")
        agente = str(r[4] or "").strip()
        equipe = str(r[5] or "SEM CADASTRO").strip()
        regional = str(r[6] or "SEM CADASTRO").strip()
        agente_cadastrado = bool(r[7])
        cls = str(r[8] or "OUTROS").strip().upper()
        tipo_apont = str(r[9] or "")
        municipio = str(r[10] or "")
        bairro = str(r[11] or "")

        if not _filtrar_regiao_fte_item(regional, reg_filtro_set):
            continue
        if eq_filtro_set and normalizar_nome_fte(equipe) not in eq_filtro_set:
            continue
        if ag_filtro_set and normalizar_nome_fte(agente) not in ag_filtro_set:
            continue
        if cls_filtro_set and cls not in cls_filtro_set:
            continue

        contagem_escopo[tipo] = contagem_escopo.get(tipo, 0) + 1
        if agente:
            agentes_escopo.add(agente)
            rk = ranking_map.get(agente)
            if rk is None:
                rk = {
                    "agente": agente,
                    "equipe": equipe,
                    "regional": regional,
                    "agente_cadastrado": agente_cadastrado,
                    "total_anomalias": 0,
                    "ultimo_dia_anomalia_iso": data_iso,
                    "ultimo_dia_anomalia": _formatar_data_br(data_iso),
                    **{t: 0 for t in ORDEM_ANOMALIAS_FTE},
                }
                ranking_map[agente] = rk
            rk["total_anomalias"] += 1
            rk[tipo] += 1
            if data_iso and (not rk["ultimo_dia_anomalia_iso"] or data_iso > rk["ultimo_dia_anomalia_iso"]):
                rk["ultimo_dia_anomalia_iso"] = data_iso
                rk["ultimo_dia_anomalia"] = _formatar_data_br(data_iso)

        if tipos_filtro and tipo not in tipos_filtro:
            continue

        meta_t = METADADOS_ANOMALIAS_FTE[tipo]
        lat = float(r[12]) if r[12] is not None else None
        lon = float(r[13]) if r[13] is not None else None
        maps_url = gerar_link_google_maps(lat, lon) if (lat is not None and lon is not None) else ""
        detalhe = str(r[14] or "")

        if termo_busca:
            palheiro = _normalizar_busca(
                f"{nr_visita} {agente} {equipe} {regional} {municipio} {bairro} {tipo_apont} {detalhe} {meta_t['rotulo']}"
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
                "data_iso": data_iso,
                "data": _formatar_data_br(data_iso),
                "hora_str": hora_str,
                "nr_visita": nr_visita or "—",
                "agente": agente or "Sem agente",
                "equipe": equipe,
                "regional": regional,
                "agente_cadastrado": agente_cadastrado,
                "classificacao": cls,
                "classificacao_rotulo": obter_rotulo_categoria_fte(cls),
                "tipo_apontamento": tipo_apont,
                "municipio": municipio,
                "bairro": bairro,
                "lat": lat,
                "lon": lon,
                "google_maps_url": maps_url,
                "detalhe": detalhe,
                "metrica_valor": float(r[15]) if r[15] is not None else None,
            }
        )

    ranking_agentes = sorted(
        ranking_map.values(),
        key=lambda x: (-x["total_anomalias"], x["agente"]),
    )
    pag = paginar_apontamentos(anomalias_filtradas, pagina=pagina, tamanho_pagina=tamanho_pagina)

    return {
        "encontrado": True,
        "parametros": retorno_vazio["parametros"],
        "avisos_capacidades_ausentes": avisos_ausentes,
        "resumo": {
            "total_registros_analisados": total_registros_analisados,
            "total_anomalias_escopo": sum(contagem_escopo.values()),
            "total_filtrado": len(anomalias_filtradas),
            "agentes_com_anomalias": len(agentes_escopo),
            "contagem_por_tipo": contagem_escopo,
            "datas_sem_cobertura_gps": datas_sem_cobertura_gps,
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
        "ranking_agentes": ranking_agentes,
    }


def gerar_csv_anomalias_fte(anomalias: Sequence[dict[str, Any]]) -> bytes:
    """Exporta anomalias FTE em CSV (`;`, UTF-8 BOM, 100% LGPD-safe)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([rotulo for _, rotulo in COLUNAS_EXPORTACAO_ANOMALIAS_FTE])
    for item in anomalias:
        writer.writerow(
            ["" if item.get(chave) is None else item.get(chave) for chave, _ in COLUNAS_EXPORTACAO_ANOMALIAS_FTE]
        )
    return buffer.getvalue().encode("utf-8-sig")


# -----------------------------------------------------------------------------
# 3. Monitoramento em Tempo Real FTE (Precisão em Segundos via DATAHORAFIM)
# -----------------------------------------------------------------------------
def consultar_monitoramento_tempo_real_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_unica: date | datetime | str | None = None,
    relogio_referencia: str | time | datetime | None = None,
    arquivos: Sequence[str] | None = None,
    regionais: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    classificacoes: Sequence[str] | None = None,
    status_semaforo: Sequence[str] | None = None,
    busca_agente: str | None = None,
    incluir_sem_registro: bool = True,
    incluir_fora_lista: bool = True,
    meta_por_agente: int = META_AGENTE_FTE_PADRAO,
    limite_amarelo_min: int = 15,
    limite_vermelho_min: int = 60,
) -> dict[str, Any]:
    """Monitora ociosidade dos agentes FTE em segundos via `DATAHORAFIM` com relógio configurável."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    meta_eff = max(0, int(meta_por_agente))
    retorno_vazio = {
        "encontrado": False,
        "modo": "tempo_real_fte",
        "relogio_referencia": "",
        "data_iso": "",
        "data": "",
        "limites": {
            "amarelo_min": int(limite_amarelo_min),
            "vermelho_min": int(limite_vermelho_min),
        },
        "resumo": {
            "total_agentes": 0,
            "verde": 0,
            "amarelo": 0,
            "vermelho": 0,
            "agentes_sem_registro": 0,
            "total_visitas_dia": 0,
            "total_vendas_dia": 0,
            "taxa_conversao_pct": 0.0,
        },
        "agentes": [],
    }
    if not banco_fte_existe_e_valido(destino):
        return retorno_vazio

    reg_filtro_set = _normalizar_filtro_regionais_fte(regionais)
    eq_filtro_set = {normalizar_nome_fte(e) for e in (equipes or ()) if normalizar_nome_fte(e)}
    cls_filtro_set: set[str] = set()
    for c in (classificacoes or ()):
        c_norm = _normalizar_classificacao_fte(c)
        if c_norm:
            cls_filtro_set.add(c_norm)
    sem_filtro_set = {str(s).strip().lower() for s in (status_semaforo or ()) if str(s).strip()}
    busca_norm = normalizar_nome_fte(busca_agente) if busca_agente and str(busca_agente).strip() else ""

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        if not datas_disp:
            return retorno_vazio

        data_iso_alvo = (
            _normalizar_data_filtro_fte(data_unica, datas_disp) if data_unica else datas_disp[-1]
        )
        if not data_iso_alvo:
            return retorno_vazio

        ag_cad_rows = con.execute(
            f"""
            SELECT nome_oficial_norm, nome_oficial, regional, equipe
            FROM {TABELA_AGENTES_FTE}
            WHERE COALESCE(ativo, TRUE) = TRUE
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """
        ).fetchall()

        conds_vis: list[str] = ["v._data_iso = ?"]
        params_vis: list[Any] = [data_iso_alvo]
        arqs_limpos = [str(a).strip() for a in (arquivos or ()) if str(a or "").strip()]
        if arqs_limpos:
            ph = ", ".join(["?"] * len(arqs_limpos))
            conds_vis.append(f"(ac.nome_arquivo IN ({ph}) OR v.id_arquivo IN ({ph}))")
            params_vis.extend(arqs_limpos)
            params_vis.extend(arqs_limpos)

        vis_rows = con.execute(
            f"""
            SELECT
                v.nr_visita,
                v._hora_str,
                v._segundos_dia,
                v._ts_ordem,
                COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente_oficial,
                COALESCE(a_dir.nome_oficial_norm, a_al.nome_oficial_norm, v._agente_norm) AS agente_chave,
                COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                (a_dir.nome_oficial_norm IS NOT NULL OR a_al.nome_oficial_norm IS NOT NULL) AS agente_cadastrado,
                v.classificacao,
                COALESCE(v.tipo_apontamento_detalhado, '') AS tipo_apontamento,
                COALESCE(v.municipio, '') AS municipio,
                COALESCE(v.bairro, '') AS bairro,
                COALESCE(v._possui_gps, FALSE) AS possui_gps,
                v._lat_norm,
                v._lon_norm
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            WHERE {' AND '.join(conds_vis)}
            ORDER BY COALESCE(v._segundos_dia, -1) ASC, v._ts_ordem ASC, v.nr_visita ASC
            """,
            params_vis,
        ).fetchall()

    por_agente: dict[str, dict[str, Any]] = {}

    if incluir_sem_registro:
        for norm, nome_of, reg, eq in ag_cad_rows:
            reg_s = str(reg or "").strip() or "SEM CADASTRO"
            eq_s = str(eq or "").strip() or "SEM CADASTRO"
            nome_s = str(nome_of or "").strip()
            norm_s = str(norm or "").strip()
            if not _filtrar_regiao_fte_item(reg_s, reg_filtro_set):
                continue
            if eq_filtro_set and normalizar_nome_fte(eq_s) not in eq_filtro_set:
                continue
            if busca_norm and (
                busca_norm not in norm_s and busca_norm not in normalizar_nome_fte(eq_s)
            ):
                continue

            por_agente[norm_s] = {
                "agente_chave": norm_s,
                "agente": nome_s,
                "agente_cadastrado": True,
                "equipe": eq_s,
                "regional": reg_s,
                "total_visitas": 0,
                "vendas": 0,
                "ausente": 0,
                "recusa": 0,
                "fraude": 0,
                "outros": 0,
                "primeiro_seg": None,
                "primeiro_horario": "",
                "ultimo_seg": None,
                "ultimo_horario": "",
                "ultima_visita": "",
                "ultima_classificacao": "",
                "ultimo_apontamento": "",
                "ultimo_bairro": "",
                "ultimo_municipio": "",
                "ultima_lat": None,
                "ultima_lon": None,
                "tem_gps": False,
            }

    max_seg_observado: int | None = None
    for r in vis_rows:
        ag_nome = str(r[4] or "").strip()
        ag_chave = str(r[5] or "").strip() or normalizar_nome_fte(ag_nome)
        eq_nome = str(r[6] or "SEM CADASTRO").strip()
        reg_nome = str(r[7] or "SEM CADASTRO").strip()
        cadastrado = bool(r[8])

        if not cadastrado and not incluir_fora_lista:
            continue
        if not _filtrar_regiao_fte_item(reg_nome, reg_filtro_set):
            continue
        if eq_filtro_set and normalizar_nome_fte(eq_nome) not in eq_filtro_set:
            continue
        if busca_norm and (
            busca_norm not in ag_chave and busca_norm not in normalizar_nome_fte(eq_nome)
        ):
            continue

        cls = str(r[9] or "OUTROS").strip().upper()
        if cls_filtro_set and cls not in cls_filtro_set:
            continue

        seg_val = int(r[2]) if r[2] is not None else None
        hora_s = str(r[1] or "").strip() or (_segundos_para_hhmmss(seg_val) if seg_val is not None else "")
        if seg_val is not None:
            if max_seg_observado is None or seg_val > max_seg_observado:
                max_seg_observado = seg_val

        possui_gps = bool(r[13]) and r[14] is not None and r[15] is not None
        lat: float | None = None
        lon: float | None = None
        if possui_gps:
            lat_c = round(float(r[14]), 6)
            lon_c = round(float(r[15]), 6)
            if coordenada_dentro_de_sergipe(lat_c, lon_c):
                lat, lon = lat_c, lon_c

        info = por_agente.get(ag_chave)
        if info is None:
            info = {
                "agente_chave": ag_chave,
                "agente": ag_nome,
                "agente_cadastrado": cadastrado,
                "equipe": eq_nome,
                "regional": reg_nome,
                "total_visitas": 0,
                "vendas": 0,
                "ausente": 0,
                "recusa": 0,
                "fraude": 0,
                "outros": 0,
                "primeiro_seg": None,
                "primeiro_horario": "",
                "ultimo_seg": None,
                "ultimo_horario": "",
                "ultima_visita": "",
                "ultima_classificacao": "",
                "ultimo_apontamento": "",
                "ultimo_bairro": "",
                "ultimo_municipio": "",
                "ultima_lat": None,
                "ultima_lon": None,
                "tem_gps": False,
            }
            por_agente[ag_chave] = info

        info["total_visitas"] += 1
        if cls == "VENDAS":
            info["vendas"] += 1
        elif cls == "AUSENTE":
            info["ausente"] += 1
        elif cls == "RECUSA":
            info["recusa"] += 1
        elif cls == "FRAUDE":
            info["fraude"] += 1
        else:
            info["outros"] += 1

        if lat is not None and lon is not None:
            info["tem_gps"] = True

        if seg_val is not None:
            if info["primeiro_seg"] is None or seg_val < info["primeiro_seg"]:
                info["primeiro_seg"] = seg_val
                info["primeiro_horario"] = hora_s
            atualizar_ultimo = info["ultimo_seg"] is None or seg_val >= info["ultimo_seg"]
        else:
            atualizar_ultimo = info["ultimo_seg"] is None and not info["ultima_visita"]

        if atualizar_ultimo:
            if seg_val is not None:
                info["ultimo_seg"] = seg_val
                info["ultimo_horario"] = hora_s
            info["ultima_visita"] = str(r[0] or "—")
            info["ultima_classificacao"] = cls
            info["ultimo_apontamento"] = str(r[10] or "")
            info["ultimo_bairro"] = str(r[12] or "")
            info["ultimo_municipio"] = str(r[11] or "")
            if lat is not None and lon is not None:
                info["ultima_lat"] = lat
                info["ultima_lon"] = lon

    ref_seg = _parse_hora_para_segundos(relogio_referencia)
    if ref_seg is None:
        ref_seg = (
            max_seg_observado
            if max_seg_observado is not None
            else (datetime.now().hour * 3600 + datetime.now().minute * 60 + datetime.now().second)
        )
    relogio_hhmmss = _segundos_para_hhmmss(ref_seg)
    data_br_final = _formatar_data_br(data_iso_alvo)

    itens_todos: list[dict[str, Any]] = []
    cont_sem = {SEMAFORO_VERDE: 0, SEMAFORO_AMARELO: 0, SEMAFORO_VERMELHO: 0}

    for info in por_agente.values():
        ultimo_seg = info["ultimo_seg"]
        if info["total_visitas"] == 0 or ultimo_seg is None:
            ociosidade_seg: int | None = None
            ociosidade_min: int | None = None
            diagnostico = (
                "Sem registro no dia até o momento"
                if info["total_visitas"] == 0
                else "Visitas sem horário em DATAHORAFIM"
            )
        else:
            diff_seg = ref_seg - ultimo_seg
            ociosidade_seg = max(0, diff_seg)
            ociosidade_min = ociosidade_seg // 60
            if diff_seg < 0:
                diagnostico = f"Atividade registrada após {relogio_hhmmss} ({info['ultimo_horario']})"
            elif ociosidade_seg < int(limite_amarelo_min) * 60:
                diagnostico = f"Ativo — último apontamento há {_formatar_ociosidade_segundos(ociosidade_seg)}"
            elif ociosidade_seg <= int(limite_vermelho_min) * 60:
                diagnostico = f"Atenção — sem visita há {_formatar_ociosidade_segundos(ociosidade_seg)}"
            else:
                diagnostico = f"Ociosidade alta — sem visita há {_formatar_ociosidade_segundos(ociosidade_seg)}"

        semaforo = _classificar_semaforo_ociosidade_segundos(
            ociosidade_seg,
            limite_amarelo_min=limite_amarelo_min,
            limite_vermelho_min=limite_vermelho_min,
        )
        cont_sem[semaforo] += 1

        total_v = info["total_visitas"]
        vendas_v = info["vendas"]
        conv_pct = round((vendas_v / total_v) * 100.0, 1) if total_v > 0 else 0.0
        pct_meta = round((total_v / meta_eff) * 100.0, 1) if meta_eff > 0 else (100.0 if total_v >= 0 else 0.0)

        ritmo_v_h = 0.0
        if total_v > 0 and info["primeiro_seg"] is not None and info["ultimo_seg"] is not None:
            span_seg = max(info["ultimo_seg"] - info["primeiro_seg"], 3600)
            ritmo_v_h = round(total_v / (span_seg / 3600.0), 1)
        elif total_v > 0:
            ritmo_v_h = float(total_v)

        maps_url = (
            gerar_link_google_maps(info["ultima_lat"], info["ultima_lon"])
            if info["ultima_lat"] is not None and info["ultima_lon"] is not None
            else ""
        )
        local_txt = " - ".join(p for p in (info["ultimo_bairro"], info["ultimo_municipio"]) if p) or "—"

        itens_todos.append(
            {
                "semaforo": semaforo,
                "semaforo_badge": METADADOS_SEMAFORO[semaforo]["badge"],
                "agente": info["agente"],
                "agente_cadastrado": info["agente_cadastrado"],
                "equipe": info["equipe"],
                "regional": info["regional"],
                "data_iso": data_iso_alvo,
                "data": data_br_final,
                "primeiro_horario": info["primeiro_horario"] or "—",
                "ultimo_horario": info["ultimo_horario"] or "—",
                "ociosidade_segundos": ociosidade_seg,
                "ociosidade_minutos": ociosidade_min,
                "ociosidade_texto": _formatar_ociosidade_segundos(ociosidade_seg),
                "total_visitas": total_v,
                "vendas": vendas_v,
                "ausente": info["ausente"],
                "recusa": info["recusa"],
                "fraude": info["fraude"],
                "outros": info["outros"],
                "taxa_conversao_pct": conv_pct,
                "meta": meta_eff,
                "pct_meta": pct_meta,
                "ritmo_visitas_hora": ritmo_v_h,
                "ultima_visita": info["ultima_visita"] or "—",
                "ultima_classificacao": info["ultima_classificacao"] or "—",
                "ultimo_apontamento": info["ultimo_apontamento"] or "—",
                "ultimo_local": local_txt,
                "google_maps_url": maps_url,
                "tem_gps_rota": bool(info["tem_gps"]),
                "diagnostico": diagnostico,
            }
        )

    prioridade = {SEMAFORO_VERMELHO: 0, SEMAFORO_AMARELO: 1, SEMAFORO_VERDE: 2}
    itens_todos.sort(
        key=lambda x: (
            prioridade[x["semaforo"]],
            -(x["ociosidade_segundos"] if x["ociosidade_segundos"] is not None else 999999),
            x["regional"],
            x["equipe"],
            x["agente"],
        )
    )

    itens_exibidos = (
        [item for item in itens_todos if item["semaforo"] in sem_filtro_set]
        if sem_filtro_set
        else itens_todos
    )

    total_vis_dia = sum(i["total_visitas"] for i in itens_todos)
    total_ven_dia = sum(i["vendas"] for i in itens_todos)
    conv_dia = round((total_ven_dia / total_vis_dia) * 100.0, 1) if total_vis_dia > 0 else 0.0

    return {
        "encontrado": True,
        "modo": "tempo_real_fte",
        "relogio_referencia": relogio_hhmmss,
        "data_iso": data_iso_alvo,
        "data": data_br_final,
        "limites": {
            "amarelo_min": int(limite_amarelo_min),
            "vermelho_min": int(limite_vermelho_min),
        },
        "resumo": {
            "total_agentes": len(itens_todos),
            "total_exibidos": len(itens_exibidos),
            "verde": cont_sem[SEMAFORO_VERDE],
            "amarelo": cont_sem[SEMAFORO_AMARELO],
            "vermelho": cont_sem[SEMAFORO_VERMELHO],
            "agentes_sem_registro": sum(1 for i in itens_todos if i["total_visitas"] == 0),
            "total_visitas_dia": total_vis_dia,
            "total_vendas_dia": total_ven_dia,
            "taxa_conversao_pct": conv_dia,
        },
        "agentes": itens_exibidos,
    }


# -----------------------------------------------------------------------------
# 4. Monitoramento de Ritmo no Período FTE (Meta Individual por Agente)
# -----------------------------------------------------------------------------
def consultar_monitoramento_ritmo_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    arquivos: Sequence[str] | None = None,
    regionais: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    status_semaforo: Sequence[str] | None = None,
    busca_agente: str | None = None,
    meta_por_agente: int = META_AGENTE_FTE_PADRAO,
    dias_esperados: int | None = None,
    limiar_amarelo_pct: float = 80.0,
    incluir_sem_registro: bool = True,
) -> dict[str, Any]:
    """Avalia o ritmo diário e projeção de meta por agente no período selecionado."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    meta_eff = max(0, int(meta_por_agente))
    retorno_vazio = {
        "encontrado": False,
        "modo": "ritmo_periodo_fte",
        "periodo_label": "Sem dados",
        "resumo": {
            "total_agentes": 0,
            "verde": 0,
            "amarelo": 0,
            "vermelho": 0,
            "dias_operacao_periodo": 0,
            "dias_alvo": 0,
            "dias_restantes": 0,
            "em_andamento": False,
        },
        "agentes": [],
    }
    if not banco_fte_existe_e_valido(destino):
        return retorno_vazio

    reg_filtro_set = _normalizar_filtro_regionais_fte(regionais)
    eq_filtro_set = {normalizar_nome_fte(e) for e in (equipes or ()) if normalizar_nome_fte(e)}
    sem_filtro_set = {str(s).strip().lower() for s in (status_semaforo or ()) if str(s).strip()}
    busca_norm = normalizar_nome_fte(busca_agente) if busca_agente and str(busca_agente).strip() else ""

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        if not datas_disp:
            return retorno_vazio
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None
        if di and df_ and di > df_:
            raise ValueError(f"Período inválido: data inicial ({di}) é posterior à data final ({df_}).")

        conds: list[str] = ["1 = 1"]
        params: list[Any] = []
        if di:
            conds.append("v._data_iso >= ?")
            params.append(di)
        if df_:
            conds.append("v._data_iso <= ?")
            params.append(df_)
        arqs_limpos = [str(a).strip() for a in (arquivos or ()) if str(a or "").strip()]
        if arqs_limpos:
            ph = ", ".join(["?"] * len(arqs_limpos))
            conds.append(f"(ac.nome_arquivo IN ({ph}) OR v.id_arquivo IN ({ph}))")
            params.extend(arqs_limpos)
            params.extend(arqs_limpos)
        where_sql = " AND ".join(conds)

        dias_row = con.execute(
            f"""
            SELECT
                COUNT(DISTINCT NULLIF(v._data_iso, '')),
                MIN(NULLIF(v._data_iso, '')),
                MAX(NULLIF(v._data_iso, ''))
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
            WHERE {where_sql}
            """,
            params,
        ).fetchone()
        dias_operacao = int(dias_row[0] or 0) if dias_row else 0
        dt_ini_real = str(dias_row[1]) if (dias_row and dias_row[1]) else None
        dt_fim_real = str(dias_row[2]) if (dias_row and dias_row[2]) else None

        ag_cad_rows = con.execute(
            f"""
            SELECT nome_oficial_norm, nome_oficial, regional, equipe
            FROM {TABELA_AGENTES_FTE}
            WHERE COALESCE(ativo, TRUE) = TRUE
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """
        ).fetchall()

        agg_rows = con.execute(
            f"""
            SELECT
                COALESCE(a_dir.nome_oficial_norm, a_al.nome_oficial_norm, v._agente_norm) AS agente_chave,
                MIN(COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente)) AS agente_oficial,
                MIN(COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO')) AS equipe,
                MIN(COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO')) AS regional,
                BOOL_OR(a_dir.nome_oficial_norm IS NOT NULL OR a_al.nome_oficial_norm IS NOT NULL) AS cadastrado,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN v.classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN v.classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN v.classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                COUNT(DISTINCT NULLIF(v._data_iso, '')) AS dias_trab,
                MAX(NULLIF(v._data_iso, '')) AS ultimo_dia_iso,
                MAX(
                    CASE
                        WHEN COALESCE(v._possui_gps, FALSE) = TRUE
                         AND v._lat_norm BETWEEN {SERGIPE_LAT_MIN} AND {SERGIPE_LAT_MAX}
                         AND v._lon_norm BETWEEN {SERGIPE_LON_MIN} AND {SERGIPE_LON_MAX}
                        THEN NULLIF(v._data_iso, '')
                        ELSE NULL
                    END
                ) AS ultimo_dia_gps_iso
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            WHERE {where_sql}
            GROUP BY 1
            """,
            params,
        ).fetchall()

    dias_alvo = max(dias_operacao, int(dias_esperados)) if (dias_esperados and int(dias_esperados) > 0) else max(dias_operacao, 1)
    dias_restantes = max(dias_alvo - dias_operacao, 0)
    em_andamento = dias_restantes > 0

    mapa_agg: dict[str, dict[str, Any]] = {}
    for r in agg_rows:
        chave = str(r[0] or "").strip()
        if not chave:
            continue
        mapa_agg[chave] = {
            "agente": str(r[1] or "").strip(),
            "equipe": str(r[2] or "SEM CADASTRO").strip(),
            "regional": str(r[3] or "SEM CADASTRO").strip(),
            "cadastrado": bool(r[4]),
            "total_visitas": int(r[5] or 0),
            "vendas": int(r[6] or 0),
            "ausente": int(r[7] or 0),
            "recusa": int(r[8] or 0),
            "dias_trab": int(r[9] or 0),
            "ultimo_dia_iso": str(r[10] or ""),
            "ultimo_dia_gps_iso": str(r[11] or ""),
        }

    base_agentes: dict[str, dict[str, Any]] = {}
    if incluir_sem_registro:
        for norm, nome_of, reg, eq in ag_cad_rows:
            norm_s = str(norm or "").strip()
            base_agentes[norm_s] = {
                "agente_chave": norm_s,
                "agente": str(nome_of or "").strip(),
                "equipe": str(eq or "SEM CADASTRO").strip(),
                "regional": str(reg or "SEM CADASTRO").strip(),
                "cadastrado": True,
            }
    for chave, info in mapa_agg.items():
        if chave not in base_agentes:
            base_agentes[chave] = {
                "agente_chave": chave,
                "agente": info["agente"],
                "equipe": info["equipe"],
                "regional": info["regional"],
                "cadastrado": info["cadastrado"],
            }

    itens: list[dict[str, Any]] = []
    cont_sem = {SEMAFORO_VERDE: 0, SEMAFORO_AMARELO: 0, SEMAFORO_VERMELHO: 0}

    for chave, cad_info in base_agentes.items():
        reg_s = cad_info["regional"]
        eq_s = cad_info["equipe"]
        ag_s = cad_info["agente"]
        if not _filtrar_regiao_fte_item(reg_s, reg_filtro_set):
            continue
        if eq_filtro_set and normalizar_nome_fte(eq_s) not in eq_filtro_set:
            continue
        if busca_norm and (
            busca_norm not in chave and busca_norm not in normalizar_nome_fte(eq_s)
        ):
            continue

        st_vis = mapa_agg.get(chave, {})
        tot = int(st_vis.get("total_visitas", 0))
        ven = int(st_vis.get("vendas", 0))
        aus = int(st_vis.get("ausente", 0))
        rec = int(st_vis.get("recusa", 0))
        dias_trab = int(st_vis.get("dias_trab", 0))
        ult_iso = str(st_vis.get("ultimo_dia_iso") or "")
        ult_gps_iso = str(st_vis.get("ultimo_dia_gps_iso") or "")

        pct_meta = round((tot / meta_eff) * 100.0, 1) if meta_eff > 0 else 100.0
        saldo_faltante = max(meta_eff - tot, 0)
        media_diaria = round(tot / dias_trab, 2) if dias_trab > 0 else 0.0
        projecao = round(tot + media_diaria * dias_restantes, 1) if em_andamento else float(tot)
        pct_proj = round((projecao / meta_eff) * 100.0, 1) if meta_eff > 0 else 100.0
        ritmo_nec = (
            round(saldo_faltante / dias_restantes, 1)
            if (em_andamento and dias_restantes > 0 and saldo_faltante > 0)
            else 0.0
        )

        if tot >= meta_eff:
            semaforo = SEMAFORO_VERDE
            diag = "Meta atingida"
        elif em_andamento:
            if pct_proj >= 100.0:
                semaforo = SEMAFORO_VERDE
                diag = f"No ritmo p/ meta (proj. {_formatar_num_ptbr(projecao, 0)} vis.)"
            elif pct_proj >= float(limiar_amarelo_pct):
                semaforo = SEMAFORO_AMARELO
                diag = f"Atenção: precisa de {_formatar_num_ptbr(ritmo_nec, 1)} vis./dia"
            else:
                semaforo = SEMAFORO_VERMELHO
                diag = f"Risco alto: proj. {_formatar_num_ptbr(pct_proj, 1)}% ({_formatar_num_ptbr(ritmo_nec, 1)} vis./dia)"
        else:
            if pct_meta >= float(limiar_amarelo_pct):
                semaforo = SEMAFORO_AMARELO
                diag = f"Próximo da meta ({_formatar_num_ptbr(pct_meta, 1)}%)"
            else:
                semaforo = SEMAFORO_VERMELHO
                diag = (
                    "Sem visitas no período"
                    if tot == 0
                    else f"Abaixo da meta ({_formatar_num_ptbr(pct_meta, 1)}% • {_formatar_num_ptbr(media_diaria, 1)} vis./dia)"
                )

        cont_sem[semaforo] += 1
        dia_rota_iso = ult_gps_iso or ult_iso
        conv_pct = round((ven / tot) * 100.0, 1) if tot > 0 else 0.0

        itens.append(
            {
                "semaforo": semaforo,
                "semaforo_badge": METADADOS_SEMAFORO[semaforo]["badge"],
                "agente": ag_s,
                "agente_cadastrado": cad_info["cadastrado"],
                "equipe": eq_s,
                "regional": reg_s,
                "total_visitas": tot,
                "vendas": ven,
                "taxa_conversao_pct": conv_pct,
                "ausente": aus,
                "recusa": rec,
                "meta": meta_eff,
                "pct_meta": pct_meta,
                "saldo_faltante": saldo_faltante,
                "dias_trabalhados": dias_trab,
                "media_diaria_visitas": media_diaria,
                "projecao_fechamento": projecao,
                "pct_projecao": pct_proj,
                "ritmo_necessario_dia": ritmo_nec,
                "ultimo_dia_iso": ult_iso,
                "ultimo_dia": _formatar_data_br(ult_iso) if ult_iso else "—",
                "dia_rota_sugerido_iso": dia_rota_iso,
                "dia_rota_sugerido": _formatar_data_br(dia_rota_iso) if dia_rota_iso else "—",
                "tem_gps_rota": bool(ult_gps_iso),
                "diagnostico": diag,
            }
        )

    prioridade = {SEMAFORO_VERMELHO: 0, SEMAFORO_AMARELO: 1, SEMAFORO_VERDE: 2}
    itens.sort(key=lambda x: (prioridade[x["semaforo"]], x["pct_projecao"], x["pct_meta"], x["agente"]))
    itens_exibidos = (
        [item for item in itens if item["semaforo"] in sem_filtro_set]
        if sem_filtro_set
        else itens
    )

    if dt_ini_real and dt_fim_real:
        periodo_lbl = (
            _formatar_data_br(dt_ini_real)
            if dt_ini_real == dt_fim_real
            else f"{_formatar_data_br(dt_ini_real)} a {_formatar_data_br(dt_fim_real)}"
        )
    else:
        periodo_lbl = "Todo o período"

    return {
        "encontrado": True,
        "modo": "ritmo_periodo_fte",
        "periodo_label": periodo_lbl,
        "resumo": {
            "total_agentes": len(itens),
            "total_exibidos": len(itens_exibidos),
            "verde": cont_sem[SEMAFORO_VERDE],
            "amarelo": cont_sem[SEMAFORO_AMARELO],
            "vermelho": cont_sem[SEMAFORO_VERMELHO],
            "dias_operacao_periodo": dias_operacao,
            "dias_alvo": dias_alvo,
            "dias_restantes": dias_restantes,
            "em_andamento": em_andamento,
        },
        "agentes": itens_exibidos,
    }


# -----------------------------------------------------------------------------
# 5. Tabela Paginada de Apontamentos FTE (LGPD-Safe + Links Google Maps)
# -----------------------------------------------------------------------------
def consultar_apontamentos_paginados_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    data_unica: date | datetime | str | None = None,
    arquivos: Sequence[str] | None = None,
    regionais: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    agentes: Sequence[str] | None = None,
    classificacoes: Sequence[str] | None = None,
    busca_texto: str | None = None,
    pagina: int = 1,
    tamanho_pagina: int = 50,
) -> dict[str, Any]:
    """Retorna visitas FTE paginadas 100% LGPD-safe com link direto para o Google Maps."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    retorno_vazio = {
        "encontrado": False,
        "itens_pagina": [],
        "paginacao": {
            "pagina": 1,
            "tamanho_pagina": max(1, int(tamanho_pagina)),
            "total_itens": 0,
            "total_paginas": 1,
            "inicio_item": 0,
            "fim_item": 0,
        },
        "todos_filtrados": [],
    }
    if not banco_fte_existe_e_valido(destino):
        return retorno_vazio

    reg_filtro_set = _normalizar_filtro_regionais_fte(regionais)
    eq_filtro_set = {normalizar_nome_fte(e) for e in (equipes or ()) if normalizar_nome_fte(e)}
    ag_filtro_set = {normalizar_nome_fte(a) for a in (agentes or ()) if normalizar_nome_fte(a)}
    cls_filtro_set: set[str] = set()
    for c in (classificacoes or ()):
        c_norm = _normalizar_classificacao_fte(c)
        if c_norm:
            cls_filtro_set.add(c_norm)
    termo_busca = _normalizar_busca(busca_texto)

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        data_unica_iso = _normalizar_data_filtro_fte(data_unica, datas_disp) if data_unica else None
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None

        conds: list[str] = ["1 = 1"]
        params: list[Any] = []
        if data_unica_iso:
            conds.append("v._data_iso = ?")
            params.append(data_unica_iso)
        else:
            if di:
                conds.append("v._data_iso >= ?")
                params.append(di)
            if df_:
                conds.append("v._data_iso <= ?")
                params.append(df_)

        arqs_limpos = [str(a).strip() for a in (arquivos or ()) if str(a or "").strip()]
        if arqs_limpos:
            ph = ", ".join(["?"] * len(arqs_limpos))
            conds.append(f"(ac.nome_arquivo IN ({ph}) OR v.id_arquivo IN ({ph}))")
            params.extend(arqs_limpos)
            params.extend(arqs_limpos)

        rows = con.execute(
            f"""
            SELECT
                v.nr_visita,
                COALESCE(v._data_iso, '') AS data_iso,
                COALESCE(v._hora_str, '') AS hora_str,
                COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente_oficial,
                COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                v.classificacao,
                COALESCE(v.tipo_apontamento_detalhado, '') AS tipo_apontamento,
                COALESCE(v.fase, '') AS fase,
                COALESCE(v.sit_imovel, '') AS sit_imovel,
                COALESCE(v.municipio, '') AS municipio,
                COALESCE(v.bairro, '') AS bairro,
                COALESCE(v._possui_gps, FALSE) AS possui_gps,
                v._lat_norm,
                v._lon_norm
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            WHERE {' AND '.join(conds)}
            ORDER BY v._data_iso DESC, COALESCE(v._segundos_dia, -1) DESC, v.nr_visita DESC
            """,
            params,
        ).fetchall()

    filtrados: list[dict[str, Any]] = []
    for r in rows:
        ag_s = str(r[3] or "").strip()
        eq_s = str(r[4] or "SEM CADASTRO").strip()
        reg_s = str(r[5] or "SEM CADASTRO").strip()
        cls = str(r[6] or "OUTROS").strip().upper()

        if not _filtrar_regiao_fte_item(reg_s, reg_filtro_set):
            continue
        if eq_filtro_set and normalizar_nome_fte(eq_s) not in eq_filtro_set:
            continue
        if ag_filtro_set and normalizar_nome_fte(ag_s) not in ag_filtro_set:
            continue
        if cls_filtro_set and cls not in cls_filtro_set:
            continue

        nr_vis = str(r[0] or "—")
        d_iso = str(r[1] or "")
        hora_s = str(r[2] or "")
        apont = str(r[7] or "")
        fase = str(r[8] or "")
        sit_im = str(r[9] or "")
        mun = str(r[10] or "")
        bai = str(r[11] or "")

        if termo_busca:
            palheiro = _normalizar_busca(f"{nr_vis} {ag_s} {eq_s} {reg_s} {mun} {bai} {apont} {cls}")
            if termo_busca not in palheiro:
                continue

        lat: float | None = None
        lon: float | None = None
        maps_url = ""
        if bool(r[12]) and r[13] is not None and r[14] is not None:
            lat_c = round(float(r[13]), 6)
            lon_c = round(float(r[14]), 6)
            if coordenada_dentro_de_sergipe(lat_c, lon_c):
                lat, lon = lat_c, lon_c
                maps_url = gerar_link_google_maps(lat, lon)

        filtrados.append(
            {
                "nr_visita": nr_vis,
                "data_iso": d_iso,
                "data": _formatar_data_br(d_iso),
                "hora_str": hora_s,
                "agente": ag_s,
                "equipe": eq_s,
                "regional": reg_s,
                "classificacao": cls,
                "classificacao_rotulo": obter_rotulo_categoria_fte(cls),
                "tipo_apontamento": apont,
                "fase": fase,
                "sit_imovel": sit_im,
                "municipio": mun,
                "bairro": bai,
                "lat": lat,
                "lon": lon,
                "google_maps_url": maps_url,
            }
        )

    pag = paginar_apontamentos(filtrados, pagina=pagina, tamanho_pagina=tamanho_pagina)
    return {
        "encontrado": True,
        "itens_pagina": pag["itens"],
        "paginacao": {
            "pagina": pag["pagina"],
            "tamanho_pagina": pag["tamanho_pagina"],
            "total_itens": pag["total_itens"],
            "total_paginas": pag["total_paginas"],
            "inicio_item": pag["inicio_item"],
            "fim_item": pag["fim_item"],
        },
        "todos_filtrados": filtrados,
    }


def gerar_csv_apontamentos_fte(apontamentos: Sequence[dict[str, Any]]) -> bytes:
    """Exporta apontamentos FTE em CSV (`;`, UTF-8 BOM, 100% LGPD-safe)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([rotulo for _, rotulo in COLUNAS_EXPORTACAO_APONTAMENTOS_FTE])
    for item in apontamentos:
        writer.writerow(
            ["" if item.get(chave) is None else item.get(chave) for chave, _ in COLUNAS_EXPORTACAO_APONTAMENTOS_FTE]
        )
    return buffer.getvalue().encode("utf-8-sig")


# -----------------------------------------------------------------------------
# 6. Exportação Excel (.xlsx) e Área de Transferência do Monitoramento FTE
# -----------------------------------------------------------------------------
def gerar_excel_monitoramento_fte(
    agentes: Sequence[dict[str, Any]],
    *,
    data_label: str = "",
    relogio_referencia: str = "",
) -> bytes:
    """Gera planilha `.xlsx` estilizada (LGPD-safe) do Monitoramento em Tempo Real FTE."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Monitoramento FTE"

    titulo = "Monitoramento em Tempo Real — FTE & Recadastro (LGPD-Safe)"
    if data_label or relogio_referencia:
        titulo += f" | Data: {data_label or 'N/D'} | Relógio: {relogio_referencia or 'N/D'}"

    ws.merge_cells("A1:P1")
    ws["A1"] = titulo
    ws["A1"].font = Font(name="Calibri", size=12, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill(start_color="064E3B", end_color="064E3B", fill_type="solid")
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 24

    colunas = [
        ("semaforo_badge", "Semáforo"),
        ("agente", "Agente"),
        ("equipe", "Equipe"),
        ("regional", "Regional"),
        ("primeiro_horario", "1º Apont."),
        ("ultimo_horario", "Último Apont."),
        ("ociosidade_texto", "Ociosidade"),
        ("total_visitas", "Total Visitas"),
        ("vendas", "Vendas"),
        ("taxa_conversao_pct", "Conv. (%)"),
        ("ausente", "Ausente"),
        ("recusa", "Recusa"),
        ("fraude", "Fraude"),
        ("outros", "Outros"),
        ("ultimo_local", "Último Local"),
        ("google_maps_url", "Link Google Maps"),
    ]

    fill_hdr = PatternFill(start_color="0F2942", end_color="0F2942", fill_type="solid")
    font_hdr = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    for col_idx, (_, rotulo) in enumerate(colunas, start=1):
        cell = ws.cell(row=2, column=col_idx, value=rotulo)
        cell.font = font_hdr
        cell.fill = fill_hdr
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    for row_idx, item in enumerate(agentes, start=3):
        for col_idx, (chave, _) in enumerate(colunas, start=1):
            val = item.get(chave, "")
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            if chave == "google_maps_url" and val:
                cell.hyperlink = str(val)
                cell.font = Font(name="Calibri", size=10, color="1D4ED8", underline="single")

    for col_idx, (_, rotulo) in enumerate(colunas, start=1):
        letra = get_column_letter(col_idx)
        max_len = len(rotulo)
        for row_idx in range(3, len(agentes) + 3):
            v = ws.cell(row=row_idx, column=col_idx).value
            if v is not None:
                max_len = max(max_len, min(len(str(v)), 48))
        ws.column_dimensions[letra].width = max(max_len + 3, 11)

    ws.freeze_panes = "A3"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def gerar_texto_clipboard_monitoramento_fte(
    resultado_tr: dict[str, Any],
    *,
    agentes_filtrados: Sequence[dict[str, Any]] | None = None,
) -> str:
    """Gera resumo estruturado LGPD-safe pronto para colar no WhatsApp ou planilha."""
    lista = list(agentes_filtrados if agentes_filtrados is not None else (resultado_tr.get("agentes") or []))
    res = resultado_tr.get("resumo") or {}
    data_br = resultado_tr.get("data") or "N/D"
    relogio = resultado_tr.get("relogio_referencia") or "N/D"

    linhas = [
        f"⏱️ *MONITORAMENTO TEMPO REAL — FTE & RECADASTRO*",
        f"📅 Data: *{data_br}* | ⏰ Relógio Ref.: *{relogio}*",
        (
            f"🟢 Ativos (<15m): *{res.get('verde', 0)}* | "
            f"🟡 Atenção (15m–1h): *{res.get('amarelo', 0)}* | "
            f"🔴 Críticos (>1h/Sem reg.): *{res.get('vermelho', 0)}*"
        ),
        f"📋 Visitas no dia: *{res.get('total_visitas_dia', 0)}* | Vendas: *{res.get('total_vendas_dia', 0)}* ({_formatar_num_ptbr(res.get('taxa_conversao_pct', 0.0), 1)}%)",
        "",
    ]

    for item in lista:
        linhas.append(
            f"{item['semaforo_badge']} *{item['agente']}* ({item['equipe']} • {item['regional']}) — "
            f"Visitas: {item['total_visitas']} | Vendas: {item['vendas']} | "
            f"Últ.: {item['ultimo_horario']} | Ociosidade: {item['ociosidade_texto']}"
        )

    return "\n".join(linhas)
