# Plano de Melhoria Futura — Migração Completa para API REST (FastAPI) + Front-end Web Fiel ao Streamlit

> **Status:** Proposta arquitetural documentada para execução futura (não altera a operação atual em Streamlit).  
> **Escopo:** Cobrir **100% das 5 visões e fluxos** atuais de `app.py` para ambos os contratos (**⚡ Corte & Religação** e **📋 FTE & Recadastro**) em uma interface Web moderna visualmente idêntica ao Streamlit, servida sobre uma API REST completa em FastAPI.

---

## 1. Contexto e Objetivo

Hoje, o sistema já possui um protótipo de API REST (`api_server.py`) com um front-end Web simples em HTML/CSS/JS puro (`web/`), cobrindo ~30% da experiência do usuário. O objetivo desta melhoria futura é alcançar **paridade funcional e visual 1:1 com o Streamlit atual (`app.py`)**, eliminando os recarregamentos de página do Streamlit para suportar **dezenas de coordenadores e gestores simultâneos via PC e celular** com resposta instantânea.

### O que é reaproveitado sem reescrever (~85% do projeto)
- **Motores analíticos DuckDB:** `banco.py`, `banco_fte.py`, `contratos.py`, `config.py`, `dados.py`.
- **Inteligência Artificial (Gemini):** `agente.py` (Function Calling determinístico e Text-to-SQL seguro).
- **Gráficos Altair → Vega-Lite JSON:** `graficos.py` e `graficos_fte.py` já geram objetos Altair que exportam diretamente para o padrão JSON Vega-Lite (`chart.to_dict()`), permitindo que `vega-embed` no navegador renderize os **mesmos gráficos pixel por pixel**.
- **Mapa Leaflet:** `componentes/mapa_leaflet/index.html` e `geo.py` já contêm toda a lógica de Canvas 30k+, Clusters, Pinos, Rota `1 → N` e Seleção em Laço.
- **Relatórios e Auditoria:** `relatorios_painel.py`, `relatorios_painel_fte.py`, `resumo_executivo.py`, `auditoria.py`, `auditoria_fte.py` e `sincronizacao.py`.

---

## 2. Mudanças Arquiteturais e Stack Alvo

| Camada | Como é hoje (Streamlit) | Como fica (Arquitetura Alvo) |
| :--- | :--- | :--- |
| **Back-end / API** | `app.py` chama Python direto + `api_server.py` parcial | `api/` modular em **FastAPI** com roteadores por domínio (`contratos`, `producao`, `mapa`, `auditoria`, `chat`, `config`, `sync`) |
| **Front-end Web** | Streamlit (`app.py`) + SPA simples em `web/` | **React + TypeScript + Vite** (`frontend/`) |
| **Design System** | Widgets nativos Streamlit + CSS injetado | **Tailwind CSS + shadcn/ui** replicando exatamente cores, bordas, espaçamentos, sidebar retrátil e tema Dark/Light |
| **Tabelas & Editores** | `st.dataframe` e `st.data_editor` | **TanStack Table** (ordenação por coluna, barras de progresso na célula, edição inline de preços/veículos/agentes) |
| **Gráficos** | `st.altair_chart` | **`vega-embed`** consumindo `chart.to_dict()` direto da API (inclui painéis triplos de metas e download PNG/SVG) |
| **Mapa & Laço** | `components.declare_component` em `iframe` | **Leaflet nativo** integrado ao componente React (sem `iframe`, com Canvas 30k+, Clusters, Rota `1 → N` e Laço SVG) |
| **Estado & Cache** | `st.session_state` + `@st.cache_data` | **TanStack Query (React Query)** para cache no navegador + loading granular por card/tabela (sem piscar a tela inteira) |
| **Escrita DuckDB** | 1 processo local | `uvicorn --workers 1` (threads concorrentes para leitura `read_only=True`) + lock global de escrita + **jobs em segundo plano (`job_id`)** para cargas pesadas |
| **Execução Final** | `streamlit run app.py` | Build `frontend/dist/` servido pelo próprio `uvicorn api_server:app` em **1 único processo/porta (`:8000`)** |

