"""Visão geoespacial `🗺️ Mapa & Rota do Dia` para o contrato FTE & Recadastro (Fase 10 — LGPD-Safe).

Implementa:
- Mapa Leaflet interativo alimentado exclusivamente pelo DuckDB local (`producao_fte_recadastro.duckdb`)
  com modos **Canvas/Rápido (30k+)**, **Clusters** e **Pinos**, e camadas **Escuro**, **Google Ruas** e **Satélite**.
- Paleta oficial alinhada ao HTML FTE:
  Verde (`Vendas / Se Liga - Recadastro`), Laranja (`Ausente`), Vermelho (`Recusa`),
  Roxo (`Fraude`) e Azul (`Outros`).
- **Rota Cronológica do Dia (`1 → N`)** ordenada pelo carimbo exato (`HH:MM:SS`) de `DATAHORAFIM`
  com cálculo de distância Haversine e intervalos entre visitas.
- **Seleção em Laço (*Lasso*)** à mão livre com exportação imediata dos pontos circulados em
  **CSV** e **PDF Mobile (`120x215mm`) com link clicável do Google Maps** (100% LGPD-safe).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st

from banco_fte import (
    consultar_pontos_mapa_fte,
    obter_opcoes_filtros_mapa_fte,
)
from contratos import CONTRATO_FTE, mensagem_capacidade_ausente
from geo import (
    METADADOS_CATEGORIAS_FTE,
    ORDEM_CATEGORIAS_FTE,
    filtrar_pontos_no_poligono,
    formatar_intervalo_segundos,
    gerar_csv_selecao_laco_fte,
    gerar_pdf_mobile_laco_fte,
    obter_rotulo_categoria_fte,
)
from mapa_rota import _CAMADAS_BASE, _MODOS_RENDER, _mapa_leaflet_component

_CAT_FTE_PARA_INDICE: dict[str, int] = {
    cat: idx for idx, cat in enumerate(ORDEM_CATEGORIAS_FTE)
}

_CATS_FTE_JS: list[dict[str, str]] = [
    {
        "key": cat,
        "label": str(METADADOS_CATEGORIAS_FTE[cat]["rotulo_curto"]),
        "color": str(METADADOS_CATEGORIAS_FTE[cat]["cor"]),
    }
    for cat in ORDEM_CATEGORIAS_FTE
]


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
def _carregar_opcoes_mapa_fte_cached(
    caminho_banco_str: str,
    mtime: float,
) -> dict[str, Any]:
    _ = mtime
    return obter_opcoes_filtros_mapa_fte(Path(caminho_banco_str))


@st.cache_data(show_spinner=False, ttl=120)
def _consultar_pontos_mapa_fte_cached(
    caminho_banco_str: str,
    mtime: float,
    data_unica: str | None,
    arquivos: tuple[str, ...],
    regionais: tuple[str, ...],
    equipes: tuple[str, ...],
    agentes: tuple[str, ...],
    municipios: tuple[str, ...],
    bairros: tuple[str, ...],
    classificacoes: tuple[str, ...],
) -> dict[str, Any]:
    _ = mtime
    return consultar_pontos_mapa_fte(
        Path(caminho_banco_str),
        data_unica=data_unica,
        arquivos=list(arquivos) or None,
        regionais=list(regionais) or None,
        equipes=list(equipes) or None,
        agentes=list(agentes) or None,
        municipios=list(municipios) or None,
        bairros=list(bairros) or None,
        classificacoes=list(classificacoes) or None,
    )


def _compactar_pontos_fte_para_js(pontos: list[dict[str, Any]]) -> list[list[Any]]:
    """Converte pontos FTE em tuplas compactas para tráfego rápido no Leaflet."""
    compactos: list[list[Any]] = []
    for p in pontos:
        cls = str(p.get("classificacao") or "OUTROS").strip().upper()
        cat_idx = _CAT_FTE_PARA_INDICE.get(cls, 4)
        compactos.append(
            [
                int(p["idx"]),
                float(p["lat"]),
                float(p["lon"]),
                int(cat_idx),
                p.get("ordem_rota"),
                str(p.get("nr_visita") or ""),
                str(p.get("hora_str") or ""),
                str(p.get("agente") or ""),
                str(p.get("equipe") or ""),
                str(p.get("regional") or ""),
                str(p.get("tipo_apontamento") or ""),
                str(p.get("bairro") or ""),
                str(p.get("municipio") or ""),
                str(p.get("fase") or ""),
                str(p.get("sit_imovel") or ""),
                str(p.get("data") or ""),
                p.get("distancia_anterior_km"),
                p.get("intervalo_anterior_seg"),
            ]
        )
    return compactos


def _calcular_hash_recorte_fte(
    pontos_compactos: list[list[Any]],
    rota_ativa: bool,
) -> str:
    h = hashlib.sha1()
    h.update(f"fte|{len(pontos_compactos)}|{rota_ativa}".encode("utf-8"))
    if pontos_compactos:
        amostra = [
            pontos_compactos[0][:6],
            pontos_compactos[len(pontos_compactos) // 2][:6],
            pontos_compactos[-1][:6],
        ]
        h.update(json.dumps(amostra, sort_keys=True).encode("utf-8"))
    return h.hexdigest()[:16]


def _montar_tabela_pontos_fte_df(
    pontos: list[dict[str, Any]],
    incluir_rota: bool = False,
) -> pd.DataFrame:
    linhas: list[dict[str, Any]] = []
    for p in pontos:
        row: dict[str, Any] = {}
        if incluir_rota:
            row["#"] = p.get("ordem_rota")
        row.update(
            {
                "Nr. Visita": p.get("nr_visita") or "—",
                "Data": p.get("data") or "",
                "Horário (HH:MM:SS)": p.get("hora_str") or "—",
                "Agente": p.get("agente") or "",
                "Equipe": p.get("equipe") or "",
                "Regional": p.get("regional") or "",
                "Classificação": p.get("categoria_rotulo") or obter_rotulo_categoria_fte(str(p.get("classificacao") or "")),
                "Apontamento": p.get("tipo_apontamento") or "",
                "Fase": p.get("fase") or "",
                "Sit. Imóvel": p.get("sit_imovel") or "",
                "Bairro": p.get("bairro") or "",
                "Município": p.get("municipio") or "",
            }
        )
        if incluir_rota:
            row["Dist. Ant. (km)"] = p.get("distancia_anterior_km", 0.0)
            row["Intervalo"] = formatar_intervalo_segundos(p.get("intervalo_anterior_seg"))
        row["Google Maps"] = p.get("google_maps_url") or ""
        linhas.append(row)
    return pd.DataFrame(linhas)


def _renderizar_painel_rota_dia_fte(
    rota_dia: dict[str, Any],
    *,
    agente_nome: str,
    data_label: str,
) -> None:
    cont_cat = rota_dia.get("contagem_categorias") or {}
    vendas = int(cont_cat.get("VENDAS", 0))
    conv_pct = float(rota_dia.get("taxa_conversao_pct", 0.0))

    st.markdown(
        f"""
        <div style="
            padding:12px 16px;
            border-radius:10px;
            background:linear-gradient(90deg, rgba(6,78,59,0.28), rgba(15,23,42,0.14));
            border:1px solid rgba(16,185,129,0.50);
            margin-bottom:10px;
        ">
          <div style="font-weight:700;font-size:15px;">
            🧭 Rota Cronológica do Dia Ativa (DATAHORAFIM) — {agente_nome} ({data_label})
          </div>
          <div style="font-size:13px;opacity:0.92;margin-top:3px;">
            <b>{rota_dia['total_paradas']}</b> visita(s) numeradas (<b>1 → {rota_dia['total_paradas']}</b>) •
            Janela: <b>{rota_dia['hora_inicio'] or 'N/D'} → {rota_dia['hora_fim'] or 'N/D'}</b> •
            Distância total estimada (Haversine): <b>{str(rota_dia['distancia_total_km']).replace('.', ',')} km</b> •
            Vendas: <b>{vendas}</b> (Conv.: <b>{_fmt_pct(conv_pct)}</b>)
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    pontos_rota = rota_dia["pontos"]
    slug_rota = _slug_arquivo(f"rota_fte_{agente_nome}_{data_label}")
    c_exp1, c_exp2, _ = st.columns([1.2, 1.5, 2.3])
    with c_exp1:
        st.download_button(
            "⬇️ Exportar Rota (CSV)",
            data=gerar_csv_selecao_laco_fte(pontos_rota),
            file_name=f"{slug_rota}.csv",
            mime="text/csv",
            width="stretch",
            key=f"fte_mapa_dl_rota_csv_{slug_rota}",
        )
    with c_exp2:
        st.download_button(
            "📱 Exportar Rota (PDF Mobile + Maps)",
            data=gerar_pdf_mobile_laco_fte(
                pontos_rota,
                contexto={
                    "periodo": f"Dia {data_label}",
                    "titulo": f"ROTA DO DIA - {agente_nome}",
                },
            ),
            file_name=f"{slug_rota}_mobile.pdf",
            mime="application/pdf",
            width="stretch",
            key=f"fte_mapa_dl_rota_pdf_{slug_rota}",
        )

    with st.expander(
        f"📋 Sequência Cronológica da Rota (1 → {rota_dia['total_paradas']} visitas)",
        expanded=False,
    ):
        df_rota = _montar_tabela_pontos_fte_df(pontos_rota, incluir_rota=True)
        st.dataframe(
            df_rota,
            hide_index=True,
            width="stretch",
            column_config={
                "#": st.column_config.NumberColumn("#", format="%d", width="small"),
                "Dist. Ant. (km)": st.column_config.NumberColumn("Dist. Ant. (km)", format="%.2f km"),
                "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir"),
            },
        )


