"""Testes automatizados da Fase 8 — Chatbot Analítico, Text-to-SQL Seguro & Gráficos FTE."""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import dominio.fte.banco as banco_fte  # noqa: E402
from core.agente import (  # noqa: E402
    DECLARACOES_FERRAMENTAS,
    DECLARACOES_FERRAMENTAS_FTE,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_FTE,
    consultar_capacidades_contrato_fte,
    montar_atalhos_executivos_fte,
    obter_configuracao_agente_contrato,
    perguntar_ao_agente,
)
from dominio.corte.banco import ErroSegurancaSQL, LIMITE_LINHAS_SQL_MAXIMO  # noqa: E402
from core.config import config_fte_padrao, config_padrao  # noqa: E402
from core.contratos import CONTRATO_CORTE, CONTRATO_FTE  # noqa: E402
from core.dados import preparar_dataframe  # noqa: E402
from dominio.fte.graficos import (  # noqa: E402
    TIPOS_GRAFICO_FTE_VALIDOS,
    construir_grafico_altair_fte,
    construir_paineis_metas_fte,
    gerar_especificacao_grafico_fte,
    gerar_grafico_dinamico_sql_fte,
)


def _montar_csv_fte_bytes(linhas: list[dict[str, str]]) -> bytes:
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
        "matricula",
        "possuiHidrometro",
        "sp_AlvoSupressao",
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
        "LIGACAO": "LIG-SIGILOSA-999",
        "LATITUDE": "-1091234",
        "LONGITUDE": "-3705432",
        "DATAHORAFIM": "06/12/2026 08:15:00",
        "tipoApontamento": "",
        "tipoApontamento_Sl_rec": "",
        "fraudeConstatada": "",
        "estado": "SE",
        "municipio": "Lagarto",
        "cmrClas_municipio": "",
        "municipio_Sl_rec": "",
        "bairro": "Centro",
        "sitImovel": "Ocupado",
        "sitImovel_Sl_rec": "",
        "matricula": "Possui",
        "possuiHidrometro": "Sim",
        "sp_AlvoSupressao": "Não",
        "moradorCpfCnpj_Sl_rec": "123.456.789-00",
        "nomeMorador_Sl_rec": "Morador Sigiloso FTE",
        "telefoneCelular_Sl_rec": "79999990000",
        "email_sl_rec": "sigilo@teste.local",
        "endereco": "Rua Secreta FTE 99",
        "observacao": "Obs privada morador",
    }
    base.update(sobrescritas)
    return base