---

## 3. Estratégia de Migração (*Strangler Fig*)

A migração será feita em **4 etapas incrementais**, mantendo o **Streamlit 100% funcional e intocado** em paralelo até que o novo front-end atinja paridade completa e seja aprovado nos testes lado a lado.

---

## Etapa 1 — Expansão Modular da API REST (`api/`)

### Escopo Técnico
1. Refatorar `api_server.py` em pacote modular (`api/main.py` + `api/routers/` + `api/jobs.py`), mantendo compatibilidade de importação em `api_server:app`.
2. **Router `chat`:**
   - Atualizar `POST /api/v1/{contrato_id}/chat` para serializar cada gráfico via `construir_grafico_altair` / `construir_paineis_metas` (Corte) e `construir_grafico_altair_fte` / `construir_paineis_metas_fte` (FTE) usando `.to_dict()` (Vega-Lite JSON v5) junto aos dados da tabela de apoio.
   - Expor campos de auditoria SQL e `ferramentas_usadas` quando `MODO_DEV=true`.
   - Opcionalmente oferecer streaming via SSE (*Server-Sent Events*) para progresso de chamadas de ferramentas no chat.
3. **Router `producao`:**
   - Expandir `GET /api/v1/{contrato_id}/painel` para aceitar **todos** os filtros do Streamlit:
     - *Corte:* `ciclo`, `regionais[]`, `veiculos[]`, `equipes[]`, `cidades[]`, `tipos_atividade[]`, `ocultar_zerados`.
     - *FTE:* `data_inicio`, `data_fim`, `arquivos[]`, `regionais[]`, `equipes[]`, `classificacoes[]`, `municipios[]`, `busca_agente`, `meta_por_agente`, `ocultar_zerados`.
   - Expor `POST /api/v1/corte_religacao/equipes/cadastro-rapido` (`cadastrar_equipe_banco`).
   - Expor `POST /api/v1/fte_recadastro/agentes/vincular-alias` e `POST /api/v1/fte_recadastro/agentes/cadastro-rapido`.
   - Expor exportações operacionais completas:
     - `POST /api/v1/{contrato_id}/producao/whatsapp` (texto estruturado).
     - `POST /api/v1/{contrato_id}/producao/exportar` (`formato=csv|pdf_mobile|pdf_a4`) usando `relatorios_painel.py` e `relatorios_painel_fte.py`.
4. **Router `mapa`:**
   - `GET /api/v1/{contrato_id}/mapa/opcoes` (`obter_opcoes_filtros_mapa_banco` / `obter_opcoes_filtros_mapa_fte`).
   - `POST /api/v1/{contrato_id}/mapa/pontos` (`consultar_pontos_mapa_banco` / `consultar_pontos_mapa_fte` — retorna pontos com coordenadas normalizadas, contagem por categoria, cobertura GPS e `rota_dia` quando houver 1 equipe/agente em 1 dia).
   - `POST /api/v1/{contrato_id}/mapa/laco/exportar` (`formato=csv|pdf_mobile`, recebendo polígono ou pontos filtrados via `filtrar_pontos_no_poligono` + `gerar_csv_selecao_laco*` / `gerar_pdf_mobile_laco*`).
5. **Router `auditoria`:**
   - Expandir `GET /api/v1/{contrato_id}/auditoria` com todos os parâmetros configuráveis (`ParametrosAuditoria` / `ParametrosAuditoriaFTE`), filtros combinados e `ranking_equipes` / `ranking_agentes`.
   - `GET /api/v1/{contrato_id}/auditoria/opcoes` e `GET /api/v1/{contrato_id}/auditoria/exportar-csv`.
   - `GET /api/v1/{contrato_id}/monitoramento/ritmo` (`consultar_monitoramento_ritmo_ciclo_banco` / `consultar_monitoramento_ritmo_fte`).
   - `GET /api/v1/{contrato_id}/monitoramento/tempo-real` (`consultar_monitoramento_tempo_real_banco` / `consultar_monitoramento_tempo_real_fte` com `relogio_referencia` e limites configuráveis).
   - `POST /api/v1/corte_religacao/monitoramento/extracao-parcial` (upload `multipart` de extração parcial TOA via `carregar_extracao_parcial_toa` + `analisar_monitoramento_tempo_real_registros`).
   - `GET /api/v1/fte_recadastro/apontamentos` + exportação CSV, Excel (`.xlsx`) e texto clipboard do monitoramento FTE.
