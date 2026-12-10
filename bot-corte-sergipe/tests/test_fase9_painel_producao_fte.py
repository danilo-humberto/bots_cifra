"""Testes automatizados da Fase 9 — Painel de Produção, Metas & Relatórios Mobile/A4 (FTE & Recadastro)."""

from __future__ import annotations

import csv
import io
import re
import sys
from pathlib import Path
from typing import Any

import pytest

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import dominio.fte.banco as banco_fte  # noqa: E402
from core.contratos import CONTRATO_FTE, mensagem_capacidade_ausente  # noqa: E402
from dominio.fte.ui_producao import (  # noqa: E402
    OPCOES_ORDENACAO_FTE,
    ordenar_agentes_fte,
    ordenar_equipes_fte,
    ordenar_regionais_fte,
)
from dominio.fte.relatorios import (  # noqa: E402
    gerar_csv_producao_fte,
    gerar_pdf_a4_paisagem_fte,
    gerar_pdf_mobile_fte,
    gerar_resumo_whatsapp_fte,
)

# Valores PII sintéticos para validar blindagem LGPD em 100% das saídas
_SEGREDOS_LGPD = (
    "999.888.777-66",
    "Morador Secreto Fase9",
    "79988776655",
    "sigilo.fase9@teste.local",
    "Rua Confidencial 404",
    "LIG-SIGILO-404",
    "-1091234",
    "-3705432",
)


def _montar_csv_bytes(linhas: list[dict[str, str]]) -> bytes:
    colunas = [
        "NRVISITA",
        "AGENTE",
        "SITUACAO",
        "FASE",
        "LIGACAO",
        "LATITUDE",
        "LONGITUDE",
        "DATAHORAFIM",
        "tipoApontamento",
        "tipoApontamento_Sl_rec",
        "fraudeConstatada",
        "estado",
        "municipio",
        "cmrClas_municipio",
        "municipio_Sl_rec",
        "bairro",
        "sitImovel",
        "sitImovel_Sl_rec",
        "moradorCpfCnpj_Sl_rec",
        "nomeMorador_Sl_rec",
        "telefoneCelular_Sl_rec",
        "email_sl_rec",
        "endereco",
        "observacao",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=colunas, delimiter=";", extrasaction="ignore")
    writer.writeheader()
    for row in linhas:
        writer.writerow({c: row.get(c, "") for c in colunas})
    return buf.getvalue().encode("utf-8-sig")


def _linha_padrao(**sobrescritas: str) -> dict[str, str]:
    base = {
        "NRVISITA": "1000",
        "AGENTE": "RUAN SANTANA SANTOS",
        "SITUACAO": "Finalizada",
        "FASE": "1° Visita",
        "LIGACAO": "LIG-SIGILO-404",
        "LATITUDE": "-1091234",
        "LONGITUDE": "-3705432",
        "DATAHORAFIM": "06/12/2026 08:15:00",
        "tipoApontamento": "",
        "tipoApontamento_Sl_rec": "",
        "fraudeConstatada": "",
        "estado": "SE",
        "municipio": "",
        "cmrClas_municipio": "",
        "municipio_Sl_rec": "",
        "bairro": "Centro",
        "sitImovel": "Ocupado",
        "sitImovel_Sl_rec": "",
        "moradorCpfCnpj_Sl_rec": "999.888.777-66",
        "nomeMorador_Sl_rec": "Morador Secreto Fase9",
        "telefoneCelular_Sl_rec": "79988776655",
        "email_sl_rec": "sigilo.fase9@teste.local",
        "endereco": "Rua Confidencial 404",
        "observacao": "Observação privada do morador",
    }
    base.update(sobrescritas)
    return base


