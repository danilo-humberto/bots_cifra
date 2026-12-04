# Bot Corte Sergipe — Assistente Analítico (DuckDB + Gemini)

Chatbot analítico local para consultar indicadores de produção do contrato de corte e religação em Sergipe com alta performance sobre bases grandes (750k+ linhas).

## Arquitetura e Privacidade (LGPD)

- **Banco colunar local (DuckDB em 3 tabelas):** `fechamento` (todas as 46 colunas da planilha), `equipes` (aba `'Códigos TOA'`) e `servicos_valores` (preços unitários sem duplicidades), com carga incremental por ciclo e exportação consolidada em `.csv` / `.xlsx` direto pela barra lateral.
- **Cálculo determinístico local:** todas as contagens de operadores, Ordens de Serviço (`Concluído`) e apuração de metas rodam via SQL parametrizado no DuckDB, nunca "de cabeça" pelo modelo de IA.
- **Function Calling (`google-genai`):** o Gemini interpreta a pergunta em português, aciona as funções de `banco.py` e redige a resposta final com base nos números exatos.
- **Gráficos interativos no chat (`Altair`):** gera visualizações interativas com *tooltips*, tabela de apoio e download em PNG/SVG diretamente na resposta (metas por equipe, evolução por ciclo, status, ranking, motivos de não execução e produção por cidade/bairro/tipo).
- **Proteção LGPD:** colunas pessoais e sensíveis de moradores (`nome_morador`, `endereco`, `matricula_unidade_comercial`, `hidrometro`, `referencia`, `coordenada_x`, `coordenada_y`, `parecer`, `historico_movimentacao`) são descartadas já na leitura e **nem entram no banco DuckDB**.

## Como rodar localmente

1. **Configure a chave do Gemini:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edite `.env` e preencha sua `GEMINI_API_KEY`.

2. **Converta sua planilha para o banco DuckDB (uma única vez):**
   ```powershell
   .\.venv\Scripts\python.exe importar_banco.py "C:\caminho\para\sua_planilha.xlsx"
   ```
   *(Você também pode fazer essa importação direto pela barra lateral do Streamlit.)*

3. **Inicie o Streamlit (conecta automaticamente ao `producao_corte.duckdb`):**
   ```powershell
   .\.venv\Scripts\streamlit.exe run app.py
   ```

4. **Rodar os testes automatizados:**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -v
   ```
