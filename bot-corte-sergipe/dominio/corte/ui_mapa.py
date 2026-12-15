"""Visão geoespacial `🗺️ Mapa & Rota do Dia` no Streamlit (Fase 5 — LGPD-Safe).

Implementa:
- Mapa Leaflet interativo alimentado diretamente pelo DuckDB local (sem enviar coordenadas
  ou dados pessoais à API da IA), com modos **Canvas/Rápido (30k+)**, **Clusters** e **Pinos**,
  e camadas **Escuro**, **Google Ruas** e **Satélite**.
- Normalização automática de coordenadas de Sergipe com transparência de cobertura GPS
  (pontos válidos, sem GPS e descartados fora da caixa geográfica de Sergipe).
- Classificação operacional por cor: `Suspensão Concluída`, `Religação Concluída`,
  `Não Concluído / Improdutiva` e `Fora do SLA`.
- **Rota Cronológica do Dia** (`1 -> 2 -> 3...` via `inicio_fim`) ao selecionar 1 equipe e 1 dia,
  com linha tracejada, marcadores numerados, distância estimada e tabela passo a passo.
- **Seleção em Laço (Lasso)** à mão livre com exportação imediata dos pontos circulados em
  **CSV** ou **PDF A4 Paisagem (297x210mm) com link clicável do Google Maps** (100% LGPD-safe).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from dominio.corte.banco import (
    consultar_pontos_mapa_banco,
    obter_opcoes_filtros_mapa_banco,
)
from core.config import RAIZ_PROJETO
from core.contratos import CONTRATO_CADASTRO, CONTRATO_CORTE
from core.geo import (
    CATEGORIA_CAD_COMERCIAL,
    CATEGORIA_CAD_FORA_SLA,
    CATEGORIA_CAD_IMPRODUTIVA,
    CATEGORIA_CAD_OUTROS,
    CATEGORIA_CAD_VERIFICACAO,
    CATEGORIA_CAD_VIABILIDADE,
    CATEGORIA_CAD_VISTORIA,
    CATEGORIA_FORA_SLA,
    CATEGORIA_IMPRODUTIVA,
    CATEGORIA_OUTROS,
    CATEGORIA_RELIGACAO,
    CATEGORIA_SUSPENSAO,
    METADADOS_CATEGORIAS,
    METADADOS_CATEGORIAS_CADASTRO,
    ORDEM_CATEGORIAS,
    ORDEM_CATEGORIAS_CADASTRO,
    filtrar_pontos_no_poligono,
    gerar_csv_selecao_laco,
    gerar_pdf_a4_paisagem_laco,
    obter_rotulo_categoria,
)
_DIR_COMPONENTE_MAPA = RAIZ_PROJETO / "componentes" / "mapa_leaflet"
_mapa_leaflet_component = components.declare_component(
    "mapa_leaflet_corte",
    path=str(_DIR_COMPONENTE_MAPA),
)

_MODOS_RENDER: dict[str, str] = {
    "canvas": "⚡ Modo Rápido",
    "clusters": "🫧 Agrupado (Clusters)",
    "pins": "📍 Pinos",
}

_CAMADAS_BASE: dict[str, str] = {
    "escuro": "🌑 Escuro",
    "google_ruas": "🗺️ Google Ruas",
    "satelite": "🛰️ Satélite",
}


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
def _carregar_opcoes_filtros_mapa_cached(
    caminho_banco_str: str,
    mtime: float,
    ciclo: str | None,
) -> dict[str, Any]:
    _ = mtime
    return obter_opcoes_filtros_mapa_banco(Path(caminho_banco_str), ciclo=ciclo)


@st.cache_data(show_spinner=False, ttl=120)
def _consultar_pontos_mapa_cached(
    caminho_banco_str: str,
    mtime: float,
    ciclo: str | None,
    data_unica: str | None,
    regionais: tuple[str, ...],
    veiculos: tuple[str, ...],
    equipes: tuple[str, ...],
    cidades: tuple[str, ...],
    bairros: tuple[str, ...],
    tipos_atividade: tuple[str, ...],
    categorias: tuple[str, ...],
    destacar_fora_sla: bool,
    mapa_veiculos_json: str,
    modo_categorias: str = "corte",
) -> dict[str, Any]:
    _ = mtime
    mapa_veiculos = json.loads(mapa_veiculos_json) if mapa_veiculos_json else {}
    return consultar_pontos_mapa_banco(
        Path(caminho_banco_str),
        ciclo=ciclo,
        data_unica=data_unica,
        regionais=list(regionais) or None,
        veiculos=list(veiculos) or None,
        equipes=list(equipes) or None,
        cidades=list(cidades) or None,
        bairros=list(bairros) or None,
        tipos_atividade=list(tipos_atividade) or None,
        categorias=list(categorias) or None,
        destacar_fora_sla=destacar_fora_sla,
        mapa_veiculos=mapa_veiculos,
        modo_categorias=modo_categorias,
    )


def _compactar_pontos_para_js(
    pontos: list[dict[str, Any]],
    ordem_categorias: tuple[str, ...] = ORDEM_CATEGORIAS,
) -> list[list[Any]]:
    """Converte lista de pontos em tuplas compactas para tráfego instantâneo (30k+ pontos)."""
    cat_para_indice = {cat: idx for idx, cat in enumerate(ordem_categorias)}
    fallback_idx = len(ordem_categorias) - 1
    compactos: list[list[Any]] = []
    for p in pontos:
        sla_val = p.get("dentro_do_sla")
        sla_code = 1 if sla_val is True else (0 if sla_val is False else -1)
        compactos.append(
            [
                int(p["idx"]),
                float(p["lat"]),
                float(p["lon"]),
                int(cat_para_indice.get(str(p.get("categoria") or ""), fallback_idx)),
                p.get("ordem_rota"),
                str(p.get("ordem_servico") or ""),
                str(p.get("inicio_fim") or ""),
                str(p.get("equipe") or ""),
                str(p.get("tipo_atividade") or ""),
                str(p.get("status_atividade") or ""),
                sla_code,
                str(p.get("bairro") or ""),
                str(p.get("cidade") or ""),
                str(p.get("motivo_nao_execucao") or ""),
                str(p.get("tipo_veiculo") or ""),
                str(p.get("data") or ""),
                p.get("distancia_anterior_km"),
            ]
        )
    return compactos


def _calcular_hash_recorte(
    pontos_compactos: list[list[Any]],
    rota_ativa: bool,
    destacar_fora_sla: bool,
) -> str:
    h = hashlib.sha1()
    h.update(f"{len(pontos_compactos)}|{rota_ativa}|{destacar_fora_sla}".encode("utf-8"))
    if pontos_compactos:
        amostra = [
            pontos_compactos[0][:5],
            pontos_compactos[len(pontos_compactos) // 2][:5],
            pontos_compactos[-1][:5],
        ]
        h.update(json.dumps(amostra, sort_keys=True).encode("utf-8"))
    return h.hexdigest()[:16]


def _montar_tabela_pontos_df(pontos: list[dict[str, Any]], incluir_rota: bool = False) -> pd.DataFrame:
    linhas: list[dict[str, Any]] = []
    for p in pontos:
        sla_txt = (
            "Dentro do SLA"
            if p.get("dentro_do_sla") is True
            else ("Fora do SLA" if p.get("dentro_do_sla") is False else "Sem SLA")
        )
        row: dict[str, Any] = {}
        if incluir_rota:
            row["#"] = p.get("ordem_rota")
        row.update(
            {
                "OS": p.get("ordem_servico") or "—",
                "Data": p.get("data") or "",
                "Horário": p.get("inicio_fim") or "—",
                "Equipe": p.get("equipe") or "",
                "Veículo": p.get("tipo_veiculo") or "",
                "Atividade": p.get("tipo_atividade") or "",
                "Status": p.get("status_atividade") or "",
                "Classificação": p.get("categoria_rotulo") or obter_rotulo_categoria(str(p.get("categoria") or "")),
                "SLA": sla_txt,
                "Bairro": p.get("bairro") or "",
                "Cidade": p.get("cidade") or "",
                "Motivo": p.get("motivo_nao_execucao") or "",
            }
        )
        if incluir_rota:
            row["Dist. Ant. (km)"] = p.get("distancia_anterior_km", 0.0)
            row["Intervalo (min)"] = p.get("intervalo_anterior_min")
        row["Google Maps"] = p.get("google_maps_url") or ""
        linhas.append(row)
    return pd.DataFrame(linhas)


def _renderizar_painel_rota_dia(
    rota_dia: dict[str, Any],
    *,
    ciclo_label: str,
    equipe_nome: str,
    data_label: str,
    modo_categorias: str = "corte",
) -> None:
    st.markdown(
        f"""
        <div style="
            padding:12px 16px;
            border-radius:10px;
            background:linear-gradient(90deg, rgba(14,116,144,0.22), rgba(15,23,42,0.12));
            border:1px solid rgba(56,189,248,0.45);
            margin-bottom:10px;
        ">
          <div style="font-weight:700;font-size:15px;">
            🧭 Rota Cronológica do Dia Ativa — {equipe_nome} ({data_label})
          </div>
          <div style="font-size:13px;opacity:0.9;margin-top:3px;">
            <b>{rota_dia['total_paradas']}</b> parada(s) numeradas (<b>1 → {rota_dia['total_paradas']}</b>) •
            Janela: <b>{rota_dia['hora_inicio'] or 'N/D'} → {rota_dia['hora_fim'] or 'N/D'}</b> •
            Distância total estimada (linha reta): <b>{str(rota_dia['distancia_total_km']).replace('.', ',')} km</b> •
            Concluídas: <b>{rota_dia['concluidas']}</b> | Improdutivas: <b>{rota_dia['improdutivas']}</b>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    pontos_rota = rota_dia["pontos"]
    slug_rota = _slug_arquivo(f"rota_{equipe_nome}_{data_label}")
    c_exp1, c_exp2, _ = st.columns([1.2, 1.4, 2.4])
    with c_exp1:
        st.download_button(
            "⬇️ Exportar Rota (CSV)",
            data=gerar_csv_selecao_laco(pontos_rota),
            file_name=f"{slug_rota}.csv",
            mime="text/csv",
            width="stretch",
            key=f"dl_rota_csv_{slug_rota}",
        )
    with c_exp2:
        st.download_button(
            "📄 Exportar Rota (PDF A4 Paisagem + Maps)",
            data=gerar_pdf_a4_paisagem_laco(
                pontos_rota,
                contexto={
                    "ciclo": f"{ciclo_label} | Dia {data_label}",
                    "titulo": f"ROTA DO DIA - {equipe_nome}",
                    "modo_categorias": modo_categorias,
                },
            ),
            file_name=f"{slug_rota}_a4_paisagem.pdf",
            mime="application/pdf",
            width="stretch",
            key=f"dl_rota_pdf_{slug_rota}",
        )

    with st.expander(
        f"📋 Sequência Cronológica da Rota (1 → {rota_dia['total_paradas']} paradas)",
        expanded=False,
    ):
        df_rota = _montar_tabela_pontos_df(pontos_rota, incluir_rota=True)
        st.dataframe(
            df_rota,
            hide_index=True,
            width="stretch",
            column_config={
                "#": st.column_config.NumberColumn("#", format="%d", width="small"),
                "Dist. Ant. (km)": st.column_config.NumberColumn("Dist. Ant. (km)", format="%.2f km"),
                "Intervalo (min)": st.column_config.NumberColumn("Interv. (min)", format="%d min"),
                "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir"),
            },
        )


