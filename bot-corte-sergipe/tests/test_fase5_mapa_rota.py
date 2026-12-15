"""Testes automatizados da Fase 5: Mapa de Atuação, Rota do Dia & Seleção em Laço (LGPD-Safe)."""

from __future__ import annotations

import re
import zlib
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from dominio.corte.banco import (
    consultar_pontos_mapa_banco,
    consultar_sql_analitico_banco,
    obter_opcoes_filtros_mapa_banco,
    reconstruir_banco_completo,
)
from core.geo import (
    CATEGORIA_FORA_SLA,
    CATEGORIA_IMPRODUTIVA,
    CATEGORIA_OUTROS,
    CATEGORIA_RELIGACAO,
    CATEGORIA_SUSPENSAO,
    SERGIPE_LAT_MAX,
    SERGIPE_LAT_MIN,
    SERGIPE_LON_MAX,
    SERGIPE_LON_MIN,
    classificar_marcador_operacao,
    construir_rota_cronologica_dia,
    coordenada_dentro_de_sergipe,
    distancia_haversine_km,
    extrair_horario_inicio_fim,
    filtrar_pontos_no_poligono,
    gerar_csv_selecao_laco,
    gerar_link_google_maps,
    gerar_pdf_a4_paisagem_laco,
    normalizar_coordenada_sergipe,
    ponto_no_poligono,
)


# -----------------------------------------------------------------------------
# 1. Normalização de coordenadas e caixa geográfica de Sergipe
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("coord_x", "coord_y", "esperado_lat", "esperado_lon"),
    [
        # 7 dígitos sem ponto (formato clássico da aba 07)
        ("-3731189", "-1071296", -10.71296, -37.31189),
        # 6 dígitos sem ponto (ex.: Cristinápolis / Itabaiana)
        ("-377493", "-106953", -10.6953, -37.7493),
        # Latitude com 1 dígito inteiro (ex.: Poço Redondo -9.99709)
        ("-3775182", "-999709", -9.99709, -37.75182),
        # Já com ponto decimal (formato da aba 10)
        ("-37.79385", "-11.26566", -11.26566, -37.79385),
        # Com vírgula decimal
        ("-37,07805", "-10,87019", -10.87019, -37.07805),
        # Artefato `.0` vindo de float do Excel
        ("-3731189.0", "-1071296.0", -10.71296, -37.31189),
        # Sem sinal negativo
        ("3731189", "1071296", -10.71296, -37.31189),
        # Coordenadas X e Y invertidas (detectadas porque faixas lat/lon de SE são disjuntas)
        ("-1071296", "-3731189", -10.71296, -37.31189),
    ],
)
def test_normalizar_coordenada_sergipe_formatos_validos(
    coord_x: str,
    coord_y: str,
    esperado_lat: float,
    esperado_lon: float,
) -> None:
    res = normalizar_coordenada_sergipe(coord_x, coord_y)
    assert res is not None
    lat, lon = res
    assert lat == pytest.approx(esperado_lat, abs=1e-5)
    assert lon == pytest.approx(esperado_lon, abs=1e-5)
    assert coordenada_dentro_de_sergipe(lat, lon)
    assert SERGIPE_LAT_MIN <= lat <= SERGIPE_LAT_MAX
    assert SERGIPE_LON_MIN <= lon <= SERGIPE_LON_MAX


@pytest.mark.parametrize(
    ("coord_x", "coord_y"),
    [
        # Caso real descartado da base (Tocantins/Goiás)
        ("-48.71914", "-11.40987"),
        ("-4871914", "-1140987"),
        # Coordenada decimal fora do Brasil (não deve reescalonar decimal real!)
        ("-105.23", "-37.10"),
        # Zeros, vazios e lixo
        ("0", "0"),
        ("", ""),
        (None, "-10.90"),
        ("-37.05", None),
        ("abc", "xyz"),
    ],
)
def test_normalizar_coordenada_sergipe_rejeita_invalidas_ou_fora_caixa(
    coord_x: Any,
    coord_y: Any,
) -> None:
    assert normalizar_coordenada_sergipe(coord_x, coord_y) is None


