# Bot Corte Sergipe — Plataforma Analítica Multi-Contrato (DuckDB + Gemini)

Plataforma analítica local em Python + Streamlit + DuckDB + Google Gemini para acompanhamento operacional, tático e gerencial de contratos de campo em Sergipe (**⚡ Corte & Religação** e **📋 FTE**), preparada para bases volumosas (750k+ linhas) com precisão matemática determinística e privacidade por arquitetura (LGPD).

---

## Sumário

1. [Arquitetura Multi-Contrato e Matriz de Capacidades](#1-arquitetura-multi-contrato-e-matriz-de-capacidades)
2. [Princípios Arquiteturais e Privacidade (LGPD)](#2-princípios-arquiteturais-e-privacidade-lgpd)
3. [Regras de Negócio — Contrato Corte & Religação](#3-regras-de-negócio--contrato-corte--religação)
4. [Regras de Negócio — Contrato FTE](#4-regras-de-negócio--contrato-fte)
5. [Regras de Mapa, Rota do Dia e Seleção em Laço](#5-regras-de-mapa-rota-do-dia-e-seleção-em-laço)
6. [Regras de Auditoria de Campo e Monitoramento Híbrido](#6-regras-de-auditoria-de-campo-e-monitoramento-híbrido)
7. [Visões da Interface (Streamlit)](#7-visões-da-interface-streamlit)
8. [Estrutura do Projeto](#8-estrutura-do-projeto)
9. [Como Rodar Localmente](#9-como-rodar-localmente)

---

## 1. Arquitetura Multi-Contrato e Matriz de Capacidades

O sistema opera com **isolamento físico completo** entre contratos (definido em [`contratos.py`](contratos.py)). Ao abrir a aplicação, o usuário seleciona o contrato desejado (ou alterna pela barra lateral com limpeza automática de sessão e filtros):

| Aspecto | ⚡ Corte & Religação | 📋 FTE |
| :--- | :--- | :--- |
| **Banco DuckDB isolado** | `producao_corte.duckdb` | `producao_fte_recadastro.duckdb` |
| **Configuração persistente** | `config.json` | `config_fte.json` |
| **Migrações SQL** | `migrations/` | `migrations/fte/` |
| **Faturamento (R$)** | Sim (CAPEX / OPEX / ASD) | Não consta na base |
| **Controle de SLA** | Sim (`inicio_sla` / `fim_sla`) | Não consta na base |
| **Duração e Deslocamento** | Sim (`duracao` / `tempo_deslocamento`) | Não consta na base |
| **Tipo de Veículo (Moto/Carro)** | Sim | Não (meta individual por agente) |
| **Ciclo Operacional Explícito** | Sim (`DD/MM/AAAA`) | Não (recorte por `DATAHORAFIM` / arquivo) |
| **Coordenadas GPS** | Sim | Sim |
| **Conversão de Vendas (%)** | Não (usa Taxa de Execução %) | Sim (`Se Liga - Recadastro`) |

**Regra de Transparência (Matriz de Capacidades):** sempre que um usuário pergunta ou tenta filtrar um indicador que não existe na base do contrato ativo (por exemplo, perguntar sobre *Faturamento em R$* ou *SLA* no contrato *FTE*, ou *Conversão de Vendas* no contrato *Corte & Religação*), a interface e o chatbot informam de forma amigável que o campo não existe naquela base e sugerem os indicadores equivalentes disponíveis — nunca inventando nem aproximando valores.

---

## 2. Princípios Arquiteturais e Privacidade (LGPD)

### 2.1 Separação entre Linguagem (IA) e Cálculo (Código)
- **Zero cálculo "de cabeça" pela IA:** a planilha bruta nunca é enviada no prompt do LLM.
- **Function Calling (`google-genai`):** o Gemini interpreta a pergunta em português, seleciona as ferramentas determinísticas em Python/SQL (`banco.py` ou `banco_fte.py`), recebe apenas resultados agregados/exatos e redige a resposta (podendo gerar gráficos interativos em `Altair`).

### 2.2 Text-to-SQL Seguro (Perguntas Livres)
Para perguntas cruzadas (*ad-hoc*) que não estão cobertas pelas ferramentas fixas, o agente pode acionar `consultar_sql_analitico` (Corte) ou `consultar_sql_analitico_fte` (FTE), protegidos por múltiplas camadas:
- Conexão DuckDB estritamente em modo somente leitura (`read_only=True`).
- Validação sintática pela **AST nativa do DuckDB**, permitindo apenas `SELECT` / `WITH` e bloqueando comandos de escrita, DDL, múltiplos comandos e funções de leitura de arquivos externos.
- **Lista branca de objetos LGPD-safe:**
  - *Corte & Religação:* apenas `vw_fechamento_enriquecido`, `equipes`, `servicos_valores` e `vw_pendencias_cadastro`.
  - *FTE:* apenas `vw_visitas_fte_enriquecida`, `agentes_fte` e `vw_agentes_fte_fora_lista`.
- Aplicação automática de `LIMIT` e *timeout* de execução, além da exibição da consulta SQL em bloco expansível no chat para auditoria.

### 2.3 Blindagem de Dados Pessoais (LGPD)
Os bancos DuckDB permanecem **100% locais**. Dados pessoais de moradores/clientes nunca são enviados à API do Gemini nem incluídos em exportações LGPD-safe:
- **Corte & Religação (bloqueadas nas views e exportações):** `nome_morador`, `endereco`, `matricula_unidade_comercial`, `hidrometro`, `referencia`, `coordenada_x`, `coordenada_y`, `parecer`, `historico_movimentacao`.
- **FTE (bloqueadas nas views e exportações):** `morador_cpf_cnpj_sl_rec`, `nome_morador_sl_rec`, `nome_mae_sl_rec`, `nome_pai_sl_rec`, `data_nascimento_sl_rec`, `telefone_celular_sl_rec`, `email_sl_rec`, campos de endereço/número/complemento/CEP, hidrômetros, `ligacao`, coordenadas GPS e observações livres.
- **Git Hygiene:** planilhas (`*.xlsx`, `*.xls`, `*.csv`), bancos (`*.duckdb`), `.env` e `config*.json` são mantidos fora do versionamento.

---

## 3. Regras de Negócio — Contrato Corte & Religação

### Importar a produção diária no Streamlit

1. Em **Corte & Religação → Painel & Configurações → Base & Importação**, abra **Importar produção diária de Corte**.
2. Selecione um ou mais arquivos `.xlsx` ou `.csv`. Pode misturar os formatos no mesmo envio. O Excel deve ter uma única aba. O CSV aceita UTF-8 ou Windows-1252 com ponto e vírgula, vírgula ou tabulação. Use a extração acumulada mais recente, com um arquivo completo por dia e regional. Não envie apenas as novidades da última hora.
3. Confira a regional sugerida pelo nome do arquivo e corrija se necessário. A data vem das linhas da planilha. O ciclo começa no dia 10 e termina no dia 9 do mês seguinte.
4. Compare a quantidade de OS com a anterior. Se houver redução, confira se a exportação está completa e se é a mais recente. O modelo não informa a hora de extração. Confirme os avisos e clique em **Confirmar importação diária**.
5. Em **Produção & Metas**, escolha o ciclo, o dia e a regional. As metas continuam sendo as do ciclo. O mapa usa as coordenadas disponíveis. A **Auditoria** apresenta as atividades sem OS em uma lista separada.

O modelo precisa de `Recurso`, `Data`, `Status da Atividade`, `Tipo de Atividade`, `Ordem de Serviço` e `Descrição do Serviço`. O código em `Recurso` identifica a equipe. A coluna `Motivo da Não Execução SER` tem prioridade sobre `Motivo Não Execução`. O sistema descarta canceladas e separa atividades auxiliares, como DDS e almoço, para que não gerem produção ou faturamento.

A confirmação substitui somente as cargas diárias selecionadas. Reenviar o mesmo arquivo não soma novamente as OS. Uma falha durante a gravação desfaz o lote inteiro. A carga operacional do ciclo completo substitui as diárias do ciclo e bloqueia novas cargas diárias desse período.

### Fechamento oficial do cliente em Corte & Religação

1. Confira se a base operacional completa do ciclo está carregada com os IDs das atividades. Se as diárias não tiverem esses IDs, carregue primeiro a base operacional completa.
2. Em **Painel & Configurações → Base & Importação → Fechamento oficial do cliente**, envie o boletim original em XLSX. A aba com nome terminado em GERAL deve conter um único ciclo, com uma linha por ID. A aba RECOMPOSIÇÃO, quando presente, detalha a medição por área.
3. Confira ciclo, quantidade e total antes de clicar em **Confirmar fechamento oficial**. Use a mesma opção para retificar um boletim. A carga comum de ciclo e a carga diária ficam bloqueadas para ciclos aprovados.

O sistema confere ID, ciclo, OS, data, serviço e status. Mantém as atividades internas sem OS e sem cobrança. Grava o **Valor a ser pago** em `fechamento.valor_item` com quatro casas decimais, inclusive quando o pagamento é zero. A tabela local `fechamento_cliente` guarda a primeira previsão, o pagamento com seis casas, a diferença, o valor unitário, o tipo de contrato, o status Sansys e os dados de recomposição. O reenvio preserva a primeira previsão. A tabela de preços permanece intacta.

O boletim é aplicado ao banco local. Uma reconstrução completa do banco substitui esse histórico. Guarde uma cópia do banco e os boletins antes de reconstruir.

### Produção diária de Cadastro & Vistoria

Em **Cadastro & Vistoria → Painel & Configurações → Base & Importação**, use **Importar produção diária de Cadastro**. O fluxo de arquivos acumulados, datas, regionais e proteção de ciclos fechados é o mesmo descrito acima. Cada contrato grava no seu próprio banco. O Cadastro também aceita `Equipe` em lugar de `Recurso`.

Confira o faturamento previsto por arquivo antes de confirmar. Em OS encerradas, o sistema preserva `Valor Item` quando preenchido, inclusive zero. Quando a coluna está ausente ou a célula está vazia, valem as regras abaixo.

| Situação | Faturamento |
|---|---|
| Concluída | Preço do serviço na tabela do Cadastro |
| Não concluída por Inexistência de Rede - Postergar | R$ 0,00 |
| Demais não concluídas | Valor de improdutiva da tabela, com padrão de R$ 11,82 |
| Pendente, em rota, iniciada ou auxiliar sem OS | R$ 0,00 |

O sistema exibe um aviso se houver serviço concluído sem preço, visita improdutiva sem motivo ou recurso sem código. O total fica parcial quando faltam preços. Confira as pendências antes de usar o valor para gestão. O filtro **Dia de produção** restringe os resultados do painel e mantém as metas financeiras do ciclo.

### 3.1 Modelo Relacional (3 Tabelas)
- `fechamento`: registros operacionais das OS importados por carga incremental de ciclo.
- `equipes`: cadastro oficial de equipes/colaboradores (originado da aba `Códigos TOA`), contendo código normalizado, nome do colaborador, função, contrato, cidade e tipo de veículo (`Moto` ou `Carro`).
- `servicos_valores`: tabela de preços unitários por serviço (sem duplicidades), contendo valor para `Concluído` e valor para `Não Concluído` (improdutiva).

### 3.2 Identificação de Operadores e Equipes
- O operador/técnico é identificado pela coluna `equipe` (nunca por `solicitante`), com normalização defensiva de strings (`.strip()`, remoção de artefatos numéricos `.0` vindos do Excel) e descarte de valores vazios/nulos.
- O código da planilha é cruzado com a tabela `equipes` para exibir o **nome real do colaborador** e o **tipo de veículo**.
- **Auditoria de Equipes Fora da Lista (`vw_pendencias_cadastro`):** códigos presentes no fechamento sem cadastro em `equipes` são destacados proativamente na interface, permitindo cadastrar colaborador, veículo (`Moto`/`Carro`), contrato e cidade diretamente no DuckDB.

### 3.3 Status de Atividades e Contagem de OS
- **Status existentes:** `Concluído`, `Não Concluído`, `Cancelado`, `Em rota`, `Iniciado`, `Pendente` (comparados de forma normalizada, tolerante a maiúsculas/minúsculas, acentos e espaços).
- **OS Realizada (Produtiva):** apenas registros com status normalizado igual a `Concluído`.
- **OS Improdutiva:** registros com status `Não Concluído` (com detalhamento pelo campo `motivo_nao_execucao_efetivo`, priorizando `motivo_nao_execucao_padronizado` sobre `motivo_nao_execucao`).
- **Deduplicação de `ordem_servico`:** uma mesma OS pode aparecer repetida na planilha (ex.: tentativas `Não Concluído` anteriores ou múltiplas movimentações). O sistema filtra primeiro por `Concluído` e suporta dois critérios configuráveis em `config.json`:
  - `os_unica` *(padrão)*: conta `ordem_servico` distinta (`COUNT(DISTINCT ordem_servico)`).
  - `todas_linhas`: conta o total de linhas concluídas.
  - Nas respostas analíticas, o sistema mantém transparência exibindo tanto OS únicas quanto total de linhas concluídas quando houver diferença.

### 3.4 Metas por Tipo de Veículo e Ritmo Diário
- A meta é avaliada **por equipe dentro de cada ciclo operacional**:
  - **Moto:** `500` OS por ciclo *(padrão editável)*.
  - **Carro:** `60` OS por ciclo *(padrão editável)*.
  - **Fallback:** equipes ainda não classificadas assumem o veículo padrão (`Moto`) até serem ajustadas, sendo sinalizadas para revisão.
- **Sincronização de Alterações:** alterações manuais de `Moto`/`Carro` na interface atualizam simultaneamente `config.json` e a tabela `equipes` do DuckDB, garantindo consistência imediata entre chat, painel, SQL analítico e exportações.
- **Ritmo Diário e Ciclo Parcial:** a avaliação de metas calcula **dias efetivamente trabalhados**, **média diária de OS** e **projeção de ciclo cheio**, sinalizando automaticamente ciclos parciais para diferenciar baixa produtividade real de férias, afastamentos ou admissões recentes.

### 3.5 Faturamento (R$) e Classificação Financeira
- **Regra de Cálculo de `valor_final`:**
  1. Se a linha do fechamento já trouxer `valor_item` preenchido, esse valor original prevalece (garantindo alinhamento centavo a centavo com a planilha de fechamento).
  2. Se `valor_item` vier vazio/ausente (como em cargas incrementais brutas), o sistema aplica automaticamente a tabela `servicos_valores`:
     - `status = Concluído` → `valor_concluido`
     - `status = Não Concluído` → `valor_nao_concluido` (improdutiva remunerada conforme tabela)
     - Demais status → `R$ 0,00`
- **Classificações Financeiras:** o banco preserva e permite recortes analíticos por `capex`, `opex` e `asd`, além de auditoria automática de serviços concluídos sem preço unitário cadastrado.

### 3.6 Padronização de Tempos, SLA e Dia da Semana
Definida na migration [`migrations/002_tempos_e_sla.sql`](migrations/002_tempos_e_sla.sql):
- **Duração (`duracao_minutos`) e Deslocamento (`deslocamento_minutos`):** converte textos `HH:MM` e `HH:MM:SS` em minutos numéricos (`DOUBLE`); valores malformados/ambíguos viram `NULL` para não distorcer médias e medianas.
- **Timestamps de SLA (`inicio_sla` e `fim_sla`):** trata múltiplos formatos (`DD/MM/YYYY HH:MM:SS`, `DD/MM/YY HH:MM`, ISO) discriminando explicitamente anos de 4 dígitos vs. 2 dígitos via regex (evitando que o ano `'26'` seja interpretado como `0026 d.C.`).
- **Término Real da Execução (`inicio_fim`):** combina `_data_atividade` com a hora final de `HH:MM - HH:MM`, tratando automaticamente virada de meia-noite (`hora_fim < hora_inicio` soma `+1 dia`).
- **Cumprimento de SLA (`dentro_do_sla`):**
  - *Precisão `'timestamp'`:* `fim_execucao_ts <= fim_sla_ts` quando há `fim_sla_ts` e `inicio_fim` válidos.
  - *Precisão `'data'`:* `_data_atividade <= DATE(fim_sla_ts)` quando `inicio_fim` veio vazio, mantendo transparência da cobertura e precisão nas consultas.
  - `NULL` quando `fim_sla_ts` não existe no registro.
- **Dia da Semana:** derivado de `_data_atividade` via `ISODOW` (`1 = Segunda-feira` até `7 = Domingo`).

### 3.7 Ciclos Operacionais
- Ciclos são padronizados e ordenados cronologicamente, suportando resolução de linguagem natural no chat (ex.: *"último ciclo"*, *"ciclo anterior"*, *"outubro de 2026"*).
- Caso o usuário mencione um ciclo inexistente, o assistente lista os ciclos reais disponíveis na base.

---

## 4. Regras de Negócio — Contrato FTE

### 4.1 Hierarquia Operacional e Cadastro de Agentes
- A estrutura segue a hierarquia **Regional → Equipe → Agente**.
- O banco já nasce pré-populado com a base oficial (`agentes_fte_padrao.py`): **108 agentes**, **23 equipes**, **3 regionais** (`Sul`, `Norte` e `Metropolitana`) e **5 aliases oficiais**.
- **Aliases e Agentes Fora da Lista (`vw_agentes_fte_fora_lista`):** nomes presentes nos CSVs/Excels que não batem exatamente com um agente cadastrado são sinalizados no topo do painel, permitindo em 1 clique **Vincular como Alias** a um agente existente ou **Cadastrar Novo Agente** (Regional + Equipe), recalculando os números imediatamente.

### 4.2 Ingestão Multi-CSV/Excel e Coalescência de Blocos
- Suporta carga de múltiplos arquivos **CSV** (delimitador `;`, com detecção automática de encoding `UTF-8` / `ISO-8859-1`) e **Excel** (`.xlsx`/`.xls`), em modo **acumular** ou **substituir**, com rastreabilidade em `arquivos_carga_fte`.
- **Coalescência dos 3 Blocos de Formulário:** os relatórios FTE trazem colunas empilhadas em 3 blocos (base, `cmrClas_*` e `*_Sl_rec`). O motor unifica automaticamente `municipio`, `bairro`, `sitImovel` e `tipoApontamento` detalhado preservando a integridade das análises.

### 4.3 Deduplicação Idempotente por `NRVISITA`
- Ao acumular múltiplos arquivos ou reimportar extrações sobrepostas, o sistema deduplica registros de forma idempotente pela chave `NRVISITA` (ou por chave composta determinística quando `NRVISITA` vier vazio), registrando quantos duplicados foram ignorados e oferecendo também ação manual de remoção de duplicados na tela de configurações.

### 4.4 Classificação Oficial das 5 Categorias e Conversão (%)
Implementada em `classificar_registro_fte` (`banco_fte.py`) com fidelidade matemática exata ao painel oficial, seguindo **ordem estrita de precedência**:
1. **`FRAUDE`:** quando `tipoApontamento` (base) ou `SITUACAO` contém `"FRAUDE"`.
2. **`AUSENTE`:** quando `tipoApontamento` (base) é `"CLIENTE AUSENTE"`, ou está vazio e `SITUACAO` é `"CLIENTE AUSENTE"`.
3. **`RECUSA`:** quando `tipoApontamento` (base) é `"RECUSA"`, ou está vazio e `SITUACAO` é `"RECUSA"`.
4. **`VENDAS`:** quando `tipoApontamento` (base) está **vazio** e `SITUACAO` contém `"SE LIGA - RECADASTRO"` ou `"SE LIGA-RECADASTRAR"`.
   - *Detalhe crítico de negócio:* a classificação avalia o campo base `tipoApontamento` **sem coalescer** com `tipoApontamento_Sl_rec`, pois registros de `SE LIGA - RECADASTRO` vêm com `tipoApontamento` vazio e `tipoApontamento_Sl_rec` preenchido (ex.: *Ligação Nova* / *Ativação Comercial*). O campo coalescido `tipo_apontamento_detalhado` é preservado separadamente para análises granulares.
5. **`OUTROS`:** todos os demais registros.

- **Taxa de Conversão (%):** proporção de visitas classificadas como `VENDAS` (`Se Liga - Recadastro`) sobre o total de visitas no recorte analisado.

### 4.5 Metas Individuais e Recorte Temporal
- **Metas:** não há distinção por veículo; a meta é configurável **por agente** (padrão `50` visitas, salva em `config_fte.json`), com cálculo automático de **meta proporcional por equipe e por regional**.
- **Recorte Temporal:** não existe coluna de ciclo explícito; todos os filtros de período, ritmo diário/horário e ordenação cronológica utilizam o carimbo exato `DATAHORAFIM` (com precisão em segundos) ou o arquivo de carga.

---

## 5. Regras de Mapa, Rota do Dia e Seleção em Laço

Operadas por [`geo.py`](geo.py), [`mapa_rota.py`](mapa_rota.py) e [`mapa_rota_fte.py`](mapa_rota_fte.py) diretamente sobre o DuckDB local (sem jamais enviar coordenadas à IA):

- **Normalização de Coordenadas e Caixa Geográfica de Sergipe:** corrige automaticamente coordenadas exportadas sem ponto decimal (ex.: `-1071296` → `-10.71296`, `-3731189` → `-37.31189`, incluindo padrões de 6 dígitos) e valida se o ponto cai dentro da caixa geográfica segura de Sergipe (`Lat [-11.75, -9.35]`, `Lon [-38.45, -36.20]`).
- **Modos de Renderização e Camadas:** Leaflet interativo em **Canvas/Rápido** (para 30k+ pontos), **Clusters** e **Pinos**, com mapas **Escuro**, **Google Ruas** e **Satélite**.
- **Paleta de Marcadores por Contrato:**
  - *Corte & Religação:* Azul (`Suspensão Concluída`), Verde (`Religação Concluída`), Vermelho (`Não Concluído / Improdutiva`), Âmbar (`Fora do SLA`), Roxo (`Outros Concluídos`).
  - *FTE:* Verde (`Vendas / Se Liga - Recadastro`), Laranja (`Ausente`), Vermelho (`Recusa`), Roxo (`Fraude`), Azul (`Outros`).
- **Rota Cronológica do Dia (`1 → N`):** ao selecionar 1 equipe/agente e 1 dia, traça a linha cronológica numerada (via `inicio_fim` no Corte ou `DATAHORAFIM` em segundos no FTE) com cálculo geodésico de distância (**fórmula de Haversine**).
- **Seleção em Laço (*Lasso*):** permite circular áreas à mão livre no mapa (algoritmo *Ray-Casting*) e exportar apenas os pontos selecionados em **CSV** (`;`, UTF-8 BOM) ou **PDF A4 Paisagem** (`297×210mm`) com link clicável do Google Maps — contendo apenas campos operacionais LGPD-safe.

---

## 6. Regras de Auditoria de Campo e Monitoramento Híbrido

Implementadas em [`auditoria.py`](auditoria.py) (Corte) e [`auditoria_fte.py`](auditoria_fte.py) (FTE) via SQL local no DuckDB:

### 6.1 Os 5 Detectores Automáticos de Anomalias
| Detector | Severidade | Regra em Corte & Religação | Regra em FTE |
| :--- | :--- | :--- | :--- |
| **📡 Sem GPS** | Média | Registros sem coordenada válida em Sergipe em ciclos com cobertura de GPS. | Visitas sem coordenada válida em Sergipe em datas com cobertura ≥ limiar. |
| **📍 Coordenada Repetida** | Alta | `3+` baixas do mesmo operador na mesma coordenada exata no mesmo dia. | `3+` apontamentos do mesmo agente na mesma coordenada exata no mesmo dia. |
| **⚡ Rajada Temporal** | Alta | `3+` OS finalizadas no mesmo minuto **ou** OS com duração zerada. | `3+` apontamentos do mesmo agente finalizados no mesmo minuto (`DATAHORAFIM`). |
| **🚀 Deslocamento Suspeito** | Alta | Distância Haversine incompatível com o intervalo entre duas OS consecutivas no mesmo dia. | Distância Haversine incompatível com o intervalo em segundos (`DATAHORAFIM`) entre duas visitas consecutivas. |
| **🔁 Sequência de Improdutivas** | Média/Alta | `5+` registros `Não Concluído` consecutivos do mesmo operador. | `5+` visitas consecutivas de `AUSENTE` ou `RECUSA` pelo mesmo agente. |

*Nota:* no contrato FTE, o sistema informa explicitamente que checagens dependentes de `duração individual` e `SLA` não se aplicam por não existirem na base.

### 6.2 Monitoramento Híbrido e Semáforo de Atenção
- **Modo Tempo Real** (extração parcial do dia ou acompanhamento via `DATAHORAFIM` com relógio de referência configurável):
  - 🟢 **Verde:** último apontamento há `< 15 min`.
  - 🟡 **Amarelo:** ociosidade entre `15 min` e `1 hora`.
  - 🔴 **Vermelho:** ociosidade `> 1 hora` ou sem registro no dia.
- **Modo Ritmo do Ciclo** (base de fechamento do Corte): projeta o atingimento da meta no meio do ciclo a partir de dias trabalhados e média diária, sinalizando equipes em risco.
- **Drill-down em 1 clique:** qualquer equipe/agente listado na auditoria ou no monitoramento abre diretamente sua **Rota do Dia** no mapa ou sua tabela paginada de apontamentos com link do Google Maps.

---

## 7. Visões da Interface (Streamlit)

### Modelo e validação da IA

Corte, Cadastro e FTE usam o mesmo modelo, `gemini-3.5-flash-lite`, para gerar SQL, analisar dados e redigir respostas. Para alterar o padrão, edite `MODELO_PADRAO` e `CONFIG_IA_PADRAO` em `core/ia.py` e reinicie o Streamlit. A chave `GEMINI_API_KEY` continua no ambiente ou no arquivo `.env`. As antigas preferências em JSON e variáveis de modelo são ignoradas.

A validação semântica fica ativa com até duas correções por pergunta. Com `MODO_DEV=true`, o chat exibe consultas, resultados técnicos e consumo por pergunta. Use esse modo apenas em ambiente restrito.

O dicionário de cada contrato explica como interpretar métricas e campos. A validação inspeciona a estrutura do SQL e detecta divergências conhecidas de dimensão, data, status, vendas e faturamento. Ela também se aplica aos gráficos SQL. Ainda é preciso conferir perguntas ambíguas ou combinações novas de filtros. As proteções de leitura e privacidade do banco funcionam mesmo com a validação semântica desativada.

Execute `.\.venv\Scripts\python.exe -m core.avaliacao_ia` para verificar os 54 gabaritos locais sem chamadas externas. São 18 perguntas por contrato, com consultas de referência e valores esperados em dados fictícios.

A aplicação ([`app.py`](app.py)) organiza a operação em **5 visões integradas** (ativas para ambos os contratos):

1. **💬 Chatbot Analítico:** conversa em português com histórico, atalhos executivos de 1 clique, ferramentas determinísticas, SQL auditável em bloco expansível e gráficos interativos `Altair` (prontos + dinâmicos sob demanda) com download em PNG/SVG.
2. **📊 Produção & Metas:** filtros combinados em tempo real, cartões KPI clicáveis, tabela hierárquica com barra de progresso de meta, alerta/cadastro rápido de equipes/agentes fora da lista, resumo pronto para **WhatsApp** e exportação em **CSV** e **PDF A4 Paisagem**.
3. **🗺️ Mapa & Rota do Dia:** visualização geoespacial LGPD-safe, rota cronológica numerada `1 → N` e seleção em laço com exportação CSV / PDF A4 Paisagem + Google Maps.
4. **🛡️ Auditoria & Monitoramento:** 5 detectores de anomalias, tabela paginada com busca e Google Maps, e monitoramento híbrido (Tempo Real + Ritmo) com *drill-down* para o mapa.
5. **⚙️ Painel & Configurações:** importação incremental (Excel / Multi-CSV), remoção de duplicados, edição de metas, veículos, preços e agentes/aliases e exportação consolidada LGPD-safe.

---

## 8. Estrutura do Projeto

```text
bot-corte-sergipe/
├── app.py                          # Interface principal Streamlit (seletor de contrato + 5 visões)
├── contratos.py                    # Catálogo de contratos e matriz de capacidades da base
├── config.py                       # Metas padrão e persistência atômica (config.json / config_fte.json)
├── agente.py                       # Integração Google Gemini (google-genai) + Function Calling multi-contrato
├── banco.py                        # Motor DuckDB, ferramentas determinísticas e Text-to-SQL (Corte)
├── banco_fte.py                    # Motor DuckDB, ingestão Multi-CSV/Excel e ferramentas (FTE)
├── dados.py                        # Normalização de ciclos, strings e regras auxiliares
├── agentes_fte_padrao.py           # Base oficial de 108 agentes, 23 equipes, 3 regionais e aliases (FTE)
├── graficos.py / graficos_fte.py   # Visualizações interativas Altair (prontas e dinâmicas via SQL)
├── painel_producao.py              # Visão Produção & Metas (Corte)
├── painel_producao_fte.py          # Visão Produção & Metas (FTE)
├── painel_config_fte.py            # Painel de cargas, agentes/aliases e configurações (FTE)
├── relatorios_painel.py            # Exportadores WhatsApp e PDF A4 Paisagem (Corte)
├── relatorios_painel_fte.py        # Exportadores WhatsApp, CSV e PDF A4 Paisagem (FTE)
├── geo.py                          # Normalização GPS Sergipe, Haversine, Ray-Casting e PDF/CSV de Laço
├── mapa_rota.py / mapa_rota_fte.py # Visão Mapa & Rota do Dia (Leaflet local)
├── auditoria.py / auditoria_fte.py # Detectores de anomalias e monitoramento híbrido
├── auditoria_monitoramento.py      # UI de Auditoria & Monitoramento (Corte)
├── auditoria_monitoramento_fte.py  # UI de Auditoria & Monitoramento (FTE)
├── importar_banco.py               # Script CLI para carga inicial/incremental do banco DuckDB
├── servir_banco_rede.py            # Utilitário para servir acesso em rede local
├── resumo_executivo.py             # Resumo Executivo de Fechamento em Markdown e PDF (Corte e FTE)
├── sincronizacao.py                # Sincronização idempotente (Google Sheets, SQL corporativo, pasta)
├── api_server.py                   # API REST FastAPI multi-contrato LGPD-safe + servidor Web App
├── painel_sync_api.py              # UI Streamlit de Resumo Executivo, Sincronização Externa e API
├── web/                            # Front-end Web Unificado (SPA Dark/Light sem recarregamento)
├── migrations/                     # Migrations SQL versionadas (Corte e migrations/fte/)
├── tests/                          # Suíte automatizada de testes (pytest) com dados sintéticos
├── AGENTS.md                       # Contexto arquitetural e diretrizes originais do projeto
└── EVOLUCAO.md                     # Histórico de entregas por fase e roadmap futuro
```

---

## 9. Como Rodar Localmente

1. **Configure a chave da API do Google Gemini:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edite o arquivo `.env` e preencha `GEMINI_API_KEY`.

2. **Importe a base inicial (opcional via CLI — também disponível na tela `⚙️ Painel & Configurações`):**
   ```powershell
   .\.venv\Scripts\python.exe importar_banco.py "C:\caminho\para\sua_planilha.xlsx"
   ```

3. **Inicie a interface Streamlit:**
   ```powershell
   .\.venv\Scripts\streamlit.exe run app.py
   ```

4. **Opcional — Inicie a API REST FastAPI + Web App Unificado (Dark/Light):**
   ```powershell
   .\.venv\Scripts\uvicorn.exe api_server:app --host 0.0.0.0 --port 8000
   ```
   Acesse `http://localhost:8000/` (Web App) ou `http://localhost:8000/docs` (Swagger UI).

5. **Opcional — Sincronização agendada via CLI:**
   ```powershell
   .\.venv\Scripts\python.exe sincronizacao.py --executar-todas
   ```
   ```

4. **Execute a suíte de testes automatizados:**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -v
   ```
