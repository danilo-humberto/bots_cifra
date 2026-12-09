"""Visão `⚙️ Painel & Configurações` dedicada ao contrato FTE & Recadastro.

Inclui:
- Carga múltipla de arquivos CSV (`;` UTF-8 / ISO-8859-1) e Excel (`.xlsx`/`.xls`)
  nos modos Acumular ou Substituir, com deduplicação por `NRVISITA`.
- Botão dedicado para remover duplicados por `NRVISITA` e gestão de arquivos carregados.
- CRUD completo de agentes e aliases (`agentes_fte` + `agentes_fte_aliases`),
  vinculação rápida para agentes fora da lista e backup JSON compatível com o HTML.
- Configuração persistente de meta por agente em `config_fte.json` com aviso amigável
  sobre capacidades não aplicáveis (ex.: Moto/Carro, Faturamento, SLA).
- Exportação consolidada 100% LGPD-safe (`CSV` e `XLSX`) a partir de `vw_visitas_fte_enriquecida`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st

from banco_fte import (
    BANCO_FTE_PADRAO_PATH,
    carregar_arquivos_fte,
    exportar_agentes_fte_json,
    exportar_consolidado_fte_lgpd_safe,
    importar_agentes_fte_json,
    inicializar_banco_fte,
    limpar_visitas_fte,
    listar_agentes_fora_lista_fte,
    listar_agentes_fte,
    listar_arquivos_fte,
    remover_agente_fte,
    remover_arquivo_fte,
    remover_duplicados_fte,
    restaurar_agentes_padrao_fte,
    salvar_agente_fte,
    vincular_alias_agente_fte,
)
from config import META_AGENTE_FTE_PADRAO, salvar_config_fte
from contratos import (
    CONTRATO_FTE,
    mensagem_capacidade_ausente,
    obter_contrato,
    resumo_capacidades_para_ui,
)


def _fmt_int(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _renderizar_resumo_capacidades_fte() -> None:
    perfil = obter_contrato(CONTRATO_FTE)
    with st.expander("ℹ️ Capacidades e indicadores desta base (FTE & Recadastro)", expanded=False):
        col_disp, col_aus = st.columns(2)
        with col_disp:
            st.markdown("**Disponível nesta base**")
            for item in perfil.metricas_disponiveis:
                st.markdown(f"- ✅ {item}")
        with col_aus:
            st.markdown("**Não consta nesta base (comportamento amigável)**")
            for cap in resumo_capacidades_para_ui(perfil):
                if not cap["disponivel"]:
                    st.markdown(f"- ⚪ **{cap['rotulo']}:** {cap['mensagem_ausente']}")


def _renderizar_aba_banco_fte(
    caminho_banco: Path,
    resumo: dict[str, Any] | None,
    config_fte: dict[str, Any],
    on_banco_atualizado: Callable[[Path], None],
) -> None:
    st.subheader("🗄️ Carga Multi-CSV / Excel & Gestão da Base FTE")
    st.caption(
        f"Banco DuckDB isolado: `{caminho_banco.name}` • "
        "Suporta múltiplos `.csv` (`;` UTF-8 ou ISO-8859-1) e `.xlsx`/`.xls` com "
        "coalescência automática dos 3 blocos de formulário e blindagem estrita de LGPD."
    )

    _renderizar_resumo_capacidades_fte()

    col_up, col_gestao = st.columns([1.35, 1])

    with col_up:
        with st.container(border=True):
            st.markdown("#### 📥 Importar Relatórios de Recadastro")
            arquivos_up = st.file_uploader(
                "Selecione um ou vários arquivos (.csv, .xlsx, .xls)",
                type=["csv", "xlsx", "xls", "xlsm"],
                accept_multiple_files=True,
                key="fte_upload_arquivos",
            )
            c_modo, c_dedup = st.columns(2)
            with c_modo:
                modo_carga = st.radio(
                    "Modo de importação",
                    options=["acumular", "substituir"],
                    format_func=lambda m: (
                        "Acumular com arquivos atuais"
                        if m == "acumular"
                        else "Substituir visitas atuais (mantém agentes)"
                    ),
                    key="fte_modo_carga",
                )
            with c_dedup:
                dedup_auto = st.checkbox(
                    "Deduplicar automaticamente por NRVISITA",
                    value=bool(config_fte.get("deduplicar_por_nr_visita_automatico", True)),
                    key="fte_dedup_carga",
                )

            if st.button(
                "Importar arquivos para o DuckDB FTE",
                type="primary",
                width="stretch",
                disabled=not arquivos_up,
                key="fte_btn_importar",
            ):
                pares = [(arq.name, bytes(arq.getvalue())) for arq in (arquivos_up or [])]
                with st.spinner("Processando CSV/Excel, coalescendo formulários e gravando no DuckDB..."):
                    try:
                        info = carregar_arquivos_fte(
                            pares,
                            caminho_banco=caminho_banco,
                            modo=modo_carga,
                            deduplicar_nr_visita=dedup_auto,
                        )
                    except Exception as exc:
                        st.error(f"Erro ao importar arquivos FTE: {exc}")
                    else:
                        on_banco_atualizado(caminho_banco)
                        st.success(
                            f"**{info['total_arquivos']} arquivo(s)** processado(s) em **{info['duracao_segundos']}s**: "
                            f"**{_fmt_int(info['total_inseridos'])}** visita(s) inserida(s) "
                            f"({_fmt_int(info['duplicados_ignorados'])} duplicado(s) ignorado(s))."
                        )
                        st.rerun()

    with col_gestao:
        with st.container(border=True):
            st.markdown("#### 🧹 Manutenção & Deduplicação")
            total_visitas = int((resumo or {}).get("total_visitas", 0))
            st.write(
                f"Registros atuais na base: **{_fmt_int(total_visitas)}** visita(s) em "
                f"**{_fmt_int(int((resumo or {}).get('total_arquivos', 0)))}** arquivo(s)."
            )
            if st.button(
                "🧹 Remover duplicados por NRVISITA",
                width="stretch",
                disabled=total_visitas == 0,
                key="fte_btn_remover_duplicados",
            ):
                res_dedup = remover_duplicados_fte(caminho_banco)
                on_banco_atualizado(caminho_banco)
                if res_dedup["removidos"] > 0:
                    st.success(
                        f"{_fmt_int(res_dedup['removidos'])} registro(s) duplicado(s) removido(s)! "
                        f"Restam {_fmt_int(res_dedup['depois'])}."
                    )
                else:
                    st.info("Nenhum registro duplicado encontrado na base.")
                st.rerun()

            if st.button(
                "🗑️ Limpar todas as visitas (manter agentes)",
                width="stretch",
                disabled=total_visitas == 0,
                key="fte_btn_limpar_visitas",
            ):
                res_limp = limpar_visitas_fte(caminho_banco)
                on_banco_atualizado(caminho_banco)
                st.success(f"{_fmt_int(res_limp['visitas_removidas'])} visita(s) removida(s).")
                st.rerun()

            if st.button(
                "🛠️ Garantir inicialização do banco FTE",
                width="stretch",
                key="fte_btn_init_banco",
            ):
                info_init = inicializar_banco_fte(caminho_banco, popular_agentes_padrao=True)
                on_banco_atualizado(caminho_banco)
                st.success(
                    f"Banco FTE pronto com {info_init['total_agentes']} agente(s) cadastrado(s)."
                )
                st.rerun()

    # Lista de arquivos carregados
    arquivos_db = listar_arquivos_fte(caminho_banco)
    if arquivos_db:
        st.divider()
        st.markdown("#### 📂 Arquivos carregados na base")
        df_arqs = pd.DataFrame(arquivos_db)
        st.dataframe(
            df_arqs[
                [
                    "nome_arquivo",
                    "formato",
                    "encoding_detectado",
                    "total_linhas_lidas",
                    "total_registros_validos",
                    "duplicados_ignorados",
                ]
            ].rename(
                columns={
                    "nome_arquivo": "Arquivo",
                    "formato": "Formato",
                    "encoding_detectado": "Encoding",
                    "total_linhas_lidas": "Linhas lidas",
                    "total_registros_validos": "Registros ativos",
                    "duplicados_ignorados": "Duplicados ignorados",
                }
            ),
            hide_index=True,
            width="stretch",
        )
        opcoes_rem = {
            f"{a['nome_arquivo']} ({a['total_registros_validos']} reg.)": a["id_arquivo"]
            for a in arquivos_db
        }
        col_r1, col_r2 = st.columns([2, 1])
        with col_r1:
            arq_rem_label = st.selectbox(
                "Remover arquivo específico",
                options=list(opcoes_rem.keys()),
                key="fte_select_remover_arq",
            )
        with col_r2:
            st.markdown("<br>", unsafe_allow_html=True)
            if st.button("Remover arquivo selecionado", width="stretch", key="fte_btn_rem_arq"):
                remover_arquivo_fte(opcoes_rem[arq_rem_label], caminho_banco)
                on_banco_atualizado(caminho_banco)
                st.rerun()

    # Agentes fora da lista + resumo das 5 categorias
    if resumo and int(resumo.get("total_visitas", 0)) > 0:
        st.divider()
        c_cat, c_fora = st.columns(2)
        with c_cat:
            st.markdown("#### 📊 Distribuição pelas 5 Classificações Oficiais")
            cls_map = resumo.get("classificacoes", {})
            df_cls = pd.DataFrame(
                [
                    {"Classificação": k, "Visitas": int(cls_map.get(k, 0))}
                    for k in ("VENDAS", "AUSENTE", "RECUSA", "FRAUDE", "OUTROS")
                ]
            )
            st.dataframe(df_cls, hide_index=True, width="stretch")

        with c_fora:
            st.markdown("#### ⚠️ Agentes Fora da Lista")
            fora_lista = listar_agentes_fora_lista_fte(caminho_banco)
            if not fora_lista:
                st.success("100% das visitas carregadas casaram com os agentes cadastrados!")
            else:
                st.warning(
                    f"**{len(fora_lista)} agente(s)** presentes nas visitas ainda não constam "
                    "na tabela `agentes_fte` nem como alias. Vincule ou cadastre na aba **Agentes & Aliases**."
                )
                st.dataframe(
                    pd.DataFrame(fora_lista).rename(
                        columns={
                            "agente_original": "Nome no Arquivo",
                            "total_registros": "Visitas",
                            "total_vendas": "Vendas",
                            "ultima_data": "Última Data",
                        }
                    )[["Nome no Arquivo", "Visitas", "Vendas", "Última Data"]],
                    hide_index=True,
                    width="stretch",
                )


def _renderizar_aba_agentes_fte(
    caminho_banco: Path,
    on_banco_atualizado: Callable[[Path], None],
) -> None:
    st.subheader("👥 Cadastro de Agentes, Equipes, Regionais & Aliases")
    st.caption(
        "Base pré-populada com os **108 agentes, 23 equipes, 3 regionais e 5 aliases** oficiais "
        "do `PAINEL FTE - ATUALIZADO METRO.html`."
    )

    agentes = listar_agentes_fte(caminho_banco)
    fora_lista = listar_agentes_fora_lista_fte(caminho_banco)

    # Resolução rápida para agentes não cadastrados
    if fora_lista and agentes:
        with st.container(border=True):
            st.markdown("#### 🔗 Vincular Agente Fora da Lista como Alias")
            nomes_fora = [f["agente_original"] for f in fora_lista]
            nomes_oficiais = [a["nome_oficial"] for a in agentes]
            col_v1, col_v2, col_v3 = st.columns([1.2, 1.4, 0.8])
            with col_v1:
                alias_sel = st.selectbox("Nome encontrado no CSV/Excel", options=nomes_fora, key="fte_alias_fora_sel")
            with col_v2:
                destino_sel = st.selectbox("Vincular ao agente oficial", options=nomes_oficiais, key="fte_alias_dest_sel")
            with col_v3:
                st.markdown("<br>", unsafe_allow_html=True)
                if st.button("Vincular Alias", type="primary", width="stretch", key="fte_btn_vincular_alias"):
                    vincular_alias_agente_fte(destino_sel, alias_sel, caminho_banco=caminho_banco)
                    on_banco_atualizado(caminho_banco)
                    st.success(f"'{alias_sel}' vinculado como alias de '{destino_sel}'!")
                    st.rerun()

    # Filtro + Tabela de agentes
    col_f1, col_f2 = st.columns([1, 2])
    regionais_disp = ["Todas"] + sorted({a["regional"] for a in agentes})
    with col_f1:
        reg_filtro = st.selectbox("Filtrar Regional", options=regionais_disp, key="fte_filtro_reg_agentes")
    with col_f2:
        busca_ag = st.text_input(
            "Buscar agente, equipe ou alias",
            placeholder="Ex.: Lagarto, JOAO, JULIANA IDALINO",
            key="fte_busca_agentes",
        ).strip().casefold()

    agentes_filtrados = [
        a
        for a in agentes
        if (reg_filtro == "Todas" or a["regional"] == reg_filtro)
        and (
            not busca_ag
            or busca_ag in a["nome_oficial"].casefold()
            or busca_ag in a["equipe"].casefold()
            or any(busca_ag in al.casefold() for al in a["aliases"])
        )
    ]

    if agentes_filtrados:
        df_ag = pd.DataFrame(
            [
                {
                    "Regional": a["regional"],
                    "Equipe": a["equipe"],
                    "Nome Oficial": a["nome_oficial"],
                    "Aliases": ", ".join(a["aliases"]) if a["aliases"] else "—",
                    "Origem": a["origem_cadastro"],
                }
                for a in agentes_filtrados
            ]
        )
        st.dataframe(df_ag, hide_index=True, width="stretch", height=320)
    else:
        st.info("Nenhum agente encontrado para os filtros informados.")

    st.divider()

    # Formulário CRUD + Backup JSON
    col_crud, col_bkp = st.columns([1.3, 1])
    with col_crud:
        with st.container(border=True):
            st.markdown("#### ✏️ Cadastrar ou Editar Agente")
            modo_form = st.radio(
                "Ação",
                options=["novo", "editar"],
                horizontal=True,
                format_func=lambda v: "Novo agente" if v == "novo" else "Editar / remover existente",
                key="fte_crud_modo",
            )
            agente_sel_obj: dict[str, Any] | None = None
            if modo_form == "editar" and agentes:
                mapa_ag = {f"{a['nome_oficial']} ({a['equipe']})": a for a in agentes}
                chave_ed = st.selectbox("Escolha o agente", options=list(mapa_ag.keys()), key="fte_crud_sel")
                agente_sel_obj = mapa_ag[chave_ed]

            regional_in = st.text_input(
                "Regional",
                value=agente_sel_obj["regional"] if agente_sel_obj else "REGIONAL METROPOLITANA",
                key="fte_crud_regional",
            )
            equipe_in = st.text_input(
                "Equipe",
                value=agente_sel_obj["equipe"] if agente_sel_obj else "",
                key="fte_crud_equipe",
            )
            nome_in = st.text_input(
                "Nome Oficial do Agente",
                value=agente_sel_obj["nome_oficial"] if agente_sel_obj else "",
                key="fte_crud_nome",
            )
            aliases_in = st.text_input(
                "Aliases separados por vírgula (opcional)",
                value=", ".join(agente_sel_obj["aliases"]) if agente_sel_obj else "",
                key="fte_crud_aliases",
            )

            c_b1, c_b2 = st.columns(2)
            with c_b1:
                if st.button("Salvar agente", type="primary", width="stretch", key="fte_btn_salvar_agente"):
                    try:
                        lista_al = [x.strip() for x in aliases_in.split(",") if x.strip()]
                        salvar_agente_fte(
                            nome_oficial=nome_in,
                            regional=regional_in,
                            equipe=equipe_in,
                            aliases=lista_al,
                            nome_anterior_norm=(
                                agente_sel_obj["nome_oficial_norm"] if agente_sel_obj else None
                            ),
                            caminho_banco=caminho_banco,
                        )
                    except Exception as exc:
                        st.error(f"Erro ao salvar agente: {exc}")
                    else:
                        on_banco_atualizado(caminho_banco)
                        st.success("Agente salvo com sucesso!")
                        st.rerun()
            with c_b2:
                if modo_form == "editar" and agente_sel_obj is not None:
                    if st.button("Remover agente", width="stretch", key="fte_btn_remover_agente"):
                        remover_agente_fte(agente_sel_obj["nome_oficial"], caminho_banco=caminho_banco)
                        on_banco_atualizado(caminho_banco)
                        st.success("Agente removido!")
                        st.rerun()

    with col_bkp:
        with st.container(border=True):
            st.markdown("#### 💾 Backup JSON & Padrão HTML")
            st.caption("Formato 100% compatível com o `PAINEL FTE - ATUALIZADO METRO.html`.")
            json_bytes = exportar_agentes_fte_json(caminho_banco)
            st.download_button(
                label=f"⬇️ Exportar backup JSON ({len(agentes)} agentes)",
                data=json_bytes,
                file_name="backup_agentes_fte.json",
                mime="application/json",
                width="stretch",
                key="fte_btn_export_json",
            )

            arq_json = st.file_uploader(
                "Importar backup JSON de agentes",
                type=["json"],
                key="fte_upload_json_agentes",
            )
            if st.button(
                "Importar JSON de agentes",
                width="stretch",
                disabled=arq_json is None,
                key="fte_btn_import_json",
            ):
                try:
                    qtd_imp = importar_agentes_fte_json(bytes(arq_json.getvalue()), caminho_banco)
                except Exception as exc:
                    st.error(f"Erro ao importar JSON: {exc}")
                else:
                    on_banco_atualizado(caminho_banco)
                    st.success(f"{qtd_imp} agente(s) importado(s) do JSON!")
                    st.rerun()

            st.divider()
            if st.button("🔄 Restaurar 108 agentes padrão do HTML", width="stretch", key="fte_btn_restaurar_padrao"):
                qtd_rest = restaurar_agentes_padrao_fte(caminho_banco)
                on_banco_atualizado(caminho_banco)
                st.success(f"Lista padrão restaurada ({qtd_rest} agentes)!")
                st.rerun()


def _renderizar_aba_metas_fte(config_fte: dict[str, Any]) -> None:
    st.subheader("🎯 Meta Individual por Agente & Regras de Deduplicação")
    st.caption("As alterações são salvas localmente em `config_fte.json` (isolado do `config.json` do Corte).")

    msg_veiculo = mensagem_capacidade_ausente(CONTRATO_FTE, "tem_veiculo")
    if msg_veiculo:
        st.info(msg_veiculo)

    meta_atual = int(config_fte.get("meta_por_agente", META_AGENTE_FTE_PADRAO))
    dedup_atual = bool(config_fte.get("deduplicar_por_nr_visita_automatico", True))

    col1, col2 = st.columns(2)
    with col1:
        nova_meta = st.number_input(
            "Meta por agente (visitas/produção no período)",
            min_value=0,
            max_value=100000,
            step=5,
            value=meta_atual,
            key="fte_input_meta_agente",
        )
    with col2:
        st.markdown("<br>", unsafe_allow_html=True)
        novo_dedup = st.checkbox(
            "Deduplicar automaticamente por NRVISITA durante novas cargas",
            value=dedup_atual,
            key="fte_input_dedup_auto",
        )

    if st.button("Salvar configurações FTE", type="primary", key="fte_btn_salvar_config"):
        salva = salvar_config_fte(
            {
                "meta_por_agente": int(nova_meta),
                "deduplicar_por_nr_visita_automatico": bool(novo_dedup),
            }
        )
        st.session_state["config_fte"] = salva
        st.session_state["interaction_id"] = None
        st.success("Configurações salvas em `config_fte.json`!")


def _renderizar_aba_exportacao_fte(
    caminho_banco: Path,
    resumo: dict[str, Any] | None,
) -> None:
    st.subheader("⬇️ Exportação Consolidada FTE (100% LGPD-Safe)")
    st.caption(
        "Lê exclusivamente de `vw_visitas_fte_enriquecida`. CPF/CNPJ, nomes/telefones/e-mails "
        "de moradores, endereços, hidrômetros, `LIGACAO`, coordenadas GPS e observações livres "
        "nunca são incluídos nesta exportação."
    )

    if not resumo or int(resumo.get("total_visitas", 0)) == 0:
        st.info("Carregue ao menos um arquivo CSV ou Excel na aba **Banco & Cargas** para exportar.")
        return

    fmt = st.radio(
        "Formato de saída",
        options=["csv", "xlsx"],
        format_func=lambda f: "CSV (.csv com ; e UTF-8 BOM)" if f == "csv" else "Excel (.xlsx)",
        key="fte_export_formato",
    )
    if st.button("Gerar exportação LGPD-safe", type="primary", key="fte_btn_gerar_export"):
        with st.spinner(f"Gerando arquivo .{fmt} a partir da view LGPD-safe..."):
            dados_bytes = exportar_consolidado_fte_lgpd_safe(caminho_banco, formato=fmt)
            st.session_state["exportacao_fte_pronta"] = {
                "bytes": dados_bytes,
                "nome_arquivo": f"fte_recadastro_lgpd_safe.{fmt}",
                "mime": (
                    "text/csv"
                    if fmt == "csv"
                    else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                ),
            }

    exp = st.session_state.get("exportacao_fte_pronta")
    if exp is not None:
        st.download_button(
            label=f"⬇️ Baixar {exp['nome_arquivo']}",
            data=exp["bytes"],
            file_name=exp["nome_arquivo"],
            mime=exp["mime"],
            type="primary",
            key="fte_btn_download_export",
        )


def renderizar_view_painel_fte(
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    config_fte: dict[str, Any],
    on_banco_atualizado: Callable[[Path], None],
    renderizar_aba_ia_cb: Callable[[], None],
) -> None:
    """Renderiza a visão `⚙️ Painel & Configurações` completa para FTE & Recadastro."""
    destino = caminho_banco or BANCO_FTE_PADRAO_PATH

    st.title("⚙️ Painel & Configurações — FTE & Recadastro")
    st.caption(
        "Banco DuckDB isolado (`producao_fte_recadastro.duckdb`), ingestão Multi-CSV/Excel, "
        "108 agentes padrão, metas por agente e exportação LGPD-safe."
    )

    if resumo is not None:
        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("Visitas Carregadas", _fmt_int(resumo["total_visitas"]))
        k2.metric(
            "Vendas (Se Liga - Recadastro)",
            _fmt_int(resumo["total_vendas"]),
            delta=f"{resumo['taxa_conversao_pct']:.1f}% conv.",
        )
        k3.metric("Agentes Cadastrados", _fmt_int(resumo["total_agentes_cadastrados"]))
        k4.metric("Equipes / Regionais", f"{resumo['total_equipes_cadastradas']} / {resumo['total_regionais']}")
        k5.metric("Fora da Lista", _fmt_int(resumo["agentes_fora_lista"]))

    tab_banco, tab_agentes, tab_metas, tab_exp, tab_ia = st.tabs(
        [
            "🗄️ Banco & Cargas",
            "👥 Agentes & Aliases",
            "🎯 Metas & Regras",
            "⬇️ Exportação",
            "🤖 Inteligência Artificial",
        ]
    )

    with tab_banco:
        _renderizar_aba_banco_fte(destino, resumo, config_fte, on_banco_atualizado)
    with tab_agentes:
        _renderizar_aba_agentes_fte(destino, on_banco_atualizado)
    with tab_metas:
        _renderizar_aba_metas_fte(config_fte)
    with tab_exp:
        _renderizar_aba_exportacao_fte(destino, resumo)
    with tab_ia:
        renderizar_aba_ia_cb()
