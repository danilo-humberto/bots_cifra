from datetime import date
from types import SimpleNamespace

import duckdb
import pytest

from core.agente import perguntar_ao_agente
from core.avaliacao_ia import conferir_gabarito, preparar_base
from core.contratos import CONTRATOS_VALIDOS, CONTRATO_CORTE, CONTRATO_FTE, CONTRATO_CADASTRO
from core.ia import ConfigIA, carregar_ia, custo_total, medir
from core.semantica import divergencia_sql, dicionario


class API:
    def __init__(self, *respostas):
        self.interactions = self
        self.chamadas = []
        self.respostas = iter(respostas)

    def create(self, **kwargs):
        self.chamadas.append(kwargs)
        resultado = next(self.respostas)
        steps = []
        if isinstance(resultado, tuple):
            nome, sql = resultado
            steps.append(SimpleNamespace(type="function_call", id="consulta", name=nome, arguments={"sql": sql}))
        return SimpleNamespace(steps=steps, id=str(len(self.chamadas)), output_text=resultado,
                               usage={"total_input_tokens": 50, "total_output_tokens": 10})


@pytest.mark.parametrize("contrato", CONTRATOS_VALIDOS)
def test_referencia(contrato):
    assert conferir_gabarito(contrato) == 18


@pytest.mark.parametrize("contrato", CONTRATOS_VALIDOS)
def test_modelos_correcao_e_resposta(tmp_path, contrato):
    arquivo = tmp_path / "teste.duckdb"
    with duckdb.connect(str(arquivo)) as con:
        preparar_base(con, contrato)
    fte = contrato == CONTRATO_FTE
    campos = dicionario(contrato)
    tabela = "vw_visitas_fte_enriquecida" if fte else "vw_fechamento_enriquecido"
    tool = "consultar_sql_analitico_fte" if fte else "consultar_sql_analitico"
    def consulta(col):
        return tool, f"SELECT {col} AS grupo, COUNT(*) AS total FROM {tabela} GROUP BY 1"

    client = API(consulta(campos["município do atendimento"]), consulta(campos["regional"]), "Sul e Norte")
    r = perguntar_ao_agente("Mostre os totais por regional.", caminho_banco=arquivo, contrato_id=contrato,
                           config_ia=ConfigIA("forte", "leve", "gerente"), client=client)
    assert r.texto == "Sul e Norte"
    assert [c["model"] for c in client.chamadas] == ["forte", "forte", "leve"]
    assert r.correcoes == 1 and r.ferramentas_usadas[0].resultado["divergencia_semantica"]
    assert r.ferramentas_usadas[1].resultado["total_linhas_retornadas"] == 2
    assert "previous_interaction_id" not in client.chamadas[-1]
    assert "tools" not in client.chamadas[-1] and "SELECT" not in client.chamadas[-1]["input"]
    assert len(r.chamadas) == 3 and custo_total(r.chamadas) is None


def test_padrao_unico(monkeypatch):
    for nome in ("GEMINI_MODEL", "GEMINI_MODEL_SQL", "GEMINI_MODEL_RESPONSE", "GEMINI_MODEL_REASONING"):
        monkeypatch.setenv(nome, "antigo")
    monkeypatch.setenv("ENABLE_SEMANTIC_VALIDATION", "false")
    monkeypatch.setenv("ENABLE_MODEL_ROUTING", "true")
    monkeypatch.setenv("SQL_MAX_RETRIES", "0")
    modelo = "gemini-3.5-flash-lite"
    for contrato in CONTRATOS_VALIDOS:
        assert carregar_ia(contrato) == ConfigIA(modelo, modelo, modelo, False, True, 2)


def test_preferencias_e_tarifas():
    with pytest.raises(ValueError):
        ConfigIA("sql", " ", "abc")
    uso = SimpleNamespace(usage=dict(total_input_tokens=100, total_output_tokens=15,
                                     total_cached_tokens=10, total_thought_tokens=5))
    item = medir(uso, "SQL", "gemini-4-hydrogen", 1)
    assert custo_total([item]) == pytest.approx((90*1.5+10*0.075+20*7.5)/1e6)
    assert custo_total([medir(None, "SQL", "gemini-4-hydrogen", 1)]) is None


def test_limite_e_bloqueios(tmp_path):
    api = API(("consultar_sql_analitico", "SELECT nome_morador FROM fechamento"))
    resp = perguntar_ao_agente("Quais os moradores?", caminho_banco=tmp_path / "inexistente",
                               config_ia=ConfigIA("a", "b", "c", False, False, 0), client=api)
    assert resp.ferramentas_usadas[0].resultado["bloqueado_seguranca"]
    assert api.chamadas[0]["model"] == "b" and not resp.correcoes
    assert "Não consegui validar" in resp.texto


