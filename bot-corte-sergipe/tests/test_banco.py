"""Testes de integração, LGPD, carga incremental e faturamento para o banco DuckDB em 3 tabelas."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import duckdb
import pandas as pd

from core.agente import perguntar_ao_agente
from dominio.corte.banco import (
    TABELA_EQUIPES,
    TABELA_FECHAMENTO,
    TABELA_SERVICOS,
    VIEW_ENRIQUECIDA,
    adicionar_ou_atualizar_ciclo_fechamento,
    atualizar_valores_servicos_banco,
    avaliar_metas_banco,
    banco_existe_e_valido,
    consultar_faturamento_banco,
    consultar_pendencias_cadastro_banco,
    contar_operadores_banco,
    contar_os_ciclo_banco,
    exportar_consolidado_banco,
    inicializar_banco_corte,
    listar_ciclos_banco,
    listar_equipes_banco,
    listar_servicos_valores_banco,
    normalizar_ciclo_br,
    normalizar_codigo_equipe,
    obter_metadados_banco,
    reconstruir_banco_completo,
    resumo_banco,
)
from core.config import config_padrao
from core.dados import COLUNAS_LGPD_PROIBIDAS
from scripts.importar_banco import main as cli_importar_main


def _criar_planilhas_sinteticas_3_tabelas(tmp_path):
    """Cria base_fechamento.xlsx (abas '07' e '8') e Valores__Igua.xlsx (aba 'Códigos TOA')."""
    fechamento_xlsx = tmp_path / "base_fechamento.xlsx"
    equipes_xlsx = tmp_path / "Valores__Igua.xlsx"

    df_07 = pd.DataFrame(
        [
            {
                "id": "1",
                "data": "2026-07-15",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Sigiloso 1",
                "endereco": "Rua Sigilosa, 10",
                "bairro": "Centro",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "1001.0",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "matricula_unidade_comercial": "999999",
                "hidrometro": "H-01",
                "motivo_nao_execucao": None,
                "equipe": "SER108T",
                "ciclo": "2026-07-10",
                "Valor Item": 26.0,
            },
            {
                "id": "2",
                "data": "2026-07-22",
                "status_atividade": "Não Concluído",
                "nome_morador": "Morador Sigiloso 2",
                "endereco": "Rua Sigilosa, 20",
                "bairro": "Atalaia",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "1002",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "matricula_unidade_comercial": "888888",
                "hidrometro": "H-02",
                "motivo_nao_execucao": "Cliente ausente",
                "equipe": "'-> SER109T",
                "ciclo": None,  # Deve herdar 10/07/2026 da própria aba '07'
                "Valor Item": 13.37,
            },
            {
                "id": "3",
                "data": "2026-07-25",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Sigiloso 3",
                "endereco": "Rua Sigilosa, 30",
                "bairro": "Jardins",
                "cidade": "Aracaju",
                "tipo_atividade": "Religação",
                "ordem_servico": "1003",
                "descricao_servico": "513402 - RELIGAÇÃO CAVALETE",
                "matricula_unidade_comercial": "777777",
                "hidrometro": "H-03",
                "motivo_nao_execucao": None,
                "equipe": "SER109T",
                "ciclo": "2026-07-10",
                "Valor Item": 28.0,
            },
        ]
    )

    df_8 = pd.DataFrame(
        [
            {
                "id": "4",
                "data": "15/08/2026",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Sigiloso 4",
                "endereco": "Rua B, 40",
                "bairro": "Centro",
                "cidade": "Aracaju",
                "tipo_atividade": "Suspensão",
                "ordem_servico": "2001",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "matricula_unidade_comercial": "666666",
                "hidrometro": "H-04",
                "motivo_nao_execucao": None,
                "equipe": "SER108T",
                "ciclo": "10/08/2026",
                "Valor Item": 26.0,
            },
            {
                "id": "5",
                "data": "16/08/2026",
                "status_atividade": "Concluído",
                "nome_morador": "Morador Sigiloso 5",
                "endereco": "Rua C, 50",
                "bairro": "Marcos Freire",
                "cidade": "Nossa Senhora do Socorro",
                "tipo_atividade": "Religação",
                "ordem_servico": "2002",
                "descricao_servico": "513402 - RELIGAÇÃO CAVALETE",
                "matricula_unidade_comercial": "555555",
                "hidrometro": "H-05",
                "motivo_nao_execucao": None,
                "equipe": "SER999T",  # Código sem cadastro em Códigos TOA -> pendência
                "ciclo": "10/08/2026",
                "Valor Item": 26.0,
            },
        ]
    )

    with pd.ExcelWriter(fechamento_xlsx, engine="openpyxl") as writer:
        df_07.to_excel(writer, sheet_name="07", index=False)
        df_8.to_excel(writer, sheet_name="8", index=False)
        pd.DataFrame({"rascunho": [1, 2]}).to_excel(writer, sheet_name="Planilha_rascunho", index=False)

    # Planilha de equipes com exatamente a estrutura real da aba 'Códigos TOA' (incluindo Meta e col 7/8 sem cabeçalho)
    df_toa = pd.DataFrame(
        [
            [108.0, "JOÃO DA MOTO", "ENCANADOR MOTO", "CORTE E RELIGAÇÃO", "ARACAJU", 500.0, "MOTO", ""],
            [109.0, "MARIA DO CARRO", "ENCANADOR CARRO", "CORTE E RELIGAÇÃO", "ARACAJU", 70.0, "CARRO", "2026-10-09"],
            ["", "AGENTE FTE SEM CODIGO", "AGENTE COMERCIAL", "FTE", "ARACAJU", "SEM META", "", ""],
        ],
        columns=["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", "", ""],
    )
    with pd.ExcelWriter(equipes_xlsx, engine="openpyxl") as writer:
        df_toa.to_excel(writer, sheet_name="Códigos TOA", index=False)

    return fechamento_xlsx, equipes_xlsx


def test_normalizadores_codigo_e_ciclo() -> None:
    from dominio.corte.banco import _limpar_str

    assert normalizar_codigo_equipe("'-> SER078T") == "78"
    assert normalizar_codigo_equipe("SER108T") == "108"
    assert normalizar_codigo_equipe(104.0) == "104"
    assert normalizar_codigo_equipe("Cifra - Corte e Religação_Sul") is None

    assert normalizar_ciclo_br("2026-07-10") == "10/07/2026"
    assert normalizar_ciclo_br("10/08/2026") == "10/08/2026"
    assert normalizar_ciclo_br("46275.0") == "10/09/2026"

    # Garante que inteiros vindos como float do Excel percam o '.0', mantendo decimais reais
    assert _limpar_str(367939.0) == "367939"
    assert _limpar_str("12345.0") == "12345"
    assert _limpar_str(-37.0948) == "-37.0948"
    assert _limpar_str(1.0) == "1"


def test_reconstrucao_3_tabelas_lgpd_joins_e_valores(tmp_path) -> None:
    fechamento_xlsx, equipes_xlsx = _criar_planilhas_sinteticas_3_tabelas(tmp_path)
    banco = tmp_path / "producao_3t.duckdb"

    assert banco_existe_e_valido(banco) is False

    info = reconstruir_banco_completo(
        fechamento_xlsx,
        fonte_equipes=equipes_xlsx,
        caminho_banco=banco,
    )
    assert banco_existe_e_valido(banco) is True
    assert info["abas_fechamento"] == ["07", "8"]
    assert info["total_linhas_fechamento"] == 5
    assert info["total_equipes_cadastradas"] == 2
    assert info["stats_equipes"]["ignoradas_sem_codigo"] == 1
    assert info["total_servicos_valores"] == 2

    # Confirma 46 colunas originais na tabela fechamento e 0 colunas LGPD na view da IA
    con = duckdb.connect(str(banco), read_only=True)
    try:
        cols_fech = {r[0] for r in con.execute(f"DESCRIBE {TABELA_FECHAMENTO}").fetchall()}
        cols_eq = {r[0] for r in con.execute(f"DESCRIBE {TABELA_EQUIPES}").fetchall()}
        cols_view = {r[0] for r in con.execute(f"DESCRIBE {VIEW_ENRIQUECIDA}").fetchall()}
    finally:
        con.close()

    assert "nome_morador" in cols_fech
    assert "data_desligamento" not in cols_eq
    assert "meta" not in cols_eq
    for col_lgpd in COLUNAS_LGPD_PROIBIDAS:
        assert col_lgpd not in cols_view

    # Ciclos ordenados cronologicamente e linha sem ciclo da aba '07' resgatada
    assert listar_ciclos_banco(banco)["ciclos"] == ["10/07/2026", "10/08/2026"]

    # Equipes cruzadas trazem nome real do colaborador e veículo de 'Códigos TOA'
    metas_jul = avaliar_metas_banco(banco, "julho de 2026", metas_config={"Moto": 1, "Carro": 1})
    assert metas_jul["encontrado"] is True
    assert metas_jul["total_bateram_meta"] == 2
    por_nome = {e["equipe"]: e for e in metas_jul["bateram_meta"]}
    assert por_nome["JOÃO DA MOTO"]["tipo_veiculo"] == "Moto"
    assert por_nome["MARIA DO CARRO"]["tipo_veiculo"] == "Carro"
    assert por_nome["MARIA DO CARRO"]["valor_total"] == 41.37  # 28.00 concluído + 13.37 não concluído

    # Tabela servicos_valores pegou o valor vigente do ciclo mais recente (513402 -> 26.00 do ciclo 08, não 28.00 do 07!)
    servs = {s["codigo_servico"]: s for s in listar_servicos_valores_banco(banco)}
    assert servs["513902"]["valor_concluido"] == 26.0
    assert servs["513902"]["valor_nao_concluido"] == 13.37
    assert servs["513402"]["valor_concluido"] == 26.0

    # Pendência detecta SER999T sem cadastro em Códigos TOA
    pend = consultar_pendencias_cadastro_banco(banco)
    assert pend["total_equipes_sem_cadastro"] == 1
    assert pend["equipes_sem_cadastro"][0]["chave_norm"] == "999"

    # Faturamento total de julho = 26.00 + 13.37 + 28.00 = 67.37
    fat_jul = consultar_faturamento_banco(banco, ciclo="10/07/2026")
    assert fat_jul["valor_total"] == 67.37
    assert fat_jul["valor_concluido"] == 54.0
    assert fat_jul["valor_nao_concluido"] == 13.37


def test_carga_incremental_ciclo_novo_puxa_equipes_e_precos_automaticamente(tmp_path) -> None:
    fechamento_xlsx, equipes_xlsx = _criar_planilhas_sinteticas_3_tabelas(tmp_path)
    banco = tmp_path / "producao_inc.duckdb"

    codigo = cli_importar_main(
        [
            "--fechamento",
            str(fechamento_xlsx),
            "--equipes",
            str(equipes_xlsx),
            "--saida",
            str(banco),
        ]
    )
    assert codigo == 0

    # Cria um ciclo futuro '11' SEM coluna Valor Item — deve puxar 26.00 e 13.37 de servicos_valores!
    ciclo_11_xlsx = tmp_path / "ciclo_11.xlsx"
    df_11 = pd.DataFrame(
        [
            {
                "data": "15/11/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "3001",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
            },
            {
                "data": "16/11/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "3002",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER109T",
                "ciclo": "10/11/2026",
            },
        ]
    )
    df_11.to_excel(ciclo_11_xlsx, sheet_name="11", index=False, engine="openpyxl")

    res_inc = adicionar_ou_atualizar_ciclo_fechamento(ciclo_11_xlsx, caminho_banco=banco)
    assert res_inc["ciclos_carregados"] == ["10/11/2026"]
    assert listar_ciclos_banco(banco)["ciclos"] == ["10/07/2026", "10/08/2026", "10/11/2026"]

    fat_nov = consultar_faturamento_banco(banco, ciclo="novembro de 2026")
    assert fat_nov["valor_concluido"] == 26.0
    assert fat_nov["valor_nao_concluido"] == 13.37
    assert fat_nov["valor_total"] == 39.37

    # Garante que `valor_item` foi carimbado diretamente na linha no momento da carga
    con_check = duckdb.connect(str(banco), read_only=True)
    try:
        valores_nov = con_check.execute(
            f"SELECT valor_item FROM {TABELA_FECHAMENTO} WHERE ciclo = '10/11/2026' ORDER BY ordem_servico"
        ).fetchall()
    finally:
        con_check.close()
    assert [round(float(r[0]), 2) for r in valores_nov] == [26.0, 13.37]

    ops_nov = contar_operadores_banco(banco, ciclo="10/11/2026")
    assert ops_nov["operadores"] == ["JOÃO DA MOTO", "MARIA DO CARRO"]

    # Testa edição de preço na tabela servicos_valores: NÃO reflete no ciclo 11 já carregado
    servs = listar_servicos_valores_banco(banco)
    sv_513902 = next(s for s in servs if s["codigo_servico"] == "513902")
    atualizar_valores_servicos_banco(
        [{"descricao_servico_norm": sv_513902["descricao_servico_norm"], "valor_concluido": 30.0, "valor_nao_concluido": 15.0}],
        caminho_banco=banco,
    )
    fat_nov_apos_edicao = consultar_faturamento_banco(banco, ciclo="10/11/2026")
    assert fat_nov_apos_edicao["valor_total"] == 39.37

    # Mas um próximo ciclo '12' SEM Valor Item importado após a edição já carimba os novos preços!
    ciclo_12_xlsx = tmp_path / "ciclo_12.xlsx"
    df_12 = pd.DataFrame(
        [
            {
                "data": "15/12/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "4001",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/12/2026",
            },
            {
                "data": "16/12/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "4002",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER109T",
                "ciclo": "10/12/2026",
            },
        ]
    )
    df_12.to_excel(ciclo_12_xlsx, sheet_name="12", index=False, engine="openpyxl")

    res_inc_12 = adicionar_ou_atualizar_ciclo_fechamento(ciclo_12_xlsx, caminho_banco=banco)
    assert res_inc_12["ciclos_carregados"] == ["10/12/2026"]

    fat_dez = consultar_faturamento_banco(banco, ciclo="10/12/2026")
    assert fat_dez["valor_concluido"] == 30.0
    assert fat_dez["valor_nao_concluido"] == 15.0
    assert fat_dez["valor_total"] == 45.0

    # E garante que ambos os ciclos anteriores (10/07 e 10/11) permaneceram congelados!
    assert consultar_faturamento_banco(banco, ciclo="10/11/2026")["valor_total"] == 39.37
    assert consultar_faturamento_banco(banco, ciclo="10/07/2026")["valor_total"] == 67.37
    assert obter_metadados_banco(banco)["total_linhas"] == 9
    assert len(listar_equipes_banco(banco)) == 2


def test_agente_conectado_ao_banco_3_tabelas_consulta_faturamento_sem_lgpd(tmp_path) -> None:
    fechamento_xlsx, equipes_xlsx = _criar_planilhas_sinteticas_3_tabelas(tmp_path)
    banco = tmp_path / "producao_ag.duckdb"
    reconstruir_banco_completo(fechamento_xlsx, fonte_equipes=equipes_xlsx, caminho_banco=banco)

    class _FakeInteractions:
        def __init__(self) -> None:
            self.chamadas: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> Any:
            self.chamadas.append(kwargs)
            if len(self.chamadas) == 1:
                return SimpleNamespace(
                    id="int_fat_1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="fc_fat_1",
                            name="consultar_faturamento",
                            arguments={"ciclo": "julho de 2026"},
                        )
                    ],
                    output_text=None,
                )
            return SimpleNamespace(
                id="int_fat_2",
                steps=[],
                output_text="O faturamento de julho de 2026 foi R$ 67,37.",
            )

    fake_interactions = _FakeInteractions()
    fake_client = SimpleNamespace(interactions=fake_interactions)

    resposta = perguntar_ao_agente(
        pergunta="Qual foi o faturamento em julho de 2026?",
        caminho_banco=banco,
        config=config_padrao(),
        client=fake_client,
    )

    assert "67,37" in resposta.texto
    assert resposta.ferramentas_usadas[0].resultado["valor_total"] == 67.37
    payload_enviado = json.dumps(fake_interactions.chamadas[1]["input"], ensure_ascii=False)
    assert "Morador Sigiloso" not in payload_enviado
    assert "Rua Sigilosa" not in payload_enviado


def test_exportacao_consolidada_csv_e_xlsx_com_colaborador_veiculo_e_valores(tmp_path) -> None:
    from io import BytesIO

    fechamento_xlsx, equipes_xlsx = _criar_planilhas_sinteticas_3_tabelas(tmp_path)
    banco = tmp_path / "producao_exp.duckdb"
    reconstruir_banco_completo(fechamento_xlsx, fonte_equipes=equipes_xlsx, caminho_banco=banco)

    # 1. Exportação completa em CSV (46 colunas originais + 6 da equipe/meta = 52 colunas)
    exp_csv = exportar_consolidado_banco(
        banco,
        formato="csv",
        metas_config={"Moto": 520, "Carro": 70},
    )
    assert exp_csv["total_linhas"] == 5
    assert exp_csv["total_colunas"] == 52
    assert exp_csv["nome_arquivo"].endswith(".csv")
    assert exp_csv["bytes"].startswith(b"\xef\xbb\xbf")  # UTF-8 BOM para acentos no Excel BR

    df_lido_csv = pd.read_csv(BytesIO(exp_csv["bytes"]), sep=";", decimal=",")
    assert len(df_lido_csv) == 5
    cols_csv = df_lido_csv.columns.tolist()
    assert cols_csv[cols_csv.index("tipo_veiculo") + 1] == "meta"
    assert {"colaborador", "tipo_veiculo", "meta", "valor_item"}.issubset(cols_csv)
    for col_removida in (
        "valor_tabela_concluido",
        "valor_tabela_nao_concluido",
        "valor_pela_tabela",
        "valor_final",
    ):
        assert col_removida not in cols_csv
    assert "JOÃO DA MOTO" in df_lido_csv["colaborador"].tolist()
    assert "MARIA DO CARRO" in df_lido_csv["colaborador"].tolist()
    assert set(df_lido_csv["tipo_veiculo"].unique().tolist()) == {"Moto", "Carro"}
    assert set(df_lido_csv.loc[df_lido_csv["tipo_veiculo"] == "Moto", "meta"]) == {520}
    assert set(df_lido_csv.loc[df_lido_csv["tipo_veiculo"] == "Carro", "meta"]) == {70}

    # 2. Exportação filtrada por ciclo em XLSX com opção LGPD ativada (52 - 9 = 43 colunas)
    exp_xlsx = exportar_consolidado_banco(
        banco,
        formato="xlsx",
        ciclos=["10/07/2026"],
        anonimizar_lgpd=True,
    )
    assert exp_xlsx["total_linhas"] == 3
    assert exp_xlsx["total_colunas"] == 43
    assert exp_xlsx["nome_arquivo"].endswith(".xlsx")

    df_lido_xlsx = pd.read_excel(BytesIO(exp_xlsx["bytes"]), engine="openpyxl")
    assert len(df_lido_xlsx) == 3
    for col_lgpd in COLUNAS_LGPD_PROIBIDAS:
        assert col_lgpd not in df_lido_xlsx.columns
    assert round(float(df_lido_xlsx["valor_item"].sum()), 2) == 67.37


def test_opcao_a_vazio_em_aba_fechada_vira_zero_e_preserva_4_casas_decimais(tmp_path) -> None:
    """Garante Opção A: aba com Valor Item vazio = R$ 0,00, sem perder 4 casas nem preço de tabela."""
    fech_xlsx = tmp_path / "fechamento_precisao.xlsx"
    banco = tmp_path / "precisao.duckdb"

    df_09 = pd.DataFrame(
        [
            # Dois valores com 3 casas decimais (358.514 + 275.284 = 633.798 -> R$ 633,80)
            {
                "data": "15/09/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "9001",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/09/2026",
                "Valor Item": 358.514,
            },
            {
                "data": "15/09/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "9002",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/09/2026",
                "Valor Item": 275.284,
            },
            # Improdutiva cobrada (R$ 13,37) + 2 improdutivas vazias (devem ficar R$ 0,00!)
            {
                "data": "16/09/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "9003",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/09/2026",
                "Valor Item": 13.37,
            },
            {
                "data": "16/09/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "9004",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/09/2026",
                "Valor Item": None,
            },
            {
                "data": "16/09/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "9005",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/09/2026",
                "Valor Item": None,
            },
        ]
    )
    df_09.to_excel(fech_xlsx, sheet_name="9", index=False, engine="openpyxl")

    reconstruir_banco_completo(fech_xlsx, caminho_banco=banco)
    fat = consultar_faturamento_banco(banco, ciclo="10/09/2026")
    # 358.514 + 275.284 + 13.37 + 0 + 0 = 647.168 -> 647.17 (arredondando linha a linha daria 647.16!)
    assert fat["valor_total"] == 647.17
    assert fat["valor_nao_concluido"] == 13.37

    # E garante que servicos_valores preservou 13.37 (não deixou os dois 0.0 vencerem a moda!)
    sv = listar_servicos_valores_banco(banco)[0]
    assert sv["valor_nao_concluido"] == 13.37


def test_inicializar_banco_corte_popula_cadastros_padrao_e_idempotente(tmp_path) -> None:
    from dominio.corte.cadastros_padrao import (
        EQUIPES_CORTE_PADRAO,
        SERVICOS_VALORES_CORTE_PADRAO,
    )

    banco = tmp_path / "corte_cloud_init.duckdb"
    assert not banco_existe_e_valido(banco)

    info1 = inicializar_banco_corte(banco, popular_cadastros_padrao=True)
    assert banco_existe_e_valido(banco)
    assert info1["equipes_inseridas"] == len(EQUIPES_CORTE_PADRAO)
    assert info1["servicos_inseridos"] == len(SERVICOS_VALORES_CORTE_PADRAO)
    assert info1["resumo"]["total_linhas"] == 0
    assert info1["resumo"]["total_equipes_cadastradas_sheets"] == len(EQUIPES_CORTE_PADRAO)
    assert info1["resumo"]["total_servicos_valores"] == len(SERVICOS_VALORES_CORTE_PADRAO)

    # Segunda chamada deve ser idempotente (não duplica nem sobrescreve cadastros existentes)
    info2 = inicializar_banco_corte(banco, popular_cadastros_padrao=True)
    assert info2["equipes_inseridas"] == 0
    assert info2["servicos_inseridos"] == 0
    assert len(listar_equipes_banco(banco)) == len(EQUIPES_CORTE_PADRAO)
    assert len(listar_servicos_valores_banco(banco)) == len(SERVICOS_VALORES_CORTE_PADRAO)


def test_reconstruir_banco_com_fallback_preserva_cadastros_padrao(tmp_path) -> None:
    from dominio.corte.cadastros_padrao import (
        EQUIPES_CORTE_PADRAO,
        SERVICOS_VALORES_CORTE_PADRAO,
    )

    fechamento_xlsx, _ = _criar_planilhas_sinteticas_3_tabelas(tmp_path)
    banco = tmp_path / "corte_fallback.duckdb"

    info = reconstruir_banco_completo(
        fechamento_xlsx,
        fonte_equipes=None,
        caminho_banco=banco,
        usar_cadastros_padrao_fallback=True,
    )
    assert info["total_linhas_fechamento"] == 5
    assert len(listar_equipes_banco(banco)) == len(EQUIPES_CORTE_PADRAO)
    assert len(listar_servicos_valores_banco(banco)) >= len(SERVICOS_VALORES_CORTE_PADRAO)


def test_carimbo_preco_na_carga_blinda_passado_e_mantem_pendencia(tmp_path) -> None:
    """Garante o carimbo na carga para improdutiva sem preço, cancelada, pendência e reimportação."""
    base_xlsx = tmp_path / "base_carimbo.xlsx"
    ciclo_novo_xlsx = tmp_path / "ciclo_sem_valor.xlsx"
    banco = tmp_path / "carimbo.duckdb"

    df_base = pd.DataFrame(
        [
            {
                "data": "10/08/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "5001",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/08/2026",
                "Valor Item": 26.00,
            },
            {
                "data": "10/08/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "5002",
                "descricao_servico": "513403 - RELIGAÇÃO SEM COBRANÇA",
                "equipe": "SER108T",
                "ciclo": "10/08/2026",
                "Valor Item": 28.00,
            },
        ]
    )
    df_base.to_excel(base_xlsx, sheet_name="8", index=False, engine="openpyxl")
    reconstruir_banco_completo(base_xlsx, caminho_banco=banco)

    # Importa ciclo 10/11/2026 SEM coluna Valor Item cobrindo os 4 casos de borda
    df_11 = pd.DataFrame(
        [
            {
                "data": "11/11/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "6001",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
            },
            {
                "data": "11/11/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "6002",
                "descricao_servico": "513403 - RELIGAÇÃO SEM COBRANÇA",  # valor_nao_concluido=None -> carimba 0.00
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
            },
            {
                "data": "11/11/2026",
                "status_atividade": "Cancelado",
                "ordem_servico": "6003",
                "descricao_servico": "513902 - SUSPENSÃO CAVALETE",  # Cancelado -> carimba 0.00
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
            },
            {
                "data": "11/11/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "6004",
                "descricao_servico": "999999 - SERVIÇO INÉDITO SEM PREÇO",  # Concluído sem preço -> NULL (pendência)
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
            },
        ]
    )
    df_11.to_excel(ciclo_novo_xlsx, sheet_name="11", index=False, engine="openpyxl")
    adicionar_ou_atualizar_ciclo_fechamento(ciclo_novo_xlsx, caminho_banco=banco)

    con = duckdb.connect(str(banco), read_only=True)
    try:
        rows = con.execute(
            f"""
            SELECT ordem_servico, valor_item
            FROM {TABELA_FECHAMENTO}
            WHERE ciclo = '10/11/2026'
            ORDER BY ordem_servico
            """
        ).fetchall()
    finally:
        con.close()

    por_os = {r[0]: (float(r[1]) if r[1] is not None else None) for r in rows}
    assert por_os["6001"] == 26.0
    assert por_os["6002"] == 0.0
    assert por_os["6003"] == 0.0
    assert por_os["6004"] is None

    pend = consultar_pendencias_cadastro_banco(banco)
    assert pend["total_servicos_sem_valor"] == 1
    assert pend["servicos_sem_valor"][0]["chave_norm"] == "999999 - servico inedito sem preco"

    # Editar valor_nao_concluido de 513403 e valor_concluido de 513902 NÃO muda o ciclo 10/11/2026 já carregado
    servs = {s["codigo_servico"]: s for s in listar_servicos_valores_banco(banco)}
    atualizar_valores_servicos_banco(
        [
            {
                "descricao_servico_norm": servs["513902"]["descricao_servico_norm"],
                "valor_concluido": 35.0,
                "valor_nao_concluido": 13.37,
            },
            {
                "descricao_servico_norm": servs["513403"]["descricao_servico_norm"],
                "valor_concluido": 28.0,
                "valor_nao_concluido": 13.37,
            },
        ],
        caminho_banco=banco,
    )
    fat_congelado = consultar_faturamento_banco(banco, ciclo="10/11/2026")
    assert fat_congelado["valor_total"] == 26.0
    assert fat_congelado["registros_sem_valor"] == 1

    # Reimportar explicitamente o mesmo ciclo sem Valor Item reaplica os preços vigentes atuais
    adicionar_ou_atualizar_ciclo_fechamento(ciclo_novo_xlsx, caminho_banco=banco)
    fat_reimportado = consultar_faturamento_banco(banco, ciclo="10/11/2026")
    assert fat_reimportado["valor_concluido"] == 35.0
    assert fat_reimportado["valor_nao_concluido"] == 13.37
    assert fat_reimportado["valor_total"] == 48.37


def test_upsert_servicos_valores_em_ciclo_novo_atualiza_tabela_sem_alterar_passado(tmp_path) -> None:
    """Ciclo com Valor Item adiciona serviços novos, atualiza preços alterados e blinda o passado."""
    fechamento_xlsx, equipes_xlsx = _criar_planilhas_sinteticas_3_tabelas(tmp_path)
    banco = tmp_path / "upsert_ciclo.duckdb"
    reconstruir_banco_completo(fechamento_xlsx, fonte_equipes=equipes_xlsx, caminho_banco=banco)

    # 1. Carrega ciclo 10/11/2026 SEM Valor Item (carimba 26.00 + 13.37 = 39.37)
    ciclo_11 = tmp_path / "ciclo_11_sem_val.xlsx"
    pd.DataFrame(
        [
            {
                "data": "11/11/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "7101",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
            },
            {
                "data": "11/11/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "7102",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER109T",
                "ciclo": "10/11/2026",
            },
        ]
    ).to_excel(ciclo_11, sheet_name="11", index=False, engine="openpyxl")
    adicionar_ou_atualizar_ciclo_fechamento(ciclo_11, caminho_banco=banco)
    assert consultar_faturamento_banco(banco, ciclo="10/11/2026")["valor_total"] == 39.37

    # 2. Carrega ciclo 10/12/2026 COM Valor Item trazendo preço alterado, serviço novo e célula vazia (0.0)
    ciclo_12 = tmp_path / "ciclo_12_com_val.xlsx"
    pd.DataFrame(
        [
            {
                "data": "12/12/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "7201",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/12/2026",
                "Valor Item": 32.00,
            },
            {
                "data": "12/12/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "7202",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER109T",
                "ciclo": "10/12/2026",
                "Valor Item": 16.00,
            },
            {
                "data": "12/12/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "7203",
                "descricao_servico": "777001 - SERVIÇO NOVO COM PREÇO",
                "equipe": "SER108T",
                "ciclo": "10/12/2026",
                "Valor Item": 55.00,
            },
            {
                "data": "12/12/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "7204",
                "descricao_servico": "513402 - RELIGAÇÃO CAVALETE",
                "equipe": "SER109T",
                "ciclo": "10/12/2026",
                "Valor Item": None,  # Opção A -> 0.0 na linha, mas NÃO deve zerar 26.00 em servicos_valores!
            },
        ]
    ).to_excel(ciclo_12, sheet_name="12", index=False, engine="openpyxl")
    adicionar_ou_atualizar_ciclo_fechamento(ciclo_12, caminho_banco=banco)

    servs = {s["codigo_servico"]: s for s in listar_servicos_valores_banco(banco)}
    assert servs["513902"]["valor_concluido"] == 32.0
    assert servs["513902"]["valor_nao_concluido"] == 16.0
    assert servs["777001"]["valor_concluido"] == 55.0
    assert servs["513402"]["valor_concluido"] == 26.0

    # Passado intacto
    assert consultar_faturamento_banco(banco, ciclo="10/07/2026")["valor_total"] == 67.37
    assert consultar_faturamento_banco(banco, ciclo="10/11/2026")["valor_total"] == 39.37
    assert consultar_faturamento_banco(banco, ciclo="10/12/2026")["valor_total"] == 103.0

    # 3. Ciclo futuro 10/01/2027 SEM Valor Item puxa automaticamente 32.00 + 16.00 + 55.00 = 103.00
    ciclo_01 = tmp_path / "ciclo_01_sem_val.xlsx"
    pd.DataFrame(
        [
            {
                "data": "10/01/2027",
                "status_atividade": "Concluído",
                "ordem_servico": "7301",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER108T",
                "ciclo": "10/01/2027",
            },
            {
                "data": "10/01/2027",
                "status_atividade": "Não Concluído",
                "ordem_servico": "7302",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE",
                "equipe": "SER109T",
                "ciclo": "10/01/2027",
            },
            {
                "data": "10/01/2027",
                "status_atividade": "Concluído",
                "ordem_servico": "7303",
                "descricao_servico": "777001 - SERVIÇO NOVO COM PREÇO",
                "equipe": "SER108T",
                "ciclo": "10/01/2027",
            },
        ]
    ).to_excel(ciclo_01, sheet_name="1", index=False, engine="openpyxl")
    adicionar_ou_atualizar_ciclo_fechamento(ciclo_01, caminho_banco=banco)

    assert consultar_faturamento_banco(banco, ciclo="10/01/2027")["valor_total"] == 103.0
    assert consultar_faturamento_banco(banco, ciclo="10/11/2026")["valor_total"] == 39.37


def test_reconstruir_banco_com_fallback_atualiza_precos_alterados_e_adiciona_novos(tmp_path) -> None:
    """Base geral com fallback atualiza preços alterados em servicos_valores e preserva o passado."""
    from dominio.corte.cadastros_padrao import SERVICOS_VALORES_CORTE_PADRAO

    base_geral = tmp_path / "base_geral_atualizada.xlsx"
    banco = tmp_path / "geral_fallback.duckdb"

    df_07 = pd.DataFrame(
        [
            {
                "data": "10/07/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "8101",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE - POR FALTA DE PAGAMENTO",
                "equipe": "SER108T",
                "ciclo": "10/07/2026",
                "Valor Item": 26.00,
            },
            {
                "data": "10/07/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "8102",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE - POR FALTA DE PAGAMENTO",
                "equipe": "SER108T",
                "ciclo": "10/07/2026",
                "Valor Item": 13.37,
            },
        ]
    )
    df_11 = pd.DataFrame(
        [
            {
                "data": "10/11/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "8201",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE - POR FALTA DE PAGAMENTO",
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
                "Valor Item": 31.50,
            },
            {
                "data": "10/11/2026",
                "status_atividade": "Não Concluído",
                "ordem_servico": "8202",
                "descricao_servico": "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE - POR FALTA DE PAGAMENTO",
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
                "Valor Item": 14.50,
            },
            {
                "data": "10/11/2026",
                "status_atividade": "Concluído",
                "ordem_servico": "8203",
                "descricao_servico": "888001 - SERVIÇO INÉDITO GERAL",
                "equipe": "SER108T",
                "ciclo": "10/11/2026",
                "Valor Item": 49.90,
            },
        ]
    )
    with pd.ExcelWriter(base_geral, engine="openpyxl") as writer:
        df_07.to_excel(writer, sheet_name="07", index=False)
        df_11.to_excel(writer, sheet_name="11", index=False)

    reconstruir_banco_completo(
        base_geral,
        fonte_equipes=None,
        caminho_banco=banco,
        usar_cadastros_padrao_fallback=True,
    )

    servs_lista = listar_servicos_valores_banco(banco)
    assert len(servs_lista) == len(SERVICOS_VALORES_CORTE_PADRAO) + 1
    servs = {s["codigo_servico"]: s for s in servs_lista}
    assert servs["513902"]["valor_concluido"] == 31.50
    assert servs["513902"]["valor_nao_concluido"] == 14.50
    assert servs["888001"]["valor_concluido"] == 49.90

    # Aba 07 preservou 26.00 + 13.37 = 39.37 e aba 11 somou 31.50 + 14.50 + 49.90 = 95.90
    assert consultar_faturamento_banco(banco, ciclo="10/07/2026")["valor_total"] == 39.37
    assert consultar_faturamento_banco(banco, ciclo="10/11/2026")["valor_total"] == 95.90