@pytest.fixture(scope="module")
def banco_fte_fase8(tmp_path_factory) -> Path:
    tmp_path = tmp_path_factory.mktemp("fase8_fte")
    caminho_db = tmp_path / "fte_fase8.duckdb"
    banco_fte.inicializar_banco_fte(caminho_db, popular_agentes_padrao=True)

    linhas = [
        # Dia 2026-12-06 (4 visitas)
        _linha_padrao(
            NRVISITA="9001",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            FASE="1° Visita",
            DATAHORAFIM="06/12/2026 08:15:00",
            tipoApontamento="",
            tipoApontamento_Sl_rec="Ligação Nova",
            municipio="",
            municipio_Sl_rec="Lagarto",
            sitImovel="",
            sitImovel_Sl_rec="Ocupado",
        ),
        _linha_padrao(
            NRVISITA="9002",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="Finalizada",
            FASE="1° Visita",
            DATAHORAFIM="06/12/2026 08:45:00",
            tipoApontamento="Cliente Ausente",
            municipio="Lagarto",
        ),
        _linha_padrao(
            NRVISITA="9003",
            AGENTE="JEFERSON YURE SILVA OLIVEIRA",
            SITUACAO="Finalizada",
            FASE="3° Visita",
            DATAHORAFIM="06/12/2026 09:10:00",
            tipoApontamento="Recusa",
            municipio="Nossa Senhora da Glória",
            sitImovel="Desocupado",
            matricula="Não Possui",
            possuiHidrometro="Não",
        ),
        _linha_padrao(
            NRVISITA="9004",
            AGENTE="JAFET RAMOS DE JESUS",  # alias oficial -> JAFERT RAMOS DE JESUS
            SITUACAO="Finalizada",
            FASE="1° Visita",
            DATAHORAFIM="06/12/2026 14:05:00",
            tipoApontamento="Fraude Constatada",
            fraudeConstatada="By-pass",
            municipio="Tobias Barreto",
            sp_AlvoSupressao="Sim",
        ),
        # Dia 2026-12-07 (5 visitas)
        _linha_padrao(
            NRVISITA="9005",
            AGENTE="RUAN SANTANA SANTOS",
            SITUACAO="SE LIGA - RECADASTRO",
            FASE="3° Visita",
            DATAHORAFIM="07/12/2026 09:20:00",
            tipoApontamento="",
            tipoApontamento_Sl_rec="Ativação Comercial",
            municipio="",
            municipio_Sl_rec="Lagarto",
            matricula="Não Possui",
            possuiHidrometro="Não",
        ),
        _linha_padrao(
            NRVISITA="9006",
            AGENTE="JULIANA IDALINO",  # alias oficial -> JULIANA IDALINO DE FRANCA
            SITUACAO="SE LIGA - RECADASTRO",
            FASE="1° Visita",
            DATAHORAFIM="07/12/2026 10:15:00",
            tipoApontamento="",
            tipoApontamento_Sl_rec="Ligação Nova",
            municipio="Aracaju",
        ),
        _linha_padrao(
            NRVISITA="9007",
            AGENTE="JULIANA IDALINO",
            SITUACAO="Finalizada",
            FASE="1° Visita",
            DATAHORAFIM="07/12/2026 10:40:00",
            tipoApontamento="CLIENTE AUSENTE",  # variação de caixa intencional
            municipio="Aracaju",
        ),
        _linha_padrao(
            NRVISITA="9008",
            AGENTE="JEFERSON YURE SILVA OLIVEIRA",
            SITUACAO="Finalizada",
            FASE="3° Visita",
            DATAHORAFIM="07/12/2026 14:30:00",
            tipoApontamento="Situação Regular",
            municipio="Nossa Senhora da Glória",
        ),
        _linha_padrao(
            NRVISITA="9009",
            AGENTE="AGENTE EXTRA FORA",  # fora da lista oficial
            SITUACAO="Finalizada",
            FASE="1° Visita",
            DATAHORAFIM="07/12/2026 15:00:00",
            tipoApontamento="Situação Regular",
            municipio="Aracaju",
        ),
    ]

    csv_bytes = _montar_csv_fte_bytes(linhas)
    banco_fte.carregar_arquivos_fte(
        [("recadastro_dez.csv", csv_bytes)],
        caminho_banco=caminho_db,
        modo="substituir",
        deduplicar_nr_visita=True,
    )
    return caminho_db


@pytest.fixture(scope="module")
def banco_fte_vazio(tmp_path_factory) -> Path:
    caminho_db = tmp_path_factory.mktemp("fase8_vazio") / "fte_vazio.duckdb"
    banco_fte.inicializar_banco_fte(caminho_db, popular_agentes_padrao=True)
    return caminho_db


@pytest.fixture(scope="module")
def banco_fte_um_dia(tmp_path_factory) -> Path:
    caminho_db = tmp_path_factory.mktemp("fase8_um_dia") / "fte_um_dia.duckdb"
    banco_fte.inicializar_banco_fte(caminho_db, popular_agentes_padrao=True)
    csv_bytes = _montar_csv_fte_bytes(
        [
            _linha_padrao(
                NRVISITA="8001",
                AGENTE="RUAN SANTANA SANTOS",
                SITUACAO="SE LIGA - RECADASTRO",
                DATAHORAFIM="07/12/2026 09:00:00",
            )
        ]
    )
    banco_fte.carregar_arquivos_fte([("um_dia.csv", csv_bytes)], caminho_banco=caminho_db)
    return caminho_db


