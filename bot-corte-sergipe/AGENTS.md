# AGENTS.md — Bot Corte Sergipe (Chatbot Analítico de Produção)

Este documento reúne todo o contexto técnico, regras de negócio, restrições de segurança e próximos passos definidos para o desenvolvimento do projeto **bot-corte-sergipe**, servindo como guia principal para continuidade dentro do Antigravity.

---

## 1. Visão Geral do Projeto

- **Objetivo:** Construir um chatbot capaz de ler uma planilha Excel (`.xlsx`) de produção de um contrato de **corte e religação** (Sergipe) e responder perguntas operacionais em linguagem natural com precisão matemática.
- **Estratégia:** Começar com um **MVP (Produto Mínimo Viável) 100% gratuito**, validado localmente via **Streamlit**, estruturado de forma modular para evoluir continuamente com novas perguntas, gráficos e novos canais de atendimento no futuro.

### Perguntas Obrigatórias do MVP (V1)
1. **Quantos operadores (equipes) existem?** (no total da planilha e filtrando por ciclo).
2. **Quantas OS (Ordens de Serviço) foram realizadas no ciclo?** (ex.: `13/11-14/12`, valor lido diretamente da coluna `ciclo`).
3. **Quem conseguiu bater a meta e quem não conseguiu?** (considerando o ciclo, a regra de meta por tipo de veículo e permitindo alterar as metas dentro do sistema).

---

## 2. Princípios Arquiteturais e Segurança (Inegociáveis)

### 2.1 Separação entre Linguagem (IA) e Cálculo (Código)
- **NUNCA** enviar a planilha bruta ou centenas/milhares de linhas diretamente no prompt do LLM para que ele conte ou some "de cabeça" (risco grave de alucinação numérica).
- Adotar o padrão **Function Calling (Chamada de Funções)**:
  1. O usuário faz a pergunta em português no chat.
  2. O LLM interpreta a intenção e aciona funções Python determinísticas (ex.: `contar_operadores`, `contar_os_ciclo`, `avaliar_metas`).
  3. O módulo de dados (`pandas`) calcula os números exatos localmente a partir do `.xlsx`.
  4. O LLM recebe apenas o resultado estruturado e redige uma resposta clara e organizada.

### 2.2 Privacidade e LGPD
A planilha contém dados pessoais e sensíveis de moradores/clientes (`nome_morador`, `endereco`, `matricula_unidade_comercial`, `hidrometro`, `coordenada_x`, `coordenada_y`, `referencia`).
- **Regra estrita:** O arquivo Excel permanece **100% local**. Nenhuma coluna com dado pessoal de cliente deve ser enviada à API externa do LLM.
- Apenas resultados agregados/estatísticos (ex.: nome da equipe, contagem de OS, status de meta, totais por ciclo) trafegam para a API da IA.
- **Git hygiene:** Garantir no `.gitignore` que arquivos `*.xlsx`, `*.xls`, `*.csv` de produção e `.env` nunca sejam versionados.

---

## 3. Stack Tecnológica Definida (Custo Inicial R$ 0,00)

- **Linguagem:** Python 3.10+
- **Interface Web (MVP):** `streamlit` (chat nativo com `st.chat_message` / `st.chat_input`, upload de `.xlsx` e barra lateral para configuração dinâmica de metas).
- **Motor de Dados:** `pandas` + `openpyxl` (leitura de `.xlsx`, higienização e agregações determinísticas).
- **IA / LLM:** Google Gemini API (camada gratuita via Google AI Studio) usando o SDK oficial atual **`google-genai`** (não utilizar o SDK legado `google-generativeai`).
- **Configuração Persistente:** valores padrão definidos em código (`config.py`) com sobrescrita editável pela interface e persistida localmente em `config.json`.
- **Variáveis de Ambiente:** `python-dotenv` com `.env` (chave `GEMINI_API_KEY`).

---

## 4. Estrutura da Planilha Excel (Schema)

A planilha de entrada possui **41 colunas**:

