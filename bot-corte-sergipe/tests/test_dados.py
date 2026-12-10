"""Testes unitários para config.py e dados.py usando exclusivamente dados sintéticos."""

from __future__ import annotations

from io import BytesIO

import pandas as pd
import pytest

from core.config import (
    META_CARRO_PADRAO,
    META_MOTO_PADRAO,
    MODO_CONTAGEM_LINHAS,
    MODO_CONTAGEM_UNICA,
    VEICULO_PADRAO,
    carregar_config,
    config_padrao,
    salvar_config,
)
from core.dados import (
    COLUNAS_LGPD_PROIBIDAS,
    avaliar_metas,
    carregar_arquivo_local_com_cache,
    carregar_planilha,
    contar_operadores,
    contar_os_ciclo,
    listar_ciclos,
    ordenar_ciclos,
    preparar_dataframe,
    resolver_nome_ciclo,
    resumo_planilha,
)


def _df_sintetico_base() -> pd.DataFrame:
    """Cria um DataFrame sintético cobrindo casos reais: LGPD, repetições, acentos e 0 OS."""
    return pd.DataFrame(
        [
            # Equipe A no ciclo 13/11-14/12: 2 OS únicas concluídas (OS 1001 teve tentativa falha antes)
            {
                "equipe": " Equipe A ",
                "ciclo": "13/11-14/12",
                "status_atividade": "Não Concluído",
                "ordem_servico": "1001",
                "nome_morador": "Fulano Sintetico",
                "endereco": "Rua Teste, 123",
                "matricula_unidade_comercial": "999999",
                "hidrometro": "H-0001",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "Perto da padaria",
                "parecer": "Cliente ausente",
                "historico_movimentacao": "Log interno",
            },
            {
                "equipe": "Equipe A",
                "ciclo": "13/11-14/12",
                "status_atividade": "Concluído",
                "ordem_servico": "1001",
                "nome_morador": "Fulano Sintetico",
                "endereco": "Rua Teste, 123",
                "matricula_unidade_comercial": "999999",
                "hidrometro": "H-0001",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "Perto da padaria",
                "parecer": "Corte efetuado",
                "historico_movimentacao": "Log interno",
            },
            # Mesma OS 1001 repetida como Concluído (para testar deduplicar_os True vs False)
            {
                "equipe": "Equipe A",
                "ciclo": "13/11-14/12",
                "status_atividade": " concluido ",
                "ordem_servico": "1001.0",
                "nome_morador": "Fulano Sintetico",
                "endereco": "Rua Teste, 123",
                "matricula_unidade_comercial": "999999",
                "hidrometro": "H-0001",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "Perto da padaria",
                "parecer": "Reconfirmação",
                "historico_movimentacao": "Log interno",
            },
            {
                "equipe": "Equipe A",
                "ciclo": "13/11-14/12",
                "status_atividade": "CONCLUÍDO",
                "ordem_servico": "1002",
                "nome_morador": "Ciclano Sintetico",
                "endereco": "Rua B, 45",
                "matricula_unidade_comercial": "888888",
                "hidrometro": "H-0002",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "",
                "parecer": "",
                "historico_movimentacao": "",
            },
            # Equipe B no ciclo 13/11-14/12: 1 OS concluída
            {
                "equipe": "Equipe B",
                "ciclo": " 13/11-14/12 ",
                "status_atividade": "Concluído",
                "ordem_servico": "2001",
                "nome_morador": "Beltrano",
                "endereco": "Rua C, 10",
                "matricula_unidade_comercial": "777777",
                "hidrometro": "H-0003",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "",
                "parecer": "",
                "historico_movimentacao": "",
            },
            # Equipe C no ciclo 13/11-14/12: apenas Pendente/Cancelado (0 OS concluídas)
            {
                "equipe": "Equipe C",
                "ciclo": "13/11-14/12",
                "status_atividade": "Pendente",
                "ordem_servico": "3001",
                "nome_morador": "Morador C",
                "endereco": "Rua D, 1",
                "matricula_unidade_comercial": "666666",
                "hidrometro": "H-0004",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "",
                "parecer": "",
                "historico_movimentacao": "",
            },
            # Linha sem equipe válida (deve ser ignorada na contagem de operadores)
            {
                "equipe": "   ",
                "ciclo": "13/11-14/12",
                "status_atividade": "Cancelado",
                "ordem_servico": "3002",
                "nome_morador": "Sem Equipe",
                "endereco": "Rua E, 2",
                "matricula_unidade_comercial": "555555",
                "hidrometro": "H-0005",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "",
                "parecer": "",
                "historico_movimentacao": "",
            },
            # Outro ciclo: 15/12-14/01 com Equipe D
            {
                "equipe": "Equipe D",
                "ciclo": "15/12-14/01",
                "status_atividade": "Concluído",
                "ordem_servico": "4001",
                "nome_morador": "Morador D",
                "endereco": "Rua F, 99",
                "matricula_unidade_comercial": "444444",
                "hidrometro": "H-0006",
                "coordenada_x": "-10.9",
                "coordenada_y": "-37.0",
                "referencia": "",
                "parecer": "",
                "historico_movimentacao": "",
            },
        ]
    )


