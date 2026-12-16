"""Testes unitários do loop de Function Calling em agente.py (sem chamada real à rede)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from core.agente import perguntar_ao_agente
from core.contratos import CONTRATO_CADASTRO, CONTRATO_CORTE, obter_contrato
from core.config import config_padrao
from core.dados import preparar_dataframe


@pytest.mark.parametrize("contrato_id", [CONTRATO_CORTE, CONTRATO_CADASTRO])
def test_ranking_diario_separa_regional_cidade_e_dia(tmp_path, contrato_id):
    from datetime import datetime, timedelta, timezone
    from io import BytesIO
    from dominio.corte.banco import inicializar_banco_corte, adicionar_ou_atualizar_ciclo_fechamento
    from dominio.cadastro.banco import inicializar_banco_cadastro, adicionar_ou_atualizar_ciclo_cadastro

    banco = tmp_path / f"{contrato_id}.duckdb"
    if contrato_id == CONTRATO_CADASTRO:
        inicializar_banco_cadastro(banco)
        importar = adicionar_ou_atualizar_ciclo_cadastro
    else:
        inicializar_banco_corte(banco)
        importar = adicionar_ou_atualizar_ciclo_fechamento
    hoje = datetime.now(timezone(timedelta(hours=-3))).date()
    linhas = ["data;ciclo;equipe;status_atividade;ordem_servico;descricao_servico;origem;cidade"]
    for n, (origem, cidade, status) in enumerate([
        ("Metropolitano", "Aracaju", "concluido"),
        ("Metropolitana", "Socorro", "concluido"),
        ("Metropolitana", "Socorro", "concluido"),
        ("Metropolitana", "Aracaju", "concluido"),
        ("Sul", "Estancia", "concluido"),
        ("Sul", "Estancia", "concluido"),
        ("Sul", "Estancia", "concluido"),
        ("Sul", "Estancia", "pendente"),
        ("Sul", "Estancia", "nao concluido"),
    ]):
        linhas.append(f"{hoje};10/12/2026;SER108T;{status};{100+n};Teste;{origem};{cidade}")
    linhas.append(linhas[5])  # Repetição da mesma OS concluída no Sul.
    linhas.append(f"{hoje-timedelta(days=2)};10/12/2026;SER108T;concluido;900;Teste;Sul;Estancia")
    importar(
        BytesIO("\n".join(linhas).encode()), caminho_banco=banco, nome_arquivo="base.csv",
    )

    def consultar(pergunta):
        return perguntar_ao_agente(pergunta, caminho_banco=banco, contrato_id=contrato_id, client=object())

    regional = consultar("Qual regional produziu mais hoje?")
    assert regional.ferramentas_usadas[0].resultado["ranking"] == [
        {"nome": "Metropolitana", "concluidas": 4}, {"nome": "Sul", "concluidas": 3},
    ]
    assert "Metropolitana" in regional.texto and "ESTANCIA" not in regional.texto
    cidade = consultar("Qual município produziu mais hoje?")
    assert cidade.ferramentas_usadas[0].resultado["ranking"][0] == {"nome": "ESTANCIA", "concluidas": 3}
    sem_carga = consultar("Qual regional produziu mais ontem?").texto
    assert "Não há registros" in sem_carga and obter_contrato(contrato_id).nome in sem_carga
    assert "Sul" in consultar(f"Produção por regional em {hoje-timedelta(days=2):%d/%m/%Y}").texto


class _FakeInteractionsResource:
    """Simula duas rodadas da Interactions API: function_call -> resposta final."""

    def __init__(self) -> None:
        self.chamadas: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.chamadas.append(kwargs)
        if len(self.chamadas) == 1:
            return SimpleNamespace(
                id="int_step_1",
                steps=[
                    SimpleNamespace(
                        type="function_call",
                        id="call_1",
                        name="contar_os_ciclo",
                        arguments={"ciclo": "13/11-14/12"},
                    )
                ],
                output_text=None,
            )

        return SimpleNamespace(
            id="int_step_2",
            steps=[],
            output_text="No ciclo 13/11-14/12 foram realizadas 2 OS concluídas.",
        )


def test_perguntar_ao_agente_executa_function_calling_e_retorna_auditoria() -> None:
    df = preparar_dataframe(
        pd.DataFrame(
            [
                {
                    "equipe": "Equipe A",
                    "ciclo": "13/11-14/12",
                    "status_atividade": "Concluído",
                    "ordem_servico": "101",
                    "nome_morador": "Sigiloso",
                },
                {
                    "equipe": "Equipe A",
                    "ciclo": "13/11-14/12",
                    "status_atividade": "Concluído",
                    "ordem_servico": "102",
                    "nome_morador": "Sigiloso 2",
                },
            ]
        )
    )

    fake_interactions = _FakeInteractionsResource()
    fake_client = SimpleNamespace(interactions=fake_interactions)

    resposta = perguntar_ao_agente(
        pergunta="Quantas OS foram realizadas no ciclo 13/11-14/12?",
        df=df,
        config=config_padrao(),
        client=fake_client,
    )

    assert "2 OS concluídas" in resposta.texto
    assert resposta.interaction_id == "int_step_2"
    assert len(resposta.ferramentas_usadas) == 1
    assert resposta.ferramentas_usadas[0].nome == "contar_os_ciclo"
    assert resposta.ferramentas_usadas[0].resultado["os_realizadas"] == 2
    assert resposta.ferramentas_usadas[0].erro is False

    # Confirma que a segunda chamada reenviou tools, system_instruction e previous_interaction_id
    assert len(fake_interactions.chamadas) == 2
    segunda = fake_interactions.chamadas[1]
    assert segunda["previous_interaction_id"] == "int_step_1"
    assert "tools" in segunda and "system_instruction" in segunda

    # Confirma que nenhum dado LGPD trafegou no payload enviado de volta ao LLM
    payload_enviado = json.dumps(segunda["input"], ensure_ascii=False)
    assert "Sigiloso" not in payload_enviado
