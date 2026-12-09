# Evolução do Sistema — Bot Corte Sergipe

Documento executivo e técnico que resume **o que o sistema já faz hoje** e o **plano de evolução** para ampliar a cobertura de perguntas de diretoria e gestão operacional.

---

## 1. Estado Atual (Resumo Executivo)

O **Bot Corte Sergipe** opera como uma plataforma analítica multi-contrato local em Sergipe (**⚡ Corte & Religação** e **📋 FTE & Recadastro**), combinando:

- **Arquitetura Multi-Contrato com Isolamento Físico (`contratos.py`):** escolha inicial de contrato na entrada e troca rápida na barra lateral, com bancos DuckDB separados (`producao_corte.duckdb` vs. `producao_fte_recadastro.duckdb`), configurações isoladas (`config.json` vs. `config_fte.json`) e matriz de capacidades da base para avisos amigáveis quando uma métrica não se aplica ao contrato ativo.
- **Banco analítico local (DuckDB):**
  - *Corte & Religação:* modelo relacional de 3 tabelas (`fechamento`, `equipes`, `servicos_valores`).
  - *FTE & Recadastro (`banco_fte.py` + `migrations/fte/001_schema_fte.sql`):* schema isolado com `agentes_fte` (108 agentes, 23 equipes, 3 regionais e 5 aliases oficiais), `agentes_fte_aliases`, `arquivos_carga_fte` e `visitas_fte`, com leitura Multi-CSV (`;` UTF-8/ISO-8859-1) e Excel, coalescência dos 3 blocos de formulário, classificação fiel ao HTML e deduplicação idempotente por `NRVISITA`.
- **Inteligência Artificial com cálculo determinístico:** o Google Gemini interpreta a pergunta em português e aciona ferramentas Python/SQL locais em **ambos os contratos** — no Corte & Religação e no FTE & Recadastro (`agente.py` com roteamento por contrato, ferramentas determinísticas dedicadas em `banco_fte.py`, Text-to-SQL seguro e gráficos interativos em `graficos_fte.py`, além de avisos amigáveis para métricas ausentes na base) — a IA nunca faz contas "de cabeça".
- **Privacidade por arquitetura (LGPD):** colunas pessoais de moradores ficam restritas à base local e nunca trafegam para a API da IA nem para exportações LGPD-safe (`vw_fechamento_enriquecido` no Corte e `vw_visitas_fte_enriquecida` / `vw_agentes_fte_fora_lista` no FTE).
- **Interface limpa em 5 visões (Streamlit) + Web App Unificado (FastAPI):** `Chatbot Analítico` (conversa e gráficos ativos para **Corte & Religação** e **FTE & Recadastro**), `Produção & Metas` (painel tático com filtros, KPIs clicáveis, tabela hierárquica, WhatsApp, CSV, PDF Mobile/A4, Resumo Executivo em Markdown/PDF e cadastro rápido ativo para **Corte & Religação** e **FTE & Recadastro**), `Mapa & Rota do Dia` (mapa Leaflet local LGPD-safe em Canvas 30k+/Clusters/Pinos, Rota Cronológica `1 → N` e Seleção em Laço com CSV/PDF Mobile + Google Maps ativo para **Corte & Religação** e **FTE & Recadastro**), `Auditoria & Monitoramento` (5 detectores automáticos de anomalias em SQL no DuckDB, tabela paginada com Google Maps e Monitoramento Híbrido Ritmo + Tempo Real com *drill-down* direto para a Rota do Dia ativo para **Corte & Religação** e **FTE & Recadastro**) e `Painel & Configurações` (cargas, exportação, metas, preços, veículos, agentes/aliases FTE, Sincronização Externa e IA).
- **Resumo Executivo, Sincronização & Escala (`resumo_executivo.py`, `sincronizacao.py`, `api_server.py`, `web/`):** geração de Resumo Executivo de Fechamento em Markdown e PDF A4 para diretoria; sincronização idempotente via SHA-256 (Google Sheets, SQLite/DuckDB/Postgres somente leitura e pasta monitorada); API REST FastAPI + Front-end SPA Dark/Light em `/`.

---

## 2. O Que o Sistema Já Faz Hoje

