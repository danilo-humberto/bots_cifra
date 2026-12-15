"""Testes automatizados da Fase 4: Painel de Produção, Metas, WhatsApp, PDF A4 Paisagem e Cadastro Rápido."""

from __future__ import annotations

import re
from typing import Any

import pandas as pd
import pytest

from dominio.corte.banco import (
    cadastrar_equipe_banco,
    consultar_painel_producao_banco,
    consultar_pendencias_cadastro_banco,
    listar_equipes_banco,
    obter_opcoes_filtros_painel_banco,
    reconstruir_banco_completo,
)
from core.config import MODO_CONTAGEM_LINHAS, MODO_CONTAGEM_UNICA
from dominio.corte.relatorios import (
    gerar_pdf_a4_paisagem,
    gerar_resumo_whatsapp,
)


def _criar_banco_fase4(tmp_path):
    """Cria base sintética completa com múltiplas regionais, sujeira em origem, SLA e equipe fora da lista."""
    fechamento_xlsx = tmp_path / "base_fase4.xlsx"
    equipes_xlsx = tmp_path / "equipes_fase4.xlsx"
    banco_path = tmp_path / "producao_fase4.duckdb"

    linhas: list[dict[str, Any]] = [
        # SER101T (ANA MOTO - Moto) — Metropolitana — 3 concluídas (1 OS repetida) + 1 improdutiva
        {
            "id": "1",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Secreto 1",
            "endereco": "Rua Privada 1",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:15",
            "inicio_sla": "10/10/26 07:00",
            "fim_sla": "10/10/26 12:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-001",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 25.50,
            "ciclo": "10/10/2026",
        },
        {
            "id": "2",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Secreto 2",
            "endereco": "Rua Privada 2",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "09:00 - 09:10",
            "inicio_sla": "10/10/26 07:00",
            "fim_sla": "10/10/26 12:00",
            "tipo_atividade": "Religação",
            "ordem_servico": "OS-002",
            "descricao_servico": "513910 - RELIGAÇÃO NORMAL",
            "motivo_nao_execucao": None,
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 30.00,
            "ciclo": "10/10/2026",
        },
        {
            "id": "3",
            "data": "11/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Secreto 3",
            "endereco": "Rua Privada 3",
            "bairro": "Jardins",
            "cidade": "Aracaju",
            "inicio_fim": "14:00 - 14:20",
            "inicio_sla": "11/10/26 08:00",
            "fim_sla": "11/10/26 10:00",  # Fora do SLA
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-003",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 25.50,
            "ciclo": "10/10/2026",
        },
        {
            "id": "4",
            "data": "11/10/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "Morador Secreto 4",
            "endereco": "Rua Privada 4",
            "bairro": "Jardins",
            "cidade": "Aracaju",
            "inicio_fim": "15:00 - 15:05",
            "inicio_sla": "11/10/26 08:00",
            "fim_sla": "11/10/26 18:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-004",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": "Imóvel fechado",
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 5.00,
            "ciclo": "10/10/2026",
        },
        # SER202T (BRUNO CARRO - Carro) — Sul — 2 concluídas (bate meta Carro=2 nos testes)
        {
            "id": "5",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Secreto 5",
            "endereco": "Rua Privada 5",
            "bairro": "Centro",
            "cidade": "Estância",
            "inicio_fim": "10:00 - 10:30",
            "inicio_sla": "10/10/26 08:00",
            "fim_sla": "10/10/26 18:00",
            "tipo_atividade": "Supressão",
            "ordem_servico": "OS-005",
            "descricao_servico": "513950 - SUPRESSÃO RAMAL",
            "motivo_nao_execucao": None,
            "equipe": "-> SER202T",
            "origem": "SUL",
            "Valor Item": 120.00,
            "ciclo": "10/10/2026",
        },
        {
            "id": "6",
            "data": "11/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Secreto 6",
            "endereco": "Rua Privada 6",
            "bairro": "Centro",
            "cidade": "Estância",
            "inicio_fim": "11:00 - 11:40",
            "inicio_sla": "11/10/26 08:00",
            "fim_sla": "11/10/26 18:00",
            "tipo_atividade": "Supressão",
            "ordem_servico": "OS-006",
            "descricao_servico": "513950 - SUPRESSÃO RAMAL",
            "motivo_nao_execucao": None,
            "equipe": "-> SER202T",
            "origem": "Sul",
            "Valor Item": 120.00,
            "ciclo": "10/10/2026",
        },
        # SER303T (CARLA ZERADA - Moto) — Norte — apenas 1 improdutiva (0 concluídas -> testar ocultar_zerados)
        {
            "id": "7",
            "data": "10/10/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "Morador Secreto 7",
            "endereco": "Rua Privada 7",
            "bairro": "Centro",
            "cidade": "Propriá",
            "inicio_fim": "09:00 - 09:05",
            "inicio_sla": "10/10/26 08:00",
            "fim_sla": "10/10/26 18:00",
            "tipo_atividade": "Religação",
            "ordem_servico": "OS-007",
            "descricao_servico": "513910 - RELIGAÇÃO NORMAL",
            "motivo_nao_execucao": "Endereço não localizado",
            "equipe": "-> SER303T",
            "origem": "NORTE",
            "Valor Item": 0.00,
            "ciclo": "10/10/2026",
        },
        # SER739T (SEM CADASTRO TOA) — origem suja (chave composta) -> deve virar "Sem Regional"
        {
            "id": "8",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Secreto 8",
            "endereco": "Rua Privada 8",
            "bairro": "Centro",
            "cidade": "Lagarto",
            "inicio_fim": "10:00 - 10:12",
            "inicio_sla": "10/10/26 08:00",
            "fim_sla": "10/10/26 18:00",
            "tipo_atividade": "2",  # tipo numérico sujo para testar ordenação
            "ordem_servico": "OS-008",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "equipe": "-> SER739T",
            "origem": "3150726_1308858_03/09/26_concluído",
            "Valor Item": 25.50,
            "ciclo": "10/10/2026",
        },
    ]

    with pd.ExcelWriter(fechamento_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(linhas).to_excel(writer, sheet_name="10-10", index=False)

    df_equipes = pd.DataFrame(
        [
            {
                "CÓDIGO": "SER101T",
                "COLABORADOR": "ANA MOTO",
                "FUNÇÃO": "AGENTE COMERCIAL",
                "CONTRATO": "CORTE E RELIGAÇÃO",
                "CIDADE": "ARACAJU",
                "META": 500,
                "": "Moto",
            },
            {
                "CÓDIGO": "SER202T",
                "COLABORADOR": "BRUNO CARRO",
                "FUNÇÃO": "AGENTE COMERCIAL",
                "CONTRATO": "CORTE E RELIGAÇÃO",
                "CIDADE": "ESTÂNCIA",
                "META": 60,
                "": "Carro",
            },
            {
                "CÓDIGO": "SER303T",
                "COLABORADOR": "CARLA ZERADA",
                "FUNÇÃO": "AGENTE COMERCIAL",
                "CONTRATO": "CORTE E RELIGAÇÃO",
                "CIDADE": "PROPRIÁ",
                "META": 500,
                "": "Moto",
            },
        ]
    )
    with pd.ExcelWriter(equipes_xlsx, engine="openpyxl") as writer:
        df_equipes.to_excel(writer, sheet_name="Códigos TOA", index=False)

    reconstruir_banco_completo(
        fechamento_xlsx,
        fonte_equipes=equipes_xlsx,
        caminho_banco=banco_path,
    )
    return banco_path


def test_opcoes_filtros_normaliza_regionais_e_ordena_atividades(tmp_path):
    banco_path = _criar_banco_fase4(tmp_path)
    opcoes = obter_opcoes_filtros_painel_banco(banco_path, ciclo="10/10/2026")

    assert opcoes["regionais"] == ["Metropolitana", "Norte", "Sul", "Sem Regional"]
    assert opcoes["veiculos"] == ["Moto", "Carro"]
    assert "Aracaju" in opcoes["cidades"]
    assert "Estância" in opcoes["cidades"]
    # Valor numérico sujo "2" deve ir para o final da lista de tipos de atividade
    assert opcoes["tipos_atividade"][-1] == "2"
    assert "Suspensão" in opcoes["tipos_atividade"]


def test_consultar_painel_kpis_hierarquia_filtros_e_ocultar_zerados(tmp_path):
    banco_path = _criar_banco_fase4(tmp_path)

    # 1. Consulta geral com metas reduzidas para testar atingimento
    res = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        metas_config={"Moto": 3, "Carro": 2},
        modo_contagem_os=MODO_CONTAGEM_UNICA,
        ocultar_zerados=False,
    )
    assert res["encontrado"] is True
    kpis = res["kpis"]
    assert kpis["concluidas"] == 6
    assert kpis["improdutivas"] == 2
    assert kpis["total_os"] == 8
    assert kpis["taxa_execucao_pct"] == 75.0
    assert kpis["faturamento_total"] == pytest.approx(351.50, abs=0.01)
    assert kpis["total_equipes"] == 4
    # ANA MOTO (3/3) e BRUNO CARRO (2/2) bateram; CARLA (0/3) e SER739T (1/3) não
    assert kpis["equipes_bateram_meta"] == 2
    assert len(res["regionais"]) == 4

    # 2. Ocultar zerados remove CARLA ZERADA (0 concluídas)
    res_sem_zero = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        metas_config={"Moto": 3, "Carro": 2},
        ocultar_zerados=True,
    )
    nomes = {e["nome_equipe"] for e in res_sem_zero["equipes"]}
    assert "CARLA ZERADA" not in nomes
    assert "ANA MOTO" in nomes
    assert "BRUNO CARRO" in nomes

    # 3. Filtros combinados: Regional=Sul + Veículo=Carro
    res_filtro = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        regionais=["Sul"],
        veiculos=["Carro"],
        metas_config={"Moto": 3, "Carro": 2},
    )
    assert res_filtro["kpis"]["total_equipes"] == 1
    assert res_filtro["kpis"]["concluidas"] == 2
    assert res_filtro["kpis"]["faturamento_total"] == pytest.approx(240.00, abs=0.01)
    assert res_filtro["detalhes_equipe_unica"] is not None
    assert res_filtro["detalhes_equipe_unica"]["nome_equipe"] == "BRUNO CARRO"
    assert res_filtro["detalhes_equipe_unica"]["bateu_meta"] is True

    # 4. Modo 1 equipe (ANA MOTO) traz top serviços e top motivos de improdutiva
    res_ana = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        equipes=["ANA MOTO"],
        metas_config={"Moto": 5, "Carro": 2},
        modo_contagem_os=MODO_CONTAGEM_LINHAS,
    )
    eq_u = res_ana["detalhes_equipe_unica"]
    assert eq_u is not None
    assert eq_u["concluidas"] == 3
    assert eq_u["improdutivas"] == 1
    assert eq_u["saldo_meta"] == 2
    assert eq_u["bateu_meta"] is False
    assert len(eq_u["top_servicos"]) >= 1
    assert eq_u["top_motivos_improd"][0]["motivo"] == "Imóvel fechado"


