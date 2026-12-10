"""Testes automatizados da Fase 2: Tempos, SLA, Sincronização de Veículos e Ritmo Diário.

Cobre:
- Migration `002_tempos_e_sla.sql` (criação do zero, migração incremental em banco legado,
  idempotência e blindagem LGPD na view `vw_fechamento_enriquecido`).
- Parsing determinístico de `duracao_minutos`, `deslocamento_minutos`, `inicio_sla_ts`,
  `fim_sla_ts` (incluindo proteção contra o bug de ano de 2 dígitos `DD/MM/YY` no DuckDB),
  `fim_execucao_ts` (incluindo virada de meia-noite), `dentro_do_sla`, `precisao_sla`
  e `dia_semana`/`dia_semana_num`.
- Sincronização de edições manuais de veículo (`Moto`/`Carro`) diretamente na tabela
  `equipes` do DuckDB, refletindo em metas, SQL analítico e exportação consolidada.
- Indicadores de dias trabalhados, média diária de OS, projeção de ciclo cheio e
  diagnóstico de ciclo parcial (férias/afastamentos/admissões vs. baixa produtividade).
- Integração com `agente.py` e CLI `--migrar`.
"""

from __future__ import annotations

import json
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import duckdb
import pandas as pd

from core.agente import perguntar_ao_agente
from dominio.corte.banco import (
    MIGRATION_001_PATH,
    VIEW_ENRIQUECIDA,
    aplicar_migrations_banco,
    atualizar_veiculos_equipes_banco,
    avaliar_metas_banco,
    consultar_ritmo_diario_equipes_banco,
    consultar_sql_analitico_banco,
    consultar_tempos_e_sla_banco,
    exportar_consolidado_banco,
    listar_equipes_banco,
    reconstruir_banco_completo,
    sincronizar_mapa_veiculos_para_banco,
)
from core.config import config_padrao
from core.dados import COLUNAS_LGPD_PROIBIDAS
from scripts.importar_banco import main as cli_importar_main