### Consultas no Chat (11 ferramentas determinísticas + Text-to-SQL seguro + gráficos dinâmicos)
- **Visão geral e ciclos:** lista ciclos em ordem cronológica e entende datas naturais (*"outubro de 2026"*, *"último ciclo"*, *"ciclo anterior"*).
- **Operadores e equipes:** conta equipes no total ou por ciclo, já trazendo o nome real do colaborador e o tipo de veículo (`Moto` ou `Carro`) da aba `Códigos TOA`.
- **Produção de OS e status:** contabiliza OS concluídas (com transparência entre OS única e linhas concluídas) e a distribuição entre `Concluído` e `Não Concluído`.
- **Avaliação de metas e ritmo diário:** identifica quem bateu e quem não bateu a meta (Moto padrão `500` / Carro padrão `60`, editáveis pela interface), trazendo percentual atingido, saldo faltante, **dias trabalhados**, **média diária de OS**, **projeção de ciclo cheio** e sinalização automática de ciclo parcial (diferenciando baixa produtividade de férias/afastamentos/admissões recentes via `avaliar_metas` e `consultar_ritmo_diario_equipes`).
- **Tempos padronizados, SLA e dia da semana (`consultar_tempos_e_sla`):** calcula duração média/mediana (`duracao_minutos`), deslocamento médio/mediano (`deslocamento_minutos`), taxa de cumprimento de SLA (`dentro_do_sla`, com transparência de cobertura e precisão `timestamp` vs. `data`), comparativo Moto vs. Carro e produtividade/SLA por dia da semana (`dia_semana`).
- **Faturamento (R$):** calcula faturamento total geral ou por ciclo (alinhado centavo a centavo com a planilha de fechamento), separando serviços concluídos e improdutivas (`Não Concluído`), além de rankings de top serviços e top equipes.
- **Análise comparativa direta entre dois ciclos (`comparar_ciclos`):** compara dois ciclos (por padrão penúltimo vs. último) em produção (OS), faturamento (R$), ticket médio, taxa de improdutividade (em pontos percentuais `p.p.`), SLA, Moto vs. Carro, maiores altas e quedas por equipe (separando equipes ativas nos dois ciclos de entradas/saídas) e motivos de não execução que mais variaram.
- **Auditoria de cadastro:** aponta códigos de equipe presentes no fechamento sem cadastro em `Códigos TOA` e serviços concluídos sem preço unitário.
- **Consultas cruzadas sob demanda (`consultar_sql_analitico`):** executa DuckDB SQL somente leitura (`read_only=True`, sem acesso externo) sobre a lista branca LGPD-safe (`vw_fechamento_enriquecido`, `equipes`, `servicos_valores` e `vw_pendencias_cadastro`), com validação pela AST nativa do DuckDB, `LIMIT` automático, *timeout* real e exibição da consulta SQL em bloco expansível no chat.
- **Consistência de veículos no DuckDB:** edições manuais de `Moto`/`Carro` feitas na interface atualizam diretamente a tabela `equipes` do DuckDB, garantindo consistência imediata entre chat, consultas SQL analíticas e exportação consolidada.

### Visualizações Interativas (9 gráficos prontos + Gráficos Dinâmicos via SQL)
- Panorama de metas de 100% das equipes (proporção, faixas de atingimento e curva ranqueada).
- Evolução de OS concluídas por ciclo e evolução de faturamento (R$) por ciclo.
- Comparativo divergente entre dois ciclos (`comparativo_ciclos`: maiores altas em verde vs. maiores quedas em vermelho em produção ou faturamento).
- Top serviços por faturamento e ranking de equipes por produção.
- Distribuição por status, motivos de não execução e produção por dimensão (`cidade`, `bairro`, `tipo_atividade`, `origem`).
- **Gráficos dinâmicos sob demanda (`gerar_grafico_dinamico`):** gera gráficos interativos de **barras**, **barras horizontais**, **linhas** (série única ou multi-séries) e **dispersão** diretamente a partir de qualquer consulta DuckDB SQL analítica LGPD-safe, com auditoria do SQL executado em bloco expansível no chat.
- **Atalhos executivos na tela inicial do chat:** botões de 1 clique para *"Resumo executivo do último ciclo"*, *"Top 10 quedas de produção"*, *"Faturamento CAPEX vs OPEX"*, *"Comparar último vs. anterior"* e visualizações operacionais.

