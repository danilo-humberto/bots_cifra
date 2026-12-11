# AGENTS.md — Bot de Movimentação de Ativos de TI (Telegram + Google Sheets)

Este documento concentra o contexto de negócio, os requisitos validados, a arquitetura técnica e as diretrizes obrigatórias para o desenvolvimento do MVP do sistema de controle e movimentação de aparelhos do time de TI.

---

## 1. Contexto e Objetivo do MVP

O time de TI controla o estoque e as movimentações de aparelhos corporativos (ex.: celulares como *Motorola Moto G56*, com tombamento no padrão `CMG56 - 0001`) distribuídos em **7 planilhas do Google Sheets**. Atualmente, o processo é 100% manual e exige o uso de notebook, o que gera esquecimentos e desorganização quando a equipe está em missões fora do escritório.

**Objetivo:** Criar um **MVP 100% gratuito (R$ 0,00)** operado via **Bot no Telegram** que permita aos técnicos em campo:
1. Enviar a **foto do tombamento** do aparelho **ou** um **áudio/texto com o IMEI/Série**.
2. Identificar automaticamente onde e com quem o aparelho está.
3. Executar os fluxos de movimentação com confirmação guiada por botões, atualizando todas as planilhas envolvidas e agendando lembretes quando necessário.

---

## 2. Premissas e Restrições do Ambiente

- **Usuários iniciais:** 3 técnicos de TI.
- **Ambiente Google:** Contas Google comuns (não utilizam Google Workspace), com permissão total para compartilhar planilhas e executar scripts.
- **Custo alvo do MVP:** R$ 0,00 (apenas camadas gratuitas estáveis).
- **Segurança de acesso:** Whitelist obrigatória validando o `user.id` numérico do Telegram dos técnicos autorizados.

---

## 3. Arquitetura Técnica Definida

| Camada | Tecnologia | Papel no Sistema |
| :--- | :--- | :--- |
| **Interface em Campo** | **Telegram Bot API** | Captura de foto, áudio, texto, menus com botões inline e recebimento de lembretes. |
| **Visão (OCR) e Áudio (STT)** | **Gemini Flash** (Google AI Studio — Free Tier) | Extrair Tombamento da foto da etiqueta ou transcrever IMEI/texto de áudios em JSON estruturado. |
| **Backend / Orquestração** | **Google Apps Script** (Web App `doPost`) | Webhook do Telegram, máquina de estados da conversa, leitura/escrita direta nas 7 planilhas (`SpreadsheetApp.openById`) e disparador de lembretes via **Time-driven Triggers**. |
| **Banco de Dados** | **Google Sheets** (7 planilhas existentes + aba de controle do bot) | Armazenamento oficial de estoque, movimentações, desligados, regionais e fila de lembretes/estado. |

### Decisão Arquitetural: Integração Direta vs. MCP
Optou-se por **integração direta com o Google Sheets (via Google Apps Script)** em vez de MCP para as operações nas planilhas porque:
- Uma única movimentação altera múltiplas planilhas separadas com regras determinísticas.
- Código direto reduz latência em campo, economiza cota gratuita da IA e evita inconsistências parciais ou escrita em colunas erradas por alucinação.
- A IA atua apenas na camada perceptual (entender foto e áudio); toda a regra de negócio e persistência é determinística.

---

## 4. Topologia das Planilhas (7 Arquivos)

1. **`DASH`** *(Somente leitura)*
   - Visão consolidada dos funcionários e aparelhos sob sua posse (alimentada pelas planilhas regionais).
   - O bot **nunca escreve** no `DASH`; usa apenas para consulta rápida de aparelho, funcionário e localidade.
2. **`BASE_REAL`** *(Leitura e escrita)*
   - Abas principais utilizadas no MVP:
     - `Estoque`
     - `Movimentações`
     - `Desligados`
   - *(Opcional: criar aba técnica oculta/auxiliar para `Lembretes` e/ou `Sessoes_Bot`, ou manter em uma planilha auxiliar exclusiva do bot para não poluir a `BASE_REAL`).*
3. **Planilhas por Localidade** *(5 arquivos separados — Leitura e escrita)*:
   - `Pernambuco`
   - `Alagoas`
   - `Piauí`
   - `Sergipe`
   - `Administrativo`

---

## 5. Dicionário de Campos e Listas Fechadas

### Planilhas Regionais (Localidades)
Colunas envolvidas nas operações:
- Dados cadastrais: `Contrato`, `Função`, `Região`, `Gerência`, `Nome`, `CPF`, `Telefone`
- Dados do aparelho: `Equipamento`, `Modelo`, `IMEI`, `IMEI 2`, `Tombamento`