def test_semantica():
    hoje = date(2026, 12, 16)
    assert divergencia_sql("Faturamento", "SELECT SUM(valor_item_original) FROM t", CONTRATO_CADASTRO, hoje)
    assert divergencia_sql("Quantas visitas hoje?", "SELECT COUNT(*) FROM t", CONTRATO_FTE, hoje)
    assert divergencia_sql("Produção por regional", "SELECT cidade AS origem FROM t GROUP BY origem", CONTRATO_CORTE, hoje)
    assert not divergencia_sql("Qual cidade da regional Norte?", "SELECT cidade, COUNT(*) FROM t WHERE origem='Norte' GROUP BY 1", CONTRATO_CORTE, hoje)
    assert divergencia_sql("Quantas vendas?", "SELECT COUNT(*) FROM t", CONTRATO_FTE, hoje)
    assert divergencia_sql("OS concluídas", "SELECT COUNT(*) FROM t WHERE status_norm='nao concluido'", CONTRATO_CORTE, hoje)
    assert divergencia_sql("Qual cidade da regional Sul?", "SELECT cidade FROM t GROUP BY 1", CONTRATO_CADASTRO, hoje)


def test_analise_e_modo_unico(tmp_path):
    banco = tmp_path / "teste.duckdb"
    with duckdb.connect(str(banco)) as con:
        preparar_base(con, CONTRATO_CORTE)
    for roteamento in (False, True):
        api = API(("consultar_sql_analitico", "SELECT SUM(valor_final) FROM vw_fechamento_enriquecido"), "100")
        resp = perguntar_ao_agente("Analise o faturamento.", caminho_banco=banco, client=api, somente_sql=True,
                                   config_ia=ConfigIA("forte", "leve", "gerente", roteamento))
        assert resp.texto == "100"
        assert [c["model"] for c in api.chamadas] == (["forte", "gerente"] if roteamento else ["leve", "leve"])


def test_comparacao_nao_confunde_consulta_correta_com_resposta_errada(tmp_path, monkeypatch):
    import json
    from core import agente, avaliacao_ia as avaliacao

    caso = next(iter(avaliacao.casos(CONTRATO_CORTE)))
    monkeypatch.setattr(avaliacao, "RAIZ_PROJETO", tmp_path)
    monkeypatch.setattr(avaliacao, "casos", lambda cid: [caso])
    monkeypatch.setattr(avaliacao, "carregar_ia", lambda cid: ConfigIA("sql", "leve", "analise"))
    consulta = ("consultar_sql_analitico", caso[1])
    cliente = API(consulta, "99", consulta, "6")
    monkeypatch.setattr(agente, "_criar_cliente", lambda api_key: cliente)
    progresso = []
    avaliacao.comparar(CONTRATO_CORTE, "chave-ficticia", progresso.append)
    relatorio = (tmp_path / f"avaliacao_ia_{CONTRATO_CORTE}.json").read_text(encoding="utf-8")
    linhas = json.loads(relatorio)["linhas"]
    assert "chave-ficticia" not in relatorio and progresso == [0.5, 1]
    assert [l["sql_correto"] for l in linhas] == [True, True]
    assert [l["acerto"] for l in linhas] == [False, True]


@pytest.mark.parametrize("contrato", CONTRATOS_VALIDOS)
def test_painel_sem_ia(contrato):
    from streamlit.testing.v1 import AppTest

    script = f"""
from unittest.mock import patch
import streamlit as st
import app
from dominio.fte import ui_config as fte

def vazio(*args, **kwargs):
    st.write("ok")

with patch.object(app, "_eh_modo_dev", return_value=True):
    if {contrato!r} == {CONTRATO_FTE!r}:
        with patch.multiple(fte, _renderizar_aba_banco_fte=vazio, _renderizar_aba_agentes_fte=vazio,
                            _renderizar_aba_metas_fte=vazio, _renderizar_aba_exportacao_fte=vazio):
            fte.renderizar_view_painel_fte(None, None, {{}}, vazio, renderizar_aba_sync_api_cb=vazio)
    else:
        st.session_state.update(resumo_banco=None, metadados_banco=None, pendencias_banco=None, banco_ativo=None)
        with patch.multiple(app, _renderizar_aba_banco=vazio, _renderizar_aba_exportacao=vazio,
                            _renderizar_aba_metas=vazio, _renderizar_aba_precos_e_veiculos=vazio):
            app._renderizar_view_painel({contrato!r})
"""
    tela = AppTest.from_string(script, default_timeout=60).run()
    assert not tela.exception
    assert len(tela.tabs) == (5 if contrato == CONTRATO_FTE else 4)
    assert all("Artificial" not in aba.label for aba in tela.tabs)