6. **Router `config` (Administração, Cargas & Exportação Consolidada):**
   - Gerenciador de jobs assíncronos (`GET /api/v1/jobs/{job_id}`) para cargas pesadas sem timeout HTTP.
   - *Corte:* uploads `multipart` para adicionar novo ciclo, atualizar equipes (`Códigos TOA`), reconstruir base completa; GET/PUT de metas (`config.json`), preços (`servicos_valores`) e veículos (`equipes`); download consolidado LGPD (`csv`/`xlsx`).
   - *FTE:* upload `multipart` Multi-CSV/Excel (`acumular`/`substituir`), remover duplicados, limpar visitas, remover arquivo específico; CRUD completo de agentes e aliases + importar/exportar JSON; edição de meta por agente; download consolidado LGPD (`csv`/`xlsx`).

### Critérios de Aceite — Etapa 1
- [ ] Todos os novos roteadores documentados automaticamente no Swagger UI (`/docs`) com schemas Pydantic tipados.
- [ ] Endpoints de chat retornam `vega_spec` válido (compatível com Vega-Lite v5) para gráficos únicos e painéis triplos de metas em ambos os contratos.
- [ ] Cargas de planilhas via `multipart/form-data` executam com lock de escrita no DuckDB sem erro de concorrência em requisições simultâneas de leitura.
- [ ] Nenhum endpoint retorna colunas restritas pela LGPD (`nome_morador`, `endereco`, `morador_cpf_cnpj_sl_rec`, etc.) em respostas JSON, CSV ou PDF.
- [ ] Bateria de testes automatizados (`pytest`) cobrindo todos os novos endpoints para Corte & Religação e FTE & Recadastro passa 100%, mantendo todos os testes existentes verdes.

---

## Etapa 2 — Esqueleto Visual Fiel ao Streamlit (`frontend/`)

### Escopo Técnico
1. Inicializar projeto `frontend/` com **React + TypeScript + Vite + Tailwind CSS + shadcn/ui**.
2. Configurar proxy de desenvolvimento (`vite.config.ts`) apontando `/api` para `http://127.0.0.1:8000`.
3. Criar a biblioteca de componentes visuais espelhando exatamente os widgets do Streamlit:
   - `MultiSelect` com busca interna, chips selecionados e botão limpar.
   - `Expander` (acordeão com borda, cabeçalho em negrito e estado expandido/recolhido).
   - `KpiButtonCard` (botão estilizado exatamente como os cartões clicáveis da Fase 4/9 com faixa lateral colorida de `5px`, título, valor grande e subtítulo).
   - `ProgressCell` (barra visual verde/âmbar/vermelho + percentual exato).
   - `DataTable` baseada em **TanStack Table** (ordenação por coluna, busca, paginação e modo edição inline para preços/veículos/agentes).
4. Implementar a **Tela Inicial de Seleção de Contrato** (`⚡ Corte & Religação` e `📋 FTE & Recadastro`) com cartões, descrição, badge de status vivo da base e botão primário `Acessar ...`.
5. Implementar a **Sidebar Retrátil** fixa à esquerda com:
   - Título/ícone do contrato ativo, seletor rápido de contrato, botão `🏠 Trocar contrato (Início)` (limpando filtros e estado de chat ao trocar).
   - Navegação por rádio visual entre as 5 visões (`💬 Chatbot Analítico`, `📊 Produção & Metas`, `🗺️ Mapa & Rota do Dia`, `🛡️ Auditoria & Monitoramento`, `⚙️ Painel & Configurações`).
   - Indicador resumido de base ativa, botão `🗑️ Nova conversa` quando aplicável, alternador de tema **Dark / Light** e badge `🛠️ Modo Dev ativo` quando habilitado.

