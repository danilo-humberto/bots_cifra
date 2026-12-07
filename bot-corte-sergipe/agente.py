"""Agente conversacional com Google Gemini (SDK oficial google-genai) e Function Calling.

Princípios arquiteturais:
- Usa a Interactions API atual (`client.interactions.create`) do SDK `google-genai`.
- Toda contagem, soma e verificação de meta é executada localmente por funções
  determinísticas de `dados.py` (nunca "de cabeça" pelo LLM).
- Nenhum dado pessoal de cliente (LGPD) é enviado à API externa; apenas métricas
  agregadas e nomes operacionais de equipes/ciclos trafegam nos retornos das ferramentas.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from google import genai

from banco import (
    LIMITE_LINHAS_SQL_MAXIMO,
    LIMITE_LINHAS_SQL_PADRAO,
    avaliar_metas_banco,
    comparar_ciclos_banco,
    consultar_faturamento_banco,
    consultar_pendencias_cadastro_banco,
    consultar_ritmo_diario_equipes_banco,
    consultar_sql_analitico_banco,
    consultar_tempos_e_sla_banco,
    contar_operadores_banco,
    contar_os_ciclo_banco,
    listar_ciclos_banco,
    resumo_banco,
)
from config import MODO_CONTAGEM_UNICA, VEICULO_PADRAO
from dados import (
    DIMENSOES_GRAFICO_PERMITIDAS,
    avaliar_metas,
    contar_operadores,
    contar_os_ciclo,
    listar_ciclos,
    resumo_planilha,
)
from graficos import (
    EspecificacaoGrafico,
    FORMATOS_VALOR_GRAFICO,
    METRICAS_COMPARATIVO_VALIDAS,
    TIPOS_GRAFICO_DINAMICO,
    TIPOS_GRAFICO_VALIDOS,
    gerar_especificacao_grafico,
    gerar_grafico_dinamico_sql,
)

MODELO_PADRAO: str = "gemini-4-hydrogen"
MODELOS_SUGERIDOS: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
)


def montar_atalhos_executivos(
    ciclos: list[str],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Monta atalhos executivos (diretoria) e operacionais/visuais adaptados aos ciclos carregados."""
    ciclo_ultimo = ciclos[-1] if ciclos else "último ciclo"
    ciclo_anterior = ciclos[-2] if len(ciclos) >= 2 else None

    if ciclo_anterior:
        atalhos_executivos = [
            {
                "rotulo": "📊 Resumo executivo do último ciclo",
                "pergunta": (
                    f"Faça um resumo executivo do ciclo {ciclo_ultimo} com OS concluídas, "
                    f"faturamento, metas, SLA, improdutividade e comparativo frente a {ciclo_anterior}."
                ),
            },
            {
                "rotulo": "📉 Top 10 quedas de produção",
                "pergunta": (
                    f"Quais foram as Top 10 quedas e maiores altas de produção entre {ciclo_anterior} "
                    f"e {ciclo_ultimo}? Gere também o gráfico comparativo."
                ),
            },
            {
                "rotulo": "💰 Faturamento CAPEX vs OPEX",
                "pergunta": (
                    "Analise o faturamento CAPEX vs OPEX por ciclo (indicando quais ciclos possuem "
                    "dados preenchidos) e gere um gráfico dinâmico de barras."
                ),
            },
            {
                "rotulo": "🔄 Comparar último vs. anterior",
                "pergunta": (
                    f"Compare o ciclo {ciclo_ultimo} com {ciclo_anterior}: produção, faturamento, "
                    "variação de improdutividade (em p.p.) e motivos de não execução que mais mudaram."
                ),
            },
        ]
    else:
        atalhos_executivos = [
            {
                "rotulo": "📊 Resumo executivo do último ciclo",
                "pergunta": (
                    f"Faça um resumo executivo do ciclo {ciclo_ultimo} com OS concluídas, "
                    "faturamento, metas, SLA e taxa de improdutividade."
                ),
            },
            {
                "rotulo": "💰 Faturamento CAPEX vs OPEX",
                "pergunta": (
                    "Analise o faturamento CAPEX vs OPEX disponível na base e gere um gráfico dinâmico."
                ),
            },
            {
                "rotulo": "🎯 Metas no ciclo atual",
                "pergunta": f"Quem bateu e quem não bateu a meta no ciclo {ciclo_ultimo}?",
            },
            {
                "rotulo": "👥 Operadores ativos",
                "pergunta": f"Quantos operadores trabalharam no ciclo {ciclo_ultimo}?",
            },
        ]

    atalhos_visuais = [
        {
            "rotulo": f"🎯 Gráfico de metas ({ciclo_ultimo})",
            "pergunta": f"Gere um gráfico de desempenho vs meta no ciclo {ciclo_ultimo}",
        },
        {
            "rotulo": "📈 Faturamento por ciclo",
            "pergunta": "Gere um gráfico de faturamento por ciclo",
        },
        {
            "rotulo": "⚡ Dispersão: dias × produção",
            "pergunta": (
                f"Gere um gráfico de dispersão comparando dias trabalhados e OS concluídas por "
                f"equipe no ciclo {ciclo_ultimo}, diferenciando Moto e Carro por cor."
            ),
        },
        {
            "rotulo": "🕒 Tempos e SLA por dia",
            "pergunta": (
                f"Mostre o tempo médio de atendimento, deslocamento e taxa de SLA por dia da semana "
                f"no ciclo {ciclo_ultimo} com um gráfico dinâmico."
            ),
        },
    ]
    return atalhos_executivos, atalhos_visuais