# -----------------------------------------------------------------------------
# 2. Classificação de marcadores por cor operacional
# -----------------------------------------------------------------------------
def test_classificar_marcador_operacao_cores_e_prioridades() -> None:
    # Improdutiva prevalece sempre (mesmo se fora do SLA)
    assert (
        classificar_marcador_operacao("nao concluido", "Suspensão", False, destacar_fora_sla=True)
        == CATEGORIA_IMPRODUTIVA
    )
    assert (
        classificar_marcador_operacao("nao concluido", "Religação", True, destacar_fora_sla=True)
        == CATEGORIA_IMPRODUTIVA
    )

    # Concluída fora do SLA -> Fora do SLA quando destaque ligado; categoria da atividade quando desligado
    assert (
        classificar_marcador_operacao("concluido", "Suspensão", False, destacar_fora_sla=True)
        == CATEGORIA_FORA_SLA
    )
    assert (
        classificar_marcador_operacao("concluido", "Suspensão", False, destacar_fora_sla=False)
        == CATEGORIA_SUSPENSAO
    )

    # Concluídas dentro do SLA ou sem SLA
    assert (
        classificar_marcador_operacao("concluido", "Suspensão", True, destacar_fora_sla=True)
        == CATEGORIA_SUSPENSAO
    )
    assert (
        classificar_marcador_operacao("concluido", "Supressão", None, destacar_fora_sla=True)
        == CATEGORIA_SUSPENSAO
    )
    assert (
        classificar_marcador_operacao("concluido", "Religação", True, destacar_fora_sla=True)
        == CATEGORIA_RELIGACAO
    )
    assert (
        classificar_marcador_operacao("concluido", "Verificação", True, destacar_fora_sla=True)
        == CATEGORIA_OUTROS
    )


# -----------------------------------------------------------------------------
# 3. Rota Cronológica do Dia e Haversine
# -----------------------------------------------------------------------------
def test_extrair_horario_e_construir_rota_cronologica_dia() -> None:
    assert extrair_horario_inicio_fim("08:05 - 08:20") == (485, 500, "08:05", "08:20")
    # Virada de meia-noite
    ini, fim, s_ini, s_fim = extrair_horario_inicio_fim("23:50 - 00:10")
    assert ini == 23 * 60 + 50
    assert fim == 24 * 60 + 10
    assert (s_ini, s_fim) == ("23:50", "00:10")

    pontos_desordenados = [
        {
            "idx": 2,
            "id": "2",
            "ordem_servico": "OS-TERCEIRA",
            "inicio_fim": "14:00 - 14:15",
            "status_norm": "nao concluido",
            "dentro_do_sla": True,
            "lat": -10.9300,
            "lon": -37.0600,
        },
        {
            "idx": 0,
            "id": "0",
            "ordem_servico": "OS-SEM-HORA",
            "inicio_fim": "",
            "status_norm": "concluido",
            "dentro_do_sla": True,
            "lat": -10.9400,
            "lon": -37.0700,
        },
        {
            "idx": 1,
            "id": "1",
            "ordem_servico": "OS-PRIMEIRA",
            "inicio_fim": "08:10 - 08:20",
            "status_norm": "concluido",
            "dentro_do_sla": True,
            "lat": -10.9100,
            "lon": -37.0500,
        },
        {
            "idx": 3,
            "id": "3",
            "ordem_servico": "OS-SEGUNDA",
            "inicio_fim": "09:00 - 09:12",
            "status_norm": "concluido",
            "dentro_do_sla": False,
            "lat": -10.9200,
            "lon": -37.0550,
        },
    ]

    rota = construir_rota_cronologica_dia(pontos_desordenados)
    assert rota["ativa"] is True
    assert rota["total_paradas"] == 4
    assert rota["paradas_com_horario"] == 3
    assert rota["paradas_sem_horario"] == 1
    assert rota["hora_inicio"] == "08:10"
    assert rota["hora_fim"] == "14:15"
    assert rota["concluidas"] == 3
    assert rota["improdutivas"] == 1
    assert rota["fora_sla"] == 1

    ordens = [(p["ordem_rota"], p["ordem_servico"]) for p in rota["pontos"]]
    assert ordens == [
        (1, "OS-PRIMEIRA"),
        (2, "OS-SEGUNDA"),
        (3, "OS-TERCEIRA"),
        (4, "OS-SEM-HORA"),
    ]
    assert rota["pontos"][0]["distancia_anterior_km"] == 0.0
    assert rota["pontos"][1]["distancia_anterior_km"] > 0.5
    assert rota["pontos"][1]["intervalo_anterior_min"] == 40  # 09:00 - 08:20
    assert rota["distancia_total_km"] > 2.0
    assert len(rota["coordenadas_linha"]) == 4

    # Validação pontual de Haversine (mesmo ponto = 0 km)
    assert distancia_haversine_km(-10.91, -37.05, -10.91, -37.05) == 0.0