### Critérios de Aceite — Etapa 2
- [ ] `npm run build` compila em TypeScript (`tsc --noEmit`) sem erros ou warnings de tipagem.
- [ ] Tela inicial e sidebar reproduzem fielmente a hierarquia visual, cores e textos do `app.py` (verificado lado a lado em desktop `1366×768+` e mobile `390×844`).
- [ ] Trocar de contrato na sidebar limpa os filtros da visão anterior, zera a conversa do chat e atualiza os indicadores sem recarregar a página.
- [ ] Alternância de tema Dark / Light persiste em `localStorage` e aplica contraste adequado em todos os componentes base.

---

## Etapa 3 — Migração Visão por Visão (Paridade 1:1 Corte & FTE)

### Sub-etapa 3.1 — Visão `📊 Produção & Metas`
- **Escopo:**
  - Alerta proativo no topo + formulário expansível de cadastro rápido para **Equipes Fora da Lista** (Corte) e **Vincular Alias / Cadastrar Agente** (FTE), atualizando os números na hora.
  - Barra de filtros combinados completos (todos os filtros do Corte e do FTE) + controles de visualização (`Regional → Equipe` vs `Lista Única`), ordenação (`Maior → Menor` / `Menor → Maior`), `Ocultar zerados` e meta individual editável no FTE.
  - Grade `3×2` com os 6 cartões KPI clicáveis (ao clicar, destaca o cartão e ordena a tabela por aquele indicador).
  - Tabela hierárquica expansível por regional (e por equipe no FTE) com barra de meta + lista única.
  - Barra de exportação: botão **Copiar Resumo WhatsApp** em 1 clique (com feedback visual `✅ Copiado!`), preview expansível em Markdown, **CSV** (FTE), **PDF Mobile (`120×215mm`, 1 página quando equipe única)**, **PDF A4 Paisagem** e **Resumo Executivo de Fechamento (`.md` e `.pdf`)**.
- **Critérios de Aceite (3.1):**
  - [ ] Números dos 6 KPIs e da tabela conferem 100% com o Streamlit para os mesmos filtros em ambos os contratos.
  - [ ] Cadastrar uma equipe/agente fora da lista recalcula imediatamente os KPIs e remove o item do alerta sem recarregar a página.
  - [ ] Botão WhatsApp copia o texto formatado idêntico ao gerado por `relatorios_painel*.py`, e todos os PDFs/CSVs baixam com nome e conteúdo válidos.

### Sub-etapa 3.2 — Visão `💬 Chatbot Analítico`
- **Escopo:**
  - Mensagem de estado vazio guiando para `Painel & Configurações` quando a base estiver vazia.
  - Grade inicial de atalhos rápidos (**Atalhos Executivos** e **Visualizações & Indicadores Operacionais**), recolhida em `Expander` após a 1ª mensagem.
  - Histórico da conversa com renderização completa de Markdown + tabelas GFM (`react-markdown` + `remark-gfm`).
  - Renderização fiel de gráficos Altair via **`vega-embed`** (incluindo o layout especial de 3 painéis para `metas_equipes` / `metas_agentes`), com subtítulo e `Expander` contendo a tabela completa do gráfico.
  - Bloco expansível `🔍 Ver consulta SQL executada` e `Auditoria dos cálculos` quando `MODO_DEV=true`.
- **Critérios de Aceite (3.2):**
  - [ ] Gráficos prontos e gráficos dinâmicos SQL renderizam no chat com tooltips, cores e download PNG/SVG idênticos ao Streamlit.
  - [ ] Conversa multi-turno preserva `interaction_id` e respeita a matriz de capacidades (respostas amigáveis quando métrica não existe no contrato ativo).
  - [ ] Modo Dev oculta blocos de SQL/JSON quando `MODO_DEV=false` e os exibe quando `MODO_DEV=true`.

