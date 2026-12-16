"""Configuração fixa dos três contratos e medição por chamada."""

import re
from dataclasses import dataclass

from core.contratos import validar_contrato_id


# USD por milhão de tokens (entrada, saída incluindo pensamento, entrada em cache).
# https://aistudio.google.com/docs/pricing — tabela padrão consultada em 16/12/2026.
TARIFAS = {
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-3.5-flash-lite": (0.30, 2.50, 0.03),
}


@dataclass(frozen=True)
class ConfigIA:
    sql: str
    resposta: str
    analise: str
    roteamento: bool = True
    validar: bool = True
    correcoes: int = 2

    def __post_init__(self):
        for modelo in (self.sql, self.resposta, self.analise):
            if not isinstance(modelo, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", modelo):
                raise ValueError("Informe o identificador do modelo Gemini, sem espaços.")
        if type(self.correcoes) is not int or not 0 <= self.correcoes <= 5:
            raise ValueError("Use de 0 a 5 correções.")
        if type(self.roteamento) is not bool or type(self.validar) is not bool:
            raise ValueError("Opção de IA inválida.")


MODELO_PADRAO = "gemini-3.5-flash-lite"
CONFIG_IA_PADRAO = ConfigIA(
    sql=MODELO_PADRAO,
    resposta=MODELO_PADRAO,
    analise=MODELO_PADRAO,
    roteamento=False,
    validar=True,
    correcoes=2,
)


def carregar_ia(contrato: str) -> ConfigIA:
    validar_contrato_id(contrato)
    return CONFIG_IA_PADRAO


def medir(interacao, etapa: str, modelo: str, segundos: float) -> dict:
    uso = getattr(interacao, "usage", None)
    def ler(chave):
        return uso.get(chave) if isinstance(uso, dict) else getattr(uso, chave, None)

    entrada, saida = ler("total_input_tokens"), ler("total_output_tokens")
    cache = ler("total_cached_tokens") or 0
    pensamento = ler("total_thought_tokens") or 0
    custo = None
    if modelo in TARIFAS and entrada is not None and saida is not None:
        a, b, c = TARIFAS[modelo]
        custo = (max(0, entrada - cache) * a + (saida + pensamento) * b + cache * c) / 1_000_000
    return dict(etapa=etapa, modelo=modelo, segundos=round(segundos, 3), entrada=entrada,
                saida=saida, pensamento=pensamento, cache=cache, custo_usd=custo)


def custo_total(chamadas):
    if any(c["custo_usd"] is None for c in chamadas):
        return None
    return sum(c["custo_usd"] for c in chamadas)