def _criar_banco_fase9(tmp_path: Path) -> Path:
    """Cria base FTE sintética com 2 CSVs, 2 datas, 3 regionais, 5 categorias e 2 fora da lista."""
    db_path = tmp_path / "fte_fase9.duckdb"
    banco_fte.inicializar_banco_fte(db_path, popular_agentes_padrao=True)

    # Arquivo 1 (06/12/2026): Lagarto Equipe 1 (SUL), Gloria Equipe 1 (NORTE) e 1 fora da lista
    arq1_linhas = [
        _linha_padrao(
            NRVISITA="9101",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="06/12/2026 08:10:00",
            tipoApontamento_Sl_rec="Ligação Nova",
            municipio_Sl_rec="Lagarto",  # coalescência via 3o bloco
        ),
        _linha_padrao(
            NRVISITA="9102",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="06/12/2026 08:30:00",
            tipoApontamento_Sl_rec="Ativação Comercial",
            cmrClas_municipio="Riachão do Dantas",  # coalescência via 2o bloco
        ),
        _linha_padrao(
            NRVISITA="9103",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="Finalizada",
            DATAHORAFIM="06/12/2026 09:00:00",
            tipoApontamento="Cliente Ausente",
            municipio="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="9104",
            AGENTE="BRUNA SANTANA DE JESUS",
            SITUACAO="Finalizada",
            DATAHORAFIM="06/12/2026 09:20:00",
            tipoApontamento="Recusa",
            municipio="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="9105",
            AGENTE="JEFERSON YURE SILVA OLIVEIRA",
            SITUACAO="Finalizada",
            DATAHORAFIM="06/12/2026 10:00:00",
            tipoApontamento="Fraude Constatada",
            fraudeConstatada="By-pass",
            municipio="Nossa Senhora da Glória",
        ),
        _linha_padrao(
            NRVISITA="9106",
            AGENTE="NOVATO ALIAS TESTE",  # fora da lista -> será vinculado como alias
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="06/12/2026 11:00:00",
            tipoApontamento_Sl_rec="Ligação Nova",
            municipio_Sl_rec="Lagarto",
        ),
    ]

    # Arquivo 2 (07/12/2026): Equipe 1 (METROPOLITANA via alias oficial), mais visitas RUAN e 1 novo fora da lista
    arq2_linhas = [
        _linha_padrao(
            NRVISITA="9201",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="Finalizada",
            DATAHORAFIM="07/12/2026 08:15:00",
            tipoApontamento="Cadastro Atualizado",  # OUTROS
            municipio="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="9202",
            AGENTE="JULIANA IDALINO",  # alias oficial -> JULIANA IDALINO DE FRANCA (Equipe 1 / METROPOLITANA)
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="07/12/2026 09:05:00",
            tipoApontamento_Sl_rec="Ligação Nova",
            municipio_Sl_rec="Aracaju",
        ),
        _linha_padrao(
            NRVISITA="9203",
            AGENTE="JULIANA IDALINO",
            SITUACAO="Finalizada",
            DATAHORAFIM="07/12/2026 09:40:00",
            tipoApontamento="Cliente Ausente",
            municipio="Nossa Senhora do Socorro",
        ),
        _linha_padrao(
            NRVISITA="9204",
            AGENTE="AGENTE EXTERNO NOVO",  # fora da lista -> será cadastrado como novo agente
            SITUACAO="Finalizada",
            DATAHORAFIM="07/12/2026 10:30:00",
            tipoApontamento="Imóvel Fechado",  # OUTROS
            municipio="São Cristóvão",
        ),
    ]

    banco_fte.carregar_arquivos_fte(
        [
            ("carga_dia_06.csv", _montar_csv_bytes(arq1_linhas)),
            ("carga_dia_07.csv", _montar_csv_bytes(arq2_linhas)),
        ],
        caminho_banco=db_path,
        modo="substituir",
        deduplicar_nr_visita=True,
    )
    return db_path


# =============================================================================
# 1. Opções de Filtros e Consultas do Painel FTE
# =============================================================================
def test_opcoes_filtros_painel_fte(tmp_path: Path) -> None:
    db_path = _criar_banco_fase9(tmp_path)
    opcoes = banco_fte.obter_opcoes_filtros_painel_fte(db_path)

    assert opcoes["datas_disponiveis"] == ["2026-12-06", "2026-12-07"]
    assert opcoes["data_min"] == "2026-12-06"
    assert opcoes["data_max"] == "2026-12-07"
    assert opcoes["nomes_arquivos"] == ["carga_dia_06.csv", "carga_dia_07.csv"]
    assert opcoes["regionais"] == [
        "REGIONAL SUL",
        "REGIONAL NORTE",
        "REGIONAL METROPOLITANA",
        "SEM CADASTRO",
    ]
    assert "Lagarto Equipe 1" in opcoes["equipes_por_regional"]["REGIONAL SUL"]
    assert opcoes["classificacoes"] == ["VENDAS", "AUSENTE", "RECUSA", "FRAUDE", "OUTROS"]
    # Coalescência dos 3 blocos de município
    for mun in ("Aracaju", "Lagarto", "Nossa Senhora da Glória", "Nossa Senhora do Socorro", "Riachão do Dantas", "São Cristóvão"):
        assert mun in opcoes["municipios"]