### `BASE_REAL` -> Aba `Movimentações`
- `Modelo`
- `IMEI`
- `IMEI 2`
- `Tombo/Registro`
- `Motivo` *(texto aberto)*
- `Funcionário`
- `Gerência`
- `Onde está o equipamento` *(texto aberto — na Troca de Dono, preencher com o valor da coluna `Gerência`)*
- `Data`

### `BASE_REAL` -> Aba `Estoque`
- `Local` *(lista fechada: `Guabiraba`, `Sergipe`)*
- `Status` *(lista fechada: `Aguardando Manutenção`, `Em Manutenção`, `Emergencial`, `Inutilizavel`, `Novo`, `Sucata`, `Utilizavel`)*
- `Equipamento`
- `Modelo`
- `Imei/Serie`
- `Imei 2`
- `Tombamento`
- `Situação` *(texto aberto)*

### `BASE_REAL` -> Aba `Desligados`
- Recebe a cópia da linha inteira vinda do `DASH`.

---

## 6. Regras de Negócio Detalhadas

### Passo 0 — Identificação do Aparelho (Entrada Multimodal)
1. O técnico envia foto do tombamento, áudio com IMEI/tombamento ou texto direto.
2. Se for mídia (foto/áudio), o Gemini Flash extrai o identificador limpo.
3. O bot pesquisa automaticamente no `DASH` e em `BASE_REAL > Estoque`:
   - Encontrado no **`DASH`**: exibe aparelho + funcionário atual + localidade e oferece botões `[Desligamento]` e `[Troca de Dono]`.
   - Encontrado em **`Estoque`**: exibe aparelho + local do estoque e oferece `[Entregar para Funcionário]`.

---

### Fluxo 1 — Desligamento
1. Busca e confirma o aparelho/funcionário no `DASH`.
2. Pergunta ao técnico o destino do aparelho: **Fica na Gerência** ou **Volta para Estoque TI**.
   - Se **Fica na Gerência**: pergunta estado (`Normal` ou `Quebrado`) e `Motivo`.
   - Se **Volta para Estoque TI**: pergunta `Local` (`Guabiraba` ou `Sergipe`), `Status` (botões com as 7 opções), `Situação` (texto/áudio) e `Motivo`.
3. Exibe **Resumo de Confirmação** com botões `[Confirmar]` / `[Cancelar]`.
4. **Ações nas planilhas após confirmação:**
   - Copia a linha inteira do `DASH` e cola em `BASE_REAL > Desligados`.
   - Insere registro em `BASE_REAL > Movimentações`.
   - **Se fica na gerência:** abre a planilha da localidade correspondente, localiza a linha e altera **apenas** a coluna `NOME` para `"aparelho na gerência"` (ou `"aparelho quebrado na gerência"`, se quebrado). Todas as demais colunas permanecem intactas.
   - **Se volta para estoque TI:** insere nova linha em `BASE_REAL > Estoque` com os campos coletados **e apaga a linha inteira** na planilha da localidade correspondente.

---

### Fluxo 2 — Troca de Dono
1. Identifica no `DASH` o aparelho e o **Dono Atual** (incluindo sua localidade).
2. Solicita o nome (ou parte do nome, via texto ou áudio) do **Destinatário**.
3. Busca no `DASH` e exibe botões de desambiguação (`Nome - Gerência - Localidade`) para o técnico selecionar o funcionário exato.
4. Verifica na planilha da localidade do **Destinatário** se ele já possui um aparelho atrelado:
   - **Se já possuir aparelho:** informa ao TI e exibe opções:
     - `[Verificar mais tarde]` -> Pergunta data/horário desejado, agenda o lembrete automático no Telegram (com botão **`▶️ Retomar Troca de Dono`** para continuar de onde parou quando disparar) e encerra o fluxo **sem alterar as planilhas**.
     - `[Continuar mesmo assim]` -> Prossegue para o passo 5.