```text
id, data, status_atividade, nome_morador, endereco, bairro, cidade,
inicio_fim, inicio_sla, fim_sla, duracao, tempo_deslocamento,
descricao_solicitacao, tipo_atividade, ordem_servico, descricao_servico,
matricula_unidade_comercial, hidrometro, motivo_nao_execucao, referencia,
coordenada_x, coordenada_y, imovel_conectado_esgoto,
imovel_possui_caixa_gordura, imovel_separacao_pluvial_sanitario,
imovel_caixa_inspecao_til, cliente_possui_fossa_septica,
cliente_possui_ete_privada, historico_movimentacao, parecer, equipe,
solicitante, telemetria_servicos, telemetria_retirar_lacre,
telemetria_problema_equipamento, telemetria_lacre_novo,
telemetria_serie_antigo, telemetria_numero_equipamento_novo,
id_geral, origem, ciclo
```

### Classificação das Colunas
- **Chaves do MVP (V1):** `equipe`, `ciclo`, `status_atividade`, `ordem_servico`, `tipo_atividade`, `descricao_servico`, `motivo_nao_execucao`, `data`.
- **Restritas por LGPD (nunca enviar ao LLM):** `nome_morador`, `endereco`, `matricula_unidade_comercial`, `hidrometro`, `referencia`, `coordenada_x`, `coordenada_y`, `parecer`, `historico_movimentacao`.
- **Potencial para Evolução (V2+):** `inicio_sla`, `fim_sla`, `duracao`, `tempo_deslocamento`, `bairro`, `cidade`, `solicitante`, `origem`, `telemetria_*`, colunas de saneamento/esgoto.

---

## 5. Regras de Negócio Confirmadas

1. **Identificação do Operador:**
   - O operador/técnico é identificado pela coluna **`equipe`** (não confundir com `solicitante`).
   - Sempre normalizar strings (`.str.strip()`) e ignorar linhas vazias/nulas ao listar ou contar equipes.

2. **Status das Atividades (`status_atividade`):**
   - Valores existentes na planilha:
     - `Cancelado`
     - `Concluído`
     - `Em rota`
     - `Iniciado`
     - `Não Concluído`
     - `Pendente`
   - **OS Realizada:** Apenas registros com `status_atividade == "Concluído"` (fazer comparação tolerante a maiúsculas/minúsculas e espaços extras).

3. **Repetição de `ordem_servico`:**
   - Uma mesma `ordem_servico` **pode se repetir** em múltiplas linhas da planilha (ex.: tentativas anteriores `Não Concluído` seguidas de uma execução `Concluído`, ou múltiplas movimentações).
   - **Cuidado obrigatório:** Filtrar primeiro por `status_atividade == "Concluído"` e tratar corretamente a deduplicação (ver ponto de alinhamento na Etapa 0 abaixo antes de fixar `nunique` vs. contagem de linhas concluídas).

4. **Metas por Equipe e Tipo de Veículo:**
   - A meta é avaliada **por equipe dentro de cada ciclo** (ex.: `13/11-14/12`).
   - Os valores padrão definidos no código são:
     - **Moto:** `500` OS por ciclo
     - **Carro:** `60` OS por ciclo
   - **Alteração via sistema:** O usuário deve poder editar as metas de Moto e Carro diretamente na interface do Streamlit, com persistência em `config.json` (mantendo os padrões do código como fallback).

---

## 6. Pontos em Aberto para Validar com uma Amostra Real (Etapa 0)

Antes de finalizar a implementação das regras de contagem e metas, validar rapidamente com o usuário (olhando uma amostra real do `.xlsx`):

1. **Como identificar se uma `equipe` é `Moto` ou `Carro`?**
   - Não há coluna `tipo_veiculo` no schema atual. Verificar se essa informação:
     - (a) já vem no texto da coluna `equipe` (ex.: prefixo/sufixo como `MOTO`, `CARRO`, `MT`, `CR`) ou em `origem`/`tipo_atividade`; ou
     - (b) será mapeada manualmente via interface do Streamlit (tabela editável `equipe -> Moto/Carro` salva em `config.json`), com opção de detecção automática por padrão de nome se existir.
2. **Regra de contagem quando a mesma `ordem_servico` aparece repetida como `Concluído`:**
   - Confirmar se, após filtrar `status_atividade == "Concluído"`, devemos contar **`ordem_servico` única (`nunique`)** no ciclo ou **total de linhas concluídas** (caso a mesma OS possa gerar dois serviços distintos pagos/contabilizados).
3. **Formato físico do arquivo Excel:**
   - Nome da aba principal (primeira aba ou nome fixo?) e se o cabeçalho sempre está na linha 1.

---

## 7. Estrutura de Diretórios Planejada