# -----------------------------------------------------------------------------
# 1. Ferramentas Analíticas Determinísticas FTE
# -----------------------------------------------------------------------------
def test_ferramentas_deterministicas_fte_calculam_corretamente(banco_fte_fase8: Path) -> None:
    periodos = banco_fte.listar_periodos_fte(banco_fte_fase8)
    assert periodos["encontrado"] is True
    assert periodos["total_visitas"] == 9
    assert periodos["total_dias"] == 2
    assert periodos["datas_disponiveis"] == ["2026-12-06", "2026-12-07"]
    assert len(periodos["arquivos"]) == 1

    contagem = banco_fte.contar_agentes_equipes_fte(banco_fte_fase8)
    assert contagem["encontrado"] is True
    assert contagem["total_agentes_cadastrados"] == 108
    assert contagem["total_equipes_cadastradas"] == 23
    assert contagem["total_regionais_cadastradas"] == 3
    assert contagem["agentes_cadastrados_ativos"] == 4
    assert contagem["agentes_fora_lista"] == 1
    assert contagem["total_agentes_ativos"] == 5

    prod = banco_fte.consultar_producao_categorias_fte(banco_fte_fase8)
    assert prod["encontrado"] is True
    assert prod["total_visitas"] == 9
    assert prod["total_vendas"] == 3
    assert prod["taxa_conversao_pct"] == 33.33
    assert prod["categorias_mapa"] == {
        "VENDAS": 3,
        "AUSENTE": 2,
        "RECUSA": 1,
        "FRAUDE": 1,
        "OUTROS": 2,
    }

    # Filtro tolerante a regional ("Sul") e data relativa ("última")
    prod_sul = banco_fte.consultar_producao_categorias_fte(
        banco_fte_fase8,
        regional="Sul",
        data_inicio="última",
    )
    assert prod_sul["total_visitas"] == 1
    assert prod_sul["total_vendas"] == 1
    assert prod_sul["taxa_conversao_pct"] == 100.0

    # Detalhamento de tipo_apontamento unificando 'Cliente Ausente' e 'CLIENTE AUSENTE'
    det_ap = banco_fte.consultar_detalhamento_campo_fte(
        banco_fte_fase8,
        dimensao="tipo_apontamento",
    )
    valores_ap = {item["valor"].upper(): item["quantidade"] for item in det_ap["itens"]}
    assert valores_ap["CLIENTE AUSENTE"] == 2
    assert valores_ap["SITUAÇÃO REGULAR"] == 2

    det_fase = banco_fte.consultar_detalhamento_campo_fte(banco_fte_fase8, dimensao="fase")
    fases = {item["valor"]: item["quantidade"] for item in det_fase["itens"]}
    assert fases == {"1° Visita": 6, "3° Visita": 3}

    # Metas (meta_por_agente = 2 para validar quem bateu vs não bateu)
    metas = banco_fte.avaliar_metas_fte(
        banco_fte_fase8,
        meta_por_agente=2,
        incluir_zerados=False,
    )
    assert metas["encontrado"] is True
    assert metas["total_bateram_meta"] == 3  # Ruan (3), Juliana (2), Jeferson (2)
    assert metas["total_agentes_avaliados"] == 108
    assert metas["total_zerados"] == 104
    assert len(metas["todos_agentes"]) == 4  # incluir_zerados=False
    assert len(metas["agentes_fora_lista_no_periodo"]) == 1
    assert metas["por_equipe"][0]["meta_equipe"] >= 2

    # Ritmo diário e horário
    ritmo = banco_fte.consultar_ritmo_fte(banco_fte_fase8, granularidade="ambos")
    assert ritmo["encontrado"] is True
    assert ritmo["dias_com_producao"] == 2
    assert ritmo["dia_pico"]["data_iso"] == "2026-12-07"
    assert ritmo["hora_pico"]["hora_cheia"] in {8, 9, 10, 14}
    assert len(ritmo["por_hora"]) == 5  # 08h, 09h, 10h, 14h, 15h -> 5 horas!
    assert {h["hora_rotulo"] for h in ritmo["por_hora"]} == {"08h", "09h", "10h", "14h", "15h"}

    # Comparativo entre datas (padrão penúltima vs última)
    comp = banco_fte.comparar_periodos_fte(banco_fte_fase8)
    assert comp["encontrado"] is True
    assert comp["periodo_base"]["data_inicio"] == "2026-12-06"
    assert comp["periodo_comparado"]["data_inicio"] == "2026-12-07"
    assert comp["variacao_geral"]["delta_visitas"] == 1
    assert comp["variacao_geral"]["delta_vendas"] == 1

    # Ranking por equipe e município
    rank_eq = banco_fte.consultar_ranking_fte(banco_fte_fase8, nivel="equipe", metrica="vendas")
    assert rank_eq["encontrado"] is True
    assert rank_eq["itens"][0]["vendas"] == 2  # Lagarto Equipe 1 (Ruan)

    rank_mun = banco_fte.consultar_ranking_fte(banco_fte_fase8, nivel="municipio", metrica="total_visitas")
    assert rank_mun["encontrado"] is True
    assert rank_mun["itens"][0]["total_visitas"] == 3


