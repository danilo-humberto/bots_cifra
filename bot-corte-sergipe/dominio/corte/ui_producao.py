"""Visão operacional `📊 Produção & Metas` no Streamlit (Fase 4).

Implementa:
- Alerta proativo para Equipes Fora da Lista (`vw_pendencias_cadastro`) com cadastro
  direto na tabela `equipes` do DuckDB sem editar planilhas externas.
- Filtros combinados em tempo real (Ciclo, Regional, Veículo, Equipes, Cidade, Atividade).
- 6 cartões KPI executivos clicáveis (Total OS, Concluídas, Improdutivas, Execução %, SLA %, Faturamento).
- Tabela hierárquica Regional -> Equipe / Colaborador com ordenação por qualquer coluna,
  opção "Ocultar zerados" e barra visual de progresso em relação à meta (Moto/Carro).
- Botão "Copiar Resumo WhatsApp" (1 clique) + exportação PDF A4 Paisagem (297x210mm).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from dominio.corte.banco import (
    cadastrar_equipe_banco,
    consultar_painel_producao_banco,
    obter_opcoes_filtros_painel_banco,
)
from core.config import MODO_CONTAGEM_UNICA
from core.contratos import CONTRATO_CADASTRO, CONTRATO_CORTE
from core.ui_sync_api import renderizar_bloco_resumo_executivo_corte
from core.ui_whatsapp import renderizar_envio_whatsapp
from dominio.corte.relatorios import (
    gerar_pdf_a4_paisagem,
    gerar_resumo_whatsapp,
)

OPCOES_ORDENACAO: dict[str, tuple[str, str]] = {
    "concluidas": ("Concluídas", "concluidas"),
    "pct_meta": ("Progresso Meta %", "pct_meta"),
    "total_os": ("Total OS", "total_os"),
    "improdutivas": ("Improdutivas", "improdutivas"),
    "taxa_execucao_pct": ("Taxa Execução %", "taxa_execucao_pct"),
    "sla_pct": ("SLA %", "sla_pct"),
    "faturamento": ("Faturamento (R$)", "faturamento"),
    "media_diaria": ("Média OS/Dia", "media_diaria"),
    "nome_equipe": ("Equipe / Colaborador", "nome_equipe"),
    "tipo_veiculo": ("Veículo", "tipo_veiculo"),
}


def _fmt_int(valor: int | float) -> str:
    return f"{int(round(valor)):,}".replace(",", ".")


def _fmt_brl(valor: float) -> str:
    texto = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def _fmt_pct(valor: float | None) -> str:
    if valor is None:
        return "N/D"
    return f"{float(valor):.1f}%".replace(".", ",")


def _slug_arquivo(texto: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", texto).strip("_").lower() or "geral"


def _ordenar_lista_equipes(
    equipes: list[dict[str, Any]],
    campo: str,
    decrescente: bool,
    *,
    eh_fat: bool = False,
) -> list[dict[str, Any]]:
    campo_real = "media_diaria_faturamento" if (eh_fat and campo == "media_diaria") else campo

    def _chave(item: dict[str, Any]) -> Any:
        val = item.get(campo_real)
        if campo_real in {"nome_equipe", "tipo_veiculo", "regional"}:
            return str(val or "").casefold()
        if val is None:
            return float("-inf") if decrescente else float("inf")
        return float(val)

    return sorted(equipes, key=_chave, reverse=decrescente)


def _ordenar_regionais_por_campo(
    regionais: list[dict[str, Any]],
    campo: str,
    decrescente: bool,
) -> list[dict[str, Any]]:
    mapa_reg = {
        "concluidas": "concluidas",
        "pct_meta": "pct_meta",
        "total_os": "total_os",
        "improdutivas": "improdutivas",
        "taxa_execucao_pct": "taxa_execucao_pct",
        "sla_pct": "sla_pct",
        "faturamento": "faturamento",
    }
    campo_reg = mapa_reg.get(campo)
    if not campo_reg:
        return regionais

    def _chave(reg: dict[str, Any]) -> Any:
        val = reg.get(campo_reg)
        if val is None:
            return float("-inf") if decrescente else float("inf")
        return float(val)

    return sorted(regionais, key=_chave, reverse=decrescente)


def _renderizar_botao_copiar_whatsapp(texto: str) -> None:
    """Renderiza botão de 1 clique que copia o resumo estruturado para a área de transferência."""
    texto_js = json.dumps(texto)
    html = f"""
    <style>html, body {{ margin: 0; padding: 0; overflow: hidden; }}</style>
    <div style="display:flex;align-items:center;gap:8px;margin:0;padding:0;">
      <button id="btn-copy-wpp" onclick="copiarResumoWpp()" style="
        width:100%;
        height:38px;
        background:#15803D;
        color:#FFFFFF;
        border:none;
        border-radius:8px;
        font-family:system-ui,-apple-system,sans-serif;
        font-size:14px;
        font-weight:600;
        cursor:pointer;
        transition:background 0.2s ease;
      ">📋 Copiar Resumo WhatsApp</button>
    </div>
    <script>
      const textoWpp = {texto_js};
      async function copiarResumoWpp() {{
        const btn = document.getElementById('btn-copy-wpp');
        try {{
          await navigator.clipboard.writeText(textoWpp);
          btn.innerText = '✅ Resumo copiado para o WhatsApp!';
          btn.style.background = '#166534';
        }} catch (e) {{
          const ta = document.createElement('textarea');
          ta.value = textoWpp;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
          btn.innerText = '✅ Resumo copiado!';
          btn.style.background = '#166534';
        }}
        setTimeout(() => {{
          btn.innerText = '📋 Copiar Resumo WhatsApp';
          btn.style.background = '#15803D';
        }}, 2500);
      }}
    </script>
    """
    components.html(html, height=40)


def _renderizar_alerta_equipes_fora_lista(
    caminho_banco: Path,
    pendencias: dict[str, Any] | None,
    contratos_sugeridos: list[str],
    on_banco_atualizado: Callable[[Path], None],
    on_resetar_ia: Callable[[], None],
    *,
    contrato_padrao_fallback: str = "CORTE E RELIGAÇÃO",
) -> None:
    """Alerta proativo no topo para Equipes Fora da Lista com cadastro direto no DuckDB."""
    if not pendencias or int(pendencias.get("total_equipes_sem_cadastro", 0)) <= 0:
        return

    lista_pend = pendencias.get("equipes_sem_cadastro") or []
    qtd = int(pendencias["total_equipes_sem_cadastro"])
    amostra = ", ".join(
        f"`{item['referencia'] or item['chave_norm']}` ({_fmt_int(item['registros_concluidos'])} concl.)"
        for item in lista_pend[:4]
    )
    if qtd > 4:
        amostra += f" e +{qtd - 4}"

    st.warning(
        f"⚠️ **Equipes fora da lista:** "
        f"**{qtd}** código(s) presente(s) no fechamento ainda não possuem cadastro: {amostra}. "
        "Cadastre abaixo diretamente pelo painel."
    )

    with st.expander("➕ Cadastrar equipe fora da lista", expanded=False):
        opcoes_cod = [
            f"{item['chave_norm']} — {item['referencia']} ({_fmt_int(item['registros_concluidos'])} concl. / {_fmt_int(item['total_registros'])} total)"
            for item in lista_pend
        ]
        sel_idx = st.selectbox(
            "Selecione o código pendente",
            options=list(range(len(lista_pend))),
            format_func=lambda i: opcoes_cod[i],
            key="cad_rapido_pend_idx",
        )
        item_sel = lista_pend[sel_idx]
        cod_default = item_sel["referencia"] or item_sel["chave_norm"]

        with st.form("form_cadastrar_equipe_fora_lista", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns([1.2, 2.2, 1.0, 1.4])
            with c1:
                cod_input = st.text_input("Código TOA", value=cod_default)
            with c2:
                colab_input = st.text_input(
                    "Nome do Colaborador / Equipe *",
                    placeholder="Ex.: JOÃO SILVA",
                )
            with c3:
                veic_input = st.selectbox("Veículo *", options=["Moto", "Carro"], index=0)
            with c4:
                contrato_padrao = (
                    contratos_sugeridos[0] if contratos_sugeridos else contrato_padrao_fallback
                )
                contrato_input = st.text_input("Contrato", value=contrato_padrao)

            c5, c6 = st.columns([1.5, 1.5])
            with c5:
                cidade_input = st.text_input("Cidade", placeholder="Ex.: ARACAJU")
            with c6:
                funcao_input = st.text_input("Função (opcional)", placeholder="Ex.: AGENTE COMERCIAL")

            enviado = st.form_submit_button(
                "💾 Salvar equipe",
                type="primary",
            )
            if enviado:
                try:
                    res_cad = cadastrar_equipe_banco(
                        codigo_equipe=cod_input,
                        colaborador=colab_input,
                        tipo_veiculo=veic_input,
                        contrato=contrato_input,
                        cidade=cidade_input,
                        funcao=funcao_input,
                        caminho_banco=caminho_banco,
                    )
                except Exception as exc:
                    st.error(f"Não foi possível cadastrar a equipe: {exc}")
                else:
                    on_banco_atualizado(caminho_banco)
                    on_resetar_ia()
                    st.success(
                        f"Equipe **{res_cad['colaborador']}** (código `{res_cad['codigo_equipe_norm']}`, "
                        f"{res_cad['tipo_veiculo']}) cadastrada com sucesso!"
                    )
                    st.rerun()


def _montar_dataframe_equipes(
    equipes: list[dict[str, Any]],
    incluir_regional: bool,
    *,
    eh_fat: bool = False,
) -> pd.DataFrame:
    linhas = []
    for eq in equipes:
        if eh_fat:
            status_txt = "✅ Bateu" if eq["bateu_meta"] else f"⏳ Falta {_fmt_brl(eq['saldo_meta'])}"
            media_val = eq.get("media_diaria_faturamento", 0.0)
        else:
            status_txt = "✅ Bateu" if eq["bateu_meta"] else f"⏳ Falta {_fmt_int(eq['saldo_meta'])}"
            media_val = eq["media_diaria"]
        row: dict[str, Any] = {}
        if incluir_regional:
            row["Regional"] = eq["regional"]
        row.update(
            {
                "Código": eq["codigo_equipe_norm"] or "—",
                "Equipe / Colaborador": eq["nome_equipe"],
                "Veículo": eq["tipo_veiculo"],
                "Total OS": eq["total_os"],
                "Concluídas": eq["concluidas"],
                "Improdutivas": eq["improdutivas"],
                "Execução %": eq["taxa_execucao_pct"],
                "SLA %": eq["sla_pct"],
                "Faturamento (R$)": eq["faturamento"],
                "Meta": eq["meta"],
                "Progresso Meta": min(100.0, float(eq["pct_meta"])),
                "% Meta": eq["pct_meta"],
                "Dias": eq["dias_trabalhados"],
                "Média/Dia": media_val,
                "Status Meta": status_txt,
            }
        )
        linhas.append(row)
    return pd.DataFrame(linhas)


def _column_config_tabela(*, eh_fat: bool = False) -> dict[str, Any]:
    return {
        "Regional": st.column_config.TextColumn("Regional", width="small"),
        "Código": st.column_config.TextColumn("Cód.", width="small"),
        "Equipe / Colaborador": st.column_config.TextColumn("Equipe / Colaborador", width="medium"),
        "Veículo": st.column_config.TextColumn("Veículo", width="small"),
        "Total OS": st.column_config.NumberColumn("Total OS", format="%d"),
        "Concluídas": st.column_config.NumberColumn("Concluídas", format="%d"),
        "Improdutivas": st.column_config.NumberColumn("Improd.", format="%d"),
        "Execução %": st.column_config.NumberColumn("Exec. %", format="%.1f%%"),
        "SLA %": st.column_config.NumberColumn("SLA %", format="%.1f%%"),
        "Faturamento (R$)": st.column_config.NumberColumn("Faturamento", format="R$ %.2f"),
        "Meta": st.column_config.NumberColumn("Meta (R$)" if eh_fat else "Meta", format="R$ %.2f" if eh_fat else "%d"),
        "Progresso Meta": st.column_config.ProgressColumn(
            "Progresso Meta",
            help="Barra visual de progresso em relação à meta (limitada a 100% na barra; valor exato na coluna % Meta).",
            min_value=0.0,
            max_value=100.0,
            format="%.1f%%",
        ),
        "% Meta": st.column_config.NumberColumn("% Meta", format="%.1f%%"),
        "Dias": st.column_config.NumberColumn("Dias", format="%d"),
        "Média/Dia": st.column_config.NumberColumn("R$/Dia" if eh_fat else "OS/Dia", format="R$ %.2f" if eh_fat else "%.1f"),
        "Status Meta": st.column_config.TextColumn("Status Meta", width="medium"),
    }


def renderizar_view_producao_metas(
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    pendencias: dict[str, Any] | None,
    config_atual: dict[str, Any],
    *,
    on_abrir_configuracoes: Callable[[], None],
    on_banco_atualizado: Callable[[Path], None],
    on_resetar_ia: Callable[[], None],
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    """Renderiza a visão dedicada `📊 Produção & Metas` (Fase 4)."""
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    tipo_meta = "faturamento" if eh_cadastro else "os"
    st.title("📊 Produção & Metas")

    if caminho_banco is None or resumo is None:
        st.info(
            "Nenhuma base de dados foi carregada ainda. "
            "Acesse **Painel & Configurações** para importar a base de fechamento."
        )
        if st.button("⚙️ Abrir Painel & Configurações", type="primary"):
            on_abrir_configuracoes()
        return

    # Estado inicial de ordenação / KPI clicável
    if "painel_ordenar_por" not in st.session_state:
        st.session_state["painel_ordenar_por"] = "faturamento" if eh_cadastro else "concluidas"
    if "painel_ordem_desc" not in st.session_state:
        st.session_state["painel_ordem_desc"] = True
    if "painel_kpi_ativo" not in st.session_state:
        st.session_state["painel_kpi_ativo"] = "faturamento" if eh_cadastro else "concluidas"

    ciclos_disponiveis: list[str] = resumo.get("ciclos") or []
    opcoes_ciclo = list(reversed(ciclos_disponiveis)) + ["Todos os ciclos"]
    if "painel_ciclo" not in st.session_state or st.session_state["painel_ciclo"] not in opcoes_ciclo:
        st.session_state["painel_ciclo"] = opcoes_ciclo[0] if opcoes_ciclo else "Todos os ciclos"

    ciclo_atual_sel = st.session_state["painel_ciclo"]
    ciclo_param = None if ciclo_atual_sel == "Todos os ciclos" else ciclo_atual_sel
    opcoes = obter_opcoes_filtros_painel_banco(caminho_banco, ciclo=ciclo_param)

    # 1. Alerta proativo no topo para Equipes Fora da Lista
    _renderizar_alerta_equipes_fora_lista(
        caminho_banco=caminho_banco,
        pendencias=pendencias,
        contratos_sugeridos=opcoes.get("contratos") or [],
        on_banco_atualizado=on_banco_atualizado,
        on_resetar_ia=on_resetar_ia,
        contrato_padrao_fallback="CADASTRO E VISTORIA DE CONSUMO" if eh_cadastro else "CORTE E RELIGAÇÃO",
    )

    # 2. Barra de Filtros Combinados em Tempo Real
    with st.container(border=True):
        f1, f2, f3 = st.columns([1.2, 1.4, 1.0])
        with f1:
            ciclo_escolhido = st.selectbox(
                "Ciclo",
                options=opcoes_ciclo,
                key="painel_ciclo",
            )
        with f2:
            regionais_sel = st.multiselect(
                "Regional",
                options=opcoes["regionais"],
                placeholder="Todas as regionais",
                key="painel_regionais",
            )
        with f3:
            veiculos_sel = st.multiselect(
                "Tipo de Veículo",
                options=opcoes["veiculos"],
                placeholder="Moto e Carro",
                key="painel_veiculos",
            )

        f4, f5, f6 = st.columns([1.6, 1.2, 1.2])
        with f4:
            equipes_sel = st.multiselect(
                "Equipes / Colaboradores",
                options=opcoes["equipes"],
                placeholder="Todas as equipes",
                key="painel_equipes",
            )
        with f5:
            cidades_sel = st.multiselect(
                "Cidade",
                options=opcoes["cidades"],
                placeholder="Todas as cidades",
                key="painel_cidades",
            )
        with f6:
            atividades_sel = st.multiselect(
                "Tipo de Atividade",
                options=opcoes["tipos_atividade"],
                placeholder="Todas as atividades",
                key="painel_atividades",
            )

        dia = st.selectbox(
            "Dia de produção", [None, *opcoes["dias"]],
            format_func=lambda d: "/".join(d.split("-")[::-1]) if d else "Todos os dias",
            key="painel_dia_cadastro" if eh_cadastro else "painel_dia_corte",
        )
        if dia:
            st.caption("A produção é do dia selecionado. As metas continuam sendo as do ciclo.")
        c_opt1, c_opt2, c_opt3, c_opt4 = st.columns([1.2, 1.2, 1.2, 1.0])
        with c_opt1:
            ocultar_zerados = st.checkbox(
                "Ocultar zerados (0 concluídas)",
                value=False,
                key="painel_ocultar_zerados",
            )
        with c_opt2:
            ordenar_por = st.selectbox(
                "Ordenar tabela por",
                options=list(OPCOES_ORDENACAO.keys()),
                format_func=lambda k: (
                    "Média R$/Dia"
                    if (eh_cadastro and k == "media_diaria")
                    else OPCOES_ORDENACAO[k][0]
                ),
                key="painel_ordenar_por",
            )
        with c_opt3:
            ordem_desc = st.radio(
                "Direção",
                options=[True, False],
                format_func=lambda d: "Maior → Menor" if d else "Menor → Maior",
                horizontal=True,
                key="painel_ordem_desc",
            )
        with c_opt4:
            modo_visao = st.radio(
                "Visualização",
                options=["hierarquica", "unificada"],
                format_func=lambda m: "Regional → Equipe" if m == "hierarquica" else "Lista Única",
                horizontal=True,
                key="painel_modo_visao",
            )

    # Consulta agregada no DuckDB
    metas_padrao_contrato = {"Moto": 10000, "Carro": 24000} if eh_cadastro else {"Moto": 500, "Carro": 60}
    metas_cfg = config_atual.get("metas") or metas_padrao_contrato
    dados = consultar_painel_producao_banco(
        caminho_banco,
        ciclo=None if ciclo_escolhido == "Todos os ciclos" else ciclo_escolhido,
        dia=dia,
        regionais=regionais_sel or None,
        veiculos=veiculos_sel or None,
        equipes=equipes_sel or None,
        cidades=cidades_sel or None,
        tipos_atividade=atividades_sel or None,
        metas_config=metas_cfg,
        mapa_veiculos=config_atual.get("mapa_veiculos") or {},
        modo_contagem_os=config_atual.get("modo_contagem_os", MODO_CONTAGEM_UNICA),
        ocultar_zerados=ocultar_zerados,
        tipo_meta=tipo_meta,
    )

    if dia:
        dados["ciclo_selecionado"] += " · Dia " + "/".join(dia.split("-")[::-1])
    kpis = dados["kpis"]
    filtros_ativos = {
        "regionais": regionais_sel,
        "veiculos": veiculos_sel,
        "equipes": equipes_sel,
        "cidades": cidades_sel,
        "tipos_atividade": atividades_sel,
        "ocultar_zerados": ocultar_zerados,
    }

    # 3. 6 Cartões KPI Executivos Clicáveis (Grade 2 linhas x 3 colunas)
    st.markdown(
        """
        <style>
        .st-key-kpi_grid_producao [data-testid="stButton"] button {
            min-height: 108px !important;
            height: auto !important;
            padding: 14px 18px !important;
            border-radius: 12px !important;
            display: flex !important;
            justify-content: flex-start !important;
            align-items: center !important;
            text-align: left !important;
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: unset !important;
            border-left-width: 5px !important;
            transition: transform 0.12s ease, box-shadow 0.12s ease;
        }
        .st-key-kpi_grid_producao [data-testid="stButton"] button:hover {
            transform: translateY(-2px);
        }
        .st-key-kpi_grid_producao [data-testid="stButton"] button > div,
        .st-key-kpi_grid_producao [data-testid="stButton"] button [data-testid="stMarkdownContainer"] {
            width: 100% !important;
            max-width: 100% !important;
            display: block !important;
            text-align: left !important;
            overflow: visible !important;
            text-overflow: unset !important;
            white-space: normal !important;
        }
        .st-key-kpi_grid_producao [data-testid="stButton"] button p {
            width: 100% !important;
            margin: 0 !important;
            text-align: left !important;
            line-height: 1.35 !important;
            font-size: 0.92rem !important;
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: unset !important;
        }
        .st-key-kpi_grid_producao [data-testid="stButton"] button p strong {
            display: block !important;
            width: 100% !important;
            text-align: left !important;
            font-size: 1.9rem !important;
            font-weight: 700 !important;
            line-height: 1.2 !important;
            margin: 6px 0 4px 0 !important;
            letter-spacing: -0.02em;
        }
        .st-key-kpi_card_total_os button { border-left-color: #3B82F6 !important; }
        .st-key-kpi_card_concluidas button { border-left-color: #22C55E !important; }
        .st-key-kpi_card_improdutivas button { border-left-color: #EF4444 !important; }
        .st-key-kpi_card_taxa_execucao_pct button { border-left-color: #06B6D4 !important; }
        .st-key-kpi_card_sla_pct button { border-left-color: #F59E0B !important; }
        .st-key-kpi_card_faturamento button { border-left-color: #8B5CF6 !important; }
        </style>
        <p style="font-size:0.875rem;opacity:0.7;margin:0;">
            Clique em qualquer cartão KPI abaixo para focar e ordenar a tabela por esse indicador:
        </p>
        """,
        unsafe_allow_html=True,
    )

    kpi_specs = [
        ("total_os", "📋 Total OS", _fmt_int(kpis["total_os"]), f"{kpis['total_equipes']} equipe(s) ativas"),
        ("concluidas", "✅ Concluídas", _fmt_int(kpis["concluidas"]), f"{kpis['equipes_bateram_meta']} de {kpis['total_equipes']} bateram a meta"),
        ("improdutivas", "🚫 Improdutivas", _fmt_int(kpis["improdutivas"]), "OS não concluídas no recorte"),
        ("taxa_execucao_pct", "📈 Taxa de Execução %", _fmt_pct(kpis["taxa_execucao_pct"]), "Concluídas / OS encerradas"),
        ("sla_pct", "⏱️ SLA no Prazo %", _fmt_pct(kpis["sla_pct"]), f"{_fmt_int(kpis['sla_avaliados'])} OS avaliadas"),
        ("faturamento", "💰 Faturamento Total", _fmt_brl(kpis["faturamento_total"]), f"Atingimento geral da meta: {_fmt_pct(kpis['pct_meta_geral'])}"),
    ]

    def _selecionar_kpi(chave: str) -> None:
        st.session_state["painel_kpi_ativo"] = chave
        st.session_state["painel_ordenar_por"] = chave
        st.session_state["painel_ordem_desc"] = True

    with st.container(key="kpi_grid_producao"):
        for linha_kpis in (kpi_specs[:3], kpi_specs[3:]):
            cols_kpi = st.columns(3, gap="medium")
            for col, (chave_kpi, rotulo, valor_str, sub_str) in zip(cols_kpi, linha_kpis):
                ativo = st.session_state.get("painel_kpi_ativo") == chave_kpi
                with col:
                    st.button(
                        f"{rotulo} **{valor_str}** {sub_str}",
                        key=f"kpi_card_{chave_kpi}",
                        type="primary" if ativo else "secondary",
                        width="stretch",
                        wrap=True,
                        on_click=_selecionar_kpi,
                        args=(chave_kpi,),
                    )

    if not dados["equipes"]:
        st.info("Nenhum registro encontrado para a combinação de filtros selecionada.")
        return

    # 4. Tabela Hierárquica (Regional -> Equipe / Colaborador) ou Lista Única
    st.divider()
    metas_txt_header = (
        f"Moto {_fmt_brl(metas_cfg['Moto'])} / Carro {_fmt_brl(metas_cfg['Carro'])}"
        if eh_cadastro
        else f"Moto {_fmt_int(metas_cfg['Moto'])} / Carro {_fmt_int(metas_cfg['Carro'])}"
    )
    st.subheader(
        f"📋 Produção por {'Regional → Equipe' if modo_visao == 'hierarquica' else 'Equipe'} "
        f"({kpis['total_equipes']} equipe(s) • Metas: {metas_txt_header})"
    )

    col_cfg = _column_config_tabela(eh_fat=eh_cadastro)

    if modo_visao == "hierarquica":
        regionais_ord = _ordenar_regionais_por_campo(dados["regionais"], ordenar_por, ordem_desc)
        for reg in regionais_ord:
            cabecalho_reg = (
                f"🗺️ **{reg['regional']}** — "
                f"{reg['total_equipes']} eq. ({reg['equipes_bateram_meta']} na meta) • "
                f"**{_fmt_int(reg['concluidas'])}** concl. / {_fmt_int(reg['total_os'])} total • "
                f"Exec. **{_fmt_pct(reg['taxa_execucao_pct'])}** • "
                f"SLA **{_fmt_pct(reg['sla_pct'])}** • "
                f"**{_fmt_brl(reg['faturamento'])}** • "
                f"Meta **{_fmt_pct(reg['pct_meta'])}**"
            )
            with st.expander(cabecalho_reg, expanded=True):
                eqs_ord = _ordenar_lista_equipes(reg["equipes"], ordenar_por, ordem_desc, eh_fat=eh_cadastro)
                df_reg = _montar_dataframe_equipes(eqs_ord, incluir_regional=False, eh_fat=eh_cadastro)
                st.dataframe(
                    df_reg,
                    hide_index=True,
                    width="stretch",
                    column_config=col_cfg,
                )
    else:
        eqs_flat_ord = _ordenar_lista_equipes(dados["equipes"], ordenar_por, ordem_desc, eh_fat=eh_cadastro)
        df_flat = _montar_dataframe_equipes(eqs_flat_ord, incluir_regional=True, eh_fat=eh_cadastro)
        st.dataframe(
            df_flat,
            hide_index=True,
            width="stretch",
            height=540,
            column_config=col_cfg,
        )

    # 5. Barra de Ações Rápidas (WhatsApp + PDF A4 Paisagem)
    st.divider()
    st.subheader("📤 Compartilhar & Exportar Relatórios")
    texto_wpp = gerar_resumo_whatsapp(
        dados,
        filtros=filtros_ativos,
        metas_config=metas_cfg,
        nome_contrato="CADASTRO & VISTORIA SERGIPE" if eh_cadastro else "CORTE SERGIPE",
        nome_sistema="Bot Cadastro Sergipe" if eh_cadastro else "Bot Corte Sergipe",
        tipo_meta=tipo_meta,
    )
    pdf_a4_bytes = gerar_pdf_a4_paisagem(
        dados,
        filtros=filtros_ativos,
        metas_config=metas_cfg,
        nome_sistema="BOT CADASTRO SERGIPE" if eh_cadastro else "BOT CORTE SERGIPE",
        titulo_contrato="Contrato Cadastro & Vistoria" if eh_cadastro else "Contrato Corte & Religacao",
        tipo_meta=tipo_meta,
    )

    slug_ciclo = _slug_arquivo(str(dados["ciclo_selecionado"]))
    eh_eq_unica = dados.get("detalhes_equipe_unica") is not None
    sufixo_eq = (
        f"_{_slug_arquivo(dados['detalhes_equipe_unica']['nome_equipe'])[:24]}"
        if eh_eq_unica
        else ""
    )

    a1, a2 = st.columns([1.2, 1.2])
    with a1:
        _renderizar_botao_copiar_whatsapp(texto_wpp)
    with a2:
        st.download_button(
            label="📄 Exportar PDF A4 (Paisagem)",
            data=pdf_a4_bytes,
            file_name=f"producao_{'cadastro_' if eh_cadastro else ''}a4_{slug_ciclo}{sufixo_eq}.pdf",
            mime="application/pdf",
            width="stretch",
        )

    renderizar_envio_whatsapp(texto_wpp)
    with st.expander("👁️ Visualizar texto do Resumo WhatsApp", expanded=False):
        st.code(texto_wpp, language="markdown")

    if dia:
        st.caption("Selecione todos os dias para ver o resumo executivo do ciclo.")
        return
    renderizar_bloco_resumo_executivo_corte(
        caminho_banco=caminho_banco,
        ciclo_sel=ciclo_escolhido,
        config_atual=config_atual,
        contrato_id=contrato_id,
    )
