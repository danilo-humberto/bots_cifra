"""Testes automatizados da Fase 10 — Mapa de Atuação, Rota do Dia, Auditoria & Monitoramento Tempo Real (FTE & Recadastro — LGPD-Safe)."""

from __future__ import annotations

import csv
import io
import re
import sys
import zlib
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import dominio.fte.banco as banco_fte  # noqa: E402
from dominio.corte.auditoria import (  # noqa: E402
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_SEM_GPS,
    ANOMALIA_SEQ_IMPRODUTIVAS,
    SEMAFORO_AMARELO,
    SEMAFORO_VERDE,
    SEMAFORO_VERMELHO,
)
from dominio.fte.auditoria import (  # noqa: E402
    ParametrosAuditoriaFTE,
    consultar_apontamentos_paginados_fte,
    consultar_monitoramento_ritmo_fte,
    consultar_monitoramento_tempo_real_fte,
    detectar_anomalias_fte,
    gerar_csv_anomalias_fte,
    gerar_csv_apontamentos_fte,
    gerar_excel_monitoramento_fte,
    gerar_texto_clipboard_monitoramento_fte,
    obter_avisos_capacidades_ausentes_auditoria_fte,
    obter_opcoes_filtros_auditoria_fte,
)
from core.geo import (  # noqa: E402
    construir_rota_cronologica_dia_fte,
    filtrar_pontos_no_poligono,
    formatar_intervalo_segundos,
    gerar_csv_selecao_laco_fte,
    gerar_pdf_a4_paisagem_laco_fte,
)

# Sentinelas LGPD — JAMAIS podem vazar em retornos ou exportações da Fase 10
_SENTINELAS_LGPD = (
    "123.456.789-00",
    "MORADOR_SECRETO_FTE",
    "RUA_PRIVADA_FTE_999",
    "79999998888",
    "LIGACAO_SIGILOSA_777",
    "HIDRO_SIGILOSO_888",
    "OBS_SECRETA_FTE",
)


def _extrair_texto_pdf(pdf_bytes: bytes) -> str:
    """Extrai texto visível e streams flate de um PDF para auditar links e ausência de PII."""
    partes: list[str] = [pdf_bytes.decode("latin-1", errors="ignore")]
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, flags=re.DOTALL):
        try:
            partes.append(zlib.decompress(m.group(1)).decode("latin-1", errors="ignore"))
        except zlib.error:
            pass
    return "\n".join(partes)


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
        "numHidrometro",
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
        "NRVISITA": "5000",
        "AGENTE": "RUAN SANTANA SANTOS",
        "SITUACAO": "Finalizada",
        "FASE": "1° Visita",
        "LIGACAO": "LIGACAO_SIGILOSA_777",
        "LATITUDE": "-10.91670",
        "LONGITUDE": "-37.05000",
        "DATAHORAFIM": "07/12/2026 09:00:00",
        "tipoApontamento": "",
        "tipoApontamento_Sl_rec": "",
        "fraudeConstatada": "",
        "estado": "SE",
        "municipio": "Aracaju",
        "cmrClas_municipio": "",
        "municipio_Sl_rec": "",
        "bairro": "Centro",
        "sitImovel": "Ocupado",
        "sitImovel_Sl_rec": "",
        "moradorCpfCnpj_Sl_rec": "123.456.789-00",
        "nomeMorador_Sl_rec": "MORADOR_SECRETO_FTE",
        "telefoneCelular_Sl_rec": "79999998888",
        "email_sl_rec": "sigilo.fte@teste.local",
        "endereco": "RUA_PRIVADA_FTE_999",
        "numHidrometro": "HIDRO_SIGILOSO_888",
        "observacao": "OBS_SECRETA_FTE",
    }
    base.update(sobrescritas)
    return base


