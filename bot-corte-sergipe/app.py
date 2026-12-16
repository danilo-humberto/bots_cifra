"""Interface Streamlit do Bot Corte Sergipe com navegação limpa em 5 views.

Arquitetura visual:
- Sidebar minimalista com 5 views principais:
    1. `💬 Chatbot Analítico`: experiência focada de conversa analítica + gráficos interativos.
    2. `📊 Produção & Metas`: painel tático com filtros combinados, KPIs clicáveis, tabela
       hierárquica Regional → Equipe com barra de meta, WhatsApp, PDF A4 Paisagem e cadastro rápido.
    3. `🗺️ Mapa & Rota do Dia`: inteligência geoespacial local (Leaflet + DuckDB, LGPD-safe)
       com modos Canvas/Clusters/Pinos, Rota Cronológica 1 → N e Seleção em Laço (CSV / PDF A4 Paisagem).
    4. `🛡️ Auditoria & Monitoramento`: detector automático de 5 anomalias de campo em SQL
       (DuckDB, LGPD-safe), tabela paginada com Google Maps e Monitoramento Híbrido
       (Ritmo do Ciclo + Tempo Real) com drill-down direto para a Rota do Dia.
    5. `⚙️ Painel & Configurações`: central em largura total para indicadores do banco,
       cargas (novo ciclo / equipes / reconstrução), exportação consolidada (.csv/.xlsx),
       metas, editor da tabela de preços (`servicos_valores`) e veículos.
"""

from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from core.ia import carregar_ia
from core.agente import (
    RegistroFerramenta,
    montar_atalhos_executivos,
    montar_atalhos_executivos_cadastro,
    montar_atalhos_executivos_fte,
    perguntar_ao_agente,
)
from dominio.cadastro.banco import (
    BANCO_CADASTRO_PADRAO_PATH,
    adicionar_ou_atualizar_ciclo_cadastro,
    atualizar_valores_servicos_cadastro_planilha,
    inicializar_banco_cadastro,
    reconstruir_banco_cadastro_completo,
)
from dominio.corte.banco import (
    BANCO_PADRAO_PATH,
    RAIZ_PROJETO,
    adicionar_ou_atualizar_ciclo_fechamento,
    aplicar_migrations_banco,
    atualizar_equipes_banco,
    atualizar_valores_servicos_banco,
    atualizar_veiculos_equipes_banco,
    banco_existe_e_valido,
    consultar_pendencias_cadastro_banco,
    exportar_consolidado_banco,
    inicializar_banco_corte,
    listar_equipes_banco,
    listar_servicos_valores_banco,
    obter_metadados_banco,
    reconstruir_banco_completo,
    resumo_banco,
    sincronizar_mapa_veiculos_para_banco,
)
from core.config import (
    CONFIG_CADASTRO_PADRAO_PATH,
    CONFIG_FTE_PADRAO_PATH,
    CONFIG_PADRAO_PATH,
    MODO_CONTAGEM_LINHAS,
    MODO_CONTAGEM_UNICA,
    VEICULO_PADRAO,
    carregar_config,
    carregar_config_cadastro,
    carregar_config_fte,
    salvar_config,
    salvar_config_cadastro,
)
from dominio.fte.banco import (
    BANCO_FTE_PADRAO_PATH,
    banco_fte_existe_e_valido,
    inicializar_banco_fte,
    resumo_banco_fte,
)
from core.contratos import (
    CONTRATO_CADASTRO,
    CONTRATO_CORTE,
    CONTRATO_FTE,
    listar_contratos,
    obter_contrato,
)
from dominio.corte.graficos import (
    EspecificacaoGrafico,
    construir_grafico_altair,
    construir_paineis_metas,
)
from dominio.fte.graficos import (
    construir_grafico_altair_fte,
    construir_paineis_metas_fte,
)
from dominio.corte.ui_auditoria import renderizar_view_auditoria_monitoramento
from dominio.fte.ui_auditoria import renderizar_view_auditoria_monitoramento_fte
from dominio.corte.ui_mapa import renderizar_view_mapa_rota
from dominio.fte.ui_mapa import renderizar_view_mapa_rota_fte
from dominio.fte.ui_config import renderizar_view_painel_fte
from dominio.corte.ui_producao import renderizar_view_producao_metas
from dominio.fte.ui_producao import renderizar_view_producao_metas_fte
from core.storage_nuvem import (
    enviar_arquivo_para_nuvem,
    garantir_arquivo_da_nuvem,
    storage_nuvem_habilitado,
)

load_dotenv()