def _criar_planilhas_fase2(tmp_path):
    """Cria base sintética realista cobrindo todos os formatos de tempos, SLA e ritmo diário."""
    fechamento_xlsx = tmp_path / "base_fase2.xlsx"
    equipes_xlsx = tmp_path / "equipes_fase2.xlsx"

    # Ciclo 10/10/2026 com 6 dias de operação (12/10 a 17/10/2026 — seg a sáb):
    # - SER108T (JOÃO MOTO, Moto): trabalha todos os 6 dias, faz 12 OS (2 OS/dia -> ritmo baixo p/ meta 24)
    # - SER109T (MARIA PARCIAL, Moto): trabalha apenas 2 dias (12/10 e 13/10), faz 10 OS (5 OS/dia -> projeção 30 >= 24!)
    # - SER110T (CARLOS CARRO, Carro): trabalha 5 dias, faz 5 OS (bate meta Carro=5)
    # - SER999T (Sem cadastro TOA): trabalha 1 dia, 1 OS
    linhas_10: list[dict[str, Any]] = []
    os_seq = 1000

    # 1. JOÃO MOTO: 2 OS por dia durante 6 dias (Seg 12/10 a Sáb 17/10) = 12 OS
    datas_ciclo = [
        ("12/10/2026", "12/10/26 08:00", "12/10/26 18:00", "09:00 - 09:05", "00:05", "00:04"),  # seg, dentro SLA (DD/MM/YY)
        ("13/10/2026", "13/10/2026 08:00:00", "13/10/2026 09:00:00", "10:00 - 10:15", "00:15:00", "00:10:00"),  # ter, fora SLA (DD/MM/YYYY)
        ("14/10/2026", "14/10/26 08:00", "15/10/26 12:00", None, None, None),  # qua, sem inicio_fim -> dentro SLA por data
        ("15/10/2026", "10/10/26 08:00", "14/10/26 12:00", None, None, None),  # qui, sem inicio_fim -> fora SLA por data
        ("16/10/2026", "16/10/26 22:00", "17/10/26 01:00", "23:50 - 00:15", "00:25", "00:06"),  # sex, virada meia-noite -> 17/10 00:15 <= 17/10 01:00 (dentro!)
        ("17/10/2026", None, None, "11:00 - 11:07", "1", "00:03"),  # sáb, sem SLA e duracao='1' (ambígua -> NULL)
    ]
    for data_str, ini_sla, fim_sla, ini_fim, dur, desl in datas_ciclo:
        for _ in range(2):
            os_seq += 1
            linhas_10.append(
                {
                    "id": str(os_seq),
                    "data": data_str,
                    "status_atividade": "Concluído",
                    "nome_morador": f"Morador Sigiloso {os_seq}",
                    "endereco": f"Rua Confidencial {os_seq}",
                    "bairro": "Centro",
                    "cidade": "Aracaju",
                    "inicio_fim": ini_fim,
                    "inicio_sla": ini_sla,
                    "fim_sla": fim_sla,
                    "duracao": dur,
                    "tempo_deslocamento": desl,
                    "tipo_atividade": "Suspensão",
                    "ordem_servico": str(os_seq),
                    "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                    "matricula_unidade_comercial": str(90000 + os_seq),
                    "hidrometro": f"H-{os_seq}",
                    "equipe": "SER108T",
                    "ciclo": "10/10/2026",
                    "Valor Item": 26.0,
                }
            )

    # 2. MARIA PARCIAL: trabalha só 2 dias (12/10 e 13/10) fazendo 5 OS/dia = 10 OS
    for data_str in ("12/10/2026", "13/10/2026"):
        for _ in range(5):
            os_seq += 1
            linhas_10.append(
                {
                    "id": str(os_seq),
                    "data": data_str,
                    "status_atividade": "Concluído",
                    "nome_morador": f"Morador Sigiloso {os_seq}",
                    "endereco": f"Rua Confidencial {os_seq}",
                    "bairro": "Atalaia",
                    "cidade": "Aracaju",
                    "inicio_fim": "08:00 - 08:04",
                    "inicio_sla": "12/10/26 07:00",
                    "fim_sla": "15/10/26 18:00",
                    "duracao": "00:04",
                    "tempo_deslocamento": "00:02",
                    "tipo_atividade": "Suspensão",
                    "ordem_servico": str(os_seq),
                    "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                    "equipe": "SER109T",
                    "ciclo": "10/10/2026",
                    "Valor Item": 26.0,
                }
            )

    # 3. CARLOS CARRO: trabalha 5 dias (12/10 a 16/10) fazendo 1 OS/dia = 5 OS
    for data_str in ("12/10/2026", "13/10/2026", "14/10/2026", "15/10/2026", "16/10/2026"):
        os_seq += 1
        linhas_10.append(
            {
                "id": str(os_seq),
                "data": data_str,
                "status_atividade": "Concluído",
                "nome_morador": f"Morador Sigiloso {os_seq}",
                "endereco": f"Rua Confidencial {os_seq}",
                "bairro": "Jardins",
                "cidade": "Aracaju",
                "inicio_fim": "14:00 - 14:30",
                "inicio_sla": "12/10/26 07:00",
                "fim_sla": "18/10/26 18:00",
                "duracao": "00:30:30",  # 30.5 minutos
                "tempo_deslocamento": "00:12:00",  # 12.0 minutos
                "tipo_atividade": "Religação",
                "ordem_servico": str(os_seq),
                "descricao_servico": "513402 - RELIGAÇÃO CAVALETE",
                "equipe": "SER110T",
                "ciclo": "10/10/2026",
                "Valor Item": 50.0,
            }
        )

    # 4. Equipe sem cadastro TOA
    os_seq += 1
    linhas_10.append(
        {
            "id": str(os_seq),
            "data": "12/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Sigiloso Extra",
            "endereco": "Rua Extra",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "09:00 - 09:10",
            "inicio_sla": None,
            "fim_sla": None,
            "duracao": "00:10",
            "tempo_deslocamento": "00:05",
            "tipo_atividade": "Suspensão",
            "ordem_servico": str(os_seq),
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "equipe": "SER999T",
            "ciclo": "10/10/2026",
            "Valor Item": 26.0,
        }
    )

    # Segundo ciclo (10/09/2026) para testar histórico de ritmo individual por ciclo
    linhas_9 = [
        {
            "id": "9001",
            "data": "14/09/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Ciclo 9",
            "endereco": "Rua 9",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:06",
            "inicio_sla": "14/09/26 07:00",
            "fim_sla": "16/09/26 18:00",
            "duracao": "00:06",
            "tempo_deslocamento": "00:03",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "9001",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "equipe": "SER108T",
            "ciclo": "10/09/2026",
            "Valor Item": 26.0,
        },
        {
            "id": "9002",
            "data": "15/09/2026",
            "status_atividade": "Concluído",
            "nome_morador": "Morador Ciclo 9 B",
            "endereco": "Rua 9 B",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:06",
            "inicio_sla": "14/09/26 07:00",
            "fim_sla": "16/09/26 18:00",
            "duracao": "00:06",
            "tempo_deslocamento": "00:03",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "9002",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "equipe": "SER108T",
            "ciclo": "10/09/2026",
            "Valor Item": 26.0,
        },
    ]

    with pd.ExcelWriter(fechamento_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(linhas_9).to_excel(writer, sheet_name="9", index=False)
        pd.DataFrame(linhas_10).to_excel(writer, sheet_name="10", index=False)

    # Planilha de equipes ('Códigos TOA')
    df_eq = pd.DataFrame(
        [
            ["108", "JOÃO MOTO", "AGENTE COMERCIAL", "SERGIPE", "Aracaju", 500, "MOTO", "2026-01-01"],
            ["109", "MARIA PARCIAL", "AGENTE COMERCIAL", "SERGIPE", "Aracaju", 500, "MOTO", "2026-01-01"],
            ["110", "CARLOS CARRO", "ENCANADOR", "SERGIPE", "Aracaju", 60, "CARRO", "2026-01-01"],
        ],
        columns=["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", None, None],
    )
    with pd.ExcelWriter(equipes_xlsx, engine="openpyxl") as writer:
        df_eq.to_excel(writer, sheet_name="Códigos TOA", index=False)

    return fechamento_xlsx, equipes_xlsx


def test_migration_002_aplicada_na_criacao_e_em_banco_legado_com_lgpd(tmp_path) -> None:
    fech_xlsx, eq_xlsx = _criar_planilhas_fase2(tmp_path)
    banco = tmp_path / "fase2_novo.duckdb"

    reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=banco)

    con = duckdb.connect(str(banco), read_only=True)
    try:
        versoes = {r[0] for r in con.execute("SELECT versao FROM _schema_migrations").fetchall()}
        assert {"001_schema_inicial", "002_tempos_e_sla"}.issubset(versoes)

        cols_view = {str(r[0]) for r in con.execute(f"DESCRIBE {VIEW_ENRIQUECIDA}").fetchall()}
        assert {
            "duracao_minutos",
            "deslocamento_minutos",
            "inicio_sla_ts",
            "fim_sla_ts",
            "fim_execucao_ts",
            "dentro_do_sla",
            "precisao_sla",
            "dia_semana",
            "dia_semana_num",
        }.issubset(cols_view)
        for col_lgpd in COLUNAS_LGPD_PROIBIDAS:
            assert col_lgpd not in cols_view
    finally:
        con.close()

    # Segunda chamada deve ser no-op idempotente
    assert aplicar_migrations_banco(banco) == []

    # Testa migração incremental de um banco legado que tinha apenas a 001 aplicada
    banco_legado = tmp_path / "legado_001.duckdb"
    con_leg = duckdb.connect(str(banco_legado), read_only=False)
    try:
        con_leg.execute(MIGRATION_001_PATH.read_text(encoding="utf-8"))
        con_leg.execute(
            """
            INSERT INTO fechamento (
                id, data, status_atividade, ordem_servico, equipe, ciclo,
                inicio_fim, inicio_sla, fim_sla, duracao, tempo_deslocamento,
                _data_atividade, _ciclo_norm, _status_norm, _codigo_equipe_norm
            ) VALUES (
                '1', '12/10/2026', 'Concluído', '5001', 'SER108T', '10/10/2026',
                '09:00 - 09:08', '12/10/26 08:00', '13/10/26 08:00', '00:08', '00:03',
                DATE '2026-10-12', '10/10/2026', 'concluido', '108'
            )
            """
        )
    finally:
        con_leg.close()

    # CLI --migrar aplica a 002 sem perder o registro
    assert cli_importar_main(["--migrar", "--saida", str(banco_legado)]) == 0
    assert aplicar_migrations_banco(banco_legado) == []

    res_sql = consultar_sql_analitico_banco(
        banco_legado,
        """
        SELECT duracao_minutos, deslocamento_minutos, dentro_do_sla, precisao_sla,
               EXTRACT(YEAR FROM fim_sla_ts) AS ano_sla, dia_semana, dia_semana_num
        FROM vw_fechamento_enriquecido
        """,
    )
    assert res_sql["encontrado"] is True
    linha = res_sql["linhas"][0]
    assert linha["duracao_minutos"] == 8.0
    assert linha["deslocamento_minutos"] == 3.0
    assert linha["dentro_do_sla"] is True
    assert linha["precisao_sla"] == "timestamp"
    assert linha["ano_sla"] == 2026  # Nunca ano 0026!
    assert linha["dia_semana"] == "Segunda-feira"
    assert linha["dia_semana_num"] == 1