def test_cadastrar_equipe_fora_da_lista_resolve_pendencia_no_duckdb(tmp_path):
    banco_path = _criar_banco_fase4(tmp_path)

    pend_antes = consultar_pendencias_cadastro_banco(banco_path)
    assert pend_antes["total_equipes_sem_cadastro"] == 1
    assert pend_antes["equipes_sem_cadastro"][0]["chave_norm"] == "739"

    cad = cadastrar_equipe_banco(
        codigo_equipe="-> SER739T",
        colaborador="DIEGO NOVATO",
        tipo_veiculo="Carro",
        contrato="CORTE E RELIGAÇÃO",
        cidade="LAGARTO",
        funcao="AGENTE COMERCIAL",
        caminho_banco=banco_path,
    )
    assert cad["codigo_equipe_norm"] == "739"
    assert cad["colaborador"] == "DIEGO NOVATO"
    assert cad["tipo_veiculo"] == "Carro"
    assert cad["ja_existia"] is False

    # Pendência deve ter sido zerada automaticamente
    pend_depois = consultar_pendencias_cadastro_banco(banco_path)
    assert pend_depois["total_equipes_sem_cadastro"] == 0

    # Equipe deve constar na tabela `equipes` e no painel enriquecido
    equipes = listar_equipes_banco(banco_path)
    assert any(e["codigo_equipe_norm"] == "739" and e["colaborador"] == "DIEGO NOVATO" for e in equipes)

    res_painel = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        equipes=["DIEGO NOVATO"],
    )
    assert res_painel["kpis"]["total_equipes"] == 1
    assert res_painel["equipes"][0]["tipo_veiculo"] == "Carro"
    assert res_painel["equipes"][0]["equipe_cadastrada"] is True

    # Validação de erro para entradas inválidas
    with pytest.raises(ValueError):
        cadastrar_equipe_banco("", "ALGUEM", caminho_banco=banco_path)
    with pytest.raises(ValueError):
        cadastrar_equipe_banco("999", "   ", caminho_banco=banco_path)


