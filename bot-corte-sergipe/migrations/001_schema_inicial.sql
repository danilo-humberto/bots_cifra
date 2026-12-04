-- =============================================================================
-- Migration 001 (Rev. 3 — Schema Completo):
-- Schema Relacional em 3 Tabelas (Bot Corte Sergipe — DuckDB)
-- =============================================================================
-- Origem oficial das 3 tabelas:
--   1. `equipes`          <- `Valores__Igua.xlsx`, aba exclusiva `'Códigos TOA'`
--                            (ignora linhas sem código numérico como FTE; ignora
--                            coluna `META` e a 8ª coluna de data; lê 7ª coluna
--                            sem cabeçalho como `tipo_veiculo`).
--   2. `servicos_valores` <- extraída sem duplicidades da própria base de
--                            fechamento (`base_fechamento.xlsx`), agrupada por
--                            `descricao_servico_norm`, guardando o valor unitário
--                            de `Concluído` e de `Não Concluído` (ex.: R$ 13,37).
--   3. `fechamento`       <- espelho completo de TODAS as 46 colunas da base de
--                            fechamento (`base_fechamento.xlsx`), unindo
--                            diretamente as abas numéricas de ciclo (`'07'`,
--                            `'8'`, `'9'`, `'10'` — e futuras `'11'`, `'12'`),
--                            com `ciclo` padronizado para `DD/MM/AAAA` e
--                            preenchimento automático pelo ciclo da aba quando
--                            alguma célula de `ciclo` vier vazia.
--
-- Privacidade (LGPD):
--   - O banco DuckDB é 100% local (mesmo perímetro do arquivo .xlsx e ignorado
--     no .gitignore). Por isso, a tabela `fechamento` pode guardar todas as 46
--     colunas originais localmente para fidelidade total da base.
--   - REGRA ESTRITA DA IA: a view `vw_fechamento_enriquecido` (consumida pelo
--     agente Gemini, gráficos e consultas analíticas) NUNCA expõe as 9 colunas
--     pessoais/sensíveis de moradores (`nome_morador`, `endereco`,
--     `matricula_unidade_comercial`, `hidrometro`, `referencia`, `coordenada_x`,
--     `coordenada_y`, `historico_movimentacao`, `parecer`).
-- =============================================================================

BEGIN TRANSACTION;