st.set_page_config(
    page_title="Bot Corte Sergipe",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

VIEW_CHAT = "chat"
VIEW_PRODUCAO = "producao"
VIEW_MAPA = "mapa"
VIEW_AUDITORIA = "auditoria"
VIEW_PAINEL = "painel"


def _formatar_inteiro(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _formatar_brl(valor: float) -> str:
    texto = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def _restaurar_da_nuvem_se_preciso(
    caminho_banco: Path,
    caminho_config: Path | None = None,
) -> None:
    """Restaura banco DuckDB e config do Supabase Storage quando ausentes no disco local."""
    if not storage_nuvem_habilitado():
        return
    if not caminho_banco.exists():
        try:
            with st.spinner(f"☁️ Restaurando {caminho_banco.name} da nuvem..."):
                garantir_arquivo_da_nuvem(caminho_banco)
        except Exception as exc:
            st.warning(f"Não foi possível restaurar `{caminho_banco.name}` da nuvem: {exc}")
    if caminho_config is not None and not caminho_config.exists():
        try:
            garantir_arquivo_da_nuvem(caminho_config)
        except Exception:
            pass


def _sincronizar_com_nuvem_se_ativo(caminho_arquivo: Path) -> None:
    """Envia backup compactado do arquivo para o Supabase Storage quando habilitado."""
    if not storage_nuvem_habilitado() or not caminho_arquivo.exists():
        return
    try:
        enviar_arquivo_para_nuvem(caminho_arquivo)
    except Exception as exc:
        st.warning(f"Salvo localmente, mas houve falha ao sincronizar `{caminho_arquivo.name}` com a nuvem: {exc}")


def _recarregar_resumo_banco(
    caminho_banco: Path,
    *,
    sincronizar_nuvem: bool = False,
) -> None:
    """Garante migrations pendentes e atualiza resumo, metadados e pendências do banco na sessão."""
    st.session_state["exportacao_pronta"] = None
    if banco_existe_e_valido(caminho_banco):
        aplicar_migrations_banco(caminho_banco)
        st.session_state["resumo_banco"] = resumo_banco(caminho_banco)
        st.session_state["metadados_banco"] = obter_metadados_banco(caminho_banco)
        st.session_state["pendencias_banco"] = consultar_pendencias_cadastro_banco(caminho_banco)
        st.session_state["banco_ativo"] = str(caminho_banco)
        if sincronizar_nuvem:
            _sincronizar_com_nuvem_se_ativo(caminho_banco)
    else:
        st.session_state["resumo_banco"] = None
        st.session_state["metadados_banco"] = None
        st.session_state["pendencias_banco"] = None
        st.session_state["banco_ativo"] = None


def _recarregar_resumo_banco_fte(
    caminho_banco: Path,
    *,
    sincronizar_nuvem: bool = False,
) -> None:
    """Atualiza resumo e status do banco isolado FTE na sessão."""
    st.session_state["exportacao_fte_pronta"] = None
    if banco_fte_existe_e_valido(caminho_banco):
        st.session_state["resumo_banco_fte"] = resumo_banco_fte(caminho_banco)
        st.session_state["banco_fte_ativo"] = str(caminho_banco)
        if sincronizar_nuvem:
            _sincronizar_com_nuvem_se_ativo(caminho_banco)
    else:
        st.session_state["resumo_banco_fte"] = None
        st.session_state["banco_fte_ativo"] = None


_PREFIXOS_CHAVES_CONTRATO: tuple[str, ...] = ("mapa_", "aud_", "mon_", "prod_", "painel_", "fte_")
_CHAVES_EXATAS_CONTRATO: tuple[str, ...] = (
    "config",
    "config_fte",
    "mensagens",
    "interaction_id",
    "pergunta_rapida",
    "exportacao_pronta",
    "exportacao_fte_pronta",
    "resumo_banco",
    "metadados_banco",
    "pendencias_banco",
    "banco_ativo",
    "banco_inicializado",
    "resumo_banco_fte",
    "banco_fte_ativo",
    "corte_resumo_exec_cache",
    "cadastro_resumo_exec_cache",
    "fte_resumo_exec_cache",
    "nav_view_radio",
    "proxima_view_ativa",
    "seletor_contrato_sidebar",
)


def _limpar_estado_contrato() -> None:
    """Limpa filtros, caches de sessão e contexto de IA ao trocar de contrato."""
    for chave in list(st.session_state.keys()):
        if chave in _CHAVES_EXATAS_CONTRATO or chave.startswith(_PREFIXOS_CHAVES_CONTRATO):
            st.session_state.pop(chave, None)


def _selecionar_contrato(contrato_id: str | None) -> None:
    """Ativa o contrato escolhido (ou volta à tela inicial quando None) limpando o estado anterior."""
    _limpar_estado_contrato()
    if contrato_id is None:
        st.session_state["contrato_ativo"] = None
        st.session_state["view_ativa"] = VIEW_CHAT
        return

    perfil = obter_contrato(contrato_id)
    st.session_state["contrato_ativo"] = perfil.id
    _restaurar_da_nuvem_se_preciso(perfil.caminho_banco, perfil.caminho_config)
    if perfil.id == CONTRATO_FTE:
        if not banco_fte_existe_e_valido(perfil.caminho_banco):
            inicializar_banco_fte(perfil.caminho_banco, popular_agentes_padrao=True)
        st.session_state["config_fte"] = carregar_config_fte(perfil.caminho_config)
        st.session_state["mensagens"] = []
        st.session_state["interaction_id"] = None
        st.session_state["pergunta_rapida"] = None
        _recarregar_resumo_banco_fte(perfil.caminho_banco)
        resumo_fte = st.session_state.get("resumo_banco_fte") or {}
        st.session_state["view_ativa"] = (
            VIEW_CHAT if int(resumo_fte.get("total_visitas", 0)) > 0 else VIEW_PAINEL
        )
    else:
        if not banco_existe_e_valido(perfil.caminho_banco):
            if perfil.id == CONTRATO_CADASTRO:
                inicializar_banco_cadastro(perfil.caminho_banco, popular_cadastros_padrao=True)
            else:
                inicializar_banco_corte(perfil.caminho_banco, popular_cadastros_padrao=True)
        st.session_state["config"] = (
            carregar_config_cadastro(perfil.caminho_config)
            if perfil.id == CONTRATO_CADASTRO
            else carregar_config(perfil.caminho_config)
        )
        _recarregar_resumo_banco(perfil.caminho_banco)
        st.session_state["banco_inicializado"] = True
        resumo_base = st.session_state.get("resumo_banco") or {}
        st.session_state["view_ativa"] = (
            VIEW_CHAT if int(resumo_base.get("total_linhas", 0)) > 0 else VIEW_PAINEL
        )


def _inicializar_estado() -> None:
    if "contrato_ativo" not in st.session_state:
        st.session_state["contrato_ativo"] = None

    contrato_atual = st.session_state.get("contrato_ativo")
    if contrato_atual in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        eh_cadastro = contrato_atual == CONTRATO_CADASTRO
        caminho_db_padrao = BANCO_CADASTRO_PADRAO_PATH if eh_cadastro else BANCO_PADRAO_PATH
        caminho_cfg_padrao = CONFIG_CADASTRO_PADRAO_PATH if eh_cadastro else CONFIG_PADRAO_PATH
        if "config" not in st.session_state:
            st.session_state["config"] = (
                carregar_config_cadastro(caminho_cfg_padrao)
                if eh_cadastro
                else carregar_config(caminho_cfg_padrao)
            )
        if "mensagens" not in st.session_state:
            st.session_state["mensagens"] = []
        if "interaction_id" not in st.session_state:
            st.session_state["interaction_id"] = None
        if "pergunta_rapida" not in st.session_state:
            st.session_state["pergunta_rapida"] = None
        if "exportacao_pronta" not in st.session_state:
            st.session_state["exportacao_pronta"] = None
        if "banco_inicializado" not in st.session_state:
            _restaurar_da_nuvem_se_preciso(caminho_db_padrao, caminho_cfg_padrao)
            if not banco_existe_e_valido(caminho_db_padrao):
                if eh_cadastro:
                    inicializar_banco_cadastro(caminho_db_padrao, popular_cadastros_padrao=True)
                else:
                    inicializar_banco_corte(caminho_db_padrao, popular_cadastros_padrao=True)
            _recarregar_resumo_banco(caminho_db_padrao)
            st.session_state["banco_inicializado"] = True
        if "view_ativa" not in st.session_state:
            res_base = st.session_state.get("resumo_banco") or {}
            st.session_state["view_ativa"] = (
                VIEW_CHAT if int(res_base.get("total_linhas", 0)) > 0 else VIEW_PAINEL
            )
    elif contrato_atual == CONTRATO_FTE:
        if "config_fte" not in st.session_state:
            st.session_state["config_fte"] = carregar_config_fte()
        if "mensagens" not in st.session_state:
            st.session_state["mensagens"] = []
        if "interaction_id" not in st.session_state:
            st.session_state["interaction_id"] = None
        if "pergunta_rapida" not in st.session_state:
            st.session_state["pergunta_rapida"] = None
        if "exportacao_fte_pronta" not in st.session_state:
            st.session_state["exportacao_fte_pronta"] = None
        if "resumo_banco_fte" not in st.session_state:
            _restaurar_da_nuvem_se_preciso(BANCO_FTE_PADRAO_PATH, CONFIG_FTE_PADRAO_PATH)
            if not banco_fte_existe_e_valido(BANCO_FTE_PADRAO_PATH):
                inicializar_banco_fte(BANCO_FTE_PADRAO_PATH, popular_agentes_padrao=True)
            _recarregar_resumo_banco_fte(BANCO_FTE_PADRAO_PATH)
        if "view_ativa" not in st.session_state:
            res_fte = st.session_state.get("resumo_banco_fte") or {}
            st.session_state["view_ativa"] = (
                VIEW_CHAT if int(res_fte.get("total_visitas", 0)) > 0 else VIEW_PAINEL
            )


def _resetar_contexto_ia() -> None:
    st.session_state["interaction_id"] = None


def _obter_chave_api() -> str:
    return (os.getenv("GEMINI_API_KEY") or "").strip()


def _eh_modo_dev() -> bool:
    """Retorna True quando MODO_DEV está habilitado no ambiente (.env)."""
    valor = (os.getenv("MODO_DEV") or "").strip().lower()
    return valor in {"1", "true", "sim", "yes", "on"}


# -----------------------------------------------------------------------------
# Tela inicial de seleção de contrato + Sidebar multi-contrato
# -----------------------------------------------------------------------------
def _renderizar_tela_selecao_contrato() -> None:
    st.title("⚡ Central Analítica Operacional — Sergipe")
    st.markdown("Escolha o contrato que deseja acompanhar.")
    st.divider()

    perfis = listar_contratos()
    if storage_nuvem_habilitado() and not st.session_state.get("_nuvem_boot_verificado"):
        for perfil in perfis:
            _restaurar_da_nuvem_se_preciso(perfil.caminho_banco, perfil.caminho_config)
        st.session_state["_nuvem_boot_verificado"] = True
    colunas = st.columns(len(perfis))

    for col, perfil in zip(colunas, perfis):
        with col:
            with st.container(border=True):
                st.subheader(f"{perfil.icone} {perfil.nome}")
                st.write(perfil.descricao)

                if perfil.id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
                    if banco_existe_e_valido(perfil.caminho_banco):
                        res_base = resumo_banco(perfil.caminho_banco)
                        if int(res_base.get("total_linhas", 0)) > 0:
                            st.success(
                                f"🟢 Base ativa • "
                                f"{_formatar_inteiro(res_base['total_linhas'])} registros • "
                                f"{res_base['total_ciclos']} ciclo(s)"
                            )
                        else:
                            st.info(
                                f"📋 Cadastros prontos • "
                                f"{res_base.get('total_equipes_cadastradas_sheets', 0)} equipes • "
                                f"{res_base.get('total_servicos_valores', 0)} serviços — "
                                f"aguardando carga de ciclos."
                            )
                    else:
                        st.info("📋 Cadastros padrão prontos — acesse para carregar os ciclos.")
                else:
                    if banco_fte_existe_e_valido(perfil.caminho_banco):
                        res_fte = resumo_banco_fte(perfil.caminho_banco)
                        st.success(
                            f"🟢 Base ativa • "
                            f"{_formatar_inteiro(res_fte['total_visitas'])} visita(s) • "
                            f"{res_fte['total_agentes_cadastrados']} agente(s)"
                        )
                    else:
                        st.info("📋 Base pronta para receber os primeiros relatórios.")

                if st.button(
                    f"Acessar {perfil.nome}",
                    type="primary",
                    width="stretch",
                    key=f"btn_acessar_{perfil.id}",
                ):
                    _selecionar_contrato(perfil.id)
                    st.rerun()


def _renderizar_sidebar(contrato_id: str) -> str:
    perfil = obter_contrato(contrato_id)

    with st.sidebar:
        st.title(f"{perfil.icone} {perfil.nome}")
        if perfil.subtitulo_sidebar:
            st.caption(perfil.subtitulo_sidebar)

        perfis = listar_contratos()
        ids_contratos = [p.id for p in perfis]
        nomes_contratos = {p.id: f"{p.icone} {p.nome}" for p in perfis}
        contrato_sel = st.selectbox(
            "Contrato ativo",
            options=ids_contratos,
            index=ids_contratos.index(contrato_id),
            format_func=lambda cid: nomes_contratos[cid],
            key="seletor_contrato_sidebar",
        )
        if contrato_sel != contrato_id:
            _selecionar_contrato(contrato_sel)
            st.rerun()

        if st.button("🏠 Trocar contrato (Início)", width="stretch", key="btn_voltar_inicio_contratos"):
            _selecionar_contrato(None)
            st.rerun()

        st.divider()

        rotulos_views = {
            VIEW_CHAT: "💬 Chatbot Analítico",
            VIEW_PRODUCAO: "📊 Produção & Metas",
            VIEW_MAPA: "🗺️ Mapa & Rota do Dia",
            VIEW_AUDITORIA: "🛡️ Auditoria & Monitoramento",
            VIEW_PAINEL: "⚙️ Painel & Configurações",
        }
        opcoes_views = [VIEW_CHAT, VIEW_PRODUCAO, VIEW_MAPA, VIEW_AUDITORIA, VIEW_PAINEL]
        proxima_view = st.session_state.pop("proxima_view_ativa", None)
        if proxima_view in opcoes_views:
            st.session_state["view_ativa"] = proxima_view
            st.session_state["nav_view_radio"] = proxima_view
        if st.session_state.get("nav_view_radio") not in opcoes_views:
            st.session_state["nav_view_radio"] = (
                st.session_state["view_ativa"]
                if st.session_state["view_ativa"] in opcoes_views
                else VIEW_CHAT
            )
        view_escolhida = st.radio(
            "Navegação",
            options=opcoes_views,
            format_func=lambda v: rotulos_views[v],
            label_visibility="collapsed",
            key="nav_view_radio",
        )
        st.session_state["view_ativa"] = view_escolhida

        st.divider()

        if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
            resumo: dict[str, Any] | None = st.session_state.get("resumo_banco")
            if resumo is not None:
                st.caption(
                    f"🟢 **Base ativa**  \n"
                    f"{_formatar_inteiro(resumo['total_linhas'])} registros • "
                    f"{resumo['total_ciclos']} ciclo(s)"
                )
            else:
                st.caption("🟡 **Base não carregada**  \nAbra *Painel & Configurações*.")

            if view_escolhida == VIEW_CHAT and st.session_state.get("mensagens"):
                if st.button("🗑️ Nova conversa", width="stretch"):
                    st.session_state["mensagens"] = []
                    _resetar_contexto_ia()
                    st.rerun()
        else:
            resumo_fte: dict[str, Any] | None = st.session_state.get("resumo_banco_fte")
            if resumo_fte is not None:
                st.caption(
                    f"🟢 **Base ativa**  \n"
                    f"{_formatar_inteiro(resumo_fte['total_visitas'])} visita(s) • "
                    f"{resumo_fte['total_agentes_cadastrados']} agente(s)"
                )
            else:
                st.caption("🟡 **Base não inicializada**")

            if view_escolhida == VIEW_CHAT and st.session_state.get("mensagens"):
                if st.button("🗑️ Nova conversa", width="stretch", key="fte_btn_nova_conversa"):
                    st.session_state["mensagens"] = []
                    _resetar_contexto_ia()
                    st.rerun()

        if _eh_modo_dev():
            st.caption("🛠️ **Modo Dev ativo**")

    return view_escolhida


# -----------------------------------------------------------------------------
# Componentes de Gráficos e Auditoria (View 1 — Chatbot)
# -----------------------------------------------------------------------------
def _renderizar_graficos(graficos: list[EspecificacaoGrafico]) -> None:
    """Renderiza os gráficos Altair interativos e a tabela de apoio logo abaixo da resposta."""
    for spec in graficos:
        eh_fte = spec.metadados.get("contrato") == CONTRATO_FTE
        try:
            if (
                eh_fte
                and spec.tipo == "metas_agentes"
                and spec.metadados.get("modo_visual") == "panorama_completo_fte"
            ):
                paineis = construir_paineis_metas_fte(spec)
                st.markdown(f"#### {spec.titulo}")
                col_esq, col_dir = st.columns([1, 1.5])
                with col_esq:
                    st.altair_chart(paineis["rosca"], width="stretch")
                with col_dir:
                    st.altair_chart(paineis["faixas"], width="stretch")
                st.altair_chart(paineis["todos_agentes"], width="stretch")
            elif eh_fte:
                chart = construir_grafico_altair_fte(spec)
                st.altair_chart(chart, width="stretch")
            elif (
                spec.tipo == "metas_equipes"
                and spec.metadados.get("modo_visual") == "panorama_completo"
            ):
                paineis = construir_paineis_metas(spec)
                st.markdown(f"#### {spec.titulo}")
                col_esq, col_dir = st.columns([1, 1.5])
                with col_esq:
                    st.altair_chart(paineis["rosca"], width="stretch")
                with col_dir:
                    st.altair_chart(paineis["faixas"], width="stretch")
                st.altair_chart(paineis["todas_equipes"], width="stretch")
            else:
                chart = construir_grafico_altair(spec)
                st.altair_chart(chart, width="stretch")
        except Exception as exc:
            st.warning(f"Não foi possível renderizar o gráfico '{spec.titulo}': {exc}")
            continue

        if spec.subtitulo:
            st.caption(spec.subtitulo)

        with st.expander(f"Ver tabela completa do gráfico — {spec.titulo} ({len(spec.dados)} linha(s))"):
            df_tabela = pd.DataFrame(spec.dados).drop(columns=["rotulo"], errors="ignore")
            st.dataframe(df_tabela, hide_index=True, width="stretch")


def _renderizar_consultas_sql(ferramentas: list[RegistroFerramenta]) -> None:
    """Exibe bloco expansível dedicado com o SQL analítico executado (auditoria gerencial)."""
    consultas_sql = [
        f
        for f in ferramentas
        if f.nome
        in {
            "consultar_sql_analitico",
            "gerar_grafico_dinamico",
            "consultar_sql_analitico_fte",
            "gerar_grafico_dinamico_fte",
        }
    ]
    if not consultas_sql:
        return

    titulo = (
        f"🔍 Ver consulta SQL executada ({len(consultas_sql)} consulta(s) • somente leitura / LGPD-safe)"
    )
    with st.expander(titulo, expanded=False):
        for idx, item in enumerate(consultas_sql, start=1):
            res = item.resultado if isinstance(item.resultado, dict) else {}
            sql_texto = str(
                res.get("sql_executado")
                or res.get("sql_solicitado")
                or item.argumentos.get("sql")
                or ""
            ).strip()

            origem_tag = (
                f" • gráfico dinâmico (`{res.get('tipo_grafico') or item.argumentos.get('tipo_grafico', 'dinâmico')}`)"
                if item.nome in {"gerar_grafico_dinamico", "gerar_grafico_dinamico_fte"}
                else ""
            )
            if len(consultas_sql) > 1 or origem_tag:
                st.markdown(f"**Consulta #{idx}**{origem_tag}")
            if sql_texto:
                st.code(sql_texto, language="sql")

            sucesso_sql = bool(res.get("encontrado") or res.get("gerado"))
            if sucesso_sql:
                total_linhas = int(res.get("total_linhas_retornadas", 0))
                duracao_ms = res.get("duracao_ms", 0)
                limite_apl = res.get("limite_aplicado", 100)
                aviso_trunc = " • ⚠️ resultado limitado" if res.get("truncado") else ""
                st.caption(
                    f"🔒 Somente leitura (`read_only=True`) • "
                    f"{total_linhas} linha(s) retornada(s) (limite {limite_apl}) • "
                    f"{duracao_ms} ms{aviso_trunc}"
                )
                linhas = res.get("linhas") or []
                if linhas:
                    st.dataframe(pd.DataFrame(linhas), hide_index=True, width="stretch")
            elif res.get("bloqueado_seguranca"):
                st.warning(f"🛡️ Bloqueado por segurança/LGPD: {res.get('erro', 'Consulta não autorizada.')}")
            elif res.get("erro"):
                st.error(str(res["erro"]))


def _renderizar_auditoria(ferramentas: list[RegistroFerramenta], chamadas=None) -> None:
    if not _eh_modo_dev():
        return
    if chamadas:
        with st.expander("Modelos, tempo e consumo da pergunta"):
            st.dataframe(chamadas, hide_index=True, width="stretch")
    if not ferramentas:
        return
    _renderizar_consultas_sql(ferramentas)
    with st.expander(f"Auditoria dos cálculos ({len(ferramentas)} consulta(s) em DuckDB SQL)"):
        for idx, item in enumerate(ferramentas, start=1):
            st.markdown(f"**{idx}. `{item.nome}`** — argumentos: `{item.argumentos}`")
            st.json(item.resultado)


def _processar_pergunta(
    pergunta: str,
    caminho_banco: Path,
    chave_api: str,
    *,
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    st.session_state["mensagens"].append({"role": "user", "content": pergunta})
    with st.chat_message("user"):
        st.markdown(pergunta)

    cfg_contrato = (
        st.session_state.get("config_fte") or carregar_config_fte()
        if contrato_id == CONTRATO_FTE
        else st.session_state["config"]
    )

    with st.chat_message("assistant"):
        with st.spinner("Analisando os dados e preparando resposta..."):
            try:
                politica = carregar_ia(contrato_id)
                anterior = st.session_state.get("politica_turno")
                if anterior != politica:
                    _resetar_contexto_ia()
                contexto = ""
                if anterior == politica and len(st.session_state["mensagens"]) >= 3:
                    contexto = st.session_state["mensagens"][-3]["content"][:1000]
                resposta = perguntar_ao_agente(
                    pergunta=pergunta,
                    caminho_banco=caminho_banco,
                    config=cfg_contrato,
                    previous_interaction_id=st.session_state["interaction_id"],
                    api_key=chave_api,
                    config_ia=politica,
                    contexto=contexto,
                    contrato_id=contrato_id,
                )
            except Exception as exc:
                if _eh_modo_dev():
                    msg_erro = (
                        f"Não foi possível concluir a consulta: **{exc}**\n\n"
                        "Verifique a chave `GEMINI_API_KEY` no arquivo .env "
                        "e a conexão com a internet."
                    )
                else:
                    msg_erro = (
                        "Não foi possível concluir a consulta no momento. "
                        "Verifique a conexão com a internet e tente novamente."
                    )
                st.error(msg_erro)
                st.session_state["mensagens"].append({"role": "assistant", "content": msg_erro})
                return

        st.session_state["interaction_id"] = resposta.interaction_id
        st.session_state["politica_turno"] = politica
        st.markdown(resposta.texto)
        if resposta.graficos:
            _renderizar_graficos(resposta.graficos)
        _renderizar_auditoria(resposta.ferramentas_usadas, resposta.chamadas)

        st.session_state["mensagens"].append(
            {
                "role": "assistant",
                "content": resposta.texto,
                "graficos": resposta.graficos,
                "ferramentas": resposta.ferramentas_usadas,
                "chamadas": resposta.chamadas,
            }
        )


def _renderizar_grade_atalhos(
    atalhos_executivos: list[dict[str, str]],
    atalhos_visuais: list[dict[str, str]],
    *,
    prefixo_key: str,
) -> None:
    st.caption("**Atalhos Executivos (Diretoria & Comparativos)**")
    cols_exec = st.columns(len(atalhos_executivos))
    for idx, (col, item) in enumerate(zip(cols_exec, atalhos_executivos)):
        if col.button(
            item["rotulo"],
            key=f"{prefixo_key}_exec_{idx}",
            help=item["pergunta"],
            width="stretch",
        ):
            st.session_state["pergunta_rapida"] = item["pergunta"]

    st.caption("**Visualizações & Indicadores Operacionais**")
    cols_vis = st.columns(len(atalhos_visuais))
    for idx, (col, item) in enumerate(zip(cols_vis, atalhos_visuais)):
        if col.button(
            item["rotulo"],
            key=f"{prefixo_key}_vis_{idx}",
            help=item["pergunta"],
            width="stretch",
        ):
            st.session_state["pergunta_rapida"] = item["pergunta"]


def _renderizar_view_chatbot(contrato_id: str = CONTRATO_CORTE) -> None:
    """View 1: Interface focada de chatbot analítico em largura total."""
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    resumo: dict[str, Any] | None = st.session_state["resumo_banco"]
    banco_ativo_str: str | None = st.session_state["banco_ativo"]
    caminho_banco = Path(banco_ativo_str) if banco_ativo_str else None
    chave_api = _obter_chave_api()

    st.title(
        "💬 Assistente de Cadastro & Faturamento"
        if eh_cadastro
        else "💬 Assistente de Produção & Faturamento"
    )

    if caminho_banco is None or resumo is None:
        st.info(
            "Nenhuma base de dados foi carregada ainda. "
            "Clique abaixo para importar suas planilhas em **Painel & Configurações**."
        )
        if st.button("⚙️ Abrir Painel & Configurações", type="primary"):
            st.session_state["view_ativa"] = VIEW_PAINEL
            st.rerun()
        return

    ciclos_disp = resumo.get("ciclos") or []
    atalhos_exec, atalhos_vis = (
        montar_atalhos_executivos_cadastro(ciclos_disp)
        if eh_cadastro
        else montar_atalhos_executivos(ciclos_disp)
    )
    if not st.session_state["mensagens"]:
        with st.container(border=True):
            _renderizar_grade_atalhos(atalhos_exec, atalhos_vis, prefixo_key="home")
    else:
        with st.expander("⚡ Atalhos executivos e perguntas rápidas", expanded=False):
            _renderizar_grade_atalhos(atalhos_exec, atalhos_vis, prefixo_key="chat")

    for msg in st.session_state["mensagens"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg["role"] == "assistant":
                if msg.get("graficos"):
                    _renderizar_graficos(msg["graficos"])
                if msg.get("ferramentas"):
                    _renderizar_auditoria(msg["ferramentas"], msg.get("chamadas"))

    placeholder_chat = (
        "Pergunte sobre resumo executivo, metas em R$, faturamento concluído vs. improdutivas (R$ 11,82), Viabilidade/Vistoria, SLA ou peça um gráfico..."
        if eh_cadastro
        else "Pergunte sobre resumo executivo, comparativo entre ciclos, quedas de produção, CAPEX/OPEX, metas, SLA ou peça um gráfico (barras, linhas, dispersão)..."
    )
    pergunta_usuario = st.chat_input(placeholder_chat)
    if not pergunta_usuario and st.session_state["pergunta_rapida"]:
        pergunta_usuario = st.session_state["pergunta_rapida"]
        st.session_state["pergunta_rapida"] = None

    if pergunta_usuario:
        _processar_pergunta(
            pergunta_usuario,
            caminho_banco,
            chave_api,
            contrato_id=contrato_id,
        )


def _renderizar_view_chatbot_fte() -> None:
    """View 1 (FTE): Chatbot analítico LGPD-safe + gráficos interativos."""
    resumo_fte: dict[str, Any] | None = st.session_state.get("resumo_banco_fte")
    banco_fte_str: str | None = st.session_state.get("banco_fte_ativo")
    caminho_banco = Path(banco_fte_str) if banco_fte_str else BANCO_FTE_PADRAO_PATH
    chave_api = _obter_chave_api()

    st.title("💬 Assistente Analítico — FTE")

    if resumo_fte is None or int(resumo_fte.get("total_visitas", 0)) == 0:
        st.info(
            "A base de visitas do contrato **FTE** ainda está vazia. "
            "Importe um ou mais arquivos CSV/Excel em **⚙️ Painel & Configurações** para iniciar as análises."
        )
        if st.button("⚙️ Abrir Painel & Configurações", type="primary", key="fte_chat_abrir_painel"):
            _navegar_para_view(VIEW_PAINEL)
        return

    atalhos_exec, atalhos_vis = montar_atalhos_executivos_fte(resumo_fte)
    if not st.session_state["mensagens"]:
        with st.container(border=True):
            _renderizar_grade_atalhos(atalhos_exec, atalhos_vis, prefixo_key="fte_home")
    else:
        with st.expander("⚡ Atalhos executivos e perguntas rápidas (FTE)", expanded=False):
            _renderizar_grade_atalhos(atalhos_exec, atalhos_vis, prefixo_key="fte_chat")

    for msg in st.session_state["mensagens"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg["role"] == "assistant":
                if msg.get("graficos"):
                    _renderizar_graficos(msg["graficos"])
                if msg.get("ferramentas"):
                    _renderizar_auditoria(msg["ferramentas"], msg.get("chamadas"))

    pergunta_usuario = st.chat_input(
        "Pergunte sobre visitas, 5 categorias, conversão de vendas, metas por agente/equipe, ritmo horário, município ou peça um gráfico..."
    )
    if not pergunta_usuario and st.session_state["pergunta_rapida"]:
        pergunta_usuario = st.session_state["pergunta_rapida"]
        st.session_state["pergunta_rapida"] = None

    if pergunta_usuario:
        _processar_pergunta(
            pergunta_usuario,
            caminho_banco,
            chave_api,
            contrato_id=CONTRATO_FTE,
        )


# -----------------------------------------------------------------------------
# View 2 — Painel & Configurações (Largura total, organizado em abas)
# -----------------------------------------------------------------------------
def _renderizar_aba_banco(
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    metadados: dict[str, Any] | None,
    pendencias: dict[str, Any] | None,
    *,
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    perfil = obter_contrato(contrato_id)
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    destino_banco = perfil.caminho_banco
    destino_config = perfil.caminho_config
    banco_pronto = caminho_banco is not None and resumo is not None

    if storage_nuvem_habilitado():
        col_n1, col_n2 = st.columns([3, 1])
        with col_n1:
            st.info("☁️ **Persistência em nuvem (Supabase Storage) ativa** — alterações são salvas automaticamente.")
        with col_n2:
            if st.button("☁️ Salvar backup agora", width="stretch", disabled=not banco_pronto):
                with st.spinner("Enviando backup para o Supabase Storage..."):
                    try:
                        res_up = enviar_arquivo_para_nuvem(destino_banco)
                        if destino_config.exists():
                            enviar_arquivo_para_nuvem(destino_config)
                    except Exception as exc:
                        st.error(f"Erro no backup em nuvem: {exc}")
                    else:
                        st.success(
                            f"Backup salvo ({res_up['tamanho_comprimido_mb']} MB em {res_up['duracao_segundos']}s)!"
                        )

    if banco_pronto and metadados is not None:
        st.success(
            f"Base ativa • Origem: `{metadados['arquivo_origem']}` • "
            f"Última atualização: `{metadados['importado_em']}`"
        )
    else:
        st.warning("Nenhuma base carregada ainda. Use **Recarregar Base Completa** abaixo.")

    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO} and banco_pronto:
        from dominio.corte.ui_diarias import renderizar_diarias

        if renderizar_diarias(destino_banco, contrato_id=contrato_id):
            _recarregar_resumo_banco(destino_banco)
            _resetar_contexto_ia()
            st.rerun()

    if contrato_id == CONTRATO_CORTE and banco_pronto:
        from dominio.corte.fechamento_cliente import (
            importar_fechamento_cliente, ler_boletim, listar_fechamentos_cliente,
        )

        with st.expander("Fechamento oficial do cliente"):
            st.caption("Envie o boletim original do cliente. A aprovação atualiza o pagamento por ID, "
                       "preserva a previsão original e mantém os preços dos próximos ciclos.")
            for ciclo, qtd, previsto, pago, ajuste in listar_fechamentos_cliente(destino_banco):
                st.write(f"**{ciclo}** · {qtd} atividades · Previsto {_formatar_brl(previsto)} · "
                         f"Aprovado {_formatar_brl(pago)} · Ajuste {_formatar_brl(ajuste)}")
            bm = st.file_uploader("Boletim de medição com aba GERAL", type=["xlsx"], key="bm_cliente")
            if bm is not None:
                try:
                    itens, _ = ler_boletim(bm)
                except Exception as exc:
                    st.error(f"Boletim inválido. {exc}")
                else:
                    st.info(f"Ciclo {itens.iloc[0]['ciclo']} · {len(itens)} atividades · "
                            f"Pagamento {_formatar_brl(itens['aprovado'].sum())}")
                    if st.button("Confirmar fechamento oficial", key="confirmar_bm"):
                        try:
                            importar_fechamento_cliente(bm, caminho_banco=destino_banco, nome_arquivo=bm.name)
                        except Exception as exc:
                            st.error(f"Fechamento não aplicado. {exc}")
                        else:
                            _recarregar_resumo_banco(destino_banco)
                            _resetar_contexto_ia()
                            st.session_state["bm_confirmado"] = True
                            st.rerun()
        if st.session_state.pop("bm_confirmado", False):
            st.success("Fechamento oficial salvo no banco local. Tabela de preços preservada.")

    col_c1, col_c2, col_c3 = st.columns(3)

    with col_c1:
        with st.container(border=True):
            st.subheader("➕ Adicionar Novo Ciclo")
            st.caption(
                "Importa um novo ciclo (`.xlsx` ou `.csv`, inclusive com aba `'Base'`) preservando o histórico "
                "e aplicando as regras de equipes e preços."
                if eh_cadastro
                else "Importa um novo ciclo (`.xlsx` ou `.csv`) preservando o histórico "
                "e atualizando equipes e valores automaticamente."
            )
            arq_ciclo = st.file_uploader(
                "Upload do novo ciclo (.xlsx / .csv)",
                type=["xlsx", "csv"],
                key="upload_novo_ciclo",
            )
            caminho_ciclo = st.text_input(
                "Ou caminho local do arquivo",
                placeholder=r"Ex.: C:\...\medicao_cadastro.xlsx" if eh_cadastro else r"Ex.: C:\...\ciclo_11.xlsx",
                key="path_novo_ciclo",
            )
            if st.button(
                "Adicionar / Atualizar ciclo",
                width="stretch",
                type="primary",
                disabled=not banco_pronto,
            ):
                fonte = (
                    BytesIO(arq_ciclo.getvalue())
                    if arq_ciclo
                    else caminho_ciclo.strip().strip('"').strip("'")
                )
                if not fonte:
                    st.warning("Envie um arquivo ou informe o caminho local.")
                else:
                    with st.spinner("Importando novo ciclo..."):
                        try:
                            fn_ciclo = (
                                adicionar_ou_atualizar_ciclo_cadastro
                                if eh_cadastro
                                else adicionar_ou_atualizar_ciclo_fechamento
                            )
                            info = fn_ciclo(
                                fonte,
                                caminho_banco=destino_banco,
                                nome_arquivo=arq_ciclo.name if arq_ciclo else None,
                            )
                        except Exception as exc:
                            st.error(f"Erro ao carregar ciclo: {exc}")
                        else:
                            _recarregar_resumo_banco(destino_banco, sincronizar_nuvem=True)
                            _resetar_contexto_ia()
                            st.success(
                                f"Ciclo(s) {info['ciclos_carregados']} carregado(s) em "
                                f"**{info['duracao_segundos']}s** "
                                f"({_formatar_inteiro(info['linhas_inseridas'])} registros)!"
                            )
                            st.rerun()

    with col_c2:
        with st.container(border=True):
            st.subheader("👥 Atualizar Equipes (TOA)")
            st.caption(
                "Atualiza o cadastro de equipes a partir da aba 'Códigos TOA' da planilha de valores."
            )
            arq_eq = st.file_uploader(
                "Upload da planilha de equipes (.xlsx)",
                type=["xlsx"],
                key="upload_equipes_toa",
            )
            padrao_val = (
                str(RAIZ_PROJETO / "Valores__Igua.xlsx")
                if (RAIZ_PROJETO / "Valores__Igua.xlsx").exists()
                else ""
            )
            caminho_eq = st.text_input(
                "Ou caminho local da planilha",
                value=padrao_val,
                key="path_equipes_toa",
            )
            if st.button(
                "Atualizar equipes",
                width="stretch",
                disabled=not banco_pronto,
            ):
                fonte = (
                    BytesIO(arq_eq.getvalue())
                    if arq_eq
                    else caminho_eq.strip().strip('"').strip("'")
                )
                if not fonte:
                    st.warning("Informe o arquivo de equipes.")
                else:
                    with st.spinner("Atualizando cadastro de equipes..."):
                        try:
                            info = atualizar_equipes_banco(
                                fonte,
                                caminho_banco=destino_banco,
                                nome_arquivo=arq_eq.name if arq_eq else None,
                            )
                        except Exception as exc:
                            st.error(f"Erro ao atualizar equipes: {exc}")
                        else:
                            _recarregar_resumo_banco(destino_banco, sincronizar_nuvem=True)
                            _resetar_contexto_ia()
                            st.success(
                                f"{info['total_equipes']} equipes atualizadas em {info['duracao_segundos']}s!"
                            )
                            st.rerun()

    with col_c3:
        with st.container(border=True):
            st.subheader("🔄 Recarregar Base Completa")
            st.caption(
                "Substitui toda a base atual reimportando a planilha completa de medição/fechamento "
                "(aceita abas numéricas, aba `'Base'`, 41 ou 46 colunas)."
            )
            arq_reconst_bf = st.file_uploader(
                "Upload da base de fechamento/medição (.xlsx)",
                type=["xlsx"],
                key="upload_reconst_bf",
            )
            arq_reconst_vi = st.file_uploader(
                "Upload de equipes / valores — 'Códigos TOA' (.xlsx, opcional)",
                type=["xlsx"],
                key="upload_reconst_vi",
            )
            arq_reconst_val_cad = (
                st.file_uploader(
                    "Upload de valores de Cadastro — aba 'Cadastro' (.xlsx, opcional)",
                    type=["xlsx"],
                    key="upload_reconst_val_cad",
                )
                if eh_cadastro
                else None
            )
            padrao_bf = (
                ""
                if eh_cadastro
                else (
                    str(RAIZ_PROJETO / "base_fechamento.xlsx")
                    if (RAIZ_PROJETO / "base_fechamento.xlsx").exists()
                    else ""
                )
            )
            padrao_vi = (
                str(RAIZ_PROJETO / "Valores__Igua.xlsx")
                if (RAIZ_PROJETO / "Valores__Igua.xlsx").exists()
                else ""
            )
            cam_bf = st.text_input("Ou caminho local da base (.xlsx)", value=padrao_bf, key="reconst_bf")
            cam_vi = st.text_input(
                "Ou caminho local de equipes/valores (.xlsx)",
                value=padrao_vi,
                key="reconst_vi",
            )
            if st.button("Recarregar base completa", width="stretch", type="primary"):
                fonte_bf: Any = (
                    BytesIO(arq_reconst_bf.getvalue())
                    if arq_reconst_bf
                    else cam_bf.strip().strip('"').strip("'")
                )
                fonte_vi: Any = (
                    BytesIO(arq_reconst_vi.getvalue())
                    if arq_reconst_vi
                    else (cam_vi.strip().strip('"').strip("'") or None)
                )
                if not fonte_bf:
                    st.warning("Envie a planilha de fechamento/medição ou informe o caminho local.")
                else:
                    with st.spinner("Carregando base completa..."):
                        try:
                            if eh_cadastro:
                                fonte_val_cad: Any = (
                                    BytesIO(arq_reconst_val_cad.getvalue())
                                    if arq_reconst_val_cad
                                    else fonte_vi
                                )
                                info = reconstruir_banco_cadastro_completo(
                                    fonte_bf,
                                    fonte_equipes=fonte_vi,
                                    fonte_valores=fonte_val_cad,
                                    caminho_banco=destino_banco,
                                    nome_arquivo_fechamento=arq_reconst_bf.name if arq_reconst_bf else None,
                                    nome_arquivo_equipes=arq_reconst_vi.name if arq_reconst_vi else None,
                                )
                            else:
                                info = reconstruir_banco_completo(
                                    fonte_bf,
                                    fonte_equipes=fonte_vi,
                                    caminho_banco=destino_banco,
                                    nome_arquivo_fechamento=arq_reconst_bf.name if arq_reconst_bf else None,
                                    nome_arquivo_equipes=arq_reconst_vi.name if arq_reconst_vi else None,
                                    usar_cadastros_padrao_fallback=True,
                                )
                        except Exception as exc:
                            st.error(f"Erro ao recarregar base: {exc}")
                        else:
                            _recarregar_resumo_banco(destino_banco, sincronizar_nuvem=True)
                            _resetar_contexto_ia()
                            st.success(
                                f"Base recarregada em **{info['duracao_segundos']}s** "
                                f"({_formatar_inteiro(info['total_linhas_fechamento'])} registros)!"
                            )
                            st.rerun()

    if banco_pronto and resumo is not None:
        st.divider()
        col_det1, col_det2 = st.columns(2)
        with col_det1:
            st.markdown("#### Ciclos carregados (ordem cronológica)")
            df_ciclos = pd.DataFrame({"Ciclo": resumo["ciclos"]})
            st.dataframe(df_ciclos, hide_index=True, width="stretch")

            if pendencias and (
                pendencias["total_equipes_sem_cadastro"] > 0
                or pendencias["total_servicos_sem_valor"] > 0
            ):
                st.warning(
                    f"**Pendências de cadastro:** "
                    f"{pendencias['total_equipes_sem_cadastro']} código(s) de equipe sem cadastro | "
                    f"{pendencias['total_servicos_sem_valor']} serviço(s) concluído(s) sem valor."
                )
                if pendencias["equipes_sem_cadastro"]:
                    st.dataframe(
                        pd.DataFrame(pendencias["equipes_sem_cadastro"]),
                        hide_index=True,
                        width="stretch",
                    )
            else:
                st.success("Zero pendências de cadastro de equipes ou valores!")

        with col_det2:
            st.markdown("#### Distribuição por Status")
            df_st = pd.DataFrame(
                [
                    {"Status": k, "Registros": v}
                    for k, v in resumo["status_encontrados"].items()
                ]
            )
            st.dataframe(df_st, hide_index=True, width="stretch")


def _renderizar_aba_exportacao(
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
) -> None:
    if caminho_banco is None or resumo is None:
        st.info("Carregue a base na aba **Base & Importação** para habilitar a exportação.")
        return

    st.subheader("⬇️ Exportar Base Consolidada")
    st.markdown(
        "Gera uma planilha completa com os dados de fechamento enriquecidos com "
        "informações da equipe, tipo de veículo (Moto/Carro), valor do serviço e meta."
    )

    col_f1, col_f2 = st.columns([1.4, 1])
    with col_f1:
        ciclos_exp = st.multiselect(
            "Filtrar por ciclo(s) — deixe vazio para exportar todos os ciclos",
            options=resumo["ciclos"],
            default=[],
            key="export_ciclos",
        )
        anon_lgpd = st.checkbox(
            "Ocultar dados pessoais de moradores",
            value=False,
            help="Marque esta opção se for compartilhar a planilha externamente.",
            key="export_anon_lgpd",
        )
    with col_f2:
        formato_exp = st.radio(
            "Formato de saída",
            options=["csv", "xlsx"],
            format_func=lambda f: (
                "CSV (.csv — mais rápido, compatível com Excel)"
                if f == "csv"
                else "Excel (.xlsx)"
            ),
            key="export_formato",
        )

    if st.button("Gerar arquivo consolidado", type="primary"):
        with st.spinner(f"Gerando exportação consolidada em .{formato_exp}..."):
            try:
                exp_info = exportar_consolidado_banco(
                    caminho_banco,
                    formato=formato_exp,
                    ciclos=ciclos_exp or None,
                    anonimizar_lgpd=anon_lgpd,
                    metas_config=st.session_state["config"]["metas"],
                )
            except Exception as exc:
                st.error(f"Erro ao exportar: {exc}")
            else:
                st.session_state["exportacao_pronta"] = exp_info

    exp_pronta = st.session_state.get("exportacao_pronta")
    if exp_pronta is not None:
        st.divider()
        st.success(
            f"Arquivo gerado em **{exp_pronta['duracao_segundos']}s** — "
            f"**{_formatar_inteiro(exp_pronta['total_linhas'])} linhas × {exp_pronta['total_colunas']} colunas** "
            f"({exp_pronta['tamanho_mb']} MB)"
        )
        st.download_button(
            label=f"⬇️ Baixar {exp_pronta['nome_arquivo']}",
            data=exp_pronta["bytes"],
            file_name=exp_pronta["nome_arquivo"],
            mime=exp_pronta["mime"],
            type="primary",
        )


def _renderizar_aba_metas(*, contrato_id: str = CONTRATO_CORTE) -> None:
    perfil = obter_contrato(contrato_id)
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    config_atual: dict[str, Any] = st.session_state["config"]

    st.subheader("🎯 Metas por Tipo de Veículo e Critério de Contagem")
    st.caption(
        "As alterações são aplicadas imediatamente em todo o painel, relatórios e assistente."
    )

    col1, col2 = st.columns(2)
    if eh_cadastro:
        with col1:
            meta_moto = st.number_input(
                "Meta Moto (Faturamento R$ por ciclo)",
                min_value=0.0,
                max_value=1_000_000.0,
                step=500.0,
                value=float(config_atual["metas"]["Moto"]),
                format="%.2f",
            )
        with col2:
            meta_carro = st.number_input(
                "Meta Carro (Faturamento R$ por ciclo)",
                min_value=0.0,
                max_value=1_000_000.0,
                step=500.0,
                value=float(config_atual["metas"]["Carro"]),
                format="%.2f",
            )
    else:
        with col1:
            meta_moto = st.number_input(
                "Meta Moto (OS concluídas por ciclo)",
                min_value=0,
                max_value=100000,
                step=10,
                value=int(config_atual["metas"]["Moto"]),
            )
        with col2:
            meta_carro = st.number_input(
                "Meta Carro (OS concluídas por ciclo)",
                min_value=0,
                max_value=100000,
                step=5,
                value=int(config_atual["metas"]["Carro"]),
            )

    rotulos_modo = {
        MODO_CONTAGEM_UNICA: "OS únicas por ciclo (sem contar repetições)",
        MODO_CONTAGEM_LINHAS: "Todas as linhas concluídas",
    }
    modo_atual = config_atual.get("modo_contagem_os", MODO_CONTAGEM_UNICA)
    modo_escolhido = st.radio(
        "Critério de contagem para OS concluídas",
        options=[MODO_CONTAGEM_UNICA, MODO_CONTAGEM_LINHAS],
        index=0 if modo_atual == MODO_CONTAGEM_UNICA else 1,
        format_func=lambda k: rotulos_modo[k],
    )

    if st.button("Salvar metas e regras", type="primary"):
        nova_config = dict(config_atual)
        if eh_cadastro:
            nova_config["metas"] = {"Moto": float(meta_moto), "Carro": float(meta_carro)}
            nova_config["modo_contagem_os"] = modo_escolhido
            st.session_state["config"] = salvar_config_cadastro(nova_config, perfil.caminho_config)
        else:
            nova_config["metas"] = {"Moto": int(meta_moto), "Carro": int(meta_carro)}
            nova_config["modo_contagem_os"] = modo_escolhido
            st.session_state["config"] = salvar_config(nova_config, perfil.caminho_config)
        _sincronizar_com_nuvem_se_ativo(perfil.caminho_config)
        st.session_state["exportacao_pronta"] = None
        _resetar_contexto_ia()
        st.success("Metas e regras salvas com sucesso!")


def _renderizar_aba_precos_e_veiculos(
    caminho_banco: Path | None,
    resumo: dict[str, Any] | None,
    *,
    contrato_id: str = CONTRATO_CORTE,
) -> None:
    if caminho_banco is None or resumo is None:
        st.info("Carregue a base na aba **Base & Importação** para visualizar preços e equipes.")
        return

    perfil = obter_contrato(contrato_id)
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    config_atual: dict[str, Any] = st.session_state["config"]
    sub_precos, sub_veiculos = st.tabs(["💰 Tabela de Preços", "🏍️ Equipes & Veículos"])

    with sub_precos:
        st.caption(
            "Valores unitários por serviço. O preço de cada ciclo é congelado no momento da importação: "
            "alterações feitas aqui (ou vindas de novas bases/ciclos com valor preenchido) atualizam a tabela "
            "para os próximos ciclos, sem modificar o histórico passado."
        )
        if eh_cadastro:
            with st.expander("📥 Importar / Atualizar Tabela de Cadastro (Valores__Igua.xlsx)", expanded=False):
                arq_val_cad = st.file_uploader(
                    "Planilha de Valores (aba 'Cadastro')",
                    type=["xlsx"],
                    key="upload_valores_cadastro_tabela",
                )
                if st.button("Importar valores da aba 'Cadastro'", key="btn_importar_val_cad"):
                    if not arq_val_cad:
                        st.warning("Selecione a planilha `.xlsx` com a aba `'Cadastro'`.")
                    else:
                        try:
                            info_v = atualizar_valores_servicos_cadastro_planilha(
                                BytesIO(arq_val_cad.getvalue()),
                                caminho_banco=caminho_banco,
                                nome_arquivo=arq_val_cad.name,
                            )
                        except Exception as exc:
                            st.error(f"Erro ao importar tabela de Cadastro: {exc}")
                        else:
                            _recarregar_resumo_banco(caminho_banco, sincronizar_nuvem=True)
                            _resetar_contexto_ia()
                            st.success(f"{info_v['total_servicos']} serviço(s) atualizados da aba 'Cadastro'!")
                            st.rerun()
        lista_sv = listar_servicos_valores_banco(caminho_banco)
        if not lista_sv:
            st.info("Nenhum serviço cadastrado.")
        else:
            filtro_sv = st.text_input(
                "Filtrar serviço por código ou descrição",
                placeholder="Ex.: 513902 ou RELIGAÇÃO",
                key="filtro_servicos_editor",
            ).strip().casefold()

            filtrados = [
                s for s in lista_sv
                if not filtro_sv or filtro_sv in s["descricao_servico"].casefold()
            ]
            df_sv = pd.DataFrame(filtrados)[
                [
                    "codigo_servico",
                    "descricao_servico",
                    "tipo_atividade_ref",
                    "valor_concluido",
                    "valor_nao_concluido",
                    "possui_valor_variavel",
                    "descricao_servico_norm",
                ]
            ]
            df_sv_edit = st.data_editor(
                df_sv.drop(columns=["descricao_servico_norm"]),
                hide_index=True,
                width="stretch",
                height=420,
                disabled=["codigo_servico", "descricao_servico", "tipo_atividade_ref", "possui_valor_variavel"],
                column_config={
                    "codigo_servico": st.column_config.TextColumn("Código", width="small"),
                    "descricao_servico": st.column_config.TextColumn("Descrição do Serviço", width="large"),
                    "tipo_atividade_ref": st.column_config.TextColumn("Tipo Atividade", width="medium"),
                    "valor_concluido": st.column_config.NumberColumn("Concluído (R$)", format="%.2f", min_value=0.0),
                    "valor_nao_concluido": st.column_config.NumberColumn("Não Concl. (R$)", format="%.2f", min_value=0.0),
                    "possui_valor_variavel": st.column_config.CheckboxColumn("Valor variável?"),
                },
                key="editor_servicos_valores",
            )
            if st.button("Salvar alterações de preços", type="primary"):
                registros_upd = [
                    {
                        "descricao_servico_norm": df_sv.iloc[idx_row]["descricao_servico_norm"],
                        "valor_concluido": linha["valor_concluido"],
                        "valor_nao_concluido": linha["valor_nao_concluido"],
                    }
                    for idx_row, linha in df_sv_edit.iterrows()
                ]
                qtd_upd = atualizar_valores_servicos_banco(registros_upd, caminho_banco=caminho_banco)
                _recarregar_resumo_banco(caminho_banco, sincronizar_nuvem=True)
                _resetar_contexto_ia()
                st.success(f"{qtd_upd} serviço(s) atualizados com sucesso!")

    with sub_veiculos:
        st.caption(
            "Defina o tipo de veículo (Moto ou Carro) de cada equipe. "
            "As alterações atualizam imediatamente o painel, o assistente e as exportações."
        )
        equipes_lista = listar_equipes_banco(caminho_banco)
        equipes_cad_por_nome = {e["colaborador"]: e for e in equipes_lista}
        mapa_atual: dict[str, str] = config_atual.get("mapa_veiculos", {})

        # Aviso proativo caso existam sobrescritas antigas em config.json para equipes já cadastradas
        sobrescritas_legadas = [
            nome for nome in mapa_atual if nome in equipes_cad_por_nome
        ]
        if sobrescritas_legadas and _eh_modo_dev():
            st.info(
                f"Detectada(s) **{len(sobrescritas_legadas)}** sobrescrita(s) antiga(s) em `config.json` "
                "para equipes cadastradas no DuckDB. Clique em **Salvar alterações de veículos** "
                "para sincronizá-las definitivamente no banco."
            )

        filtro_eq = st.text_input(
            "Filtrar equipe por código, colaborador ou cidade",
            placeholder="Ex.: 108, João ou Aracaju",
            key="filtro_veiculos_editor",
        ).strip().casefold()

        # Combina todas as equipes cadastradas + eventuais equipes do fechamento sem cadastro
        linhas_veiculos: list[dict[str, Any]] = []
        nomes_adicionados: set[str] = set()

        for eq_info in equipes_lista:
            nome = eq_info["colaborador"]
            nomes_adicionados.add(nome)
            linhas_veiculos.append(
                {
                    "codigo_equipe_norm": eq_info["codigo_equipe_norm"],
                    "cadastrada": True,
                    "Código": eq_info["codigo_equipe_original"],
                    "Equipe / Colaborador": nome,
                    "Origem": "Cadastrada",
                    "Contrato": eq_info["contrato"] or "—",
                    "Cidade": eq_info["cidade"] or "—",
                    "Veículo": mapa_atual.get(nome, eq_info["tipo_veiculo"]),
                }
            )

        for eq_nome in resumo["equipes"]:
            if eq_nome in nomes_adicionados:
                continue
            nomes_adicionados.add(eq_nome)
            linhas_veiculos.append(
                {
                    "codigo_equipe_norm": "",
                    "cadastrada": False,
                    "Código": "—",
                    "Equipe / Colaborador": eq_nome,
                    "Origem": "Sem cadastro",
                    "Contrato": "—",
                    "Cidade": "—",
                    "Veículo": mapa_atual.get(eq_nome, VEICULO_PADRAO),
                }
            )

        linhas_filtradas = [
            item
            for item in linhas_veiculos
            if not filtro_eq
            or filtro_eq in item["Código"].casefold()
            or filtro_eq in item["Equipe / Colaborador"].casefold()
            or filtro_eq in item["Cidade"].casefold()
        ]

        if not linhas_filtradas:
            st.info("Nenhuma equipe encontrada para o filtro informado.")
        else:
            df_veiculos_meta = pd.DataFrame(linhas_filtradas)
            colunas_exibicao = [
                "Código",
                "Equipe / Colaborador",
                "Origem",
                "Contrato",
                "Cidade",
                "Veículo",
            ]
            df_editado = st.data_editor(
                df_veiculos_meta[colunas_exibicao],
                hide_index=True,
                width="stretch",
                height=420,
                disabled=["Código", "Equipe / Colaborador", "Origem", "Contrato", "Cidade"],
                column_config={
                    "Código": st.column_config.TextColumn("Código", width="small"),
                    "Origem": st.column_config.TextColumn("Origem", width="small"),
                    "Veículo": st.column_config.SelectboxColumn(
                        "Veículo",
                        options=["Moto", "Carro"],
                        required=True,
                    ),
                },
                key="editor_veiculos",
            )
            if st.button("Salvar alterações de veículos", type="primary"):
                alteracoes_banco: list[dict[str, Any]] = []
                novo_mapa_fallback = dict(mapa_atual)

                for idx_row, linha in df_editado.iterrows():
                    meta_row = df_veiculos_meta.iloc[idx_row]
                    nome = str(linha["Equipe / Colaborador"]).strip()
                    veic_sel = str(linha["Veículo"])
                    cod_norm = str(meta_row["codigo_equipe_norm"])
                    eh_cadastrada = bool(meta_row["cadastrada"])

                    if eh_cadastrada:
                        alteracoes_banco.append(
                            {
                                "codigo_equipe_norm": cod_norm,
                                "colaborador": nome,
                                "tipo_veiculo": veic_sel,
                            }
                        )
                        novo_mapa_fallback.pop(nome, None)
                    else:
                        if veic_sel != VEICULO_PADRAO:
                            novo_mapa_fallback[nome] = veic_sel
                        else:
                            novo_mapa_fallback.pop(nome, None)

                res_upd = atualizar_veiculos_equipes_banco(
                    alteracoes_banco,
                    caminho_banco=caminho_banco,
                )
                # Também sincroniza eventuais entradas legadas restantes que existam na tabela `equipes`
                if novo_mapa_fallback:
                    res_sync = sincronizar_mapa_veiculos_para_banco(
                        novo_mapa_fallback,
                        caminho_banco=caminho_banco,
                    )
                    novo_mapa_fallback = res_sync["mapa_restante"]
                    total_atualizadas = res_upd["atualizadas_banco"] + res_sync["atualizadas_banco"]
                else:
                    total_atualizadas = res_upd["atualizadas_banco"]

                nova_config = dict(st.session_state["config"])
                nova_config["mapa_veiculos"] = novo_mapa_fallback
                st.session_state["config"] = (
                    salvar_config_cadastro(nova_config, perfil.caminho_config)
                    if eh_cadastro
                    else salvar_config(nova_config, perfil.caminho_config)
                )
                _sincronizar_com_nuvem_se_ativo(perfil.caminho_config)
                _recarregar_resumo_banco(caminho_banco, sincronizar_nuvem=True)
                _resetar_contexto_ia()
                st.success(f"**{total_atualizadas}** equipe(s) atualizada(s) com sucesso!")
                st.rerun()


def _renderizar_view_painel(contrato_id: str = CONTRATO_CORTE) -> None:
    """View 2: Central completa de indicadores, banco, exportação, metas e preços."""
    resumo: dict[str, Any] | None = st.session_state["resumo_banco"]
    metadados: dict[str, Any] | None = st.session_state["metadados_banco"]
    pendencias: dict[str, Any] | None = st.session_state["pendencias_banco"]
    banco_ativo_str: str | None = st.session_state["banco_ativo"]
    caminho_banco = Path(banco_ativo_str) if banco_ativo_str else None

    st.title("⚙️ Painel & Configurações")

    if resumo is not None:
        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("Linhas Fechamento", _formatar_inteiro(resumo["total_linhas"]))
        k2.metric("Faturamento Base", _formatar_brl(resumo["valor_total_base"]))
        k3.metric("Equipes (TOA)", _formatar_inteiro(resumo["total_equipes_cadastradas_sheets"]))
        k4.metric("Serviços / Valores", _formatar_inteiro(resumo["total_servicos_valores"]))
        k5.metric("Casamento Equipes", f"{resumo['taxa_casamento_equipes_pct']:.1f}%")

    nomes_abas = [
        "🗄️ Base & Importação",
        "⬇️ Exportação",
        "🎯 Metas & Regras",
        "💰 Preços & Veículos",
    ]
    abas = st.tabs(nomes_abas)
    with abas[0]:
        _renderizar_aba_banco(caminho_banco, resumo, metadados, pendencias, contrato_id=contrato_id)
    with abas[1]:
        _renderizar_aba_exportacao(caminho_banco, resumo)
    with abas[2]:
        _renderizar_aba_metas(contrato_id=contrato_id)
    with abas[3]:
        _renderizar_aba_precos_e_veiculos(caminho_banco, resumo, contrato_id=contrato_id)


def _navegar_para_view(destino: str) -> None:
    st.session_state["proxima_view_ativa"] = destino
    st.rerun()


def main() -> None:
    _inicializar_estado()
    contrato_ativo = st.session_state.get("contrato_ativo")

    if contrato_ativo is None:
        _renderizar_tela_selecao_contrato()
        return

    view_ativa = _renderizar_sidebar(contrato_ativo)

    if contrato_ativo == CONTRATO_FTE:
        banco_fte_str = st.session_state.get("banco_fte_ativo")
        caminho_fte = Path(banco_fte_str) if banco_fte_str else BANCO_FTE_PADRAO_PATH

        def _ao_atualizar_fte(caminho_atualizado: Path) -> None:
            _recarregar_resumo_banco_fte(caminho_atualizado, sincronizar_nuvem=True)
            _resetar_contexto_ia()

        def _ao_atualizar_config_fte(nova_cfg: dict[str, Any]) -> None:
            st.session_state["config_fte"] = nova_cfg
            _sincronizar_com_nuvem_se_ativo(CONFIG_FTE_PADRAO_PATH)
            _resetar_contexto_ia()

        if view_ativa == VIEW_CHAT:
            _renderizar_view_chatbot_fte()
        elif view_ativa == VIEW_PRODUCAO:
            renderizar_view_producao_metas_fte(
                caminho_banco=caminho_fte,
                resumo=st.session_state.get("resumo_banco_fte"),
                config_fte=st.session_state.get("config_fte") or carregar_config_fte(),
                on_abrir_configuracoes=lambda: _navegar_para_view(VIEW_PAINEL),
                on_banco_atualizado=_ao_atualizar_fte,
                on_config_atualizada=_ao_atualizar_config_fte,
            )
        elif view_ativa == VIEW_MAPA:
            renderizar_view_mapa_rota_fte(
                caminho_banco=caminho_fte,
                resumo=st.session_state.get("resumo_banco_fte"),
                on_abrir_configuracoes=lambda: _navegar_para_view(VIEW_PAINEL),
                on_voltar_auditoria=lambda: _navegar_para_view(VIEW_AUDITORIA),
            )
        elif view_ativa == VIEW_AUDITORIA:
            def _abrir_rota_no_mapa_fte(
                agente_alvo: str,
                data_iso_alvo: str | None,
            ) -> None:
                st.session_state["fte_mapa_drilldown_pendente"] = {
                    "agente": agente_alvo,
                    "data_iso": data_iso_alvo or "",
                    "origem": "Auditoria & Monitoramento",
                }
                _navegar_para_view(VIEW_MAPA)

            renderizar_view_auditoria_monitoramento_fte(
                caminho_banco=caminho_fte,
                resumo=st.session_state.get("resumo_banco_fte"),
                config_fte=st.session_state.get("config_fte") or carregar_config_fte(),
                on_abrir_configuracoes=lambda: _navegar_para_view(VIEW_PAINEL),
                on_abrir_rota_mapa=_abrir_rota_no_mapa_fte,
            )
        else:
            renderizar_view_painel_fte(
                caminho_banco=caminho_fte,
                resumo=st.session_state.get("resumo_banco_fte"),
                config_fte=st.session_state.get("config_fte") or carregar_config_fte(),
                on_banco_atualizado=_ao_atualizar_fte,
                on_config_atualizada=_ao_atualizar_config_fte,
                modo_dev=_eh_modo_dev(),
            )
        return

    if view_ativa == VIEW_CHAT:
        _renderizar_view_chatbot(contrato_id=contrato_ativo)
    elif view_ativa == VIEW_PRODUCAO:
        banco_ativo_str: str | None = st.session_state["banco_ativo"]
        caminho_banco = Path(banco_ativo_str) if banco_ativo_str else None

        renderizar_view_producao_metas(
            caminho_banco=caminho_banco,
            resumo=st.session_state["resumo_banco"],
            pendencias=st.session_state["pendencias_banco"],
            config_atual=st.session_state["config"],
            on_abrir_configuracoes=lambda: _navegar_para_view(VIEW_PAINEL),
            on_banco_atualizado=lambda cam: _recarregar_resumo_banco(cam, sincronizar_nuvem=True),
            on_resetar_ia=_resetar_contexto_ia,
            contrato_id=contrato_ativo,
        )
    elif view_ativa == VIEW_MAPA:
        banco_ativo_str = st.session_state["banco_ativo"]
        caminho_banco = Path(banco_ativo_str) if banco_ativo_str else None

        renderizar_view_mapa_rota(
            caminho_banco=caminho_banco,
            resumo=st.session_state["resumo_banco"],
            config_atual=st.session_state["config"],
            on_abrir_configuracoes=lambda: _navegar_para_view(VIEW_PAINEL),
            on_voltar_auditoria=lambda: _navegar_para_view(VIEW_AUDITORIA),
            contrato_id=contrato_ativo,
        )
    elif view_ativa == VIEW_AUDITORIA:
        banco_ativo_str = st.session_state["banco_ativo"]
        caminho_banco = Path(banco_ativo_str) if banco_ativo_str else None

        def _abrir_rota_no_mapa(
            ciclo_alvo: str | None,
            equipe_alvo: str,
            data_iso_alvo: str | None,
        ) -> None:
            st.session_state["mapa_drilldown_pendente"] = {
                "ciclo": ciclo_alvo or "Todos os ciclos",
                "equipe": equipe_alvo,
                "data_iso": data_iso_alvo or "",
                "origem": "Auditoria & Monitoramento",
            }
            _navegar_para_view(VIEW_MAPA)

        renderizar_view_auditoria_monitoramento(
            caminho_banco=caminho_banco,
            resumo=st.session_state["resumo_banco"],
            config_atual=st.session_state["config"],
            on_abrir_configuracoes=lambda: _navegar_para_view(VIEW_PAINEL),
            on_abrir_rota_mapa=_abrir_rota_no_mapa,
            contrato_id=contrato_ativo,
        )
    else:
        _renderizar_view_painel(contrato_id=contrato_ativo)


if __name__ == "__main__":
    main()