def test_resumo_whatsapp_e_pdf_a4_paisagem(tmp_path):
    banco_path = _criar_banco_fase4(tmp_path)

    # 1. Múltiplas equipes
    dados_geral = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        metas_config={"Moto": 3, "Carro": 2},
    )
    wpp_geral = gerar_resumo_whatsapp(dados_geral)
    assert "RESUMO DE PRODUÇÃO & METAS" in wpp_geral
    assert "QUEBRA POR REGIONAL" in wpp_geral
    assert "Metropolitana" in wpp_geral
    assert "TOP 5 EQUIPES" not in wpp_geral
    assert "PONTO DE ATENÇÃO" not in wpp_geral
    assert "TOP 10 PIORES EQUIPES — CARRO" in wpp_geral
    assert "TOP 10 PIORES EQUIPES — MOTO" in wpp_geral
    assert "Morador Secreto" not in wpp_geral  # Blindagem LGPD

    pdf_a4 = gerar_pdf_a4_paisagem(dados_geral)
    assert pdf_a4.startswith(b"%PDF-")
    assert len(pdf_a4) > 1500
    # Verifica dimensão A4 paisagem (841.89 x 595.28 pt)
    assert b"841.89 595.28" in pdf_a4
    assert b"Morador Secreto" not in pdf_a4

    # 2. Equipe única -> WhatsApp e PDF A4 Paisagem válidos e LGPD-safe
    dados_uma = consultar_painel_producao_banco(
        banco_path,
        ciclo="10/10/2026",
        equipes=["ANA MOTO"],
        metas_config={"Moto": 5, "Carro": 2},
    )
    wpp_uma = gerar_resumo_whatsapp(dados_uma, filtros={"equipes": ["ANA MOTO"]})
    assert "ANA MOTO" in wpp_uma
    assert "TOP 10 PIORES EQUIPES" not in wpp_uma
    assert "Imóvel fechado" in wpp_uma
    assert "Morador Secreto" not in wpp_uma

    pdf_a4_uma = gerar_pdf_a4_paisagem(dados_uma, filtros={"equipes": ["ANA MOTO"]})
    assert pdf_a4_uma.startswith(b"%PDF-")
    assert b"841.89 595.28" in pdf_a4_uma
    assert b"Morador Secreto" not in pdf_a4_uma


