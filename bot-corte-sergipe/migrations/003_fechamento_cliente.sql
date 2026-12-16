BEGIN TRANSACTION;

CREATE TABLE IF NOT EXISTS fechamento_cliente (
    ciclo VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    valor_item_anterior DECIMAL(12,4),
    valor_previsto DECIMAL(18,6) NOT NULL,
    valor_aprovado DECIMAL(18,6) NOT NULL,
    diferenca DECIMAL(18,6) GENERATED ALWAYS AS (valor_aprovado - valor_previsto),
    valor_unitario DECIMAL(18,6),
    tipo_contrato VARCHAR,
    status_sansys VARCHAR,
    pavimento VARCHAR,
    comprimento DECIMAL(18,6),
    largura DECIMAL(18,6),
    area_total DECIMAL(18,6),
    PRIMARY KEY (ciclo, id)
);

INSERT OR REPLACE INTO _schema_migrations (versao, descricao)
VALUES ('003_fechamento_cliente', 'Previsão original e medição aprovada por ciclo e atividade.');

COMMIT;