# -----------------------------------------------------------------------------
# 4. Seleção em Laço (Ray-Casting) + CSV e PDF A4 Paisagem com Google Maps (LGPD-Safe)
# -----------------------------------------------------------------------------
def test_laco_ray_casting_e_exportacoes_lgpd_safe() -> None:
    poligono_aracaju = [
        (-10.90, -37.08),
        (-10.90, -37.03),
        (-10.95, -37.03),
        (-10.95, -37.08),
    ]
    assert ponto_no_poligono(-10.92, -37.05, poligono_aracaju) is True
    assert ponto_no_poligono(-11.20, -37.50, poligono_aracaju) is False
    assert ponto_no_poligono(-10.92, -37.05, [(-10.90, -37.08), (-10.95, -37.03)]) is False

    pontos = [
        {
            "idx": 1,
            "ordem_servico": "OS-LACO-1",
            "data": "10/10/2026",
            "inicio_fim": "08:30 - 08:40",
            "equipe": "ANA MOTO",
            "codigo_equipe": "101",
            "tipo_veiculo": "Moto",
            "regional": "Metropolitana",
            "cidade": "Aracaju",
            "bairro": "Jardins",
            "tipo_atividade": "Suspensão",
            "descricao_servico": "513902 - SUSPENSÃO",
            "status_atividade": "Não Concluído",
            "categoria": CATEGORIA_IMPRODUTIVA,
            "dentro_do_sla": True,
            "motivo_nao_execucao": "Imóvel fechado",
            "lat": -10.9250,
            "lon": -37.0550,
            "google_maps_url": gerar_link_google_maps(-10.9250, -37.0550),
            # Campos sensíveis injetados de propósito para garantir que o sanitizador os bloqueia
            "nome_morador": "JOAO SECRETO LGPD",
            "endereco": "RUA CONFIDENCIAL 999",
            "matricula_unidade_comercial": "MAT-SECRETA-777",
            "hidrometro": "HID-SECRETO-888",
        },
        {
            "idx": 2,
            "ordem_servico": "OS-FORA-LACO",
            "data": "10/10/2026",
            "inicio_fim": "10:00 - 10:15",
            "equipe": "BRUNO CARRO",
            "codigo_equipe": "202",
            "tipo_veiculo": "Carro",
            "regional": "Sul",
            "cidade": "Estância",
            "bairro": "Centro",
            "tipo_atividade": "Religação",
            "descricao_servico": "513910 - RELIGAÇÃO",
            "status_atividade": "Concluído",
            "categoria": CATEGORIA_RELIGACAO,
            "dentro_do_sla": True,
            "motivo_nao_execucao": "",
            "lat": -11.2650,
            "lon": -37.4380,
            "google_maps_url": gerar_link_google_maps(-11.2650, -37.4380),
        },
    ]

    selecionados = filtrar_pontos_no_poligono(pontos, poligono_aracaju)
    assert [p["ordem_servico"] for p in selecionados] == ["OS-LACO-1"]

    # CSV: UTF-8 BOM, separador `;`, link Google Maps, ZERO dados pessoais
    csv_bytes = gerar_csv_selecao_laco(selecionados)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_texto = csv_bytes.decode("utf-8-sig")
    assert "OS-LACO-1" in csv_texto
    assert "https://www.google.com/maps?q=-10.925000,-37.055000" in csv_texto
    assert "OS-FORA-LACO" not in csv_texto
    for termo_lgpd in ("JOAO SECRETO LGPD", "RUA CONFIDENCIAL 999", "MAT-SECRETA-777", "HID-SECRETO-888"):
        assert termo_lgpd not in csv_texto

    # PDF A4 Paisagem: assinatura %PDF-, formato 297x210mm, link clicável /URI Google Maps, ZERO dados pessoais
    pdf_bytes = gerar_pdf_a4_paisagem_laco(
        selecionados,
        contexto={"ciclo": "10/10/2026", "titulo": "SELECAO EM LACO (1 OS)"},
    )
    assert pdf_bytes.startswith(b"%PDF-")
    # A4 Paisagem (297mm x 210mm) em pontos PDF (72/25.4) = ~841.89 x 595.28
    assert b"/MediaBox [0 0 841.89 595.28]" in pdf_bytes
    assert b"https://www.google.com/maps?q=-10.925000,-37.055000" in pdf_bytes

    # Descomprime streams do PDF para auditar que nenhum texto LGPD vazou
    streams_texto = [pdf_bytes.decode("latin-1", errors="ignore")]
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, flags=re.DOTALL):
        try:
            streams_texto.append(zlib.decompress(match.group(1)).decode("latin-1", errors="ignore"))
        except zlib.error:
            pass
    conteudo_pdf_total = "\n".join(streams_texto)
    assert "OS-LACO-1" in conteudo_pdf_total
    assert "Abrir no Google Maps" in conteudo_pdf_total
    for termo_lgpd in ("JOAO SECRETO LGPD", "RUA CONFIDENCIAL 999", "MAT-SECRETA-777", "HID-SECRETO-888"):
        assert termo_lgpd not in conteudo_pdf_total

    # Lista vazia também gera PDF A4 Paisagem válido
    pdf_vazio = gerar_pdf_a4_paisagem_laco([])
    assert pdf_vazio.startswith(b"%PDF-")
    assert b"/MediaBox [0 0 841.89 595.28]" in pdf_vazio


