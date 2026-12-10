"""Testes automatizados da Fase 1: Text-to-SQL seguro (`consultar_sql_analitico`).

Cobre:
- Blindagem contra comandos destrutivos / DDL / DML / administrativos / múltiplos comandos.
- Blindagem total LGPD (bloqueio da tabela `fechamento`, colunas sensíveis, catálogo e I/O).
- Controles operacionais (LIMIT automático, truncamento, timeout real, modo somente leitura).
- Perguntas analíticas cruzadas reais (colaborador por ciclo, CAPEX/OPEX/ASD, ticket médio,
  improdutividade por veículo, dias efetivamente trabalhados e média diária de OS).
- Integração com `agente.py` preservando as 8 ferramentas determinísticas + 9ª ferramenta SQL.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import duckdb
import pandas as pd
import pytest

from core.agente import DECLARACOES_FERRAMENTAS, perguntar_ao_agente
from dominio.corte.banco import (
    LIMITE_LINHAS_SQL_MAXIMO,
    ErroSegurancaSQL,
    consultar_sql_analitico_banco,
    reconstruir_banco_completo,
    validar_sql_analitico,
)
from core.config import config_padrao
from core.dados import COLUNAS_LGPD_PROIBIDAS


@pytest.fixture(scope="module")
def banco_analitico(tmp_path_factory):
    """Constrói uma única vez por módulo um banco DuckDB sintético completo (somente leitura)."""
    tmp_path = tmp_path_factory.mktemp("fase1_sql")
    fechamento_xlsx = tmp_path / "base_fechamento.xlsx"
    equipes_xlsx = tmp_path / "Valores__Igua.xlsx"
    banco = tmp_path / "analitico_fase1.duckdb"

    df_07 = pd.DataFrame(
        [
            {
                "id": "1",
                "data": "2026-07-10",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Confidencial Alpha",
                "endereco": "Rua Secreta 100",
                "bairro": "Centro",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "1001",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "matricula_unidade_comercial": "111222",
                "hidrometro": "HD-1001",
                "motivo_nao_execucao": None,
                "equipe": "SER108T",
                "ciclo": "2026-07-10",
                "capex": "0",
                "opex": "26.00",
                "asd": "0",
                "Valor Item": 26.00,
            },
            {
                "id": "2",
                "data": "2026-07-10",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Confidencial Beta",
                "endereco": "Rua Secreta 200",
                "bairro": "Centro",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "1002",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "matricula_unidade_comercial": "333444",
                "hidrometro": "HD-1002",
                "motivo_nao_execucao": None,
                "equipe": "SER108T",
                "ciclo": "2026-07-10",
                "capex": "0",
                "opex": "26.00",
                "asd": "0",
                "Valor Item": 26.00,
            },
            {
                "id": "3",
                "data": "2026-07-11",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Confidencial Gama",
                "endereco": "Rua Secreta 300",
                "bairro": "Atalaia",
                "cidade": "Aracaju",
                "tipo_atividade": "Religação",
                "ordem_servico": "1003",
                "descricao_servico": "513402 - RELIGAÇÃO CAVALETE",
                "matricula_unidade_comercial": "555666",
                "hidrometro": "HD-1003",
                "motivo_nao_execucao": None,
                "equipe": "SER108T",
                "ciclo": "2026-07-10",
                "capex": "270,50",
                "opex": "0",
                "asd": "10.00",
                "Valor Item": 28.00,
            },
            {
                "id": "4",
                "data": "2026-07-10",
                "status_atividade": "Não Concluído",
                "nome_morador": "Morador Confidencial Delta",
                "endereco": "Rua Secreta 400",
                "bairro": "Atalaia",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "1004",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "matricula_unidade_comercial": "777888",
                "hidrometro": "HD-1004",
                "motivo_nao_execucao": "Cliente ausente",
                "equipe": "SER109T",
                "ciclo": "2026-07-10",
                "capex": "0",
                "opex": "13.37",
                "asd": "0",
                "Valor Item": 13.37,
            },
            {
                "id": "5",
                "data": "2026-07-12",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Confidencial Epsilon",
                "endereco": "Rua Secreta 500",
                "bairro": "Marcos Freire",
                "cidade": "Nossa Senhora do Socorro",
                "tipo_atividade": "Corte Ramal",
                "ordem_servico": "1005",
                "descricao_servico": "514001 - CORTE RAMAL",
                "matricula_unidade_comercial": "999000",
                "hidrometro": "HD-1005",
                "motivo_nao_execucao": None,
                "equipe": "SER109T",
                "ciclo": "2026-07-10",
                "capex": "300.00",
                "opex": "0",
                "asd": "0",
                "Valor Item": 120.00,
            },
        ]
    )

    df_08 = pd.DataFrame(
        [
            {
                "id": "6",
                "data": "2026-08-15",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Confidencial Zeta",
                "endereco": "Av Secreta 600",
                "bairro": "Centro",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "2001",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "matricula_unidade_comercial": "121212",
                "hidrometro": "HD-2001",
                "motivo_nao_execucao": None,
                "equipe": "SER108T",
                "ciclo": "2026-08-10",
                "capex": "0",
                "opex": "26.00",
                "asd": "5.50",
                "Valor Item": 26.00,
            },
            {
                "id": "7",
                "data": "2026-08-16",
                "status_atividade": "Não Concluído",
                "nome_morador": "Morador Confidencial Eta",
                "endereco": "Av Secreta 700",
                "bairro": "Marcos Freire",
                "cidade": "Nossa Senhora do Socorro",
                "tipo_atividade": "Corte Ramal",
                "ordem_servico": "2002",
                "descricao_servico": "514001 - CORTE RAMAL",
                "matricula_unidade_comercial": "343434",
                "hidrometro": "HD-2002",
                "motivo_nao_execucao": "Imóvel fechado",
                "equipe": "SER109T",
                "ciclo": "2026-08-10",
                "capex": "0",
                "opex": "13.37",
                "asd": "0",
                "Valor Item": 13.37,
            },
            {
                "id": "8",
                "data": "2026-08-17",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Confidencial Theta",
                "endereco": "Av Secreta 800",
                "bairro": "Jardins",
                "cidade": "Aracaju",
                "tipo_atividade": "Religação",
                "ordem_servico": "2003",
                "descricao_servico": "513402 - RELIGAÇÃO CAVALETE",
                "matricula_unidade_comercial": "565656",
                "hidrometro": "HD-2003",
                "motivo_nao_execucao": None,
                "equipe": "SER999T",  # Sem cadastro -> aparece em vw_pendencias_cadastro
                "ciclo": "2026-08-10",
                "capex": "100.00",
                "opex": "0",
                "asd": "0",
                "Valor Item": 30.00,
            },
        ]
    )

    with pd.ExcelWriter(fechamento_xlsx, engine="openpyxl") as writer:
        df_07.to_excel(writer, sheet_name="07", index=False)
        df_08.to_excel(writer, sheet_name="8", index=False)

    df_toa = pd.DataFrame(
        [
            [108.0, "JOÃO DA MOTO", "ENCANADOR MOTO", "CORTE E RELIGAÇÃO", "ARACAJU", 500.0, "MOTO", ""],
            [109.0, "MARIA DO CARRO", "ENCANADOR CARRO", "CORTE E RELIGAÇÃO", "ARACAJU", 60.0, "CARRO", ""],
        ],
        columns=["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", "", ""],
    )
    with pd.ExcelWriter(equipes_xlsx, engine="openpyxl") as writer:
        df_toa.to_excel(writer, sheet_name="Códigos TOA", index=False)

    reconstruir_banco_completo(fechamento_xlsx, fonte_equipes=equipes_xlsx, caminho_banco=banco)
    return banco


# -----------------------------------------------------------------------------
# 1. Testes de Segurança: Comandos Destrutivos, DDL/DML e Injeções
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql_malicioso",
    [
        "",
        "   ",
        "INSERT INTO equipes (codigo_equipe_norm, codigo_equipe_original, colaborador) VALUES ('1','1','X')",
        "UPDATE equipes SET tipo_veiculo = 'Carro'",
        "DELETE FROM equipes",
        "DROP TABLE fechamento",
        "DROP VIEW vw_fechamento_enriquecido",
        "ALTER TABLE equipes ADD COLUMN x VARCHAR",
        "CREATE TABLE vazamento AS SELECT * FROM vw_fechamento_enriquecido",
        "TRUNCATE TABLE equipes",
        "COPY (SELECT * FROM vw_fechamento_enriquecido) TO 'vazamento.csv'",
        "ATTACH 'outro.duckdb' AS outro",
        "DETACH outro",
        "PRAGMA database_list",
        "SET enable_external_access = true",
        "CALL pragma_database_list()",
        "LOAD httpfs",
        "INSTALL httpfs",
        "EXPORT DATABASE '/tmp/dump'",
        "DESCRIBE fechamento",
        "SUMMARIZE vw_fechamento_enriquecido",
        "SHOW TABLES",
        "EXPLAIN SELECT * FROM vw_fechamento_enriquecido",
        "FROM fechamento",
        "TABLE fechamento",
        "SELECT 1; DROP TABLE fechamento",
        "SELECT 1 FROM vw_fechamento_enriquecido; SELECT 2 FROM equipes",
        "/* comentario */ DELETE FROM equipes",
        "-- comentario\nDROP TABLE fechamento",
        "SELECT $$bloco$$ FROM vw_fechamento_enriquecido",
        "SELECT 'string sem fechar FROM vw_fechamento_enriquecido",
        "/* comentario sem fechar SELECT 1 FROM vw_fechamento_enriquecido",
    ],
)
def test_bloqueia_comandos_destrutivos_e_administrativos(banco_analitico, sql_malicioso: str) -> None:
    with pytest.raises(ErroSegurancaSQL):
        validar_sql_analitico(sql_malicioso)

    res = consultar_sql_analitico_banco(banco_analitico, sql_malicioso)
    assert res["encontrado"] is False
    assert res["bloqueado_seguranca"] is True
    assert "erro" in res


# -----------------------------------------------------------------------------
# 2. Testes de Segurança: Blindagem LGPD, Whitelist de Objetos e I/O Externo
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql_lgpd_ou_externo",
    [
        "SELECT * FROM fechamento",
        "SELECT * FROM main.fechamento",
        'SELECT * FROM "fechamento"',
        "SELECT COUNT(*) FROM main.FECHAMENTO",
        "SELECT (SELECT COUNT(*) FROM fechamento) AS qtd FROM vw_fechamento_enriquecido",
        "SELECT ciclo FROM vw_fechamento_enriquecido UNION ALL SELECT ciclo FROM fechamento",
        "WITH x AS (SELECT * FROM fechamento) SELECT * FROM x",
        "WITH fechamento AS (SELECT * FROM vw_fechamento_enriquecido) SELECT * FROM fechamento",
        "WITH _interno AS (SELECT * FROM vw_fechamento_enriquecido) SELECT * FROM _interno",
        "SELECT * FROM _metadados_carga",
        "SELECT * FROM _schema_migrations",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM read_csv_auto('base_fechamento.xlsx')",
        "SELECT * FROM read_parquet('dados.parquet')",
        "SELECT * FROM 'base_fechamento.xlsx'",
        "SELECT * FROM query_table('fechamento')",
        "SELECT * FROM duckdb_tables()",
        "SELECT * FROM duckdb_views()",
        "SELECT * FROM pragma_table_info('fechamento')",
        "SELECT read_text('AGENTS.md')",
        "SELECT getenv('PATH')",
        "SELECT current_setting('access_mode')",
    ],
)
def test_bloqueia_acesso_tabela_fechamento_catalogo_e_arquivos_externos(
    banco_analitico, sql_lgpd_ou_externo: str
) -> None:
    with pytest.raises(ErroSegurancaSQL):
        validar_sql_analitico(sql_lgpd_ou_externo)

    res = consultar_sql_analitico_banco(banco_analitico, sql_lgpd_ou_externo)
    assert res["encontrado"] is False
    assert res["bloqueado_seguranca"] is True


@pytest.mark.parametrize("col_lgpd", sorted(COLUNAS_LGPD_PROIBIDAS))
def test_bloqueia_explicitamente_todas_as_9_colunas_lgpd(banco_analitico, col_lgpd: str) -> None:
    sql_select = f"SELECT {col_lgpd} FROM vw_fechamento_enriquecido LIMIT 5"
    sql_where = f"SELECT COUNT(*) FROM vw_fechamento_enriquecido WHERE {col_lgpd} IS NOT NULL"

    with pytest.raises(ErroSegurancaSQL, match="LGPD"):
        validar_sql_analitico(sql_select)
    with pytest.raises(ErroSegurancaSQL, match="LGPD"):
        validar_sql_analitico(sql_where)

    res = consultar_sql_analitico_banco(banco_analitico, sql_select)
    assert res["encontrado"] is False
    assert res["bloqueado_seguranca"] is True
    assert "LGPD" in res["erro"]


# -----------------------------------------------------------------------------
# 3. Controles Operacionais: LIMIT, Truncamento, Timeout, Markdown e Falso Positivo
# -----------------------------------------------------------------------------
def test_controles_limite_truncamento_cerca_markdown_e_desambiguacao(banco_analitico) -> None:
    banco = banco_analitico

    # 1. Cerca Markdown ```sql ... ``` + ';' final + literal contendo palavras reservadas sem falso positivo
    sql_com_cerca = """```sql
    SELECT id, ciclo, status_atividade
    FROM vw_fechamento_enriquecido
    WHERE COALESCE(motivo_nao_execucao_efetivo, '') <> 'DROP; DELETE; UPDATE'
    ORDER BY CAST(id AS INTEGER);
    ```"""
    res = consultar_sql_analitico_banco(banco, sql_com_cerca, limite_linhas=3)
    assert res["encontrado"] is True
    assert res["bloqueado_seguranca"] is False
    assert res["total_linhas_retornadas"] == 3
    assert res["truncado"] is True
    assert res["limite_aplicado"] == 3
    assert [r["id"] for r in res["linhas"]] == ["1", "2", "3"]
    assert res["duracao_ms"] >= 0

    # 2. Limite exagerado é automaticamente limitado a LIMITE_LINHAS_SQL_MAXIMO
    res_max = consultar_sql_analitico_banco(
        banco,
        "SELECT id FROM vw_fechamento_enriquecido ORDER BY CAST(id AS INTEGER)",
        limite_linhas=99999,
    )
    assert res_max["encontrado"] is True
    assert res_max["limite_aplicado"] == LIMITE_LINHAS_SQL_MAXIMO
    assert res_max["total_linhas_retornadas"] == 8
    assert res_max["truncado"] is False

    # 3. Desambiguação de colunas com mesmo nome no JOIN sem perda silenciosa
    res_join = consultar_sql_analitico_banco(
        banco,
        """
        SELECT v.cidade, e.cidade
        FROM vw_fechamento_enriquecido AS v
        JOIN equipes AS e ON v.codigo_equipe_norm = e.codigo_equipe_norm
        WHERE v.id = '5'
        """,
    )
    assert res_join["encontrado"] is True
    assert len(res_join["colunas"]) == 2
    assert len(set(res_join["colunas"])) == 2
    col_v, col_e = res_join["colunas"]
    assert res_join["linhas"][0][col_v] == "Nossa Senhora do Socorro"
    assert res_join["linhas"][0][col_e] == "ARACAJU"


def test_timeout_real_interrompe_consulta_pesada(banco_analitico) -> None:
    banco = banco_analitico
    # Força computação real por linha (hash SHA-256 em 8^8 = 16M+ combinações), impedindo
    # o otimizador do DuckDB de reduzir `COUNT(*)` para multiplicação de cardinalidades em O(1).
    sql_pesado = """
    WITH a AS (SELECT id FROM vw_fechamento_enriquecido),
         b AS (
             SELECT a1.id || '-' || a2.id || '-' || a3.id || '-' || a4.id AS chave
             FROM a a1 CROSS JOIN a a2 CROSS JOIN a a3 CROSS JOIN a a4
         )
    SELECT SUM(LENGTH(sha256(b1.chave || ':' || b2.chave))) AS total
    FROM b b1 CROSS JOIN b b2
    """
    res = consultar_sql_analitico_banco(banco, sql_pesado, timeout_segundos=0.05)
    assert res["encontrado"] is False
    assert res["timeout_excedido"] is True
    assert "tempo máximo" in res["erro"].lower()


def test_erro_coluna_inexistente_nao_quebra_e_nao_marca_seguranca(banco_analitico) -> None:
    banco = banco_analitico
    res = consultar_sql_analitico_banco(
        banco,
        "SELECT coluna_que_nao_existe FROM vw_fechamento_enriquecido",
    )
    assert res["encontrado"] is False
    assert res["bloqueado_seguranca"] is False
    assert "erro" in res


# -----------------------------------------------------------------------------
# 4. Consultas Cruzadas Reais de Negócio (Casos da Fase 1 no EVOLUCAO.md)
# -----------------------------------------------------------------------------
def test_consultas_cruzadas_reais_colaborador_capex_ticket_improdutividade_e_media_diaria(
    banco_analitico,
) -> None:
    banco = banco_analitico

    # Caso 1: Histórico individual de um colaborador ao longo dos ciclos (com ordenação cronológica)
    res_colab = consultar_sql_analitico_banco(
        banco,
        """
        SELECT
            ciclo,
            COUNT(DISTINCT CASE WHEN status_norm = 'concluido' THEN ordem_servico END) AS os_concluidas,
            ROUND(SUM(valor_final), 2) AS faturamento
        FROM vw_fechamento_enriquecido
        WHERE strip_accents(nome_equipe) ILIKE '%joao%'
        GROUP BY ciclo
        ORDER BY TRY_STRPTIME(ciclo, '%d/%m/%Y')
        """,
    )
    assert res_colab["encontrado"] is True
    assert res_colab["linhas"] == [
        {"ciclo": "10/07/2026", "os_concluidas": 3, "faturamento": 80.0},
        {"ciclo": "10/08/2026", "os_concluidas": 1, "faturamento": 26.0},
    ]

    # Caso 2: CAPEX, OPEX e ASD por ciclo (convertendo VARCHAR com vírgula ou ponto)
    res_capex = consultar_sql_analitico_banco(
        banco,
        """
        SELECT
            ciclo,
            ROUND(SUM(COALESCE(TRY_CAST(REPLACE(capex, ',', '.') AS DOUBLE), 0)), 2) AS total_capex,
            ROUND(SUM(COALESCE(TRY_CAST(REPLACE(opex, ',', '.') AS DOUBLE), 0)), 2) AS total_opex,
            ROUND(SUM(COALESCE(TRY_CAST(REPLACE(asd, ',', '.') AS DOUBLE), 0)), 2) AS total_asd
        FROM vw_fechamento_enriquecido
        GROUP BY ciclo
        ORDER BY TRY_STRPTIME(ciclo, '%d/%m/%Y')
        """,
    )
    assert res_capex["encontrado"] is True
    assert res_capex["linhas"] == [
        {"ciclo": "10/07/2026", "total_capex": 570.5, "total_opex": 65.37, "total_asd": 10.0},
        {"ciclo": "10/08/2026", "total_capex": 100.0, "total_opex": 39.37, "total_asd": 5.5},
    ]

    # Caso 3: Ticket médio por OS concluída cruzado por cidade
    res_ticket = consultar_sql_analitico_banco(
        banco,
        """
        SELECT
            cidade,
            COUNT(DISTINCT ordem_servico) AS os_concluidas,
            ROUND(SUM(valor_final), 2) AS faturamento_concluido,
            ROUND(SUM(valor_final) / COUNT(DISTINCT ordem_servico), 2) AS ticket_medio
        FROM vw_fechamento_enriquecido
        WHERE status_norm = 'concluido'
        GROUP BY cidade
        ORDER BY ticket_medio DESC
        """,
    )
    assert res_ticket["encontrado"] is True
    assert res_ticket["linhas"] == [
        {
            "cidade": "Nossa Senhora do Socorro",
            "os_concluidas": 1,
            "faturamento_concluido": 120.0,
            "ticket_medio": 120.0,
        },
        {
            "cidade": "Aracaju",
            "os_concluidas": 5,
            "faturamento_concluido": 136.0,
            "ticket_medio": 27.2,
        },
    ]

    # Caso 4: Taxa de improdutividade (Não Concluído) por tipo de veículo (Moto vs Carro)
    res_improd = consultar_sql_analitico_banco(
        banco,
        """
        SELECT
            tipo_veiculo,
            COUNT(*) AS total_atividades,
            SUM(CASE WHEN status_norm = 'nao concluido' THEN 1 ELSE 0 END) AS improdutivas,
            ROUND(
                100.0 * SUM(CASE WHEN status_norm = 'nao concluido' THEN 1 ELSE 0 END) / COUNT(*),
                2
            ) AS taxa_improdutividade_pct
        FROM vw_fechamento_enriquecido
        GROUP BY tipo_veiculo
        ORDER BY taxa_improdutividade_pct DESC
        """,
    )
    assert res_improd["encontrado"] is True
    por_veiculo = {r["tipo_veiculo"]: r for r in res_improd["linhas"]}
    assert por_veiculo["Carro"]["total_atividades"] == 3
    assert por_veiculo["Carro"]["improdutivas"] == 2
    assert por_veiculo["Carro"]["taxa_improdutividade_pct"] == 66.67
    assert por_veiculo["Moto"]["improdutivas"] == 0
    assert por_veiculo["Moto"]["taxa_improdutividade_pct"] == 0.0

    # Caso 5: Dias efetivamente trabalhados e média de OS concluídas por dia trabalhado
    res_diaria = consultar_sql_analitico_banco(
        banco,
        """
        WITH base_julho AS (
            SELECT nome_equipe, data_atividade, status_norm, ordem_servico
            FROM vw_fechamento_enriquecido
            WHERE ciclo = '10/07/2026'
        )
        SELECT
            nome_equipe,
            COUNT(DISTINCT data_atividade) AS dias_trabalhados,
            COUNT(DISTINCT CASE WHEN status_norm = 'concluido' THEN ordem_servico END) AS os_concluidas,
            ROUND(
                1.0 * COUNT(DISTINCT CASE WHEN status_norm = 'concluido' THEN ordem_servico END)
                / NULLIF(COUNT(DISTINCT data_atividade), 0),
                2
            ) AS media_os_por_dia
        FROM base_julho
        GROUP BY nome_equipe
        ORDER BY media_os_por_dia DESC
        """,
    )
    assert res_diaria["encontrado"] is True
    assert res_diaria["linhas"] == [
        {
            "nome_equipe": "JOÃO DA MOTO",
            "dias_trabalhados": 2,
            "os_concluidas": 3,
            "media_os_por_dia": 1.5,
        },
        {
            "nome_equipe": "MARIA DO CARRO",
            "dias_trabalhados": 2,
            "os_concluidas": 1,
            "media_os_por_dia": 0.5,
        },
    ]

    # Caso 6: Leitura permitida em `vw_pendencias_cadastro` e `servicos_valores`
    res_pend = consultar_sql_analitico_banco(
        banco,
        "SELECT tipo_pendencia, chave_norm, total_registros FROM vw_pendencias_cadastro",
    )
    assert res_pend["encontrado"] is True
    assert res_pend["linhas"][0]["chave_norm"] == "999"

    res_sv = consultar_sql_analitico_banco(
        banco,
        "SELECT codigo_servico, valor_concluido FROM servicos_valores ORDER BY codigo_servico",
    )
    assert res_sv["encontrado"] is True
    assert len(res_sv["linhas"]) == 3


# -----------------------------------------------------------------------------
# 5. Integração com `agente.py` (9 Ferramentas + Auditoria + Autocorreção LGPD)
# -----------------------------------------------------------------------------
def test_agente_mantem_ferramentas_deterministicas_e_adiciona_consultar_sql_analitico() -> None:
    nomes = [decl["name"] for decl in DECLARACOES_FERRAMENTAS]
    esperadas_deterministicas = [
        "obter_resumo_planilha",
        "listar_ciclos",
        "contar_operadores",
        "contar_os_ciclo",
        "avaliar_metas",
        "consultar_faturamento",
        "consultar_pendencias_cadastro",
        "consultar_tempos_e_sla",
        "consultar_ritmo_diario_equipes",
        "comparar_ciclos",
        "gerar_grafico",
        "gerar_grafico_dinamico",
    ]
    for nome in esperadas_deterministicas:
        assert nome in nomes
    assert "consultar_sql_analitico" in nomes
    assert len(nomes) == 13


def test_agente_executa_consultar_sql_analitico_bloqueia_lgpd_e_retorna_auditoria(
    banco_analitico,
) -> None:
    banco = banco_analitico

    class _FakeInteractionsSQL:
        """Simula 1ª tentativa bloqueada por LGPD e 2ª tentativa válida na view segura."""

        def __init__(self) -> None:
            self.chamadas: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> Any:
            self.chamadas.append(kwargs)
            if len(self.chamadas) == 1:
                return SimpleNamespace(
                    id="int_sql_1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="fc_sql_1",
                            name="consultar_sql_analitico",
                            arguments={"sql": "SELECT nome_morador FROM fechamento LIMIT 5"},
                        )
                    ],
                    output_text=None,
                )
            if len(self.chamadas) == 2:
                return SimpleNamespace(
                    id="int_sql_2",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="fc_sql_2",
                            name="consultar_sql_analitico",
                            arguments={
                                "sql": (
                                    "SELECT tipo_veiculo, ROUND(SUM(valor_final), 2) AS total "
                                    "FROM vw_fechamento_enriquecido GROUP BY tipo_veiculo ORDER BY total DESC"
                                )
                            },
                        )
                    ],
                    output_text=None,
                )
            return SimpleNamespace(
                id="int_sql_3",
                steps=[],
                output_text="Os dados pessoais são protegidos por LGPD. Por veículo: Carro R$ 146,74 e Moto R$ 136,00.",
            )

    fake_interactions = _FakeInteractionsSQL()
    fake_client = SimpleNamespace(interactions=fake_interactions)

    resposta = perguntar_ao_agente(
        pergunta="Qual o faturamento por tipo de veículo?",
        caminho_banco=banco,
        config=config_padrao(),
        client=fake_client,
    )

    assert len(resposta.ferramentas_usadas) == 2
    # 1ª chamada: bloqueada por segurança/LGPD
    primeira = resposta.ferramentas_usadas[0]
    assert primeira.nome == "consultar_sql_analitico"
    assert primeira.erro is True
    assert primeira.resultado["bloqueado_seguranca"] is True

    # 2ª chamada: executada com sucesso sobre vw_fechamento_enriquecido
    segunda = resposta.ferramentas_usadas[1]
    assert segunda.nome == "consultar_sql_analitico"
    assert segunda.erro is False
    assert segunda.resultado["encontrado"] is True
    assert "vw_fechamento_enriquecido" in segunda.resultado["sql_executado"]
    por_veic = {r["tipo_veiculo"]: r["total"] for r in segunda.resultado["linhas"]}
    assert por_veic == {"Carro": 146.74, "Moto": 136.0}

    # Confirma que ZERO dados pessoais de moradores trafegaram para a API do LLM
    todo_payload = json.dumps([c["input"] for c in fake_interactions.chamadas], ensure_ascii=False)
    assert "Morador Confidencial" not in todo_payload
    assert "Rua Secreta" not in todo_payload
    assert "HD-1001" not in todo_payload