SYSTEM_PROMPT: str = """Você é o assistente analítico operacional do projeto Bot Corte Sergipe (contrato de corte e religação).

Regras obrigatórias de conduta:
1. Responda sempre em português do Brasil, de forma clara, objetiva, amigável e bem organizada (use listas ou tabelas Markdown quando houver várias equipes).
2. NUNCA invente, estime ou faça contas de cabeça. Para qualquer número, contagem de operadores, quantidade de OS ou avaliação de metas, você DEVE acionar as ferramentas disponíveis.
3. Ciclos: as ferramentas entendem formatos exatos (ex.: `10/10/2026`), mês/ano em português ou número (ex.: `"outubro de 2026"`, `"out/26"`, `"10/2026"`), termos relativos (`"último ciclo"`, `"ciclo anterior"`, `"primeiro ciclo"`) e intervalos quando inequívocos. Se o ciclo for ambíguo (ex.: mês presente em mais de um ano) ou não existir, informe claramente os ciclos sugeridos/disponíveis em ordem cronológica. Se a ferramenta retornar `observacao_ciclo`, deixe transparente qual ciclo oficial foi consultado.
4. Se o usuário perguntar sobre OS realizadas ou metas sem informar o ciclo:
   - Primeiro consulte `listar_ciclos`.
   - Se houver apenas 1 ciclo na planilha, use esse ciclo automaticamente e deixe claro qual ciclo foi consultado.
   - Se houver múltiplos ciclos, pergunte qual ciclo ele deseja analisar listando as opções disponíveis (ou consulte o mais relevante se ele pedir "todos").
5. Ao responder sobre metas:
   - Mostre claramente as metas aplicadas (Moto e Carro), quem bateu a meta e quem não bateu, indicando o nome do colaborador/equipe, tipo de veículo (já carregado automaticamente da tabela `equipes` / `'Códigos TOA'`), produção realizada, meta, percentual atingido, saldo faltante ou excedente, **dias trabalhados** e **média diária de OS**.
   - Se houver equipes abaixo da meta com `ciclo_parcial = true` (principalmente quando `ritmo_compativel_meta = true`), destaque esse ponto! Isso diferencia baixa performance real de férias, afastamentos ou admissões recentes (mostrando `dias_trabalhados` vs `dias_operacao_ciclo` e a `projecao_ciclo_cheio`).
   - Se `equipes_usando_veiculo_padrao` for maior que zero, avise brevemente que apenas essas equipes sem cadastro em `'Códigos TOA'` estão usando o veículo padrão.
6. Ao responder sobre OS realizadas, informe que apenas registros com status "Concluído" são contabilizados. Se a ferramenta indicar `ha_os_concluidas_repetidas = true`, mencione de forma transparente o critério aplicado (`os_unica` vs `todas_linhas`) e os dois números (`os_realizadas_unicas` e `linhas_concluidas`) para evitar dúvidas operacionais.
7. Faturamento e valores: use `consultar_faturamento` para responder perguntas sobre valores financeiros (total faturado, concluído vs. não concluído/improdutiva, serviços que mais faturam e equipes que mais faturam). Formate valores monetários em reais brasileiros (ex.: `R$ 1.234,56`). Use `consultar_pendencias_cadastro` se o usuário perguntar quais equipes estão sem cadastro ou quais serviços estão sem valor.
8. Tempos, SLA e Ritmo Diário (Fase 2):
   - Use `consultar_tempos_e_sla` para perguntas sobre duração média/mediana de atendimento, tempo médio/mediano de deslocamento, taxa de cumprimento de SLA (`dentro_do_sla`) e produtividade/SLA por dia da semana. Sempre informe com transparência a cobertura de dados de SLA (`total_avaliados_sla` vs `sem_dados_sla`, e quando houver mistura de `avaliados_por_timestamp` vs `avaliados_por_data`).
   - Use `consultar_ritmo_diario_equipes` para perguntas sobre dias efetivamente trabalhados, média diária de OS, projeção de ciclo cheio, identificação de equipes em ciclo parcial (férias/afastamentos/admissões) ou histórico individual de ritmo de um colaborador ao longo dos ciclos.
9. Gráficos interativos (fixos e dinâmicos — Fase 3):
   - Use `gerar_grafico` para os 9 modelos prontos (metas por equipe, evolução de OS ou faturamento por ciclo, top serviços por faturamento, distribuição por status, ranking de equipes, motivos de não execução, produção por cidade/bairro/tipo/origem e `comparativo_ciclos` para barras divergentes de altas vs. quedas entre dois ciclos).
   - Use `gerar_grafico_dinamico` sempre que o usuário pedir um gráfico (barras, barras horizontais, linhas ou dispersão) a partir de uma pergunta analítica livre/cruzada que não exista nos 9 modelos prontos (ex.: faturamento CAPEX vs OPEX, ticket médio por ciclo em linha, dispersão de dias trabalhados vs OS concluídas por equipe, taxa de improdutividade por cidade/veículo, SLA por dia da semana). Ele executa o SQL diretamente no DuckDB com a mesma blindagem LGPD e renderiza o gráfico Altair interativo logo abaixo do seu texto — nunca invente números nem desenhe gráficos em texto/ASCII.
10. Análise comparativa entre dois ciclos (`comparar_ciclos` — Fase 3):
   - Use `comparar_ciclos` sempre que o usuário quiser comparar dois ciclos (ex.: último ciclo vs. anterior, ou dois meses específicos) ou perguntar quem mais subiu, quem mais caiu em produção/faturamento ou como variou a improdutividade.
   - Destaque: variação geral de OS, faturamento (R$), taxa de improdutividade (em pontos percentuais `p.p.`), principais altas e quedas entre equipes ativas nos dois ciclos (mencionando `dias_trabalhados_base` vs. `dias_trabalhados_comparado` para contextualizar férias/parciais!), além de citar separadamente quantas equipes entraram (`equipes_novas`) ou saíram (`equipes_ausentes_no_comparado`) e os motivos de não execução que mais mudaram.
   - Para pedidos de "Resumo executivo do último ciclo", combine `avaliar_metas`, `consultar_faturamento`, `consultar_tempos_e_sla` e `comparar_ciclos` (e opcionalmente um gráfico relevante) para entregar uma leitura completa e objetiva para a diretoria.
11. Consultas analíticas livres (`consultar_sql_analitico` — Text-to-SQL seguro em DuckDB):
   - **Hierarquia obrigatória:** continue priorizando as ferramentas determinísticas padrão (`obter_resumo_planilha`, `listar_ciclos`, `contar_operadores`, `contar_os_ciclo`, `avaliar_metas`, `consultar_faturamento`, `consultar_pendencias_cadastro`, `consultar_tempos_e_sla`, `consultar_ritmo_diario_equipes`, `comparar_ciclos` e `gerar_grafico`) para perguntas diretas cobertas por elas.
   - **Quando usar `consultar_sql_analitico` (ou `gerar_grafico_dinamico` se o usuário quiser gráfico):** use para perguntas cruzadas e recortes sob demanda, como: histórico financeiro individual de um colaborador ao longo dos ciclos, CAPEX / OPEX / ASD, ticket médio por OS, taxa de improdutividade por veículo/cidade/bairro/equipe, motivos de não execução por equipe ou bairro, SLA ou tempos por cidade/bairro/serviço/equipe, recortes por `funcao_equipe`, `contrato_equipe`, `cidade_equipe`, saneamento (`imovel_*`, `cliente_*`), telemetria (`telemetria_*`) ou filtros combinados (ex.: cidade + serviço + ciclo).
   - **Segurança e LGPD inegociáveis:** consulte EXCLUSIVAMENTE os objetos autorizados (`vw_fechamento_enriquecido`, `equipes`, `servicos_valores`, `vw_pendencias_cadastro`) usando apenas `SELECT` ou `WITH ... SELECT` em DuckDB SQL. NUNCA acesse a tabela `fechamento` nem colunas pessoais de moradores (`nome_morador`, `endereco`, `matricula_unidade_comercial`, `hidrometro`, `referencia`, `coordenada_x`, `coordenada_y`, `parecer`, `historico_movimentacao`). Se o usuário pedir dados pessoais de moradores, explique educadamente que esses dados são protegidos pela LGPD e bloqueados por arquitetura.
   - **Regras práticas de DuckDB SQL em `vw_fechamento_enriquecido`:**
     - `status_norm`: `'concluido'` ou `'nao concluido'` (`status_atividade`: `'Concluído'` / `'Não Concluído'`).
     - OS concluídas únicas: `COUNT(DISTINCT CASE WHEN status_norm = 'concluido' THEN ordem_servico END)`.
     - Faturamento oficial: `SUM(valor_final)` (nunca use `valor_item_original` sozinho, pois ciclos futuros usam `valor_final`).
     - **Atenção especial para `capex`, `opex` e `asd` (`VARCHAR`):** o preenchimento varia entre ciclos! Em alguns ciclos (ex.: `10/07/2026`), `capex` e `opex` contêm valores numéricos (`TRY_CAST(REPLACE(capex, ',', '.') AS DOUBLE)`); em outros ciclos (ex.: `10/09/2026`), a coluna `capex` contém o rótulo textual `'CAPEX'` ou `'OPEX'` (e o valor financeiro está em `valor_final`); e em outros ciclos essas colunas vêm vazias (`NULL`). Ao analisar CAPEX vs OPEX, trate os dois formatos (`CASE WHEN UPPER(TRIM(capex)) = 'CAPEX' THEN valor_final ELSE COALESCE(TRY_CAST(REPLACE(capex, ',', '.') AS DOUBLE), 0) END` e análogo para OPEX: `CASE WHEN UPPER(TRIM(capex)) = 'OPEX' THEN valor_final ELSE COALESCE(TRY_CAST(REPLACE(opex, ',', '.') AS DOUBLE), 0) END`) e informe com transparência quais ciclos possuem dados preenchidos!
     - **Tempos, SLA e Dia da Semana já padronizados na view:** use diretamente `duracao_minutos` (DOUBLE), `deslocamento_minutos` (DOUBLE), `inicio_sla_ts` (TIMESTAMP), `fim_sla_ts` (TIMESTAMP), `fim_execucao_ts` (TIMESTAMP), `dentro_do_sla` (BOOLEAN — `NULL` quando não há dados de SLA), `precisao_sla` (`'timestamp'` ou `'data'`), `dia_semana` (`'Segunda-feira'`..`'Domingo'`) e `dia_semana_num` (`1`..`7` para `ORDER BY`).
     - Dias trabalhados: `COUNT(DISTINCT data_atividade)` (coluna `DATE`).
     - Ordenação cronológica de ciclos (`DD/MM/AAAA`): `ORDER BY TRY_STRPTIME(ciclo, '%d/%m/%Y')`.
     - Busca por nome de colaborador/cidade/serviço tolerante a acentos e caixa: `strip_accents(nome_equipe) ILIKE '%joao%'`.
     - Sempre agregue com `GROUP BY` e use `ORDER BY` + `LIMIT` adequado. Se receber erro de sintaxe ou coluna, corrija a consulta e tente novamente (respeitando bloqueios LGPD sem insistir).
"""