def test_ferramentas_fte_tratam_banco_vazio_e_um_dia_sem_erro(
    banco_fte_vazio: Path,
    banco_fte_um_dia: Path,
) -> None:
    periodos_vazio = banco_fte.listar_periodos_fte(banco_fte_vazio)
    assert periodos_vazio["encontrado"] is False
    assert periodos_vazio["total_visitas"] == 0

    prod_vazio = banco_fte.consultar_producao_categorias_fte(banco_fte_vazio)
    assert prod_vazio["encontrado"] is False
    assert prod_vazio["taxa_conversao_pct"] == 0.0

    metas_vazio = banco_fte.avaliar_metas_fte(banco_fte_vazio)
    assert metas_vazio["encontrado"] is False

    comp_um_dia = banco_fte.comparar_periodos_fte(banco_fte_um_dia)
    assert comp_um_dia["encontrado"] is False
    assert "apenas 1 data" in comp_um_dia["erro"]


# -----------------------------------------------------------------------------
# 2. Text-to-SQL Seguro FTE (AST + Whitelist + LGPD + LIMIT + Timeout)
# -----------------------------------------------------------------------------
def test_sql_analitico_fte_aceita_consultas_validas_e_cte(banco_fte_fase8: Path) -> None:
    res = banco_fte.consultar_sql_analitico_fte(
        banco_fte_fase8,
        """
        WITH base AS (
            SELECT regional, classificacao, eh_venda
            FROM vw_visitas_fte_enriquecida
        )
        SELECT
            regional,
            COUNT(*) AS visitas,
            SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas
        FROM base
        GROUP BY regional
        ORDER BY visitas DESC
        """,
    )
    assert res["encontrado"] is True
    assert res["bloqueado_seguranca"] is False
    assert res["total_linhas_retornadas"] == 4

    # Consulta cruzada com agentes_fte e vw_agentes_fte_fora_lista
    res_fora = banco_fte.consultar_sql_analitico_fte(
        banco_fte_fase8,
        "SELECT agente_original, total_registros FROM vw_agentes_fte_fora_lista",
    )
    assert res_fora["encontrado"] is True
    assert res_fora["linhas"][0]["agente_original"] == "AGENTE EXTRA FORA"

    # Limite máximo clampado e sinalização de truncamento
    res_lim = banco_fte.consultar_sql_analitico_fte(
        banco_fte_fase8,
        "SELECT nr_visita FROM vw_visitas_fte_enriquecida ORDER BY nr_visita",
        limite_linhas=3,
    )
    assert res_lim["encontrado"] is True
    assert res_lim["total_linhas_retornadas"] == 3
    assert res_lim["truncado"] is True

    res_max = banco_fte.consultar_sql_analitico_fte(
        banco_fte_fase8,
        "SELECT nr_visita FROM vw_visitas_fte_enriquecida",
        limite_linhas=9999,
    )
    assert res_max["limite_aplicado"] == LIMITE_LINHAS_SQL_MAXIMO


