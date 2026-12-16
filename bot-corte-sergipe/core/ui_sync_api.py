"""Componentes Streamlit da Fase 11: Resumo Executivo de Fechamento, Sincronização Externa e API REST."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pandas as pd
import streamlit as st

from core.contratos import (
    CONTRATO_CADASTRO,
    CONTRATO_CORTE,
    CONTRATO_FTE,
    CONTRATOS_VALIDOS,
    obter_contrato,
)
from dominio.cadastro.banco import BANCO_CADASTRO_PADRAO_PATH
from core.resumo_executivo import (
    gerar_resumo_executivo_pdf,
    montar_dados_resumo_executivo_corte,
    montar_dados_resumo_executivo_fte,
)
from core.sincronizacao import (
    cadastrar_fonte_sync,
    executar_sincronizacao_fonte,
    executar_todas_sincronizacoes,
    listar_fontes_sync,
    listar_historico_sync,
    remover_fonte_sync,
)


def renderizar_bloco_resumo_executivo_corte(
    caminho_banco: Path,
    ciclo_sel: str | None,
    config_atual: dict[str, Any],
    *,
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    """Bloco sob demanda para gerar e baixar diretamente o Resumo Executivo em PDF."""
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    rotulo_btn = (
        "📕 Gerar e Baixar Resumo Executivo Cadastro (.pdf)"
        if eh_cadastro
        else "📕 Gerar e Baixar Resumo Executivo (.pdf)"
    )
    chave_btn = "cadastro_dl_resumo_exec_pdf" if eh_cadastro else "corte_dl_resumo_exec_pdf"
    ciclo_alvo = None if ciclo_sel == "Todos os ciclos" else ciclo_sel
    sufixo_ciclo = (
        "_" + str(ciclo_alvo).replace("/", "_").replace(" ", "_")
        if ciclo_alvo
        else ""
    )
    nome_arq = (
        f"resumo_executivo_cadastro{sufixo_ciclo}.pdf"
        if eh_cadastro
        else f"resumo_executivo_corte{sufixo_ciclo}.pdf"
    )
    metas_cfg = config_atual.get("metas")

    st.divider()
    st.subheader("📑 Resumo Executivo de Fechamento (Diretoria)")
    st.caption(
        "Consolida KPIs, dias trabalhados, R$/dia, projeção de fechamento, metas financeiras (R$), Top 10 piores equipes (Carro/Moto), SLA e ofensores."
        if eh_cadastro
        else "Consolida KPIs, dias trabalhados, R$/dia, projeção de fechamento, metas, Top 10 piores equipes (Carro/Moto), SLA, comparativo e ofensores."
    )

    def _gerar_pdf_sob_demanda() -> bytes:
        dados = montar_dados_resumo_executivo_corte(
            caminho_banco,
            ciclo=ciclo_alvo,
            metas_config=metas_cfg,
            incluir_auditoria=False,
            contrato_id=contrato_id,
        )
        return gerar_resumo_executivo_pdf(dados)

    st.download_button(
        label=rotulo_btn,
        data=_gerar_pdf_sob_demanda,
        file_name=nome_arq,
        mime="application/pdf",
        type="secondary",
        key=chave_btn,
    )


def renderizar_bloco_resumo_executivo_fte(
    caminho_banco: Path,
    data_inicio: str | None,
    data_fim: str | None,
    meta_por_agente: int,
) -> None:
    """Bloco sob demanda para gerar e baixar diretamente o Resumo Executivo FTE em PDF."""
    st.divider()
    st.subheader("📑 Resumo Executivo de Fechamento (Diretoria)")
    st.caption(
        "Consolida visitas, 5 categorias, taxa de conversão, metas por regional/agente e ofensores."
    )

    def _gerar_pdf_fte_sob_demanda() -> bytes:
        dados = montar_dados_resumo_executivo_fte(
            caminho_banco,
            data_inicio=data_inicio,
            data_fim=data_fim,
            meta_por_agente=meta_por_agente,
        )
        return gerar_resumo_executivo_pdf(dados)

    st.download_button(
        label="📕 Gerar e Baixar Resumo Executivo FTE (.pdf)",
        data=_gerar_pdf_fte_sob_demanda,
        file_name="resumo_executivo_fte.pdf",
        mime="application/pdf",
        type="secondary",
        key="fte_dl_resumo_exec_pdf",
    )


def renderizar_aba_sync_api(
    contrato_id: str,
    caminho_banco_corte: Path,
    caminho_banco_fte: Path,
    *,
    caminho_banco_cadastro: Path = BANCO_CADASTRO_PADRAO_PATH,
    on_banco_atualizado: Callable[[], None] | None = None,
) -> None:
    """Central de Sincronização Externa e API REST / Web App."""
    st.subheader("🔄 Sincronização Externa & API REST")

    sub_sync, sub_api = st.tabs(
        [
            "🔄 Sincronização Externa",
            "🌐 API REST & Web App",
        ]
    )

    with sub_sync:
        st.markdown("#### 🔄 Fontes Automáticas (Google Sheets, Banco Corporativo, Pasta)")
        with st.form("form_nova_fonte_sync", clear_on_submit=True):
            s1, s2, s3 = st.columns(3)
            with s1:
                nome_f = st.text_input("Nome da fonte", placeholder="Ex.: Planilha Fechamento Mensal")
            with s2:
                tipo_f = st.selectbox(
                    "Tipo",
                    options=["google_sheets", "pasta_monitorada", "banco_corporativo"],
                )
            with s3:
                opcoes_contratos_sync = list(CONTRATOS_VALIDOS)
                idx_contrato_sync = (
                    opcoes_contratos_sync.index(contrato_id)
                    if contrato_id in opcoes_contratos_sync
                    else 0
                )
                contrato_f = st.selectbox(
                    "Contrato destino",
                    options=opcoes_contratos_sync,
                    index=idx_contrato_sync,
                    format_func=lambda cid: obter_contrato(cid).nome,
                )
            origem_f = st.text_input(
                "URL (Google Sheets) / Caminho da Pasta / Caminho do Banco SQLite|DuckDB",
                placeholder="https://docs.google.com/spreadsheets/d/.../edit",
            )
            query_f = st.text_input(
                "SQL somente leitura (apenas se Banco Corporativo)",
                placeholder="SELECT * FROM fechamento",
            )
            if st.form_submit_button("➕ Cadastrar fonte", type="primary"):
                try:
                    cfg_f: dict[str, Any] = {}
                    if tipo_f == "google_sheets":
                        cfg_f = {"url": origem_f, "formato": "xlsx"}
                    elif tipo_f == "pasta_monitorada":
                        cfg_f = {"pasta": origem_f, "padrao": "*.xlsx;*.csv"}
                    else:
                        tb = "duckdb" if origem_f.lower().endswith(".duckdb") else "sqlite"
                        cfg_f = {"tipo_banco": tb, "conexao": origem_f, "query_sql": query_f}
                    cadastrar_fonte_sync(
                        nome=nome_f or "Fonte Externa",
                        tipo=tipo_f,
                        contrato_id=contrato_f,
                        configuracao=cfg_f,
                    )
                except Exception as exc:
                    st.error(f"Erro ao cadastrar fonte: {exc}")
                else:
                    st.success("Fonte cadastrada com sucesso!")
                    st.rerun()

        fontes = listar_fontes_sync()
        if fontes:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "ID": f["id"],
                            "Nome": f["nome"],
                            "Tipo": f["tipo"],
                            "Contrato": (
                                obter_contrato(f["contrato_id"]).nome
                                if f["contrato_id"] in CONTRATOS_VALIDOS
                                else f["contrato_id"]
                            ),
                            "Último Status": f["ultimo_status"],
                            "Última Execução": f.get("ultima_execucao") or "—",
                        }
                        for f in fontes
                    ]
                ),
                hide_index=True,
                width="stretch",
            )
            c_sy1, c_sy2, c_sy3 = st.columns(3)
            with c_sy1:
                sel_fid = st.selectbox("Fonte selecionada", options=[f["id"] for f in fontes], key="sync_sel_fid")
            with c_sy2:
                st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
                if st.button("▶️ Sincronizar selecionada", width="stretch", key="sync_btn_run_one"):
                    res_s = executar_sincronizacao_fonte(
                        sel_fid,
                        caminho_banco_corte=caminho_banco_corte,
                        caminho_banco_fte=caminho_banco_fte,
                        caminho_banco_cadastro=caminho_banco_cadastro,
                    )
                    if on_banco_atualizado:
                        on_banco_atualizado()
                    st.info(f"[{res_s['status']}] {res_s['mensagem']}")
            with c_sy3:
                st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
                if st.button("🗑️ Remover selecionada", width="stretch", key="sync_btn_del_one"):
                    remover_fonte_sync(sel_fid)
                    st.rerun()

            if st.button("⚡ Executar todas as fontes ativas", key="sync_btn_run_all"):
                res_all = executar_todas_sincronizacoes(
                    caminho_banco_corte=caminho_banco_corte,
                    caminho_banco_fte=caminho_banco_fte,
                    caminho_banco_cadastro=caminho_banco_cadastro,
                )
                if on_banco_atualizado:
                    on_banco_atualizado()
                st.success(f"{len(res_all)} fonte(s) processada(s).")

        hist = listar_historico_sync(limite=15)
        if hist:
            with st.expander("📜 Histórico de sincronizações", expanded=False):
                st.dataframe(pd.DataFrame(hist), hide_index=True, width="stretch")

    with sub_api:
        st.markdown("#### 🚀 API REST FastAPI + Front-end Web Unificado (Dark/Light)")
        st.markdown(
            "Para suportar dezenas de coordenadores simultâneos pelo PC e celular sem recarregamento de página, "
            "subir o servidor FastAPI unificado:"
        )
        st.code(
            ".\\.venv\\Scripts\\uvicorn.exe api_server:app --host 0.0.0.0 --port 8000",
            language="powershell",
        )
        st.markdown(
            "- **Web App Unificado:** `http://localhost:8000/`\n"
            "- **Documentação Interativa (Swagger):** `http://localhost:8000/docs`\n"
            "- **Sincronização agendada (CLI):** `.\\.venv\\Scripts\\python.exe sincronizacao.py --executar-todas`"
        )