def _renderizar_painel_selecao_laco_fte(
    pontos_selecionados: list[dict[str, Any]],
    *,
    periodo_label: str,
    on_limpar_laco: Callable[[], None],
) -> None:
    qtd = len(pontos_selecionados)
    qtd_vendas = sum(1 for p in pontos_selecionados if p.get("classificacao") == "VENDAS")
    qtd_aus = sum(1 for p in pontos_selecionados if p.get("classificacao") == "AUSENTE")
    qtd_rec = sum(1 for p in pontos_selecionados if p.get("classificacao") == "RECUSA")
    qtd_fra = sum(1 for p in pontos_selecionados if p.get("classificacao") == "FRAUDE")
    qtd_out = sum(1 for p in pontos_selecionados if p.get("classificacao") == "OUTROS")
    conv_laco = round((qtd_vendas / qtd) * 100.0, 1) if qtd > 0 else 0.0
    muns_sel = sorted({p["municipio"] for p in pontos_selecionados if p.get("municipio")})
    agentes_sel = sorted({p["agente"] for p in pontos_selecionados if p.get("agente")})

    st.divider()
    st.subheader(f"🎯 Seleção em Laço (FTE) — {_fmt_int(qtd)} visita(s) circulada(s)")

    if qtd == 0:
        st.info(
            "A área desenhada no laço não englobou nenhum ponto. "
            "Clique em **✏️ Selecionar em Laço** no mapa para desenhar uma nova área."
        )
        if st.button("🧹 Limpar Laço", key="fte_mapa_btn_limpar_laco_vazio"):
            on_limpar_laco()
            st.rerun()
        return

    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Total no Laço", _fmt_int(qtd))
    m2.metric("🟢 Vendas", _fmt_int(qtd_vendas), delta=f"{_fmt_pct(conv_laco)} conv.", delta_color="off")
    m3.metric("🟠 Ausente", _fmt_int(qtd_aus))
    m4.metric("🔴 Recusa", _fmt_int(qtd_rec))
    m5.metric("🟣 Fraude", _fmt_int(qtd_fra))
    m6.metric("🔵 Outros", _fmt_int(qtd_out))

    muns_txt = ", ".join(muns_sel[:6]) + (f" (+{len(muns_sel) - 6})" if len(muns_sel) > 6 else "")
    st.caption(
        f"**Agentes na área:** {len(agentes_sel)} • "
        f"**Municípios ({len(muns_sel)}):** {muns_txt or 'Não informado'} • "
        "Exportações 100% LGPD-safe (sem CPF, nome de morador, endereço, ligação ou hidrômetro)."
    )

    slug_laco = _slug_arquivo(f"laco_fte_{periodo_label}_{qtd}_visitas")
    csv_bytes = gerar_csv_selecao_laco_fte(pontos_selecionados)
    pdf_bytes = gerar_pdf_mobile_laco_fte(
        pontos_selecionados,
        contexto={
            "periodo": periodo_label,
            "titulo": f"SELECAO EM LACO FTE ({qtd} VISITAS)",
        },
    )

    b1, b2, b3, _ = st.columns([1.3, 1.6, 1.0, 1.1])
    with b1:
        st.download_button(
            "⬇️ Exportar Laço (CSV)",
            data=csv_bytes,
            file_name=f"{slug_laco}.csv",
            mime="text/csv",
            type="primary",
            width="stretch",
            key=f"fte_mapa_dl_laco_csv_{slug_laco}",
        )
    with b2:
        st.download_button(
            "📱 Exportar Laço (PDF Mobile + Maps)",
            data=pdf_bytes,
            file_name=f"{slug_laco}_mobile.pdf",
            mime="application/pdf",
            width="stretch",
            key=f"fte_mapa_dl_laco_pdf_{slug_laco}",
        )
    with b3:
        if st.button("🧹 Limpar Laço", width="stretch", key="fte_mapa_btn_limpar_laco_ativo"):
            on_limpar_laco()
            st.rerun()

    df_sel = _montar_tabela_pontos_fte_df(pontos_selecionados, incluir_rota=False)
    st.dataframe(
        df_sel,
        hide_index=True,
        width="stretch",
        height=min(420, 42 + 35 * min(len(df_sel), 10)),
        column_config={
            "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir"),
        },
    )