@pytest.fixture()
def banco_fase10(tmp_path: Path) -> Path:
    """Cria base DuckDB FTE sintética cobrindo mapa, rota HH:MM:SS, 5 anomalias, alias, fora-SE e monitoramento."""
    db_path = tmp_path / "fte_fase10.duckdb"
    banco_fte.inicializar_banco_fte(db_path, popular_agentes_padrao=True)

    # Dia 1: 07/12/2026 — Alta cobertura de GPS (>= 50%), cobre todas as 5 anomalias e 5 classificações
    linhas_dia_07: list[dict[str, str]] = [
        # 1) RUAN SANTANA SANTOS (SUL): 3 visitas fora de ordem cronológica no CSV,
        #    com salto de deslocamento suspeito (Aracaju -> Itabaiana em 2 min!) + 1 ponto normal depois
        _linha_padrao(
            NRVISITA="1003",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="07/12/2026 09:02:00",
            tipoApontamento_Sl_rec="Ligação Nova",
            LATITUDE="-10.68500",
            LONGITUDE="-37.42500",
            municipio_Sl_rec="Itabaiana",
            bairro="Centro",
        ),
        _linha_padrao(
            NRVISITA="1001",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="07/12/2026 09:00:00",
            tipoApontamento_Sl_rec="Ativação Comercial",
            LATITUDE="-10.91670",
            LONGITUDE="-37.05000",
            municipio_Sl_rec="Aracaju",
            bairro="Farolândia",
        ),
        _linha_padrao(
            NRVISITA="1002",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="CLIENTE AUSENTE",
            tipoApontamento="CLIENTE AUSENTE",
            DATAHORAFIM="07/12/2026 09:00:45",
            LATITUDE="-10.91710",
            LONGITUDE="-37.05040",
            municipio="Aracaju",
            bairro="Farolândia",
        ),
        _linha_padrao(
            NRVISITA="1004",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="RECUSA",
            tipoApontamento="RECUSA",
            DATAHORAFIM="07/12/2026 10:10:15",
            LATITUDE="-10.68600",
            LONGITUDE="-37.42600",
            municipio="Itabaiana",
            bairro="Serrano",
        ),
        # 2) ALIAS oficial "VALBER BATISTA SANTOS" -> mapeado p/ "VALBER BATISTA SOUZA" (METROPOLITANA):
        #    - 3 baixas na mesma coordenada exata + mesmo minuto 11:15 -> coord_repetida + rajada_temporal
        #    - 1 visita sem GPS -> sem_gps (dia 07 tem > 50% GPS)
        _linha_padrao(
            NRVISITA="2001",
            AGENTE="VALBER BATISTA SANTOS",
            SITUACAO="Finalizada",
            tipoApontamento="Vistoria",
            DATAHORAFIM="07/12/2026 11:15:05",
            LATITUDE="-10.93000",
            LONGITUDE="-37.07000",
            municipio="Aracaju",
            bairro="Jabotiana",
        ),
        _linha_padrao(
            NRVISITA="2002",
            AGENTE="VALBER BATISTA SANTOS",
            SITUACAO="Fraude Detectada",
            tipoApontamento="FRAUDE",
            fraudeConstatada="Sim",
            DATAHORAFIM="07/12/2026 11:15:25",
            LATITUDE="-10.93000",
            LONGITUDE="-37.07000",
            municipio="Aracaju",
            bairro="Jabotiana",
        ),
        _linha_padrao(
            NRVISITA="2003",
            AGENTE="VALBER BATISTA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="07/12/2026 11:15:50",
            tipoApontamento_Sl_rec="Ligação Nova",
            LATITUDE="-1093000",
            LONGITUDE="-3707000",
            municipio_Sl_rec="Aracaju",
            bairro="Jabotiana",
        ),
        _linha_padrao(
            NRVISITA="2004",
            AGENTE="VALBER BATISTA SANTOS",
            SITUACAO="Finalizada",
            tipoApontamento="Sem GPS no dia 07",
            DATAHORAFIM="07/12/2026 11:45:00",
            LATITUDE="",
            LONGITUDE="",
            municipio="Aracaju",
            bairro="Jabotiana",
        ),
        # 3) THANISI SACRAMENTO DE JESUS (METROPOLITANA):
        #    - 3 AUSENTE + 1 VENDAS + 5 improdutivas consecutivas (AUSENTE/RECUSA) -> só as 5 disparam!
        _linha_padrao(
            NRVISITA="3001",
            AGENTE="THANISI SACRAMENTO DE JESUS",
            SITUACAO="CLIENTE AUSENTE",
            tipoApontamento="CLIENTE AUSENTE",
            DATAHORAFIM="07/12/2026 08:00:00",
            LATITUDE="-10.90100",
            LONGITUDE="-37.10100",
            municipio="Nossa Senhora do Socorro",
            bairro="Olaria",
        ),
        _linha_padrao(
            NRVISITA="3002",
            AGENTE="THANISI SACRAMENTO DE JESUS",
            SITUACAO="CLIENTE AUSENTE",
            tipoApontamento="CLIENTE AUSENTE",
            DATAHORAFIM="07/12/2026 08:10:00",
            LATITUDE="-10.90150",
            LONGITUDE="-37.10150",
            municipio="Nossa Senhora do Socorro",
            bairro="Olaria",
        ),
        _linha_padrao(
            NRVISITA="3003",
            AGENTE="THANISI SACRAMENTO DE JESUS",
            SITUACAO="CLIENTE AUSENTE",
            tipoApontamento="CLIENTE AUSENTE",
            DATAHORAFIM="07/12/2026 08:20:00",
            LATITUDE="-10.90200",
            LONGITUDE="-37.10200",
            municipio="Nossa Senhora do Socorro",
            bairro="Olaria",
        ),
        # Venda no meio interrompe o bloco de 3
        _linha_padrao(
            NRVISITA="3004",
            AGENTE="THANISI SACRAMENTO DE JESUS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="07/12/2026 08:30:00",
            tipoApontamento_Sl_rec="Ligação Nova",
            LATITUDE="-10.90250",
            LONGITUDE="-37.10250",
            municipio_Sl_rec="Nossa Senhora do Socorro",
            bairro="Olaria",
        ),
    ]
    # Sequência contínua de 5 improdutivas (3 AUSENTE + 2 RECUSA)
    for k, (sit, tipo, hora) in enumerate(
        [
            ("CLIENTE AUSENTE", "CLIENTE AUSENTE", "09:10:00"),
            ("RECUSA", "RECUSA", "09:20:00"),
            ("CLIENTE AUSENTE", "CLIENTE AUSENTE", "09:30:00"),
            ("RECUSA", "RECUSA", "09:40:00"),
            ("CLIENTE AUSENTE", "CLIENTE AUSENTE", "11:50:00"),
        ],
        start=1,
    ):
        linhas_dia_07.append(
            _linha_padrao(
                NRVISITA=f"310{k}",
                AGENTE="THANISI SACRAMENTO DE JESUS",
                SITUACAO=sit,
                tipoApontamento=tipo,
                DATAHORAFIM=f"07/12/2026 {hora}",
                LATITUDE=f"-10.90{3 + k}00",
                LONGITUDE=f"-37.10{3 + k}00",
                municipio="Nossa Senhora do Socorro",
                bairro="Olaria",
            )
        )

    # 1 ponto fora da caixa de Sergipe (Tocantins) -> descartado do mapa Sergipe e sinalizado
    linhas_dia_07.append(
        _linha_padrao(
            NRVISITA="4001",
            AGENTE="AGENTE FORA LISTA TESTE",
            SITUACAO="Finalizada",
            tipoApontamento="Outro",
            DATAHORAFIM="07/12/2026 11:55:00",
            LATITUDE="-11.40987",
            LONGITUDE="-48.71914",
            municipio="Palmas",
            bairro="Centro",
        )
    )

    # Dia 2: 06/12/2026 — Baixa cobertura GPS (< 50%: 1 de 4 = 25%) -> NÃO deve disparar sem_gps!
    linhas_dia_06: list[dict[str, str]] = [
        _linha_padrao(
            NRVISITA="5001",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            DATAHORAFIM="06/12/2026 08:00:00",
            tipoApontamento_Sl_rec="Ligação Nova",
            LATITUDE="-10.91000",
            LONGITUDE="-37.06000",
            municipio_Sl_rec="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="5002",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="Finalizada",
            tipoApontamento="Sem GPS dia 06 A",
            DATAHORAFIM="06/12/2026 08:30:00",
            LATITUDE="",
            LONGITUDE="",
            municipio="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="5003",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="Finalizada",
            tipoApontamento="Sem GPS dia 06 B",
            DATAHORAFIM="06/12/2026 09:00:00",
            LATITUDE="",
            LONGITUDE="",
            municipio="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="5004",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="Finalizada",
            tipoApontamento="Sem GPS dia 06 C",
            DATAHORAFIM="06/12/2026 09:30:00",
            LATITUDE="",
            LONGITUDE="",
            municipio="Lagarto",
        ),
    ]

    banco_fte.carregar_arquivos_fte(
        [
            ("relatorio_dia07.csv", _montar_csv_bytes(linhas_dia_07)),
            ("relatorio_dia06.csv", _montar_csv_bytes(linhas_dia_06)),
        ],
        caminho_banco=db_path,
        modo="acumular",
    )
    return db_path