-- -----------------------------------------------------------------------------
-- 0. Tabelas de Controle (Versionamento de Schema e Auditoria de Cargas)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS _schema_migrations (
    versao        VARCHAR PRIMARY KEY,
    descricao     VARCHAR NOT NULL,
    aplicada_em   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS _metadados_carga (
    id_carga          VARCHAR PRIMARY KEY,
    tabela_destino    VARCHAR NOT NULL,
    arquivo_origem    VARCHAR NOT NULL,
    aba_origem        VARCHAR,
    ciclo_referencia  VARCHAR,
    total_linhas      BIGINT NOT NULL,
    duracao_segundos  DOUBLE NOT NULL,
    importado_em      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 1. TABELA `equipes` (Dimensão — origem: `Valores__Igua.xlsx`, aba `'Códigos TOA'`)
-- -----------------------------------------------------------------------------
-- Mapeamento exato das colunas da aba `'Códigos TOA'`:
--   - Col 1 (`CÓDIGO`)      -> codigo_equipe_original / codigo_equipe_norm (PK)
--   - Col 2 (`COLABORADOR`) -> colaborador
--   - Col 3 (`FUNÇÃO`)      -> funcao
--   - Col 4 (`CONTRATO`)    -> contrato
--   - Col 5 (`CIDADE`)      -> cidade
--   - Col 6 (`META`)        -> IGNORADA
--   - Col 7 (sem cabeçalho) -> tipo_veiculo ('Moto' ou 'Carro', padrão 'Moto')
--   - Col 8 (sem cabeçalho) -> IGNORADA
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS equipes (
    codigo_equipe_norm      VARCHAR PRIMARY KEY,
    codigo_equipe_original  VARCHAR NOT NULL,
    colaborador             VARCHAR NOT NULL,
    funcao                  VARCHAR,
    contrato                VARCHAR,
    cidade                  VARCHAR,
    tipo_veiculo            VARCHAR NOT NULL DEFAULT 'Moto'
                            CHECK (tipo_veiculo IN ('Moto', 'Carro')),
    atualizado_em           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 2. TABELA `servicos_valores` (Dimensão — origem: `base_fechamento.xlsx`)
-- -----------------------------------------------------------------------------
-- Uma linha única (sem duplicidade) por `descricao_servico_norm`, com o valor
-- unitário de `Concluído` e de `Não Concluído` (visita improdutiva).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS servicos_valores (
    descricao_servico_norm  VARCHAR PRIMARY KEY,
    codigo_servico          VARCHAR,
    descricao_servico       VARCHAR NOT NULL,
    tipo_atividade_ref      VARCHAR,
    valor_concluido         DECIMAL(12, 2) CHECK (valor_concluido IS NULL OR valor_concluido >= 0),
    valor_nao_concluido     DECIMAL(12, 2) CHECK (valor_nao_concluido IS NULL OR valor_nao_concluido >= 0),
    possui_valor_variavel   BOOLEAN NOT NULL DEFAULT FALSE,
    ativo                   BOOLEAN NOT NULL DEFAULT TRUE,
    atualizado_em           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 3. TABELA `fechamento` (Tabela Principal / Fato — TODAS as 46 colunas da planilha)
-- -----------------------------------------------------------------------------
-- As 46 colunas abaixo espelham exatamente a planilha `base_fechamento.xlsx`
-- na mesma ordem lógica, seguidas das colunas técnicas auxiliares (`_*`) usadas
-- para JOIN determinístico, ordenação cronológica e rastreabilidade da carga.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fechamento (
    -- === 46 Colunas originais da planilha `base_fechamento.xlsx` ===
    id                                    VARCHAR,
    data                                  VARCHAR,
    status_atividade                      VARCHAR,
    nome_morador                          VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    endereco                              VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    bairro                                VARCHAR,
    cidade                                VARCHAR,
    inicio_fim                            VARCHAR,
    inicio_sla                            VARCHAR,
    fim_sla                               VARCHAR,
    duracao                               VARCHAR,
    tempo_deslocamento                    VARCHAR,
    descricao_solicitacao                 VARCHAR,
    tipo_atividade                        VARCHAR,
    ordem_servico                         VARCHAR,
    descricao_servico                     VARCHAR,
    matricula_unidade_comercial           VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    hidrometro                            VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    motivo_nao_execucao                   VARCHAR,
    motivo_nao_execucao_padronizado       VARCHAR, -- Coluna 'motivo_nao_execucao (padronizado)'
    referencia                            VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    coordenada_x                          VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    coordenada_y                          VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    imovel_conectado_esgoto               VARCHAR,
    imovel_possui_caixa_gordura           VARCHAR,
    imovel_separacao_pluvial_sanitario    VARCHAR,
    imovel_caixa_inspecao_til             VARCHAR,
    cliente_possui_fossa_septica          VARCHAR,
    cliente_possui_ete_privada            VARCHAR,
    historico_movimentacao                VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    parecer                               VARCHAR, -- [LGPD: uso estritamente local; bloqueado na view da IA]
    equipe                                VARCHAR,
    solicitante                           VARCHAR,
    telemetria_servicos                   VARCHAR,
    telemetria_retirar_lacre              VARCHAR,
    telemetria_problema_equipamento       VARCHAR,
    telemetria_lacre_novo                 VARCHAR,
    telemetria_serie_antigo               VARCHAR,
    telemetria_numero_equipamento_novo    VARCHAR,
    id_geral                              VARCHAR,
    origem                                VARCHAR,
    ciclo                                 VARCHAR NOT NULL, -- Padronizado para DD/MM/AAAA
    capex                                 VARCHAR,
    opex                                  VARCHAR,
    asd                                   VARCHAR,
    valor_item                            DECIMAL(12, 4),   -- Coluna 'Valor Item' (4 casas p/ bater centavo a centavo com o Excel)

    -- === Colunas técnicas auxiliares para JOIN rápido, datas e auditoria ===
    _data_atividade                       DATE,             -- `data` parseada como DATE real
    _ciclo_norm                           VARCHAR NOT NULL,
    _status_norm                          VARCHAR NOT NULL,
    _codigo_equipe_norm                   VARCHAR,          -- Apenas dígitos (ex.: 'SER108T' -> '108')
    _descricao_servico_norm               VARCHAR,          -- Chave normalizada p/ JOIN com `servicos_valores`
    _aba_origem                           VARCHAR,
    _carregado_em                         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 4. VIEWS ANALÍTICAS (100% LGPD-SAFE — Nenhuma coluna pessoal exposta à IA)
-- -----------------------------------------------------------------------------

-- View principal consumida pelo agente, gráficos e consultas analíticas:
-- cruza `fechamento` + `equipes` + `servicos_valores` excluindo as 9 colunas LGPD.
CREATE OR REPLACE VIEW vw_fechamento_enriquecido AS
SELECT
    f.id,
    f.ciclo,
    f._ciclo_norm                                       AS ciclo_norm,
    f._data_atividade                                   AS data_atividade,
    f.data                                              AS data_original,
    f.id_geral,
    f.ordem_servico,
    f.status_atividade,
    f._status_norm                                      AS status_norm,
    f.equipe                                            AS equipe_original,
    f._codigo_equipe_norm                               AS codigo_equipe_norm,
    COALESCE(e.colaborador, f.equipe)                   AS nome_equipe,
    e.colaborador                                       AS colaborador_cadastro,
    e.funcao                                            AS funcao_equipe,
    e.contrato                                          AS contrato_equipe,
    e.cidade                                            AS cidade_equipe,
    COALESCE(e.tipo_veiculo, 'Moto')                    AS tipo_veiculo,
    (e.codigo_equipe_norm IS NOT NULL)                  AS equipe_cadastrada,
    f.tipo_atividade,
    sv.codigo_servico,
    f.descricao_servico,
    f._descricao_servico_norm                           AS descricao_servico_norm,
    sv.valor_concluido                                  AS valor_tabela_concluido,
    sv.valor_nao_concluido                              AS valor_tabela_nao_concluido,
    f.valor_item                                        AS valor_item_original,
    CASE
        WHEN f._status_norm = 'concluido'     THEN sv.valor_concluido
        WHEN f._status_norm = 'nao concluido' THEN sv.valor_nao_concluido
        ELSE CAST(0.00 AS DECIMAL(12, 2))
    END                                                 AS valor_pela_tabela,
    COALESCE(
        f.valor_item,
        CAST(
            CASE
                WHEN f._status_norm = 'concluido'     THEN sv.valor_concluido
                WHEN f._status_norm = 'nao concluido' THEN sv.valor_nao_concluido
                ELSE CAST(0.00 AS DECIMAL(12, 2))
            END AS DECIMAL(12, 4)
        )
    )                                                   AS valor_final,
    (
        f.valor_item IS NOT NULL
        OR (f._status_norm = 'concluido' AND sv.valor_concluido IS NOT NULL)
        OR (f._status_norm = 'nao concluido' AND sv.valor_nao_concluido IS NOT NULL)
    )                                                   AS registro_com_valor,
    COALESCE(f.motivo_nao_execucao_padronizado, f.motivo_nao_execucao) AS motivo_nao_execucao_efetivo,
    f.motivo_nao_execucao,
    f.motivo_nao_execucao_padronizado,
    f.bairro,
    f.cidade,
    f.inicio_fim,
    f.inicio_sla,
    f.fim_sla,
    f.duracao,
    f.tempo_deslocamento,
    f.descricao_solicitacao,
    f.imovel_conectado_esgoto,
    f.imovel_possui_caixa_gordura,
    f.imovel_separacao_pluvial_sanitario,
    f.imovel_caixa_inspecao_til,
    f.cliente_possui_fossa_septica,
    f.cliente_possui_ete_privada,
    f.solicitante,
    f.telemetria_servicos,
    f.telemetria_retirar_lacre,
    f.telemetria_problema_equipamento,
    f.telemetria_lacre_novo,
    f.telemetria_serie_antigo,
    f.telemetria_numero_equipamento_novo,
    f.origem,
    f.capex,
    f.opex,
    f.asd,
    f._aba_origem                                       AS aba_origem
FROM fechamento AS f
LEFT JOIN equipes AS e
    ON f._codigo_equipe_norm = e.codigo_equipe_norm
LEFT JOIN servicos_valores AS sv
    ON f._descricao_servico_norm = sv.descricao_servico_norm;

-- View de governança/qualidade: mostra códigos de equipe sem cadastro em
-- `'Códigos TOA'` e serviços concluídos sem valor cadastrado em `servicos_valores`.
CREATE OR REPLACE VIEW vw_pendencias_cadastro AS
SELECT
    'equipe_sem_cadastro'                               AS tipo_pendencia,
    f._codigo_equipe_norm                               AS chave_norm,
    MIN(f.equipe)                                       AS descricao_referencia,
    COUNT(*)                                            AS total_registros,
    SUM(CASE WHEN f._status_norm = 'concluido' THEN 1 ELSE 0 END) AS registros_concluidos
FROM fechamento AS f
LEFT JOIN equipes AS e
    ON f._codigo_equipe_norm = e.codigo_equipe_norm
WHERE f._codigo_equipe_norm IS NOT NULL
  AND e.codigo_equipe_norm IS NULL
GROUP BY f._codigo_equipe_norm

UNION ALL

SELECT
    'servico_sem_valor_concluido'                       AS tipo_pendencia,
    f._descricao_servico_norm                           AS chave_norm,
    MIN(f.descricao_servico)                            AS descricao_referencia,
    COUNT(*)                                            AS total_registros,
    SUM(CASE WHEN f._status_norm = 'concluido' THEN 1 ELSE 0 END) AS registros_concluidos
FROM fechamento AS f
LEFT JOIN servicos_valores AS sv
    ON f._descricao_servico_norm = sv.descricao_servico_norm
WHERE f._descricao_servico_norm IS NOT NULL
  AND f._status_norm = 'concluido'
  AND (sv.descricao_servico_norm IS NULL OR sv.valor_concluido IS NULL)
GROUP BY f._descricao_servico_norm;

-- Registra a aplicação da migration 001 (Rev. 3)
INSERT OR REPLACE INTO _schema_migrations (versao, descricao)
VALUES (
    '001_schema_inicial',
    'Schema relacional em 3 tabelas: fechamento (todas as 46 colunas da planilha), equipes (Códigos TOA) e servicos_valores.'
);

COMMIT;
