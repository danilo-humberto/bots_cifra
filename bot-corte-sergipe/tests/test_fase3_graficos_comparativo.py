"""Testes automatizados da Fase 3: Gráficos Dinâmicos, Comparativo de Ciclos e Atalhos Executivos.

Cobre:
- Análise comparativa direta entre dois ciclos (`comparar_ciclos_banco`):
  - Detecção automática dos dois ciclos mais recentes e resolução por linguagem natural.
  - Cálculo exato de variação de OS, faturamento, ticket médio, improdutividade (em p.p.),
    SLA, recorte Moto vs. Carro e variação de motivos de não execução.
  - Rankings de maiores altas e maiores quedas (produção, faturamento e improdutividade)
    com separação justa entre equipes ativas nos dois ciclos, novas e ausentes.
  - Edge cases (ciclo único, ciclos iguais, veículo inválido, divisão por zero) e blindagem LGPD.
- Gráfico comparativo divergente (`comparativo_ciclos`) em produção e faturamento.
- Geração de gráficos dinâmicos via SQL seguro (`gerar_grafico_dinamico_sql`):
  - `barras`, `barras_horizontais`, `linhas` (série única e multi-séries), `dispersao`
    (com `coluna_cor` e `coluna_rotulo`, valores negativos e aliases com caracteres especiais).
  - Validações de erro (colunas ausentes, eixo não numérico, retorno vazio) e bloqueio
    estrito de segurança/LGPD (tabela `fechamento`, colunas sensíveis, DML/DDL, `read_csv`).
- Integração ponta a ponta com `agente.py` (Function Calling mockado) e atalhos executivos.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from core.agente import montar_atalhos_executivos, perguntar_ao_agente
from dominio.corte.banco import (
    comparar_ciclos_banco,
    reconstruir_banco_completo,
)
from core.config import config_padrao
from dominio.corte.graficos import (
    construir_grafico_altair,
    gerar_especificacao_grafico,
    gerar_grafico_dinamico_sql,
)


@pytest.fixture(scope="module")
def banco_fase3(tmp_path_factory):
    """Cria base sintética realista (1x por módulo) com 2 ciclos (09 e 10/2026) para validar Fase 3.

    Cenário desenhado para validação matemática exata:
    - Ciclo 10/09/2026 (base):
      * JOÃO SUBIU (SER101T, Moto): 2 Concluídas (R$ 52) + 2 Não Concluídas (R$ 26,74, Cliente ausente) -> 4 reg, 50% improd.
      * MARIA CAIU (SER102T, Moto): 5 Concluídas (R$ 130) + 1 Não Concluída (R$ 13,37, Acesso bloqueado) -> 6 reg, 16.67% improd.
      * CARLOS CARRO (SER103T, Carro): 2 Concluídas (R$ 100) -> 2 reg, 0% improd.
      * PEDRO SAIU (SER104T, Moto): 3 Concluídas (R$ 78) -> só existe em 09/2026!
      Total 09/2026: 15 reg, 12 OS concluídas, 3 não concluídas (20.0% improd.), R$ 400,11.

    - Ciclo 10/10/2026 (comparado):
      * JOÃO SUBIU (SER101T, Moto): 6 Concluídas (R$ 156) + 1 Não Concluída (R$ 13,37, Cliente ausente) -> 7 reg, 14.29% improd.
        -> delta_os = +4, delta_valor = +90.63, delta_improd_pp = -35.71 p.p.
      * MARIA CAIU (SER102T, Moto): 2 Concluídas (R$ 52) + 3 Não Concluídas (R$ 40,11, Acesso bloqueado) -> 5 reg, 60.0% improd.
        -> delta_os = -3, delta_valor = -51.26, delta_improd_pp = +43.33 p.p.
      * CARLOS CARRO (SER103T, Carro): 3 Concluídas (R$ 150) -> 3 reg, 0% improd.
        -> delta_os = +1, delta_valor = +50.00, delta_improd_pp = 0.0 p.p.
      * ANA NOVA (SER105T, Moto): 4 Concluídas (R$ 104) -> só existe em 10/2026!
      Total 10/2026: 19 reg, 15 OS concluídas, 4 não concluídas (21.05% improd.), R$ 515,48.
    """
    tmp_path = tmp_path_factory.mktemp("fase3")
    fechamento_xlsx = tmp_path / "base_fase3.xlsx"
    equipes_xlsx = tmp_path / "equipes_fase3.xlsx"

    os_seq = 5000

    def _linha(
        *,
        ciclo: str,
        data: str,
        equipe: str,
        status: str,
        valor: float,
        motivo: str | None = None,
        servico: str = "513902 - SUSPENSÃO CAVALETE",
        cidade: str = "Aracaju",
        capex: str | None = None,
        opex: str | None = None,
    ) -> dict[str, Any]:
        nonlocal os_seq
        os_seq += 1
        return {
            "id": str(os_seq),
            "data": data,
            "status_atividade": status,
            "nome_morador": f"Morador Sigiloso {os_seq}",
            "endereco": f"Rua Secreta {os_seq}",
            "bairro": "Centro",
            "cidade": cidade,
            "inicio_fim": "09:00 - 09:10",
            "inicio_sla": f"{data} 08:00:00",
            "fim_sla": f"{data} 18:00:00",
            "duracao": "00:10",
            "tempo_deslocamento": "00:05",
            "tipo_atividade": "Suspensão",
            "ordem_servico": str(os_seq),
            "descricao_servico": servico,
            "matricula_unidade_comercial": str(80000 + os_seq),
            "hidrometro": f"HID-{os_seq}",
            "motivo_nao_execucao": motivo,
            "equipe": equipe,
            "ciclo": ciclo,
            "capex": capex,
            "opex": opex,
            "Valor Item": valor,
        }

    linhas_09: list[dict[str, Any]] = []
    # JOÃO SUBIU em 09: 2 conc (2 dias) + 2 nao conc
    for d in ("10/09/2026", "11/09/2026"):
        linhas_09.append(_linha(ciclo="10/09/2026", data=d, equipe="SER101T", status="Concluído", valor=26.0, capex="OPEX"))
        linhas_09.append(_linha(ciclo="10/09/2026", data=d, equipe="SER101T", status="Não Concluído", valor=13.37, motivo="Cliente ausente", capex="OPEX"))
    # MARIA CAIU em 09: 5 conc (3 dias) + 1 nao conc
    for idx, d in enumerate(("10/09/2026", "10/09/2026", "11/09/2026", "11/09/2026", "12/09/2026")):
        linhas_09.append(_linha(ciclo="10/09/2026", data=d, equipe="SER102T", status="Concluído", valor=26.0, capex="CAPEX" if idx < 2 else "OPEX"))
    linhas_09.append(_linha(ciclo="10/09/2026", data="12/09/2026", equipe="SER102T", status="Não Concluído", valor=13.37, motivo="Acesso bloqueado", capex="OPEX"))
    # CARLOS CARRO em 09: 2 conc (2 dias)
    for d in ("10/09/2026", "11/09/2026"):
        linhas_09.append(_linha(ciclo="10/09/2026", data=d, equipe="SER103T", status="Concluído", valor=50.0, servico="513402 - RELIGAÇÃO CAVALETE", cidade="São Cristóvão", capex="CAPEX"))
    # PEDRO SAIU em 09: 3 conc (2 dias)
    for d in ("10/09/2026", "11/09/2026", "11/09/2026"):
        linhas_09.append(_linha(ciclo="10/09/2026", data=d, equipe="SER104T", status="Concluído", valor=26.0, capex="OPEX"))

    linhas_10: list[dict[str, Any]] = []
    # JOÃO SUBIU em 10: 6 conc (3 dias) + 1 nao conc
    for d in ("12/10/2026", "12/10/2026", "13/10/2026", "13/10/2026", "14/10/2026", "14/10/2026"):
        linhas_10.append(_linha(ciclo="10/10/2026", data=d, equipe="SER101T", status="Concluído", valor=26.0, capex="0", opex="26.0"))
    linhas_10.append(_linha(ciclo="10/10/2026", data="14/10/2026", equipe="SER101T", status="Não Concluído", valor=13.37, motivo="Cliente ausente", capex="0", opex="13.37"))
    # MARIA CAIU em 10: 2 conc (2 dias) + 3 nao conc
    for d in ("12/10/2026", "13/10/2026"):
        linhas_10.append(_linha(ciclo="10/10/2026", data=d, equipe="SER102T", status="Concluído", valor=26.0, capex="26.0", opex="0"))
    for d in ("12/10/2026", "13/10/2026", "14/10/2026"):
        linhas_10.append(_linha(ciclo="10/10/2026", data=d, equipe="SER102T", status="Não Concluído", valor=13.37, motivo="Acesso bloqueado", capex="0", opex="13.37"))
    # CARLOS CARRO em 10: 3 conc (3 dias)
    for d in ("12/10/2026", "13/10/2026", "14/10/2026"):
        linhas_10.append(_linha(ciclo="10/10/2026", data=d, equipe="SER103T", status="Concluído", valor=50.0, servico="513402 - RELIGAÇÃO CAVALETE", cidade="São Cristóvão", capex="50.0", opex="0"))
    # ANA NOVA em 10: 4 conc (2 dias)
    for d in ("12/10/2026", "12/10/2026", "13/10/2026", "13/10/2026"):
        linhas_10.append(_linha(ciclo="10/10/2026", data=d, equipe="SER105T", status="Concluído", valor=26.0, capex="0", opex="26.0"))

    with pd.ExcelWriter(fechamento_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(linhas_09).to_excel(writer, sheet_name="9", index=False)
        pd.DataFrame(linhas_10).to_excel(writer, sheet_name="10", index=False)

    df_eq = pd.DataFrame(
        [
            ["101", "JOÃO SUBIU", "AGENTE CORTE", "IGUÁ", "ARACAJU", 500, "MOTO", "01/09/2026"],
            ["102", "MARIA CAIU", "AGENTE CORTE", "IGUÁ", "ARACAJU", 500, "MOTO", "01/09/2026"],
            ["103", "CARLOS CARRO", "ENCANADOR", "IGUÁ", "SÃO CRISTÓVÃO", 60, "CARRO", "01/09/2026"],
            ["104", "PEDRO SAIU", "AGENTE CORTE", "IGUÁ", "ARACAJU", 500, "MOTO", "01/09/2026"],
            ["105", "ANA NOVA", "AGENTE CORTE", "IGUÁ", "ARACAJU", 500, "MOTO", "01/10/2026"],
        ],
        columns=["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", None, None],
    )
    with pd.ExcelWriter(equipes_xlsx, engine="openpyxl") as writer:
        df_eq.to_excel(writer, sheet_name="Códigos TOA", index=False)

    banco_path = tmp_path / "fase3.duckdb"
    reconstruir_banco_completo(
        fechamento_xlsx,
        fonte_equipes=equipes_xlsx,
        caminho_banco=banco_path,
    )
    return banco_path


# -----------------------------------------------------------------------------
# 1. Testes da Análise Comparativa entre Dois Ciclos (`comparar_ciclos_banco`)
# -----------------------------------------------------------------------------
def test_comparar_ciclos_automatico_e_calculos_exatos(banco_fase3) -> None:
    banco = banco_fase3

    res = comparar_ciclos_banco(banco, top_n=10)
    assert res["encontrado"] is True
    assert res["ciclo_base"] == "10/09/2026"
    assert res["ciclo_comparado"] == "10/10/2026"

    # KPIs Gerais
    base = res["resumo_geral"]["base"]
    comp = res["resumo_geral"]["comparado"]
    var = res["resumo_geral"]["variacao"]

    assert base["os_realizadas"] == 12
    assert comp["os_realizadas"] == 15
    assert var["delta_os"] == 3
    assert var["variacao_os_pct"] == 25.0

    assert base["valor_total"] == 400.11
    assert comp["valor_total"] == 515.48
    assert var["delta_valor_total"] == 115.37

    assert base["taxa_improdutividade_pct"] == 20.0
    assert comp["taxa_improdutividade_pct"] == 21.05
    assert var["delta_taxa_improdutividade_pp"] == 1.05

    # Separação justa de presença das equipes
    assert res["resumo_equipes"] == {
        "total_equipes_unicas_periodo": 5,
        "equipes_em_ambos_ciclos": 3,
        "equipes_novas_no_comparado": 1,
        "equipes_ausentes_no_comparado": 1,
    }
    assert [e["equipe"] for e in res["equipes_novas"]] == ["ANA NOVA"]
    assert [e["equipe"] for e in res["equipes_ausentes_no_comparado"]] == ["PEDRO SAIU"]

    # Altas e quedas de produção (entre equipes ativas nos dois ciclos)
    assert [e["equipe"] for e in res["maiores_altas_producao"]] == ["JOÃO SUBIU", "CARLOS CARRO"]
    assert res["maiores_altas_producao"][0]["delta_os"] == 4
    assert res["maiores_altas_producao"][0]["delta_valor"] == 90.63

    assert [e["equipe"] for e in res["maiores_quedas_producao"]] == ["MARIA CAIU"]
    assert res["maiores_quedas_producao"][0]["delta_os"] == -3
    assert res["maiores_quedas_producao"][0]["delta_valor"] == -51.26

    # Variação de improdutividade por equipe (p.p.)
    assert res["maiores_altas_improdutividade"][0]["equipe"] == "MARIA CAIU"
    assert res["maiores_altas_improdutividade"][0]["delta_improdutividade_pp"] == 43.33
    assert res["maiores_reducoes_improdutividade"][0]["equipe"] == "JOÃO SUBIU"
    assert res["maiores_reducoes_improdutividade"][0]["delta_improdutividade_pp"] == -35.71

    # Motivos de não execução: Acesso bloqueado subiu +2 (1 -> 3), Cliente ausente caiu -1 (2 -> 1)
    motivos = {m["motivo"]: m for m in res["variacao_motivos_nao_execucao"]}
    assert motivos["Acesso bloqueado"]["delta_qtd"] == 2
    assert motivos["Cliente ausente"]["delta_qtd"] == -1

    # Recorte por tipo de veículo
    por_veic = {v["tipo_veiculo"]: v for v in res["por_tipo_veiculo"]}
    assert por_veic["Carro"]["delta_os"] == 1
    assert por_veic["Moto"]["delta_os"] == 2

    # Nenhum dado pessoal (LGPD) pode aparecer no retorno
    texto_json = json.dumps(res, ensure_ascii=False)
    assert "Morador Sigiloso" not in texto_json
    assert "Rua Secreta" not in texto_json


def test_comparar_ciclos_filtros_linguagem_natural_e_edge_cases(banco_fase3) -> None:
    banco = banco_fase3

    # Resolução por linguagem natural + filtro de veículo
    res_carro = comparar_ciclos_banco(
        banco,
        ciclo_base="setembro de 2026",
        ciclo_comparado="outubro de 2026",
        tipo_veiculo="Carro",
    )
    assert res_carro["encontrado"] is True
    assert res_carro["tipo_veiculo_filtro"] == "Carro"
    assert res_carro["resumo_geral"]["base"]["os_realizadas"] == 2
    assert res_carro["resumo_geral"]["comparado"]["os_realizadas"] == 3

    # Inferência de base a partir de um único ciclo informado
    res_inf = comparar_ciclos_banco(banco, ciclo_comparado="outubro de 2026")
    assert res_inf["encontrado"] is True
    assert res_inf["ciclo_base"] == "10/09/2026"
    assert res_inf["ciclo_comparado"] == "10/10/2026"

    # Incluindo equipes novas/ausentes nos rankings quando solicitado
    res_todos = comparar_ciclos_banco(banco, apenas_equipes_em_ambos_ciclos=False)
    assert "ANA NOVA" in [e["equipe"] for e in res_todos["maiores_altas_producao"]]
    assert "PEDRO SAIU" in [e["equipe"] for e in res_todos["maiores_quedas_producao"]]
    ana = next(e for e in res_todos["maiores_altas_producao"] if e["equipe"] == "ANA NOVA")
    assert ana["variacao_os_pct"] is None  # base 0 -> sem divisão por zero

    # Ciclos iguais -> erro limpo
    res_igual = comparar_ciclos_banco(banco, ciclo_base="10/10/2026", ciclo_comparado="outubro de 2026")
    assert res_igual["encontrado"] is False
    assert "mesmo ciclo" in res_igual["erro"].lower()

    # Veículo inválido -> erro limpo
    res_veic_inv = comparar_ciclos_banco(banco, tipo_veiculo="Caminhao")
    assert res_veic_inv["encontrado"] is False
    assert "inválido" in res_veic_inv["erro"].lower()


def test_comparar_ciclos_banco_com_apenas_um_ciclo(tmp_path) -> None:
    df_unico = pd.DataFrame(
        [
            {
                "equipe": "SER101T",
                "ciclo": "10/10/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "1",
                "Valor Item": 26.0,
            }
        ]
    )
    xlsx = tmp_path / "unico.xlsx"
    banco = tmp_path / "unico.duckdb"
    df_unico.to_excel(xlsx, index=False, engine="openpyxl")
    reconstruir_banco_completo(xlsx, caminho_banco=banco)

    res = comparar_ciclos_banco(banco)
    assert res["encontrado"] is False
    assert "pelo menos 2 ciclos" in res["erro"].lower()


# -----------------------------------------------------------------------------
# 2. Testes do Gráfico Comparativo Divergente (`comparativo_ciclos`)
# -----------------------------------------------------------------------------
def test_grafico_comparativo_ciclos_producao_e_faturamento(banco_fase3) -> None:
    banco = banco_fase3
    cfg = config_padrao()

    for metrica in ("producao", "faturamento"):
        payload, spec = gerar_especificacao_grafico(
            tipo="comparativo_ciclos",
            config=cfg,
            caminho_banco=banco,
            metrica_comparativo=metrica,
            top_n=5,
        )
        assert payload["gerado"] is True, payload
        assert spec is not None
        assert spec.tipo == "comparativo_ciclos"
        assert any(d["direcao"] == "Alta" for d in spec.dados)
        assert any(d["direcao"] == "Queda" for d in spec.dados)

        vl = construir_grafico_altair(spec).to_dict()
        assert "layer" in vl
        assert len(vl["layer"]) >= 3  # barras + linha zero + rótulos pos/neg


# -----------------------------------------------------------------------------
# 3. Testes de Gráficos Dinâmicos via SQL Seguro (`gerar_grafico_dinamico_sql`)
# -----------------------------------------------------------------------------
def test_grafico_dinamico_barras_horizontais_linhas_e_dispersao(banco_fase3) -> None:
    banco = banco_fase3

    # A. Barras verticais agrupadas (CAPEX vs OPEX por ciclo — tratando rótulo e número!)
    sql_capex_opex = """
    WITH base_fin AS (
        SELECT
            ciclo,
            CASE WHEN UPPER(TRIM(capex)) = 'CAPEX' THEN valor_final
                 ELSE COALESCE(TRY_CAST(REPLACE(capex, ',', '.') AS DOUBLE), 0) END AS v_capex,
            CASE WHEN UPPER(TRIM(capex)) = 'OPEX' THEN valor_final
                 ELSE COALESCE(TRY_CAST(REPLACE(opex, ',', '.') AS DOUBLE), 0) END AS v_opex
        FROM vw_fechamento_enriquecido
    )
    SELECT ciclo, 'CAPEX' AS categoria, ROUND(SUM(v_capex), 2) AS faturamento
    FROM base_fin GROUP BY ciclo
    UNION ALL
    SELECT ciclo, 'OPEX' AS categoria, ROUND(SUM(v_opex), 2) AS faturamento
    FROM base_fin GROUP BY ciclo
    ORDER BY TRY_STRPTIME(ciclo, '%d/%m/%Y'), categoria
    """
    p_bar, s_bar = gerar_grafico_dinamico_sql(
        banco,
        sql=sql_capex_opex,
        tipo_grafico="barras",
        titulo="Faturamento CAPEX vs OPEX por Ciclo",
        coluna_x="ciclo",
        coluna_y="faturamento",
        coluna_cor="categoria",
        formato_y="moeda",
    )
    assert p_bar["gerado"] is True, p_bar
    assert s_bar is not None
    assert len(s_bar.dados) == 4
    assert "layer" in construir_grafico_altair(s_bar).to_dict()

    # B. Barras horizontais com valores negativos + ordenação + alias com caractere especial
    sql_delta = """
    SELECT
        nome_equipe AS "equipe.nome",
        SUM(CASE WHEN ciclo = '10/10/2026' AND status_norm = 'concluido' THEN 1 ELSE 0 END)
        - SUM(CASE WHEN ciclo = '10/09/2026' AND status_norm = 'concluido' THEN 1 ELSE 0 END) AS "variacao (OS)",
        MIN(tipo_veiculo) AS tipo_veiculo
    FROM vw_fechamento_enriquecido
    GROUP BY nome_equipe
    """
    p_bh, s_bh = gerar_grafico_dinamico_sql(
        banco,
        sql=sql_delta,
        tipo_grafico="barras_horizontais",
        titulo="Variação de OS por Equipe",
        coluna_x="equipe.nome",
        coluna_y="variacao (OS)",
        coluna_cor="tipo_veiculo",
        ordenar_por_y=True,
    )
    assert p_bh["gerado"] is True, p_bh
    assert s_bh is not None
    vals_y = [d["variacao (OS)"] for d in s_bh.dados]
    assert vals_y == sorted(vals_y, reverse=True)
    assert min(vals_y) < 0 and max(vals_y) > 0
    assert "layer" in construir_grafico_altair(s_bh).to_dict()

    # C. Linhas (multi-séries por tipo de veículo ao longo dos ciclos)
    sql_linhas = """
    SELECT
        ciclo,
        tipo_veiculo,
        ROUND(SUM(valor_final), 2) AS faturamento
    FROM vw_fechamento_enriquecido
    GROUP BY ciclo, tipo_veiculo
    ORDER BY TRY_STRPTIME(ciclo, '%d/%m/%Y'), tipo_veiculo
    """
    p_lin, s_lin = gerar_grafico_dinamico_sql(
        banco,
        sql=sql_linhas,
        tipo_grafico="linhas",
        titulo="Evolução do Faturamento por Veículo",
        coluna_x="ciclo",
        coluna_y="faturamento",
        coluna_cor="tipo_veiculo",
        formato_y="moeda",
    )
    assert p_lin["gerado"] is True, p_lin
    assert s_lin is not None
    assert "layer" in construir_grafico_altair(s_lin).to_dict()

    # D. Dispersão (dias trabalhados vs OS concluídas com cor e rótulo)
    sql_scatter = """
    SELECT
        nome_equipe,
        MIN(tipo_veiculo) AS tipo_veiculo,
        COUNT(DISTINCT data_atividade) AS dias_trabalhados,
        COUNT(DISTINCT CASE WHEN status_norm = 'concluido' THEN ordem_servico END) AS os_concluidas,
        ROUND(SUM(valor_final), 2) AS faturamento
    FROM vw_fechamento_enriquecido
    WHERE ciclo = '10/10/2026'
    GROUP BY nome_equipe
    """
    p_sc, s_sc = gerar_grafico_dinamico_sql(
        banco,
        sql=sql_scatter,
        tipo_grafico="dispersao",
        titulo="Dispersão: Dias Trabalhados × OS Concluídas",
        coluna_x="dias_trabalhados",
        coluna_y="os_concluidas",
        coluna_cor="tipo_veiculo",
        coluna_rotulo="nome_equipe",
        titulo_x="Dias Trabalhados",
        titulo_y="OS Concluídas",
    )
    assert p_sc["gerado"] is True, p_sc
    assert s_sc is not None
    assert p_sc["resumo_estatistico"]["total_pontos"] == 4
    assert "layer" in construir_grafico_altair(s_sc).to_dict()


def test_grafico_dinamico_bloqueia_seguranca_lgpd_e_valida_colunas(banco_fase3) -> None:
    banco = banco_fase3

    # 1. Bloqueio LGPD: acesso direto à tabela `fechamento`
    p_lgpd, s_lgpd = gerar_grafico_dinamico_sql(
        banco,
        sql="SELECT nome_morador, COUNT(*) AS qtd FROM fechamento GROUP BY 1",
        tipo_grafico="barras",
        titulo="Tentativa LGPD",
        coluna_x="nome_morador",
        coluna_y="qtd",
    )
    assert p_lgpd["gerado"] is False
    assert p_lgpd["bloqueado_seguranca"] is True
    assert s_lgpd is None

    # 2. Bloqueio de escrita / comando destrutivo
    p_del, s_del = gerar_grafico_dinamico_sql(
        banco,
        sql="DELETE FROM equipes",
        tipo_grafico="barras",
        titulo="Tentativa DML",
        coluna_x="a",
        coluna_y="b",
    )
    assert p_del["gerado"] is False
    assert p_del["bloqueado_seguranca"] is True
    assert s_del is None

    # 3. Bloqueio de função externa (`read_csv`)
    p_ext, s_ext = gerar_grafico_dinamico_sql(
        banco,
        sql="SELECT * FROM read_csv('qualquer.csv')",
        tipo_grafico="barras",
        titulo="Tentativa Externa",
        coluna_x="a",
        coluna_y="b",
    )
    assert p_ext["gerado"] is False
    assert p_ext["bloqueado_seguranca"] is True
    assert s_ext is None

    # 4. Coluna inexistente
    p_col, s_col = gerar_grafico_dinamico_sql(
        banco,
        sql="SELECT ciclo, COUNT(*) AS qtd FROM vw_fechamento_enriquecido GROUP BY ciclo",
        tipo_grafico="barras",
        titulo="Coluna errada",
        coluna_x="ciclo",
        coluna_y="coluna_que_nao_existe",
    )
    assert p_col["gerado"] is False
    assert s_col is None
    assert "não encontrada" in p_col["erro"].lower()

    # 5. Dispersão com X não numérico
    p_sc_err, s_sc_err = gerar_grafico_dinamico_sql(
        banco,
        sql="SELECT cidade, COUNT(*) AS qtd FROM vw_fechamento_enriquecido GROUP BY cidade",
        tipo_grafico="dispersao",
        titulo="X texto",
        coluna_x="cidade",
        coluna_y="qtd",
    )
    assert p_sc_err["gerado"] is False
    assert s_sc_err is None
    assert "numéricos" in p_sc_err["erro"].lower()

    # 6. Tipo de gráfico inválido
    p_tipo, s_tipo = gerar_grafico_dinamico_sql(
        banco,
        sql="SELECT ciclo, COUNT(*) AS qtd FROM vw_fechamento_enriquecido GROUP BY ciclo",
        tipo_grafico="pizza_3d",
        titulo="Inválido",
        coluna_x="ciclo",
        coluna_y="qtd",
    )
    assert p_tipo["gerado"] is False
    assert s_tipo is None


# -----------------------------------------------------------------------------
# 4. Integração com `agente.py` (Function Calling) e Atalhos Executivos
# -----------------------------------------------------------------------------
def test_agente_executa_comparar_ciclos_e_grafico_dinamico(banco_fase3) -> None:
    banco = banco_fase3

    class _FakeInteractionsFase3:
        def __init__(self) -> None:
            self.chamadas: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> Any:
            self.chamadas.append(kwargs)
            if len(self.chamadas) == 1:
                return SimpleNamespace(
                    id="int_f3_1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="call_comp",
                            name="comparar_ciclos",
                            arguments={"top_n": 5},
                        ),
                        SimpleNamespace(
                            type="function_call",
                            id="call_dyn",
                            name="gerar_grafico_dinamico",
                            arguments={
                                "sql": (
                                    "SELECT cidade, COUNT(DISTINCT CASE WHEN status_norm = 'concluido' "
                                    "THEN ordem_servico END) AS os_concluidas "
                                    "FROM vw_fechamento_enriquecido GROUP BY cidade ORDER BY os_concluidas DESC"
                                ),
                                "tipo_grafico": "barras",
                                "titulo": "OS Concluídas por Cidade",
                                "coluna_x": "cidade",
                                "coluna_y": "os_concluidas",
                            },
                        ),
                    ],
                    output_text=None,
                )
            return SimpleNamespace(
                id="int_f3_2",
                steps=[],
                output_text="Comparativo concluído com gráfico dinâmico gerado!",
            )

    fake_interactions = _FakeInteractionsFase3()
    fake_client = SimpleNamespace(interactions=fake_interactions)

    resposta = perguntar_ao_agente(
        pergunta="Compare os últimos dois ciclos e gere um gráfico dinâmico por cidade",
        caminho_banco=banco,
        config=config_padrao(),
        client=fake_client,
    )

    assert len(resposta.ferramentas_usadas) == 2
    assert resposta.ferramentas_usadas[0].nome == "comparar_ciclos"
    assert resposta.ferramentas_usadas[0].erro is False
    assert resposta.ferramentas_usadas[0].resultado["resumo_geral"]["variacao"]["delta_os"] == 3

    assert resposta.ferramentas_usadas[1].nome == "gerar_grafico_dinamico"
    assert resposta.ferramentas_usadas[1].erro is False
    assert len(resposta.graficos) == 1
    assert resposta.graficos[0].tipo == "dinamico"
    assert "layer" in construir_grafico_altair(resposta.graficos[0]).to_dict()

    # Confirma zero dados LGPD enviados de volta à API do modelo
    payload_segunda = json.dumps(fake_interactions.chamadas[1]["input"], ensure_ascii=False)
    assert "Morador Sigiloso" not in payload_segunda
    assert "Rua Secreta" not in payload_segunda


def test_agente_sinaliza_erro_quando_grafico_dinamico_viola_lgpd(banco_fase3) -> None:
    banco = banco_fase3

    class _FakeInteractionsBloqueio:
        def __init__(self) -> None:
            self.chamadas: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> Any:
            self.chamadas.append(kwargs)
            if len(self.chamadas) == 1:
                return SimpleNamespace(
                    id="int_blk_1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="call_blk",
                            name="gerar_grafico_dinamico",
                            arguments={
                                "sql": "SELECT nome_morador, COUNT(*) AS qtd FROM fechamento GROUP BY 1",
                                "tipo_grafico": "barras",
                                "titulo": "Proibido",
                                "coluna_x": "nome_morador",
                                "coluna_y": "qtd",
                            },
                        )
                    ],
                    output_text=None,
                )
            return SimpleNamespace(
                id="int_blk_2",
                steps=[],
                output_text="Dados pessoais de moradores são protegidos pela LGPD.",
            )

    fake_interactions = _FakeInteractionsBloqueio()
    resposta = perguntar_ao_agente(
        pergunta="Plote dados dos moradores",
        caminho_banco=banco,
        config=config_padrao(),
        client=SimpleNamespace(interactions=fake_interactions),
    )

    assert len(resposta.graficos) == 0
    assert resposta.ferramentas_usadas[0].erro is True
    assert resposta.ferramentas_usadas[0].resultado["bloqueado_seguranca"] is True
    assert fake_interactions.chamadas[1]["input"][0]["is_error"] is True


def test_atalhos_executivos_com_multiplos_e_unico_ciclo() -> None:
    exec_multi, vis_multi = montar_atalhos_executivos(["10/09/2026", "10/10/2026"])
    assert len(exec_multi) == 4
    assert len(vis_multi) == 4
    rotulos = " ".join(a["rotulo"] for a in exec_multi).lower()
    assert "resumo executivo" in rotulos
    assert "quedas de produção" in rotulos
    assert "capex vs opex" in rotulos
    assert "comparar" in rotulos

    exec_unico, vis_unico = montar_atalhos_executivos(["10/10/2026"])
    assert len(exec_unico) == 4
    assert len(vis_unico) == 4
    assert "10/10/2026" in exec_unico[0]["pergunta"]