def test_preparar_dataframe_remove_colunas_lgpd() -> None:
    df_seguro = preparar_dataframe(_df_sintetico_base())
    for col_proibida in COLUNAS_LGPD_PROIBIDAS:
        assert col_proibida not in df_seguro.columns
    assert {"equipe", "ciclo", "status_atividade", "ordem_servico"}.issubset(df_seguro.columns)


def test_preparar_dataframe_exige_colunas_obrigatorias() -> None:
    df_invalido = pd.DataFrame({"equipe": ["Eq 1"], "ciclo": ["13/11-14/12"]})
    with pytest.raises(ValueError, match="colunas obrigatórias ausentes"):
        preparar_dataframe(df_invalido)


def test_carregar_planilha_excel_em_memoria() -> None:
    buffer = BytesIO()
    _df_sintetico_base().to_excel(buffer, index=False, engine="openpyxl")
    buffer.seek(0)

    df_carregado = carregar_planilha(buffer)
    assert len(df_carregado) == 8
    assert "nome_morador" not in df_carregado.columns
    assert "1001" in df_carregado["ordem_servico"].dropna().tolist()
    assert "1001.0" not in df_carregado["ordem_servico"].dropna().tolist()


def test_listar_ciclos_e_resumo() -> None:
    df = preparar_dataframe(_df_sintetico_base())
    ciclos = listar_ciclos(df)
    assert ciclos["total_ciclos"] == 2
    assert ciclos["ciclos"] == ["13/11-14/12", "15/12-14/01"]

    resumo = resumo_planilha(df)
    assert resumo["total_equipes"] == 4
    assert resumo["total_linhas_concluidas"] == 5
    assert resumo["total_os_concluidas_unicas_por_ciclo"] == 4
    assert resumo["ha_os_concluidas_duplicadas_no_mesmo_ciclo"] is True
    assert resumo["diferenca_duplicidades_concluidas"] == 1


def test_contar_operadores_total_e_por_ciclo() -> None:
    df = preparar_dataframe(_df_sintetico_base())

    total = contar_operadores(df)
    assert total["encontrado"] is True
    assert total["total_operadores"] == 4
    assert total["operadores"] == ["Equipe A", "Equipe B", "Equipe C", "Equipe D"]

    no_ciclo = contar_operadores(df, ciclo="  13/11-14/12  ")
    assert no_ciclo["encontrado"] is True
    assert no_ciclo["ciclo"] == "13/11-14/12"
    assert no_ciclo["total_operadores"] == 3
    assert no_ciclo["operadores"] == ["Equipe A", "Equipe B", "Equipe C"]

    inexistente = contar_operadores(df, ciclo="99/99-99/99")
    assert inexistente["encontrado"] is False
    assert inexistente["ciclos_disponiveis"] == ["13/11-14/12", "15/12-14/01"]