def test_consultar_painel_kpis_hierarquia_metas_e_filtros(tmp_path: Path) -> None:
    db_path = _criar_banco_fase9(tmp_path)

    # Consulta geral com meta editável = 3 por agente
    res = banco_fte.consultar_painel_producao_fte(
        db_path,
        meta_por_agente=3,
        ocultar_zerados=False,
    )
    assert res["encontrado"] is True
    assert res["periodo_label"] == "06/12/2026 a 07/12/2026"
    kpis = res["kpis"]
    # 10 visitas totais: 4 VENDAS (9101, 9102, 9106, 9202), 2 AUSENTE, 1 RECUSA, 1 FRAUDE, 2 OUTROS
    assert kpis["total"] == 10
    assert kpis["vendas"] == 4
    assert kpis["ausente"] == 2
    assert kpis["recusa"] == 1
    assert kpis["fraude"] == 1
    assert kpis["outros"] == 2
    assert kpis["taxa_conversao_pct"] == 40.0
    assert kpis["agentes_cadastrados"] == 108
    assert kpis["meta_total"] == 324  # 108 * 3
    # Apenas RUAN SANTANA SANTOS tem 4 >= 3
    assert kpis["agentes_bateram_meta"] == 1
    assert kpis["total_visitas_fora_lista"] == 2
    assert len(res["agentes_fora_lista"]) == 2

    # Filtro por regional usando forma curta ("Sul") + ocultar zerados NÃO pode reduzir meta proporcional da equipe!
    res_sul = banco_fte.consultar_painel_producao_fte(
        db_path,
        regionais=["Sul"],
        equipes=["Lagarto Equipe 1"],
        meta_por_agente=4,
        ocultar_zerados=True,
    )
    assert res_sul["kpis"]["total"] == 5  # RUAN (4) + BRUNA (1)
    assert res_sul["kpis"]["vendas"] == 2
    assert res_sul["kpis"]["ausente"] == 1
    assert res_sul["kpis"]["recusa"] == 1
    assert res_sul["kpis"]["outros"] == 1
    # Lagarto Equipe 1 possui 5 agentes cadastrados -> meta proporcional deve permanecer 5 * 4 = 20!
    eq_lagarto = res_sul["equipes"][0]
    assert eq_lagarto["agentes_cadastrados"] == 5
    assert eq_lagarto["agentes_exibidos"] == 2
    assert eq_lagarto["meta_equipe"] == 20
    assert eq_lagarto["pct_meta"] == 25.0
    assert "Lagarto" in eq_lagarto["municipios"]
    assert "Riachão do Dantas" in eq_lagarto["municipios"]
    assert res_sul["detalhes_equipe_unica"] is not None
    assert len(res_sul["detalhes_equipe_unica"]["top_apontamentos"]) >= 1

    # Filtro por período (apenas 07/12/2026) + arquivo
    res_dia7 = banco_fte.consultar_painel_producao_fte(
        db_path,
        data_inicio="2026-12-07",
        data_fim="2026-12-07",
        arquivos=["carga_dia_07.csv"],
        ocultar_zerados=True,
    )
    assert res_dia7["periodo_label"] == "07/12/2026"
    assert res_dia7["kpis"]["total"] == 4
    assert res_dia7["kpis"]["vendas"] == 1

    # Filtro por classificação + município + busca por alias/acento
    res_busca = banco_fte.consultar_painel_producao_fte(
        db_path,
        municipios=["Nossa Senhora da Glória"],
        classificacoes=["FRAUDE"],
        busca_agente="jeferson",
        ocultar_zerados=True,
    )
    assert res_busca["kpis"]["total"] == 1
    assert res_busca["kpis"]["fraude"] == 1
    assert res_busca["agentes"][0]["nome"] == "JEFERSON YURE SILVA OLIVEIRA"