def _renderizar_painel_selecao_laco(
    pontos_selecionados: list[dict[str, Any]],
    *,
    ciclo_label: str,
    on_limpar_laco: Callable[[], None],
    modo_categorias: str = "corte",
) -> None:
    eh_cadastro = modo_categorias == "cadastro"
    qtd = len(pontos_selecionados)
    bairros_sel = sorted({p["bairro"] for p in pontos_selecionados if p.get("bairro")})
    equipes_sel = sorted({p["equipe"] for p in pontos_selecionados if p.get("equipe")})

    st.divider()
    st.subheader(f"🎯 Seleção em Laço — {_fmt_int(qtd)} ponto(s) circulado(s)")

    if qtd == 0:
        st.info(
            "A área desenhada no laço não englobou nenhum ponto. "
            "Clique em **✏️ Selecionar em Laço** no mapa para desenhar uma nova área."
        )
        if st.button("🧹 Limpar Laço", key="btn_limpar_laco_vazio"):
            on_limpar_laco()
            st.rerun()
        return

    if eh_cadastro:
        qtd_viab = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_CAD_VIABILIDADE)
        qtd_com = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_CAD_COMERCIAL)
        qtd_vist_ver = sum(
            1
            for p in pontos_selecionados
            if p.get("categoria") in {CATEGORIA_CAD_VISTORIA, CATEGORIA_CAD_VERIFICACAO}
        )
        qtd_improd = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_CAD_IMPRODUTIVA)
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Total no Laço", _fmt_int(qtd))
        m2.metric("🔵 Viabilidade", _fmt_int(qtd_viab))
        m3.metric("🟢 Serv. Comerciais", _fmt_int(qtd_com))
        m4.metric("🟣 Vist. / Verif.", _fmt_int(qtd_vist_ver))
        m5.metric("🔴 Improdutivas", _fmt_int(qtd_improd))
    else:
        qtd_susp = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_SUSPENSAO)
        qtd_relig = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_RELIGACAO)
        qtd_improd = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_IMPRODUTIVA)
        qtd_sla = sum(1 for p in pontos_selecionados if p.get("categoria") == CATEGORIA_FORA_SLA)
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Total no Laço", _fmt_int(qtd))
        m2.metric("🔵 Suspensões", _fmt_int(qtd_susp))
        m3.metric("🟢 Religações", _fmt_int(qtd_relig))
        m4.metric("🔴 Improdutivas", _fmt_int(qtd_improd))
        m5.metric("🟠 Fora do SLA", _fmt_int(qtd_sla))

    bairros_txt = ", ".join(bairros_sel[:6]) + (f" (+{len(bairros_sel) - 6})" if len(bairros_sel) > 6 else "")
    st.caption(
        f"**Equipes na área:** {len(equipes_sel)} • "
        f"**Bairros ({len(bairros_sel)}):** {bairros_txt or 'Não informado'}"
    )

    slug_laco = _slug_arquivo(f"laco_{ciclo_label}_{qtd}_os")
    csv_bytes = gerar_csv_selecao_laco(pontos_selecionados)
    pdf_bytes = gerar_pdf_a4_paisagem_laco(
        pontos_selecionados,
        contexto={
            "ciclo": ciclo_label,
            "titulo": f"SELECAO EM LACO ({qtd} OS)",
            "modo_categorias": modo_categorias,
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
            key=f"dl_laco_csv_{slug_laco}",
        )
    with b2:
        st.download_button(
            "📄 Exportar Laço (PDF A4 Paisagem + Maps)",
            data=pdf_bytes,
            file_name=f"{slug_laco}_a4_paisagem.pdf",
            mime="application/pdf",
            width="stretch",
            key=f"dl_laco_pdf_{slug_laco}",
        )
    with b3:
        if st.button("🧹 Limpar Laço", width="stretch", key="btn_limpar_laco_ativo"):
            on_limpar_laco()
            st.rerun()

    df_sel = _montar_tabela_pontos_df(pontos_selecionados, incluir_rota=False)
    st.dataframe(
        df_sel,
        hide_index=True,
        width="stretch",
        height=min(420, 42 + 35 * min(len(df_sel), 10)),
        column_config={
            "Google Maps": st.column_config.LinkColumn("Google Maps", display_text="🗺️ Abrir"),
        },
    )


def renderizar_view_mapa_rota(
    *,
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    config_atual: dict[str, Any],
    on_abrir_configuracoes: Callable[[], None],
    on_voltar_auditoria: Callable[[], None] | None = None,
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    """Renderiza a visão `🗺️ Mapa & Rota do Dia` completa no Streamlit."""
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    modo_categorias = "cadastro" if eh_cadastro else "corte"
    ordem_cats_ativa = ORDEM_CATEGORIAS_CADASTRO if eh_cadastro else ORDEM_CATEGORIAS
    meta_cats_ativa = METADADOS_CATEGORIAS_CADASTRO if eh_cadastro else METADADOS_CATEGORIAS
    st.title("🗺️ Mapa & Rota do Dia")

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

    # 1. Carrega ciclos e cobertura GPS para sugerir o ciclo mais recente com GPS
    opcoes_base = _carregar_opcoes_filtros_mapa_cached(caminho_str, mtime, None)
    ciclos_disp: list[str] = opcoes_base["ciclos"]
    cobertura_por_ciclo: dict[str, dict[str, Any]] = opcoes_base["cobertura_gps_por_ciclo"]
    ciclo_sugerido: str | None = opcoes_base["ciclo_sugerido_gps"]

    opcoes_ciclo = ["Todos os ciclos"] + list(reversed(ciclos_disp))

    # Aplica drill-down pendente vindo da Auditoria & Monitoramento antes de instanciar widgets
    drilldown_ativo: dict[str, Any] | None = None
    drilldown_pendente = st.session_state.pop("mapa_drilldown_pendente", None)
    if isinstance(drilldown_pendente, dict):
        c_alvo = str(drilldown_pendente.get("ciclo") or "").strip()
        eq_alvo = str(drilldown_pendente.get("equipe") or "").strip()
        dt_alvo = str(drilldown_pendente.get("data_iso") or "").strip()
        if c_alvo in opcoes_ciclo:
            st.session_state["mapa_ciclo_sel"] = c_alvo
        st.session_state["mapa_regionais_sel"] = []
        st.session_state["mapa_veiculos_sel"] = []
        st.session_state["mapa_cidades_sel"] = []
        st.session_state["mapa_bairros_sel"] = []
        st.session_state["mapa_atividades_sel"] = []
        st.session_state["mapa_categorias_sel"] = []
        st.session_state["mapa_equipes_sel"] = [eq_alvo] if eq_alvo else []
        st.session_state["mapa_data_sel"] = dt_alvo
        st.session_state["mapa_drilldown_banner"] = {
            "ciclo": c_alvo or "Todos os ciclos",
            "equipe": eq_alvo,
            "data_iso": dt_alvo,
            "origem": str(drilldown_pendente.get("origem") or "Auditoria & Monitoramento"),
        }

    drilldown_ativo = st.session_state.get("mapa_drilldown_banner")
    if isinstance(drilldown_ativo, dict) and drilldown_ativo.get("equipe"):
        b_col1, b_col2 = st.columns([4.2, 1.3])
        with b_col1:
            dt_txt = drilldown_ativo.get("data_iso") or "todos os dias"
            st.info(
                f"🎯 **Rota aberta via {drilldown_ativo['origem']}:** "
                f"**{drilldown_ativo['equipe']}** (`{dt_txt}` • ciclo `{drilldown_ativo['ciclo']}`)."
            )
        with b_col2:
            if on_voltar_auditoria is not None:
                if st.button("↩️ Voltar à Auditoria", width="stretch", key="btn_voltar_auditoria_mapa"):
                    st.session_state.pop("mapa_drilldown_banner", None)
                    on_voltar_auditoria()

    if "mapa_ciclo_sel" not in st.session_state or st.session_state["mapa_ciclo_sel"] not in opcoes_ciclo:
        st.session_state["mapa_ciclo_sel"] = ciclo_sugerido if ciclo_sugerido in opcoes_ciclo else opcoes_ciclo[0]
    if "mapa_clear_lasso_token" not in st.session_state:
        st.session_state["mapa_clear_lasso_token"] = 0

    def _fmt_ciclo(c: str) -> str:
        if c == "Todos os ciclos":
            return "Todos os ciclos"
        cov = cobertura_por_ciclo.get(c)
        if not cov:
            return c
        return f"{c} ({_fmt_pct(cov['pct'])} GPS)"

    # 2. Filtros linha 1: Ciclo, Regional, Veículo, Equipes
    f1, f2, f3, f4 = st.columns([1.4, 1.1, 0.9, 1.8])
    with f1:
        ciclo_escolhido = st.selectbox(
            "Ciclo",
            options=opcoes_ciclo,
            format_func=_fmt_ciclo,
            key="mapa_ciclo_sel",
        )

    ciclo_param = None if ciclo_escolhido == "Todos os ciclos" else ciclo_escolhido
    opcoes = _carregar_opcoes_filtros_mapa_cached(caminho_str, mtime, ciclo_param)

    with f2:
        regionais_sel = st.multiselect(
            "Regional",
            options=opcoes["regionais"],
            placeholder="Todas as regionais",
            key="mapa_regionais_sel",
        )
    with f3:
        veiculos_sel = st.multiselect(
            "Veículo",
            options=opcoes["veiculos"],
            placeholder="Moto e Carro",
            key="mapa_veiculos_sel",
        )
    # Garante que equipes pré-selecionadas via drill-down existam nas opções atuais
    if "mapa_equipes_sel" in st.session_state:
        eq_validas = [e for e in st.session_state["mapa_equipes_sel"] if e in opcoes["equipes"]]
        if eq_validas != st.session_state["mapa_equipes_sel"]:
            st.session_state["mapa_equipes_sel"] = eq_validas

    with f4:
        equipes_sel = st.multiselect(
            "Equipes (selecione 1 + 1 dia p/ Rota)",
            options=opcoes["equipes"],
            placeholder="Todas as equipes",
            key="mapa_equipes_sel",
        )

    # 3. Filtros linha 2: Data (Rota do Dia), Cidade, Bairro, Tipo de Atividade
    datas_info: list[dict[str, Any]] = opcoes["datas"]
    mapa_data_rotulo: dict[str, str] = {"": "Todos os dias"}
    for d in datas_info:
        mapa_data_rotulo[d["data_iso"]] = f"{d['rotulo']} ({_fmt_int(d['com_coord'])} GPS)"
    opcoes_datas_iso = [""] + [d["data_iso"] for d in datas_info]

    # Se exatamente 1 equipe estiver selecionada, prioriza os dias em que ela trabalhou
    mapa_veiculos_cfg = config_atual.get("mapa_veiculos") or {}
    mapa_veiculos_json = json.dumps(mapa_veiculos_cfg, sort_keys=True)
    if len(equipes_sel) == 1:
        previa_eq = _consultar_pontos_mapa_cached(
            caminho_str,
            mtime,
            ciclo_param,
            None,
            tuple(regionais_sel),
            tuple(veiculos_sel),
            tuple(equipes_sel),
            (),
            (),
            (),
            (),
            True,
            mapa_veiculos_json,
            modo_categorias,
        )
        datas_eq = previa_eq.get("datas_no_recorte") or []
        if datas_eq:
            cont_por_dia: dict[str, int] = {}
            for pt_eq in previa_eq["pontos"]:
                d_iso = pt_eq.get("data_iso") or ""
                if d_iso:
                    cont_por_dia[d_iso] = cont_por_dia.get(d_iso, 0) + 1
            opcoes_datas_iso = [""] + datas_eq
            mapa_data_rotulo = {"": f"Todos os dias ({len(datas_eq)} dias ativos)"}
            for d_iso in datas_eq:
                rot_base = next((d["rotulo"] for d in datas_info if d["data_iso"] == d_iso), d_iso)
                mapa_data_rotulo[d_iso] = f"{rot_base} ({cont_por_dia.get(d_iso, 0)} OS)"

    if st.session_state.get("mapa_data_sel") not in opcoes_datas_iso:
        st.session_state["mapa_data_sel"] = ""

    g1, g2, g3, g4 = st.columns([1.4, 1.2, 1.3, 1.3])
    with g1:
        data_iso_sel = st.selectbox(
            "Data (Rota Cronológica do Dia)",
            options=opcoes_datas_iso,
            format_func=lambda k: mapa_data_rotulo.get(k, k),
            key="mapa_data_sel",
        )
    with g2:
        cidades_sel = st.multiselect(
            "Cidade",
            options=opcoes["cidades"],
            placeholder="Todas as cidades",
            key="mapa_cidades_sel",
        )
    with g3:
        bairros_sel = st.multiselect(
            "Bairro",
            options=opcoes["bairros"],
            placeholder="Todos os bairros",
            key="mapa_bairros_sel",
        )
    with g4:
        atividades_sel = st.multiselect(
            "Tipo de Atividade",
            options=opcoes["tipos_atividade"],
            placeholder="Todas as atividades",
            key="mapa_atividades_sel",
        )

    # 4. Controles visuais do mapa + filtro de categorias de cor
    h1, h2, h3, h4 = st.columns([1.2, 1.1, 1.9, 1.0])
    with h1:
        modo_render = st.selectbox(
            "Modo de Renderização",
            options=list(_MODOS_RENDER.keys()),
            format_func=lambda k: _MODOS_RENDER[k],
            key="mapa_modo_render",
        )
    with h2:
        camada_base = st.selectbox(
            "Camada do Mapa",
            options=list(_CAMADAS_BASE.keys()),
            format_func=lambda k: _CAMADAS_BASE[k],
            key="mapa_camada_base",
        )
    with h3:
        categorias_sel = st.multiselect(
            "Categorias de Cor (opcional)",
            options=list(ordem_cats_ativa),
            format_func=lambda c: meta_cats_ativa[c]["rotulo"],
            placeholder="Todas as categorias",
            key="mapa_categorias_sel",
        )
    with h4:
        st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
        destacar_fora_sla = st.toggle(
            "Destacar Fora do SLA",
            value=True,
            key="mapa_destacar_sla",
            help="Quando ligado, OS concluídas fora do prazo recebem a cor laranja (Fora do SLA).",
        )

    # 5. Consulta geoespacial local no DuckDB
    with st.spinner("Carregando pontos no mapa..."):
        resultado = _consultar_pontos_mapa_cached(
            caminho_str,
            mtime,
            ciclo_param,
            data_iso_sel or None,
            tuple(regionais_sel),
            tuple(veiculos_sel),
            tuple(equipes_sel),
            tuple(cidades_sel),
            tuple(bairros_sel),
            tuple(atividades_sel),
            tuple(categorias_sel),
            destacar_fora_sla,
            mapa_veiculos_json,
            modo_categorias,
        )

    resumo_geo = resultado["resumo"]
    pontos = resultado["pontos"]
    rota_dia = resultado["rota_dia"]
    cont_cat = resumo_geo["contagem_categorias"]

    # 6. KPIs geoespaciais
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric(
        "📍 Pontos no Mapa",
        _fmt_int(resumo_geo["total_pontos_exibidos"]),
        delta=f"{_fmt_pct(resumo_geo['cobertura_gps_pct'])} GPS válido",
        delta_color="off",
        help=(
            f"Registros no recorte: {_fmt_int(resumo_geo['total_registros_recorte'])} | "
            f"Com GPS válido em Sergipe: {_fmt_int(resumo_geo['total_com_gps_valido'])} | "
            f"Sem GPS: {_fmt_int(resumo_geo['total_sem_gps'])} | "
            f"Descartados fora de Sergipe: {_fmt_int(resumo_geo['total_fora_sergipe'])}"
        ),
    )
    if eh_cadastro:
        k2.metric("🔵 Viabilidade", _fmt_int(cont_cat.get(CATEGORIA_CAD_VIABILIDADE, 0)))
        k3.metric("🟢 Serv. Comerciais", _fmt_int(cont_cat.get(CATEGORIA_CAD_COMERCIAL, 0)))
        k4.metric(
            "🟣 Vistoria / Verif.",
            _fmt_int(
                cont_cat.get(CATEGORIA_CAD_VISTORIA, 0) + cont_cat.get(CATEGORIA_CAD_VERIFICACAO, 0)
            ),
        )
        k5.metric("🔴 Improdutivas", _fmt_int(cont_cat.get(CATEGORIA_CAD_IMPRODUTIVA, 0)))
    else:
        k2.metric("🔵 Suspensão Concluída", _fmt_int(cont_cat.get(CATEGORIA_SUSPENSAO, 0)))
        k3.metric("🟢 Religação Concluída", _fmt_int(cont_cat.get(CATEGORIA_RELIGACAO, 0)))
        k4.metric("🔴 Improdutivas", _fmt_int(cont_cat.get(CATEGORIA_IMPRODUTIVA, 0)))
        k5.metric("🟠 Fora do SLA", _fmt_int(cont_cat.get(CATEGORIA_FORA_SLA, 0)))

    if resumo_geo["total_fora_sergipe"] > 0:
        st.caption(
            f"🛡️ Filtro geográfico de Sergipe: **{_fmt_int(resumo_geo['total_fora_sergipe'])}** registro(s) "
            f"com coordenada fora do estado foram descartados automaticamente "
            f"({_fmt_int(resumo_geo['total_sem_gps'])} sem GPS)."
        )

    # Dica contextual para Rota do Dia
    if rota_dia and rota_dia.get("ativa"):
        equipe_rota = resultado["equipes_no_recorte"][0] if resultado["equipes_no_recorte"] else (equipes_sel[0] if equipes_sel else "Equipe")
        data_rota_br = pontos[0]["data"] if pontos else (data_iso_sel or "")
        _renderizar_painel_rota_dia(
            rota_dia,
            ciclo_label=ciclo_escolhido,
            equipe_nome=equipe_rota,
            data_label=data_rota_br,
            modo_categorias=modo_categorias,
        )
    elif len(equipes_sel) == 1 and not data_iso_sel and pontos:
        st.info(
            f"💡 **Rota Cronológica do Dia:** equipe **{equipes_sel[0]}** selecionada! "
            "Escolha uma data específica no filtro **Data (Rota Cronológica do Dia)** para traçar "
            "a linha tracejada numerada `1 → 2 → 3...`."
        )
    elif data_iso_sel and len(resultado["equipes_no_recorte"]) > 1:
        st.info(
            "💡 **Rota Cronológica do Dia:** dia selecionado! "
            "Escolha **1 equipe** no filtro **Equipes** para visualizar a rota cronológica numerada `1 → 2 → 3...`."
        )

    if not pontos:
        st.warning(
            "Nenhum ponto com coordenada GPS válida em Sergipe foi encontrado para os filtros atuais. "
            "Dica: verifique se o ciclo escolhido possui cobertura de GPS (ex.: `10/10/2026` ou `10/07/2026`)."
        )
        return

    # 7. Renderização do componente Leaflet bidirecional
    pontos_compactos = _compactar_pontos_para_js(pontos, ordem_categorias=ordem_cats_ativa)
    rota_ativa = bool(rota_dia and rota_dia.get("ativa"))
    rota_coords = rota_dia["coordenadas_linha"] if rota_ativa else []
    data_hash = _calcular_hash_recorte(pontos_compactos, rota_ativa, destacar_fora_sla) + f"|{modo_categorias}"
    cats_js = [
        {
            "key": c,
            "label": meta_cats_ativa[c]["rotulo"],
            "color": meta_cats_ativa[c]["cor"],
        }
        for c in ordem_cats_ativa
    ]

    evento_mapa = _mapa_leaflet_component(
        points_compact=pontos_compactos,
        render_mode=modo_render,
        base_layer=camada_base,
        route_active=rota_ativa,
        route_coords=rota_coords,
        data_hash=data_hash,
        clear_lasso_token=int(st.session_state["mapa_clear_lasso_token"]),
        categories=cats_js,
        height=620,
        key="mapa_leaflet_principal",
    )

    # 8. Tratamento da Seleção em Laço (Lasso) retornada pelo Leaflet
    if isinstance(evento_mapa, dict) and evento_mapa.get("data_hash") == data_hash:
        acao = evento_mapa.get("action")
        if acao == "lasso":
            indices_sel = set(evento_mapa.get("indices") or [])
            if indices_sel:
                pontos_por_idx = {int(p["idx"]): p for p in pontos}
                pontos_sel = [pontos_por_idx[i] for i in evento_mapa["indices"] if int(i) in pontos_por_idx]
            elif evento_mapa.get("polygon"):
                pontos_sel = filtrar_pontos_no_poligono(pontos, evento_mapa["polygon"])
            else:
                pontos_sel = []

            def _limpar_laco() -> None:
                st.session_state["mapa_clear_lasso_token"] = int(st.session_state.get("mapa_clear_lasso_token", 0)) + 1

            _renderizar_painel_selecao_laco(
                pontos_sel,
                ciclo_label=ciclo_escolhido,
                on_limpar_laco=_limpar_laco,
                modo_categorias=modo_categorias,
            )
    else:
        st.caption(
            "✏️ **Seleção em Laço:** clique em **Selecionar em Laço** no canto superior esquerdo do mapa "
            "e circule à mão livre qualquer área para exportar os pontos em **CSV** ou **PDF A4 Paisagem com Google Maps**."
        )