### Sub-etapa 3.3 — Visão `🗺️ Mapa & Rota do Dia`
- **Escopo:**
  - Filtros completos do mapa (Ciclo/Data/Período, Regional, Veículo/Equipe/Agente, Cidade/Município, Bairro, Tipo de Atividade, Categorias por cor, `Destacar fora do SLA` / `Apenas Sergipe`).
  - Cartões de resumo GPS (pontos válidos, cobertura %, sem GPS, descartados fora de Sergipe).
  - Componente **Leaflet nativo** em React preservando todas as funcionalidades de `componentes/mapa_leaflet/index.html`: modos **Canvas/Rápido (30k+)**, **Clusters** e **Pinos**; camadas **Escuro**, **Google Ruas** e **Satélite**; barra flutuante e legenda de cores por contrato.
  - **Rota Cronológica do Dia (`1 → N`)** automática ao filtrar 1 equipe/agente e 1 dia, com linha tracejada, marcadores numerados, distância Haversine total e tabela passo a passo.
  - **Seleção em Laço (*Lasso*)** em overlay SVG à mão livre com contagem de pontos capturados e download direto de **CSV** e **PDF Mobile com link clicável do Google Maps**.
  - Suporte ao estado de *drill-down* vindo de `Auditoria & Monitoramento` (abre já filtrado na equipe/agente e dia selecionados com banner de retorno).
- **Critérios de Aceite (3.3):**
  - [ ] Mapa em Modo Rápido (Canvas) renderiza suavemente bases grandes sem travar o navegador e mantém troca instantânea para Clusters e Pinos.
  - [ ] Rota `1 → N` exibe exatamente a mesma ordem cronológica e distância total (km) calculada por `geo.py` no Corte e no FTE.
  - [ ] Desenhar um laço captura apenas os pontos internos ao polígono e gera CSV e PDF Mobile válidos sem dados pessoais LGPD.

### Sub-etapa 3.4 — Visão `🛡️ Auditoria & Monitoramento`
- **Escopo:**
  - Navegação interna entre **Auditoria de Anomalias**, **Monitoramento Híbrido** e **Apontamentos Paginados** (FTE), com avisos amigáveis de capacidades ausentes no FTE.
  - Controles de parâmetros dos **5 detectores** (`Sem GPS`, `Coordenada Repetida`, `Rajada Temporal`, `Deslocamento Suspeito`, `Sequência de Improdutivas`), KPIs clicáveis por anomalia, ranking de equipes/agentes, tabela paginada com busca e link direto para **Google Maps**, CSV e botão de *drill-down* **🗺️ Ver Rota no Mapa**.
  - **Monitoramento Híbrido:**
    - *Modo Ritmo* (Corte e FTE): semáforo Verde/Amarelo/Vermelho, projeção de fechamento e filtros.
    - *Modo Tempo Real* (Corte com extração parcial TOA ou DuckDB; FTE via `DATAHORAFIM` em segundos): relógio de referência configurável, semáforo de ociosidade (`< 15 min`, `15m–1h`, `> 1h`), exportação CSV/Excel/Clipboard e botão de *drill-down* para a Rota do Dia.
- **Critérios de Aceite (3.4):**
  - [ ] Alterar parâmetros (ex.: velocidade km/h ou mínimo de rajada) recalcula os detectores na API e atualiza KPIs, ranking e tabela paginada.
  - [ ] Clicar em **Ver Rota no Mapa** navega para `🗺️ Mapa & Rota do Dia` já filtrado na equipe/agente e data corretos.
  - [ ] Exportações CSV, Excel (`.xlsx`) e cópia para área de transferência funcionam e contêm zero sentinelas LGPD.