@pytest.mark.parametrize(
    "sql_bloqueado",
    [
        "SELECT * FROM visitas_fte",
        "SELECT morador_cpf_cnpj_sl_rec FROM visitas_fte",
        "SELECT nome_morador_sl_rec FROM vw_visitas_fte_enriquecida",
        "SELECT telefone_celular_sl_rec FROM vw_visitas_fte_enriquecida",
        "SELECT endereco_coalescido FROM vw_visitas_fte_enriquecida",
        "SELECT ligacao FROM vw_visitas_fte_enriquecida",
        "SELECT latitude, longitude FROM vw_visitas_fte_enriquecida",
        "SELECT _lat_norm, _lon_norm FROM vw_visitas_fte_enriquecida",
        "SELECT * FROM arquivos_carga_fte",
        "SELECT * FROM fechamento",
        "DELETE FROM agentes_fte",
        "UPDATE agentes_fte SET equipe = 'X'",
        "DROP TABLE visitas_fte",
        "COPY (SELECT * FROM vw_visitas_fte_enriquecida) TO 'out.csv'",
        "ATTACH 'outro.duckdb' AS x",
        "SHOW TABLES",
        "DESCRIBE vw_visitas_fte_enriquecida",
        "SELECT 1 FROM vw_visitas_fte_enriquecida; DROP TABLE agentes_fte",
        "SELECT * FROM read_csv('qualquer.csv')",
        "SELECT $$abc$$ FROM vw_visitas_fte_enriquecida",
    ],
)
def test_sql_analitico_fte_bloqueia_lgpd_e_comandos_inseguros(
    banco_fte_fase8: Path,
    sql_bloqueado: str,
) -> None:
    with pytest.raises(ErroSegurancaSQL):
        banco_fte.validar_sql_analitico_fte(sql_bloqueado)

    res = banco_fte.consultar_sql_analitico_fte(banco_fte_fase8, sql_bloqueado)
    assert res["encontrado"] is False
    assert res["bloqueado_seguranca"] is True


def test_sql_analitico_fte_timeout_real(banco_fte_fase8: Path) -> None:
    sql_pesado = """
    WITH a AS (SELECT id_registro FROM vw_visitas_fte_enriquecida),
         b AS (
             SELECT a1.id_registro || '-' || a2.id_registro || '-' || a3.id_registro AS chave
             FROM a a1 CROSS JOIN a a2 CROSS JOIN a a3
         )
    SELECT SUM(LENGTH(sha256(b1.chave || ':' || b2.chave))) AS total
    FROM b b1 CROSS JOIN b b2
    """
    res = banco_fte.consultar_sql_analitico_fte(
        banco_fte_fase8,
        sql_pesado,
        timeout_segundos=0.05,
    )
    assert res["encontrado"] is False
    assert res["timeout_excedido"] is True


# -----------------------------------------------------------------------------
# 3. Gráficos Prontos & Dinâmicos FTE (graficos_fte.py)
# -----------------------------------------------------------------------------
@pytest.mark.parametrize("tipo", TIPOS_GRAFICO_FTE_VALIDOS)
def test_graficos_fte_fixos_geram_especificacao_e_altair_valido(
    banco_fte_fase8: Path,
    tipo: str,
) -> None:
    cfg = config_fte_padrao()
    cfg["meta_por_agente"] = 2

    kwargs: dict[str, Any] = {"caminho_banco": banco_fte_fase8}
    if tipo == "recorte_dimensao":
        kwargs["dimensao"] = "municipio"

    payload, spec = gerar_especificacao_grafico_fte(tipo, cfg, **kwargs)
    assert payload["gerado"] is True
    assert spec is not None
    assert spec.metadados["contrato"] == CONTRATO_FTE

    if spec.tipo == "metas_agentes" and spec.metadados.get("modo_visual") == "panorama_completo_fte":
        paineis = construir_paineis_metas_fte(spec)
        assert set(paineis.keys()) == {"rosca", "faixas", "todos_agentes"}
        for chart in paineis.values():
            assert isinstance(chart.to_dict(), dict)
    else:
        chart = construir_grafico_altair_fte(spec)
        assert isinstance(chart.to_dict(), dict)