def test_parsing_tempos_sla_virada_meia_noite_e_consultar_tempos_e_sla(tmp_path) -> None:
    fech_xlsx, eq_xlsx = _criar_planilhas_fase2(tmp_path)
    banco = tmp_path / "fase2_sla.duckdb"
    reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=banco)

    # Valida caso a caso na view via SQL seguro
    res_casos = consultar_sql_analitico_banco(
        banco,
        """
        SELECT data_atividade, data_original, duracao, duracao_minutos, tempo_deslocamento, deslocamento_minutos,
               inicio_fim, CAST(fim_execucao_ts AS VARCHAR) AS fim_exec,
               CAST(fim_sla_ts AS VARCHAR) AS fim_sla_pad,
               dentro_do_sla, precisao_sla, dia_semana, dia_semana_num
        FROM vw_fechamento_enriquecido
        WHERE ciclo = '10/10/2026' AND codigo_equipe_norm = '108'
        GROUP BY ALL
        ORDER BY data_atividade
        """,
    )
    assert res_casos["encontrado"] is True
    por_data = {r["data_original"]: r for r in res_casos["linhas"]}

    # 12/10/2026 (Seg): DD/MM/YY -> 2026, dentro SLA por timestamp
    assert por_data["12/10/2026"]["duracao_minutos"] == 5.0
    assert por_data["12/10/2026"]["deslocamento_minutos"] == 4.0
    assert por_data["12/10/2026"]["fim_sla_pad"].startswith("2026-10-12")
    assert por_data["12/10/2026"]["dentro_do_sla"] is True
    assert por_data["12/10/2026"]["precisao_sla"] == "timestamp"
    assert por_data["12/10/2026"]["dia_semana"] == "Segunda-feira"

    # 13/10/2026 (Ter): DD/MM/YYYY HH:MM:SS -> fora SLA por timestamp
    assert por_data["13/10/2026"]["duracao_minutos"] == 15.0
    assert por_data["13/10/2026"]["dentro_do_sla"] is False
    assert por_data["13/10/2026"]["precisao_sla"] == "timestamp"

    # 14/10/2026 (Qua): sem inicio_fim -> dentro SLA por data
    assert por_data["14/10/2026"]["dentro_do_sla"] is True
    assert por_data["14/10/2026"]["precisao_sla"] == "data"

    # 15/10/2026 (Qui): sem inicio_fim -> fora SLA por data
    assert por_data["15/10/2026"]["dentro_do_sla"] is False
    assert por_data["15/10/2026"]["precisao_sla"] == "data"

    # 16/10/2026 (Sex): virada meia-noite (23:50 - 00:15 -> 17/10 00:15 <= 17/10 01:00 -> dentro!)
    assert por_data["16/10/2026"]["fim_exec"].startswith("2026-10-17 00:15")
    assert por_data["16/10/2026"]["dentro_do_sla"] is True
    assert por_data["16/10/2026"]["precisao_sla"] == "timestamp"

    # 17/10/2026 (Sáb): duracao='1' vira NULL e sem SLA fica NULL
    assert por_data["17/10/2026"]["duracao_minutos"] is None
    assert por_data["17/10/2026"]["deslocamento_minutos"] == 3.0
    assert por_data["17/10/2026"]["dentro_do_sla"] is None
    assert por_data["17/10/2026"]["dia_semana"] == "Sábado"
    assert por_data["17/10/2026"]["dia_semana_num"] == 6

    # Testa função determinística `consultar_tempos_e_sla_banco`
    sla_10 = consultar_tempos_e_sla_banco(banco, ciclo="outubro de 2026")
    assert sla_10["encontrado"] is True
    assert sla_10["ciclo"] == "10/10/2026"
    assert sla_10["total_registros"] == 28
    # Avaliados SLA: 10 do João (2 de cada dia 12..16) + 10 da Maria + 5 do Carlos = 25; sem SLA = 3 (2 do João sáb + 1 SER999T)
    assert sla_10["sla"]["total_avaliados_sla"] == 25
    assert sla_10["sla"]["sem_dados_sla"] == 3
    assert sla_10["sla"]["avaliados_por_timestamp"] == 21
    assert sla_10["sla"]["avaliados_por_data"] == 4
    # Dentro SLA: 6 do João (12, 14, 16) + 10 Maria + 5 Carlos = 21; Fora = 4 (13, 15 do João)
    assert sla_10["sla"]["dentro_do_sla"] == 21
    assert sla_10["sla"]["fora_do_sla"] == 4
    assert sla_10["sla"]["taxa_dentro_sla_pct"] == 84.0

    # Ordem dos dias da semana deve ser cronológica (Segunda=1 .. Sábado=6)
    dias_nomes = [d["dia_semana"] for d in sla_10["por_dia_semana"]]
    assert dias_nomes == [
        "Segunda-feira",
        "Terça-feira",
        "Quarta-feira",
        "Quinta-feira",
        "Sexta-feira",
        "Sábado",
    ]

    # Filtro por veículo Carro (duração 30.5 min, deslocamento 12.0 min, 100% SLA)
    sla_carro = consultar_tempos_e_sla_banco(banco, ciclo="10/10/2026", tipo_veiculo="Carro")
    assert sla_carro["tempos"]["duracao_media_minutos"] == 30.5
    assert sla_carro["tempos"]["deslocamento_medio_minutos"] == 12.0
    assert sla_carro["sla"]["taxa_dentro_sla_pct"] == 100.0