def renderizar_view_mapa_rota_fte(
    *,
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    on_abrir_configuracoes: Callable[[], None],
    on_voltar_auditoria: Callable[[], None] | None = None,
) -> None:
    """Renderiza a visão `🗺️ Mapa & Rota do Dia` completa para FTE & Recadastro."""
    st.title("🗺️ Mapa & Rota do Dia — FTE & Recadastro")
    st.caption(
        "Inteligência geoespacial local (DuckDB + Leaflet • LGPD-Safe) • "
        "Cores oficiais FTE, Rota Cronológica 1 → N via DATAHORAFIM (HH:MM:SS) e Seleção em Laço com Google Maps."
    )

    if caminho_banco is None or resumo is None or int(resumo.get("total_visitas", 0)) == 0:
        st.info(
            "Nenhuma visita FTE foi importada no banco local ainda. "
            "Abra **⚙️ Painel & Configurações** para importar os relatórios CSV/Excel."
        )
        if st.button("⚙️ Ir para Painel & Configurações", type="primary", key="fte_mapa_btn_ir_config"):
            on_abrir_configuracoes()
        return

    mtime = _mtime_banco(caminho_banco)
    caminho_str = str(caminho_banco)
    opcoes = _carregar_opcoes_mapa_fte_cached(caminho_str, mtime)

    # Aplica drill-down pendente vindo da Auditoria & Monitoramento ANTES de instanciar widgets
    drilldown_pendente = st.session_state.pop("fte_mapa_drilldown_pendente", None)
    if isinstance(drilldown_pendente, dict):
        ag_alvo = str(drilldown_pendente.get("agente") or "").strip()
        dt_alvo = str(drilldown_pendente.get("data_iso") or "").strip()
        st.session_state["fte_mapa_regionais_sel"] = []
        st.session_state["fte_mapa_equipes_sel"] = []
        st.session_state["fte_mapa_municipios_sel"] = []
        st.session_state["fte_mapa_bairros_sel"] = []
        st.session_state["fte_mapa_classificacoes_sel"] = []
        st.session_state["fte_mapa_arquivos_sel"] = []
        st.session_state["fte_mapa_agentes_sel"] = [ag_alvo] if ag_alvo in opcoes["agentes"] else []
        st.session_state["fte_mapa_data_sel"] = dt_alvo
        st.session_state["fte_mapa_drilldown_banner"] = {
            "agente": ag_alvo,
            "data_iso": dt_alvo,
            "origem": str(drilldown_pendente.get("origem") or "Auditoria & Monitoramento"),
        }

    drilldown_ativo = st.session_state.get("fte_mapa_drilldown_banner")
    if isinstance(drilldown_ativo, dict) and drilldown_ativo.get("agente"):
        b_col1, b_col2 = st.columns([4.2, 1.3])
        with b_col1:
            dt_txt = drilldown_ativo.get("data_iso") or "todos os dias"
            st.info(
                f"🎯 **Drill-down vindo de {drilldown_ativo['origem']}:** "
                f"exibindo rota de **{drilldown_ativo['agente']}** (`{dt_txt}`)."
            )
        with b_col2:
            if on_voltar_auditoria is not None:
                if st.button("↩️ Voltar à Auditoria", width="stretch", key="fte_mapa_btn_voltar_aud"):
                    st.session_state.pop("fte_mapa_drilldown_banner", None)
                    on_voltar_auditoria()

    if "fte_mapa_clear_lasso_token" not in st.session_state:
        st.session_state["fte_mapa_clear_lasso_token"] = 0

    # Linha 1 de filtros: Regional, Equipe (dinâmica por regional), Agentes, Arquivo
    eq_por_reg: dict[str, list[str]] = opcoes.get("equipes_por_regional") or {}
    f1, f2, f3, f4 = st.columns([1.1, 1.2, 1.8, 1.1])
    with f1:
        regionais_sel = st.multiselect(
            "Regional",
            options=opcoes["regionais"],
            placeholder="Todas as regionais",
            key="fte_mapa_regionais_sel",
        )

    if regionais_sel:
        opcoes_equipes = sorted({eq for reg in regionais_sel for eq in eq_por_reg.get(reg, [])})
    else:
        opcoes_equipes = list(opcoes["equipes"])
    if "fte_mapa_equipes_sel" in st.session_state:
        eq_validas = [e for e in st.session_state["fte_mapa_equipes_sel"] if e in opcoes_equipes]
        if eq_validas != st.session_state["fte_mapa_equipes_sel"]:
            st.session_state["fte_mapa_equipes_sel"] = eq_validas

    with f2:
        equipes_sel = st.multiselect(
            "Equipe",
            options=opcoes_equipes,
            placeholder="Todas as equipes",
            key="fte_mapa_equipes_sel",
        )

    if "fte_mapa_agentes_sel" in st.session_state:
        ag_validos = [a for a in st.session_state["fte_mapa_agentes_sel"] if a in opcoes["agentes"]]
        if ag_validos != st.session_state["fte_mapa_agentes_sel"]:
            st.session_state["fte_mapa_agentes_sel"] = ag_validos

    with f3:
        agentes_sel = st.multiselect(
            "Agentes (selecione 1 + 1 dia p/ Rota)",
            options=opcoes["agentes"],
            placeholder="Todos os agentes",
            key="fte_mapa_agentes_sel",
        )
    with f4:
        nomes_arq = opcoes.get("nomes_arquivos") or []
        if len(nomes_arq) > 1:
            arquivos_sel = st.multiselect(
                "Arquivo de Carga",
                options=nomes_arq,
                placeholder="Todos os arquivos",
                key="fte_mapa_arquivos_sel",
            )
        else:
            arquivos_sel = []

    # Linha 2 de filtros: Data (Rota Cronológica), Município, Bairro, Classificação
    datas_info: list[dict[str, Any]] = opcoes["datas"]
    mapa_data_rotulo: dict[str, str] = {"": "Todos os dias"}
    for d in datas_info:
        mapa_data_rotulo[d["data_iso"]] = f"{d['rotulo']} ({_fmt_int(d['com_coord'])} GPS)"
    opcoes_datas_iso = [""] + [d["data_iso"] for d in datas_info]

    # Se exatamente 1 agente estiver selecionado, refina os dias em que ele atuou
    if len(agentes_sel) == 1:
        previa_ag = _consultar_pontos_mapa_fte_cached(
            caminho_str,
            mtime,
            None,
            tuple(arquivos_sel),
            tuple(regionais_sel),
            tuple(equipes_sel),
            tuple(agentes_sel),
            (),
            (),
            (),
        )
        datas_ag = previa_ag.get("datas_no_recorte") or []
        if datas_ag:
            cont_por_dia: dict[str, int] = {}
            for pt_ag in previa_ag["pontos"]:
                d_iso = pt_ag.get("data_iso") or ""
                if d_iso:
                    cont_por_dia[d_iso] = cont_por_dia.get(d_iso, 0) + 1
            opcoes_datas_iso = [""] + datas_ag
            mapa_data_rotulo = {"": f"Todos os dias ({len(datas_ag)} dia(s) ativo(s))"}
            for d_iso in datas_ag:
                rot_base = next((d["rotulo"] for d in datas_info if d["data_iso"] == d_iso), d_iso)
                mapa_data_rotulo[d_iso] = f"{rot_base} ({cont_por_dia.get(d_iso, 0)} vis.)"

    if st.session_state.get("fte_mapa_data_sel") not in opcoes_datas_iso:
        st.session_state["fte_mapa_data_sel"] = ""

    g1, g2, g3, g4 = st.columns([1.4, 1.2, 1.2, 1.4])
    with g1:
        data_iso_sel = st.selectbox(
            "Data (Rota Cronológica do Dia)",
            options=opcoes_datas_iso,
            format_func=lambda k: mapa_data_rotulo.get(k, k),
            key="fte_mapa_data_sel",
        )
    with g2:
        municipios_sel = st.multiselect(
            "Município",
            options=opcoes["municipios"],
            placeholder="Todos os municípios",
            key="fte_mapa_municipios_sel",
        )
    with g3:
        bairros_sel = st.multiselect(
            "Bairro",
            options=opcoes["bairros"],
            placeholder="Todos os bairros",
            key="fte_mapa_bairros_sel",
        )
    with g4:
        classificacoes_sel = st.multiselect(
            "Classificação (5 categorias FTE)",
            options=list(ORDEM_CATEGORIAS_FTE),
            format_func=lambda c: METADADOS_CATEGORIAS_FTE[c]["rotulo"],
            placeholder="Todas as classificações",
            key="fte_mapa_classificacoes_sel",
        )

    # Controles visuais do mapa
    h1, h2, h3 = st.columns([1.2, 1.2, 2.6])
    with h1:
        modo_render = st.selectbox(
            "Modo de Renderização",
            options=list(_MODOS_RENDER.keys()),
            format_func=lambda k: _MODOS_RENDER[k],
            key="fte_mapa_modo_render",
        )
    with h2:
        camada_base = st.selectbox(
            "Camada do Mapa",
            options=list(_CAMADAS_BASE.keys()),
            format_func=lambda k: _CAMADAS_BASE[k],
            key="fte_mapa_camada_base",
        )
    with h3:
        st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
        aviso_sla = mensagem_capacidade_ausente(CONTRATO_FTE, "tem_sla")
        if aviso_sla:
            st.caption(f"ℹ️ {aviso_sla}")

    with st.spinner("Carregando pontos geoespaciais FTE no DuckDB local..."):
        resultado = _consultar_pontos_mapa_fte_cached(
            caminho_str,
            mtime,
            data_iso_sel or None,
            tuple(arquivos_sel),
            tuple(regionais_sel),
            tuple(equipes_sel),
            tuple(agentes_sel),
            tuple(municipios_sel),
            tuple(bairros_sel),
            tuple(classificacoes_sel),
        )

    resumo_geo = resultado["resumo"]
    pontos = resultado["pontos"]
    rota_dia = resultado["rota_dia"]
    cont_cat = resumo_geo["contagem_categorias"]

    # 6 KPIs executivos FTE
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric(
        "📍 Pontos no Mapa",
        _fmt_int(resumo_geo["total_pontos_exibidos"]),
        delta=f"{_fmt_pct(resumo_geo['cobertura_gps_pct'])} GPS válido",
        delta_color="off",
        help=(
            f"Visitas no recorte: {_fmt_int(resumo_geo['total_registros_recorte'])} | "
            f"Com GPS válido em Sergipe: {_fmt_int(resumo_geo['total_com_gps_valido'])} | "
            f"Sem GPS: {_fmt_int(resumo_geo['total_sem_gps'])} | "
            f"Fora de Sergipe: {_fmt_int(resumo_geo['total_fora_sergipe'])}"
        ),
    )
    k2.metric(
        "🟢 Vendas",
        _fmt_int(cont_cat.get("VENDAS", 0)),
        delta=f"{_fmt_pct(resumo_geo['taxa_conversao_pct'])} conv.",
        delta_color="off",
    )
    k3.metric("🟠 Ausente", _fmt_int(cont_cat.get("AUSENTE", 0)))
    k4.metric("🔴 Recusa", _fmt_int(cont_cat.get("RECUSA", 0)))
    k5.metric("🟣 Fraude", _fmt_int(cont_cat.get("FRAUDE", 0)))
    k6.metric("🔵 Outros", _fmt_int(cont_cat.get("OUTROS", 0)))

    if resumo_geo["total_fora_sergipe"] > 0:
        st.caption(
            f"🛡️ Filtro geográfico de Sergipe: **{_fmt_int(resumo_geo['total_fora_sergipe'])}** registro(s) "
            f"fora da caixa estadual foram descartados automaticamente "
            f"({_fmt_int(resumo_geo['total_sem_gps'])} sem GPS)."
        )

    if rota_dia and rota_dia.get("ativa"):
        ag_rota = (
            resultado["agentes_no_recorte"][0]
            if resultado["agentes_no_recorte"]
            else (agentes_sel[0] if agentes_sel else "Agente")
        )
        dt_rota_br = pontos[0]["data"] if pontos else (data_iso_sel or "")
        _renderizar_painel_rota_dia_fte(
            rota_dia,
            agente_nome=ag_rota,
            data_label=dt_rota_br,
        )
    elif len(agentes_sel) == 1 and not data_iso_sel and len(resultado["datas_no_recorte"]) > 1:
        st.info(
            f"💡 **Rota Cronológica do Dia:** agente **{agentes_sel[0]}** selecionado! "
            "Escolha uma data específica no filtro **Data (Rota Cronológica do Dia)** para traçar "
            "a linha tracejada numerada `1 → 2 → 3...` via `DATAHORAFIM`."
        )
    elif data_iso_sel and len(resultado["agentes_no_recorte"]) > 1:
        st.info(
            "💡 **Rota Cronológica do Dia:** dia selecionado! "
            "Escolha **1 agente** no filtro **Agentes** para visualizar a rota cronológica numerada `1 → 2 → 3...`."
        )

    if not pontos:
        st.warning("Nenhum ponto com coordenada GPS válida em Sergipe foi encontrado para os filtros atuais.")
        return

    pontos_compactos = _compactar_pontos_fte_para_js(pontos)
    rota_ativa = bool(rota_dia and rota_dia.get("ativa"))
    rota_coords = rota_dia["coordenadas_linha"] if rota_ativa else []
    data_hash = _calcular_hash_recorte_fte(pontos_compactos, rota_ativa)

    evento_mapa = _mapa_leaflet_component(
        points_compact=pontos_compactos,
        render_mode=modo_render,
        base_layer=camada_base,
        route_active=rota_ativa,
        route_coords=rota_coords,
        data_hash=data_hash,
        clear_lasso_token=int(st.session_state["fte_mapa_clear_lasso_token"]),
        categories=_CATS_FTE_JS,
        popup_mode="fte",
        height=620,
        key="mapa_leaflet_fte_principal",
    )

    periodo_label = mapa_data_rotulo.get(data_iso_sel, "Todos os dias")
    if isinstance(evento_mapa, dict) and evento_mapa.get("data_hash") == data_hash:
        acao = evento_mapa.get("action")
        if acao == "lasso":
            indices_sel = set(evento_mapa.get("indices") or [])
            if indices_sel:
                pontos_por_idx = {int(p["idx"]): p for p in pontos}
                pontos_sel = [
                    pontos_por_idx[int(i)]
                    for i in evento_mapa["indices"]
                    if int(i) in pontos_por_idx
                ]
            elif evento_mapa.get("polygon"):
                pontos_sel = filtrar_pontos_no_poligono(pontos, evento_mapa["polygon"])
            else:
                pontos_sel = []

            def _limpar_laco_fte() -> None:
                st.session_state["fte_mapa_clear_lasso_token"] = (
                    int(st.session_state.get("fte_mapa_clear_lasso_token", 0)) + 1
                )

            _renderizar_painel_selecao_laco_fte(
                pontos_sel,
                periodo_label=periodo_label,
                on_limpar_laco=_limpar_laco_fte,
            )
    else:
        st.caption(
            "✏️ **Seleção em Laço (Lasso):** clique em **Selecionar em Laço** no canto superior esquerdo do mapa "
            "e circule à mão livre qualquer área crítica para exportar os pontos circulados em **CSV** ou **PDF Mobile com Google Maps**."
        )

    st.caption(
        "🔒 **Privacidade (LGPD):** coordenadas e visitas lidas diretamente do DuckDB local — "
        "nunca trafegam para a API da IA e nenhum dado pessoal de morador é exibido ou exportado."
    )
