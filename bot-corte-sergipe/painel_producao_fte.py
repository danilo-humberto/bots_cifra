"""Visão operacional `📊 Produção & Metas` dedicada ao contrato FTE & Recadastro (Fase 9).

Implementa:
- Alerta proativo para Agentes Fora da Lista (`vw_agentes_fte_fora_lista`) com ações diretas
  na interface: Vincular como Alias a um agente oficial ou Cadastrar Novo Agente (Regional + Equipe),
  persistindo imediatamente no DuckDB e recalculando os números na hora.
- Filtros combinados em tempo real: Período (Data Início / Data Fim), Arquivo carregado,
  Regional (Sul / Norte / Metropolitana), Múltiplas Equipes, Classificação (5 categorias),
  Município, Busca de Agente e opção "Ocultar zerados".
- 6 cartões KPI executivos clicáveis alinhados ao HTML (Total, Vendas + Conv.%, Ausente,
  Recusa, Fraude, Outros) com aviso discreto para métricas ausentes (Faturamento R$ e SLA).
- Tabela hierárquica Regional -> Equipe -> Agente (e Lista Única) com ordenação por qualquer
  coluna, meta editável por agente, meta proporcional automática por equipe, barra visual de
  progresso e municípios de atuação coalescidos.
- Exportação operacional completa: Copiar Resumo WhatsApp (1 clique), CSV de produção,
  PDF Mobile (120x215mm, 1 página para equipe única) e PDF A4 Paisagem.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from banco_fte import (
    BANCO_FTE_PADRAO_PATH,
    consultar_painel_producao_fte,
    listar_agentes_fte,
    obter_opcoes_filtros_painel_fte,
    salvar_agente_fte,
    vincular_alias_agente_fte,
)
from config import META_AGENTE_FTE_PADRAO, salvar_config_fte
from contratos import CONTRATO_FTE, mensagem_capacidade_ausente
from relatorios_painel_fte import (
    gerar_csv_producao_fte,
    gerar_pdf_a4_paisagem_fte,
    gerar_pdf_mobile_fte,
    gerar_resumo_whatsapp_fte,
)

OPCOES_ORDENACAO_FTE: dict[str, tuple[str, str]] = {
    "total": ("Total", "total"),
    "vendas": ("Vendas", "vendas"),
    "taxa_conversao_pct": ("Conv.%", "taxa_conversao_pct"),
    "ausente": ("Ausente", "ausente"),
    "recusa": ("Recusa", "recusa"),
    "fraude": ("Fraude", "fraude"),
    "outros": ("Outros", "outros"),
    "pct_meta": ("Progresso Meta %", "pct_meta"),
    "nome": ("Nome", "nome"),
}

_ROTULOS_CLASSIFICACAO: dict[str, str] = {
    "VENDAS": "🟢 Vendas (Se Liga - Recadastro)",
    "AUSENTE": "🟠 Ausente",
    "RECUSA": "🔴 Recusa",
    "FRAUDE": "🟣 Fraude",
    "OUTROS": "🔵 Outros",
}


def _fmt_int(valor: int | float) -> str:
    return f"{int(round(valor)):,}".replace(",", ".")


def _fmt_pct(valor: float | None) -> str:
    if valor is None:
        return "N/D"
    return f"{float(valor):.1f}%".replace(".", ",")


def _slug_arquivo(texto: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", texto).strip("_").lower() or "geral"


# -----------------------------------------------------------------------------
# Funções puras de ordenação (Regional -> Equipe -> Agente)
# -----------------------------------------------------------------------------
def ordenar_agentes_fte(
    agentes: list[dict[str, Any]],
    campo: str,
    decrescente: bool,
) -> list[dict[str, Any]]:
    """Ordena lista de agentes por qualquer coluna da tabela FTE."""

    def _chave(item: dict[str, Any]) -> Any:
        if campo == "nome":
            return str(item.get("nome") or "").casefold()
        val = item.get(campo)
        if val is None:
            return float("-inf") if decrescente else float("inf")
        return float(val)

    return sorted(agentes, key=_chave, reverse=decrescente)


def ordenar_equipes_fte(
    equipes: list[dict[str, Any]],
    campo: str,
    decrescente: bool,
) -> list[dict[str, Any]]:
    """Ordena equipes dentro de uma regional preservando 'SEM CADASTRO' ao final quando aplicável."""
    campo_eq = "equipe" if campo == "nome" else campo

    def _chave(item: dict[str, Any]) -> Any:
        if campo_eq == "equipe":
            return str(item.get("equipe") or "").casefold()
        val = item.get(campo_eq)
        if val is None:
            return float("-inf") if decrescente else float("inf")
        return float(val)

    ordenadas = sorted(equipes, key=_chave, reverse=decrescente)
    cadastradas = [e for e in ordenadas if not e.get("eh_sem_cadastro")]
    sem_cad = [e for e in ordenadas if e.get("eh_sem_cadastro")]
    return cadastradas + sem_cad


def ordenar_regionais_fte(
    regionais: list[dict[str, Any]],
    campo: str,
    decrescente: bool,
) -> list[dict[str, Any]]:
    """Ordena regionais pelo indicador selecionado mantendo 'SEM CADASTRO' ao final."""
    campo_reg = "regional" if campo == "nome" else campo

    def _chave(item: dict[str, Any]) -> Any:
        if campo_reg == "regional":
            return str(item.get("regional") or "").casefold()
        val = item.get(campo_reg)
        if val is None:
            return float("-inf") if decrescente else float("inf")
        return float(val)

    ordenadas = sorted(regionais, key=_chave, reverse=decrescente)
    cadastradas = [r for r in ordenadas if not r.get("eh_sem_cadastro")]
    sem_cad = [r for r in ordenadas if r.get("eh_sem_cadastro")]
    return cadastradas + sem_cad


# -----------------------------------------------------------------------------
# Componentes Visuais
# -----------------------------------------------------------------------------
def _renderizar_botao_copiar_whatsapp_fte(texto: str) -> None:
    """Botão de 1 clique que copia o resumo estruturado FTE para o WhatsApp."""
    texto_js = json.dumps(texto)
    html = f"""
    <style>html, body {{ margin: 0; padding: 0; overflow: hidden; }}</style>
    <div style="display:flex;align-items:center;gap:8px;margin:0;padding:0;">
      <button id="btn-copy-wpp-fte" onclick="copiarResumoWppFte()" style="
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
      const textoWppFte = {texto_js};
      async function copiarResumoWppFte() {{
        const btn = document.getElementById('btn-copy-wpp-fte');
        try {{
          await navigator.clipboard.writeText(textoWppFte);
          btn.innerText = '✅ Resumo copiado!';
          btn.style.background = '#166534';
        }} catch (e) {{
          const ta = document.createElement('textarea');
          ta.value = textoWppFte;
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


def _renderizar_alerta_agentes_fora_lista_fte(
    caminho_banco: Path,
    agentes_fora_lista: list[dict[str, Any]],
    opcoes_filtros: dict[str, Any],
    on_banco_atualizado: Callable[[Path], None],
) -> None:
    """Alerta proativo no topo com vínculo rápido de Alias ou Cadastro de Novo Agente."""
    if not agentes_fora_lista:
        return

    qtd = len(agentes_fora_lista)
    total_vis_fora = sum(int(item.get("total_registros", 0)) for item in agentes_fora_lista)
    amostra = ", ".join(
        f"`{item['agente_original']}` ({_fmt_int(item['total_registros'])} vis.)"
        for item in agentes_fora_lista[:4]
    )
    if qtd > 4:
        amostra += f" e +{qtd - 4}"

    st.warning(
        f"⚠️ **Agentes Fora da Lista (`vw_agentes_fte_fora_lista`):** "
        f"**{qtd}** nome(s) com **{_fmt_int(total_vis_fora)}** visita(s) ainda não estão "
        f"vinculados a um agente oficial: {amostra}."
    )

    agentes_cadastrados = listar_agentes_fte(caminho_banco)
    nomes_fora = [item["agente_original"] for item in agentes_fora_lista]

    with st.expander(
        "🛠️ Resolver agentes fora da lista (Vincular como Alias ou Cadastrar Novo Agente)",
        expanded=False,
    ):
        tab_alias, tab_novo = st.tabs(["🔗 Vincular como Alias", "➕ Cadastrar Novo Agente"])

        with tab_alias:
            if not agentes_cadastrados:
                st.info("Cadastre primeiro um agente oficial na aba ao lado.")
            else:
                opcoes_oficiais = {
                    f"{ag['nome_oficial']} ({ag['equipe']} • {ag['regional']})": ag["nome_oficial"]
                    for ag in agentes_cadastrados
                }
                c_a1, c_a2, c_a3 = st.columns([1.2, 1.6, 0.8])
                with c_a1:
                    fora_alias_sel = st.selectbox(
                        "Nome encontrado na planilha",
                        options=nomes_fora,
                        key="fte_painel_fora_alias_nome",
                    )
                with c_a2:
                    destino_label = st.selectbox(
                        "Vincular ao agente oficial",
                        options=list(opcoes_oficiais.keys()),
                        key="fte_painel_fora_alias_destino",
                    )
                with c_a3:
                    st.markdown("<br>", unsafe_allow_html=True)
                    if st.button(
                        "🔗 Vincular Alias",
                        type="primary",
                        width="stretch",
                        key="fte_painel_btn_vincular_alias",
                    ):
                        try:
                            res_al = vincular_alias_agente_fte(
                                opcoes_oficiais[destino_label],
                                fora_alias_sel,
                                caminho_banco=caminho_banco,
                            )
                        except Exception as exc:
                            st.error(f"Não foi possível vincular alias: {exc}")
                        else:
                            on_banco_atualizado(caminho_banco)
                            st.success(
                                f"`{res_al['alias_adicionado']}` vinculado como alias de "
                                f"**{res_al['nome_oficial']}** ({res_al['equipe']})!"
                            )
                            st.rerun()

        with tab_novo:
            regionais_cadastradas = [
                r
                for r in (opcoes_filtros.get("regionais") or [])
                if r != "SEM CADASTRO"
            ] or ["REGIONAL SUL", "REGIONAL NORTE", "REGIONAL METROPOLITANA"]
            eq_por_reg = opcoes_filtros.get("equipes_por_regional") or {}

            fora_novo_sel = st.selectbox(
                "Nome encontrado na planilha",
                options=nomes_fora,
                key="fte_painel_fora_novo_sel",
            )
            c_n1, c_n2 = st.columns(2)
            with c_n1:
                reg_opcoes = regionais_cadastradas + ["Outra regional..."]
                reg_sel = st.selectbox(
                    "Regional *",
                    options=reg_opcoes,
                    key="fte_painel_fora_novo_reg_sel",
                )
                reg_final = (
                    st.text_input(
                        "Informe o nome da nova regional *",
                        placeholder="Ex.: REGIONAL CENTRO",
                        key="fte_painel_fora_novo_reg_txt",
                    )
                    if reg_sel == "Outra regional..."
                    else reg_sel
                )
            with c_n2:
                eqs_da_reg = [
                    e for e in (eq_por_reg.get(reg_sel, []) if reg_sel != "Outra regional..." else [])
                    if e != "SEM CADASTRO"
                ]
                eq_opcoes = eqs_da_reg + ["Nova equipe..."]
                eq_sel = st.selectbox(
                    "Equipe *",
                    options=eq_opcoes,
                    key="fte_painel_fora_novo_eq_sel",
                )
                eq_final = (
                    st.text_input(
                        "Informe o nome da nova equipe *",
                        placeholder="Ex.: Aracaju Equipe 1",
                        key="fte_painel_fora_novo_eq_txt",
                    )
                    if eq_sel == "Nova equipe..."
                    else eq_sel
                )

            nome_oficial_in = st.text_input(
                "Nome oficial do agente *",
                value=fora_novo_sel,
                key="fte_painel_fora_novo_nome_oficial",
            )

            if st.button(
                "💾 Cadastrar Novo Agente no DuckDB",
                type="primary",
                key="fte_painel_btn_cadastrar_novo_agente",
            ):
                try:
                    aliases_iniciais = (
                        [fora_novo_sel]
                        if fora_novo_sel.strip().upper() != nome_oficial_in.strip().upper()
                        else []
                    )
                    res_novo = salvar_agente_fte(
                        nome_oficial=nome_oficial_in,
                        regional=reg_final,
                        equipe=eq_final,
                        aliases=aliases_iniciais,
                        caminho_banco=caminho_banco,
                    )
                except Exception as exc:
                    st.error(f"Não foi possível cadastrar o agente: {exc}")
                else:
                    on_banco_atualizado(caminho_banco)
                    st.success(
                        f"Agente **{res_novo['nome_oficial']}** cadastrado em "
                        f"**{res_novo['regional']} / {res_novo['equipe']}**!"
                    )
                    st.rerun()


def _montar_dataframe_agentes_fte(
    agentes: list[dict[str, Any]],
    *,
    incluir_hierarquia: bool,
) -> pd.DataFrame:
    linhas: list[dict[str, Any]] = []
    for ag in agentes:
        cadastrado = bool(ag.get("agente_cadastrado", True))
        if not cadastrado:
            status_txt = "⚠️ Fora da lista"
        elif ag["bateu_meta"]:
            status_txt = "✅ Bateu"
        else:
            status_txt = f"⏳ Falta {_fmt_int(ag['saldo_meta'])}"

        row: dict[str, Any] = {}
        if incluir_hierarquia:
            row["Regional"] = ag["regional"]
            row["Equipe"] = ag["equipe"]
        row.update(
            {
                "Nome": ag["nome"],
                "Vendas": ag["vendas"],
                "Ausente": ag["ausente"],
                "Recusa": ag["recusa"],
                "Fraude": ag["fraude"],
                "Outros": ag["outros"],
                "Conv.%": ag["taxa_conversao_pct"],
                "Total": ag["total"],
                "Meta": ag["meta"],
                "Progresso Meta": min(100.0, float(ag["pct_meta"])) if cadastrado else 0.0,
                "% Meta": ag["pct_meta"] if cadastrado else 0.0,
                "Municípios": ag.get("municipios_str") or "—",
                "Status Meta": status_txt,
            }
        )
        linhas.append(row)
    return pd.DataFrame(linhas)


def _column_config_tabela_fte() -> dict[str, Any]:
    return {
        "Regional": st.column_config.TextColumn("Regional", width="small"),
        "Equipe": st.column_config.TextColumn("Equipe", width="medium"),
        "Nome": st.column_config.TextColumn("Nome", width="medium"),
        "Vendas": st.column_config.NumberColumn("Vendas", format="%d"),
        "Ausente": st.column_config.NumberColumn("Ausente", format="%d"),
        "Recusa": st.column_config.NumberColumn("Recusa", format="%d"),
        "Fraude": st.column_config.NumberColumn("Fraude", format="%d"),
        "Outros": st.column_config.NumberColumn("Outros", format="%d"),
        "Conv.%": st.column_config.NumberColumn("Conv.%", format="%.1f%%"),
        "Total": st.column_config.NumberColumn("Total", format="%d"),
        "Meta": st.column_config.NumberColumn("Meta", format="%d"),
        "Progresso Meta": st.column_config.ProgressColumn(
            "Progresso Meta",
            help="Barra visual em relação à meta individual do agente (limitada a 100% na barra; valor exato em % Meta).",
            min_value=0.0,
            max_value=100.0,
            format="%.1f%%",
        ),
        "% Meta": st.column_config.NumberColumn("% Meta", format="%.1f%%"),
        "Municípios": st.column_config.TextColumn("Municípios", width="medium"),
        "Status Meta": st.column_config.TextColumn("Status Meta", width="small"),
    }


# -----------------------------------------------------------------------------
# Renderização Principal da Visão `📊 Produção & Metas` (FTE & Recadastro)
# -----------------------------------------------------------------------------
def renderizar_view_producao_metas_fte(
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    config_fte: dict[str, Any],
    *,
    on_abrir_configuracoes: Callable[[], None],
    on_banco_atualizado: Callable[[Path], None],
    on_config_atualizada: Callable[[dict[str, Any]], None],
) -> None:
    """Renderiza a visão `📊 Produção & Metas` completa para FTE & Recadastro."""
    st.title("📊 Produção & Metas — FTE & Recadastro")
    st.caption(
        "Painel tático hierárquico (Regional → Equipe → Agente) lendo diretamente "
        "`vw_visitas_fte_enriquecida` (DuckDB local • 100% LGPD-safe)."
    )

    destino = caminho_banco or BANCO_FTE_PADRAO_PATH
    if resumo is None or int(resumo.get("total_visitas", 0)) == 0:
        st.info(
            "A base de visitas do contrato **FTE & Recadastro** ainda está vazia. "
            "Acesse **Painel & Configurações** para importar os arquivos CSV/Excel."
        )
        if st.button("⚙️ Abrir Painel & Configurações", type="primary", key="fte_painel_btn_ir_config"):
            on_abrir_configuracoes()
        return

    # Estado inicial de ordenação e KPI clicável
    if "fte_painel_ordenar_por" not in st.session_state:
        st.session_state["fte_painel_ordenar_por"] = "total"
    if "fte_painel_ordem_desc" not in st.session_state:
        st.session_state["fte_painel_ordem_desc"] = True
    if "fte_painel_kpi_ativo" not in st.session_state:
        st.session_state["fte_painel_kpi_ativo"] = "total"

    opcoes = obter_opcoes_filtros_painel_fte(destino)
    d_min_iso = opcoes.get("data_min")
    d_max_iso = opcoes.get("data_max")
    d_min_obj = date.fromisoformat(d_min_iso) if d_min_iso else date.today()
    d_max_obj = date.fromisoformat(d_max_iso) if d_max_iso else d_min_obj

    # Inicializar datas e meta com segurança
    if "fte_painel_data_inicio" not in st.session_state:
        st.session_state["fte_painel_data_inicio"] = d_min_obj
    else:
        di_s = st.session_state["fte_painel_data_inicio"]
        if di_s < d_min_obj or di_s > d_max_obj:
            st.session_state["fte_painel_data_inicio"] = d_min_obj

    if "fte_painel_data_fim" not in st.session_state:
        st.session_state["fte_painel_data_fim"] = d_max_obj
    else:
        df_s = st.session_state["fte_painel_data_fim"]
        if df_s < d_min_obj or df_s > d_max_obj:
            st.session_state["fte_painel_data_fim"] = d_max_obj

    meta_cfg = int(config_fte.get("meta_por_agente", META_AGENTE_FTE_PADRAO))
    if "fte_painel_meta_agente" not in st.session_state:
        st.session_state["fte_painel_meta_agente"] = meta_cfg

    # Consulta inicial rápida para alimentar alerta proativo no topo (ou consultar após filtros)
    with st.container(border=True):
        f1, f2, f3, f4, f5 = st.columns([1.0, 1.0, 1.5, 0.9, 0.8])
        with f1:
            data_ini_sel = st.date_input(
                "Data Início",
                min_value=d_min_obj,
                max_value=d_max_obj,
                format="DD/MM/YYYY",
                key="fte_painel_data_inicio",
            )
        with f2:
            data_fim_sel = st.date_input(
                "Data Fim",
                min_value=d_min_obj,
                max_value=d_max_obj,
                format="DD/MM/YYYY",
                key="fte_painel_data_fim",
            )
        with f3:
            arquivos_sel = st.multiselect(
                "Arquivo carregado",
                options=opcoes["nomes_arquivos"],
                placeholder="Todos os arquivos",
                key="fte_painel_arquivos",
            )
        with f4:
            meta_input = st.number_input(
                "Meta / Agente",
                min_value=0,
                max_value=100000,
                step=5,
                key="fte_painel_meta_agente",
            )
        with f5:
            st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
            if st.button(
                "💾 Salvar meta",
                width="stretch",
                help="Grava esta meta em config_fte.json para uso em todo o sistema.",
                key="fte_painel_btn_salvar_meta",
            ):
                nova_cfg = salvar_config_fte(
                    {
                        **config_fte,
                        "meta_por_agente": int(meta_input),
                    }
                )
                on_config_atualizada(nova_cfg)
                st.toast(f"Meta salva em config_fte.json: {_fmt_int(meta_input)} visitas/agente!")

        # Linha 2: Regional, Equipes, Classificação, Município
        f6, f7, f8, f9 = st.columns([1.1, 1.3, 1.3, 1.3])
        with f6:
            regionais_sel = st.multiselect(
                "Regional",
                options=opcoes["regionais"],
                placeholder="Todas as regionais",
                key="fte_painel_regionais",
            )
        with f7:
            eq_por_reg = opcoes.get("equipes_por_regional") or {}
            if regionais_sel:
                opcoes_equipes = sorted({e for r in regionais_sel for e in eq_por_reg.get(r, [])})
            else:
                opcoes_equipes = opcoes["equipes"]
            equipes_atual_ss = [
                e for e in st.session_state.get("fte_painel_equipes", []) if e in opcoes_equipes
            ]
            if equipes_atual_ss != st.session_state.get("fte_painel_equipes", []):
                st.session_state["fte_painel_equipes"] = equipes_atual_ss

            equipes_sel = st.multiselect(
                "Equipes",
                options=opcoes_equipes,
                placeholder="Todas as equipes",
                key="fte_painel_equipes",
            )
        with f8:
            classificacoes_sel = st.multiselect(
                "Classificação",
                options=opcoes["classificacoes"],
                format_func=lambda c: _ROTULOS_CLASSIFICACAO.get(c, c),
                placeholder="Todas as 5 categorias",
                key="fte_painel_classificacoes",
            )
        with f9:
            municipios_sel = st.multiselect(
                "Município",
                options=opcoes["municipios"],
                placeholder="Todos os municípios",
                key="fte_painel_municipios",
            )

        # Linha 3: Busca, Ocultar zerados, Ordenar por, Direção, Visualização
        c_opt1, c_opt2, c_opt3, c_opt4, c_opt5 = st.columns([1.3, 0.9, 1.0, 0.9, 1.1])
        with c_opt1:
            busca_agente = st.text_input(
                "Buscar agente ou equipe",
                placeholder="Ex.: RUAN, JULIANA, Lagarto...",
                key="fte_painel_busca",
            )
        with c_opt2:
            st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
            ocultar_zerados = st.checkbox(
                "Ocultar zerados",
                value=False,
                key="fte_painel_ocultar_zerados",
            )
        with c_opt3:
            ordenar_por = st.selectbox(
                "Ordenar por",
                options=list(OPCOES_ORDENACAO_FTE.keys()),
                format_func=lambda k: OPCOES_ORDENACAO_FTE[k][0],
                key="fte_painel_ordenar_por",
            )
        with c_opt4:
            ordem_desc = st.radio(
                "Direção",
                options=[True, False],
                format_func=lambda d: "Maior → Menor" if d else "Menor → Maior",
                horizontal=True,
                key="fte_painel_ordem_desc",
            )
        with c_opt5:
            modo_visao = st.radio(
                "Visualização",
                options=["hierarquica", "unificada"],
                format_func=lambda m: "Regional → Equipe → Agente" if m == "hierarquica" else "Lista Única",
                horizontal=True,
                key="fte_painel_modo_visao",
            )

    di_iso = data_ini_sel.isoformat() if isinstance(data_ini_sel, date) else str(data_ini_sel)
    df_iso = data_fim_sel.isoformat() if isinstance(data_fim_sel, date) else str(data_fim_sel)
    if di_iso > df_iso:
        st.warning(
            f"Data inicial ({data_ini_sel.strftime('%d/%m/%Y')}) é posterior à data final "
            f"({data_fim_sel.strftime('%d/%m/%Y')}). Ajustando o fim do período para o mesmo dia."
        )
        df_iso = di_iso

    dados = consultar_painel_producao_fte(
        destino,
        data_inicio=di_iso,
        data_fim=df_iso,
        arquivos=arquivos_sel or None,
        regionais=regionais_sel or None,
        equipes=equipes_sel or None,
        classificacoes=classificacoes_sel or None,
        municipios=municipios_sel or None,
        busca_agente=busca_agente.strip() or None,
        meta_por_agente=int(meta_input),
        ocultar_zerados=ocultar_zerados,
    )

    # 1. Alerta Proativo no Topo para Agentes Fora da Lista (com ações diretas)
    _renderizar_alerta_agentes_fora_lista_fte(
        caminho_banco=destino,
        agentes_fora_lista=dados.get("agentes_fora_lista") or [],
        opcoes_filtros=opcoes,
        on_banco_atualizado=on_banco_atualizado,
    )

    kpis = dados["kpis"]
    filtros_ativos = {
        "arquivos": arquivos_sel,
        "regionais": regionais_sel,
        "equipes": equipes_sel,
        "classificacoes": classificacoes_sel,
        "municipios": municipios_sel,
        "busca_agente": busca_agente.strip(),
        "ocultar_zerados": ocultar_zerados,
    }

    # 2. 6 Cartões KPI Executivos Clicáveis alinhados ao PAINEL FTE HTML
    st.markdown(
        """
        <style>
        .st-key-fte_kpi_grid_producao [data-testid="stButton"] button {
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
        .st-key-fte_kpi_grid_producao [data-testid="stButton"] button:hover {
            transform: translateY(-2px);
        }
        .st-key-fte_kpi_grid_producao [data-testid="stButton"] button > div,
        .st-key-fte_kpi_grid_producao [data-testid="stButton"] button [data-testid="stMarkdownContainer"] {
            width: 100% !important;
            max-width: 100% !important;
            display: block !important;
            text-align: left !important;
            overflow: visible !important;
            text-overflow: unset !important;
            white-space: normal !important;
        }
        .st-key-fte_kpi_grid_producao [data-testid="stButton"] button p {
            width: 100% !important;
            margin: 0 !important;
            text-align: left !important;
            line-height: 1.35 !important;
            font-size: 0.92rem !important;
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: unset !important;
        }
        .st-key-fte_kpi_grid_producao [data-testid="stButton"] button p strong {
            display: block !important;
            width: 100% !important;
            text-align: left !important;
            font-size: 1.85rem !important;
            font-weight: 700 !important;
            line-height: 1.2 !important;
            margin: 6px 0 4px 0 !important;
            letter-spacing: -0.02em;
        }
        .st-key-fte_kpi_card_total button { border-left-color: #3B82F6 !important; }
        .st-key-fte_kpi_card_vendas button { border-left-color: #16A34A !important; }
        .st-key-fte_kpi_card_ausente button { border-left-color: #EA580C !important; }
        .st-key-fte_kpi_card_recusa button { border-left-color: #DC2626 !important; }
        .st-key-fte_kpi_card_fraude button { border-left-color: #7C3AED !important; }
        .st-key-fte_kpi_card_outros button { border-left-color: #2563EB !important; }
        </style>
        <p style="font-size:0.875rem;opacity:0.75;margin:0;">
            Clique em qualquer cartão KPI abaixo para ordenar a tabela por essa classificação/indicador:
        </p>
        """,
        unsafe_allow_html=True,
    )

    kpi_specs = [
        (
            "total",
            "📋 Total",
            _fmt_int(kpis["total"]),
            f"{kpis['agentes_ativos']}/{kpis['agentes_cadastrados']} ativos • Meta geral {_fmt_pct(kpis['pct_meta_geral'])}",
        ),
        (
            "vendas",
            "🟢 Vendas (Se Liga - Recadastro)",
            _fmt_int(kpis["vendas"]),
            f"Conversão: {_fmt_pct(kpis['taxa_conversao_pct'])} • {kpis['agentes_bateram_meta']} na meta",
        ),
        (
            "ausente",
            "🟠 Ausente",
            _fmt_int(kpis["ausente"]),
            f"{_fmt_pct(kpis['pct_ausente'])} do total",
        ),
        (
            "recusa",
            "🔴 Recusa",
            _fmt_int(kpis["recusa"]),
            f"{_fmt_pct(kpis['pct_recusa'])} do total",
        ),
        (
            "fraude",
            "🟣 Fraude",
            _fmt_int(kpis["fraude"]),
            f"{_fmt_pct(kpis['pct_fraude'])} do total",
        ),
        (
            "outros",
            "🔵 Outros",
            _fmt_int(kpis["outros"]),
            f"{_fmt_pct(kpis['pct_outros'])} do total",
        ),
    ]

    def _selecionar_kpi_fte(chave: str) -> None:
        st.session_state["fte_painel_kpi_ativo"] = chave
        st.session_state["fte_painel_ordenar_por"] = chave
        st.session_state["fte_painel_ordem_desc"] = True

    with st.container(key="fte_kpi_grid_producao"):
        for linha_kpis in (kpi_specs[:3], kpi_specs[3:]):
            cols_kpi = st.columns(3, gap="medium")
            for col, (chave_kpi, rotulo, valor_str, sub_str) in zip(cols_kpi, linha_kpis):
                ativo = st.session_state.get("fte_painel_kpi_ativo") == chave_kpi
                with col:
                    st.button(
                        f"{rotulo} **{valor_str}** {sub_str}",
                        key=f"fte_kpi_card_{chave_kpi}",
                        type="primary" if ativo else "secondary",
                        width="stretch",
                        wrap=True,
                        on_click=_selecionar_kpi_fte,
                        args=(chave_kpi,),
                    )

    # Aviso discreto e amigável sobre métricas ausentes na base FTE (Faturamento e SLA)
    st.caption(
        "ℹ️ **Indicadores da base FTE & Recadastro:** exibe as 5 classificações oficiais e Conversão %. "
        "Faturamento (R$) e Controle de SLA não constam na base deste contrato."
    )
    with st.expander("Detalhes sobre indicadores não aplicáveis a este contrato", expanded=False):
        msg_fat = mensagem_capacidade_ausente(CONTRATO_FTE, "tem_faturamento")
        msg_sla = mensagem_capacidade_ausente(CONTRATO_FTE, "tem_sla")
        if msg_fat:
            st.markdown(f"- {msg_fat}")
        if msg_sla:
            st.markdown(f"- {msg_sla}")

    if not dados["agentes"]:
        st.info("Nenhum agente ou registro encontrado para a combinação de filtros selecionada.")
        return

    # 3. Tabela Hierárquica (Regional -> Equipe -> Agente) ou Lista Única
    st.divider()
    st.subheader(
        f"📋 Produção por {'Regional → Equipe → Agente' if modo_visao == 'hierarquica' else 'Agente'} "
        f"({kpis['agentes_exibidos']} agente(s) • Meta individual: {_fmt_int(meta_input)} visitas)"
    )

    col_cfg = _column_config_tabela_fte()

    if modo_visao == "hierarquica":
        regionais_ord = ordenar_regionais_fte(dados["regionais"], ordenar_por, ordem_desc)
        for reg in regionais_ord:
            eh_sem_cad = bool(reg.get("eh_sem_cadastro"))
            icone_reg = "⚠️" if eh_sem_cad else "🗺️"
            meta_reg_str = (
                f"Meta **{_fmt_pct(reg['pct_meta'])}** ({reg['agentes_bateram_meta']}/{reg['agentes_cadastrados']} na meta)"
                if not eh_sem_cad
                else "Aguardando vínculo/cadastro"
            )
            cabecalho_reg = (
                f"{icone_reg} **{reg['regional']}** — "
                f"{reg['total_equipes']} eq. • "
                f"**{_fmt_int(reg['total'])}** visitas • "
                f"Vendas **{_fmt_int(reg['vendas'])}** ({_fmt_pct(reg['taxa_conversao_pct'])}) • "
                f"{meta_reg_str}"
            )
            with st.expander(cabecalho_reg, expanded=True):
                eqs_ord = ordenar_equipes_fte(reg["equipes"], ordenar_por, ordem_desc)
                for eq in eqs_ord:
                    with st.container(border=True):
                        c_eq_tit, c_eq_prog = st.columns([2.2, 1.2])
                        with c_eq_tit:
                            st.markdown(
                                f"**👥 {eq['equipe']}** &nbsp;|&nbsp; "
                                f"Municípios: `{eq['municipios_str']}`"
                            )
                            st.caption(
                                f"Total: **{_fmt_int(eq['total'])}** • "
                                f"🟢 Vendas: **{_fmt_int(eq['vendas'])}** ({_fmt_pct(eq['taxa_conversao_pct'])}) • "
                                f"🟠 Ausente: **{_fmt_int(eq['ausente'])}** • "
                                f"🔴 Recusa: **{_fmt_int(eq['recusa'])}** • "
                                f"🟣 Fraude: **{_fmt_int(eq['fraude'])}** • "
                                f"🔵 Outros: **{_fmt_int(eq['outros'])}**"
                            )
                        with c_eq_prog:
                            if not eq.get("eh_sem_cadastro"):
                                st.progress(
                                    min(1.0, max(0.0, float(eq["pct_meta"]) / 100.0)),
                                    text=(
                                        f"Meta equipe: {_fmt_int(eq['total'])} / {_fmt_int(eq['meta_equipe'])} "
                                        f"({_fmt_pct(eq['pct_meta'])}) • "
                                        f"{eq['agentes_bateram_meta']}/{eq['agentes_cadastrados']} na meta"
                                    ),
                                )
                            else:
                                st.caption("⚠️ Sem meta proporcional (nomes ainda não cadastrados)")

                        ags_ord = ordenar_agentes_fte(eq["agentes"], ordenar_por, ordem_desc)
                        df_eq = _montar_dataframe_agentes_fte(ags_ord, incluir_hierarquia=False)
                        st.dataframe(
                            df_eq,
                            hide_index=True,
                            width="stretch",
                            column_config=col_cfg,
                        )
    else:
        ags_flat_ord = ordenar_agentes_fte(dados["agentes"], ordenar_por, ordem_desc)
        df_flat = _montar_dataframe_agentes_fte(ags_flat_ord, incluir_hierarquia=True)
        st.dataframe(
            df_flat,
            hide_index=True,
            width="stretch",
            height=540,
            column_config=col_cfg,
        )

    # 4. Barra de Ações Rápidas (WhatsApp + CSV + PDF Mobile + PDF A4)
    st.divider()
    st.subheader("📤 Compartilhar & Exportar Relatórios (LGPD-Safe)")
    texto_wpp = gerar_resumo_whatsapp_fte(dados, filtros=filtros_ativos)
    csv_bytes = gerar_csv_producao_fte(dados)
    pdf_mobile_bytes = gerar_pdf_mobile_fte(dados, filtros=filtros_ativos)
    pdf_a4_bytes = gerar_pdf_a4_paisagem_fte(dados, filtros=filtros_ativos)

    slug_per = _slug_arquivo(str(dados.get("periodo_label", "periodo")))
    eh_eq_unica = dados.get("detalhes_equipe_unica") is not None
    sufixo_eq = (
        f"_{_slug_arquivo(dados['detalhes_equipe_unica']['equipe'])[:24]}"
        if eh_eq_unica
        else ""
    )

    a1, a2, a3, a4 = st.columns([1.15, 1.0, 1.15, 1.05])
    with a1:
        _renderizar_botao_copiar_whatsapp_fte(texto_wpp)
    with a2:
        st.download_button(
            label="📊 Exportar CSV de Produção",
            data=csv_bytes,
            file_name=f"producao_fte_{slug_per}{sufixo_eq}.csv",
            mime="text/csv",
            width="stretch",
            key="fte_painel_dl_csv",
        )
    with a3:
        rotulo_mob = (
            "📱 PDF Mobile (120×215mm • 1 pág.)"
            if eh_eq_unica
            else "📱 Exportar PDF Mobile (120×215mm)"
        )
        st.download_button(
            label=rotulo_mob,
            data=pdf_mobile_bytes,
            file_name=f"producao_fte_mobile_{slug_per}{sufixo_eq}.pdf",
            mime="application/pdf",
            width="stretch",
            key="fte_painel_dl_pdf_mobile",
        )
    with a4:
        st.download_button(
            label="📄 Exportar PDF A4 (Paisagem)",
            data=pdf_a4_bytes,
            file_name=f"producao_fte_a4_{slug_per}{sufixo_eq}.pdf",
            mime="application/pdf",
            width="stretch",
            key="fte_painel_dl_pdf_a4",
        )

    with st.expander("👁️ Visualizar texto do Resumo WhatsApp", expanded=False):
        st.code(texto_wpp, language="markdown")