# -----------------------------------------------------------------------------
# 5. Integração DuckDB (Mapa + Rota + Cobertura GPS + Blindagem LGPD)
# -----------------------------------------------------------------------------
def _criar_banco_fase5(tmp_path: Path) -> Path:
    fechamento_xlsx = tmp_path / "base_fase5.xlsx"
    equipes_xlsx = tmp_path / "equipes_fase5.xlsx"
    banco_path = tmp_path / "producao_fase5.duckdb"

    linhas_ciclo_10: list[dict[str, Any]] = [
        # ANA MOTO — dia 10/10/2026 — 3 pontos em ordem fora de sequência para testar Rota do Dia
        {
            "id": "101",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Privado Alpha",
            "endereco": "Rua Sigilosa 101",
            "matricula_unidade_comercial": "MAT-101",
            "hidrometro": "HID-101",
            "referencia": "Perto da padaria secreta",
            "historico_movimentacao": "Histórico confidencial",
            "parecer": "Parecer confidencial",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "11:10 - 11:25",
            "inicio_sla": "10/10/26 07:00",
            "fim_sla": "10/10/26 18:00",
            "tipo_atividade": "Religação",
            "ordem_servico": "OS-200",
            "descricao_servico": "513910 - RELIGAÇÃO NORMAL",
            "motivo_nao_execucao": None,
            "coordenada_x": "-3705500",  # sem ponto decimal (7 dígitos)
            "coordenada_y": "-1092000",
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 30.00,
            "ciclo": "10/10/2026",
        },
        {
            "id": "102",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Privado Beta",
            "endereco": "Rua Sigilosa 102",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:12",
            "inicio_sla": "10/10/26 07:00",
            "fim_sla": "10/10/26 12:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-100",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "coordenada_x": "-37.05000",  # com ponto decimal
            "coordenada_y": "-10.91000",
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 25.00,
            "ciclo": "10/10/2026",
        },
        {
            "id": "103",
            "data": "10/10/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "Morador Privado Gama",
            "endereco": "Rua Sigilosa 103",
            "bairro": "Jardins",
            "cidade": "Aracaju",
            "inicio_fim": "14:20 - 14:30",
            "inicio_sla": "10/10/26 07:00",
            "fim_sla": "10/10/26 18:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-300",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": "Portão trancado",
            "coordenada_x": "-370620",  # 6 dígitos sem ponto
            "coordenada_y": "-109350",
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 5.00,
            "ciclo": "10/10/2026",
        },
        # Registro FORA DO SLA (Concluído após fim_sla) — BRUNO CARRO — Poço Redondo (-9.99709)
        {
            "id": "104",
            "data": "11/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Privado Delta",
            "endereco": "Rua Sigilosa 104",
            "bairro": "Centro",
            "cidade": "Poço Redondo",
            "inicio_fim": "16:00 - 16:20",
            "inicio_sla": "11/10/26 08:00",
            "fim_sla": "11/10/26 12:00",  # Fora do SLA
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-400",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "coordenada_x": "-3775182",
            "coordenada_y": "-999709",
            "equipe": "-> SER202T",
            "origem": "Norte",
            "Valor Item": 25.00,
            "ciclo": "10/10/2026",
        },
        # Registro com coordenada FORA DE SERGIPE (deve ser descartado)
        {
            "id": "105",
            "data": "11/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Fora SE",
            "endereco": "Rua Tocantins 105",
            "bairro": "Centro",
            "cidade": "Poço Verde",
            "inicio_fim": "10:00 - 10:10",
            "inicio_sla": "11/10/26 08:00",
            "fim_sla": "11/10/26 18:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-FORA-SE",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "coordenada_x": "-48.71914",
            "coordenada_y": "-11.40987",
            "equipe": "-> SER202T",
            "origem": "Sul",
            "Valor Item": 25.00,
            "ciclo": "10/10/2026",
        },
        # Registro SEM GPS
        {
            "id": "106",
            "data": "11/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Sem GPS",
            "endereco": "Rua Sem GPS 106",
            "bairro": "Centro",
            "cidade": "Estância",
            "inicio_fim": "11:00 - 11:10",
            "inicio_sla": "11/10/26 08:00",
            "fim_sla": "11/10/26 18:00",
            "tipo_atividade": "Religação",
            "ordem_servico": "OS-SEM-GPS",
            "descricao_servico": "513910 - RELIGAÇÃO NORMAL",
            "motivo_nao_execucao": None,
            "coordenada_x": None,
            "coordenada_y": None,
            "equipe": "-> SER202T",
            "origem": "Sul",
            "Valor Item": 30.00,
            "ciclo": "10/10/2026",
        },
    ]

    # Ciclo 08 sem nenhuma coordenada GPS
    linhas_ciclo_08 = [
        {
            "id": "201",
            "data": "15/08/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Ciclo 08",
            "endereco": "Rua Antiga 201",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": None,
            "inicio_sla": None,
            "fim_sla": None,
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-08-01",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "coordenada_x": None,
            "coordenada_y": None,
            "equipe": "-> SER101T",
            "origem": "Metropolitano",
            "Valor Item": 25.00,
            "ciclo": "10/08/2026",
        }
    ]

    with pd.ExcelWriter(fechamento_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(linhas_ciclo_08).to_excel(writer, sheet_name="8", index=False)
        pd.DataFrame(linhas_ciclo_10).to_excel(writer, sheet_name="10", index=False)

    df_equipes = pd.DataFrame(
        [
            ["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", None, None],
            ["101", "ANA MOTO", "AGENTE", "CORTE SE", "ARACAJU", 500, "MOTO", None],
            ["202", "BRUNO CARRO", "AGENTE", "CORTE SE", "ESTÂNCIA", 60, "CARRO", None],
        ]
    )
    with pd.ExcelWriter(equipes_xlsx, engine="openpyxl") as writer:
        df_equipes.to_excel(writer, sheet_name="Códigos TOA", index=False, header=False)

    reconstruir_banco_completo(
        fechamento_xlsx,
        fonte_equipes=equipes_xlsx,
        caminho_banco=banco_path,
    )
    return banco_path


def test_consulta_mapa_duckdb_rota_dia_e_blindagem_lgpd(tmp_path: Path) -> None:
    banco_path = _criar_banco_fase5(tmp_path)

    # 1. Opções de filtros e sugestão automática de ciclo com GPS
    opcoes = obter_opcoes_filtros_mapa_banco(banco_path)
    assert opcoes["ciclo_sugerido_gps"] == "10/10/2026"
    assert opcoes["cobertura_gps_por_ciclo"]["10/08/2026"]["com_coord"] == 0
    assert opcoes["cobertura_gps_por_ciclo"]["10/10/2026"]["com_coord"] == 5  # 4 válidas + 1 fora SE

    # 2. Consulta completa no ciclo 10/10/2026
    res = consultar_pontos_mapa_banco(banco_path, ciclo="10/10/2026")
    assert res["encontrado"] is True
    resumo = res["resumo"]
    assert resumo["total_registros_recorte"] == 6
    assert resumo["total_com_gps_valido"] == 4
    assert resumo["total_sem_gps"] == 1
    assert resumo["total_fora_sergipe"] == 1
    assert resumo["total_pontos_exibidos"] == 4
    assert resumo["contagem_categorias"][CATEGORIA_SUSPENSAO] == 1
    assert resumo["contagem_categorias"][CATEGORIA_RELIGACAO] == 1
    assert resumo["contagem_categorias"][CATEGORIA_IMPRODUTIVA] == 1
    assert resumo["contagem_categorias"][CATEGORIA_FORA_SLA] == 1
    assert res["rota_dia"] is None  # mais de 1 equipe / 1 dia

    # Blindagem LGPD: nenhuma chave nem valor pessoal de morador presente nos pontos
    chaves_proibidas = {
        "nome_morador",
        "endereco",
        "matricula_unidade_comercial",
        "hidrometro",
        "referencia",
        "historico_movimentacao",
        "parecer",
    }
    serializado = str(res["pontos"])
    for pt in res["pontos"]:
        assert chaves_proibidas.isdisjoint(pt.keys())
    for segredo in (
        "Morador Privado",
        "Rua Sigilosa",
        "MAT-101",
        "HID-101",
        "padaria secreta",
        "Histórico confidencial",
        "Parecer confidencial",
    ):
        assert segredo not in serializado

    # Blindagem IA: SQL analítico da IA continua bloqueando coordenadas e tabela fechamento
    res_ia_fech = consultar_sql_analitico_banco(
        banco_path,
        "SELECT coordenada_x, coordenada_y FROM fechamento LIMIT 5",
    )
    assert res_ia_fech["encontrado"] is False
    assert res_ia_fech["bloqueado_seguranca"] is True

    res_ia_view = consultar_sql_analitico_banco(
        banco_path,
        "SELECT coordenada_x FROM vw_fechamento_enriquecido LIMIT 5",
    )
    assert res_ia_view["encontrado"] is False

    # 3. Rota Cronológica do Dia automática (1 equipe + 1 dia)
    res_rota = consultar_pontos_mapa_banco(
        banco_path,
        ciclo="10/10/2026",
        equipes=["ANA MOTO"],
        data_unica="2026-10-10",
    )
    rota = res_rota["rota_dia"]
    assert rota is not None and rota["ativa"] is True
    assert rota["total_paradas"] == 3
    assert [p["ordem_servico"] for p in rota["pontos"]] == ["OS-100", "OS-200", "OS-300"]
    assert [p["ordem_rota"] for p in rota["pontos"]] == [1, 2, 3]
    assert rota["hora_inicio"] == "08:00"
    assert rota["hora_fim"] == "14:30"
    assert rota["distancia_total_km"] > 1.0

    # 4. Filtro por categoria (ex.: apenas Improdutivas)
    res_imp = consultar_pontos_mapa_banco(
        banco_path,
        ciclo="10/10/2026",
        categorias=[CATEGORIA_IMPRODUTIVA],
    )
    assert len(res_imp["pontos"]) == 1
    assert res_imp["pontos"][0]["ordem_servico"] == "OS-300"


# -----------------------------------------------------------------------------
# 6. Integridade do componente Leaflet bidirecional
# -----------------------------------------------------------------------------
def test_componente_leaflet_possui_modos_camadas_rota_e_laco() -> None:
    html_path = Path(__file__).resolve().parent.parent / "componentes" / "mapa_leaflet" / "index.html"
    assert html_path.is_file(), "Componente Leaflet index.html não encontrado"
    html = html_path.read_text(encoding="utf-8")

    for trecho_obrigatorio in (
        "leaflet@1.9.4",
        "leaflet.markercluster@1.5.3",
        "L.canvas",
        "markerClusterGroup",
        "World_Dark_Gray_Base",
        "getCanvasStyleForZoom",
        "zoomend",
        "escuro",
        "google_ruas",
        "satelite",
        "dashArray",
        "pointInPolygon",
        "streamlit:componentReady",
        "streamlit:setComponentValue",
        "Selecionar em Laço",
    ):
        assert trecho_obrigatorio in html
    assert "basemaps.cartocdn.com" not in html
