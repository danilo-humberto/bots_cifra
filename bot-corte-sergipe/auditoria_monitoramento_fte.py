"""Visão `🛡️ Auditoria & Monitoramento` para o contrato FTE & Recadastro (Fase 10 — LGPD-Safe).

Implementa:
- **Seção 1 — Monitoramento Tempo Real & Ritmo:**
  - *Modo Tempo Real:* tabela dos agentes cadastrados (e eventuais fora da lista) com
    **relógio de referência configurável**, semáforo de ociosidade com precisão em segundos
    via `DATAHORAFIM` (`Verde < 15 min`, `Amarelo 15m–1h`, `Vermelho > 1h / Sem registro`),
    filtros por Regional/Equipe/Status/Classificação/Busca, exportação **Excel (.xlsx)** e
    **Área de Transferência** em 1 clique, além de *drill-down* em 1 clique para a
    **Rota do Dia no Mapa** e para os **Apontamentos Paginados**.
  - *Modo Ritmo no Período:* projeção contra a meta individual por agente.
- **Seção 2 — Auditoria de Anomalias (5 Detectores SQL):**
  - `Sem GPS`, `Coordenada Repetida`, `Rajada Temporal` (`DATAHORAFIM`),
    `Deslocamento Suspeito` (Haversine vs segundos) e `Sequência de Improdutivas`,
    com aviso amigável para métricas ausentes (`duração individual` e `SLA`), paginação,
    CSV LGPD-safe e *drill-down* para a Rota do Dia.
- **Seção 3 — Apontamentos Paginados (Google Maps):**
  - Tabela paginada operacional com carimbo `HH:MM:SS`, link direto do Google Maps e CSV.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from auditoria import (
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_SEM_GPS,
    ANOMALIA_SEQ_IMPRODUTIVAS,
    METADADOS_SEMAFORO,
    ORDEM_SEMAFORO,
    paginar_apontamentos,
)
from auditoria_fte import (
    METADADOS_ANOMALIAS_FTE,
    ORDEM_ANOMALIAS_FTE,
    ParametrosAuditoriaFTE,
    consultar_apontamentos_paginados_fte,
    consultar_monitoramento_ritmo_fte,
    consultar_monitoramento_tempo_real_fte,
    detectar_anomalias_fte,
    gerar_csv_anomalias_fte,
    gerar_csv_apontamentos_fte,
    gerar_excel_monitoramento_fte,
    gerar_texto_clipboard_monitoramento_fte,
    obter_avisos_capacidades_ausentes_auditoria_fte,
    obter_opcoes_filtros_auditoria_fte,
)
from config import META_AGENTE_FTE_PADRAO
from geo import METADADOS_CATEGORIAS_FTE, ORDEM_CATEGORIAS_FTE

SECAO_MONITORAMENTO = "monitoramento"
SECAO_ANOMALIAS = "anomalias"
SECAO_APONTAMENTOS = "apontamentos"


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


def _renderizar_botao_copiar_clipboard_fte(texto: str, key_sufixo: str = "tr") -> None:
    """Botão HTML/JS de 1 clique para copiar o monitoramento para a área de transferência."""
    texto_js = json.dumps(texto)
    btn_id = f"btn-copy-mon-{key_sufixo}"
    fn_name = f"copiarMonFte_{key_sufixo}"
    html = f"""
    <style>html, body {{ margin: 0; padding: 0; overflow: hidden; }}</style>
    <div style="display:flex;align-items:center;margin:0;padding:0;">
      <button id="{btn_id}" onclick="{fn_name}()" style="
        width:100%;
        height:38px;
        background:#0F766E;
        color:#FFFFFF;
        border:none;
        border-radius:8px;
        font-family:system-ui,-apple-system,sans-serif;
        font-size:13.5px;
        font-weight:600;
        cursor:pointer;
      ">📋 Copiar para Área de Transferência</button>
    </div>
    <script>
      const textoMon_{key_sufixo} = {texto_js};
      async function {fn_name}() {{
        const btn = document.getElementById('{btn_id}');
        try {{
          await navigator.clipboard.writeText(textoMon_{key_sufixo});
          btn.innerText = '✅ Copiado!';
          btn.style.background = '#15803D';
        }} catch (e) {{
          const ta = document.createElement('textarea');
          ta.value = textoMon_{key_sufixo};
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
          btn.innerText = '✅ Copiado!';
          btn.style.background = '#15803D';
        }}
        setTimeout(() => {{
          btn.innerText = '📋 Copiar para Área de Transferência';
          btn.style.background = '#0F766E';
        }}, 2500);
      }}
    </script>
    """
    components.html(html, height=40)


@st.cache_data(show_spinner=False, ttl=120)
def _carregar_opcoes_auditoria_fte_cached(caminho_str: str, mtime: float) -> dict[str, Any]:
    _ = mtime
    return obter_opcoes_filtros_auditoria_fte(Path(caminho_str))


@st.cache_data(show_spinner=False, ttl=120)
def _detectar_anomalias_fte_cached(
    caminho_str: str,
    mtime: float,
    data_inicio: str | None,
    data_fim: str | None,
    arquivos: tuple[str, ...],
    regionais: tuple[str, ...],
    equipes: tuple[str, ...],
    agentes: tuple[str, ...],
    cobertura_gps_min_pct: float,
    min_coord_repetida: int,
    min_rajada_mesmo_minuto: int,
    velocidade_max_kmh: float,
    distancia_min_deslocamento_km: float,
    min_seq_improdutivas: int,
) -> dict[str, Any]:
    _ = mtime
    params = ParametrosAuditoriaFTE(
        cobertura_gps_min_pct=cobertura_gps_min_pct,
        min_coord_repetida=min_coord_repetida,
        min_rajada_mesmo_minuto=min_rajada_mesmo_minuto,
        velocidade_max_kmh=velocidade_max_kmh,
        distancia_min_deslocamento_km=distancia_min_deslocamento_km,
        min_seq_improdutivas=min_seq_improdutivas,
    )
    return detectar_anomalias_fte(
        Path(caminho_str),
        data_inicio=data_inicio,
        data_fim=data_fim,
        arquivos=list(arquivos) or None,
        regionais=list(regionais) or None,
        equipes=list(equipes) or None,
        agentes=list(agentes) or None,
        parametros=params,
        pagina=1,
        tamanho_pagina=50,
    )


def _ir_para_apontamentos_agente(agente: str, data_iso: str | None) -> None:
    st.session_state["fte_aud_apont_drilldown"] = {
        "agente": agente,
        "data_iso": data_iso or "",
    }
    st.session_state["fte_aud_proxima_secao"] = SECAO_APONTAMENTOS
    st.rerun()


# -----------------------------------------------------------------------------
# Seção 1: Monitoramento em Tempo Real & Ritmo
# -----------------------------------------------------------------------------
def _renderizar_secao_monitoramento_fte(
    *,
    caminho_banco: Path,
    opcoes: dict[str, Any],
    arquivos_sel: list[str],
    regionais_sel: list[str],
    equipes_sel: list[str],
    config_fte: dict[str, Any],
    on_abrir_rota_mapa: Callable[[str, str | None], None],
) -> None:
    submodo = st.radio(
        "Modo de Monitoramento",
        options=["tempo_real", "ritmo_periodo"],
        format_func=lambda m: (
            "⏱️ Tempo Real (Ociosidade via DATAHORAFIM)"
            if m == "tempo_real"
            else "📈 Ritmo no Período (Projeção de Meta)"
        ),
        horizontal=True,
        key="fte_mon_submodo",
    )

    meta_padrao = int(config_fte.get("meta_por_agente", META_AGENTE_FTE_PADRAO))
    datas_info = opcoes.get("datas") or []

    if submodo == "tempo_real":
        if not datas_info:
            st.warning("Nenhuma visita com data encontrada no banco FTE.")
            return

        opcoes_data = [d["data_iso"] for d in datas_info]
        rotulos_data = {
            d["data_iso"]: f"{d['rotulo']} ({_fmt_int(d['total'])} vis. • {d['agentes']} ag.)"
            for d in datas_info
        }
        if st.session_state.get("fte_mon_tr_data_sel") not in opcoes_data:
            st.session_state["fte_mon_tr_data_sel"] = opcoes_data[0]

        c1, c2, c3, c4 = st.columns([1.5, 1.3, 1.1, 1.2])
        with c1:
            data_iso_sel = st.selectbox(
                "Data de Referência",
                options=opcoes_data,
                format_func=lambda k: rotulos_data.get(k, k),
                key="fte_mon_tr_data_sel",
            )
        with c2:
            usar_relogio_manual = st.toggle(
                "Relógio de referência manual",
                value=False,
                key="fte_mon_tr_relogio_manual",
                help="Desligado: usa o último horário (HH:MM:SS) encontrado em DATAHORAFIM no dia.",
            )
        with c3:
            relogio_sel: time | None = None
            if usar_relogio_manual:
                relogio_sel = st.time_input(
                    "⏰ Relógio (HH:MM)",
                    value=time(16, 0),
                    step=300,
                    key="fte_mon_tr_hora_manual",
                )
            else:
                st.caption("⏰ Relógio: automático pelo último apontamento do dia.")
        with c4:
            st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
            incluir_sem_reg = st.toggle(
                "Incluir sem registro no dia",
                value=True,
                key="fte_mon_tr_incluir_sem_reg",
            )

        f1, f2, f3 = st.columns([1.4, 1.4, 1.3])
        with f1:
            filtro_sem = st.multiselect(
                "Status (Semáforo)",
                options=list(ORDEM_SEMAFORO),
                format_func=lambda s: METADADOS_SEMAFORO[s]["badge"],
                placeholder="Todos (🔴 >1h/Sem reg. • 🟡 15m–1h • 🟢 <15m)",
                key="fte_mon_tr_semaforo",
            )
        with f2:
            filtro_cls = st.multiselect(
                "Classificação",
                options=list(ORDEM_CATEGORIAS_FTE),
                format_func=lambda c: METADADOS_CATEGORIAS_FTE[c]["rotulo"],
                placeholder="Todas as classificações",
                key="fte_mon_tr_classificacoes",
            )
        with f3:
            busca_ag = st.text_input(
                "Buscar Agente ou Equipe",
                placeholder="Ex.: THANISI, EQUIPE 01...",
                key="fte_mon_tr_busca",
            )

        resultado = consultar_monitoramento_tempo_real_fte(
            caminho_banco,
            data_unica=data_iso_sel,
            relogio_referencia=relogio_sel,
            arquivos=arquivos_sel or None,
            regionais=regionais_sel or None,
            equipes=equipes_sel or None,
            classificacoes=filtro_cls or None,
            status_semaforo=filtro_sem or None,
            busca_agente=busca_ag or None,
            incluir_sem_registro=incluir_sem_reg,
            meta_por_agente=meta_padrao,
        )

        res_tr = resultado["resumo"]
        agentes_tr = resultado["agentes"]

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("👥 Agentes Monitorados", _fmt_int(res_tr["total_agentes"]))
        k2.metric("🟢 Ativos (< 15 min)", _fmt_int(res_tr["verde"]))
        k3.metric("🟡 Atenção (15m–1h)", _fmt_int(res_tr["amarelo"]))
        k4.metric(
            "🔴 Críticos (> 1h / Sem reg.)",
            _fmt_int(res_tr["vermelho"]),
            delta=f"{res_tr['agentes_sem_registro']} sem registro" if res_tr["agentes_sem_registro"] else None,
            delta_color="off",
        )

        st.caption(
            f"⏰ **Relógio de Referência:** `{resultado['relogio_referencia']}` • "
            f"**Data:** `{resultado['data'] or 'N/D'}` • "
            f"**Visitas no dia:** {_fmt_int(res_tr['total_visitas_dia'])} • "
            f"**Vendas:** {_fmt_int(res_tr['total_vendas_dia'])} ({_fmt_pct(res_tr['taxa_conversao_pct'])})"
        )

        if not agentes_tr:
            st.info("Nenhum agente corresponde aos filtros selecionados.")
            return

        # Exportações Excel + Área de Transferência
        e1, e2, _ = st.columns([1.3, 1.7, 2.0])
        with e1:
            slug_tr = _slug_arquivo(f"monitoramento_fte_{resultado['data_iso']}")
            st.download_button(
                "⬇️ Exportar Excel (.xlsx)",
                data=gerar_excel_monitoramento_fte(
                    agentes_tr,
                    data_label=resultado["data"],
                    relogio_referencia=resultado["relogio_referencia"],
                ),
                file_name=f"{slug_tr}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                width="stretch",
                key="fte_mon_tr_dl_excel",
            )
        with e2:
            txt_clip = gerar_texto_clipboard_monitoramento_fte(resultado, agentes_filtrados=agentes_tr)
            _renderizar_botao_copiar_clipboard_fte(txt_clip, key_sufixo="tr")

        df_tr = pd.DataFrame(
            [
                {
                    "Semáforo": a["semaforo_badge"],
                    "Agente": a["agente"],
                    "Equipe": a["equipe"],
                    "Regional": a["regional"],
                    "1º Apont.": a["primeiro_horario"],
                    "Últ. Apont.": a["ultimo_horario"],
                    "Ociosidade": a["ociosidade_texto"],
                    "Visitas": a["total_visitas"],
                    "Vendas": a["vendas"],
                    "Conv.%": a["taxa_conversao_pct"],
                    "Aus.": a["ausente"],
                    "Rec.": a["recusa"],
                    "Fraude": a["fraude"],
                    "Outros": a["outros"],
                    "Último Local": a["ultimo_local"],
                    "Diagnóstico": a["diagnostico"],
                    "Último GPS": a["google_maps_url"] or None,
                }
                for a in agentes_tr
            ]
        )
        st.dataframe(
            df_tr,
            hide_index=True,
            width="stretch",
            height=min(520, 44 + 35 * min(len(df_tr), 13)),
            column_config={
                "Conv.%": st.column_config.NumberColumn("Conv.%", format="%.1f%%"),
                "Último GPS": st.column_config.LinkColumn("Último GPS", display_text="🗺️ Abrir Maps"),
            },
        )

        # Drill-down em 1 clique para Rota do Dia no Mapa e Apontamentos Paginados
        agentes_com_vis = [a for a in agentes_tr if a["total_visitas"] > 0]
        if agentes_com_vis:
            st.divider()
            st.markdown("#### 🧭 Drill-down em 1 Clique (Mapa & Apontamentos)")
            d1, d2, d3 = st.columns([2.8, 1.3, 1.4])
            with d1:
                idx_ag = st.selectbox(
                    "Selecione um agente para auditar a rota no mapa ou listar apontamentos",
                    options=list(range(len(agentes_com_vis))),
                    format_func=lambda i: (
                        f"{agentes_com_vis[i]['semaforo_badge']} {agentes_com_vis[i]['agente']} "
                        f"({agentes_com_vis[i]['equipe']} • últ. {agentes_com_vis[i]['ultimo_horario']} • "
                        f"{agentes_com_vis[i]['total_visitas']} vis.)"
                    ),
                    key="fte_mon_tr_drilldown_ag",
                )
            alvo = agentes_com_vis[idx_ag]
            with d2:
                st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
                if st.button(
                    "🗺️ Abrir Rota do Dia",
                    type="primary",
                    width="stretch",
                    key="fte_mon_tr_btn_rota",
                ):
                    on_abrir_rota_mapa(alvo["agente"], alvo["data_iso"])
            with d3:
                st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
                if st.button(
                    "📋 Ver Apontamentos",
                    width="stretch",
                    key="fte_mon_tr_btn_apont",
                ):
                    _ir_para_apontamentos_agente(alvo["agente"], alvo["data_iso"])
        return

    # Submodo: Ritmo no Período
    datas_disp = opcoes.get("datas_disponiveis") or []
    dt_min = date.fromisoformat(datas_disp[0]) if datas_disp else date.today()
    dt_max = date.fromisoformat(datas_disp[-1]) if datas_disp else date.today()

    r1, r2, r3, r4 = st.columns([1.2, 1.2, 1.1, 1.4])
    with r1:
        dt_ini_sel = st.date_input(
            "Data Início",
            value=dt_min,
            min_value=dt_min,
            max_value=dt_max,
            format="DD/MM/YYYY",
            key="fte_mon_ritmo_dt_ini",
        )
    with r2:
        dt_fim_sel = st.date_input(
            "Data Fim",
            value=dt_max,
            min_value=dt_min,
            max_value=dt_max,
            format="DD/MM/YYYY",
            key="fte_mon_ritmo_dt_fim",
        )
    with r3:
        meta_ritmo = int(
            st.number_input(
                "Meta / Agente",
                min_value=1,
                max_value=5000,
                value=max(1, meta_padrao),
                step=5,
                key="fte_mon_ritmo_meta",
            )
        )
    with r4:
        simular_andamento = st.toggle(
            "Simular período em andamento",
            value=False,
            key="fte_mon_ritmo_simular",
        )
        dias_esp_val: int | None = None
        if simular_andamento:
            dias_esp_val = int(
                st.number_input(
                    "Dias úteis previstos",
                    min_value=1,
                    max_value=31,
                    value=22,
                    step=1,
                    key="fte_mon_ritmo_dias_esp",
                )
            )

    f_r1, f_r2 = st.columns([1.5, 1.5])
    with f_r1:
        sem_ritmo = st.multiselect(
            "Filtrar Semáforo",
            options=list(ORDEM_SEMAFORO),
            format_func=lambda s: METADADOS_SEMAFORO[s]["badge"],
            placeholder="Todos (🔴 🟡 🟢)",
            key="fte_mon_ritmo_sem",
        )
    with f_r2:
        busca_ritmo = st.text_input(
            "Buscar Agente ou Equipe",
            placeholder="Nome do agente ou equipe...",
            key="fte_mon_ritmo_busca",
        )

    di_str = dt_ini_sel.isoformat() if isinstance(dt_ini_sel, date) else None
    df_str = dt_fim_sel.isoformat() if isinstance(dt_fim_sel, date) else None
    if di_str and df_str and di_str > df_str:
        st.warning("Data inicial não pode ser posterior à data final.")
        return

    res_ritmo = consultar_monitoramento_ritmo_fte(
        caminho_banco,
        data_inicio=di_str,
        data_fim=df_str,
        arquivos=arquivos_sel or None,
        regionais=regionais_sel or None,
        equipes=equipes_sel or None,
        status_semaforo=sem_ritmo or None,
        busca_agente=busca_ritmo or None,
        meta_por_agente=meta_ritmo,
        dias_esperados=dias_esp_val,
    )

    res_m = res_ritmo["resumo"]
    lista_r = res_ritmo["agentes"]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("👥 Agentes Monitorados", _fmt_int(res_m["total_agentes"]))
    m2.metric("🟢 No Ritmo / Meta Batida", _fmt_int(res_m["verde"]))
    m3.metric("🟡 Atenção", _fmt_int(res_m["amarelo"]))
    m4.metric("🔴 Risco Alto / Zerado", _fmt_int(res_m["vermelho"]))

    if not lista_r:
        st.info("Nenhum agente encontrado para os filtros atuais.")
        return

    df_rit = pd.DataFrame(
        [
            {
                "Semáforo": a["semaforo_badge"],
                "Agente": a["agente"],
                "Equipe": a["equipe"],
                "Regional": a["regional"],
                "Visitas": a["total_visitas"],
                "Vendas": a["vendas"],
                "Conv.%": a["taxa_conversao_pct"],
                "Meta": a["meta"],
                "% Meta": a["pct_meta"],
                "Dias Trab.": a["dias_trabalhados"],
                "Média Vis./Dia": a["media_diaria_visitas"],
                "Proj. Fech.": a["projecao_fechamento"],
                "Últ. Dia": a["ultimo_dia"],
                "Diagnóstico": a["diagnostico"],
            }
            for a in lista_r
        ]
    )
    st.dataframe(
        df_rit,
        hide_index=True,
        width="stretch",
        height=min(500, 44 + 35 * min(len(df_rit), 13)),
        column_config={
            "% Meta": st.column_config.ProgressColumn("% Meta", min_value=0.0, max_value=120.0, format="%.1f%%"),
            "Conv.%": st.column_config.NumberColumn("Conv.%", format="%.1f%%"),
            "Média Vis./Dia": st.column_config.NumberColumn("Média Vis./Dia", format="%.1f"),
            "Proj. Fech.": st.column_config.NumberColumn("Proj. Fech.", format="%.0f"),
        },
    )

    com_vis = [a for a in lista_r if a["total_visitas"] > 0]
    if com_vis:
        st.divider()
        st.markdown("#### 🧭 Drill-down em 1 Clique (Mapa & Apontamentos)")
        a1, a2, a3 = st.columns([2.8, 1.3, 1.4])
        with a1:
            idx_r = st.selectbox(
                "Selecione um agente para abrir sua última rota no mapa ou apontamentos",
                options=list(range(len(com_vis))),
                format_func=lambda i: (
                    f"{com_vis[i]['semaforo_badge']} {com_vis[i]['agente']} "
                    f"({com_vis[i]['equipe']} • {_fmt_pct(com_vis[i]['pct_meta'])} da meta • dia {com_vis[i]['dia_rota_sugerido']})"
                ),
                key="fte_mon_ritmo_drill_ag",
            )
        alvo_r = com_vis[idx_r]
        with a2:
            st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
            if st.button("🗺️ Abrir Rota do Dia", type="primary", width="stretch", key="fte_mon_ritmo_btn_rota"):
                on_abrir_rota_mapa(alvo_r["agente"], alvo_r["dia_rota_sugerido_iso"] or None)
        with a3:
            st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
            if st.button("📋 Ver Apontamentos", width="stretch", key="fte_mon_ritmo_btn_apont"):
                _ir_para_apontamentos_agente(alvo_r["agente"], alvo_r["dia_rota_sugerido_iso"] or None)


# -----------------------------------------------------------------------------
# Seção 2: Auditoria de Anomalias (5 Detectores SQL)
# -----------------------------------------------------------------------------
def _renderizar_secao_anomalias_fte(
    *,
    caminho_str: str,
    mtime: float,
    opcoes: dict[str, Any],
    arquivos_sel: list[str],
    regionais_sel: list[str],
    equipes_sel: list[str],
    on_abrir_rota_mapa: Callable[[str, str | None], None],
) -> None:
    for av in obter_avisos_capacidades_ausentes_auditoria_fte():
        st.caption(f"ℹ️ **{av['rotulo']}:** {av['mensagem']}")

    datas_disp = opcoes.get("datas_disponiveis") or []
    dt_min = date.fromisoformat(datas_disp[0]) if datas_disp else date.today()
    dt_max = date.fromisoformat(datas_disp[-1]) if datas_disp else date.today()

    c_d1, c_d2, c_d3 = st.columns([1.1, 1.1, 2.2])
    with c_d1:
        dt_ini = st.date_input(
            "Data Início",
            value=dt_min,
            min_value=dt_min,
            max_value=dt_max,
            format="DD/MM/YYYY",
            key="fte_aud_dt_ini",
        )
    with c_d2:
        dt_fim = st.date_input(
            "Data Fim",
            value=dt_max,
            min_value=dt_min,
            max_value=dt_max,
            format="DD/MM/YYYY",
            key="fte_aud_dt_fim",
        )
    with c_d3:
        agentes_sel = st.multiselect(
            "Filtrar Agentes (opcional)",
            options=opcoes.get("agentes") or [],
            placeholder="Todos os agentes",
            key="fte_aud_agentes_sel",
        )

    di_str = dt_ini.isoformat() if isinstance(dt_ini, date) else None
    df_str = dt_fim.isoformat() if isinstance(dt_fim, date) else None
    if di_str and df_str and di_str > df_str:
        st.warning("Data inicial não pode ser posterior à data final.")
        return

    with st.expander("⚙️ Parâmetros de Sensibilidade dos Detectores", expanded=False):
        p1, p2, p3, p4 = st.columns(4)
        with p1:
            min_coord_rep = st.number_input(
                "Mín. baixas na mesma coord.",
                min_value=2,
                max_value=20,
                value=3,
                step=1,
                key="fte_aud_min_coord_rep",
            )
            cobertura_gps_min = st.number_input(
                "Cobertura GPS mín. p/ Sem GPS (%)",
                min_value=0.0,
                max_value=100.0,
                value=50.0,
                step=5.0,
                key="fte_aud_cov_gps_min",
            )
        with p2:
            min_rajada_min = st.number_input(
                "Mín. apontamentos no mesmo minuto",
                min_value=2,
                max_value=20,
                value=3,
                step=1,
                key="fte_aud_min_rajada",
            )
        with p3:
            vel_max_kmh = st.number_input(
                "Velocidade máx. linha reta (km/h)",
                min_value=40.0,
                max_value=250.0,
                value=110.0,
                step=10.0,
                key="fte_aud_vel_max_kmh",
            )
            dist_min_km = st.number_input(
                "Distância mín. deslocamento (km)",
                min_value=0.3,
                max_value=20.0,
                value=1.5,
                step=0.5,
                key="fte_aud_dist_min_km",
            )
        with p4:
            min_seq_improd = st.number_input(
                "Mín. Ausente/Recusa consecutivas",
                min_value=3,
                max_value=30,
                value=5,
                step=1,
                key="fte_aud_min_seq_improd",
            )

    with st.spinner("Executando detectores de anomalias FTE no DuckDB local..."):
        resultado = _detectar_anomalias_fte_cached(
            caminho_str,
            mtime,
            di_str,
            df_str,
            tuple(arquivos_sel),
            tuple(regionais_sel),
            tuple(equipes_sel),
            tuple(agentes_sel),
            float(cobertura_gps_min),
            int(min_coord_rep),
            int(min_rajada_min),
            float(vel_max_kmh),
            float(dist_min_km),
            int(min_seq_improd),
        )

    res_aud = resultado["resumo"]
    cont_tipo = res_aud["contagem_por_tipo"]

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("📡 Sem GPS", _fmt_int(cont_tipo.get(ANOMALIA_SEM_GPS, 0)), help=METADADOS_ANOMALIAS_FTE[ANOMALIA_SEM_GPS]["descricao"])
    k2.metric("📍 Coord. Repetida", _fmt_int(cont_tipo.get(ANOMALIA_COORD_REPETIDA, 0)), help=METADADOS_ANOMALIAS_FTE[ANOMALIA_COORD_REPETIDA]["descricao"])
    k3.metric("⚡ Rajada Temporal", _fmt_int(cont_tipo.get(ANOMALIA_RAJADA_TEMPORAL, 0)), help=METADADOS_ANOMALIAS_FTE[ANOMALIA_RAJADA_TEMPORAL]["descricao"])
    k4.metric("🚀 Desloc. Suspeito", _fmt_int(cont_tipo.get(ANOMALIA_DESLOCAMENTO_SUSPEITO, 0)), help=METADADOS_ANOMALIAS_FTE[ANOMALIA_DESLOCAMENTO_SUSPEITO]["descricao"])
    k5.metric("🔁 Seq. Improdutivas", _fmt_int(cont_tipo.get(ANOMALIA_SEQ_IMPRODUTIVAS, 0)), help=METADADOS_ANOMALIAS_FTE[ANOMALIA_SEQ_IMPRODUTIVAS]["descricao"])

    st.caption(
        f"📊 Analisados **{_fmt_int(res_aud['total_registros_analisados'])}** registro(s) • "
        f"**{_fmt_int(res_aud['total_anomalias_escopo'])}** apontamento(s) em "
        f"**{_fmt_int(res_aud['agentes_com_anomalias'])}** agente(s)."
    )

    datas_sem_gps = res_aud.get("datas_sem_cobertura_gps") or []
    if datas_sem_gps:
        lista_txt = ", ".join(f"`{d['data']}` ({_fmt_pct(d['cobertura_gps_pct'])} GPS)" for d in datas_sem_gps)
        st.info(
            f"ℹ️ **Proteção contra falsos positivos (`Sem GPS`):** {lista_txt} "
            f"possui(em) cobertura GPS abaixo de {_fmt_pct(cobertura_gps_min)}."
        )

    c_f1, c_f2, c_f3, c_f4 = st.columns([2.1, 1.8, 0.9, 1.2])
    with c_f1:
        tipos_sel = st.multiselect(
            "Filtrar por Tipo de Anomalia",
            options=list(ORDEM_ANOMALIAS_FTE),
            format_func=lambda t: METADADOS_ANOMALIAS_FTE[t]["rotulo_completo"],
            placeholder="Todos os 5 tipos de anomalia",
            key="fte_aud_tipos_sel",
        )
    with c_f2:
        busca_texto = st.text_input(
            "Buscar por Visita, Agente ou Bairro",
            placeholder="Ex.: 3133202, THANISI, Olaria...",
            key="fte_aud_busca_texto",
        )
    with c_f3:
        tam_pagina = st.selectbox("Por página", options=[25, 50, 100], index=1, key="fte_aud_tam_pag")

    tipos_set = set(tipos_sel)
    termo = busca_texto.strip().casefold()
    anomalias_filtradas = [
        item
        for item in resultado["anomalias"]
        if (not tipos_set or item["tipo_anomalia"] in tipos_set)
        and (
            not termo
            or termo
            in f"{item['nr_visita']} {item['agente']} {item['equipe']} {item['municipio']} {item['bairro']} {item['detalhe']} {item['tipo_rotulo']}".casefold()
        )
    ]

    with c_f4:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        slug = _slug_arquivo(f"anomalias_fte_{di_str}_{df_str}")
        st.download_button(
            "⬇️ Exportar CSV",
            data=gerar_csv_anomalias_fte(anomalias_filtradas),
            file_name=f"{slug}.csv",
            mime="text/csv",
            width="stretch",
            disabled=len(anomalias_filtradas) == 0,
            key="fte_aud_dl_csv",
        )

    assinatura = f"{di_str}|{df_str}|{sorted(tipos_sel)}|{busca_texto.strip().casefold()}|{tam_pagina}"
    if st.session_state.get("fte_aud_assinatura_pag") != assinatura:
        st.session_state["fte_aud_assinatura_pag"] = assinatura
        st.session_state["fte_aud_pag_atual"] = 1

    pag = paginar_apontamentos(
        anomalias_filtradas,
        pagina=int(st.session_state.get("fte_aud_pag_atual", 1)),
        tamanho_pagina=int(tam_pagina),
    )
    st.session_state["fte_aud_pag_atual"] = pag["pagina"]

    if not anomalias_filtradas:
        st.success("✅ Nenhuma anomalia encontrada para os filtros selecionados.")
        return

    p_esq, p_mid, p_dir = st.columns([1.0, 2.6, 1.0])
    with p_esq:
        if st.button("⬅️ Página anterior", disabled=pag["pagina"] <= 1, width="stretch", key="fte_aud_btn_ant"):
            st.session_state["fte_aud_pag_atual"] = pag["pagina"] - 1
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
        if st.button("Próxima página ➡️", disabled=pag["pagina"] >= pag["total_paginas"], width="stretch", key="fte_aud_btn_prox"):
            st.session_state["fte_aud_pag_atual"] = pag["pagina"] + 1
            st.rerun()

    df_pag = pd.DataFrame(
        [
            {
                "Anomalia": item["tipo_badge"],
                "Sev.": item["severidade"],
                "Visita": item["nr_visita"],
                "Data": item["data"],
                "Horário": item["hora_str"] or "—",
                "Agente": item["agente"],
                "Equipe": item["equipe"],
                "Classificação": item["classificacao_rotulo"],
                "Bairro / Município": " - ".join(p for p in (item["bairro"], item["municipio"]) if p) or "—",
                "Detalhe do Desvio": item["detalhe"],
                "Google Maps": item["google_maps_url"] or None,
            }
            for item in pag["itens"]
        ]
    )
    st.dataframe(
        df_pag,
        hide_index=True,
        width="stretch",
        height=min(520, 44 + 35 * min(len(df_pag), 13)),
        column_config={
            "Sev.": st.column_config.TextColumn("Sev.", width="small"),
            "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir Maps"),
        },
    )

    # Drill-down direto para a Rota do Dia
    pares_rota: list[tuple[str, str, str]] = []
    vistos: set[tuple[str, str]] = set()
    for item in pag["itens"]:
        if item["agente"] and item["data_iso"]:
            chave = (item["agente"], item["data_iso"])
            if chave not in vistos:
                vistos.add(chave)
                pares_rota.append((item["agente"], item["data_iso"], item["data"]))

    if pares_rota:
        st.divider()
        st.markdown("#### 🧭 Drill-down Rápido para a Rota do Dia")
        d1, d2 = st.columns([3.4, 1.4])
        with d1:
            idx_par = st.selectbox(
                "Selecione um agente e dia apontado nesta página para auditar a rota no mapa",
                options=list(range(len(pares_rota))),
                format_func=lambda i: f"{pares_rota[i][0]} • Dia {pares_rota[i][2]}",
                key="fte_aud_drilldown_par",
            )
        with d2:
            st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
            if st.button("🗺️ Abrir Rota do Dia", type="primary", width="stretch", key="fte_aud_btn_rota"):
                ag_alvo, dt_iso_alvo, _ = pares_rota[idx_par]
                on_abrir_rota_mapa(ag_alvo, dt_iso_alvo)

    ranking = resultado.get("ranking_agentes") or []
    if ranking:
        with st.expander(f"📊 Ranking de Agentes com Mais Apontamentos ({len(ranking)} agente(s))", expanded=False):
            df_rk = pd.DataFrame(
                [
                    {
                        "Agente": r["agente"],
                        "Equipe": r["equipe"],
                        "Regional": r["regional"],
                        "Total": r["total_anomalias"],
                        "📡 Sem GPS": r[ANOMALIA_SEM_GPS],
                        "📍 Coord. Rep.": r[ANOMALIA_COORD_REPETIDA],
                        "⚡ Rajada": r[ANOMALIA_RAJADA_TEMPORAL],
                        "🚀 Desloc.": r[ANOMALIA_DESLOCAMENTO_SUSPEITO],
                        "🔁 Improd.": r[ANOMALIA_SEQ_IMPRODUTIVAS],
                        "Últ. Dia": r["ultimo_dia_anomalia"],
                    }
                    for r in ranking
                ]
            )
            st.dataframe(df_rk, hide_index=True, width="stretch")


# -----------------------------------------------------------------------------
# Seção 3: Apontamentos Paginados com Google Maps
# -----------------------------------------------------------------------------
def _renderizar_secao_apontamentos_fte(
    *,
    caminho_banco: Path,
    opcoes: dict[str, Any],
    arquivos_sel: list[str],
    regionais_sel: list[str],
    equipes_sel: list[str],
    on_abrir_rota_mapa: Callable[[str, str | None], None],
) -> None:
    drill_apont = st.session_state.pop("fte_aud_apont_drilldown", None)
    if isinstance(drill_apont, dict):
        ag_d = str(drill_apont.get("agente") or "").strip()
        dt_d = str(drill_apont.get("data_iso") or "").strip()
        st.session_state["fte_aud_apont_agentes"] = [ag_d] if ag_d in (opcoes.get("agentes") or []) else []
        st.session_state["fte_aud_apont_data"] = dt_d
        st.session_state["fte_aud_apont_pag"] = 1
        st.session_state["fte_aud_apont_banner"] = {"agente": ag_d, "data_iso": dt_d}

    banner = st.session_state.get("fte_aud_apont_banner")
    if isinstance(banner, dict) and banner.get("agente"):
        b1, b2, b3 = st.columns([3.0, 1.3, 1.3])
        with b1:
            st.info(
                f"🎯 Exibindo apontamentos de **{banner['agente']}** "
                f"(`{banner.get('data_iso') or 'todas as datas'}`)."
            )
        with b2:
            if st.button("🗺️ Abrir Rota no Mapa", type="primary", width="stretch", key="fte_aud_apont_btn_mapa"):
                on_abrir_rota_mapa(banner["agente"], banner.get("data_iso") or None)
        with b3:
            if st.button("↩️ Voltar ao Monitoramento", width="stretch", key="fte_aud_apont_btn_voltar"):
                st.session_state.pop("fte_aud_apont_banner", None)
                st.session_state["fte_aud_proxima_secao"] = SECAO_MONITORAMENTO
                st.rerun()

    datas_info = opcoes.get("datas") or []
    opcoes_data = [""] + [d["data_iso"] for d in datas_info]
    rotulos_data = {"": "Todas as datas"}
    for d in datas_info:
        rotulos_data[d["data_iso"]] = f"{d['rotulo']} ({_fmt_int(d['total'])} vis.)"

    if st.session_state.get("fte_aud_apont_data") not in opcoes_data:
        st.session_state["fte_aud_apont_data"] = ""

    c1, c2, c3, c4, c5 = st.columns([1.2, 1.6, 1.3, 1.3, 0.8])
    with c1:
        data_sel = st.selectbox(
            "Data",
            options=opcoes_data,
            format_func=lambda k: rotulos_data.get(k, k),
            key="fte_aud_apont_data",
        )
    with c2:
        agentes_sel = st.multiselect(
            "Agente",
            options=opcoes.get("agentes") or [],
            placeholder="Todos os agentes",
            key="fte_aud_apont_agentes",
        )
    with c3:
        cls_sel = st.multiselect(
            "Classificação",
            options=list(ORDEM_CATEGORIAS_FTE),
            format_func=lambda c: METADADOS_CATEGORIAS_FTE[c]["rotulo"],
            placeholder="Todas",
            key="fte_aud_apont_cls",
        )
    with c4:
        busca = st.text_input(
            "Buscar Visita / Bairro / Município",
            placeholder="Nr. visita, bairro...",
            key="fte_aud_apont_busca",
        )
    with c5:
        tam_pag = st.selectbox("Por pág.", options=[25, 50, 100], index=1, key="fte_aud_apont_tam")

    ass = f"{data_sel}|{sorted(agentes_sel)}|{sorted(cls_sel)}|{busca.strip().casefold()}|{tam_pag}"
    if st.session_state.get("fte_aud_apont_ass") != ass:
        st.session_state["fte_aud_apont_ass"] = ass
        st.session_state["fte_aud_apont_pag"] = 1

    res_ap = consultar_apontamentos_paginados_fte(
        caminho_banco,
        data_unica=data_sel or None,
        arquivos=arquivos_sel or None,
        regionais=regionais_sel or None,
        equipes=equipes_sel or None,
        agentes=agentes_sel or None,
        classificacoes=cls_sel or None,
        busca_texto=busca or None,
        pagina=int(st.session_state.get("fte_aud_apont_pag", 1)),
        tamanho_pagina=int(tam_pag),
    )

    pag = res_ap["paginacao"]
    todos = res_ap["todos_filtrados"]

    c_info, c_dl = st.columns([3.8, 1.2])
    with c_info:
        st.caption(
            f"📋 **{_fmt_int(pag['total_itens'])}** apontamento(s) no recorte "
            f"(100% LGPD-safe, com horário `HH:MM:SS` de `DATAHORAFIM` e link Google Maps)."
        )
    with c_dl:
        st.download_button(
            "⬇️ Exportar CSV",
            data=gerar_csv_apontamentos_fte(todos),
            file_name=_slug_arquivo(f"apontamentos_fte_{data_sel or 'geral'}") + ".csv",
            mime="text/csv",
            width="stretch",
            disabled=len(todos) == 0,
            key="fte_aud_apont_dl_csv",
        )

    if not todos:
        st.info("Nenhum apontamento encontrado para os filtros atuais.")
        return

    p1, p2, p3 = st.columns([1.0, 2.6, 1.0])
    with p1:
        if st.button("⬅️ Anterior", disabled=pag["pagina"] <= 1, width="stretch", key="fte_aud_apont_ant"):
            st.session_state["fte_aud_apont_pag"] = pag["pagina"] - 1
            st.rerun()
    with p2:
        st.markdown(
            f"<div style='text-align:center;padding-top:6px;font-size:14px;'>"
            f"Exibindo <b>{_fmt_int(pag['inicio_item'])}–{_fmt_int(pag['fim_item'])}</b> de "
            f"<b>{_fmt_int(pag['total_itens'])}</b> • Página <b>{pag['pagina']}</b> de <b>{pag['total_paginas']}</b></div>",
            unsafe_allow_html=True,
        )
    with p3:
        if st.button("Próxima ➡️", disabled=pag["pagina"] >= pag["total_paginas"], width="stretch", key="fte_aud_apont_prox"):
            st.session_state["fte_aud_apont_pag"] = pag["pagina"] + 1
            st.rerun()

    df_ap = pd.DataFrame(
        [
            {
                "Visita": a["nr_visita"],
                "Data": a["data"],
                "Horário (HH:MM:SS)": a["hora_str"] or "—",
                "Agente": a["agente"],
                "Equipe": a["equipe"],
                "Regional": a["regional"],
                "Classificação": a["classificacao_rotulo"],
                "Apontamento": a["tipo_apontamento"] or "—",
                "Fase": a["fase"] or "—",
                "Bairro / Município": " - ".join(p for p in (a["bairro"], a["municipio"]) if p) or "—",
                "Google Maps": a["google_maps_url"] or None,
            }
            for a in res_ap["itens_pagina"]
        ]
    )
    st.dataframe(
        df_ap,
        hide_index=True,
        width="stretch",
        height=min(520, 44 + 35 * min(len(df_ap), 13)),
        column_config={
            "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir Maps"),
        },
    )


# -----------------------------------------------------------------------------
# Ponto de Entrada da Visão `🛡️ Auditoria & Monitoramento` (FTE)
# -----------------------------------------------------------------------------
def renderizar_view_auditoria_monitoramento_fte(
    *,
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    config_fte: dict[str, Any],
    on_abrir_configuracoes: Callable[[], None],
    on_abrir_rota_mapa: Callable[[str, str | None], None],
) -> None:
    """Renderiza a visão `🛡️ Auditoria & Monitoramento` completa para FTE & Recadastro."""
    st.title("🛡️ Auditoria & Monitoramento — FTE & Recadastro")
    st.caption(
        "Monitoramento em Tempo Real via DATAHORAFIM (HH:MM:SS), Detectores de Anomalias em SQL (DuckDB • LGPD-Safe) "
        "e drill-down em 1 clique para a Rota do Dia no Mapa."
    )

    if caminho_banco is None or resumo is None or int(resumo.get("total_visitas", 0)) == 0:
        st.info(
            "Nenhuma visita FTE foi importada no banco local ainda. "
            "Abra **⚙️ Painel & Configurações** para importar os relatórios CSV/Excel."
        )
        if st.button("⚙️ Ir para Painel & Configurações", type="primary", key="fte_aud_btn_ir_config"):
            on_abrir_configuracoes()
        return

    mtime = _mtime_banco(caminho_banco)
    caminho_str = str(caminho_banco)
    opcoes = _carregar_opcoes_auditoria_fte_cached(caminho_str, mtime)

    # Filtros globais de escopo no topo: Regional, Equipe, Arquivo
    eq_por_reg: dict[str, list[str]] = opcoes.get("equipes_por_regional") or {}
    g1, g2, g3 = st.columns([1.2, 1.5, 1.3])
    with g1:
        regionais_sel = st.multiselect(
            "Regional",
            options=opcoes["regionais"],
            placeholder="Todas as regionais",
            key="fte_aud_global_regionais",
        )
    if regionais_sel:
        opcoes_eq = sorted({eq for reg in regionais_sel for eq in eq_por_reg.get(reg, [])})
    else:
        opcoes_eq = list(opcoes["equipes"])
    if "fte_aud_global_equipes" in st.session_state:
        eq_val = [e for e in st.session_state["fte_aud_global_equipes"] if e in opcoes_eq]
        if eq_val != st.session_state["fte_aud_global_equipes"]:
            st.session_state["fte_aud_global_equipes"] = eq_val

    with g2:
        equipes_sel = st.multiselect(
            "Equipe",
            options=opcoes_eq,
            placeholder="Todas as equipes",
            key="fte_aud_global_equipes",
        )
    with g3:
        nomes_arq = opcoes.get("nomes_arquivos") or []
        if len(nomes_arq) > 1:
            arquivos_sel = st.multiselect(
                "Arquivo de Carga",
                options=nomes_arq,
                placeholder="Todos os arquivos",
                key="fte_aud_global_arquivos",
            )
        else:
            arquivos_sel = []

    # Navegação programática entre seções (permite drill-down em 1 clique para Apontamentos)
    opcoes_secao = [SECAO_MONITORAMENTO, SECAO_ANOMALIAS, SECAO_APONTAMENTOS]
    proxima = st.session_state.pop("fte_aud_proxima_secao", None)
    if proxima in opcoes_secao:
        st.session_state["fte_aud_secao_radio"] = proxima
    if st.session_state.get("fte_aud_secao_radio") not in opcoes_secao:
        st.session_state["fte_aud_secao_radio"] = SECAO_MONITORAMENTO

    rotulos_secao = {
        SECAO_MONITORAMENTO: "⏱️ Monitoramento Tempo Real & Ritmo",
        SECAO_ANOMALIAS: "🔍 Auditoria de Anomalias (5 Detectores SQL)",
        SECAO_APONTAMENTOS: "📋 Apontamentos Paginados (Google Maps)",
    }
    secao_ativa = st.radio(
        "Seção",
        options=opcoes_secao,
        format_func=lambda s: rotulos_secao[s],
        horizontal=True,
        label_visibility="collapsed",
        key="fte_aud_secao_radio",
    )

    st.divider()
    if secao_ativa == SECAO_MONITORAMENTO:
        _renderizar_secao_monitoramento_fte(
            caminho_banco=caminho_banco,
            opcoes=opcoes,
            arquivos_sel=arquivos_sel,
            regionais_sel=regionais_sel,
            equipes_sel=equipes_sel,
            config_fte=config_fte,
            on_abrir_rota_mapa=on_abrir_rota_mapa,
        )
    elif secao_ativa == SECAO_ANOMALIAS:
        _renderizar_secao_anomalias_fte(
            caminho_str=caminho_str,
            mtime=mtime,
            opcoes=opcoes,
            arquivos_sel=arquivos_sel,
            regionais_sel=regionais_sel,
            equipes_sel=equipes_sel,
            on_abrir_rota_mapa=on_abrir_rota_mapa,
        )
    else:
        _renderizar_secao_apontamentos_fte(
            caminho_banco=caminho_banco,
            opcoes=opcoes,
            arquivos_sel=arquivos_sel,
            regionais_sel=regionais_sel,
            equipes_sel=equipes_sel,
            on_abrir_rota_mapa=on_abrir_rota_mapa,
        )

    st.caption(
        "🔒 **Privacidade (LGPD):** auditoria e monitoramento rodam 100% no DuckDB local — "
        "CPF/CNPJ, nomes/contatos de moradores, endereços, hidrômetros, `ligacao` e observações livres nunca são exibidos ou enviados à IA."
    )