def test_graficos_fte_metas_por_equipe_e_dinamicos(banco_fte_fase8: Path) -> None:
    cfg = config_fte_padrao()
    cfg["meta_por_agente"] = 2
    payload_eq, spec_eq = gerar_especificacao_grafico_fte(
        "metas_agentes",
        cfg,
        caminho_banco=banco_fte_fase8,
        agrupar_por="equipe",
        top_n=10,
    )
    assert payload_eq["gerado"] is True
    assert spec_eq is not None
    assert isinstance(construir_grafico_altair_fte(spec_eq).to_dict(), dict)

    consultas_dinamicas = [
        (
            "barras",
            "SELECT regional, COUNT(*) AS visitas FROM vw_visitas_fte_enriquecida GROUP BY regional",
            "regional",
            "visitas",
            None,
        ),
        (
            "barras_horizontais",
            "SELECT municipio, SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas FROM vw_visitas_fte_enriquecida GROUP BY municipio",
            "municipio",
            "vendas",
            None,
        ),
        (
            "linhas",
            "SELECT data_iso, COUNT(*) AS visitas FROM vw_visitas_fte_enriquecida GROUP BY data_iso ORDER BY data_iso",
            "data_iso",
            "visitas",
            None,
        ),
        (
            "dispersao",
            """
            SELECT
                agente_oficial,
                regional,
                COUNT(*) AS visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas
            FROM vw_visitas_fte_enriquecida
            WHERE agente_cadastrado = TRUE
            GROUP BY agente_oficial, regional
            """,
            "visitas",
            "vendas",
            "regional",
        ),
    ]

    for tipo_graf, sql, cx, cy, ccor in consultas_dinamicas:
        pay, spec = gerar_grafico_dinamico_sql_fte(
            banco_fte_fase8,
            sql=sql,
            tipo_grafico=tipo_graf,
            titulo=f"Teste {tipo_graf}",
            coluna_x=cx,
            coluna_y=cy,
            coluna_cor=ccor,
            coluna_rotulo="agente_oficial" if tipo_graf == "dispersao" else None,
        )
        assert pay["gerado"] is True
        assert spec is not None
        assert spec.metadados["contrato"] == CONTRATO_FTE
        assert isinstance(construir_grafico_altair_fte(spec).to_dict(), dict)

    # Bloqueio LGPD em gráfico dinâmico FTE
    pay_bloq, spec_bloq = gerar_grafico_dinamico_sql_fte(
        banco_fte_fase8,
        sql="SELECT nome_morador_sl_rec, COUNT(*) AS qtd FROM visitas_fte GROUP BY 1",
        tipo_grafico="barras",
        titulo="Tentativa LGPD",
        coluna_x="nome_morador_sl_rec",
        coluna_y="qtd",
    )
    assert pay_bloq["gerado"] is False
    assert pay_bloq["bloqueado_seguranca"] is True
    assert spec_bloq is None


# -----------------------------------------------------------------------------
# 4. Roteamento Multi-Contrato do Agente, Capacidades Ausentes & LGPD
# -----------------------------------------------------------------------------
class _FakeInteractionsSequencial:
    """Simula sequência de chamadas de ferramentas e resposta final."""

    def __init__(self, chamadas_fn: list[tuple[str, dict[str, Any]]], resposta_final: str) -> None:
        self._chamadas_fn = chamadas_fn
        self._resposta_final = resposta_final
        self.chamadas: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.chamadas.append(kwargs)
        idx = len(self.chamadas) - 1
        if idx < len(self._chamadas_fn):
            nome, args = self._chamadas_fn[idx]
            return SimpleNamespace(
                id=f"int_{idx + 1}",
                steps=[
                    SimpleNamespace(
                        type="function_call",
                        id=f"call_{idx + 1}",
                        name=nome,
                        arguments=args,
                    )
                ],
                output_text=None,
            )
        return SimpleNamespace(
            id=f"int_{idx + 1}",
            steps=[],
            output_text=self._resposta_final,
        )


def test_roteamento_e_capacidades_ausentes_fte() -> None:
    prompt_fte, tools_fte = obter_configuracao_agente_contrato(CONTRATO_FTE)
    prompt_corte, tools_corte = obter_configuracao_agente_contrato(CONTRATO_CORTE)
    assert prompt_fte == SYSTEM_PROMPT_FTE
    assert tools_fte == DECLARACOES_FERRAMENTAS_FTE
    assert prompt_corte == SYSTEM_PROMPT
    assert tools_corte == DECLARACOES_FERRAMENTAS

    for tema in ("faturamento em R$", "controle de SLA", "duração individual", "tipo de veículo moto/carro", "ciclo"):
        cap = consultar_capacidades_contrato_fte(tema)
        assert cap["disponivel"] is False
        assert "**FTE**" in cap["mensagem_amigavel"] and "FTE & Recadastro" not in cap["mensagem_amigavel"]
        assert len(cap["indicadores_disponiveis"]) > 0

    atalhos_1_dia = montar_atalhos_executivos_fte({"datas_disponiveis": ["2026-12-07"]})
    assert len(atalhos_1_dia[0]) == 4 and len(atalhos_1_dia[1]) == 4
    atalhos_2_dias = montar_atalhos_executivos_fte({"datas_disponiveis": ["2026-12-06", "2026-12-07"]})
    assert "2026-12-07" in atalhos_2_dias[0][0]["pergunta"]