def test_contar_os_ciclo_unicas_vs_linhas() -> None:
    df = preparar_dataframe(_df_sintetico_base())

    # Modo OS única: 1001, 1002 e 2001 = 3 OS concluídas (apesar de 1001 aparecer 2x como Concluído)
    unicas = contar_os_ciclo(df, ciclo="13/11-14/12", deduplicar_os=True)
    assert unicas["encontrado"] is True
    assert unicas["criterio_contagem"] == MODO_CONTAGEM_UNICA
    assert unicas["os_realizadas"] == 3
    assert unicas["os_realizadas_unicas"] == 3
    assert unicas["linhas_concluidas"] == 4
    assert unicas["ha_os_concluidas_repetidas"] is True
    assert unicas["diferenca_duplicidades"] == 1

    # Modo todas as linhas concluídas: 4 linhas
    linhas = contar_os_ciclo(df, ciclo="13/11-14/12", deduplicar_os=False)
    assert linhas["encontrado"] is True
    assert linhas["criterio_contagem"] == MODO_CONTAGEM_LINHAS
    assert linhas["os_realizadas"] == 4

    inexistente = contar_os_ciclo(df, ciclo="01/01-31/01")
    assert inexistente["encontrado"] is False
    assert "13/11-14/12" in inexistente["ciclos_disponiveis"]


def test_avaliar_metas_padrao_moto_e_troca_dinamica() -> None:
    df = preparar_dataframe(_df_sintetico_base())

    # Sem mapa de veículos, todas as equipes devem assumir Moto (500 OS padrão)
    resultado_padrao = avaliar_metas(df, ciclo="13/11-14/12")
    assert resultado_padrao["encontrado"] is True
    assert resultado_padrao["total_equipes"] == 3
    assert resultado_padrao["total_bateram_meta"] == 0
    assert resultado_padrao["total_nao_bateram_meta"] == 3
    assert resultado_padrao["equipes_usando_veiculo_padrao"] == 3
    # Garante que Equipe C (0 OS concluídas) aparece em nao_bateram_meta
    equipe_c = next(e for e in resultado_padrao["nao_bateram_meta"] if e["equipe"] == "Equipe C")
    assert equipe_c["os_realizadas"] == 0
    assert equipe_c["saldo_faltante"] == META_MOTO_PADRAO

    # Com metas ajustadas e Equipe B classificada como Carro
    resultado_custom = avaliar_metas(
        df,
        ciclo="13/11-14/12",
        metas_config={"Moto": 2, "Carro": 1},
        mapa_veiculos={"Equipe B": "Carro"},
        veiculo_padrao="Moto",
        deduplicar_os=True,
    )
    assert resultado_custom["total_bateram_meta"] == 2
    assert resultado_custom["total_nao_bateram_meta"] == 1
    assert resultado_custom["equipes_usando_veiculo_padrao"] == 2

    nomes_bateram = {item["equipe"] for item in resultado_custom["bateram_meta"]}
    assert nomes_bateram == {"Equipe A", "Equipe B"}

    eq_b = next(item for item in resultado_custom["bateram_meta"] if item["equipe"] == "Equipe B")
    assert eq_b["tipo_veiculo"] == "Carro"
    assert eq_b["meta"] == 1
    assert eq_b["percentual_atingido"] == 100.0
    assert eq_b["usando_veiculo_padrao"] is False


def test_config_padrao_persistencia_e_fallback(tmp_path) -> None:
    caminho = tmp_path / "config.json"

    inicial = carregar_config(caminho)
    assert inicial == config_padrao()
    assert inicial["metas"]["Moto"] == META_MOTO_PADRAO
    assert inicial["metas"]["Carro"] == META_CARRO_PADRAO
    assert inicial["veiculo_padrao"] == VEICULO_PADRAO

    salvo = salvar_config(
        {
            "metas": {"Moto": 450, "Carro": 80},
            "veiculo_padrao": "Moto",
            "mapa_veiculos": {"Equipe B": "carro", "  ": "Moto"},
            "modo_contagem_os": MODO_CONTAGEM_LINHAS,
        },
        caminho=caminho,
    )
    assert salvo["metas"] == {"Moto": 450, "Carro": 80}
    assert salvo["mapa_veiculos"] == {"Equipe B": "Carro"}
    assert salvo["modo_contagem_os"] == MODO_CONTAGEM_LINHAS

    recarregado = carregar_config(caminho)
    assert recarregado == salvo

    # Arquivo corrompido não pode quebrar a aplicação
    caminho.write_text("{json invalido", encoding="utf-8")
    assert carregar_config(caminho) == config_padrao()


