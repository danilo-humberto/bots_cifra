"""Testes unitários do loop de Function Calling em agente.py (sem chamada real à rede)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pandas as pd

from core.agente import perguntar_ao_agente
from core.config import config_padrao
from core.dados import preparar_dataframe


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