def test_resumo_whatsapp_top10_piores_separados_carro_e_moto():
    equipes_carro = [
        {
            "regional": "Metropolitana" if i % 2 == 0 else "Sul",
            "nome_equipe": f"EQUIPE CARRO {i:02d}",
            "tipo_veiculo": "Carro",
            "concluidas": i * 5,
            "meta": 60,
            "pct_meta": round((i * 5 / 60) * 100.0, 1),
            "saldo_meta": max(0, 60 - i * 5),
            "bateu_meta": (i * 5) >= 60,
        }
        for i in range(1, 13)
    ]
    equipes_moto = [
        {
            "regional": "Norte" if i % 2 == 0 else "Sul",
            "nome_equipe": f"EQUIPE MOTO {i:02d}",
            "tipo_veiculo": "Moto",
            "concluidas": i * 40,
            "meta": 500,
            "pct_meta": round((i * 40 / 500) * 100.0, 1),
            "saldo_meta": max(0, 500 - i * 40),
            "bateu_meta": (i * 40) >= 500,
        }
        for i in range(1, 13)
    ]
    # Equipe dividida em duas regionais: 490 + 20 = 510/500 (102,0% -> meta batida)
    equipe_multi_reg = [
        {
            "regional": "Metropolitana",
            "nome_equipe": "EQUIPE MOTO MULTI",
            "tipo_veiculo": "Moto",
            "concluidas": 490,
            "meta": 500,
            "pct_meta": 98.0,
            "saldo_meta": 10,
            "bateu_meta": False,
        },
        {
            "regional": "Sul",
            "nome_equipe": "EQUIPE MOTO MULTI",
            "tipo_veiculo": "Moto",
            "concluidas": 20,
            "meta": 500,
            "pct_meta": 4.0,
            "saldo_meta": 480,
            "bateu_meta": False,
        },
    ]

    payload = {
        "ciclo_selecionado": "10/10/2026",
        "metas_aplicadas": {"Moto": 500, "Carro": 60},
        "kpis": {
            "total_os": 5000,
            "concluidas": 4000,
            "improdutivas": 1000,
            "taxa_execucao_pct": 80.0,
            "sla_pct": 75.0,
            "faturamento_total": 120000.0,
            "total_equipes": 25,
            "equipes_bateram_meta": 2,
        },
        "regionais": [],
        "equipes": equipes_carro + equipes_moto + equipe_multi_reg,
        "detalhes_equipe_unica": None,
    }

    wpp = gerar_resumo_whatsapp(payload)
    assert "TOP 5 EQUIPES" not in wpp
    assert "PONTO DE ATENÇÃO" not in wpp
    assert "🚗 *TOP 10 PIORES EQUIPES — CARRO*" in wpp
    assert "🏍️ *TOP 10 PIORES EQUIPES — MOTO*" in wpp

    bloco_carro = wpp.split("🚗 *TOP 10 PIORES EQUIPES — CARRO*")[1].split(
        "🏍️ *TOP 10 PIORES EQUIPES — MOTO*"
    )[0]
    linhas_carro = [ln for ln in bloco_carro.splitlines() if ln.strip()]
    assert len(linhas_carro) == 10
    assert linhas_carro[0].startswith("1. 🔻 *EQUIPE CARRO 01*")
    assert linhas_carro[-1].startswith("10. 🔻 *EQUIPE CARRO 10*")
    assert "EQUIPE CARRO 11" not in bloco_carro
    assert "EQUIPE CARRO 12" not in bloco_carro

    bloco_moto = wpp.split("🏍️ *TOP 10 PIORES EQUIPES — MOTO*")[1].split(
        "_Gerado via Bot Corte Sergipe"
    )[0]
    linhas_moto = [ln for ln in bloco_moto.splitlines() if ln.strip()]
    assert len(linhas_moto) == 10
    assert linhas_moto[0].startswith("1. 🔻 *EQUIPE MOTO 01*")
    assert linhas_moto[-1].startswith("10. 🔻 *EQUIPE MOTO 10*")
    assert "EQUIPE MOTO 11" not in bloco_moto
    assert "EQUIPE MOTO 12" not in bloco_moto
    assert "EQUIPE MOTO MULTI" not in bloco_moto

    # Filtro apenas de Moto -> bloco de Carro não deve aparecer
    payload_so_moto = dict(payload, equipes=equipes_moto[:3])
    wpp_so_moto = gerar_resumo_whatsapp(payload_so_moto)
    assert "TOP 10 PIORES EQUIPES — CARRO" not in wpp_so_moto
    assert "TOP 10 PIORES EQUIPES — MOTO" in wpp_so_moto

    # Equipes de Carro com meta batida -> exibe selo verde e "meta batida" sem "faltam 0"
    payload_carros_ok = dict(
        payload,
        equipes=[
            {
                "regional": "Norte",
                "nome_equipe": "EQUIPE CARRO TOP 1",
                "tipo_veiculo": "Carro",
                "concluidas": 75,
                "meta": 60,
                "pct_meta": 125.0,
                "saldo_meta": 0,
                "bateu_meta": True,
            },
            {
                "regional": "Sul",
                "nome_equipe": "EQUIPE CARRO TOP 2",
                "tipo_veiculo": "Carro",
                "concluidas": 65,
                "meta": 60,
                "pct_meta": 108.3,
                "saldo_meta": 0,
                "bateu_meta": True,
            },
        ],
    )
    wpp_carros_ok = gerar_resumo_whatsapp(payload_carros_ok)
    assert "TOP 10 PIORES EQUIPES — CARRO" in wpp_carros_ok
    assert "TOP 10 PIORES EQUIPES — MOTO" not in wpp_carros_ok
    assert "1. ✅ *EQUIPE CARRO TOP 2* (Sul): 65/60 (108,3%) — meta batida" in wpp_carros_ok
    assert "2. ✅ *EQUIPE CARRO TOP 1* (Norte): 75/60 (125,0%) — meta batida" in wpp_carros_ok
    assert "faltam 0" not in wpp_carros_ok
