-- =============================================================================
-- Migration 001 (FTE & Recadastro — Schema Isolado DuckDB)
-- =============================================================================
-- Origem das tabelas:
--   1. `agentes_fte`         <- 108 agentes, 23 equipes e 3 regionais do HTML oficial
--   2. `agentes_fte_aliases` <- Lookup de aliases normalizados -> nome_oficial_norm
--   3. `arquivos_carga_fte`  <- Rastreabilidade de cada CSV / Excel importado
--   4. `visitas_fte`         <- Espelho local completo com coalescência e classificação
--
-- Privacidade (LGPD):
--   - O banco `producao_fte_recadastro.duckdb` permanece 100% local.
--   - As views `vw_visitas_fte_enriquecida` e `vw_agentes_fte_fora_lista` NUNCA expõem
--     CPF/CNPJ, nomes/pais/nascimento/telefone/e-mail de moradores, endereços,
--     números de imóvel, complementos, CEPs, hidrômetros, `ligacao`, coordenadas GPS
--     (`latitude`, `longitude`, `_lat_norm`, `_lon_norm`) nem observações livres.
-- =============================================================================

BEGIN TRANSACTION;

-- -----------------------------------------------------------------------------
-- 0. Tabelas de Controle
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
-- 1. TABELA `arquivos_carga_fte`
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS arquivos_carga_fte (
    id_arquivo               VARCHAR PRIMARY KEY,
    nome_arquivo             VARCHAR NOT NULL,
    formato                  VARCHAR NOT NULL,
    encoding_detectado       VARCHAR,
    tamanho_bytes            BIGINT NOT NULL DEFAULT 0,
    total_linhas_lidas       BIGINT NOT NULL DEFAULT 0,
    total_registros_validos  BIGINT NOT NULL DEFAULT 0,
    duplicados_ignorados     BIGINT NOT NULL DEFAULT 0,
    hash_conteudo            VARCHAR,
    carregado_em             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 2. TABELAS `agentes_fte` e `agentes_fte_aliases`
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agentes_fte (
    nome_oficial_norm  VARCHAR PRIMARY KEY,
    nome_oficial       VARCHAR NOT NULL,
    regional           VARCHAR NOT NULL,
    equipe             VARCHAR NOT NULL,
    aliases_json       VARCHAR NOT NULL DEFAULT '[]',
    ativo              BOOLEAN NOT NULL DEFAULT TRUE,
    origem_cadastro    VARCHAR NOT NULL DEFAULT 'PADRAO_HTML',
    atualizado_em      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS agentes_fte_aliases (
    alias_norm         VARCHAR PRIMARY KEY,
    nome_oficial_norm  VARCHAR NOT NULL,
    alias_original     VARCHAR NOT NULL,
    atualizado_em      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 3. TABELA `visitas_fte` (Espelho local completo + campos coalescidos)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS visitas_fte (
    -- Identificação e rastreabilidade
    id_registro                 VARCHAR PRIMARY KEY,
    id_arquivo                  VARCHAR NOT NULL,
    nr_visita                   VARCHAR,
    nr_visita_original          VARCHAR,
    _chave_dedup                VARCHAR NOT NULL,

    -- Agente e tempo
    agente                      VARCHAR NOT NULL,
    _agente_norm                VARCHAR NOT NULL,
    situacao                    VARCHAR,
    fase                        VARCHAR,
    data_hora_fim               VARCHAR,
    _data_visita                DATE,
    _data_iso                   VARCHAR,
    _hora_str                   VARCHAR,
    _hora_cheia                 INTEGER,
    _minuto_key                 VARCHAR,
    _segundos_dia               INTEGER,
    _dia_semana                 VARCHAR,
    _ts_ordem                   VARCHAR,

    -- Classificação e tipo de apontamento
    tipo_apontamento_base       VARCHAR,
    tipo_apontamento_sl_rec     VARCHAR,
    tipo_apontamento_detalhado  VARCHAR NOT NULL,
    classificacao               VARCHAR NOT NULL
                                CHECK (classificacao IN ('VENDAS', 'AUSENTE', 'RECUSA', 'FRAUDE', 'OUTROS')),
    fraude_constatada           VARCHAR,

    -- Localização / Situação do Imóvel coalescidos (operacionais seguros)
    municipio_base              VARCHAR,
    cmr_clas_municipio          VARCHAR,
    municipio_sl_rec            VARCHAR,
    municipio                   VARCHAR,
    _municipio_norm             VARCHAR,
    bairro_base                 VARCHAR,
    cmr_clas_bairro             VARCHAR,
    bairro_sl_rec               VARCHAR,
    bairro                      VARCHAR,
    estado                      VARCHAR,
    sit_imovel_base             VARCHAR,
    cmr_clas_sit_imovel         VARCHAR,
    sit_imovel_sl_rec           VARCHAR,
    sit_imovel                  VARCHAR,

    -- Demais campos operacionais seguros
    categoria_principal         VARCHAR,
    qtd_economias               VARCHAR,
    fonte_agua_propria          VARCHAR,
    caixa_inspecao              VARCHAR,
    possui_caixa_inspecao       VARCHAR,
    matricula                   VARCHAR,
    possui_hidrometro           VARCHAR,
    sit_hidrometro              VARCHAR,
    abrigo_hidrometro           VARCHAR,
    posicao_instal_hidrometro   VARCHAR,
    sp_alvo_supressao           VARCHAR,
    qualifica_entrevistado      VARCHAR,
    tipo_domicilio              VARCHAR,
    tipo_area                   VARCHAR,
    possui_caixa_correio        VARCHAR,
    num_sala_quarto_leito       VARCHAR,
    num_banheiro                VARCHAR,
    num_moradores               VARCHAR,
    negociacao                  VARCHAR,
    parcelamento                VARCHAR,
    _possui_gps                 BOOLEAN NOT NULL DEFAULT FALSE,

    -- Colunas estritamente locais (LGPD — bloqueadas nas views da IA/exportação)
    ligacao                     VARCHAR,
    latitude                    VARCHAR,
    longitude                   VARCHAR,
    _lat_norm                   DOUBLE,
    _lon_norm                   DOUBLE,
    morador_cpf_cnpj_sl_rec     VARCHAR,
    nome_morador_sl_rec         VARCHAR,
    nome_mae_sl_rec             VARCHAR,
    nome_pai_sl_rec             VARCHAR,
    data_nascimento_sl_rec      VARCHAR,
    telefone_celular_sl_rec     VARCHAR,
    email_sl_rec                VARCHAR,
    endereco_base               VARCHAR,
    cmr_clas_endereco           VARCHAR,
    endereco_sl_rec             VARCHAR,
    endereco_coalescido         VARCHAR,
    num_imovel_base             VARCHAR,
    cmr_clas_num_imovel         VARCHAR,
    num_imovel_sl_rec           VARCHAR,
    complemento_base            VARCHAR,
    cmr_clas_complemento        VARCHAR,
    complemento_sl_rec          VARCHAR,
    cep_base                    VARCHAR,
    cep_sl_rec                  VARCHAR,
    num_hidrometro_base         VARCHAR,
    cmr_clas_num_hidrometro     VARCHAR,
    observacao_base             VARCHAR,
    cmr_clas_observacao         VARCHAR,
    observacao_sl_rec           VARCHAR,

    _carregado_em               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 4. VIEWS ANALÍTICAS (100% LGPD-SAFE — Zero PII / Zero Coordenadas)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_visitas_fte_enriquecida AS
SELECT
    v.id_registro,
    v.id_arquivo,
    ac.nome_arquivo,
    v.nr_visita,
    v.nr_visita_original,
    v.agente                                                        AS agente_original,
    v._agente_norm                                                  AS agente_norm,
    COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente)       AS agente_oficial,
    COALESCE(a_dir.nome_oficial_norm, a_al.nome_oficial_norm)       AS agente_oficial_norm,
    COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO')         AS regional,
    COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO')             AS equipe,
    (a_dir.nome_oficial_norm IS NOT NULL OR a_al.nome_oficial_norm IS NOT NULL) AS agente_cadastrado,
    (a_dir.nome_oficial_norm IS NULL AND a_al.nome_oficial_norm IS NOT NULL)     AS correspondencia_por_alias,
    v.situacao,
    v.fase,
    v.data_hora_fim,
    v._data_visita                                                  AS data_visita,
    v._data_iso                                                     AS data_iso,
    v._hora_str                                                     AS hora_str,
    v._hora_cheia                                                   AS hora_cheia,
    v._minuto_key                                                   AS minuto_key,
    v._segundos_dia                                                 AS segundos_dia,
    v._dia_semana                                                   AS dia_semana,
    v._ts_ordem                                                     AS ts_ordem,
    v.tipo_apontamento_base,
    v.tipo_apontamento_sl_rec,
    v.tipo_apontamento_detalhado                                    AS tipo_apontamento,
    v.classificacao,
    (v.classificacao = 'VENDAS')                                    AS eh_venda,
    v.fraude_constatada,
    v.municipio,
    v._municipio_norm                                               AS municipio_norm,
    v.bairro,
    v.estado,
    v.sit_imovel,
    v.categoria_principal,
    v.qtd_economias,
    v.fonte_agua_propria,
    v.caixa_inspecao,
    v.possui_caixa_inspecao,
    v.matricula,
    v.possui_hidrometro,
    v.sit_hidrometro,
    v.abrigo_hidrometro,
    v.posicao_instal_hidrometro,
    v.sp_alvo_supressao,
    v.qualifica_entrevistado,
    v.tipo_domicilio,
    v.tipo_area,
    v.possui_caixa_correio,
    v.num_sala_quarto_leito,
    v.num_banheiro,
    v.num_moradores,
    v.negociacao,
    v.parcelamento,
    v._possui_gps                                                   AS possui_gps,
    v._carregado_em                                                 AS carregado_em
FROM visitas_fte AS v
LEFT JOIN arquivos_carga_fte AS ac
    ON v.id_arquivo = ac.id_arquivo
LEFT JOIN agentes_fte AS a_dir
    ON v._agente_norm = a_dir.nome_oficial_norm
LEFT JOIN agentes_fte_aliases AS al
    ON v._agente_norm = al.alias_norm
LEFT JOIN agentes_fte AS a_al
    ON al.nome_oficial_norm = a_al.nome_oficial_norm;

CREATE OR REPLACE VIEW vw_agentes_fte_fora_lista AS
SELECT
    agente_norm,
    MIN(agente_original)                            AS agente_original,
    COUNT(*)                                        AS total_registros,
    SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END)       AS total_vendas,
    MAX(data_iso)                                   AS ultima_data
FROM vw_visitas_fte_enriquecida
WHERE agente_cadastrado = FALSE
GROUP BY agente_norm
ORDER BY total_registros DESC, agente_original ASC;

INSERT INTO _schema_migrations (versao, descricao)
VALUES (
    '001_schema_fte',
    'Schema inicial isolado do contrato FTE & Recadastro com views LGPD-safe'
)
ON CONFLICT (versao) DO NOTHING;

COMMIT;
