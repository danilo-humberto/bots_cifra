"""Testes automatizados da Fase 6: Auditoria de Campo, Anomalias & Monitoramento Híbrido (LGPD-Safe)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from dominio.corte.auditoria import (
    ANOMALIA_COORD_REPETIDA,
    ANOMALIA_DESLOCAMENTO_SUSPEITO,
    ANOMALIA_RAJADA_TEMPORAL,
    ANOMALIA_SEM_GPS,
    ANOMALIA_SEQ_IMPRODUTIVAS,
    SEMAFORO_AMARELO,
    SEMAFORO_VERDE,
    SEMAFORO_VERMELHO,
    ParametrosAuditoria,
    analisar_monitoramento_tempo_real_registros,
    carregar_extracao_parcial_toa,
    consultar_monitoramento_ritmo_ciclo_banco,
    consultar_monitoramento_tempo_real_banco,
    detectar_anomalias_banco,
    gerar_csv_anomalias,
    obter_opcoes_filtros_auditoria_banco,
    paginar_apontamentos,
)
from dominio.corte.banco import reconstruir_banco_completo

# Sentinelas LGPD — JAMAIS podem aparecer em retornos ou exportações da Fase 6
_SENTINELAS_LGPD = (
    "MARIA_CONFIDENCIAL_LGPD",
    "RUA_SECRETA_MORADOR_999",
    "HIDRO_SIGILOSO_777",
    "REFERENCIA_CASA_AZUL_666",
    "PARECER_SENSIVEL_555",
)


def _linha_base(
    *,
    idx: int,
    ciclo: str,
    data: str,
    inicio_fim: str,
    duracao: str,
    ordem_servico: str,
    equipe: str,
    status: str = "Concluído",
    tipo_atividade: str = "Suspensão",
    descricao_servico: str = "CORTE NO RAMAL",
    matricula: str = "MAT-888001",
    coord_x: str = "-37.05000",
    coord_y: str = "-10.91670",
    bairro: str = "Centro",
    cidade: str = "Aracaju",
    origem: str = "Metropolitana",
    motivo: str = "",
) -> dict[str, Any]:
    return {
        "id": str(idx),
        "data": data,
        "status_atividade": status,
        "nome_morador": "MARIA_CONFIDENCIAL_LGPD",
        "endereco": "RUA_SECRETA_MORADOR_999",
        "bairro": bairro,
        "cidade": cidade,
        "inicio_fim": inicio_fim,
        "inicio_sla": f"{data} 07:00",
        "fim_sla": f"{data} 18:00",
        "duracao": duracao,
        "tempo_deslocamento": "00:05",
        "descricao_solicitacao": "Corte padrão",
        "tipo_atividade": tipo_atividade,
        "ordem_servico": ordem_servico,
        "descricao_servico": descricao_servico,
        "matricula_unidade_comercial": matricula,
        "hidrometro": "HIDRO_SIGILOSO_777",
        "motivo_nao_execucao": motivo,
        "motivo_nao_execucao (padronizado)": motivo,
        "referencia": "REFERENCIA_CASA_AZUL_666",
        "coordenada_x": coord_x,
        "coordenada_y": coord_y,
        "equipe": equipe,
        "origem": origem,
        "ciclo": ciclo,
        "Valor Item": 25.00 if status == "Concluído" else 13.37,
    }


@pytest.fixture()
def banco_auditoria(tmp_path: Path) -> Path:
    """Cria banco DuckDB sintético cobrindo todas as 5 anomalias, ciclos com/sem GPS e monitoramento."""
    linhas_ciclo_10: list[dict[str, Any]] = []
    seq = 1

    # 1) Equipe SER101T (JOAO MOTO):
    #    - 3 baixas na mesma coordenada exata no dia 10/10/2026 (2 decimais + 1 inteiro sem ponto) -> coord_repetida
    #    - 3 OS finalizadas no mesmo minuto (09:10) -> rajada_temporal
    #    - 1 OS com duração zerada (00:00) -> rajada_temporal
    for k, (cx, cy, hf) in enumerate(
        [
            ("-37.06111", "-10.91111", "09:05 - 09:10"),
            ("-37.06111", "-10.91111", "09:06 - 09:10"),
            ("-3706111", "-1091111", "09:07 - 09:10"),
        ],
        start=1,
    ):
        linhas_ciclo_10.append(
            _linha_base(
                idx=seq,
                ciclo="10/10/2026",
                data="10/10/2026",
                inicio_fim=hf,
                duracao="00:04",
                ordem_servico=f"OS_REP_{k}",
                equipe="SER101T",
                coord_x=cx,
                coord_y=cy,
                bairro="Farolândia",
            )
        )
        seq += 1

    # Duração zerada em coordenada distinta
    linhas_ciclo_10.append(
        _linha_base(
            idx=seq,
            ciclo="10/10/2026",
            data="10/10/2026",
            inicio_fim="10:00 - 10:00",
            duracao="00:00",
            ordem_servico="OS_DUR_ZERO",
            equipe="SER101T",
            coord_x="-37.07000",
            coord_y="-10.92000",
            bairro="Atalaia",
        )
    )
    seq += 1

    # 2) Equipe SER102T (CARLOS CARRO):
    #    - Deslocamento normal (Aracaju -> Aracaju ~1.1 km em 15 min = ~4.4 km/h -> NÃO suspeito)
    #    - Deslocamento impossível (Aracaju -10.9167,-37.0500 -> Itabaiana -10.6850,-37.4253 ~48 km em 5 min -> SUSPEITO!)
    #    - Teleporte em horário sobreposto (Itabaiana -> Lagarto ~42 km em 0 min -> SUSPEITO!)
    for os_num, hf, cx, cy, cid in [
        ("OS_DESL_1", "08:00 - 08:10", "-37.05000", "-10.91670", "Aracaju"),
        ("OS_DESL_2", "08:25 - 08:30", "-37.06000", "-10.91670", "Aracaju"),
        ("OS_DESL_3_SUSP", "08:35 - 08:40", "-37.42530", "-10.68500", "Itabaiana"),
        ("OS_DESL_4_TELEP", "08:40 - 08:45", "-37.65000", "-10.91700", "Lagarto"),
    ]:
        linhas_ciclo_10.append(
            _linha_base(
                idx=seq,
                ciclo="10/10/2026",
                data="10/10/2026",
                inicio_fim=hf,
                duracao="00:05",
                ordem_servico=os_num,
                equipe="SER102T",
                coord_x=cx,
                coord_y=cy,
                cidade=cid,
            )
        )
        seq += 1

    # 3) Equipe SER103T (PEDRO IMPRO):
    #    - 5 improdutivas consecutivas -> seq_improdutivas (todos os 5 registros)
    #    - 1 concluída quebrando sequência
    #    - 4 improdutivas consecutivas -> NÃO deve disparar seq_improdutivas (< 5)
    for k in range(1, 6):
        linhas_ciclo_10.append(
            _linha_base(
                idx=seq,
                ciclo="10/10/2026",
                data="11/10/2026",
                inicio_fim=f"08:{k * 10:02d} - 08:{k * 10 + 4:02d}",
                duracao="00:04",
                ordem_servico=f"OS_IMP5_{k}",
                equipe="SER103T",
                status="Não Concluído",
                coord_x=f"-37.05{k}00",
                coord_y=f"-10.91{k}00",
                motivo="Imóvel fechado",
            )
        )
        seq += 1

    linhas_ciclo_10.append(
        _linha_base(
            idx=seq,
            ciclo="10/10/2026",
            data="11/10/2026",
            inicio_fim="09:10 - 09:15",
            duracao="00:05",
            ordem_servico="OS_QUEBRA_SEQ",
            equipe="SER103T",
            status="Concluído",
            coord_x="-37.05900",
            coord_y="-10.91900",
        )
    )
    seq += 1

    for k in range(1, 5):
        linhas_ciclo_10.append(
            _linha_base(
                idx=seq,
                ciclo="10/10/2026",
                data="11/10/2026",
                inicio_fim=f"10:{k * 10:02d} - 10:{k * 10 + 4:02d}",
                duracao="00:04",
                ordem_servico=f"OS_IMP4_{k}",
                equipe="SER103T",
                status="Não Concluído",
                coord_x=f"-37.06{k}00",
                coord_y=f"-10.92{k}00",
                motivo="Cachorro bravo",
            )
        )
        seq += 1

    # 4) Equipe SER104T (LUCAS SEM_GPS):
    #    - 2 registros SEM GPS (1 vazio + 1 fora de Sergipe) dentro de um ciclo com >80% GPS!
    linhas_ciclo_10.append(
        _linha_base(
            idx=seq,
            ciclo="10/10/2026",
            data="12/10/2026",
            inicio_fim="13:00 - 13:05",
            duracao="00:05",
            ordem_servico="OS_SEM_GPS_VAZIO",
            equipe="SER104T",
            descricao_servico="",
            matricula="MAT-999002",
            coord_x="",
            coord_y="",
        )
    )
    seq += 1
    linhas_ciclo_10.append(
        _linha_base(
            idx=seq,
            ciclo="10/10/2026",
            data="12/10/2026",
            inicio_fim="13:20 - 13:25",
            duracao="00:05",
            ordem_servico="OS_SEM_GPS_FORA_SE",
            equipe="SER104T",
            coord_x="-48.71914",
            coord_y="-11.40987",
        )
    )
    seq += 1

    # 5) Ciclo 10/08/2026 SEM cobertura de GPS (0% GPS) -> NÃO deve apontar Sem GPS!
    linhas_ciclo_08: list[dict[str, Any]] = []
    for k in range(1, 5):
        linhas_ciclo_08.append(
            _linha_base(
                idx=seq,
                ciclo="10/08/2026",
                data="15/08/2026",
                inicio_fim="",
                duracao="",
                ordem_servico=f"OS_AGO_{k}",
                equipe="SER101T",
                coord_x="",
                coord_y="",
            )
        )
        seq += 1

    # Planilha de fechamento com 2 abas numéricas ('8' e '10')
    path_fech = tmp_path / "fechamento_fase6.xlsx"
    with pd.ExcelWriter(path_fech, engine="openpyxl") as writer:
        pd.DataFrame(linhas_ciclo_08).to_excel(writer, sheet_name="8", index=False)
        pd.DataFrame(linhas_ciclo_10).to_excel(writer, sheet_name="10", index=False)

    # Planilha de cadastro de equipes ('Códigos TOA')
    path_val = tmp_path / "valores_fase6.xlsx"
    df_toa = pd.DataFrame(
        [
            ["101", "JOAO MOTO", "Leiturista", "Sergipe", "Aracaju", 500, "MOTO", ""],
            ["102", "CARLOS CARRO", "Motorista", "Sergipe", "Aracaju", 60, "CARRO", ""],
            ["103", "PEDRO IMPRO", "Leiturista", "Sergipe", "Aracaju", 500, "MOTO", ""],
            ["104", "LUCAS SEM_GPS", "Leiturista", "Sergipe", "Aracaju", 500, "MOTO", ""],
        ],
        columns=["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", "Unnamed: 6", "Unnamed: 7"],
    )
    with pd.ExcelWriter(path_val, engine="openpyxl") as writer:
        df_toa.to_excel(writer, sheet_name="Códigos TOA", index=False)

    caminho_db = tmp_path / "teste_fase6.duckdb"
    reconstruir_banco_completo(
        path_fech,
        fonte_equipes=path_val,
        caminho_banco=caminho_db,
    )
    return caminho_db


# -----------------------------------------------------------------------------
# 1. Testes dos 5 Detectores de Anomalias via SQL no DuckDB
# -----------------------------------------------------------------------------
def test_detectar_todas_as_5_anomalias_em_ciclo_com_gps(banco_auditoria: Path) -> None:
    res = detectar_anomalias_banco(banco_auditoria, ciclo="10/10/2026")
    assert res["encontrado"] is True
    cont = res["resumo"]["contagem_por_tipo"]

    # Sem GPS: 2 registros da equipe LUCAS SEM_GPS (1 vazio + 1 fora de Sergipe)
    assert cont[ANOMALIA_SEM_GPS] == 2
    os_sem_gps = {a["ordem_servico"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_SEM_GPS}
    assert os_sem_gps == {"OS_SEM_GPS_VAZIO", "OS_SEM_GPS_FORA_SE"}

    # Coordenada Repetida: 3 registros da equipe JOAO MOTO na mesma coord (incluindo formato inteiro sem ponto)
    assert cont[ANOMALIA_COORD_REPETIDA] == 3
    os_coord = {a["ordem_servico"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_COORD_REPETIDA}
    assert os_coord == {"OS_REP_1", "OS_REP_2", "OS_REP_3"}

    # Rajada Temporal: 3 OS no mesmo minuto (09:10) + 1 OS com duração zerada (00:00) = 4
    assert cont[ANOMALIA_RAJADA_TEMPORAL] == 4
    os_rajada = {a["ordem_servico"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_RAJADA_TEMPORAL}
    assert os_rajada == {"OS_REP_1", "OS_REP_2", "OS_REP_3", "OS_DUR_ZERO"}

    # Deslocamento Suspeito: Aracaju->Itabaiana em 5 min + Itabaiana->Lagarto em 0 min = 2
    assert cont[ANOMALIA_DESLOCAMENTO_SUSPEITO] == 2
    os_desl = {
        a["ordem_servico"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_DESLOCAMENTO_SUSPEITO
    }
    assert os_desl == {"OS_DESL_3_SUSP", "OS_DESL_4_TELEP"}

    # Sequência de Improdutivas: apenas a sequência de 5 (não a de 4 após quebra!)
    assert cont[ANOMALIA_SEQ_IMPRODUTIVAS] == 5
    os_seq = {a["ordem_servico"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_SEQ_IMPRODUTIVAS}
    assert os_seq == {f"OS_IMP5_{k}" for k in range(1, 6)}


def test_sem_gps_ignorado_em_ciclo_sem_cobertura_mas_ativo_para_equipe_isolada(
    banco_auditoria: Path,
) -> None:
    # Ciclo 10/08/2026 tem 0% de GPS -> não gera falsos positivos de Sem GPS
    res_ago = detectar_anomalias_banco(banco_auditoria, ciclo="10/08/2026")
    assert res_ago["resumo"]["contagem_por_tipo"][ANOMALIA_SEM_GPS] == 0
    assert len(res_ago["resumo"]["ciclos_sem_cobertura_gps"]) == 1
    assert res_ago["resumo"]["ciclos_sem_cobertura_gps"][0]["ciclo"] == "10/08/2026"

    # Filtrar APENAS a equipe LUCAS SEM_GPS (que tem 0% GPS sozinha) dentro do ciclo 10/10/2026 (>80% GPS global)
    # ainda DEVE detectar os 2 registros Sem GPS dela!
    res_lucas = detectar_anomalias_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        equipes=["LUCAS SEM_GPS"],
    )
    assert res_lucas["resumo"]["contagem_por_tipo"][ANOMALIA_SEM_GPS] == 2


def test_rajada_temporal_respeita_flag_duracao_zero(banco_auditoria: Path) -> None:
    res = detectar_anomalias_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        parametros=ParametrosAuditoria(incluir_duracao_zero_rajada=False),
    )
    os_rajada = {a["ordem_servico"] for a in res["anomalias"] if a["tipo_anomalia"] == ANOMALIA_RAJADA_TEMPORAL}
    assert "OS_DUR_ZERO" not in os_rajada
    assert os_rajada == {"OS_REP_1", "OS_REP_2", "OS_REP_3"}


# -----------------------------------------------------------------------------
# 2. Filtros, Busca, Paginação, Links Google Maps e Blindagem LGPD
# -----------------------------------------------------------------------------
def test_filtros_busca_paginacao_maps_e_lgpd(banco_auditoria: Path) -> None:
    # Filtro por tipo + busca case/accent-insensitive por bairro/equipe/OS
    res_filtro = detectar_anomalias_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        tipos_anomalia=[ANOMALIA_COORD_REPETIDA],
        busca_texto="farolandia",
        pagina=1,
        tamanho_pagina=2,
    )
    assert res_filtro["resumo"]["total_filtrado"] == 3
    assert res_filtro["paginacao"]["total_paginas"] == 2
    assert len(res_filtro["itens_pagina"]) == 2
    for item in res_filtro["itens_pagina"]:
        assert item["google_maps_url"].startswith("https://www.google.com/maps?q=-10.911110,-37.061110")

    # Página 2 tem o 3º item
    pag2 = paginar_apontamentos(res_filtro["anomalias"], pagina=2, tamanho_pagina=2)
    assert len(pag2["itens"]) == 1
    assert pag2["inicio_item"] == 3 and pag2["fim_item"] == 3

    # Sem GPS não tem link do Google Maps e valida fallback de tipo_servico + busca por matrícula
    res_sem = detectar_anomalias_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        tipos_anomalia=[ANOMALIA_SEM_GPS],
    )
    assert all(item["google_maps_url"] == "" for item in res_sem["anomalias"])
    por_os_sem = {item["ordem_servico"]: item for item in res_sem["anomalias"]}
    assert por_os_sem["OS_SEM_GPS_VAZIO"]["matricula"] == "MAT-999002"
    assert por_os_sem["OS_SEM_GPS_VAZIO"]["tipo_servico"] == "Suspensão"
    assert por_os_sem["OS_SEM_GPS_FORA_SE"]["matricula"] == "MAT-888001"
    assert por_os_sem["OS_SEM_GPS_FORA_SE"]["tipo_servico"] == "CORTE NO RAMAL"

    res_busca_mat = detectar_anomalias_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        busca_texto="MAT-999002",
    )
    assert [item["ordem_servico"] for item in res_busca_mat["anomalias"]] == ["OS_SEM_GPS_VAZIO"]

    res_busca_srv = detectar_anomalias_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        tipos_anomalia=[ANOMALIA_SEM_GPS],
        busca_texto="corte no ramal",
    )
    assert [item["ordem_servico"] for item in res_busca_srv["anomalias"]] == ["OS_SEM_GPS_FORA_SE"]

    from dominio.corte.ui_auditoria import _filtrar_anomalias_local

    filtrada_mat_ui = _filtrar_anomalias_local(res_sem["anomalias"], [], "999002")
    assert [item["ordem_servico"] for item in filtrada_mat_ui] == ["OS_SEM_GPS_VAZIO"]
    filtrada_srv_ui = _filtrar_anomalias_local(res_sem["anomalias"], [], "corte no ramal")
    assert [item["ordem_servico"] for item in filtrada_srv_ui] == ["OS_SEM_GPS_FORA_SE"]

    # Blindagem LGPD: nenhuma sentinela pessoal pode vazar no payload nem no CSV exportado
    res_full = detectar_anomalias_banco(banco_auditoria, ciclo="10/10/2026")
    csv_texto = gerar_csv_anomalias(res_full["anomalias"]).decode("utf-8-sig")
    assert "Matrícula" in csv_texto
    assert "Tipo de Serviço" in csv_texto
    assert "MAT-999002" in csv_texto
    assert "CORTE NO RAMAL" in csv_texto
    payload_str = str(res_full)
    for sentinela in _SENTINELAS_LGPD:
        assert sentinela not in payload_str
        assert sentinela not in csv_texto


# -----------------------------------------------------------------------------
# 3. Monitoramento Híbrido — Modo Ritmo do Ciclo
# -----------------------------------------------------------------------------
def test_monitoramento_ritmo_ciclo_meio_do_ciclo_e_fechamento(tmp_path: Path) -> None:
    # Monta ciclo com 10 dias úteis decorridos e 3 equipes de Moto (meta 100 para facilitar leitura):
    # - EQUIPE VERDE: 6 OS/dia * 10 dias = 60 OS -> proj 20 dias = 120 OS (120%) -> VERDE
    # - EQUIPE AMARELA: 4.5 OS/dia * 10 dias = 45 OS -> proj 20 dias = 90 OS (90%) -> AMARELO
    # - EQUIPE VERMELHA: 2 OS/dia * 10 dias = 20 OS -> proj 20 dias = 40 OS (40%) -> VERMELHO
    linhas: list[dict[str, Any]] = []
    idx = 1
    for dia in range(1, 11):
        data_br = f"{dia:02d}/10/2026"
        for k in range(6):
            linhas.append(
                _linha_base(
                    idx=idx,
                    ciclo="10/10/2026",
                    data=data_br,
                    inicio_fim=f"{8 + k:02d}:00 - {8 + k:02d}:10",
                    duracao="00:10",
                    ordem_servico=f"V_{dia}_{k}",
                    equipe="SER201T",
                )
            )
            idx += 1
        qtd_am = 5 if dia <= 5 else 4  # 45 OS em 10 dias
        for k in range(qtd_am):
            linhas.append(
                _linha_base(
                    idx=idx,
                    ciclo="10/10/2026",
                    data=data_br,
                    inicio_fim=f"{8 + k:02d}:00 - {8 + k:02d}:10",
                    duracao="00:10",
                    ordem_servico=f"A_{dia}_{k}",
                    equipe="SER202T",
                )
            )
            idx += 1
        for k in range(2):
            linhas.append(
                _linha_base(
                    idx=idx,
                    ciclo="10/10/2026",
                    data=data_br,
                    inicio_fim=f"{8 + k:02d}:00 - {8 + k:02d}:10",
                    duracao="00:10",
                    ordem_servico=f"R_{dia}_{k}",
                    equipe="SER203T",
                )
            )
            idx += 1

    path_fech = tmp_path / "ritmo_fech.xlsx"
    with pd.ExcelWriter(path_fech, engine="openpyxl") as w:
        pd.DataFrame(linhas).to_excel(w, sheet_name="10", index=False)

    path_val = tmp_path / "ritmo_val.xlsx"
    df_toa = pd.DataFrame(
        [
            ["201", "EQUIPE VERDE", "Op", "SE", "Aracaju", 100, "MOTO", ""],
            ["202", "EQUIPE AMARELA", "Op", "SE", "Aracaju", 100, "MOTO", ""],
            ["203", "EQUIPE VERMELHA", "Op", "SE", "Aracaju", 100, "MOTO", ""],
        ],
        columns=["CÓDIGO", "COLABORADOR", "FUNÇÃO", "CONTRATO", "CIDADE", "META", "Unnamed: 6", "Unnamed: 7"],
    )
    with pd.ExcelWriter(path_val, engine="openpyxl") as w:
        df_toa.to_excel(w, sheet_name="Códigos TOA", index=False)

    db = tmp_path / "ritmo.duckdb"
    reconstruir_banco_completo(
        path_fech,
        fonte_equipes=path_val,
        caminho_banco=db,
    )

    res = consultar_monitoramento_ritmo_ciclo_banco(
        db,
        ciclo="10/10/2026",
        metas_config={"Moto": 100, "Carro": 60},
        dias_uteis_ciclo_esperados=20,
    )
    assert res["encontrado"] is True
    assert res["resumo"]["em_andamento"] is True
    assert res["resumo"]["dias_restantes"] == 10
    assert res["resumo"]["verde"] == 1
    assert res["resumo"]["amarelo"] == 1
    assert res["resumo"]["vermelho"] == 1

    por_eq = {e["equipe"]: e for e in res["equipes"]}
    assert por_eq["EQUIPE VERDE"]["semaforo"] == SEMAFORO_VERDE
    assert por_eq["EQUIPE VERDE"]["projecao_fechamento"] == pytest.approx(120.0)
    assert por_eq["EQUIPE AMARELA"]["semaforo"] == SEMAFORO_AMARELO
    assert por_eq["EQUIPE AMARELA"]["ritmo_necessario_os_dia"] == pytest.approx(5.5)
    assert por_eq["EQUIPE VERMELHA"]["semaforo"] == SEMAFORO_VERMELHO
    assert por_eq["EQUIPE VERMELHA"]["dia_rota_sugerido_iso"] == "2026-10-10"


# -----------------------------------------------------------------------------
# 4. Monitoramento Híbrido — Modo Tempo Real (Ociosidade TOA & Banco)
# -----------------------------------------------------------------------------
def test_monitoramento_tempo_real_semaforo_limiares() -> None:
    registros = [
        {
            "equipe": "EQ_ATIVA",
            "tipo_veiculo": "Moto",
            "data_iso": "2026-10-10",
            "inicio_fim": "13:45 - 13:50",  # 10 min antes das 14:00 -> VERDE
            "ordem_servico": "OS1",
            "status_atividade": "Concluído",
            "coordenada_x": "-37.05000",
            "coordenada_y": "-10.91670",
        },
        {
            "equipe": "EQ_ATENCAO",
            "tipo_veiculo": "Moto",
            "data_iso": "2026-10-10",
            "inicio_fim": "13:20 - 13:30",  # 30 min antes das 14:00 -> AMARELO
            "ordem_servico": "OS2",
            "status_atividade": "Concluído",
        },
        {
            "equipe": "EQ_LIMITE_60",
            "tipo_veiculo": "Carro",
            "data_iso": "2026-10-10",
            "inicio_fim": "12:50 - 13:00",  # exatos 60 min -> AMARELO (15m-1h)
            "ordem_servico": "OS3",
            "status_atividade": "Não Concluído",
        },
        {
            "equipe": "EQ_OCIOSA",
            "tipo_veiculo": "Moto",
            "data_iso": "2026-10-10",
            "inicio_fim": "12:30 - 12:45",  # 75 min antes das 14:00 -> VERMELHO (>1h)
            "ordem_servico": "OS4",
            "status_atividade": "Concluído",
        },
    ]
    esperadas = [
        {"equipe": "EQ_SEM_REGISTRO", "tipo_veiculo": "Moto", "regional": "Sul"},
    ]

    res = analisar_monitoramento_tempo_real_registros(
        registros,
        relogio_referencia="14:00",
        equipes_esperadas=esperadas,
    )
    assert res["relogio_referencia"] == "14:00"
    assert res["resumo"]["verde"] == 1
    assert res["resumo"]["amarelo"] == 2
    assert res["resumo"]["vermelho"] == 2
    assert res["resumo"]["equipes_sem_registro"] == 1

    por_eq = {e["equipe"]: e for e in res["equipes"]}
    assert por_eq["EQ_ATIVA"]["semaforo"] == SEMAFORO_VERDE
    assert por_eq["EQ_ATIVA"]["ociosidade_minutos"] == 10
    assert por_eq["EQ_ATIVA"]["google_maps_url"].startswith("https://www.google.com/maps?q=")
    assert por_eq["EQ_ATENCAO"]["semaforo"] == SEMAFORO_AMARELO
    assert por_eq["EQ_LIMITE_60"]["semaforo"] == SEMAFORO_AMARELO
    assert por_eq["EQ_OCIOSA"]["semaforo"] == SEMAFORO_VERMELHO
    assert por_eq["EQ_OCIOSA"]["ociosidade_minutos"] == 75
    assert por_eq["EQ_SEM_REGISTRO"]["semaforo"] == SEMAFORO_VERMELHO
    assert por_eq["EQ_SEM_REGISTRO"]["ociosidade_minutos"] is None


def test_carregar_extracao_parcial_toa_enriquece_equipes_e_bloqueia_lgpd(
    banco_auditoria: Path,
) -> None:
    df_toa_parcial = pd.DataFrame(
        [
            {
                "data": "15/10/2026",
                "inicio_fim": "10:40 - 10:50",
                "ordem_servico": "OS_PARCIAL_1",
                "status_atividade": "Concluído",
                "equipe": "SER101T",
                "bairro": "Jardins",
                "cidade": "Aracaju",
                "coordenada_x": "-37.05500",
                "coordenada_y": "-10.92500",
                "nome_morador": "MARIA_CONFIDENCIAL_LGPD",
                "endereco": "RUA_SECRETA_MORADOR_999",
                "matricula_unidade_comercial": "MATRICULA_PRIVADA_888",
                "hidrometro": "HIDRO_SIGILOSO_777",
            }
        ]
    )
    buf = io.BytesIO()
    df_toa_parcial.to_excel(buf, index=False)

    registros = carregar_extracao_parcial_toa(
        buf.getvalue(),
        nome_arquivo="parcial_toa.xlsx",
        fonte_banco=banco_auditoria,
    )
    assert len(registros) == 1
    assert registros[0]["equipe"] == "JOAO MOTO"
    assert registros[0]["tipo_veiculo"] == "Moto"
    assert registros[0]["data_iso"] == "2026-10-15"

    # Garante blindagem LGPD
    reg_str = str(registros)
    assert "MATRICULA_PRIVADA_888" not in reg_str
    for sentinela in _SENTINELAS_LGPD:
        assert sentinela not in reg_str

    # Também valida monitoramento em tempo real direto no banco
    res_banco = consultar_monitoramento_tempo_real_banco(
        banco_auditoria,
        ciclo="10/10/2026",
        data_unica="2026-10-10",
        relogio_referencia="10:05",
        incluir_equipes_sem_registro=True,
    )
    assert res_banco["resumo"]["total_equipes"] == 4
    por_eq = {e["equipe"]: e for e in res_banco["equipes"]}
    assert por_eq["JOAO MOTO"]["semaforo"] == SEMAFORO_VERDE  # 10:00 vs 10:05 = 5 min
    assert por_eq["CARLOS CARRO"]["semaforo"] == SEMAFORO_VERMELHO  # 08:45 vs 10:05 = 80 min
    assert por_eq["PEDRO IMPRO"]["semaforo"] == SEMAFORO_VERMELHO  # sem registro no dia 10/10


def test_opcoes_filtros_auditoria_e_imports_ui(banco_auditoria: Path) -> None:
    opcoes = obter_opcoes_filtros_auditoria_banco(banco_auditoria)
    assert opcoes["ciclo_sugerido"] == "10/10/2026"
    assert "JOAO MOTO" in opcoes["equipes"]
    assert "CARLOS CARRO" in opcoes["equipes"]

    # Smoke import dos módulos de interface da Fase 6
    import dominio.corte.ui_auditoria as auditoria_monitoramento  # noqa: F401
    import dominio.corte.ui_mapa as mapa_rota  # noqa: F401