def test_perguntar_ao_agente_fte_executa_ferramentas_graficos_e_protege_lgpd(
    banco_fte_fase8: Path,
) -> None:
    fake = _FakeInteractionsSequencial(
        chamadas_fn=[
            ("consultar_producao_categorias_fte", {}),
            ("gerar_grafico_fte", {"tipo": "categorias_conversao"}),
            (
                "gerar_grafico_dinamico_fte",
                {
                    "sql": "SELECT fase, COUNT(*) AS visitas FROM vw_visitas_fte_enriquecida GROUP BY fase ORDER BY visitas DESC",
                    "tipo_grafico": "barras",
                    "titulo": "Visitas por Fase",
                    "coluna_x": "fase",
                    "coluna_y": "visitas",
                },
            ),
            ("consultar_capacidades_contrato_fte", {"capacidade_ou_tema": "faturamento"}),
        ],
        resposta_final=(
            "Foram registradas 9 visitas (3 vendas, conversão de 33,33%). "
            "Observação: a base FTE não possui Faturamento (R$)."
        ),
    )
    fake_client = SimpleNamespace(interactions=fake)

    cfg = config_fte_padrao()
    cfg["meta_por_agente"] = 2

    resposta = perguntar_ao_agente(
        pergunta="Qual a produção, vendas e faturamento?",
        caminho_banco=banco_fte_fase8,
        config=cfg,
        client=fake_client,
        contrato_id=CONTRATO_FTE,
    )

    assert "33,33%" in resposta.texto
    assert len(resposta.ferramentas_usadas) == 4
    assert all(not f.erro for f in resposta.ferramentas_usadas)
    assert len(resposta.graficos) == 2
    assert all(g.metadados.get("contrato") == CONTRATO_FTE for g in resposta.graficos)

    # Verifica que o prompt e as tools enviados foram os de FTE e sem vazamento LGPD
    primeira = fake.chamadas[0]
    assert primeira["system_instruction"] == SYSTEM_PROMPT_FTE
    assert primeira["tools"] == DECLARACOES_FERRAMENTAS_FTE
    tudo_enviado = json.dumps(fake.chamadas, ensure_ascii=False)
    for dado_lgpd in (
        "123.456.789-00",
        "Morador Sigiloso FTE",
        "79999990000",
        "Rua Secreta FTE 99",
        "LIG-SIGILOSA-999",
        "Obs privada morador",
    ):
        assert dado_lgpd not in tudo_enviado


def test_perguntar_ao_agente_fte_exige_banco_e_mantem_regressao_zero_corte() -> None:
    fake_client = SimpleNamespace(interactions=_FakeInteractionsSequencial([], "ok"))
    with pytest.raises(ValueError, match="caminho_banco"):
        perguntar_ao_agente(
            pergunta="Olá",
            config=config_fte_padrao(),
            client=fake_client,
            contrato_id=CONTRATO_FTE,
        )

    # Regressão zero do Corte & Religação usando df + contrato_id padrão
    df = preparar_dataframe(
        pd.DataFrame(
            [
                {
                    "equipe": "Equipe A",
                    "ciclo": "10/10/2026",
                    "status_atividade": "Concluído",
                    "ordem_servico": "501",
                    "nome_morador": "Sigiloso Corte",
                }
            ]
        )
    )
    fake_corte = _FakeInteractionsSequencial(
        [("contar_os_ciclo", {"ciclo": "10/10/2026"})],
        "Ciclo 10/10/2026 possui 1 OS concluída.",
    )
    resp_corte = perguntar_ao_agente(
        pergunta="Quantas OS no ciclo 10/10/2026?",
        df=df,
        config=config_padrao(),
        client=SimpleNamespace(interactions=fake_corte),
    )
    assert "1 OS concluída" in resp_corte.texto
    assert fake_corte.chamadas[0]["system_instruction"] == SYSTEM_PROMPT
    assert "Sigiloso Corte" not in json.dumps(fake_corte.chamadas, ensure_ascii=False)