def test_sincronizacao_veiculo_manual_no_duckdb_reflete_em_metas_sql_e_exportacao(tmp_path) -> None:
    fech_xlsx, eq_xlsx = _criar_planilhas_fase2(tmp_path)
    banco = tmp_path / "fase2_sync.duckdb"
    reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=banco)

    # Inicialmente JOÃO MOTO (108) é Moto
    eq_antes = {e["codigo_equipe_norm"]: e["tipo_veiculo"] for e in listar_equipes_banco(banco)}
    assert eq_antes["108"] == "Moto"

    # Altera JOÃO MOTO (108) para Carro diretamente no DuckDB + tenta uma equipe sem cadastro
    res_upd = atualizar_veiculos_equipes_banco(
        [
            {"codigo_equipe_norm": "108", "colaborador": "JOÃO MOTO", "tipo_veiculo": "Carro"},
            {"codigo_equipe_norm": "", "colaborador": "SER999T", "tipo_veiculo": "Carro"},
        ],
        caminho_banco=banco,
    )
    assert res_upd["atualizadas_banco"] == 1
    assert res_upd["codigos_atualizados"] == ["108"]
    assert res_upd["nao_encontradas_banco"] == ["SER999T"]

    # 1. Tabela `equipes` atualizada
    eq_depois = {e["codigo_equipe_norm"]: e["tipo_veiculo"] for e in listar_equipes_banco(banco)}
    assert eq_depois["108"] == "Carro"

    # 2. `avaliar_metas_banco` SEM mapa_veiculos já aplica meta de Carro (10) e JOÃO bate (12 >= 10)
    metas = avaliar_metas_banco(
        banco,
        ciclo="10/10/2026",
        metas_config={"Moto": 24, "Carro": 10},
        mapa_veiculos={},
    )
    joao = next(i for i in metas["bateram_meta"] if i["equipe"] == "JOÃO MOTO")
    assert joao["tipo_veiculo"] == "Carro"
    assert joao["meta"] == 10
    assert joao["bateu_meta"] is True

    # 3. `consultar_sql_analitico_banco` enxerga Carro em `vw_fechamento_enriquecido`
    sql_res = consultar_sql_analitico_banco(
        banco,
        "SELECT DISTINCT tipo_veiculo FROM vw_fechamento_enriquecido WHERE codigo_equipe_norm = '108'",
    )
    assert sql_res["linhas"] == [{"tipo_veiculo": "Carro"}]

    # 4. Exportação consolidada reflete Carro e meta=10
    exp = exportar_consolidado_banco(
        banco,
        formato="csv",
        ciclos=["10/10/2026"],
        metas_config={"Moto": 24, "Carro": 10},
    )
    df_exp = pd.read_csv(BytesIO(exp["bytes"]), sep=";", decimal=",")
    linhas_joao = df_exp.loc[df_exp["colaborador"] == "JOÃO MOTO"]
    assert set(linhas_joao["tipo_veiculo"].unique().tolist()) == {"Carro"}
    assert set(linhas_joao["meta"].unique().tolist()) == {10}

    # 5. Sincronização de sobrescritas legadas de config.json limpa equipes cadastradas e preserva não cadastradas
    sync = sincronizar_mapa_veiculos_para_banco(
        {"MARIA PARCIAL": "Carro", "SER999T": "Carro"},
        caminho_banco=banco,
    )
    assert sync["atualizadas_banco"] == 1
    assert sync["mapa_restante"] == {"SER999T": "Carro"}
    assert {e["codigo_equipe_norm"]: e["tipo_veiculo"] for e in listar_equipes_banco(banco)}["109"] == "Carro"