def test_ordenacao_todas_colunas_painel_fte(tmp_path: Path) -> None:
    db_path = _criar_banco_fase9(tmp_path)
    dados = banco_fte.consultar_painel_producao_fte(
        db_path,
        meta_por_agente=3,
        ocultar_zerados=True,
    )
    for campo in OPCOES_ORDENACAO_FTE:
        ag_desc = ordenar_agentes_fte(dados["agentes"], campo, decrescente=True)
        ag_asc = ordenar_agentes_fte(dados["agentes"], campo, decrescente=False)
        assert len(ag_desc) == len(dados["agentes"])
        assert len(ag_asc) == len(dados["agentes"])

        eq_desc = ordenar_equipes_fte(dados["equipes"], campo, decrescente=True)
        assert eq_desc[-1]["eh_sem_cadastro"] is True

        reg_desc = ordenar_regionais_fte(dados["regionais"], campo, decrescente=True)
        assert reg_desc[-1]["eh_sem_cadastro"] is True


# =============================================================================
# 2. Fluxo de Agentes Fora da Lista (Vincular Alias e Cadastrar Novo Agente)
# =============================================================================
def test_resolver_agentes_fora_lista_alias_e_novo_cadastro(tmp_path: Path) -> None:
    db_path = _criar_banco_fase9(tmp_path)

    antes = banco_fte.consultar_painel_producao_fte(db_path, meta_por_agente=4)
    assert len(antes["agentes_fora_lista"]) == 2
    assert antes["kpis"]["total_visitas_fora_lista"] == 2

    # 1. Vincular NOVATO ALIAS TESTE como alias de BRUNA SANTANA DE JESUS (Lagarto Equipe 1)
    banco_fte.vincular_alias_agente_fte(
        "BRUNA SANTANA DE JESUS",
        "NOVATO ALIAS TESTE",
        caminho_banco=db_path,
    )
    meio = banco_fte.consultar_painel_producao_fte(
        db_path,
        equipes=["Lagarto Equipe 1"],
        meta_por_agente=4,
        ocultar_zerados=True,
    )
    bruna = next(a for a in meio["agentes"] if a["nome"] == "BRUNA SANTANA DE JESUS")
    assert bruna["total"] == 2
    assert bruna["vendas"] == 1
    assert bruna["recusa"] == 1
    assert len(meio["agentes_fora_lista"]) == 1

    # 2. Cadastrar AGENTE EXTERNO NOVO em Regional + Equipe
    banco_fte.salvar_agente_fte(
        nome_oficial="AGENTE EXTERNO NOVO",
        regional="REGIONAL METROPOLITANA",
        equipe="Equipe 2",
        caminho_banco=db_path,
    )
    depois = banco_fte.consultar_painel_producao_fte(db_path, meta_por_agente=4)
    assert len(depois["agentes_fora_lista"]) == 0
    assert depois["kpis"]["total_visitas_fora_lista"] == 0
    assert depois["kpis"]["agentes_cadastrados"] == 109
    assert all(not r["eh_sem_cadastro"] for r in depois["regionais"])
    novo_ag = next(a for a in depois["agentes"] if a["nome"] == "AGENTE EXTERNO NOVO")
    assert novo_ag["regional"] == "REGIONAL METROPOLITANA"
    assert novo_ag["equipe"] == "Equipe 2"
    assert novo_ag["total"] == 1


# =============================================================================
# 3. Exportação WhatsApp, CSV, PDF Mobile (1 página 1 equipe) e PDF A4 + LGPD
# =============================================================================
def _assert_sem_pii_texto(texto: str) -> None:
    for segredo in _SEGREDOS_LGPD:
        assert segredo not in texto