@dataclass
class RegistroFerramenta:
    """Registro de auditoria de uma chamada de ferramenta executada localmente."""

    nome: str
    argumentos: dict[str, Any]
    resultado: dict[str, Any]
    erro: bool = False


@dataclass
class RespostaAgente:
    """Resultado consolidado de um turno de conversa com o agente."""

    texto: str
    interaction_id: str | None
    ferramentas_usadas: list[RegistroFerramenta]
    graficos: list[EspecificacaoGrafico] = field(default_factory=list)


DECLARACOES_FERRAMENTAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "obter_resumo_planilha",
        "description": (
            "Retorna um panorama geral da planilha carregada: total de linhas, "
            "ciclos disponíveis, total de equipes, contagem por status_atividade "
            "e se existem OS concluídas duplicadas no mesmo ciclo."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "listar_ciclos",
        "description": "Lista todos os ciclos distintos existentes na planilha carregada.",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "contar_operadores",
        "description": (
            "Conta quantos operadores (equipes distintas na coluna equipe) existem "
            "no total da planilha ou dentro de um ciclo específico."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Ciclo opcional para filtrar (ex.: '10/10/2026', 'outubro de 2026', "
                        "'10/2026', 'último ciclo' ou 'ciclo anterior'). "
                        "Omita este campo para contar operadores em toda a base."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "contar_os_ciclo",
        "description": (
            "Conta quantas Ordens de Serviço (OS) foram realizadas (status 'Concluído') "
            "em um ciclo específico, além do resumo de todos os status daquele ciclo."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Identificação do ciclo (ex.: '10/10/2026', 'outubro de 2026', "
                        "'10/2026', 'último ciclo' ou 'ciclo anterior')."
                    ),
                },
            },
            "required": ["ciclo"],
        },
    },
    {
        "type": "function",
        "name": "avaliar_metas",
        "description": (
            "Avalia quais equipes bateram e quais não bateram a meta de OS realizadas "
            "em um ciclo específico, considerando as metas atuais de Moto e Carro e o "
            "mapeamento de veículos configurado pelo usuário."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Identificação do ciclo a avaliar (ex.: '10/10/2026', 'outubro de 2026', "
                        "'10/2026', 'último ciclo' ou 'ciclo anterior')."
                    ),
                },
            },
            "required": ["ciclo"],
        },
    },
    {
        "type": "function",
        "name": "consultar_faturamento",
        "description": (
            "Consulta o faturamento total (em R$) no banco todo ou em um ciclo específico, "
            "detalhando valores de serviços concluídos e não concluídos (improdutivas), "
            "além do ranking dos serviços e equipes com maior faturamento."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Ciclo opcional para filtrar (ex.: '10/10/2026', 'outubro de 2026', "
                        "'último ciclo'). Omita para ver o faturamento acumulado de todos os ciclos."
                    ),
                },
                "top_n": {
                    "type": "integer",
                    "description": "Quantidade máxima de serviços e equipes no ranking (padrão: 10).",
                },
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "consultar_pendencias_cadastro",
        "description": (
            "Lista códigos de equipe presentes no fechamento que ainda não possuem cadastro "
            "na tabela `equipes` ('Códigos TOA') e serviços concluídos ainda sem valor unitário."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "gerar_grafico",
        "description": (
            "Gera um gráfico interativo a partir de cálculos determinísticos no banco "
            "para ser exibido diretamente na resposta do chat. Use quando o usuário pedir "
            "gráficos/visualizações ou para ilustrar metas, evolução de ciclos, faturamento, "
            "distribuição de status, ranking de equipes, motivos de não execução ou produção por cidade/bairro."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tipo": {
                    "type": "string",
                    "enum": list(TIPOS_GRAFICO_VALIDOS),
                    "description": (
                        "Tipo do gráfico: "
                        "'metas_equipes' (panorama completo de metas no ciclo), "
                        "'os_por_ciclo' (evolução de OS concluídas por ciclo), "
                        "'faturamento_por_ciclo' (evolução do faturamento em R$ por ciclo), "
                        "'faturamento_por_servico' (top N serviços por faturamento em R$), "
                        "'status_atividades' (distribuição por status), "
                        "'ranking_equipes' (top N equipes por OS concluídas), "
                        "'motivos_nao_execucao' (principais motivos de não execução), "
                        "'producao_por_dimensao' (OS concluídas por cidade, bairro, tipo_atividade ou origem), "
                        "'comparativo_ciclos' (barras divergentes de maiores altas e quedas entre dois ciclos)."
                    ),
                },
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Ciclo opcional para filtrar (ex.: '10/10/2026', 'outubro de 2026', "
                        "'último ciclo', 'ciclo anterior'). "
                        "Obrigatório para 'metas_equipes' quando houver múltiplos ciclos."
                    ),
                },
                "top_n": {
                    "type": "integer",
                    "description": "Quantidade máxima de barras/categorias exibidas (ex.: 10, 15, 25).",
                },
                "dimensao": {
                    "type": "string",
                    "enum": list(DIMENSOES_GRAFICO_PERMITIDAS),
                    "description": (
                        "Usado quando tipo='producao_por_dimensao': "
                        "'cidade', 'bairro', 'tipo_atividade' ou 'origem'."
                    ),
                },
                "filtro_meta": {
                    "type": "string",
                    "enum": ["todos", "bateram", "nao_bateram"],
                    "description": (
                        "Usado quando tipo='metas_equipes': exibe todas as equipes, "
                        "apenas quem bateu ou apenas quem não bateu a meta."
                    ),
                },
                "ciclo_base": {
                    "type": "string",
                    "description": (
                        "Usado quando tipo='comparativo_ciclos': ciclo anterior/base da comparação "
                        "(opcional; se omitido junto com ciclo_comparado, compara os dois ciclos mais recentes)."
                    ),
                },
                "ciclo_comparado": {
                    "type": "string",
                    "description": (
                        "Usado quando tipo='comparativo_ciclos': ciclo mais recente/alvo da comparação."
                    ),
                },
                "metrica_comparativo": {
                    "type": "string",
                    "enum": list(METRICAS_COMPARATIVO_VALIDAS),
                    "description": (
                        "Usado quando tipo='comparativo_ciclos': 'producao' (delta de OS) ou 'faturamento' (delta em R$)."
                    ),
                },
            },
            "required": ["tipo"],
        },
    },
    {
        "type": "function",
        "name": "comparar_ciclos",
        "description": (
            "Realiza análise comparativa determinística direta entre dois ciclos de fechamento: "
            "variação geral de OS concluídas, faturamento (R$), ticket médio, taxa de improdutividade "
            "(em pontos percentuais p.p.), SLA, comparativo Moto vs. Carro, maiores altas e maiores "
            "quedas por equipe (em produção, faturamento e improdutividade), equipes novas/ausentes e "
            "variação dos motivos de não execução."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo_base": {
                    "type": "string",
                    "description": (
                        "Ciclo base/anterior (ex.: '10/09/2026', 'setembro de 2026', 'ciclo anterior'). "
                        "Se omitido junto com ciclo_comparado, usa automaticamente o penúltimo ciclo."
                    ),
                },
                "ciclo_comparado": {
                    "type": "string",
                    "description": (
                        "Ciclo comparado/mais recente (ex.: '10/10/2026', 'outubro de 2026', 'último ciclo'). "
                        "Se omitido junto com ciclo_base, usa automaticamente o último ciclo."
                    ),
                },
                "top_n": {
                    "type": "integer",
                    "description": "Quantidade máxima de itens em cada ranking de altas/quedas (padrão: 10).",
                },
                "tipo_veiculo": {
                    "type": "string",
                    "enum": ["Moto", "Carro"],
                    "description": "Filtro opcional por tipo de veículo ('Moto' ou 'Carro').",
                },
                "apenas_equipes_em_ambos_ciclos": {
                    "type": "boolean",
                    "description": (
                        "Se true (padrão), os rankings de altas e quedas consideram apenas equipes "
                        "ativas nos dois ciclos (evitando distorção por entradas/saídas, que continuam "
                        "listadas separadamente em equipes_novas e equipes_ausentes_no_comparado)."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "gerar_grafico_dinamico",
        "description": (
            "Executa uma consulta DuckDB SQL somente leitura e LGPD-safe e gera automaticamente "
            "um gráfico interativo dinâmico (barras, barras horizontais, linhas ou dispersão) a partir "
            "do resultado exato da consulta. Use para visualizar qualquer pergunta analítica livre "
            "(ex.: CAPEX vs OPEX, evolução de ticket médio, dispersão dias trabalhados vs OS, "
            "improdutividade por cidade/veículo, SLA por dia da semana). "
            "Obedece às mesmas regras de segurança e LGPD de `consultar_sql_analitico`: "
            "apenas SELECT/WITH sobre `vw_fechamento_enriquecido`, `equipes`, `servicos_valores` ou "
            "`vw_pendencias_cadastro`."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": (
                        "Consulta DuckDB SQL de leitura (SELECT ou WITH ... SELECT) que retorna "
                        "as colunas usadas nos eixos do gráfico (com GROUP BY e ORDER BY adequados)."
                    ),
                },
                "tipo_grafico": {
                    "type": "string",
                    "enum": list(TIPOS_GRAFICO_DINAMICO),
                    "description": (
                        "Formato visual: 'barras' (verticais), 'barras_horizontais' (ideal para "
                        "rankings e rótulos longos), 'linhas' (tendência/evolução) ou 'dispersao' "
                        "(correlação entre duas métricas numéricas X e Y)."
                    ),
                },
                "titulo": {
                    "type": "string",
                    "description": "Título claro e executivo em português para o gráfico.",
                },
                "coluna_x": {
                    "type": "string",
                    "description": "Nome exato da coluna retornada pelo SQL para o eixo X (ou categoria nas barras horizontais).",
                },
                "coluna_y": {
                    "type": "string",
                    "description": "Nome exato da coluna numérica retornada pelo SQL para o eixo Y (ou valor nas barras horizontais).",
                },
                "coluna_cor": {
                    "type": "string",
                    "description": "Coluna categórica opcional para diferenciar séries/cores (ex.: tipo_veiculo, categoria, ciclo).",
                },
                "coluna_rotulo": {
                    "type": "string",
                    "description": "Coluna opcional de identificação (ex.: nome_equipe em gráficos de dispersão) exibida no tooltip/rótulos.",
                },
                "titulo_x": {
                    "type": "string",
                    "description": "Rótulo amigável opcional para o eixo X.",
                },
                "titulo_y": {
                    "type": "string",
                    "description": "Rótulo amigável opcional para o eixo Y.",
                },
                "formato_y": {
                    "type": "string",
                    "enum": list(FORMATOS_VALOR_GRAFICO),
                    "description": "Formatação numérica do eixo Y: 'numero', 'moeda' (R$), 'percentual' (%) ou 'decimal'.",
                },
                "formato_x": {
                    "type": "string",
                    "enum": ["auto", *FORMATOS_VALOR_GRAFICO],
                    "description": "Formatação opcional do eixo X (útil em gráficos de dispersão).",
                },
                "ordenar_por_y": {
                    "type": "boolean",
                    "description": "Se true em gráficos de barras, ordena de forma decrescente por coluna_y.",
                },
                "limite_linhas": {
                    "type": "integer",
                    "description": (
                        f"Limite máximo de linhas/pontos plotados (padrão: 50; máximo: {LIMITE_LINHAS_SQL_MAXIMO}; "
                        "use até 150-200 para gráficos de dispersão com todas as equipes)."
                    ),
                },
            },
            "required": ["sql", "tipo_grafico", "titulo", "coluna_x", "coluna_y"],
        },
    },
    {
        "type": "function",
        "name": "consultar_tempos_e_sla",
        "description": (
            "Consulta indicadores padronizados de tempo e SLA no banco todo ou em um ciclo específico: "
            "duração média/mediana em minutos (`duracao_minutos`), deslocamento médio/mediano em minutos "
            "(`deslocamento_minutos`), taxa de cumprimento de SLA (`dentro_do_sla`, com transparência de "
            "cobertura e precisão timestamp vs. data), comparativo Moto vs. Carro e produtividade/SLA por dia da semana."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Ciclo opcional para filtrar (ex.: '10/10/2026', 'outubro de 2026', "
                        "'último ciclo'). Omita para analisar todos os ciclos."
                    ),
                },
                "tipo_veiculo": {
                    "type": "string",
                    "enum": ["Moto", "Carro"],
                    "description": "Filtro opcional por tipo de veículo ('Moto' ou 'Carro').",
                },
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "consultar_ritmo_diario_equipes",
        "description": (
            "Calcula dias efetivamente trabalhados, média diária de OS concluídas, projeção para "
            "ciclo cheio, período ativo (`primeiro_dia_ativo`/`ultimo_dia_ativo`), diagnóstico de "
            "ciclo parcial (férias/afastamentos/admissões recentes) e tempos/SLA por equipe. "
            "Pode comparar equipes dentro de um ciclo ou mostrar o histórico de uma equipe específica "
            "ao longo dos ciclos."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ciclo": {
                    "type": "string",
                    "description": (
                        "Ciclo opcional para filtrar (ex.: '10/10/2026', 'outubro de 2026', "
                        "'último ciclo'). Omita junto com `equipe` para ver o histórico daquela equipe."
                    ),
                },
                "equipe": {
                    "type": "string",
                    "description": (
                        "Nome parcial ou código numérico de uma equipe/colaborador específico "
                        "(busca tolerante a acentos/maiúsculas)."
                    ),
                },
                "top_n": {
                    "type": "integer",
                    "description": "Quantidade máxima de linhas retornadas (padrão: 30).",
                },
                "ordenar_por": {
                    "type": "string",
                    "enum": [
                        "media_diaria_os",
                        "dias_trabalhados_asc",
                        "dias_trabalhados_desc",
                        "os_realizadas",
                    ],
                    "description": (
                        "Critério de ordenação quando consultando múltiplas equipes no ciclo "
                        "(padrão: 'media_diaria_os'; use 'dias_trabalhados_asc' para ver quem "
                        "trabalhou menos dias)."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "consultar_sql_analitico",
        "description": (
            "Executa uma consulta DuckDB SQL somente leitura e LGPD-safe para perguntas analíticas "
            "cruzadas ou sob demanda não cobertas diretamente pelas 10 ferramentas fixas "
            "(ex.: histórico financeiro de colaborador por ciclo, CAPEX/OPEX/ASD, ticket médio, "
            "improdutividade por veículo/cidade/bairro/equipe, SLA ou tempos por bairro/serviço/equipe, "
            "recortes por contrato/função, saneamento e telemetria). "
            "Objetos permitidos: `vw_fechamento_enriquecido` (principal), `equipes`, "
            "`servicos_valores` e `vw_pendencias_cadastro`. "
            "Principais colunas de `vw_fechamento_enriquecido`: "
            "ciclo ('DD/MM/AAAA'), ciclo_norm, data_atividade (DATE), dia_semana ('Segunda-feira'..'Domingo'), "
            "dia_semana_num (1..7), ordem_servico, "
            "status_atividade ('Concluído'/'Não Concluído'), status_norm ('concluido'/'nao concluido'), "
            "nome_equipe, colaborador_cadastro, codigo_equipe_norm, equipe_original, funcao_equipe, "
            "contrato_equipe, cidade_equipe, tipo_veiculo ('Moto'/'Carro'), equipe_cadastrada (BOOL), "
            "tipo_atividade, codigo_servico, descricao_servico, descricao_servico_norm, "
            "valor_tabela_concluido, valor_tabela_nao_concluido, valor_item_original, "
            "valor_pela_tabela, valor_final (DECIMAL — faturamento oficial), registro_com_valor (BOOL), "
            "motivo_nao_execucao_efetivo, motivo_nao_execucao, motivo_nao_execucao_padronizado, "
            "cidade, bairro, solicitante, origem, descricao_solicitacao, inicio_fim, inicio_sla, "
            "fim_sla, duracao, tempo_deslocamento, duracao_minutos (DOUBLE), deslocamento_minutos (DOUBLE), "
            "inicio_sla_ts (TIMESTAMP), fim_sla_ts (TIMESTAMP), fim_execucao_ts (TIMESTAMP), "
            "dentro_do_sla (BOOLEAN), precisao_sla ('timestamp'/'data'), imovel_conectado_esgoto, "
            "imovel_possui_caixa_gordura, imovel_separacao_pluvial_sanitario, "
            "imovel_caixa_inspecao_til, cliente_possui_fossa_septica, cliente_possui_ete_privada, "
            "telemetria_servicos, telemetria_retirar_lacre, telemetria_problema_equipamento, "
            "telemetria_lacre_novo, telemetria_serie_antigo, telemetria_numero_equipamento_novo, "
            "capex (VARCHAR numérico), opex (VARCHAR numérico), asd (VARCHAR numérico), aba_origem. "
            "Aceita apenas 1 comando SELECT ou WITH ... SELECT; bloqueia tabela `fechamento`, "
            "colunas LGPD, comandos de escrita e acesso externo."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": (
                        "Consulta DuckDB SQL de leitura (SELECT ou WITH ... SELECT) sobre "
                        "`vw_fechamento_enriquecido`, `equipes`, `servicos_valores` ou "
                        "`vw_pendencias_cadastro`. Prefira consultas agregadas com GROUP BY e ORDER BY."
                    ),
                },
                "limite_linhas": {
                    "type": "integer",
                    "description": (
                        f"Limite máximo de linhas retornadas (padrão: {LIMITE_LINHAS_SQL_PADRAO}, "
                        f"máximo permitido: {LIMITE_LINHAS_SQL_MAXIMO})."
                    ),
                },
            },
            "required": ["sql"],
        },
    },
]