def test_dias_trabalhados_media_diaria_e_diferenciacao_ciclo_parcial(tmp_path) -> None:
    fech_xlsx, eq_xlsx = _criar_planilhas_fase2(tmp_path)
    banco = tmp_path / "fase2_ritmo.duckdb"
    reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=banco)

    # Com meta Moto=24 e Carro=5 em ciclo de 6 dias de operação:
    # - JOÃO MOTO: 12 OS em 6 dias (2.0 OS/dia, projeção 12.0 < 24, ciclo regular -> baixa performance real)
    # - MARIA PARCIAL: 10 OS em 2 dias (5.0 OS/dia, projeção 30.0 >= 24, ciclo_parcial=True -> férias/afastamento/admissão!)
    # - CARLOS CARRO: 5 OS em 5 dias (1.0 OS/dia, bateu meta=5)
    metas = avaliar_metas_banco(
        banco,
        ciclo="10/10/2026",
        metas_config={"Moto": 24, "Carro": 5},
    )
    assert metas["dias_operacao_ciclo"] == 6
    assert metas["equipes_ciclo_parcial_abaixo_meta"] == 2  # MARIA PARCIAL (2 dias) e SER999T (1 dia)

    nao_bateram = {i["equipe"]: i for i in metas["nao_bateram_meta"]}
    assert nao_bateram["JOÃO MOTO"]["dias_trabalhados"] == 6
    assert nao_bateram["JOÃO MOTO"]["media_diaria_os"] == 2.0
    assert nao_bateram["JOÃO MOTO"]["projecao_ciclo_cheio"] == 12.0
    assert nao_bateram["JOÃO MOTO"]["ciclo_parcial"] is False
    assert nao_bateram["JOÃO MOTO"]["ritmo_compativel_meta"] is False

    assert nao_bateram["MARIA PARCIAL"]["dias_trabalhados"] == 2
    assert nao_bateram["MARIA PARCIAL"]["media_diaria_os"] == 5.0
    assert nao_bateram["MARIA PARCIAL"]["projecao_ciclo_cheio"] == 30.0
    assert nao_bateram["MARIA PARCIAL"]["ciclo_parcial"] is True
    assert nao_bateram["MARIA PARCIAL"]["ritmo_compativel_meta"] is True
    assert nao_bateram["MARIA PARCIAL"]["primeiro_dia_ativo"] == "2026-10-12"
    assert nao_bateram["MARIA PARCIAL"]["ultimo_dia_ativo"] == "2026-10-13"

    # Testa `consultar_ritmo_diario_equipes_banco` no ciclo
    ritmo = consultar_ritmo_diario_equipes_banco(
        banco,
        ciclo="10/10/2026",
        metas_config={"Moto": 24, "Carro": 5},
    )
    assert ritmo["encontrado"] is True
    assert ritmo["nao_bateram_mas_ritmo_ok_ciclo_parcial"] == 1  # MARIA PARCIAL
    # Ordenação padrão por media_diaria_os desc -> MARIA PARCIAL (5.0) em 1º!
    assert ritmo["itens"][0]["equipe"] == "MARIA PARCIAL"
    assert "férias/afastamento/admissão" in ritmo["itens"][0]["diagnostico_ritmo"]

    # Histórico individual de JOÃO MOTO ao longo dos ciclos (busca sem acento!)
    hist = consultar_ritmo_diario_equipes_banco(
        banco,
        equipe="joao",
        metas_config={"Moto": 24, "Carro": 5},
    )
    assert hist["encontrado"] is True
    assert [i["ciclo"] for i in hist["itens"]] == ["10/09/2026", "10/10/2026"]
    assert hist["itens"][0]["dias_trabalhados"] == 2
    assert hist["itens"][0]["media_diaria_os"] == 1.0
    assert hist["itens"][1]["dias_trabalhados"] == 6
    assert hist["itens"][1]["media_diaria_os"] == 2.0