def test_exportacoes_whatsapp_csv_pdf_mobile_e_a4_lgpd_safe(tmp_path: Path) -> None:
    db_path = _criar_banco_fase9(tmp_path)

    # 1. Modo Geral (múltiplas equipes e regionais)
    dados_geral = banco_fte.consultar_painel_producao_fte(
        db_path,
        meta_por_agente=3,
        ocultar_zerados=True,
    )
    wpp_geral = gerar_resumo_whatsapp_fte(dados_geral)
    assert "RESUMO DE PRODUÇÃO & METAS — FTE & RECADASTRO" in wpp_geral
    assert "QUEBRA POR REGIONAL" in wpp_geral
    assert "TOP 5 AGENTES" in wpp_geral
    _assert_sem_pii_texto(wpp_geral)

    csv_bytes = gerar_csv_producao_fte(dados_geral)
    csv_texto = csv_bytes.decode("utf-8-sig")
    assert "Regional;Equipe;Agente;Cadastrado;Vendas;Ausente;Recusa;Fraude;Outros;Total" in csv_texto
    assert "RUAN SANTANA SANTOS" in csv_texto
    _assert_sem_pii_texto(csv_texto)

    pdf_mob_multi = gerar_pdf_mobile_fte(dados_geral)
    assert pdf_mob_multi.startswith(b"%PDF-")
    assert b"340.16 609.45" in pdf_mob_multi
    for segredo in _SEGREDOS_LGPD:
        assert segredo.encode("latin-1") not in pdf_mob_multi

    pdf_a4 = gerar_pdf_a4_paisagem_fte(dados_geral)
    assert pdf_a4.startswith(b"%PDF-")
    assert b"841.89 595.28" in pdf_a4
    for segredo in _SEGREDOS_LGPD:
        assert segredo.encode("latin-1") not in pdf_a4

    # 2. Modo Equipe Única -> PDF Mobile DEVE ter exatamente 1 página (120x215mm)
    dados_eq = banco_fte.consultar_painel_producao_fte(
        db_path,
        equipes=["Lagarto Equipe 1"],
        meta_por_agente=3,
        ocultar_zerados=False,
    )
    wpp_eq = gerar_resumo_whatsapp_fte(dados_eq, filtros={"equipes": ["Lagarto Equipe 1"]})
    assert "EQUIPE: Lagarto Equipe 1" in wpp_eq
    assert "RUAN SANTANA SANTOS" in wpp_eq
    _assert_sem_pii_texto(wpp_eq)

    pdf_mob_eq = gerar_pdf_mobile_fte(dados_eq, filtros={"equipes": ["Lagarto Equipe 1"]})
    assert pdf_mob_eq.startswith(b"%PDF-")
    assert b"340.16 609.45" in pdf_mob_eq
    assert re.search(rb"/Count\s+1\b[^>]*?/Type\s*/Pages\b", pdf_mob_eq, flags=re.DOTALL) is not None

    # 3. Equipe grande (11 agentes) no modo 1 equipe ainda deve manter 1 página única!
    for i in range(6):
        banco_fte.salvar_agente_fte(
            nome_oficial=f"AGENTE EXTRA {i + 1}",
            regional="REGIONAL SUL",
            equipe="Lagarto Equipe 1",
            caminho_banco=db_path,
        )
    dados_eq_grande = banco_fte.consultar_painel_producao_fte(
        db_path,
        equipes=["Lagarto Equipe 1"],
        meta_por_agente=3,
    )
    assert len(dados_eq_grande["detalhes_equipe_unica"]["agentes"]) == 11
    pdf_mob_grande = gerar_pdf_mobile_fte(dados_eq_grande)
    assert re.search(rb"/Count\s+1\b[^>]*?/Type\s*/Pages\b", pdf_mob_grande, flags=re.DOTALL) is not None


# =============================================================================
# 4. Casos de Borda e Capacidades Ausentes
# =============================================================================
def test_casos_borda_e_avisos_capacidades_ausentes(tmp_path: Path) -> None:
    db_vazio = tmp_path / "fte_vazio.duckdb"
    banco_fte.inicializar_banco_fte(db_vazio, popular_agentes_padrao=True)

    res_vazio = banco_fte.consultar_painel_producao_fte(db_vazio)
    assert res_vazio["encontrado"] is False
    assert res_vazio["kpis"]["total"] == 0

    opcoes_vazio = banco_fte.obter_opcoes_filtros_painel_fte(db_vazio)
    assert opcoes_vazio["datas_disponiveis"] == []
    assert opcoes_vazio["classificacoes"] == ["VENDAS", "AUSENTE", "RECUSA", "FRAUDE", "OUTROS"]

    db_path = _criar_banco_fase9(tmp_path)
    with pytest.raises(ValueError, match="Período inválido"):
        banco_fte.consultar_painel_producao_fte(
            db_path,
            data_inicio="2026-12-07",
            data_fim="2026-12-06",
        )

    res_sem_match = banco_fte.consultar_painel_producao_fte(
        db_path,
        busca_agente="NOME_INEXISTENTE_XYZ",
    )
    assert res_sem_match["encontrado"] is False
    assert res_sem_match["agentes"] == []

    # Mensagens amigáveis para capacidades ausentes no contrato FTE
    msg_fat = mensagem_capacidade_ausente(CONTRATO_FTE, "tem_faturamento")
    msg_sla = mensagem_capacidade_ausente(CONTRATO_FTE, "tem_sla")
    assert msg_fat is not None and "Faturamento" in msg_fat
    assert msg_sla is not None and "SLA" in msg_sla
