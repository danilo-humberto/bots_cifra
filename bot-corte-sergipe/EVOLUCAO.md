# Evolução do Sistema — Bot Corte Sergipe

Documento executivo e técnico que resume **o que o sistema já faz hoje** e o **plano de evolução** para ampliar a cobertura de perguntas de diretoria e gestão operacional.

---

## 1. Estado Atual (Resumo Executivo)

O **Bot Corte Sergipe** opera como um assistente analítico local para o contrato de corte e religação, combinando:

- **Banco analítico local (DuckDB)** em modelo relacional de 3 tabelas (`fechamento`, `equipes`, `servicos_valores`), garantindo consultas instantâneas sem precisar reler planilhas pesadas.
- **Inteligência Artificial com cálculo determinístico:** o Google Gemini interpreta a pergunta em português e aciona ferramentas Python/SQL locais — a IA nunca faz contas "de cabeça".
- **Privacidade por arquitetura (LGPD):** as 9 colunas com dados pessoais de moradores ficam restritas à base local e nunca trafegam para a API da IA (a IA só enxerga a view analítica `vw_fechamento_enriquecido`).
- **Interface limpa em 2 visões (Streamlit):** `Chatbot Analítico` (foco total em conversa e gráficos) e `Painel & Configurações` (cargas, exportação, metas, preços, veículos e IA).

---

## 2. O Que o Sistema Já Faz Hoje

### Consultas no Chat (10 ferramentas determinísticas + Text-to-SQL seguro)
- **Visão geral e ciclos:** lista ciclos em ordem cronológica e entende datas naturais (*"outubro de 2026"*, *"último ciclo"*, *"ciclo anterior"*).
- **Operadores e equipes:** conta equipes no total ou por ciclo, já trazendo o nome real do colaborador e o tipo de veículo (`Moto` ou `Carro`) da aba `Códigos TOA`.
- **Produção de OS e status:** contabiliza OS concluídas (com transparência entre OS única e linhas concluídas) e a distribuição entre `Concluído` e `Não Concluído`.
- **Avaliação de metas e ritmo diário:** identifica quem bateu e quem não bateu a meta (Moto padrão `500` / Carro padrão `60`, editáveis pela interface), trazendo percentual atingido, saldo faltante, **dias trabalhados**, **média diária de OS**, **projeção de ciclo cheio** e sinalização automática de ciclo parcial (diferenciando baixa produtividade de férias/afastamentos/admissões recentes via `avaliar_metas` e `consultar_ritmo_diario_equipes`).
- **Tempos padronizados, SLA e dia da semana (`consultar_tempos_e_sla`):** calcula duração média/mediana (`duracao_minutos`), deslocamento médio/mediano (`deslocamento_minutos`), taxa de cumprimento de SLA (`dentro_do_sla`, com transparência de cobertura e precisão `timestamp` vs. `data`), comparativo Moto vs. Carro e produtividade/SLA por dia da semana (`dia_semana`).
- **Faturamento (R$):** calcula faturamento total geral ou por ciclo (alinhado centavo a centavo com a planilha de fechamento), separando serviços concluídos e improdutivas (`Não Concluído`), além de rankings de top serviços e top equipes.
- **Auditoria de cadastro:** aponta códigos de equipe presentes no fechamento sem cadastro em `Códigos TOA` e serviços concluídos sem preço unitário.
- **Consultas cruzadas sob demanda (`consultar_sql_analitico`):** executa DuckDB SQL somente leitura (`read_only=True`, sem acesso externo) sobre a lista branca LGPD-safe (`vw_fechamento_enriquecido`, `equipes`, `servicos_valores` e `vw_pendencias_cadastro`), com validação pela AST nativa do DuckDB, `LIMIT` automático, *timeout* real e exibição da consulta SQL em bloco expansível no chat.
- **Consistência de veículos no DuckDB:** edições manuais de `Moto`/`Carro` feitas na interface atualizam diretamente a tabela `equipes` do DuckDB, garantindo consistência imediata entre chat, consultas SQL analíticas e exportação consolidada.

### Visualizações Interativas (8 gráficos prontos)
- Panorama de metas de 100% das equipes (proporção, faixas de atingimento e curva ranqueada).
- Evolução de OS concluídas por ciclo e evolução de faturamento (R$) por ciclo.
- Top serviços por faturamento e ranking de equipes por produção.
- Distribuição por status, motivos de não execução e produção por dimensão (`cidade`, `bairro`, `tipo_atividade`, `origem`).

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

### Fase 3 — Gráficos Dinâmicos e Inteligência Comparativa *(Prioridade Média)*
**Objetivo:** Dar poder visual às perguntas livres e automatizar leituras comparativas de gestão.

- [ ] Adicionar geração de **gráfico dinâmico** (barras, linhas ou dispersão) a partir do retorno de consultas analíticas livres no chat.
- [ ] Criar análise comparativa direta entre dois ciclos (quem mais subiu, quem mais caiu em produção e faturamento, variação de improdutividade).
- [ ] Incluir atalhos de perguntas executivas na tela inicial do chat (ex.: *"Resumo executivo do último ciclo"*, *"Top 10 quedas de produção"*, *"Faturamento CAPEX vs OPEX"*).

---

### Fase 4 — Governança, Alertas e Novos Canais *(Evolução Futura)*
**Objetivo:** Evoluir de ferramenta de consulta local para plataforma de acompanhamento contínuo da operação.

- [ ] Exportação de **Resumo Executivo de Fechamento** (relatório pronto em Markdown/PDF com KPIs, metas, faturamento e principais ofensores do ciclo).
- [ ] Alertas proativos no painel para equipes em risco de não bater a meta no meio do ciclo (projeção baseada em ritmo diário) e pendências de cadastro.
- [ ] Controle de acesso por perfil (Gestor / Diretoria / Operacional) caso o sistema passe a ser hospedado em servidor interno.
- [ ] Integração futura com novos canais de atendimento (ex.: bot no Telegram/WhatsApp) e sincronização automática com fontes externas (Google Sheets / banco corporativo).