### Sub-etapa 3.5 — Visão `⚙️ Painel & Configurações`
- **Escopo:**
  - Métricas executivas no topo da tela (5 cards para Corte / 5 cards para FTE).
  - Abas completas para **Corte & Religação**: `🗄️ Base & Importação` (upload novo ciclo, atualizar equipes TOA, recarregar base completa com barra de progresso via job, tabela de ciclos, pendências e status), `⬇️ Exportação` (CSV/XLSX com opção de anonimização LGPD), `🎯 Metas & Regras`, `💰 Preços & Veículos` (editores tabulares interativos com filtro e salvamento em lote), `🔄 Sincronização & API` e `🤖 Inteligência Artificial` (quando `MODO_DEV=true`).
  - Abas completas para **FTE & Recadastro**: `🗄️ Base & Importação` (Multi-CSV/Excel acumular ou substituir, remover duplicados, limpar visitas, listar/remover arquivos, 5 classificações e fora da lista), `👥 Agentes & Equipes` (CRUD completo, aliases, restaurar padrão, importar/exportar JSON), `🎯 Metas & Regras`, `⬇️ Exportação` (CSV/XLSX LGPD-safe), `🔄 Sincronização & API` e `🤖 Inteligência Artificial` (quando `MODO_DEV=true`).
- **Critérios de Aceite (3.5):**
  - [ ] Upload de planilhas grandes atualiza o progresso via `job_id`, invalida o cache do React Query ao concluir e reflete imediatamente nas demais abas.
  - [ ] Edições na tabela de preços, veículos ou agentes/aliases persistem no DuckDB e refletem na mesma hora em Produção, Mapa e Chat.

---

## Etapa 4 — Empacotamento Unificado, Testes E2E e Transição

### Escopo Técnico
1. Configurar o build de produção do Vite (`frontend/dist/`) e atualizar `api_server.py` para servir `frontend/dist/index.html` e os assets estáticos na raiz (`/`), mantendo fallback para `/docs`.
2. Atualizar `README.md` com instruções de desenvolvimento (`uvicorn` + `npm run dev`) e execução em produção (`npm run build` + `uvicorn api_server:app --host 0.0.0.0 --port 8000 --workers 1`).
3. Criar suíte de verificação automatizada ponta a ponta (ex.: Playwright ou smoke tests HTTP + build TypeScript) validando os fluxos críticos no navegador em desktop e viewport mobile.
4. Executar validação comparativa lado a lado entre Streamlit (`app.py`) e novo Web App (`frontend/` + `api/`) sobre a mesma base de produção local.

### Critérios de Aceite — Etapa 4
- [ ] Subir apenas `.\.venv\Scripts\uvicorn.exe api_server:app --host 0.0.0.0 --port 8000 --workers 1` entrega Front-end + API funcionando sem precisar rodar Vite em paralelo.
- [ ] Testes E2E (navegação entre contratos, filtros de Produção, envio de mensagem no Chat com gráfico Vega-Lite, abertura do Mapa/Rota, Auditoria e exportação de PDF) passam 100% no navegador.
- [ ] Comparação lado a lado com o Streamlit confirma **divergência zero** em totais de OS, visitas, faturamento (R$), conversão (%), metas, anomalias e rotas cronológicas.
- [ ] Suíte completa do back-end (`pytest -q`) passa 100% sem regressões e sem vazamento de dados pessoais (LGPD).

---

## 4. Critérios Globais de Aceite do Projeto Migrado

1. **Fidelidade Matemática:** Todos os números exibidos no React devem ser exatamente iguais aos calculados pelo Streamlit (tolerância zero para divergência de arredondamento ou filtro).
2. **Privacidade LGPD por Arquitetura:** Nenhuma rota da API ou estado do front-end recebe colunas pessoais de moradores (`nome_morador`, `endereco`, `morador_cpf_cnpj_sl_rec`, `telefone_celular_sl_rec`, `email_sl_rec`, `ligacao`, `hidrometro`, `parecer`, `historico_movimentacao`).
3. **Concorrência & Performance:** Múltiplos usuários simultâneos filtrando dashboards, mapas e auditoria respondem sem travamento global de sessão e sem corrupção/lock de escrita no DuckDB.
4. **Experiência Mobile & Desktop:** Todas as 5 visões utilizáveis tanto em telas largas (`1366px+`) quanto em celulares (`375px–430px`) sem quebra de layout.
5. **Segurança na Transição:** O Streamlit (`app.py`) permanece 100% preservado até a aprovação final da Etapa 4.
