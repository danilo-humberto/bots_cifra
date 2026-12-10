"""Testes unitários e de integração para geração determinística de gráficos (graficos.py)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pandas as pd

from core.agente import perguntar_ao_agente
from dominio.corte.banco import (
    agrupar_por_dimensao_banco,
    os_por_ciclo_banco,
    ranking_equipes_banco,
    reconstruir_banco_completo,
)
from core.config import config_padrao
from core.dados import (
    agrupar_por_dimensao,
    os_por_ciclo,
    preparar_dataframe,
    ranking_equipes,
)
from dominio.corte.graficos import (
    construir_grafico_altair,
    construir_paineis_metas,
    gerar_especificacao_grafico,
)
from tests.test_dados import _df_sintetico_base


def _criar_banco_enriquecido(tmp_path):
    df = _df_sintetico_base()
    df["cidade"] = [
        "Aracaju",
        "Aracaju",
        "Aracaju",
        "Aracaju",
        "Nossa Senhora do Socorro",
        "São Cristóvão",
        "Aracaju",
        "Aracaju",
    ]
    df["bairro"] = [
        "Centro",
        "Centro",
        "Centro",
        "Atalaia",
        "Marcos Freire",
        "Eduardo Gomes",
        "Centro",
        "Jardins",
    ]
    df["motivo_nao_execucao"] = [
        "Cliente ausente",
        None,
        None,
        None,
        None,
        "Acesso bloqueado",
        "Endereço não localizado",
        None,
    ]
    df["descricao_servico"] = "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE"
    df["Valor Item"] = [13.37, 26.0, 26.0, 26.0, 26.0, 0.0, 0.0, 26.0]

    planilha = tmp_path / "enriquecida.xlsx"
    banco = tmp_path / "enriquecida.duckdb"
    df.to_excel(planilha, index=False, engine="openpyxl")
    reconstruir_banco_completo(planilha, caminho_banco=banco)
    return df, banco


def test_paridade_consultas_graficos_duckdb_e_pandas(tmp_path) -> None:
    df_raw, banco = _criar_banco_enriquecido(tmp_path)
    df_pd = preparar_dataframe(df_raw)

    # Compara campos comuns (os_por_ciclo_banco traz também valor_total)
    duck_ciclos = os_por_ciclo_banco(banco, deduplicar_os=True)
    pd_ciclos = os_por_ciclo(df_pd, deduplicar_os=True)
    assert len(duck_ciclos["itens"]) == len(pd_ciclos["itens"])
    for d_item, p_item in zip(duck_ciclos["itens"], pd_ciclos["itens"]):
        assert d_item["ciclo"] == p_item["ciclo"]
        assert d_item["os_realizadas"] == p_item["os_realizadas"]

    duck_rank = ranking_equipes_banco(banco, ciclo="13/11-14/12")
    pd_rank = ranking_equipes(df_pd, ciclo="13/11-14/12")
    assert [(i["equipe"], i["os_realizadas"]) for i in duck_rank["itens"]] == [
        (i["equipe"], i["os_realizadas"]) for i in pd_rank["itens"]
    ]

    assert agrupar_por_dimensao_banco(
        banco, "cidade", ciclo="13/11-14/12", apenas_concluidas=True
    ) == agrupar_por_dimensao(df_pd, "cidade", ciclo="13/11-14/12", apenas_concluidas=True)

    assert agrupar_por_dimensao_banco(
        banco, "motivo_nao_execucao", ciclo="13/11-14/12", apenas_concluidas=False, deduplicar_os=False
    ) == agrupar_por_dimensao(
        df_pd, "motivo_nao_execucao", ciclo="13/11-14/12", apenas_concluidas=False, deduplicar_os=False
    )


def test_todos_os_8_tipos_de_grafico_geram_vegalite_valido(tmp_path) -> None:
    _, banco = _criar_banco_enriquecido(tmp_path)
    cfg = config_padrao()
    cfg["metas"] = {"Moto": 2, "Carro": 1}
    cfg["mapa_veiculos"] = {"Equipe B": "Carro"}

    casos = [
        {"tipo": "metas_equipes", "ciclo": "13/11-14/12"},
        {"tipo": "os_por_ciclo"},
        {"tipo": "faturamento_por_ciclo"},
        {"tipo": "faturamento_por_servico", "ciclo": "13/11-14/12"},
        {"tipo": "status_atividades", "ciclo": "13/11-14/12"},
        {"tipo": "ranking_equipes", "ciclo": "13/11-14/12", "top_n": 10},
        {"tipo": "motivos_nao_execucao", "ciclo": "13/11-14/12"},
        {"tipo": "producao_por_dimensao", "dimensao": "cidade", "ciclo": "13/11-14/12"},
    ]

    for params in casos:
        payload, spec = gerar_especificacao_grafico(
            config=cfg,
            caminho_banco=banco,
            **params,
        )
        assert payload["gerado"] is True, f"Falhou para {params}: {payload}"
        assert spec is not None
        chart = construir_grafico_altair(spec)
        vegalite = chart.to_dict()
        assert "layer" in vegalite
        assert len(spec.dados) >= 1


def test_grafico_bloqueia_dimensao_lgpd(tmp_path) -> None:
    _, banco = _criar_banco_enriquecido(tmp_path)
    payload, spec = gerar_especificacao_grafico(
        tipo="producao_por_dimensao",
        dimensao="nome_morador",
        config=config_padrao(),
        caminho_banco=banco,
    )
    assert payload["gerado"] is False
    assert spec is None
    assert "inválida" in payload["erro"].lower()


def test_agente_retorna_grafico_quando_aciona_gerar_grafico(tmp_path) -> None:
    _, banco = _criar_banco_enriquecido(tmp_path)

    class _FakeInteractionsGrafico:
        def __init__(self) -> None:
            self.chamadas: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> Any:
            self.chamadas.append(kwargs)
            if len(self.chamadas) == 1:
                return SimpleNamespace(
                    id="int_g1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="call_g1",
                            name="gerar_grafico",
                            arguments={"tipo": "faturamento_por_ciclo"},
                        )
                    ],
                    output_text=None,
                )
            return SimpleNamespace(
                id="int_g2",
                steps=[],
                output_text="Aqui está o gráfico de faturamento por ciclo!",
            )

    fake_client = SimpleNamespace(interactions=_FakeInteractionsGrafico())
    resposta = perguntar_ao_agente(
        pergunta="Gere um gráfico de faturamento por ciclo",
        caminho_banco=banco,
        config=config_padrao(),
        client=fake_client,
    )

    assert len(resposta.graficos) == 1
    assert resposta.graficos[0].tipo == "faturamento_por_ciclo"
    assert resposta.ferramentas_usadas[0].nome == "gerar_grafico"
    assert resposta.ferramentas_usadas[0].resultado["gerado"] is True
    assert construir_grafico_altair(resposta.graficos[0]).to_dict()["layer"]


def test_panorama_completo_metas_representa_100_por_cento_das_131_equipes() -> None:
    """Reproduz o cenário real (27 bateram + 104 abaixo) garantindo que ninguém suma do gráfico."""
    linhas = []
    for i in range(1, 28):
        qtd = 5 + (i % 4)
        for j in range(qtd):
            linhas.append(
                {
                    "equipe": f"SER{i:03d}T",
                    "ciclo": "10/10/2026",
                    "status_atividade": "Concluído",
                    "ordem_servico": f"B_{i}_{j}",
                }
            )
    for i in range(28, 132):
        qtd = i % 5
        if qtd == 0:
            linhas.append(
                {
                    "equipe": f"SER{i:03d}T",
                    "ciclo": "10/10/2026",
                    "status_atividade": "Pendente",
                    "ordem_servico": f"P_{i}",
                }
            )
        else:
            for j in range(qtd):
                linhas.append(
                    {
                        "equipe": f"SER{i:03d}T",
                        "ciclo": "10/10/2026",
                        "status_atividade": "Concluído",
                        "ordem_servico": f"A_{i}_{j}",
                    }
                )

    df = preparar_dataframe(pd.DataFrame(linhas))
    cfg = config_padrao()
    cfg["metas"] = {"Moto": 5, "Carro": 2}

    payload, spec = gerar_especificacao_grafico(
        tipo="metas_equipes",
        ciclo="10/10/2026",
        config=cfg,
        df=df,
    )
    assert payload["gerado"] is True
    assert spec is not None
    assert spec.metadados["modo_visual"] == "panorama_completo"
    assert len(spec.dados) == 131
    assert spec.metadados["total_bateram_meta"] == 27
    assert spec.metadados["total_nao_bateram_meta"] == 104

    paineis = construir_paineis_metas(spec)
    assert set(paineis.keys()) == {"rosca", "faixas", "todas_equipes"}
    for nome_painel, chart in paineis.items():
        vl = chart.to_dict()
        assert "layer" in vl, f"Painel {nome_painel} inválido"

    payload_f, spec_f = gerar_especificacao_grafico(
        tipo="metas_equipes",
        ciclo="10/10/2026",
        filtro_meta="nao_bateram",
        top_n=15,
        config=cfg,
        df=df,
    )
    assert payload_f["gerado"] is True
    assert spec_f is not None
    assert spec_f.metadados["modo_visual"] == "barras_detalhadas"
    assert len(spec_f.dados) == 15
    assert all(d["status_meta"] == "Abaixo da meta" for d in spec_f.dados)
    os_vals = [d["os_realizadas"] for d in spec_f.dados]
    assert os_vals == sorted(os_vals, reverse=True)
    assert construir_grafico_altair(spec_f).to_dict()["layer"]