# -----------------------------------------------------------------------------
# 1. Mapa de Atuação & Rota Cronológica do Dia FTE
# -----------------------------------------------------------------------------
def test_mapa_fte_filtros_cores_alias_e_descarte_fora_sergipe(banco_fase10: Path) -> None:
    opcoes = banco_fte.obter_opcoes_filtros_mapa_fte(banco_fase10)
    assert opcoes["datas_disponiveis"] == ["2026-12-06", "2026-12-07"]
    assert "REGIONAL SUL" in opcoes["regionais"]
    assert "REGIONAL METROPOLITANA" in opcoes["regionais"]
    # Alias VALBER BATISTA SANTOS deve aparecer resolvido como oficial
    assert "VALBER BATISTA SOUZA" in opcoes["agentes"]

    res = banco_fte.consultar_pontos_mapa_fte(banco_fase10, data_unica="2026-12-07")
    assert res["encontrado"] is True
    resumo = res["resumo"]
    # Dia 07 tem 18 linhas: 1 sem GPS (2004), 1 fora de Sergipe (4001), 16 válidos em SE
    assert resumo["total_registros_recorte"] == 18
    assert resumo["total_sem_gps"] == 1
    assert resumo["total_fora_sergipe"] == 1
    assert resumo["total_com_gps_valido"] == 16
    assert resumo["total_pontos_exibidos"] == 16
    assert resumo["contagem_categorias"]["VENDAS"] == 4
    assert resumo["contagem_categorias"]["AUSENTE"] == 7
    assert resumo["contagem_categorias"]["RECUSA"] == 3
    assert resumo["contagem_categorias"]["FRAUDE"] == 1
    assert resumo["contagem_categorias"]["OUTROS"] == 1
    assert resumo["taxa_conversao_pct"] == 25.0

    # Paleta oficial idêntica ao HTML
    cores_por_cat = {p["classificacao"]: p["cor"] for p in res["pontos"]}
    assert cores_por_cat["VENDAS"] == "#22c55e"
    assert cores_por_cat["AUSENTE"] == "#f97316"
    assert cores_por_cat["RECUSA"] == "#ef4444"
    assert cores_por_cat["FRAUDE"] == "#a855f7"
    assert cores_por_cat["OUTROS"] == "#3b82f6"

    # Filtro por classificação e regional
    res_fraude = banco_fte.consultar_pontos_mapa_fte(
        banco_fase10,
        data_unica="2026-12-07",
        regionais=["Metropolitana"],
        classificacoes=["FRAUDE"],
    )
    assert len(res_fraude["pontos"]) == 1
    assert res_fraude["pontos"][0]["agente"] == "VALBER BATISTA SOUZA"
    assert res_fraude["pontos"][0]["cor"] == "#a855f7"