5. Solicita separadamente o **`Motivo da saída/devolução`** (Dono Atual) e o **`Motivo da entrega`** (Destinatário), e exibe **Resumo de Confirmação**.
6. **Ações nas planilhas após confirmação:**
   - **Planilha da localidade do Destinatário:**
     - Se **já tinha aparelho**: cria uma nova linha imediatamente abaixo da linha dele copiando `Contrato`, `Função`, `Região`, `Gerência`, `Nome`, `CPF`, `Telefone` e preenchendo `Equipamento`, `Modelo`, `IMEI`, `IMEI 2`, `Tombamento` do aparelho transferido.
     - Se **não tinha aparelho**: preenche `Equipamento`, `Modelo`, `IMEI`, `IMEI 2`, `Tombamento` diretamente na linha existente dele.
   - **Planilha da localidade do Dono Atual:** apaga **apenas** os campos do aparelho (`Equipamento`, `Modelo`, `IMEI`, `IMEI 2`, `Tombamento`), mantendo os dados do funcionário.
   - **`BASE_REAL > Movimentações`:** registra **2 linhas** na ordem:
     1. Saída/devolução referente ao **Dono Atual** (com o `Motivo da saída/devolução`).
     2. Entrega referente ao **Destinatário** (com o `Motivo da entrega`).
     *(Em ambas, `Onde está o equipamento` recebe o valor da coluna `Gerência`).*

---

### Fluxo 3 — Entrega de Estoque para Funcionário
1. Localiza o aparelho em `BASE_REAL > Estoque`.
2. Solicita o nome do **Destinatário**, busca no `DASH` (para desambiguação por botões e descoberta da localidade).
3. Solicita o `Motivo` e verifica na planilha da localidade se o funcionário já possui aparelho atrelado.
4. Exibe **Resumo de Confirmação** (alertando caso já exista aparelho e informando que haverá lembrete de verificação).
5. **Ações nas planilhas após confirmação:**
   - Insere registro em `BASE_REAL > Movimentações`.
   - **Planilha da localidade do Destinatário:**
     - Se **não tinha aparelho**: preenche `Equipamento`, `Modelo`, `IMEI`, `IMEI 2`, `Tombamento` nas colunas da linha existente do funcionário.
     - Se **já tinha aparelho**: duplica a linha inteira logo abaixo; na linha do **aparelho antigo**, limpa a coluna `NOME` e preenche com `(verificar depois)`, mantendo o aparelho novo atribuído ao funcionário; em seguida solicita o horário para agendar um **lembrete no Telegram**.
   - **`BASE_REAL > Estoque`:** **apaga a linha** do aparelho que saiu do estoque.

---

## 7. Diretrizes Obrigatórias de Engenharia e Segurança

1. **Privacidade (LGPD / Free Tier Gemini):** NUNCA enviar `CPF`, `Telefone` ou linhas completas de funcionários para a API do Gemini. Enviar à IA apenas a imagem da etiqueta de tombamento ou o áudio para extração do IMEI/texto curto.
2. **Idempotência no Webhook:** Sempre registrar o `update_id` do Telegram no `CacheService` no início do `doPost(e)`. Se o Telegram reenviar o mesmo `update_id` por timeout, ignorar imediatamente para evitar escrita duplicada nas planilhas.
3. **Mapeamento Dinâmico de Colunas:** Nunca usar índices numéricos fixos de coluna (`col = 4`). Sempre ler a linha de cabeçalho e mapear os índices dinamicamente pelo nome normalizado da coluna.
4. **Confirmação Explícita:** Nenhuma escrita/exclusão em planilha pode ocorrer sem um passo prévio de confirmação explícita pelo técnico no Telegram.
5. **Ambiente Sandbox Primeiro:** Desenvolver e testar todos os fluxos em **cópias de teste** das 7 planilhas. Só trocar os IDs para produção após validação completa com a equipe.

---

## 8. Roadmap do MVP

- [x] **Etapa 1 — Fundação:** Criar bot no `@BotFather`, gerar chave da Gemini API, estruturar projeto Google Apps Script (preferencialmente versionado localmente com `clasp` ou modularizado em `.gs`), configurar whitelist dos 3 técnicos, idempotência, integração Gemini (foto/áudio) e consulta automática no `DASH` e `Estoque`.
- [x] **Etapa 2 — Fluxos 1 e 3:** Implementar **Desligamento** e **Saída de Estoque** com confirmação na tela e validação em planilhas de teste.
- [x] **Etapa 3 — Fluxo 2 e Lembretes:** Implementar **Troca de Dono**, desambiguação de funcionários e sistema de **Lembretes Agendados** (aba de fila + Time-driven Trigger no Apps Script).
- [ ] **Etapa 4 — Homologação e Virada:** Testes em campo com os 3 técnicos nas planilhas de cópia, ajustes finos de cabeçalhos reais e virada dos IDs para as planilhas oficiais.

### Próximo Passo Imediato
Subir o código via `clasp push`, executar `configurarTriggerLembretes()` no Apps Script, validar os 3 fluxos + lembretes no ambiente Sandbox com a equipe e iniciar a **Etapa 4 — Homologação e Virada**.
