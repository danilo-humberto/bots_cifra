"""Visão `🛡️ Auditoria & Monitoramento` no Streamlit (Fase 6 — LGPD-Safe).

Implementa:
- **Aba 1 — Auditoria de Anomalias (SQL no DuckDB):**
  - 5 detectores automáticos (`Sem GPS`, `Coordenada Repetida`, `Rajada Temporal`,
    `Deslocamento Suspeito`, `Sequência de Improdutivas`) com parâmetros ajustáveis.
  - KPIs por tipo de anomalia, filtro combinado por tipo e busca por OS/equipe/bairro.
  - Tabela paginada de apontamentos com link direto clicável para o Google Maps.
  - Exportação CSV LGPD-safe e atalho direto (*drill-down*) para abrir a Rota do Dia no Mapa.
- **Aba 2 — Monitoramento Híbrido com Semáforo (Verde / Amarelo / Vermelho):**
  - *Modo Ritmo do Ciclo* (base de fechamento DuckDB): projeção baseada em dias trabalhados
    e média diária para sinalizar equipes em risco de não bater a meta no meio do ciclo.
  - *Modo Tempo Real* (extração parcial do dia do TOA `.xlsx`/`.csv` ou dia do DuckDB):
    ociosidade desde o último apontamento (`< 15 min`, `15m–1h`, `> 1h / sem registro`)
    com relógio de referência configurável e atalho direto para a Rota do Dia.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, time
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st

from dominio.corte.auditoria import (
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_SEM_GPS,
    ANOMALIA_SEQ_IMPRODUTIVAS,
    METADADOS_ANOMALIAS,
    METADADOS_SEMAFORO,
    ORDEM_ANOMALIAS,
    ORDEM_SEMAFORO,
    SEMAFORO_AMARELO,
    SEMAFORO_VERDE,
    SEMAFORO_VERMELHO,
    ParametrosAuditoria,
    analisar_monitoramento_tempo_real_registros,
    carregar_extracao_parcial_toa,
    consultar_monitoramento_ritmo_ciclo_banco,
    consultar_monitoramento_tempo_real_banco,
    detectar_anomalias_banco,
    gerar_csv_anomalias,
    obter_opcoes_filtros_auditoria_banco,
    paginar_apontamentos,
)
from core.config import MODO_CONTAGEM_UNICA
from core.contratos import CONTRATO_CADASTRO, CONTRATO_CORTE


def _fmt_int(valor: int | float) -> str:
    return f"{int(round(valor)):,}".replace(",", ".")


def _fmt_pct(valor: float) -> str:
    return f"{float(valor):.1f}%".replace(".", ",")


def _slug_arquivo(texto: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", texto).strip("_").lower() or "geral"


def _mtime_banco(caminho_banco: Path) -> float:
    try:
        return caminho_banco.stat().st_mtime
    except OSError:
        return 0.0


@st.cache_data(show_spinner=False, ttl=120)
def _carregar_opcoes_auditoria_cached(
    caminho_banco_str: str,
    mtime: float,
    ciclo: str | None,
) -> dict[str, Any]:
    _ = mtime
    return obter_opcoes_filtros_auditoria_banco(Path(caminho_banco_str), ciclo=ciclo)


@st.cache_data(show_spinner=False, ttl=120)
def _detectar_anomalias_escopo_cached(
    caminho_banco_str: str,
    mtime: float,
    ciclo: str | None,
    regionais: tuple[str, ...],
    veiculos: tuple[str, ...],
    equipes: tuple[str, ...],
    mapa_veiculos_json: str,
    cobertura_gps_min_pct: float,
    min_coord_repetida: int,
    min_rajada_mesmo_minuto: int,
    incluir_duracao_zero_rajada: bool,
    velocidade_max_kmh: float,
    distancia_min_deslocamento_km: float,
    min_seq_improdutivas: int,
) -> dict[str, Any]:
    _ = mtime
    mapa_veiculos = json.loads(mapa_veiculos_json) if mapa_veiculos_json else {}
    params = ParametrosAuditoria(
        cobertura_gps_min_pct=cobertura_gps_min_pct,
        min_coord_repetida=min_coord_repetida,
        min_rajada_mesmo_minuto=min_rajada_mesmo_minuto,
        incluir_duracao_zero_rajada=incluir_duracao_zero_rajada,
        velocidade_max_kmh=velocidade_max_kmh,
        distancia_min_deslocamento_km=distancia_min_deslocamento_km,
        min_seq_improdutivas=min_seq_improdutivas,
    )
    return detectar_anomalias_banco(
        Path(caminho_banco_str),
        ciclo=ciclo,
        regionais=list(regionais) or None,
        veiculos=list(veiculos) or None,
        equipes=list(equipes) or None,
        mapa_veiculos=mapa_veiculos,
        parametros=params,
        pagina=1,
        tamanho_pagina=50,
    )


@st.cache_data(show_spinner=False, ttl=120)
def _consultar_ritmo_ciclo_cached(
    caminho_banco_str: str,
    mtime: float,
    ciclo: str | None,
    regionais: tuple[str, ...],
    veiculos: tuple[str, ...],
    equipes: tuple[str, ...],
    metas_json: str,
    mapa_veiculos_json: str,
    deduplicar_os: bool,
    dias_uteis_ciclo_esperados: int | None,
    tipo_meta: str = "os",
) -> dict[str, Any]:
    _ = mtime
    metas_cfg = json.loads(metas_json) if metas_json else None
    mapa_veiculos = json.loads(mapa_veiculos_json) if mapa_veiculos_json else {}
    return consultar_monitoramento_ritmo_ciclo_banco(
        Path(caminho_banco_str),
        ciclo=ciclo,
        regionais=list(regionais) or None,
        veiculos=list(veiculos) or None,
        equipes=list(equipes) or None,
        metas_config=metas_cfg,
        mapa_veiculos=mapa_veiculos,
        deduplicar_os=deduplicar_os,
        dias_uteis_ciclo_esperados=dias_uteis_ciclo_esperados,
        tipo_meta=tipo_meta,
    )


def _filtrar_anomalias_local(
    anomalias: list[dict[str, Any]],
    tipos_sel: list[str],
    busca: str,
) -> list[dict[str, Any]]:
    tipos_set = set(tipos_sel)
    termo = busca.strip().casefold()
    filtradas: list[dict[str, Any]] = []
    for item in anomalias:
        if tipos_set and item["tipo_anomalia"] not in tipos_set:
            continue
        if termo:
            texto = (
                f"{item['ordem_servico']} {item.get('matricula', '')} {item['equipe']} {item['codigo_equipe']} "
                f"{item['bairro']} {item['cidade']} {item.get('tipo_servico', '')} "
                f"{item.get('tipo_atividade', '')} {item['detalhe']} {item['tipo_rotulo']}"
            ).casefold()
            if termo not in texto:
                continue
        filtradas.append(item)
    return filtradas


# -----------------------------------------------------------------------------
# Aba 1: Auditoria de Anomalias
# -----------------------------------------------------------------------------
def _renderizar_aba_anomalias(
    *,
    caminho_str: str,
    mtime: float,
    ciclo_param: str | None,
    ciclo_label: str,
    regionais_sel: list[str],
    veiculos_sel: list[str],
    equipes_sel: list[str],
    mapa_veiculos_json: str,
    on_abrir_rota_mapa: Callable[[str | None, str, str | None], None],
) -> None:
    # Parâmetros de sensibilidade ajustáveis
    with st.expander("⚙️ Parâmetros de Sensibilidade dos Detectores", expanded=False):
        p1, p2, p3, p4 = st.columns(4)
        with p1:
            min_coord_rep = st.number_input(
                "Mín. baixas na mesma coord.",
                min_value=2,
                max_value=20,
                value=3,
                step=1,
                key="aud_min_coord_rep",
            )
            cobertura_gps_min = st.number_input(
                "Cobertura GPS mín. p/ Sem GPS (%)",
                min_value=0.0,
                max_value=100.0,
                value=50.0,
                step=5.0,
                key="aud_cov_gps_min",
            )
        with p2:
            min_rajada_min = st.number_input(
                "Mín. OS no mesmo minuto",
                min_value=2,
                max_value=20,
                value=3,
                step=1,
                key="aud_min_rajada",
            )
            incluir_dur_zero = st.toggle(
                "Incluir duração zerada (00:00)",
                value=True,
                key="aud_incluir_dur_zero",
            )
        with p3:
            vel_max_kmh = st.number_input(
                "Velocidade máx. linha reta (km/h)",
                min_value=40.0,
                max_value=250.0,
                value=110.0,
                step=10.0,
                key="aud_vel_max_kmh",
            )
            dist_min_km = st.number_input(
                "Distância mín. deslocamento (km)",
                min_value=0.3,
                max_value=20.0,
                value=1.5,
                step=0.5,
                key="aud_dist_min_km",
            )
        with p4:
            min_seq_improd = st.number_input(
                "Mín. improdutivas consecutivas",
                min_value=3,
                max_value=30,
                value=5,
                step=1,
                key="aud_min_seq_improd",
            )

    with st.spinner("Analisando desvios e anomalias de campo..."):
        resultado = _detectar_anomalias_escopo_cached(
            caminho_str,
            mtime,
            ciclo_param,
            tuple(regionais_sel),
            tuple(veiculos_sel),
            tuple(equipes_sel),
            mapa_veiculos_json,
            float(cobertura_gps_min),
            int(min_coord_rep),
            int(min_rajada_min),
            bool(incluir_dur_zero),
            float(vel_max_kmh),
            float(dist_min_km),
            int(min_seq_improd),
        )

    resumo_aud = resultado["resumo"]
    cont_tipo = resumo_aud["contagem_por_tipo"]

    # KPIs dos 5 detectores
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric(
        "📡 Sem GPS",
        _fmt_int(cont_tipo.get(ANOMALIA_SEM_GPS, 0)),
        help=METADADOS_ANOMALIAS[ANOMALIA_SEM_GPS]["descricao"],
    )
    k2.metric(
        "📍 Coord. Repetida",
        _fmt_int(cont_tipo.get(ANOMALIA_COORD_REPETIDA, 0)),
        help=METADADOS_ANOMALIAS[ANOMALIA_COORD_REPETIDA]["descricao"],
    )
    k3.metric(
        "⚡ Rajada Temporal",
        _fmt_int(cont_tipo.get(ANOMALIA_RAJADA_TEMPORAL, 0)),
        help=METADADOS_ANOMALIAS[ANOMALIA_RAJADA_TEMPORAL]["descricao"],
    )
    k4.metric(
        "🚀 Desloc. Suspeito",
        _fmt_int(cont_tipo.get(ANOMALIA_DESLOCAMENTO_SUSPEITO, 0)),
        help=METADADOS_ANOMALIAS[ANOMALIA_DESLOCAMENTO_SUSPEITO]["descricao"],
    )
    k5.metric(
        "🔁 Seq. Improdutivas",
        _fmt_int(cont_tipo.get(ANOMALIA_SEQ_IMPRODUTIVAS, 0)),
        help=METADADOS_ANOMALIAS[ANOMALIA_SEQ_IMPRODUTIVAS]["descricao"],
    )

    st.caption(
        f"📊 Analisados **{_fmt_int(resumo_aud['total_registros_analisados'])}** registro(s) • "
        f"**{_fmt_int(resumo_aud['total_anomalias_escopo'])}** apontamento(s) em "
        f"**{_fmt_int(resumo_aud['equipes_com_anomalias'])}** equipe(s)."
    )

    ciclos_sem_gps = resumo_aud.get("ciclos_sem_cobertura_gps") or []
    if ciclos_sem_gps:
        lista_txt = ", ".join(
            f"`{c['ciclo']}` ({_fmt_pct(c['cobertura_gps_pct'])} GPS)" for c in ciclos_sem_gps
        )
        st.info(
            f"ℹ️ **Proteção contra falsos positivos (`Sem GPS`):** {lista_txt} "
            f"possui(em) cobertura GPS abaixo de {_fmt_pct(cobertura_gps_min)} e não foram apontados como `Sem GPS`."
        )

    # Filtros da tabela paginada: tipo de anomalia, busca por OS/equipe, itens por página, CSV
    c_f1, c_f2, c_f3, c_f4 = st.columns([2.1, 1.8, 0.9, 1.2])
    with c_f1:
        tipos_sel = st.multiselect(
            "Filtrar por Tipo de Anomalia",
            options=list(ORDEM_ANOMALIAS),
            format_func=lambda t: METADADOS_ANOMALIAS[t]["rotulo_completo"],
            placeholder="Todos os 5 tipos de anomalia",
            key="aud_tipos_anomalia_sel",
        )
    with c_f2:
        busca_texto = st.text_input(
            "Buscar por OS, Matrícula, Equipe, Serviço ou Bairro",
            placeholder="Ex.: 987654, matrícula, ALBANIR, suspensão...",
            key="aud_busca_texto",
        )
    with c_f3:
        tam_pagina = st.selectbox(
            "Por página",
            options=[25, 50, 100],
            index=1,
            key="aud_tam_pagina",
        )
    anomalias_filtradas = _filtrar_anomalias_local(resultado["anomalias"], tipos_sel, busca_texto)

    with c_f4:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        slug = _slug_arquivo(f"anomalias_{ciclo_label}")
        st.download_button(
            "⬇️ Exportar CSV",
            data=gerar_csv_anomalias(anomalias_filtradas),
            file_name=f"{slug}.csv",
            mime="text/csv",
            width="stretch",
            disabled=len(anomalias_filtradas) == 0,
            key="aud_dl_csv_anomalias",
        )

    # Reseta página para 1 quando filtros/busca mudam
    assinatura_filtro = f"{ciclo_label}|{sorted(tipos_sel)}|{busca_texto.strip().casefold()}|{tam_pagina}"
    if st.session_state.get("aud_assinatura_pag") != assinatura_filtro:
        st.session_state["aud_assinatura_pag"] = assinatura_filtro
        st.session_state["aud_pagina_atual"] = 1

    pag_atual_req = int(st.session_state.get("aud_pagina_atual", 1))
    pag = paginar_apontamentos(
        anomalias_filtradas,
        pagina=pag_atual_req,
        tamanho_pagina=int(tam_pagina),
    )
    st.session_state["aud_pagina_atual"] = pag["pagina"]

    if not anomalias_filtradas:
        st.success("✅ Nenhuma anomalia encontrada para os filtros selecionados.")
        return

    # Barra de paginação
    p_esq, p_mid, p_dir = st.columns([1.0, 2.6, 1.0])
    with p_esq:
        if st.button(
            "⬅️ Página anterior",
            disabled=pag["pagina"] <= 1,
            width="stretch",
            key="aud_btn_pag_ant",
        ):
            st.session_state["aud_pagina_atual"] = pag["pagina"] - 1
            st.rerun()
    with p_mid:
        st.markdown(
            f"<div style='text-align:center;padding-top:6px;font-size:14px;'>"
            f"Exibindo <b>{_fmt_int(pag['inicio_item'])}–{_fmt_int(pag['fim_item'])}</b> de "
            f"<b>{_fmt_int(pag['total_itens'])}</b> apontamento(s) • "
            f"Página <b>{pag['pagina']}</b> de <b>{pag['total_paginas']}</b></div>",
            unsafe_allow_html=True,
        )
    with p_dir:
        if st.button(
            "Próxima página ➡️",
            disabled=pag["pagina"] >= pag["total_paginas"],
            width="stretch",
            key="aud_btn_pag_prox",
        ):
            st.session_state["aud_pagina_atual"] = pag["pagina"] + 1
            st.rerun()

    # Tabela paginada de apontamentos com link direto para o Google Maps
    linhas_df: list[dict[str, Any]] = []
    for item in pag["itens"]:
        local_txt = " - ".join(p for p in (item["bairro"], item["cidade"]) if p) or "—"
        linhas_df.append(
            {
                "Anomalia": item["tipo_badge"],
                "Sev.": item["severidade"],
                "OS": item["ordem_servico"],
                "Matrícula": item.get("matricula") or "—",
                "Data": item["data"],
                "Horário": item["inicio_fim"] or "—",
                "Equipe": item["equipe"],
                "Veículo": item["tipo_veiculo"],
                "Tipo de Serviço": (
                    item.get("tipo_servico")
                    or item.get("descricao_servico")
                    or item.get("tipo_atividade")
                    or "—"
                ),
                "Status": item["status_atividade"],
                "Bairro / Cidade": local_txt,
                "Detalhe do Desvio": item["detalhe"],
                "Google Maps": item["google_maps_url"] or None,
            }
        )

    df_pag = pd.DataFrame(linhas_df)
    st.dataframe(
        df_pag,
        hide_index=True,
        width="stretch",
        height=min(520, 44 + 35 * min(len(df_pag), 13)),
        column_config={
            "Sev.": st.column_config.TextColumn("Sev.", width="small"),
            "Matrícula": st.column_config.TextColumn("Matrícula", width="small"),
            "Veículo": st.column_config.TextColumn("Veículo", width="small"),
            "Tipo de Serviço": st.column_config.TextColumn("Tipo de Serviço", width="medium"),
            "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir Maps"),
        },
    )

    # Drill-down direto para a Rota do Dia a partir dos apontamentos visíveis
    pares_rota: list[tuple[str, str, str, str]] = []
    vistos: set[tuple[str, str]] = set()
    for item in pag["itens"]:
        if item["equipe"] and item["data_iso"]:
            chave = (item["equipe"], item["data_iso"])
            if chave not in vistos:
                vistos.add(chave)
                pares_rota.append((item["ciclo"], item["equipe"], item["data_iso"], item["data"]))

    if pares_rota:
        st.divider()
        st.markdown("#### 🧭 Ver Rota do Dia no Mapa")
        d1, d2 = st.columns([3.4, 1.4])
        opcoes_par = list(range(len(pares_rota)))
        with d1:
            idx_par = st.selectbox(
                "Selecione um operador e dia apontado nesta página para auditar a rota no mapa",
                options=opcoes_par,
                format_func=lambda i: (
                    f"{pares_rota[i][1]} • Dia {pares_rota[i][3]} (Ciclo {pares_rota[i][0]})"
                ),
                key="aud_drilldown_anomalia_par",
            )
        with d2:
            st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
            if st.button(
                "🗺️ Abrir Rota do Dia",
                type="primary",
                width="stretch",
                key="aud_btn_abrir_rota_anomalia",
            ):
                c_alvo, eq_alvo, dt_iso_alvo, _ = pares_rota[idx_par]
                on_abrir_rota_mapa(c_alvo, eq_alvo, dt_iso_alvo)

    # Ranking consolidado por equipe
    ranking = resultado.get("ranking_equipes") or []
    if ranking:
        with st.expander(f"📊 Ranking de Equipes com Mais Apontamentos ({len(ranking)} equipe(s))", expanded=False):
            df_rk = pd.DataFrame(
                [
                    {
                        "Equipe": r["equipe"],
                        "Veículo": r["tipo_veiculo"],
                        "Regional": r["regional"],
                        "Total": r["total_anomalias"],
                        "📡 Sem GPS": r[ANOMALIA_SEM_GPS],
                        "📍 Coord. Rep.": r[ANOMALIA_COORD_REPETIDA],
                        "⚡ Rajada": r[ANOMALIA_RAJADA_TEMPORAL],
                        "🚀 Desloc.": r[ANOMALIA_DESLOCAMENTO_SUSPEITO],
                        "🔁 Improd.": r[ANOMALIA_SEQ_IMPRODUTIVAS],
                        "Últ. Dia Apontado": r["ultimo_dia_anomalia"],
                    }
                    for r in ranking
                ]
            )
            st.dataframe(df_rk, hide_index=True, width="stretch")


# -----------------------------------------------------------------------------
# Aba 2: Monitoramento Híbrido (Modo Ritmo do Ciclo & Modo Tempo Real)
# -----------------------------------------------------------------------------
def _renderizar_modo_ritmo_ciclo(
    *,
    caminho_str: str,
    mtime: float,
    ciclo_param: str | None,
    regionais_sel: list[str],
    veiculos_sel: list[str],
    equipes_sel: list[str],
    config_atual: dict[str, Any],
    mapa_veiculos_json: str,
    on_abrir_rota_mapa: Callable[[str | None, str, str | None], None],
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    tipo_meta = "faturamento" if eh_cadastro else "os"
    metas_dict = config_atual.get("metas") or {}
    meta_moto_padrao = 10000 if eh_cadastro else 500
    meta_carro_padrao = 24000 if eh_cadastro else 60
    metas_cfg = {
        "Moto": float(metas_dict.get("Moto", config_atual.get("meta_moto", meta_moto_padrao)))
        if eh_cadastro
        else int(metas_dict.get("Moto", config_atual.get("meta_moto", meta_moto_padrao))),
        "Carro": float(metas_dict.get("Carro", config_atual.get("meta_carro", meta_carro_padrao)))
        if eh_cadastro
        else int(metas_dict.get("Carro", config_atual.get("meta_carro", meta_carro_padrao))),
    }
    deduplicar_os = config_atual.get("modo_contagem_os", MODO_CONTAGEM_UNICA) == MODO_CONTAGEM_UNICA

    c_cfg1, c_cfg2, c_cfg3 = st.columns([1.4, 1.5, 1.8])
    with c_cfg1:
        usar_dias_esperados = st.toggle(
            "Simular ciclo em andamento (projeção)",
            value=False,
            key="mon_ritmo_simular_andamento",
            help="Ative quando a base for parcial (meio do ciclo) para projetar o fechamento até a quantidade de dias úteis esperados.",
        )
    with c_cfg2:
        dias_esperados: int | None = None
        if usar_dias_esperados:
            dias_esperados = int(
                st.number_input(
                    "Dias úteis previstos no ciclo",
                    min_value=5,
                    max_value=31,
                    value=24,
                    step=1,
                    key="mon_ritmo_dias_esperados",
                )
            )
        else:
            st.caption("Usando os dias reais de operação presentes no ciclo selecionado.")
    with c_cfg3:
        filtro_semaforo = st.multiselect(
            "Filtrar Semáforo",
            options=list(ORDEM_SEMAFORO),
            format_func=lambda s: METADADOS_SEMAFORO[s]["badge"],
            placeholder="Todos (🔴 🟡 🟢)",
            key="mon_ritmo_filtro_semaforo",
        )

    resultado = _consultar_ritmo_ciclo_cached(
        caminho_str,
        mtime,
        ciclo_param,
        tuple(regionais_sel),
        tuple(veiculos_sel),
        tuple(equipes_sel),
        json.dumps(metas_cfg, sort_keys=True),
        mapa_veiculos_json,
        deduplicar_os,
        dias_esperados,
        tipo_meta,
    )

    if not resultado.get("encontrado"):
        st.warning(resultado.get("erro", "Não foi possível calcular o monitoramento de ritmo."))
        return

    res_m = resultado["resumo"]
    equipes_lista = resultado["equipes"]
    if filtro_semaforo:
        equipes_lista = [e for e in equipes_lista if e["semaforo"] in set(filtro_semaforo)]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("👥 Equipes Monitoradas", _fmt_int(res_m["total_equipes"]))
    m2.metric("🟢 No Ritmo / Meta Batida", _fmt_int(res_m["verde"]))
    m3.metric("🟡 Atenção", _fmt_int(res_m["amarelo"]))
    m4.metric("🔴 Risco Alto", _fmt_int(res_m["vermelho"]))

    status_ciclo = (
        f"Em andamento ({res_m['dias_operacao_ciclo']}/{res_m['dias_ciclo_alvo']} dias • faltam {res_m['dias_restantes']} dia(s))"
        if res_m["em_andamento"]
        else f"Fechamento ({res_m['dias_operacao_ciclo']} dias de operação: {res_m['data_inicio_ciclo']} a {res_m['data_fim_ciclo']})"
    )
    if eh_cadastro:
        fmt_brl = lambda v: f"R$ {float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        st.caption(
            f"📅 **Ciclo `{resultado['ciclo']}`** • {status_ciclo} • "
            f"Metas: Moto `{fmt_brl(metas_cfg['Moto'])}` | Carro `{fmt_brl(metas_cfg['Carro'])}`."
        )
    else:
        st.caption(
            f"📅 **Ciclo `{resultado['ciclo']}`** • {status_ciclo} • "
            f"Metas: Moto `{metas_cfg['Moto']}` OS | Carro `{metas_cfg['Carro']}` OS."
        )

    if not equipes_lista:
        st.info("Nenhuma equipe encontrada para os filtros selecionados.")
        return

    if eh_cadastro:
        df_ritmo = pd.DataFrame(
            [
                {
                    "Semáforo": e["semaforo_badge"],
                    "Equipe": e["equipe"],
                    "Veículo": e["tipo_veiculo"],
                    "Regional": e["regional"],
                    "OS Realizadas": e["os_realizadas"],
                    "Faturamento (R$)": e.get("valor_total", 0.0),
                    "Meta (R$)": e["meta"],
                    "% Meta": e["pct_meta"],
                    "Dias Trab.": e["dias_trabalhados"],
                    "Média R$/Dia": e.get("media_diaria_faturamento", 0.0),
                    "Proj. Fechamento (R$)": e["projecao_fechamento"],
                    "Necess. R$/Dia": e.get("ritmo_necessario_faturamento_dia") if res_m["em_andamento"] else None,
                    "Último Dia": e["ultimo_dia"],
                    "Diagnóstico": e["diagnostico"],
                }
                for e in equipes_lista
            ]
        )
        col_cfg_ritmo = {
            "Faturamento (R$)": st.column_config.NumberColumn("Faturamento (R$)", format="R$ %.2f"),
            "Meta (R$)": st.column_config.NumberColumn("Meta (R$)", format="R$ %.2f"),
            "% Meta": st.column_config.ProgressColumn(
                "% Meta",
                min_value=0.0,
                max_value=120.0,
                format="%.1f%%",
            ),
            "Média R$/Dia": st.column_config.NumberColumn("Média R$/Dia", format="R$ %.2f"),
            "Proj. Fechamento (R$)": st.column_config.NumberColumn("Proj. Fechamento (R$)", format="R$ %.2f"),
            "Necess. R$/Dia": st.column_config.NumberColumn("Necess. R$/Dia", format="R$ %.2f"),
            "Diagnóstico": st.column_config.TextColumn("Diagnóstico", width="large"),
        }
    else:
        df_ritmo = pd.DataFrame(
            [
                {
                    "Semáforo": e["semaforo_badge"],
                    "Equipe": e["equipe"],
                    "Veículo": e["tipo_veiculo"],
                    "Regional": e["regional"],
                    "OS Realizadas": e["os_realizadas"],
                    "Meta": e["meta"],
                    "% Meta": e["pct_meta"],
                    "Dias Trab.": e["dias_trabalhados"],
                    "Média OS/Dia": e["media_diaria_os"],
                    "Proj. Fechamento": e["projecao_fechamento"],
                    "Necess. OS/Dia": e["ritmo_necessario_os_dia"] if res_m["em_andamento"] else None,
                    "Último Dia": e["ultimo_dia"],
                    "Diagnóstico": e["diagnostico"],
                }
                for e in equipes_lista
            ]
        )
        col_cfg_ritmo = {
            "% Meta": st.column_config.ProgressColumn(
                "% Meta",
                min_value=0.0,
                max_value=120.0,
                format="%.1f%%",
            ),
            "Média OS/Dia": st.column_config.NumberColumn("Média OS/Dia", format="%.1f"),
            "Proj. Fechamento": st.column_config.NumberColumn("Proj. Fechamento", format="%.0f"),
            "Necess. OS/Dia": st.column_config.NumberColumn("Necess. OS/Dia", format="%.1f"),
            "Diagnóstico": st.column_config.TextColumn("Diagnóstico", width="large"),
        }
    st.dataframe(
        df_ritmo,
        hide_index=True,
        width="stretch",
        height=min(500, 44 + 35 * min(len(df_ritmo), 13)),
        column_config=col_cfg_ritmo,
    )

    # Atalho direto para a Rota do Dia
    st.divider()
    st.markdown("#### 🧭 Atalho Direto para a Rota do Dia")
    a1, a2 = st.columns([3.4, 1.4])
    opcoes_idx = list(range(len(equipes_lista)))
    with a1:
        idx_eq = st.selectbox(
            "Escolha uma equipe do semáforo para abrir sua última rota ativa no mapa",
            options=opcoes_idx,
            format_func=lambda i: (
                f"{equipes_lista[i]['semaforo_badge']} {equipes_lista[i]['equipe']} "
                f"({equipes_lista[i]['tipo_veiculo']} • {_fmt_pct(equipes_lista[i]['pct_meta'])} da meta • "
                f"dia {equipes_lista[i]['dia_rota_sugerido'] or 'N/D'})"
            ),
            key="mon_ritmo_sel_rota",
        )
    with a2:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        alvo = equipes_lista[idx_eq]
        if st.button(
            "🗺️ Abrir Rota do Dia",
            type="primary",
            width="stretch",
            key="mon_ritmo_btn_abrir_rota",
        ):
            on_abrir_rota_mapa(alvo["ciclo"], alvo["equipe"], alvo["dia_rota_sugerido_iso"] or None)


def _renderizar_modo_tempo_real(
    *,
    caminho_banco: Path,
    opcoes: dict[str, Any],
    ciclo_param: str | None,
    regionais_sel: list[str],
    veiculos_sel: list[str],
    equipes_sel: list[str],
    config_atual: dict[str, Any],
    on_abrir_rota_mapa: Callable[[str | None, str, str | None], None],
) -> None:
    fonte_tr = st.radio(
        "Fonte dos apontamentos do dia",
        options=["banco", "upload_toa"],
        format_func=lambda v: (
            "📅 Consultar dia já importado"
            if v == "banco"
            else "📥 Extração Parcial do Dia do TOA (.xlsx / .csv)"
        ),
        horizontal=True,
        key="mon_tr_fonte",
    )

    mapa_veiculos_cfg = config_atual.get("mapa_veiculos") or {}
    resultado: dict[str, Any] | None = None
    pode_abrir_rota_mapa = False

    if fonte_tr == "upload_toa":
        arquivo_up = st.file_uploader(
            "Envie a extração parcial do dia do TOA (.xlsx ou .csv)",
            type=["xlsx", "xls", "csv"],
            key="mon_tr_upload_toa",
        )
        c_t1, c_t2 = st.columns([1.4, 2.6])
        with c_t1:
            usar_relogio_custom = st.toggle(
                "Definir relógio de referência manualmente",
                value=False,
                key="mon_tr_up_relogio_manual",
            )
        relogio_param: time | None = None
        with c_t2:
            if usar_relogio_custom:
                relogio_param = st.time_input(
                    "⏰ Relógio de Referência (HH:MM)",
                    value=datetime.now().time().replace(second=0, microsecond=0),
                    key="mon_tr_up_hora",
                )
            else:
                st.caption("Usando automaticamente o horário do último apontamento encontrado no arquivo.")

        if arquivo_up is None:
            st.info(
                "📤 Envie uma extração parcial do dia exportada do TOA (`.xlsx` ou `.csv`) para monitorar a ociosidade "
                "em tempo real (`< 15 min` Verde • `15m–1h` Amarelo • `> 1h / sem registro` Vermelho)."
            )
            return

        try:
            registros = carregar_extracao_parcial_toa(
                arquivo_up.getvalue(),
                nome_arquivo=arquivo_up.name,
                fonte_banco=caminho_banco,
                mapa_veiculos=mapa_veiculos_cfg,
            )
        except Exception as exc:
            st.error(f"Erro ao ler a extração do TOA: {exc}")
            return

        if not registros:
            st.warning("O arquivo enviado não contém registros operacionais com coluna `equipe`.")
            return

        if regionais_sel:
            regs_set = set(regionais_sel)
            registros = [r for r in registros if r["regional"] in regs_set]
        if veiculos_sel:
            veic_set = set(veiculos_sel)
            registros = [r for r in registros if r["tipo_veiculo"] in veic_set]
        if equipes_sel:
            eq_set = set(equipes_sel)
            registros = [r for r in registros if r["equipe"] in eq_set]

        resultado = analisar_monitoramento_tempo_real_registros(
            registros,
            relogio_referencia=relogio_param,
            ciclo_referencia=ciclo_param or "Extração TOA",
        )
    else:
        datas_disp = opcoes.get("datas") or []
        if not datas_disp:
            st.warning("Nenhuma data operacional encontrada para o ciclo selecionado.")
            return

        opcoes_data = [d["data_iso"] for d in datas_disp]
        rotulos_data = {
            d["data_iso"]: f"{d['rotulo']} ({_fmt_int(d['total'])} OS • {d['equipes']} eq.)"
            for d in datas_disp
        }
        if st.session_state.get("mon_tr_data_sel") not in opcoes_data:
            st.session_state["mon_tr_data_sel"] = opcoes_data[0]

        t1, t2, t3 = st.columns([1.6, 1.3, 1.6])
        with t1:
            data_iso_sel = st.selectbox(
                "Data de Referência",
                options=opcoes_data,
                format_func=lambda k: rotulos_data.get(k, k),
                key="mon_tr_data_sel",
            )
        with t2:
            relogio_sel = st.time_input(
                "⏰ Relógio de Referência",
                value=time(16, 0),
                step=300,
                key="mon_tr_banco_hora",
                help="Simula ou audita a ociosidade de cada equipe naquele instante do dia.",
            )
        with t3:
            st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
            incluir_sem_reg = st.toggle(
                "Incluir equipes do ciclo sem registro no dia",
                value=True,
                key="mon_tr_incluir_sem_reg",
            )

        resultado = consultar_monitoramento_tempo_real_banco(
            caminho_banco,
            ciclo=ciclo_param,
            data_unica=data_iso_sel,
            relogio_referencia=relogio_sel,
            regionais=regionais_sel or None,
            veiculos=veiculos_sel or None,
            equipes=equipes_sel or None,
            incluir_equipes_sem_registro=incluir_sem_reg,
            mapa_veiculos=mapa_veiculos_cfg,
        )
        pode_abrir_rota_mapa = True

    if not resultado:
        return

    res_tr = resultado["resumo"]
    filtro_sem_tr = st.multiselect(
        "Filtrar Semáforo de Ociosidade",
        options=list(ORDEM_SEMAFORO),
        format_func=lambda s: METADADOS_SEMAFORO[s]["badge"],
        placeholder="Todos (🔴 >1h/Sem reg. • 🟡 15m–1h • 🟢 <15m)",
        key="mon_tr_filtro_sem",
    )

    equipes_tr = resultado["equipes"]
    if filtro_sem_tr:
        equipes_tr = [e for e in equipes_tr if e["semaforo"] in set(filtro_sem_tr)]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("👥 Equipes Monitoradas", _fmt_int(res_tr["total_equipes"]))
    k2.metric("🟢 Ativas (< 15 min)", _fmt_int(res_tr["verde"]))
    k3.metric("🟡 Atenção (15m–1h)", _fmt_int(res_tr["amarelo"]))
    k4.metric(
        "🔴 Críticas (> 1h / Sem reg.)",
        _fmt_int(res_tr["vermelho"]),
        delta=f"{res_tr['equipes_sem_registro']} sem registro" if res_tr["equipes_sem_registro"] else None,
        delta_color="off",
    )

    st.caption(
        f"⏰ **Relógio de Referência:** `{resultado['relogio_referencia']}` • "
        f"**Data:** `{resultado['data'] or 'N/D'}` • "
        f"**OS registradas no dia:** {_fmt_int(res_tr['total_os_dia'])}"
    )

    if not equipes_tr:
        st.info("Nenhuma equipe corresponde aos filtros atuais.")
        return

    df_tr = pd.DataFrame(
        [
            {
                "Semáforo": e["semaforo_badge"],
                "Equipe": e["equipe"],
                "Veículo": e["tipo_veiculo"],
                "Regional": e["regional"],
                "Último Apont.": e["ultimo_horario"],
                "Ociosidade": e["ociosidade_texto"],
                "OS Hoje": e["os_no_dia"],
                "Concluídas": e["concluidas_no_dia"],
                "Improdutivas": e["improdutivas_no_dia"],
                "Último Local": e["ultimo_local"],
                "Diagnóstico": e["diagnostico"],
                "Último GPS": e["google_maps_url"] or None,
            }
            for e in equipes_tr
        ]
    )
    st.dataframe(
        df_tr,
        hide_index=True,
        width="stretch",
        height=min(500, 44 + 35 * min(len(df_tr), 13)),
        column_config={
            "Último GPS": st.column_config.LinkColumn("Último GPS", display_text="🗺️ Abrir Maps"),
        },
    )

    if pode_abrir_rota_mapa:
        equipes_com_reg = [e for e in equipes_tr if e["os_no_dia"] > 0]
        if equipes_com_reg:
            st.divider()
            st.markdown("#### 🧭 Atalho Direto para a Rota do Dia")
            r1, r2 = st.columns([3.4, 1.4])
            with r1:
                idx_tr = st.selectbox(
                    "Selecione uma equipe com atividade neste dia para auditar a rota no mapa",
                    options=list(range(len(equipes_com_reg))),
                    format_func=lambda i: (
                        f"{equipes_com_reg[i]['semaforo_badge']} {equipes_com_reg[i]['equipe']} "
                        f"(última às {equipes_com_reg[i]['ultimo_horario']} • "
                        f"{equipes_com_reg[i]['os_no_dia']} OS • ociosidade {equipes_com_reg[i]['ociosidade_texto']})"
                    ),
                    key="mon_tr_sel_rota",
                )
            with r2:
                st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
                alvo_tr = equipes_com_reg[idx_tr]
                if st.button(
                    "🗺️ Abrir Rota do Dia",
                    type="primary",
                    width="stretch",
                    key="mon_tr_btn_abrir_rota",
                ):
                    on_abrir_rota_mapa(
                        alvo_tr["ciclo"] or ciclo_param,
                        alvo_tr["equipe"],
                        alvo_tr["data_iso"] or None,
                    )


# -----------------------------------------------------------------------------
# Ponto de Entrada da Visão `🛡️ Auditoria & Monitoramento`
# -----------------------------------------------------------------------------
def renderizar_view_auditoria_monitoramento(
    *,
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    config_atual: dict[str, Any],
    on_abrir_configuracoes: Callable[[], None],
    on_abrir_rota_mapa: Callable[[str | None, str, str | None], None],
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    """Renderiza a visão `🛡️ Auditoria & Monitoramento` completa no Streamlit."""
    st.title("🛡️ Auditoria & Monitoramento")

    if caminho_banco is None or resumo is None:
        st.info(
            "Nenhuma base de dados foi carregada ainda. "
            "Abra **⚙️ Painel & Configurações** para importar a base de fechamento."
        )
        if st.button("⚙️ Ir para Painel & Configurações", type="primary"):
            on_abrir_configuracoes()
        return

    mtime = _mtime_banco(caminho_banco)
    caminho_str = str(caminho_banco)

    opcoes_base = _carregar_opcoes_auditoria_cached(caminho_str, mtime, None)
    ciclos_disp: list[str] = opcoes_base["ciclos"]
    cobertura_por_ciclo: dict[str, dict[str, Any]] = opcoes_base["cobertura_gps_por_ciclo"]
    ciclo_sugerido: str | None = opcoes_base["ciclo_sugerido"]

    opcoes_ciclo = ["Todos os ciclos"] + list(reversed(ciclos_disp))
    if "aud_ciclo_sel" not in st.session_state or st.session_state["aud_ciclo_sel"] not in opcoes_ciclo:
        st.session_state["aud_ciclo_sel"] = ciclo_sugerido if ciclo_sugerido in opcoes_ciclo else opcoes_ciclo[0]

    def _fmt_ciclo(c: str) -> str:
        if c == "Todos os ciclos":
            return "Todos os ciclos"
        cov = cobertura_por_ciclo.get(c)
        if not cov:
            return c
        return f"{c} ({_fmt_pct(cov['pct'])} GPS)"

    # Filtros globais da visão
    f1, f2, f3, f4 = st.columns([1.4, 1.1, 0.9, 1.8])
    with f1:
        ciclo_escolhido = st.selectbox(
            "Ciclo",
            options=opcoes_ciclo,
            format_func=_fmt_ciclo,
            key="aud_ciclo_sel",
        )

    ciclo_param = None if ciclo_escolhido == "Todos os ciclos" else ciclo_escolhido
    opcoes = _carregar_opcoes_auditoria_cached(caminho_str, mtime, ciclo_param)

    with f2:
        regionais_sel = st.multiselect(
            "Regional",
            options=opcoes["regionais"],
            placeholder="Todas as regionais",
            key="aud_regionais_sel",
        )
    with f3:
        veiculos_sel = st.multiselect(
            "Veículo",
            options=opcoes["veiculos"],
            placeholder="Moto e Carro",
            key="aud_veiculos_sel",
        )
    with f4:
        equipes_sel = st.multiselect(
            "Equipes",
            options=opcoes["equipes"],
            placeholder="Todas as equipes",
            key="aud_equipes_sel",
        )

    mapa_veiculos_json = json.dumps(config_atual.get("mapa_veiculos") or {}, sort_keys=True)

    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        from dominio.corte.diarias import consultar_auxiliares

        aux = consultar_auxiliares(caminho_banco, ciclo_param)
        if not aux.empty:
            for coluna, escolhas in (("Regional", regionais_sel), ("Equipe", equipes_sel), ("Veiculo", veiculos_sel)):
                if escolhas:
                    aux = aux[aux[coluna].isin(escolhas)]
            with st.expander(f"Atividades auxiliares sem OS ({len(aux)})"):
                st.caption("Registros das bases diárias. Não entram na produção, nas metas ou no faturamento.")
                st.dataframe(aux, hide_index=True, width="stretch")

    tab_anom, tab_mon = st.tabs(
        [
            "🔍 Auditoria de Anomalias",
            "🚦 Monitoramento Híbrido",
        ]
    )

    with tab_anom:
        _renderizar_aba_anomalias(
            caminho_str=caminho_str,
            mtime=mtime,
            ciclo_param=ciclo_param,
            ciclo_label=ciclo_escolhido,
            regionais_sel=regionais_sel,
            veiculos_sel=veiculos_sel,
            equipes_sel=equipes_sel,
            mapa_veiculos_json=mapa_veiculos_json,
            on_abrir_rota_mapa=on_abrir_rota_mapa,
        )

    with tab_mon:
        modo_mon = st.radio(
            "Modo de Monitoramento",
            options=["ritmo_ciclo", "tempo_real"],
            format_func=lambda m: (
                "📈 Modo Ritmo do Ciclo (Projeção de Metas)"
                if m == "ritmo_ciclo"
                else "⏱️ Modo Tempo Real (Ociosidade TOA)"
            ),
            horizontal=True,
            key="mon_modo_hibrido",
        )
        if modo_mon == "ritmo_ciclo":
            _renderizar_modo_ritmo_ciclo(
                caminho_str=caminho_str,
                mtime=mtime,
                ciclo_param=ciclo_param,
                regionais_sel=regionais_sel,
                veiculos_sel=veiculos_sel,
                equipes_sel=equipes_sel,
                config_atual=config_atual,
                mapa_veiculos_json=mapa_veiculos_json,
                on_abrir_rota_mapa=on_abrir_rota_mapa,
                contrato_id=contrato_id,
            )
        else:
            _renderizar_modo_tempo_real(
                caminho_banco=caminho_banco,
                opcoes=opcoes,
                ciclo_param=ciclo_param,
                regionais_sel=regionais_sel,
                veiculos_sel=veiculos_sel,
                equipes_sel=equipes_sel,
                config_atual=config_atual,
                on_abrir_rota_mapa=on_abrir_rota_mapa,
            )