def test_rota_cronologica_dia_fte_ordenacao_por_segundos_e_haversine(banco_fase10: Path) -> None:
    res = banco_fte.consultar_pontos_mapa_fte(
        banco_fase10,
        data_unica="2026-12-07",
        agentes=["RUAN SANTANA SANTOS"],
    )
    rota = res["rota_dia"]
    assert rota is not None
    assert rota["ativa"] is True
    assert rota["total_paradas"] == 4
    # No CSV a ordem era 1003, 1001, 1002, 1004; ordenada por HH:MM:SS vira 1001, 1002, 1003, 1004
    visitas_ord = [p["nr_visita"] for p in rota["pontos"]]
    assert visitas_ord == ["1001", "1002", "1003", "1004"]
    assert [p["ordem_rota"] for p in rota["pontos"]] == [1, 2, 3, 4]
    assert rota["hora_inicio"] == "09:00:00"
    assert rota["hora_fim"] == "10:10:15"
    # Intervalo da parada 1 (09:00:00) para parada 2 (09:00:45) = 45 segundos
    assert rota["pontos"][1]["intervalo_anterior_seg"] == 45
    assert formatar_intervalo_segundos(45) == "45s"
    # Salto Aracaju -> Itabaiana > 40 km
    assert rota["pontos"][2]["distancia_anterior_km"] > 40.0
    assert rota["distancia_total_km"] > 40.0

    # Teste unitário direto da função com entrada fora de ordem
    rota_direta = construir_rota_cronologica_dia_fte(
        [
            {"idx": 0, "nr_visita": "B", "lat": -10.91, "lon": -37.05, "data_hora_fim": "07/12/2026 08:01:30", "classificacao": "VENDAS"},
            {"idx": 1, "nr_visita": "A", "lat": -10.90, "lon": -37.05, "data_hora_fim": "07/12/2026 08:00:10", "classificacao": "AUSENTE"},
        ]
    )
    assert [p["nr_visita"] for p in rota_direta["pontos"]] == ["A", "B"]
    assert rota_direta["pontos"][1]["intervalo_anterior_seg"] == 80
    assert formatar_intervalo_segundos(80) == "1m 20s"


