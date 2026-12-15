"""Catálogo central de perfis de contrato (Contract Registry) e matriz de capacidades.

Define os contratos suportados pelo sistema com isolamento físico completo de
banco DuckDB, arquivo de configuração e diretório de migrações, além da matriz
de capacidades da base para informar de forma amigável sempre que um indicador
não existir no contrato ativo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.config import RAIZ_PROJETO

CONTRATO_CORTE: str = "corte_religacao"
CONTRATO_FTE: str = "fte_recadastro"
CONTRATO_CADASTRO: str = "cadastro_vistoria"
CONTRATOS_VALIDOS: tuple[str, ...] = (CONTRATO_CORTE, CONTRATO_FTE, CONTRATO_CADASTRO)

CAMPOS_CAPACIDADE: tuple[str, ...] = (
    "tem_faturamento",
    "tem_sla",
    "tem_duracao",
    "tem_veiculo",
    "tem_ciclo_explicito",
    "tem_gps",
    "tem_conversao_vendas",
)

ROTULOS_CAPACIDADES: dict[str, str] = {
    "tem_faturamento": "Faturamento (R$)",
    "tem_sla": "Controle de SLA",
    "tem_duracao": "Duração individual / deslocamento",
    "tem_veiculo": "Tipo de veículo (Moto / Carro)",
    "tem_ciclo_explicito": "Ciclo operacional explícito",
    "tem_gps": "Coordenadas GPS",
    "tem_conversao_vendas": "Conversão de Vendas (Se Liga - Recadastro)",
}


@dataclass(frozen=True)
class CapacidadesBase:
    """Matriz booleana de capacidades analíticas disponíveis na base do contrato."""

    tem_faturamento: bool
    tem_sla: bool
    tem_duracao: bool
    tem_veiculo: bool
    tem_ciclo_explicito: bool
    tem_gps: bool
    tem_conversao_vendas: bool

    def como_dict(self) -> dict[str, bool]:
        """Retorna todas as capacidades como dicionário ordenado."""
        return {
            "tem_faturamento": self.tem_faturamento,
            "tem_sla": self.tem_sla,
            "tem_duracao": self.tem_duracao,
            "tem_veiculo": self.tem_veiculo,
            "tem_ciclo_explicito": self.tem_ciclo_explicito,
            "tem_gps": self.tem_gps,
            "tem_conversao_vendas": self.tem_conversao_vendas,
        }

    def possui(self, capacidade: str) -> bool:
        """Verifica se a capacidade solicitada existe na base, validando o nome do campo."""
        chave = str(capacidade or "").strip()
        if chave not in CAMPOS_CAPACIDADE:
            validas = ", ".join(CAMPOS_CAPACIDADE)
            raise ValueError(
                f"Capacidade desconhecida: '{capacidade}'. Valores válidos: {validas}."
            )
        return bool(getattr(self, chave))


@dataclass(frozen=True)
class PerfilContrato:
    """Metadados, caminhos isolados e capacidades de um contrato operacional."""

    id: str
    nome: str
    nome_curto: str
    icone: str
    cor_destaque: str
    descricao: str
    subtitulo_sidebar: str
    caminho_banco: Path
    caminho_config: Path
    migracoes_dir: Path
    capacidades: CapacidadesBase
    mensagens_ausentes: dict[str, str] = field(default_factory=dict)
    metricas_disponiveis: tuple[str, ...] = field(default_factory=tuple)


PERFIS_CONTRATOS: dict[str, PerfilContrato] = {
    CONTRATO_CORTE: PerfilContrato(
        id=CONTRATO_CORTE,
        nome="Corte & Religação",
        nome_curto="Corte & Religação",
        icone="⚡",
        cor_destaque="#0EA5E9",
        descricao=(
            "Acompanhamento de produção de campo (corte, suspensão, supressão e religação) "
            "com metas por Moto/Carro, prazo de atendimento (SLA), faturamento, mapa e auditoria."
        ),
        subtitulo_sidebar="",
        caminho_banco=RAIZ_PROJETO / "producao_corte.duckdb",
        caminho_config=RAIZ_PROJETO / "config.json",
        migracoes_dir=RAIZ_PROJETO / "migrations",
        capacidades=CapacidadesBase(
            tem_faturamento=True,
            tem_sla=True,
            tem_duracao=True,
            tem_veiculo=True,
            tem_ciclo_explicito=True,
            tem_gps=True,
            tem_conversao_vendas=False,
        ),
        mensagens_ausentes={
            "tem_conversao_vendas": (
                "A base do contrato **Corte & Religação** não possui indicador de "
                "**Conversão de Vendas (Se Liga - Recadastro)**. Para medir eficiência "
                "operacional neste contrato, utilize **Taxa de Execução (%)**, "
                "**OS Concluídas vs. Improdutivas**, **SLA (%)** e **Faturamento (R$)**."
            ),
        },
        metricas_disponiveis=(
            "Total de OS e OS Concluídas / Improdutivas",
            "Metas por veículo (Moto: 500 / Carro: 60)",
            "Faturamento (R$) CAPEX / OPEX / ASD",
            "SLA (%), Duração e Tempo de Deslocamento",
            "Ciclos operacionais (DD/MM/AAAA) e Ritmo Diário",
            "Mapa GPS, Rota do Dia e Auditoria de Campo",
        ),
    ),
    CONTRATO_FTE: PerfilContrato(
        id=CONTRATO_FTE,
        nome="FTE",
        nome_curto="FTE",
        icone="📋",
        cor_destaque="#10B981",
        descricao=(
            "Acompanhamento das equipes de campo FTE "
            "(Sul, Norte e Metropolitana) com metas por agente, conversão de vendas, mapa e auditoria."
        ),
        subtitulo_sidebar="",
        caminho_banco=RAIZ_PROJETO / "producao_fte_recadastro.duckdb",
        caminho_config=RAIZ_PROJETO / "config_fte.json",
        migracoes_dir=RAIZ_PROJETO / "migrations" / "fte",
        capacidades=CapacidadesBase(
            tem_faturamento=False,
            tem_sla=False,
            tem_duracao=False,
            tem_veiculo=False,
            tem_ciclo_explicito=False,
            tem_gps=True,
            tem_conversao_vendas=True,
        ),
        mensagens_ausentes={
            "tem_faturamento": (
                "A base do contrato **FTE** não contém valores financeiros ou "
                "colunas de **Faturamento (R$)**. Como indicadores equivalentes disponíveis, "
                "utilize **Total de Visitas**, **Vendas (Se Liga - Recadastro)**, "
                "**Taxa de Conversão (%)** e **Atingimento de Meta por Agente**."
            ),
            "tem_sla": (
                "A base do contrato **FTE** não possui colunas de janela ou "
                "**Controle de SLA**. Você pode acompanhar a pontualidade e o ritmo de campo "
                "pelo carimbo **DATAHORAFIM**, **Visitas por Hora/Dia** e **Intervalos entre Visitas**."
            ),
            "tem_duracao": (
                "A base do contrato **FTE** não informa **Duração individual de "
                "atendimento ou tempo de deslocamento** por visita. Como alternativa, analise "
                "o **Ritmo Horário/Diário** e os intervalos entre registros consecutivos via **DATAHORAFIM**."
            ),
            "tem_veiculo": (
                "No contrato **FTE** não há distinção por **Tipo de Veículo "
                "(Moto / Carro)** — as metas são configuradas de forma **individual por agente** "
                "(com meta proporcional automática por equipe e regional)."
            ),
            "tem_ciclo_explicito": (
                "A base do contrato **FTE** não usa coluna explícita de **Ciclo "
                "Operacional**. Os recortes temporais devem ser feitos por **Data / Período "
                "(DATAHORAFIM)**, **Dia da Semana** ou **Arquivo de Carga**."
            ),
        },
        metricas_disponiveis=(
            "Total de Visitas e deduplicação por NRVISITA",
            "5 Categorias Oficiais (Vendas, Ausente, Recusa, Fraude, Outros)",
            "Taxa de Conversão (%) em Se Liga - Recadastro",
            "Hierarquia Regional → Equipe → Agente (108 agentes padrão)",
            "Meta editável por agente (padrão 50) e tipo de apontamento detalhado",
            "Coordenadas GPS e carimbo exato DATAHORAFIM",
        ),
    ),
    CONTRATO_CADASTRO: PerfilContrato(
        id=CONTRATO_CADASTRO,
        nome="Cadastro & Vistoria",
        nome_curto="Cadastro",
        icone="🗂️",
        cor_destaque="#8B5CF6",
        descricao=(
            "Acompanhamento de produção do contrato de Cadastro e Vistoria de Consumo "
            "(viabilidade, serviços comerciais, vistoria e verificação) com metas financeiras (R$) "
            "por Moto/Carro, visitas improdutivas, SLA, mapa e auditoria."
        ),
        subtitulo_sidebar="",
        caminho_banco=RAIZ_PROJETO / "producao_cadastro.duckdb",
        caminho_config=RAIZ_PROJETO / "config_cadastro.json",
        migracoes_dir=RAIZ_PROJETO / "migrations",
        capacidades=CapacidadesBase(
            tem_faturamento=True,
            tem_sla=True,
            tem_duracao=True,
            tem_veiculo=True,
            tem_ciclo_explicito=True,
            tem_gps=True,
            tem_conversao_vendas=False,
        ),
        mensagens_ausentes={
            "tem_conversao_vendas": (
                "A base do contrato **Cadastro & Vistoria** não possui indicador de "
                "**Conversão de Vendas (Se Liga - Recadastro)**. Para medir eficiência "
                "operacional neste contrato, utilize **Faturamento (R$) vs. Meta**, "
                "**Taxa de Execução (%)**, **OS Concluídas vs. Visitas Improdutivas** e **SLA (%)**."
            ),
        },
        metricas_disponiveis=(
            "Faturamento (R$) com metas financeiras por veículo (Moto: R$ 10.000 / Carro: R$ 24.000)",
            "Serviços Concluídos + Visitas Improdutivas remuneradas (R$ 11,82)",
            "Viabilidade, Serviços Comerciais, Vistoria e Verificação",
            "SLA (%), Duração e Tempo de Deslocamento",
            "Ciclos operacionais (DD/MM/AAAA) e Ritmo Diário financeiro",
            "Mapa GPS, Rota do Dia e Auditoria de Campo",
        ),
    ),
}


def validar_contrato_id(contrato_id: str) -> str:
    """Valida e normaliza o identificador do contrato, lançando ValueError se inválido."""
    chave = str(contrato_id or "").strip().lower()
    if chave not in PERFIS_CONTRATOS:
        disponiveis = ", ".join(CONTRATOS_VALIDOS)
        raise ValueError(
            f"Contrato inválido: '{contrato_id}'. Contratos disponíveis: {disponiveis}."
        )
    return chave


def obter_contrato(contrato_id: str) -> PerfilContrato:
    """Retorna o `PerfilContrato` correspondente ao identificador informado."""
    chave = validar_contrato_id(contrato_id)
    return PERFIS_CONTRATOS[chave]


def listar_contratos() -> list[PerfilContrato]:
    """Lista os perfis de contrato registrados na ordem oficial de exibição."""
    return [PERFIS_CONTRATOS[cid] for cid in CONTRATOS_VALIDOS]


def _resolver_perfil(contrato_ou_id: str | PerfilContrato) -> PerfilContrato:
    if isinstance(contrato_ou_id, PerfilContrato):
        return contrato_ou_id
    return obter_contrato(contrato_ou_id)


def verificar_capacidade(
    contrato_ou_id: str | PerfilContrato,
    capacidade: str,
) -> bool:
    """Indica se determinada capacidade existe na base do contrato."""
    perfil = _resolver_perfil(contrato_ou_id)
    return perfil.capacidades.possui(capacidade)


def mensagem_capacidade_ausente(
    contrato_ou_id: str | PerfilContrato,
    capacidade: str,
) -> str | None:
    """Retorna mensagem amigável quando a capacidade não existe na base, ou None se existir."""
    perfil = _resolver_perfil(contrato_ou_id)
    if perfil.capacidades.possui(capacidade):
        return None
    msg = perfil.mensagens_ausentes.get(capacidade)
    if msg:
        return msg
    rotulo = ROTULOS_CAPACIDADES.get(capacidade, capacidade)
    alternativas = "; ".join(perfil.metricas_disponiveis[:3])
    return (
        f"A base do contrato **{perfil.nome}** não possui o indicador **{rotulo}**. "
        f"Indicadores disponíveis neste contrato: {alternativas}."
    )


def descrever_capacidades_ausentes(
    contrato_ou_id: str | PerfilContrato,
) -> dict[str, str]:
    """Retorna mapa `{capacidade: mensagem_amigavel}` para todas as capacidades ausentes."""
    perfil = _resolver_perfil(contrato_ou_id)
    ausentes: dict[str, str] = {}
    for campo, disponivel in perfil.capacidades.como_dict().items():
        if not disponivel:
            msg = mensagem_capacidade_ausente(perfil, campo)
            if msg:
                ausentes[campo] = msg
    return ausentes


def resumo_capacidades_para_ui(
    contrato_ou_id: str | PerfilContrato,
) -> list[dict[str, Any]]:
    """Prepara lista estruturada das capacidades do contrato para exibição na interface."""
    perfil = _resolver_perfil(contrato_ou_id)
    itens: list[dict[str, Any]] = []
    for campo, disponivel in perfil.capacidades.como_dict().items():
        itens.append(
            {
                "capacidade": campo,
                "rotulo": ROTULOS_CAPACIDADES.get(campo, campo),
                "disponivel": disponivel,
                "mensagem_ausente": None if disponivel else mensagem_capacidade_ausente(perfil, campo),
            }
        )
    return itens