def test_agente_aciona_ferramentas_fase2_sem_vazar_lgpd(tmp_path) -> None:
    fech_xlsx, eq_xlsx = _criar_planilhas_fase2(tmp_path)
    banco = tmp_path / "fase2_agente.duckdb"
    reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=banco)

    class _FakeInteractionsFase2:
        def __init__(self) -> None:
            self.chamadas: list[dict[str, Any]] = []

        def create(self, **kwargs: Any) -> Any:
            self.chamadas.append(kwargs)
            if len(self.chamadas) == 1:
                return SimpleNamespace(
                    id="int_f2_1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="call_sla",
                            name="consultar_tempos_e_sla",
                            arguments={"ciclo": "10/10/2026"},
                        ),
                        SimpleNamespace(
                            type="function_call",
                            id="call_ritmo",
                            name="consultar_ritmo_diario_equipes",
                            arguments={"ciclo": "10/10/2026", "ordenar_por": "media_diaria_os"},
                        ),
                    ],
                    output_text=None,
                )
            return SimpleNamespace(
                id="int_f2_2",
                steps=[],
                output_text="SLA de 84% em outubro/2026 e Maria liderou em média diária com 5 OS/dia.",
            )

    fake = _FakeInteractionsFase2()
    resp = perguntar_ao_agente(
        pergunta="Qual o SLA e o ritmo diário das equipes em outubro de 2026?",
        caminho_banco=banco,
        config=config_padrao(),
        client=SimpleNamespace(interactions=fake),
    )
    assert len(resp.ferramentas_usadas) == 2
    assert resp.ferramentas_usadas[0].nome == "consultar_tempos_e_sla"
    assert resp.ferramentas_usadas[0].resultado["sla"]["taxa_dentro_sla_pct"] == 84.0
    assert resp.ferramentas_usadas[1].nome == "consultar_ritmo_diario_equipes"
    assert resp.ferramentas_usadas[1].resultado["itens"][0]["equipe"] == "MARIA PARCIAL"

    payload_enviado = json.dumps(fake.chamadas[1]["input"], ensure_ascii=False)
    assert "Morador Sigiloso" not in payload_enviado
    assert "Rua Confidencial" not in payload_enviado