def test_selecao_laco_csv_pdf_a4_paisagem_fte_e_lgpd(banco_fase10: Path) -> None:
    res = banco_fte.consultar_pontos_mapa_fte(banco_fase10, data_unica="2026-12-07")
    # Polígono ao redor de Jabotiana (-10.93000, -37.07000)
    poligono = [
        [-10.925, -37.075],
        [-10.925, -37.065],
        [-10.935, -37.065],
        [-10.935, -37.075],
    ]
    selecionados = filtrar_pontos_no_poligono(res["pontos"], poligono)
    assert len(selecionados) == 3
    assert {p["nr_visita"] for p in selecionados} == {"2001", "2002", "2003"}

    csv_bytes = gerar_csv_selecao_laco_fte(selecionados)
    csv_txt = csv_bytes.decode("utf-8-sig")
    assert "Nr. Visita;Data;Horário (HH:MM:SS);Agente;Equipe;Regional" in csv_txt
    assert "https://www.google.com/maps?q=-10.930000,-37.070000" in csv_txt

    pdf_bytes = gerar_pdf_a4_paisagem_laco_fte(
        selecionados,
        contexto={"periodo": "07/12/2026", "titulo": "SELECAO LACO FTE"},
    )
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"/MediaBox [0 0 841.89 595.28]" in pdf_bytes
    pdf_txt = _extrair_texto_pdf(pdf_bytes)
    assert "https://www.google.com/maps?q=-10.930000,-37.070000" in pdf_txt
    assert "SELECAO LACO FTE" in pdf_txt
    assert "Abrir no Google Maps" in pdf_txt

    for segredo in _SENTINELAS_LGPD:
        assert segredo not in csv_txt
        assert segredo not in pdf_txt

    # Lista vazia também gera PDF A4 Paisagem válido
    pdf_vazio = gerar_pdf_a4_paisagem_laco_fte([])
    assert pdf_vazio.startswith(b"%PDF-")
    assert b"/MediaBox [0 0 841.89 595.28]" in pdf_vazio