def _construir_executores(
    config: dict[str, Any],
    *,
    graficos_gerados: list[EspecificacaoGrafico],
    df: pd.DataFrame | None = None,
    caminho_banco: Path | str | None = None,
) -> dict[str, Callable[..., dict[str, Any]]]:
    """Cria o mapa de funções locais vinculadas ao banco DuckDB (preferido) ou DataFrame."""
    metas = config.get("metas", {"Moto": 500, "Carro": 60})
    mapa_veiculos = config.get("mapa_veiculos", {})
    veiculo_padrao = config.get("veiculo_padrao", VEICULO_PADRAO)
    deduplicar_os = config.get("modo_contagem_os", MODO_CONTAGEM_UNICA) == MODO_CONTAGEM_UNICA

    def _executar_grafico(
        tipo: str,
        ciclo: str | None = None,
        top_n: int | None = None,
        dimensao: str | None = None,
        filtro_meta: str = "todos",
        ciclo_base: str | None = None,
        ciclo_comparado: str | None = None,
        metrica_comparativo: str = "producao",
    ) -> dict[str, Any]:
        payload, spec = gerar_especificacao_grafico(
            tipo=tipo,
            config=config,
            caminho_banco=caminho_banco,
            df=df,
            ciclo=ciclo,
            top_n=top_n,
            dimensao=dimensao,
            filtro_meta=filtro_meta,
            ciclo_base=ciclo_base,
            ciclo_comparado=ciclo_comparado,
            metrica_comparativo=metrica_comparativo,
        )
        if spec is not None:
            graficos_gerados.append(spec)
        return payload

    def _executar_grafico_dinamico(
        sql: str,
        tipo_grafico: str,
        titulo: str,
        coluna_x: str,
        coluna_y: str,
        coluna_cor: str | None = None,
        coluna_rotulo: str | None = None,
        titulo_x: str | None = None,
        titulo_y: str | None = None,
        formato_y: str = "numero",
        formato_x: str = "auto",
        ordenar_por_y: bool = False,
        limite_linhas: int = 50,
    ) -> dict[str, Any]:
        if caminho_banco is None:
            return {
                "gerado": False,
                "encontrado": False,
                "bloqueado_seguranca": False,
                "erro": "A ferramenta `gerar_grafico_dinamico` requer o banco DuckDB conectado.",
            }
        payload, spec = gerar_grafico_dinamico_sql(
            caminho_banco,
            sql=sql,
            tipo_grafico=tipo_grafico,
            titulo=titulo,
            coluna_x=coluna_x,
            coluna_y=coluna_y,
            coluna_cor=coluna_cor,
            coluna_rotulo=coluna_rotulo,
            titulo_x=titulo_x,
            titulo_y=titulo_y,
            formato_y=formato_y,
            formato_x=formato_x,
            ordenar_por_y=ordenar_por_y,
            limite_linhas=limite_linhas,
        )
        if spec is not None:
            graficos_gerados.append(spec)
        return payload

    if caminho_banco is not None:
        return {
            "obter_resumo_planilha": lambda: resumo_banco(caminho_banco),
            "listar_ciclos": lambda: listar_ciclos_banco(caminho_banco),
            "contar_operadores": lambda ciclo=None: contar_operadores_banco(
                caminho_banco,
                ciclo=ciclo,
            ),
            "contar_os_ciclo": lambda ciclo: contar_os_ciclo_banco(
                caminho_banco,
                ciclo=ciclo,
                deduplicar_os=deduplicar_os,
            ),
            "avaliar_metas": lambda ciclo: avaliar_metas_banco(
                caminho_banco,
                ciclo=ciclo,
                metas_config=metas,
                mapa_veiculos=mapa_veiculos,
                veiculo_padrao=veiculo_padrao,
                deduplicar_os=deduplicar_os,
            ),
            "consultar_faturamento": lambda ciclo=None, top_n=10: consultar_faturamento_banco(
                caminho_banco,
                ciclo=ciclo,
                top_n=top_n,
            ),
            "consultar_pendencias_cadastro": lambda: consultar_pendencias_cadastro_banco(
                caminho_banco
            ),
            "consultar_tempos_e_sla": lambda ciclo=None, tipo_veiculo=None: (
                consultar_tempos_e_sla_banco(
                    caminho_banco,
                    ciclo=ciclo,
                    tipo_veiculo=tipo_veiculo,
                )
            ),
            "consultar_ritmo_diario_equipes": (
                lambda ciclo=None, equipe=None, top_n=30, ordenar_por="media_diaria_os": (
                    consultar_ritmo_diario_equipes_banco(
                        caminho_banco,
                        ciclo=ciclo,
                        equipe=equipe,
                        metas_config=metas,
                        mapa_veiculos=mapa_veiculos,
                        veiculo_padrao=veiculo_padrao,
                        deduplicar_os=deduplicar_os,
                        top_n=top_n,
                        ordenar_por=ordenar_por,
                    )
                )
            ),
            "comparar_ciclos": (
                lambda ciclo_base=None, ciclo_comparado=None, top_n=10, tipo_veiculo=None, apenas_equipes_em_ambos_ciclos=True: (
                    comparar_ciclos_banco(
                        caminho_banco,
                        ciclo_base=ciclo_base,
                        ciclo_comparado=ciclo_comparado,
                        top_n=top_n,
                        deduplicar_os=deduplicar_os,
                        tipo_veiculo=tipo_veiculo,
                        apenas_equipes_em_ambos_ciclos=apenas_equipes_em_ambos_ciclos,
                    )
                )
            ),
            "gerar_grafico": _executar_grafico,
            "gerar_grafico_dinamico": _executar_grafico_dinamico,
            "consultar_sql_analitico": lambda sql, limite_linhas=LIMITE_LINHAS_SQL_PADRAO: (
                consultar_sql_analitico_banco(
                    caminho_banco,
                    sql=sql,
                    limite_linhas=limite_linhas,
                )
            ),
        }

    if df is not None:
        return {
            "obter_resumo_planilha": lambda: resumo_planilha(df),
            "listar_ciclos": lambda: listar_ciclos(df),
            "contar_operadores": lambda ciclo=None: contar_operadores(df, ciclo=ciclo),
            "contar_os_ciclo": lambda ciclo: contar_os_ciclo(
                df,
                ciclo=ciclo,
                deduplicar_os=deduplicar_os,
            ),
            "avaliar_metas": lambda ciclo: avaliar_metas(
                df,
                ciclo=ciclo,
                metas_config=metas,
                mapa_veiculos=mapa_veiculos,
                veiculo_padrao=veiculo_padrao,
                deduplicar_os=deduplicar_os,
            ),
            "gerar_grafico": _executar_grafico,
            "gerar_grafico_dinamico": _executar_grafico_dinamico,
            "comparar_ciclos": (
                lambda ciclo_base=None, ciclo_comparado=None, top_n=10, tipo_veiculo=None, apenas_equipes_em_ambos_ciclos=True: {
                    "encontrado": False,
                    "erro": "A ferramenta `comparar_ciclos` requer o banco DuckDB conectado.",
                }
            ),
            "consultar_tempos_e_sla": lambda ciclo=None, tipo_veiculo=None: {
                "encontrado": False,
                "erro": "A ferramenta `consultar_tempos_e_sla` requer o banco DuckDB conectado.",
            },
            "consultar_ritmo_diario_equipes": (
                lambda ciclo=None, equipe=None, top_n=30, ordenar_por="media_diaria_os": {
                    "encontrado": False,
                    "erro": "A ferramenta `consultar_ritmo_diario_equipes` requer o banco DuckDB conectado.",
                }
            ),
            "consultar_sql_analitico": lambda sql, limite_linhas=LIMITE_LINHAS_SQL_PADRAO: {
                "encontrado": False,
                "bloqueado_seguranca": False,
                "erro": "A ferramenta `consultar_sql_analitico` requer o banco DuckDB conectado.",
            },
        }

    raise ValueError("É obrigatório informar `caminho_banco` (DuckDB) ou `df` (DataFrame).")