def test_carregar_planilha_csv_ponto_e_virgula_remove_lgpd(tmp_path) -> None:
    caminho_csv = tmp_path / "base_teste.csv"
    _df_sintetico_base().to_csv(caminho_csv, index=False, sep=";")

    df_csv = carregar_planilha(caminho_csv)
    assert len(df_csv) == 8
    assert "nome_morador" not in df_csv.columns
    assert "endereco" not in df_csv.columns
    assert contar_os_ciclo(df_csv, "13/11-14/12", deduplicar_os=True)["os_realizadas"] == 3


def test_cache_parquet_local_sem_lgpd_e_com_hit(tmp_path) -> None:
    caminho_xlsx = tmp_path / "producao.xlsx"
    cache_dir = tmp_path / "cache"
    _df_sintetico_base().to_excel(caminho_xlsx, index=False, engine="openpyxl")

    df1, hit1 = carregar_arquivo_local_com_cache(caminho_xlsx, cache_dir=cache_dir)
    assert hit1 is False
    assert len(df1) == 8

    arquivos_cache = list(cache_dir.glob("*.parquet"))
    assert len(arquivos_cache) == 1

    # Garante que o arquivo Parquet salvo em disco também não contém colunas LGPD
    df_disco = pd.read_parquet(arquivos_cache[0])
    for col_proibida in COLUNAS_LGPD_PROIBIDAS:
        assert col_proibida not in df_disco.columns

    df2, hit2 = carregar_arquivo_local_com_cache(caminho_xlsx, cache_dir=cache_dir)
    assert hit2 is True
    assert len(df2) == 8
    assert contar_operadores(df2)["total_operadores"] == 4


def test_ordenar_ciclos_cronologicamente_e_resolver_formatos_naturais() -> None:
    ciclos_baguncados = [
        "10/01/2026",
        "10/11/2026",
        "10/04/2025",
        "10/12/2025",
        "10/11/2025",
        "10/10/2026",
    ]
    ordenados = ordenar_ciclos(ciclos_baguncados)
    assert ordenados == [
        "10/04/2025",
        "10/11/2025",
        "10/12/2025",
        "10/01/2026",
        "10/10/2026",
        "10/11/2026",
    ]

    # Formatos naturais inequívocos
    assert resolver_nome_ciclo("outubro de 2026", ordenados)["ciclo"] == "10/10/2026"
    assert resolver_nome_ciclo("out/26", ordenados)["ciclo"] == "10/10/2026"
    assert resolver_nome_ciclo("10/2026", ordenados)["ciclo"] == "10/10/2026"
    assert resolver_nome_ciclo("2026-10-10", ordenados)["ciclo"] == "10/10/2026"
    assert resolver_nome_ciclo("dezembro", ordenados)["ciclo"] == "10/12/2025"
    assert resolver_nome_ciclo("último ciclo", ordenados)["ciclo"] == "10/11/2026"
    assert resolver_nome_ciclo("ciclo anterior", ordenados)["ciclo"] == "10/10/2026"
    assert resolver_nome_ciclo("primeiro ciclo", ordenados)["ciclo"] == "10/04/2025"
    assert resolver_nome_ciclo("10/12-09/01", ordenados)["ciclo"] == "10/12/2025"
    assert resolver_nome_ciclo("10/11/2025-09/12/2025", ordenados)["ciclo"] == "10/11/2025"

    # Ambíguos (mês presente em 2025 e 2026) retornam sugestões precisas sem chutar
    amb_mes = resolver_nome_ciclo("novembro", ordenados)
    assert amb_mes["encontrado"] is False
    assert amb_mes["ambiguo"] is True
    assert amb_mes["ciclos_sugeridos"] == ["10/11/2025", "10/11/2026"]

    amb_int = resolver_nome_ciclo("13/11-14/12", ordenados)
    assert amb_int["encontrado"] is False
    assert amb_int["ambiguo"] is True
    assert amb_int["ciclos_sugeridos"] == ["10/11/2025", "10/11/2026"]