### Operação, Carga e Exportação
- **Carga incremental:** importa novos ciclos mensais (com ou sem coluna `Valor Item`, preenchendo automaticamente pela tabela de preços quando ausente) e atualiza cadastro de equipes/preços sem reconstruir tudo do zero.
- **Higienização automática:** padroniza ciclos (`DD/MM/AAAA`), status (`Concluído` / `Não Concluído`), códigos de equipe e remove artefatos numéricos do Excel (como `.0` em IDs).
- **Exportação consolidada (`CSV` e `XLSX`):** gera a base completa do fechamento já enriquecida com `colaborador`, `funcao_equipe`, `contrato_equipe`, `cidade_equipe`, `tipo_veiculo`, `meta` e `valor_item` consolidado.

---

## 3. Pontos de Melhoria Identificados

Hoje o chat responde muito bem às perguntas mapeadas nas 8 ferramentas fixas, mas ainda possui lacunas frente a perguntas livres de dono/gestor:

1. **Perguntas cruzadas sob demanda (*ad-hoc*):** filtros combinados que não existem nas ferramentas atuais (ex.: faturamento de uma cidade específica em um serviço específico; taxa de improdutividade apenas das equipes de Carro; motivo de não execução por equipe ou bairro; ticket médio por OS).
2. **Acompanhamento individual e ritmo diário:** histórico de um único colaborador ao longo dos ciclos, comparativo direto de queda/crescimento entre ciclos, produção por dia da semana e média de OS por dia efetivamente trabalhado.
3. **Colunas já existentes no banco, mas sem exploração ativa:**
   - **Classificação financeira:** `capex`, `opex` e `asd`.
   - **Tempos e SLA:** `inicio_sla`, `fim_sla`, `duracao` e `tempo_deslocamento` (hoje armazenados como texto `VARCHAR`, sem conversão numérica/temporal).
   - **Estrutura, saneamento e telemetria:** `funcao_equipe`, `contrato_equipe`, `cidade_equipe`, colunas `imovel_*`, `cliente_*` e `telemetria_*`.
4. **Gráficos limitados aos 8 modelos fixos:** perguntas analíticas livres ainda não podem gerar gráficos dinâmicos sob demanda.
5. **Sincronização de alterações manuais de veículo:** ajustes manuais de `Moto`/`Carro` na interface hoje ficam no `config.json` (aplicados nas metas do chat), mas ainda não refletem diretamente na tabela `equipes` do DuckDB (usada na exportação e futuras consultas SQL).

---

## 4. Plano de Evolução

### Fase 1 — Consultas Livres com Text-to-SQL Seguro *(Concluída)*
**Objetivo:** Permitir que o chatbot responda praticamente qualquer pergunta cruzada feita por dono ou gestor, mantendo 100% da precisão matemática e da blindagem LGPD.

