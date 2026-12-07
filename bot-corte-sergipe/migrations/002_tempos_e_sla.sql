-- =============================================================================
-- Migration 002 — Padronização de Tempos, SLA e Dia da Semana (Fase 2)
-- =============================================================================
-- Objetivo:
--   Enriquecer a view analítica `vw_fechamento_enriquecido` (100% LGPD-safe)
--   com colunas temporais e de SLA padronizadas e tipadas, preservando todas
--   as colunas da migration 001 e mantendo bloqueadas as 9 colunas pessoais
--   de moradores.
--
-- Formatos reais validados na base de produção (125.449 registros):
--   - `duracao` e `tempo_deslocamento`:
--       * `HH:MM`    (horas:minutos, ex.: '00:05' = 5 min; '01:10' = 70 min)
--       * `HH:MM:SS` (horas:minutos:segundos, ex.: '00:20:00' = 20 min)
--       * Valores ambíguos/malformados (ex.: '1') retornam NULL para não
--         distorcer médias e medianas.
--   - `inicio_sla` e `fim_sla`:
--       * `DD/MM/YYYY HH:MM:SS` (ex.: aba '07')
--       * `DD/MM/YY HH:MM`      (ex.: abas '9' e '10')
--       * Também suporta `DD/MM/YYYY HH:MM`, `DD/MM/YY HH:MM:SS` e ISO.
--       * CUIDADO DuckDB: `TRY_STRPTIME('31/10/26 15:06', '%d/%m/%Y %H:%M')`
--         interpreta '26' como ano 0026 d.C. sem retornar NULL! Por isso,
--         discriminamos explicitamente anos de 4 dígitos vs. 2 dígitos via regex.
--   - `inicio_fim`:
--       * `HH:MM - HH:MM` combinado com `_data_atividade`.
--       * Trata virada de meia-noite (`hora_fim < hora_inicio` -> +1 dia).
--   - `dentro_do_sla`:
--       * Precisão `'timestamp'`: `fim_execucao_ts <= fim_sla_ts` quando há
--         `fim_sla_ts` e `inicio_fim` válido.
--       * Precisão `'data'`: `_data_atividade <= CAST(fim_sla_ts AS DATE)`
--         quando há `fim_sla_ts` e `_data_atividade`, mas `inicio_fim` veio
--         vazio (ex.: 31 mil registros da aba '9').
--       * NULL quando `fim_sla_ts` está ausente (ex.: aba '8').
--   - `dia_semana` / `dia_semana_num`:
--       * Derivados de `_data_atividade` (ISODOW 1=Segunda-feira .. 7=Domingo).
-- =============================================================================

BEGIN TRANSACTION;