```text
bot-corte-sergipe/
├── AGENTS.md              # Este guia de contexto e execução
├── app.py                 # Interface Streamlit (chat, upload .xlsx, painel de metas/veículos)
├── agente.py              # Cliente Gemini (google-genai) + Function Calling + system prompt
├── dados.py               # Leitura/higienização do Excel e funções analíticas determinísticas
├── config.py              # Metas padrão (moto=500, carro=60) e persistência em config.json
├── config.json            # Configurações salvas pela UI (criado em runtime)
├── requirements.txt       # Dependências Python fixadas
├── .env.example           # Template com GEMINI_API_KEY=
├── .gitignore             # Ignorar .env, .venv/, __pycache__/, *.xlsx, *.csv, config.json
└── tests/
    └── test_dados.py      # Testes unitários com dados sintéticos (sem dados reais)
```

---

## 8. Roadmap — Próximos Passos

### Etapa 0 — Alinhamento com Amostra Real
- Confirmar os 3 pontos em aberto da Seção 6 (classificação Moto/Carro, deduplicação de `ordem_servico` em `Concluído`, aba/cabeçalho do `.xlsx`).

### Etapa 1 — Setup do Projeto e Camada de Dados (`config.py`, `dados.py`, `tests/`)
- Criar `.venv`, `requirements.txt` (`streamlit`, `pandas`, `openpyxl`, `google-genai`, `python-dotenv`, `pytest`), `.env.example` e `.gitignore`.
- Implementar `config.py` com `META_MOTO_PADRAO = 500`, `META_CARRO_PADRAO = 60` e leitura/gravação segura em `config.json`.
- Implementar `dados.py` com normalização defensiva de colunas/strings e as funções determinísticas do MVP:
  - `listar_ciclos(df)`
  - `contar_operadores(df, ciclo=None)`
  - `contar_os_ciclo(df, ciclo)` (retornando concluídas + resumo opcional dos demais status para transparência)
  - `avaliar_metas(df, ciclo, metas_config, mapa_veiculos)` (retornando quem bateu, quem não bateu, produção atual, meta aplicada, percentual atingido e saldo faltante; alertando se houver equipe sem veículo classificado)
- Escrever testes unitários em `tests/test_dados.py` usando DataFrames sintéticos cobrindo OS repetidas, variação de acentos/espaços, ciclos inexistentes e troca dinâmica de metas.

### Etapa 2 — Agente de Conversação (`agente.py`)
- Integrar com o SDK oficial **`google-genai`** (consultando a documentação atual do SDK para garantir uso correto de `Client`, `models.generate_content` e declaração de `tools` para Function Calling).
- Definir instruções de sistema claras:
  - Responder em português de forma objetiva e amigável.
  - Sempre acionar as ferramentas para qualquer cálculo ou consulta numérica.
  - Se o usuário mencionar um ciclo que não existe exatamente na planilha, listar os ciclos disponíveis encontrados.
  - Nunca inventar números ou supor tipo de veículo de equipes não classificadas.

### Etapa 3 — Interface de Validação no Streamlit (`app.py`)
- Barra lateral (`st.sidebar`):
  - Upload da planilha `.xlsx` (com cache via `st.cache_data` para leitura rápida).
  - Indicadores rápidos de sanidade (ciclos carregados, total de equipes, status encontrados).
  - Inputs editáveis para **Meta Moto** (padrão `500`) e **Meta Carro** (padrão `60`) com salvamento em `config.json`.
  - Editor de classificação **Equipe → Moto/Carro** (caso não venha automático da planilha).
- Área principal:
  - Interface de chat com histórico na sessão (`st.session_state`) e sugestões de perguntas rápidas para facilitar testes.

### Etapa 4 — Evolução Pós-MVP (Backlog)
- Novas métricas e ferramentas: ranking de equipes, análise de `motivo_nao_execucao`, cumprimento de SLA (`inicio_sla`/`fim_sla`), produção por `tipo_atividade`, `bairro` e `cidade`.
- Modo **Text-to-SQL seguro** (usando DuckDB em memória somente-leitura, expondo apenas colunas permitidas pela LGPD) para perguntas abertas não mapeadas previamente.
- Geração de gráficos interativos no chat e exportação de resumos.
- Integração futura com Google Sheets / banco de dados e outros canais (ex.: bot no Telegram).