- [x] Criar a ferramenta `consultar_sql_analitico` em `banco.py` e registrá-la no `agente.py` como complemento às 8 ferramentas padrão.
- [x] Implementar camada rígida de segurança antes da execução:
  - Conexão DuckDB estritamente em modo somente leitura (`read_only=True`).
  - Validação sintática permitindo apenas `SELECT` / `WITH` (bloqueando `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `COPY`, `ATTACH`, funções de leitura de arquivos e múltiplos comandos).
  - Lista branca de objetos permitidos: apenas `vw_fechamento_enriquecido`, `equipes`, `servicos_valores` e `vw_pendencias_cadastro` (bloqueando acesso direto à tabela `fechamento` que contém colunas LGPD).
  - Limite automático de linhas (`LIMIT`) e tempo máximo de execução (*timeout*).
- [x] Exibir na interface do chat (em bloco expansível opcional) a consulta SQL executada para transparência e auditoria gerencial.
- [x] Criar bateria de testes automatizados validando bloqueios de segurança (LGPD e comandos destrutivos) e perguntas cruzadas reais (colaborador por ciclo, CAPEX/OPEX/ASD, ticket médio, improdutividade por veículo, média por dia trabalhado).

> **Impacto esperado:** Destrava imediatamente ~90%+ das perguntas livres de negócio (histórico individual, recortes por cidade/bairro/serviço/contrato/veículo, CAPEX/OPEX/ASD, dias trabalhados, comparações entre ciclos e telemetria/saneamento).

---

### Fase 2 — Padronização de Tempos, SLA e Consistência do Banco *(Concluída)*
**Objetivo:** Transformar dados de tempo e SLA em indicadores confiáveis e eliminar divergências entre configurações manuais e o banco.

- [x] Inspecionar os formatos reais de `duracao`, `tempo_deslocamento`, `inicio_sla`, `fim_sla` e `inicio_fim` na base de produção.
- [x] Adicionar colunas analíticas padronizadas no schema/view (`duracao_minutos`, `deslocamento_minutos`, `dentro_do_sla`, `dia_semana`) via nova migration (`002_tempos_e_sla.sql`).
- [x] Sincronizar edições manuais de tipo de veículo (`Moto`/`Carro`) da interface diretamente na tabela `equipes` do DuckDB, garantindo consistência total entre chat, SQL analítico e exportação consolidada.
- [x] Adicionar indicadores de **dias trabalhados por equipe no ciclo** e **média diária de OS**, permitindo diferenciar baixa performance de férias/afastamentos/admissões recentes.

---

### Fase 3 — Gráficos Dinâmicos e Inteligência Comparativa *(Concluída)*
**Objetivo:** Dar poder visual às perguntas livres e automatizar leituras comparativas de gestão.

- [x] Adicionar geração de **gráfico dinâmico** (barras, linhas ou dispersão) a partir do retorno de consultas analíticas livres no chat.
- [x] Criar análise comparativa direta entre dois ciclos (quem mais subiu, quem mais caiu em produção e faturamento, variação de improdutividade).
- [x] Incluir atalhos de perguntas executivas na tela inicial do chat (ex.: *"Resumo executivo do último ciclo"*, *"Top 10 quedas de produção"*, *"Faturamento CAPEX vs OPEX"*).

---

### Fase 4 — Painel de Produção, Metas & Resumos Mobile *(Concluída)*
**Objetivo:** Incorporar ao Streamlit a camada visual tática inspirada no Painel Integrado FTE (aprovado pelos gestores), lendo diretamente do DuckDB (`vw_fechamento_enriquecido`) e adaptada às regras do contrato de corte e religação.

- [x] Criar visão dedicada `📊 Produção & Metas` no Streamlit com filtros combinados em tempo real: **Ciclo**, **Regional** (`origem`: Metropolitana / Sul / Norte), **Tipo de Veículo** (`Moto` / `Carro`), **Múltiplas Equipes**, **Cidade** e **Tipo de Atividade** (`Suspensão`, `Religação`, `Supressão`, etc.).
- [x] Exibir cartões KPI executivos clicáveis (**Total OS**, **Concluídas**, **Improdutivas**, **Taxa de Execução %**, **SLA %** e **Faturamento R$**).
- [x] Montar tabela hierárquica (**Regional → Equipe / Colaborador**) com ordenação por qualquer coluna, opção **"Ocultar zerados"** e barra visual de progresso em relação à meta (`Moto: 500` / `Carro: 60`).
- [x] Adicionar botão **"Copiar Resumo WhatsApp"** (texto estruturado pronto para colar nos grupos de coordenação).
- [x] Implementar exportação em **PDF Mobile** (layout vertical compacto `120x215mm` pensado para leitura no celular sem zoom, com 1 página única quando 1 equipe é selecionada) e **PDF A4** clássico (paisagem).
- [x] Adicionar alerta proativo no topo para **Equipes Fora da Lista** (`vw_pendencias_cadastro`), permitindo cadastrar o código da equipe (nome, `Moto`/`Carro`, contrato e cidade) direto na tabela `equipes` do DuckDB sem precisar editar planilhas externas.

---

### Fase 5 — Mapa de Atuação, Rota do Dia & Seleção em Laço *(LGPD-Safe — Concluída)*
**Objetivo:** Trazer inteligência geoespacial para os coordenadores de campo usando as colunas `coordenada_x`, `coordenada_y`, `data` e `inicio_fim` já presentes no DuckDB (~99,9% de cobertura no ciclo recente), preservando 100% da blindagem LGPD.

- [x] Criar visão `🗺️ Mapa & Rota do Dia` embutindo componente Leaflet interativo (modos **Canvas/Rápido** para 30k+ pontos, **Clusters** e **Pinos**, com camadas **Escuro**, **Google Ruas** e **Satélite**) alimentado diretamente pelo DuckDB local — sem nunca enviar coordenadas ou endereços para a API da IA.
- [x] Implementar normalização automática de coordenadas sem ponto decimal (ex.: `-1071296` → `-10.71296` e `-3731189` → `-37.31189`) com validação de caixa geográfica para Sergipe.
- [x] Classificar marcadores por cor voltada à operação de corte: `Suspensão Concluída`, `Religação Concluída`, `Não Concluído / Improdutiva` e `Fora do SLA`.
- [x] Implementar **Rota Cronológica do Dia** (ao selecionar 1 equipe e 1 dia, traçar linha tracejada ligando os pontos em ordem cronológica numerada `1 → 2 → 3...` via `inicio_fim`) para auditar deslocamento e eficiência de roteiro.
- [x] Implementar **Seleção em Laço (*Lasso*)** à mão livre no mapa para circular regiões críticas (ex.: concentração de OS improdutivas em um bairro) e exportar apenas os pontos circulados em **CSV** ou **PDF Mobile com link clicável do Google Maps** para repasse imediato às equipes em campo.

---

### Fase 6 — Auditoria de Campo, Anomalias & Monitoramento Híbrido *(LGPD-Safe — Concluída)*
**Objetivo:** Detectar automaticamente desvios operacionais de campo via SQL no DuckDB e oferecer acompanhamento de ritmo/ociosidade com *drill-down* direto para o mapa.

- [x] Criar visão `🛡️ Auditoria & Monitoramento` com detector automático de anomalias no DuckDB:
  - **Sem GPS:** registros sem coordenada válida em ciclos com cobertura de GPS.
  - **Coordenada Repetida:** 3+ baixas do mesmo operador na mesma coordenada exata no mesmo dia (indício de baixa em lote fora do local).
  - **Rajada Temporal:** 3+ OS finalizadas no mesmo minuto ou com duração zerada.
  - **Deslocamento Suspeito:** distância incompatível com o intervalo de tempo entre duas OS consecutivas.
  - **Sequência de Improdutivas:** 5+ `Não Concluído` consecutivas do mesmo operador.
- [x] Exibir tabela paginada de apontamentos com filtros por tipo de anomalia, busca por OS/equipe e link direto para abrir a coordenada no Google Maps.
- [x] Implementar **Monitoramento Híbrido** com semáforo de atenção (Verde / Amarelo / Vermelho) e atalho direto para a **Rota do Dia**:
  - *Modo Tempo Real* (quando carregada extração parcial do dia do TOA): ociosidade desde o último apontamento (`< 15 min`, `15m–1h`, `> 1h / sem registro`) com relógio de referência.
  - *Modo Ritmo do Ciclo* (para base de fechamento): alertas proativos para equipes em risco de não bater a meta no meio do ciclo (projeção baseada em dias trabalhados e média diária).

---

### Fase 7 — Arquitetura Multi-Contrato, Seletor Inicial & Motor de Dados FTE/Recadastro *(Concluída)*
**Objetivo:** Evoluir o sistema para suportar múltiplos contratos com isolamento físico de dados (preservando 100% do contrato de Corte & Religação sem risco de regressão), oferecer escolha de contrato logo no acesso, instituir a matriz de capacidades da base (para informar de forma amigável quando um campo não existir na base) e estruturar o banco DuckDB + carga Multi-CSV/Excel do contrato **FTE & Recadastro (Se Liga)**.

- [x] Criar catálogo central de perfis de contrato (`contratos.py` — *Contract Registry*) definindo por contrato: nome, ícone, descrição, banco DuckDB isolado (`producao_corte.duckdb` vs. `producao_fte_recadastro.duckdb`), configuração dedicada (`config.json` vs. `config_fte.json`) e **matriz de capacidades da base** (`tem_faturamento`, `tem_sla`, `tem_duracao`, `tem_veiculo`, `tem_ciclo_explicito`, `tem_gps`, `tem_conversao_vendas`), com mensagens amigáveis padronizadas sempre que uma métrica não constar na base carregada.
- [x] Adicionar **tela inicial de seleção de contrato** no `app.py` (cartões visuais para acessar **Corte & Religação** ou **FTE & Recadastro**, além de seletor rápido na barra lateral com limpeza automática de sessão/filtros ao trocar de contrato), mantendo o fluxo, banco e testes do Corte 100% intactos.
- [x] Criar schema DuckDB dedicado para FTE & Recadastro (`migrations/fte/001_schema_fte.sql`) com as tabelas `agentes_fte` (pré-populada com os 108 agentes, 23 equipes, 3 regionais e *aliases* oficiais do `PAINEL FTE - ATUALIZADO METRO.html`), `visitas_fte` (espelho local completo) e `arquivos_carga_fte`, além das views **100% LGPD-safe** (`vw_visitas_fte_enriquecida` e `vw_agentes_fte_fora_lista`) bloqueando CPF/CNPJ (`moradorCpfCnpj_Sl_rec`), nome/pais/nascimento/telefone/e-mail de moradores, endereços, hidrômetros, `LIGACAO`, coordenadas e observações livres.
- [x] Implementar o motor de ingestão e gestão de dados em `banco_fte.py`: leitura Multi-CSV (`;`, auto-detecção UTF-8/ISO-8859-1) e Excel (`.xlsx`/`.xls`), **coalescência automática** dos 3 blocos de formulário empilhados (`municipio`/`cmrClas_municipio`/`municipio_Sl_rec`, `bairro`, `sitImovel`, `tipoApontamento`), **classificação 100% idêntica ao HTML** (`VENDAS` para `SE LIGA - RECADASTRO`, `AUSENTE`, `RECUSA`, `FRAUDE`, `OUTROS` — preservando `tipo_apontamento` detalhado para análises), carga incremental idempotente com deduplicação por `NRVISITA` e CRUD de agentes/*aliases*.
- [x] Adaptar a visão `⚙️ Painel & Configurações` para o contrato FTE & Recadastro: upload de 1 ou vários CSVs/Excels (modo acumular ou substituir), botão de remover duplicados por `NRVISITA`, gerenciamento/importação/exportação JSON de agentes e *aliases*, meta editável por agente, exportação consolidada LGPD-safe e configuração de IA.
- [x] Criar bateria de testes automatizados (`tests/test_fase7_multicontrato_banco_fte.py`) validando isolamento entre contratos, regressão zero do Corte, fidelidade matemática 100% ao HTML na classificação, coalescência de campos, deduplicação por `NRVISITA` e blindagem LGPD.

---

### Fase 8 — Chatbot Analítico, Text-to-SQL Seguro & Gráficos para FTE & Recadastro *(Concluída)*
**Objetivo:** Levar toda a experiência analítica e visual da visão `💬 Chatbot Analítico` para o contrato FTE & Recadastro, garantindo cálculo determinístico no DuckDB, privacidade LGPD e respostas transparentes e amigáveis quando o usuário perguntar por informações que não existem na base (ex.: Faturamento R$ ou SLA).

- [x] Implementar ferramentas analíticas determinísticas em `banco_fte.py` para o chat: resumo da base/períodos, contagem de agentes/equipes/regionais, produção pelas 5 categorias oficiais (`Vendas`, `Ausente`, `Recusa`, `Fraude`, `Outros`) com **Taxa de Conversão %**, detalhamento por `tipo_apontamento`/`FASE` (`1°`/`3° Visita`)/`sitImovel`/`matricula`/`possuiHidrometro`/`sp_AlvoSupressao`, avaliação de metas por agente/equipe, ritmo diário/horário, comparativo entre datas/períodos e rankings por regional/equipe/agente/município.
- [x] Implementar **Text-to-SQL seguro (`consultar_sql_analitico_fte`)** em conexão DuckDB somente leitura (`read_only=True`), com validação pela AST nativa, `LIMIT` automático, *timeout* e lista branca estrita (`vw_visitas_fte_enriquecida`, `agentes_fte`, `vw_agentes_fte_fora_lista`), exibindo a consulta SQL auditável em bloco expansível no chat.
- [x] Implementar visualizações interativas do domínio FTE (`graficos_fte.py` reutilizando o motor Altair): panorama de metas por agente/equipe, distribuição das 5 categorias e conversão %, evolução por dia/hora, ranking de equipes/regionais, recortes por município/fase/apontamento detalhado e **gráficos dinâmicos sob demanda via SQL**.
- [x] Adaptar `agente.py` com roteamento por contrato: carregar ferramentas, atalhos executivos e *system prompt* específicos do FTE & Recadastro, instruindo o agente a **informar de forma clara e amigável sempre que uma informação solicitada (como Faturamento em R$, SLA, duração individual ou tipo de veículo) não constar na base deste contrato**, sugerindo os indicadores equivalentes disponíveis.
- [x] Criar bateria de testes automatizados (`tests/test_fase8_agente_graficos_fte.py`) cobrindo ferramentas determinísticas, bloqueios de segurança/LGPD no Text-to-SQL, gráficos prontos/dinâmicos e tratamento amigável de métricas ausentes na base.

---

### Fase 9 — Painel de Produção, Metas & Relatórios Mobile/A4 para FTE & Recadastro *(Concluída)*
**Objetivo:** Entregar a visão `📊 Produção & Metas` completa para o contrato FTE & Recadastro com fidelidade exata aos números e fluxos do `PAINEL FTE - ATUALIZADO METRO.html`, integrada ao DuckDB local e com avisos amigáveis para métricas ausentes na base.

- [x] Criar visão `📊 Produção & Metas` dedicada ao contrato FTE & Recadastro (`painel_producao_fte.py`) com filtros combinados em tempo real: **Período (Data Início / Data Fim)**, **Arquivo carregado**, **Regional** (`Sul`, `Norte`, `Metropolitana`), **Múltiplas Equipes**, **Classificação** (`Vendas`, `Ausente`, `Recusa`, `Fraude`, `Outros`), **Município**, **Busca de Agente** e opção **"Ocultar zerados"**.
- [x] Exibir os **6 cartões KPI executivos clicáveis** alinhados ao HTML (**Total**, **Vendas / Se Liga - Recadastro + Conversão %**, **Ausente**, **Recusa**, **Fraude** e **Outros**), com indicação discreta e amigável de que Faturamento (R$) e SLA não constam na base deste contrato.
- [x] Montar tabela hierárquica **Regional → Equipe → Agente** com ordenação por qualquer coluna (`Nome`, `Vendas`, `Ausente`, `Recusa`, `Fraude`, `Outros`, `Conv.%`, `Total`), barra visual de progresso contra a **meta editável por agente** (e meta proporcional automática por equipe) e municípios de atuação unificados por coalescência.
- [x] Implementar alerta proativo no topo para **Agentes Fora da Lista** (`vw_agentes_fte_fora_lista`) com ações diretas na interface (idêntico ao HTML): **Vincular como Alias** a um agente existente ou **Cadastrar Novo Agente** (Regional + Equipe), persistindo imediatamente no DuckDB e recalculando os números na hora.
- [x] Implementar exportação operacional completa (`relatorios_painel_fte.py`): botão **"Copiar Resumo WhatsApp"** (1 clique), **CSV de produção**, **PDF Mobile** (`120x215mm`, página única quando 1 equipe está selecionada) e **PDF A4 Paisagem**.
- [x] Criar bateria de testes automatizados (`tests/test_fase9_painel_producao_fte.py`) validando filtros, KPIs, hierarquia, cadastro/alias rápido e geração de resumos WhatsApp, CSV e PDFs.

---

### Fase 10 — Mapa de Atuação, Rota do Dia, Auditoria & Monitoramento Tempo Real para FTE & Recadastro *(LGPD-Safe — Concluída)*
**Objetivo:** Levar as visões `🗺️ Mapa & Rota do Dia` e `🛡️ Auditoria & Monitoramento` ao contrato FTE & Recadastro, aproveitando a cobertura de GPS e a precisão em segundos de `DATAHORAFIM` com total blindagem LGPD e validação de regressão completa em todos os contratos.

- [x] Integrar `🗺️ Mapa & Rota do Dia` para FTE & Recadastro (`mapa_rota_fte.py` reutilizando o componente Leaflet local e `geo.py`) com modos **Canvas/Clusters/Pinos**, camadas **Escuro / Google Ruas / Satélite** e paleta de cores idêntica ao HTML: **Verde** (`Vendas / Se Liga - Recadastro`), **Laranja** (`Ausente`), **Vermelho** (`Recusa`), **Roxo** (`Fraude`) e **Azul** (`Outros`).
- [x] Implementar **Rota Cronológica do Dia (`1 → N`)** ordenada pelo carimbo exato (`HH:MM:SS`) de `DATAHORAFIM` com cálculo de distância (Haversine) e **Seleção em Laço (*Lasso*)** exportando apenas campos operacionais LGPD-safe em **CSV** e **PDF Mobile com link clicável do Google Maps**.
- [x] Implementar o motor de **Auditoria de Campo (`auditoria_fte.py`)** no DuckDB local com os detectores compatíveis com a base: **Sem GPS**, **Coordenada Repetida** (`3+` baixas no mesmo ponto/dia), **Rajada Temporal** (`3+` apontamentos no mesmo minuto via `DATAHORAFIM`), **Deslocamento Suspeito** (distância Haversine incompatível com o intervalo em segundos) e **Sequência de Improdutivas** (`5+` `Ausente`/`Recusa` consecutivas) — informando de forma amigável que checagens baseadas em `duração` individual ou `SLA` não constam nesta base.
- [x] Implementar **Monitoramento em Tempo Real & Ritmo** na visão `🛡️ Auditoria & Monitoramento` para FTE & Recadastro: tabela dos agentes cadastrados com **relógio de referência configurável**, semáforo de ociosidade (**Verde `< 15 min`**, **Amarelo `15m–1h`**, **Vermelho `> 1h` / Sem registro**), filtros por Regional/Equipe/Status/Classificação, exportação Excel/área de transferência e ***drill-down* em 1 clique** para a **Rota do Dia no Mapa** e para a tabela paginada de apontamentos com Google Maps.
- [x] Criar bateria de testes automatizados (`tests/test_fase10_mapa_auditoria_fte.py`) e executar toda a suíte de regressão do projeto (`pytest`) garantindo 100% de aprovação conjunta em **Corte & Religação** e **FTE & Recadastro**.

---

### Fase 11 — Resumo Executivo, Sincronização & Escala de Arquitetura *(Concluída)*
**Objetivo:** Evoluir de ferramenta de operação local para plataforma multiusuário via navegador (PC e celular), mantendo sincronização automática e exportação executiva de fechamento.

- [x] Exportação de **Resumo Executivo de Fechamento** (`resumo_executivo.py`: relatório pronto em Markdown/PDF com KPIs, metas, faturamento/conversão, comparativo entre ciclos/datas e principais ofensores para ambos os contratos).
- [x] Sincronização automática com fontes externas (`sincronizacao.py`: Google Sheets, banco corporativo somente leitura e pasta monitorada com idempotência SHA-256 e CLI agendável).
- [x] **Alavancagem de Arquitetura (escala multiusuário):** camada de dados, sincronização e IA exposta via **API REST em FastAPI** (`api_server.py`) mantendo os bancos DuckDB + Gemini, acoplada a um **front-end Web unificado** (`web/` no padrão visual Dark/Light com abas `📊 Produção & Metas`, `💬 Chatbot IA`, `🛡️ Auditoria & Alertas` e `🔄 Sincronização & Base`) sem recarregamento de página.

---

### Fase 12 — Migração Completa para Front-end Web Fiel ao Streamlit + API Completa *(Opção de Melhoria Futura)*
**Objetivo:** Substituir futuramente a interface Streamlit (`app.py`) por um front-end React + TypeScript + Tailwind visualmente idêntico às 5 visões atuais (incluindo gráficos Altair via `vega-embed` e Mapa Leaflet nativo com Laço), rodando 100% sobre uma API REST FastAPI expandida para suportar dezenas de usuários simultâneos sem recarregamento de página.

- [ ] Plano detalhado em 4 etapas (API modular, esqueleto visual fiel, migração 1:1 das 5 visões e empacotamento unificado) com critérios de aceite objetivos documentados em [`PLANO_MIGRACAO_FRONTEND_API.md`](PLANO_MIGRACAO_FRONTEND_API.md).