CREATE OR REPLACE VIEW vw_fechamento_enriquecido AS
WITH base_tempos AS (
    SELECT
        f.*,

        -- 1. Duração padronizada em minutos (DOUBLE)
        CASE
            WHEN f.duracao IS NULL THEN NULL
            WHEN regexp_matches(TRIM(f.duracao), '^[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]$') THEN
                ROUND(
                    CAST(split_part(TRIM(f.duracao), ':', 1) AS DOUBLE) * 60.0
                    + CAST(split_part(TRIM(f.duracao), ':', 2) AS DOUBLE)
                    + CAST(split_part(TRIM(f.duracao), ':', 3) AS DOUBLE) / 60.0,
                    2
                )
            WHEN regexp_matches(TRIM(f.duracao), '^[0-9]{1,3}:[0-5][0-9]$') THEN
                ROUND(
                    CAST(split_part(TRIM(f.duracao), ':', 1) AS DOUBLE) * 60.0
                    + CAST(split_part(TRIM(f.duracao), ':', 2) AS DOUBLE),
                    2
                )
            ELSE NULL
        END AS _duracao_minutos,

        -- 2. Tempo de deslocamento padronizado em minutos (DOUBLE)
        CASE
            WHEN f.tempo_deslocamento IS NULL THEN NULL
            WHEN regexp_matches(TRIM(f.tempo_deslocamento), '^[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]$') THEN
                ROUND(
                    CAST(split_part(TRIM(f.tempo_deslocamento), ':', 1) AS DOUBLE) * 60.0
                    + CAST(split_part(TRIM(f.tempo_deslocamento), ':', 2) AS DOUBLE)
                    + CAST(split_part(TRIM(f.tempo_deslocamento), ':', 3) AS DOUBLE) / 60.0,
                    2
                )
            WHEN regexp_matches(TRIM(f.tempo_deslocamento), '^[0-9]{1,3}:[0-5][0-9]$') THEN
                ROUND(
                    CAST(split_part(TRIM(f.tempo_deslocamento), ':', 1) AS DOUBLE) * 60.0
                    + CAST(split_part(TRIM(f.tempo_deslocamento), ':', 2) AS DOUBLE),
                    2
                )
            ELSE NULL
        END AS _deslocamento_minutos,

        -- 3. Timestamp padronizado de `inicio_sla` (discriminando 4 vs 2 dígitos no ano)
        CASE
            WHEN f.inicio_sla IS NULL THEN NULL
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.inicio_sla), '%d/%m/%Y %H:%M:%S')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.inicio_sla), '%d/%m/%Y %H:%M')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.inicio_sla), '%d/%m/%y %H:%M:%S')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.inicio_sla), '%d/%m/%y %H:%M')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(REPLACE(TRIM(f.inicio_sla), 'T', ' '), '%Y-%m-%d %H:%M:%S')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(REPLACE(TRIM(f.inicio_sla), 'T', ' '), '%Y-%m-%d %H:%M')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4}$')
                THEN TRY_STRPTIME(TRIM(f.inicio_sla), '%d/%m/%Y')
            WHEN regexp_matches(TRIM(f.inicio_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.inicio_sla), '%Y-%m-%d')
            ELSE NULL
        END AS _inicio_sla_ts,

        -- 4. Timestamp padronizado de `fim_sla` (discriminando 4 vs 2 dígitos no ano)
        CASE
            WHEN f.fim_sla IS NULL THEN NULL
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%Y %H:%M:%S')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%Y %H:%M')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%y %H:%M:%S')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%y %H:%M')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(REPLACE(TRIM(f.fim_sla), 'T', ' '), '%Y-%m-%d %H:%M:%S')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}$')
                THEN TRY_STRPTIME(REPLACE(TRIM(f.fim_sla), 'T', ' '), '%Y-%m-%d %H:%M')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{2}/[0-9]{2}/[0-9]{4}$')
                THEN TRY_STRPTIME(TRIM(f.fim_sla), '%d/%m/%Y')
            WHEN regexp_matches(TRIM(f.fim_sla), '^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
                THEN TRY_STRPTIME(TRIM(f.fim_sla), '%Y-%m-%d')
            ELSE NULL
        END AS _fim_sla_ts,

        -- 5. Timestamp de término real da execução (`_data_atividade` + hora fim de `inicio_fim`)
        --    Se `hora_fim < hora_inicio` (virada de meia-noite), soma 1 dia.
        CASE
            WHEN f._data_atividade IS NOT NULL
                 AND f.inicio_fim IS NOT NULL
                 AND regexp_matches(
                     TRIM(f.inicio_fim),
                     '^([01]?[0-9]|2[0-3]):[0-5][0-9]\s*-\s*([01]?[0-9]|2[0-3]):[0-5][0-9]$'
                 )
            THEN
                CAST(f._data_atividade AS TIMESTAMP)
                + CASE
                    WHEN (
                        CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 1) AS INTEGER) * 60
                        + CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 2) AS INTEGER)
                    ) < (
                        CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 1)), ':', 1) AS INTEGER) * 60
                        + CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 1)), ':', 2) AS INTEGER)
                    )
                    THEN INTERVAL 1 DAY
                    ELSE INTERVAL 0 DAY
                END
                + INTERVAL (CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 1) AS INTEGER)) HOUR
                + INTERVAL (CAST(split_part(TRIM(split_part(TRIM(f.inicio_fim), '-', 2)), ':', 2) AS INTEGER)) MINUTE
            ELSE NULL
        END AS _fim_execucao_ts
    FROM fechamento AS f
)
SELECT
    f.id,
    f.ciclo,
    f._ciclo_norm                                       AS ciclo_norm,
    f._data_atividade                                   AS data_atividade,
    f.data                                              AS data_original,
    CASE
        WHEN f._data_atividade IS NULL THEN NULL
        ELSE CAST(EXTRACT(ISODOW FROM f._data_atividade) AS INTEGER)
    END                                                 AS dia_semana_num,
    CASE EXTRACT(ISODOW FROM f._data_atividade)
        WHEN 1 THEN 'Segunda-feira'
        WHEN 2 THEN 'Terça-feira'
        WHEN 3 THEN 'Quarta-feira'
        WHEN 4 THEN 'Quinta-feira'
        WHEN 5 THEN 'Sexta-feira'
        WHEN 6 THEN 'Sábado'
        WHEN 7 THEN 'Domingo'
        ELSE NULL
    END                                                 AS dia_semana,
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
    f._duracao_minutos                                  AS duracao_minutos,
    f._deslocamento_minutos                             AS deslocamento_minutos,
    f._inicio_sla_ts                                    AS inicio_sla_ts,
    f._fim_sla_ts                                       AS fim_sla_ts,
    f._fim_execucao_ts                                  AS fim_execucao_ts,
    CASE
        WHEN f._fim_sla_ts IS NOT NULL AND f._fim_execucao_ts IS NOT NULL
            THEN (f._fim_execucao_ts <= f._fim_sla_ts)
        WHEN f._fim_sla_ts IS NOT NULL AND f._data_atividade IS NOT NULL
            THEN (f._data_atividade <= CAST(f._fim_sla_ts AS DATE))
        ELSE NULL
    END                                                 AS dentro_do_sla,
    CASE
        WHEN f._fim_sla_ts IS NOT NULL AND f._fim_execucao_ts IS NOT NULL
            THEN 'timestamp'
        WHEN f._fim_sla_ts IS NOT NULL AND f._data_atividade IS NOT NULL
            THEN 'data'
        ELSE NULL
    END                                                 AS precisao_sla,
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
FROM base_tempos AS f
LEFT JOIN equipes AS e
    ON f._codigo_equipe_norm = e.codigo_equipe_norm
LEFT JOIN servicos_valores AS sv
    ON f._descricao_servico_norm = sv.descricao_servico_norm;

-- Registra a aplicação da migration 002
INSERT OR REPLACE INTO _schema_migrations (versao, descricao)
VALUES (
    '002_tempos_e_sla',
    'Padroniza duracao_minutos, deslocamento_minutos, timestamps de SLA, dentro_do_sla, precisao_sla e dia_semana na view vw_fechamento_enriquecido.'
);

COMMIT;