def test_componente_leaflet_preserva_corte_e_suporta_fte() -> None:
    html_path = RAIZ / "componentes" / "mapa_leaflet" / "index.html"
    conteudo = html_path.read_text(encoding="utf-8")
    # Modo Corte preservado por padrão
    assert "DEFAULT_CATS_CORTE" in conteudo
    assert "suspensao_concluida" in conteudo
    # Modo FTE suportado com popup específico e legenda dinâmica
    assert 'currentPopupMode === "fte"' in conteudo
    assert "buildPopupHtmlFte" in conteudo
    assert "args.categories" in conteudo
    assert "args.popup_mode" in conteudo


# -----------------------------------------------------------------------------
# 2. Auditoria de Campo FTE (5 Detectores SQL + Capacidades Ausentes)
# -----------------------------------------------------------------------------
def test_auditoria_fte_cinco_detectores_e_protecao_falsos_positivos(banco_fase10: Path) -> None:
    avisos = obter_avisos_capacidades_ausentes_auditoria_fte()
    assert {a["capacidade"] for a in avisos} == {"tem_duracao", "tem_sla"}

    opcoes = obter_opcoes_filtros_auditoria_fte(banco_fase10)
    assert "2026-12-07" in opcoes["cobertura_gps_por_data"]
    assert opcoes["cobertura_gps_por_data"]["2026-12-06"]["pct"] == 25.0

    res = detectar_anomalias_fte(banco_fase10, tamanho_pagina=100)
    assert res["encontrado"] is True
    cont = res["resumo"]["contagem_por_tipo"]

    # 1. Sem GPS: apenas dia 07 (visita 2004 + visita 4001 fora de SE); dia 06 (<50% GPS) suprimido!
    assert cont[ANOMALIA_SEM_GPS] == 2
    sem_gps_visitas = {a["nr_visita"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_SEM_GPS}
    assert sem_gps_visitas == {"2004", "4001"}
    datas_sem_cov = res["resumo"]["datas_sem_cobertura_gps"]
    assert any(d["data_iso"] == "2026-12-06" for d in datas_sem_cov)

    # 2. Coordenada Repetida: 3 baixas de VALBER no mesmo ponto/dia (2001, 2002, 2003)
    assert cont[ANOMALIA_COORD_REPETIDA] == 3

    # 3. Rajada Temporal: 3 apontamentos de VALBER no minuto 11:15 via DATAHORAFIM
    assert cont[ANOMALIA_RAJADA_TEMPORAL] == 3

    # 4. Deslocamento Suspeito: salto de RUAN 1002 (09:00:45 Aracaju) -> 1003 (09:02:00 Itabaiana) em 75s
    assert cont[ANOMALIA_DESLOCAMENTO_SUSPEITO] == 1
    desl = next(a for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_DESLOCAMENTO_SUSPEITO)
    assert desl["nr_visita"] == "1003"
    assert desl["agente"] == "RUAN SANTANA SANTOS"
    assert "75s" in desl["detalhe"]

    # 5. Sequência de Improdutivas: apenas o bloco de 5 (3101..3105) de THANISI; bloco de 3 antes da venda NÃO dispara
    assert cont[ANOMALIA_SEQ_IMPRODUTIVAS] == 5
    seq_visitas = {a["nr_visita"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_SEQ_IMPRODUTIVAS}
    assert seq_visitas == {"3101", "3102", "3103", "3104", "3105"}

    # Filtro por classificação="AUSENTE" NÃO deve fabricar falsa sequência de 5 unindo blocos separados por VENDA!
    res_aus = detectar_anomalias_fte(
        banco_fase10,
        agentes=["THANISI SACRAMENTO DE JESUS"],
        classificacoes=["AUSENTE"],
    )
    seq_aus = {a["nr_visita"] for a in res_aus["anomalias"] if a["tipo_anomalia"] == ANOMALIA_SEQ_IMPRODUTIVAS}
    assert seq_aus == {"3101", "3103", "3105"}

    # Paginação, busca e CSV
    res_pag = detectar_anomalias_fte(banco_fase10, busca_texto="VALBER", pagina=2, tamanho_pagina=2)
    assert res_pag["paginacao"]["pagina"] == 2
    assert len(res_pag["itens_pagina"]) == 2
    assert len(res["ranking_agentes"]) >= 3

    csv_anom = gerar_csv_anomalias_fte(res["anomalias"]).decode("utf-8-sig")
    assert "Tipo de Anomalia;Severidade;Data;Horário (HH:MM:SS);Nr. Visita" in csv_anom
    for segredo in _SENTINELAS_LGPD:
        assert segredo not in csv_anom


# -----------------------------------------------------------------------------
# 3. Monitoramento em Tempo Real, Ritmo & Apontamentos Paginados FTE
# -----------------------------------------------------------------------------
def test_monitoramento_tempo_real_fte_relogio_semaforo_excel_clipboard(banco_fase10: Path) -> None:
    # Relógio 12:00:00 no dia 07/12/2026:
    # - THANISI último às 11:50:00 -> 10 min (600s) -> VERDE (< 15 min)
    # - VALBER último às 11:45:00 -> 15 min (900s) -> AMARELO (15m-1h)
    # - RUAN último às 10:10:15 -> 1h 49m 45s -> VERMELHO (> 1h)
    # - Demais agentes cadastrados sem visita -> VERMELHO (Sem registro no dia)
    res_tr = consultar_monitoramento_tempo_real_fte(
        banco_fase10,
        data_unica="2026-12-07",
        relogio_referencia="12:00:00",
        incluir_sem_registro=True,
    )
    assert res_tr["encontrado"] is True
    assert res_tr["relogio_referencia"] == "12:00:00"
    por_ag = {a["agente"]: a for a in res_tr["agentes"]}

    assert por_ag["THANISI SACRAMENTO DE JESUS"]["semaforo"] == SEMAFORO_VERDE
    assert por_ag["THANISI SACRAMENTO DE JESUS"]["ociosidade_segundos"] == 600
    assert por_ag["VALBER BATISTA SOUZA"]["semaforo"] == SEMAFORO_AMARELO
    assert por_ag["VALBER BATISTA SOUZA"]["ociosidade_segundos"] == 900
    assert por_ag["RUAN SANTANA SANTOS"]["semaforo"] == SEMAFORO_VERMELHO
    assert por_ag["RUAN SANTANA SANTOS"]["ociosidade_segundos"] > 3600
    assert por_ag["AGENTE FORA LISTA TESTE"]["agente_cadastrado"] is False

    # Semáforo automático sem relógio explícito usa último apontamento do dia (11:55:00)
    res_auto = consultar_monitoramento_tempo_real_fte(
        banco_fase10,
        data_unica="2026-12-07",
        incluir_sem_registro=False,
    )
    assert res_auto["relogio_referencia"] == "11:55:00"
    assert res_auto["resumo"]["agentes_sem_registro"] == 0

    # Filtros por Regional, Status e Busca
    res_filt = consultar_monitoramento_tempo_real_fte(
        banco_fase10,
        data_unica="2026-12-07",
        relogio_referencia="12:00:00",
        regionais=["Metropolitana"],
        status_semaforo=[SEMAFORO_VERDE],
        busca_agente="THANISI",
    )
    assert len(res_filt["agentes"]) == 1
    assert res_filt["agentes"][0]["agente"] == "THANISI SACRAMENTO DE JESUS"

    # Excel (.xlsx) válido e LGPD-safe
    xlsx_bytes = gerar_excel_monitoramento_fte(
        res_tr["agentes"],
        data_label=res_tr["data"],
        relogio_referencia=res_tr["relogio_referencia"],
    )
    df_xlsx = pd.read_excel(io.BytesIO(xlsx_bytes), engine="openpyxl", skiprows=1)
    assert "Agente" in df_xlsx.columns
    assert "Ociosidade" in df_xlsx.columns
    assert "Link Google Maps" in df_xlsx.columns
    xlsx_texto = df_xlsx.to_string()
    for segredo in _SENTINELAS_LGPD:
        assert segredo not in xlsx_texto

    # Clipboard text
    clip_txt = gerar_texto_clipboard_monitoramento_fte(res_tr)
    assert "MONITORAMENTO TEMPO REAL" in clip_txt
    assert "THANISI SACRAMENTO DE JESUS" in clip_txt
    for segredo in _SENTINELAS_LGPD:
        assert segredo not in clip_txt


def test_monitoramento_ritmo_e_apontamentos_paginados_fte(banco_fase10: Path) -> None:
    res_ritmo = consultar_monitoramento_ritmo_fte(
        banco_fase10,
        meta_por_agente=5,
        incluir_sem_registro=False,
    )
    assert res_ritmo["encontrado"] is True
    por_ag = {a["agente"]: a for a in res_ritmo["agentes"]}
    # RUAN tem 4 visitas dia 07 + 4 visitas dia 06 = 8 >= meta 5 -> VERDE
    assert por_ag["RUAN SANTANA SANTOS"]["total_visitas"] == 8
    assert por_ag["RUAN SANTANA SANTOS"]["semaforo"] == SEMAFORO_VERDE
    assert por_ag["THANISI SACRAMENTO DE JESUS"]["total_visitas"] == 9
    assert por_ag["THANISI SACRAMENTO DE JESUS"]["semaforo"] == SEMAFORO_VERDE

    res_ap = consultar_apontamentos_paginados_fte(
        banco_fase10,
        data_unica="2026-12-07",
        agentes=["RUAN SANTANA SANTOS"],
        pagina=1,
        tamanho_pagina=2,
    )
    assert res_ap["encontrado"] is True
    assert res_ap["paginacao"]["total_itens"] == 4
    assert res_ap["paginacao"]["total_paginas"] == 2
    assert len(res_ap["itens_pagina"]) == 2
    # Ordenação mais recente primeiro
    assert res_ap["itens_pagina"][0]["nr_visita"] == "1004"
    assert res_ap["itens_pagina"][0]["google_maps_url"].startswith("https://www.google.com/maps?q=")

    csv_ap = gerar_csv_apontamentos_fte(res_ap["todos_filtrados"]).decode("utf-8-sig")
    assert "Nr. Visita;Data;Horário (HH:MM:SS);Agente" in csv_ap
    for segredo in _SENTINELAS_LGPD:
        assert segredo not in csv_ap


# -----------------------------------------------------------------------------
# 4. Auditoria Transversal LGPD em todos os Payloads da Fase 10
# -----------------------------------------------------------------------------
def test_blindagem_lgpd_total_fase10(banco_fase10: Path) -> None:
    payloads: list[Any] = [
        banco_fte.obter_opcoes_filtros_mapa_fte(banco_fase10),
        banco_fte.consultar_pontos_mapa_fte(banco_fase10),
        detectar_anomalias_fte(banco_fase10),
        consultar_monitoramento_tempo_real_fte(banco_fase10, relogio_referencia="12:00:00"),
        consultar_monitoramento_ritmo_fte(banco_fase10),
        consultar_apontamentos_paginados_fte(banco_fase10),
    ]
    blob = "\n".join(str(p) for p in payloads)
    for segredo in _SENTINELAS_LGPD:
        assert segredo not in blob


# -----------------------------------------------------------------------------
# 5. Smoke Test no Banco Real FTE (se presente localmente)
# -----------------------------------------------------------------------------
def test_smoke_banco_real_fte_fase10() -> None:
    if not banco_fte.banco_fte_existe_e_valido(banco_fte.BANCO_FTE_PADRAO_PATH):
        pytest.skip("Banco real producao_fte_recadastro.duckdb não presente neste ambiente.")

    op_mapa = banco_fte.obter_opcoes_filtros_mapa_fte(banco_fte.BANCO_FTE_PADRAO_PATH)
    res_mapa = banco_fte.consultar_pontos_mapa_fte(banco_fte.BANCO_FTE_PADRAO_PATH)
    assert res_mapa["encontrado"] is True
    assert op_mapa["cobertura_gps_geral"]["total"] >= res_mapa["resumo"]["total_pontos_exibidos"]

    res_aud = detectar_anomalias_fte(banco_fte.BANCO_FTE_PADRAO_PATH)
    assert res_aud["encontrado"] is True

    res_tr = consultar_monitoramento_tempo_real_fte(banco_fte.BANCO_FTE_PADRAO_PATH)
    assert res_tr["encontrado"] is True
    assert res_tr["resumo"]["total_agentes"] > 0