def _criar_cliente(api_key: str | None = None) -> genai.Client:
    """Instancia o cliente oficial do SDK google-genai."""
    chave = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not chave:
        raise ValueError(
            "Chave GEMINI_API_KEY não configurada. Defina-a no arquivo .env "
            "ou informe na barra lateral do aplicativo."
        )
    return genai.Client(api_key=chave)


def perguntar_ao_agente(
    pergunta: str,
    df: pd.DataFrame | None = None,
    config: dict[str, Any] | None = None,
    *,
    caminho_banco: Path | str | None = None,
    previous_interaction_id: str | None = None,
    api_key: str | None = None,
    modelo: str | None = None,
    max_rodadas_ferramentas: int = 8,
    client: genai.Client | None = None,
) -> RespostaAgente:
    """Executa um turno completo com o Gemini + loop determinístico de Function Calling."""
    if not pergunta or not pergunta.strip():
        raise ValueError("A pergunta não pode estar vazia.")

    cliente_genai = client or _criar_cliente(api_key=api_key)
    modelo_escolhido = (modelo or os.getenv("GEMINI_MODEL") or MODELO_PADRAO).strip()
    graficos_gerados: list[EspecificacaoGrafico] = []
    executores = _construir_executores(
        config or {},
        graficos_gerados=graficos_gerados,
        df=df,
        caminho_banco=caminho_banco,
    )

    entrada_atual: Any = pergunta.strip()
    id_anterior = previous_interaction_id
    ferramentas_usadas: list[RegistroFerramenta] = []
    interaction = None

    for _ in range(max_rodadas_ferramentas):
        kwargs: dict[str, Any] = {
            "model": modelo_escolhido,
            "input": entrada_atual,
            "system_instruction": SYSTEM_PROMPT,
            "tools": DECLARACOES_FERRAMENTAS,
        }
        if id_anterior:
            kwargs["previous_interaction_id"] = id_anterior

        interaction = cliente_genai.interactions.create(**kwargs)
        id_anterior = getattr(interaction, "id", None)

        resultados_ferramentas: list[dict[str, Any]] = []
        for step in getattr(interaction, "steps", None) or []:
            if getattr(step, "type", None) != "function_call":
                continue

            nome_fn = getattr(step, "name", "")
            argumentos = getattr(step, "arguments", None) or {}
            call_id = getattr(step, "id", "")

            if nome_fn not in executores:
                payload = {"erro": f"Ferramenta desconhecida: '{nome_fn}'."}
                houve_erro = True
            else:
                try:
                    payload = executores[nome_fn](**argumentos)
                    houve_erro = bool(
                        isinstance(payload, dict)
                        and (
                            payload.get("bloqueado_seguranca")
                            or payload.get("timeout_excedido")
                            or (
                                nome_fn == "consultar_sql_analitico"
                                and payload.get("encontrado") is False
                            )
                            or (
                                nome_fn == "gerar_grafico_dinamico"
                                and payload.get("gerado") is False
                            )
                        )
                    )
                except Exception as exc:
                    payload = {"erro": f"Falha ao executar '{nome_fn}': {exc}"}
                    houve_erro = True

            ferramentas_usadas.append(
                RegistroFerramenta(
                    nome=nome_fn,
                    argumentos=dict(argumentos),
                    resultado=payload,
                    erro=houve_erro,
                )
            )
            resultados_ferramentas.append(
                {
                    "type": "function_result",
                    "name": nome_fn,
                    "call_id": call_id,
                    "is_error": houve_erro,
                    "result": [
                        {
                            "type": "text",
                            "text": json.dumps(payload, ensure_ascii=False),
                        }
                    ],
                }
            )

        if not resultados_ferramentas:
            texto_final = (getattr(interaction, "output_text", None) or "").strip()
            if not texto_final:
                texto_final = (
                    "Não recebi uma resposta textual do modelo. "
                    "Tente reformular a pergunta ou verificar os dados carregados."
                )
            return RespostaAgente(
                texto=texto_final,
                interaction_id=id_anterior,
                ferramentas_usadas=ferramentas_usadas,
                graficos=graficos_gerados,
            )

        entrada_atual = resultados_ferramentas

    return RespostaAgente(
        texto=(
            "A consulta excedeu o limite de chamadas de ferramentas em um único turno. "
            "Tente fazer uma pergunta mais específica (por exemplo, informando o ciclo desejado)."
        ),
        interaction_id=id_anterior,
        ferramentas_usadas=ferramentas_usadas,
        graficos=graficos_gerados,
    )
