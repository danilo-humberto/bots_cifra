"""Testes automatizados da Fase 11 — Resumo Executivo e Sincronização Externa."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import dominio.corte.banco as banco  # noqa: E402
import dominio.fte.banco as banco_fte  # noqa: E402
from core.contratos import CONTRATO_CORTE, CONTRATO_FTE  # noqa: E402
from core.resumo_executivo import (  # noqa: E402
    gerar_resumo_executivo_markdown,
    gerar_resumo_executivo_pdf,
    montar_dados_resumo_executivo_corte,
    montar_dados_resumo_executivo_fte,
)
from core.sincronizacao import (  # noqa: E402
    cadastrar_fonte_sync,
    executar_sincronizacao_fonte,
    listar_historico_sync,
    normalizar_url_google_sheets,
    validar_query_somente_leitura,
)

_SENTINELAS_LGPD = (
    "MORADOR_SECRETO_CORTE",
    "RUA_PRIVADA_CORTE_999",
    "123.456.789-00",
    "MORADOR_SECRETO_FTE",
    "RUA_PRIVADA_FTE_999",
    "79999998888",
    "LIGACAO_SIGILOSA_777",
)


def _extrair_texto_pdf(pdf_bytes: bytes) -> str:
    partes: list[str] = [pdf_bytes.decode("latin-1", errors="ignore")]
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, flags=re.DOTALL):
        try:
            partes.append(zlib.decompress(m.group(1)).decode("latin-1", errors="ignore"))
        except zlib.error:
            pass
    return "\n".join(partes)


def _garantir_sem_lgpd(conteudo: str | bytes | dict[str, Any]) -> None:
    texto = (
        _extrair_texto_pdf(conteudo)
        if isinstance(conteudo, bytes)
        else (json.dumps(conteudo, ensure_ascii=False) if isinstance(conteudo, dict) else str(conteudo))
    )
    for sent in _SENTINELAS_LGPD:
        assert sent not in texto, f"Sentinela LGPD vazou: {sent}"


def _criar_bancos_sinteticos(tmp_path: Path) -> tuple[Path, Path]:
    fech_xlsx = tmp_path / "fech_fase11.xlsx"
    eq_xlsx = tmp_path / "eq_fase11.xlsx"
    db_corte = tmp_path / "corte_fase11.duckdb"

    linhas_corte = [
        {
            "id": "1",
            "data": "09/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SECRETO_CORTE",
            "endereco": "RUA_PRIVADA_CORTE_999",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:15",
            "inicio_sla": "09/10/2026 07:00",
            "fim_sla": "09/10/2026 12:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-101",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "equipe": "SER101T",
            "origem": "Metropolitano",
            "Valor Item": 25.00,
            "ciclo": "09/10/2026",
            "coordenada_x": -10.91234,
            "coordenada_y": -37.06543,
        },
        {
            "id": "2",
            "data": "09/10/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "MORADOR_SECRETO_CORTE",
            "endereco": "RUA_PRIVADA_CORTE_999",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "09:00 - 09:05",
            "inicio_sla": "09/10/2026 07:00",
            "fim_sla": "09/10/2026 12:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-102",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": "PORTÃO FECHADO",
            "equipe": "SER201C",
            "origem": "Sul",
            "Valor Item": 5.00,
            "ciclo": "09/10/2026",
            "coordenada_x": -10.91334,
            "coordenada_y": -37.06643,
        },
        {
            "id": "3",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SECRETO_CORTE",
            "endereco": "RUA_PRIVADA_CORTE_999",
            "bairro": "Jardins",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:20",
            "inicio_sla": "10/10/2026 07:00",
            "fim_sla": "10/10/2026 12:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-201",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": None,
            "equipe": "SER101T",
            "origem": "Metropolitano",
            "Valor Item": 25.00,
            "ciclo": "10/10/2026",
            "coordenada_x": -10.92234,
            "coordenada_y": -37.07543,
        },
        {
            "id": "4",
            "data": "10/10/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SECRETO_CORTE",
            "endereco": "RUA_PRIVADA_CORTE_999",
            "bairro": "Atalaia",
            "cidade": "Aracaju",
            "inicio_fim": "10:00 - 10:15",
            "inicio_sla": "10/10/2026 07:00",
            "fim_sla": "10/10/2026 12:00",
            "tipo_atividade": "Religação",
            "ordem_servico": "OS-202",
            "descricao_servico": "513910 - RELIGAÇÃO NORMAL",
            "motivo_nao_execucao": None,
            "equipe": "SER101T",
            "origem": "Metropolitano",
            "Valor Item": 35.00,
            "ciclo": "10/10/2026",
            "coordenada_x": -10.93234,
            "coordenada_y": -37.08543,
        },
        {
            "id": "5",
            "data": "10/10/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "MORADOR_SECRETO_CORTE",
            "endereco": "RUA_PRIVADA_CORTE_999",
            "bairro": "Centro",
            "cidade": "Estância",
            "inicio_fim": "11:00 - 11:05",
            "inicio_sla": "10/10/2026 08:00",
            "fim_sla": "10/10/2026 10:00",
            "tipo_atividade": "Suspensão",
            "ordem_servico": "OS-203",
            "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
            "motivo_nao_execucao": "CLIENTE AUSENTE",
            "equipe": "SER201C",
            "origem": "Sul",
            "Valor Item": 5.00,
            "ciclo": "10/10/2026",
            "coordenada_x": -11.26111,
            "coordenada_y": -37.44111,
        },
    ]
    df_c = pd.DataFrame(linhas_corte)
    with pd.ExcelWriter(fech_xlsx, engine="openpyxl") as wr:
        df_c[df_c["ciclo"] == "09/10/2026"].to_excel(wr, sheet_name="09", index=False)
        df_c[df_c["ciclo"] == "10/10/2026"].to_excel(wr, sheet_name="10", index=False)

    df_eq = pd.DataFrame(
        [
            {
                "Código TOA": "SER101T",
                "Colaborador": "ANA MOTO",
                "Função": "AGENTE",
                "Contrato": "CORTE",
                "Cidade": "ARACAJU",
                "Veículo": "Moto",
            },
            {
                "Código TOA": "SER201C",
                "Colaborador": "BRUNO CARRO",
                "Função": "AGENTE",
                "Contrato": "CORTE",
                "Cidade": "ESTÂNCIA",
                "Veículo": "Carro",
            },
        ]
    )
    with pd.ExcelWriter(eq_xlsx, engine="openpyxl") as wr:
        df_eq.to_excel(wr, sheet_name="Códigos TOA", index=False)

    banco.reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=db_corte)

    db_fte = tmp_path / "fte_fase11.duckdb"
    banco_fte.inicializar_banco_fte(db_fte, popular_agentes_padrao=True)
    csv_fte = "\n".join(
        [
            "NRVISITA;AGENTE;SITUACAO;FASE;LIGACAO;LATITUDE;LONGITUDE;DATAHORAFIM;tipoApontamento;tipoApontamento_Sl_rec;municipio;bairro;sitImovel;moradorCpfCnpj_Sl_rec;nomeMorador_Sl_rec;telefoneCelular_Sl_rec;endereco",
            "V-001;JOSE MARCOS SANTANA JUNIOR;SE LIGA - RECADASTRO;1° Visita;LIGACAO_SIGILOSA_777;-10.912;-37.055;09/10/2026 09:00:10;;Ligação Nova;Aracaju;Centro;Habitado;123.456.789-00;MORADOR_SECRETO_FTE;79999998888;RUA_PRIVADA_FTE_999",
            "V-002;JOSE MARCOS SANTANA JUNIOR;CLIENTE AUSENTE;1° Visita;LIGACAO_SIGILOSA_777;-10.913;-37.056;10/10/2026 10:10:00;CLIENTE AUSENTE;;Aracaju;Centro;Fechado;123.456.789-00;MORADOR_SECRETO_FTE;79999998888;RUA_PRIVADA_FTE_999",
            "V-003;DANILO ANDRADE DE OLIVEIRA;SE LIGA - RECADASTRO;3° Visita;LIGACAO_SIGILOSA_777;-10.920;-37.060;10/10/2026 11:00:00;;Ativação;Estância;Centro;Habitado;123.456.789-00;MORADOR_SECRETO_FTE;79999998888;RUA_PRIVADA_FTE_999",
        ]
    ).encode("utf-8")
    banco_fte.carregar_arquivos_fte([("fte_sintetico.csv", csv_fte)], caminho_banco=db_fte)

    return db_corte, db_fte


def test_resumo_executivo_corte_e_fte_markdown_pdf_lgpd_safe(tmp_path: Path) -> None:
    db_corte, db_fte = _criar_bancos_sinteticos(tmp_path)

    dados_c = montar_dados_resumo_executivo_corte(
        db_corte,
        ciclo="10/10/2026",
        metas_config={"Moto": 2, "Carro": 5},
    )
    assert dados_c["encontrado"] is True
    assert dados_c["kpis"]["concluidas"] == 2
    assert dados_c["kpis"]["improdutivas"] == 1
    assert dados_c["faturamento"]["valor_total"] == pytest.approx(65.0)
    assert dados_c["comparativo"] is not None
    assert dados_c["comparativo"]["ciclo_base"] == "09/10/2026"

    md_c = gerar_resumo_executivo_markdown(dados_c)
    assert "Resumo Executivo de Fechamento" in md_c
    assert "R$ 65,00" in md_c
    assert "CLIENTE AUSENTE" in md_c

    pdf_c = gerar_resumo_executivo_pdf(dados_c)
    assert pdf_c.startswith(b"%PDF")
    txt_pdf_c = _extrair_texto_pdf(pdf_c)
    assert "R$ 65,00" in txt_pdf_c
    assert "Principais Ofensores" in txt_pdf_c

    _garantir_sem_lgpd(dados_c)
    _garantir_sem_lgpd(md_c)
    _garantir_sem_lgpd(pdf_c)

    dados_f = montar_dados_resumo_executivo_fte(db_fte, meta_por_agente=1)
    assert dados_f["encontrado"] is True
    assert dados_f["kpis"]["total_visitas"] == 3
    assert dados_f["kpis"]["vendas"] == 2
    assert len(dados_f["avisos_capacidades"]) >= 2

    md_f = gerar_resumo_executivo_markdown(dados_f)
    assert "Resumo Executivo de Fechamento — FTE" in md_f
    assert "FTE & Recadastro" not in md_f
    assert "Faturamento (R$)" in md_f

    pdf_f = gerar_resumo_executivo_pdf(dados_f)
    assert pdf_f.startswith(b"%PDF")

    _garantir_sem_lgpd(dados_f)
    _garantir_sem_lgpd(md_f)
    _garantir_sem_lgpd(pdf_f)


def test_sincronizacao_google_sheets_sqlite_pasta_e_idempotencia(tmp_path: Path) -> None:
    db_corte, db_fte = _criar_bancos_sinteticos(tmp_path)
    sync_cfg = tmp_path / "sync_cfg.json"

    assert (
        normalizar_url_google_sheets("https://docs.google.com/spreadsheets/d/ABC_123/edit#gid=456", "csv")
        == "https://docs.google.com/spreadsheets/d/ABC_123/export?format=csv&gid=456"
    )
    with pytest.raises(ValueError):
        normalizar_url_google_sheets("file:///etc/passwd")

    with pytest.raises(ValueError):
        validar_query_somente_leitura("DROP TABLE fechamento")
    with pytest.raises(ValueError):
        validar_query_somente_leitura("SELECT 1; DELETE FROM fechamento")
    assert validar_query_somente_leitura("SELECT * FROM tab;") == "SELECT * FROM tab"

    csv_sheets = "\n".join(
        [
            "NRVISITA;AGENTE;SITUACAO;FASE;DATAHORAFIM;tipoApontamento;municipio",
            "V-900;JOSE MARCOS SANTANA JUNIOR;SE LIGA - RECADASTRO;1° Visita;11/10/2026 09:00:00;;Aracaju",
        ]
    ).encode("utf-8")
    f_gs = cadastrar_fonte_sync(
        nome="Planilha FTE Online",
        tipo="google_sheets",
        contrato_id=CONTRATO_FTE,
        configuracao={"url": "https://docs.google.com/spreadsheets/d/XYZ999/edit", "formato": "csv"},
        caminho=sync_cfg,
    )
    res1 = executar_sincronizacao_fonte(
        f_gs["id"],
        caminho=sync_cfg,
        caminho_banco_fte=db_fte,
        http_get=lambda _url: csv_sheets,
    )
    assert res1["status"] == "sucesso"
    assert res1["detalhes"]["total_inseridos"] == 1

    res2 = executar_sincronizacao_fonte(
        f_gs["id"],
        caminho=sync_cfg,
        caminho_banco_fte=db_fte,
        http_get=lambda _url: csv_sheets,
    )
    assert res2["status"] == "sem_alteracoes"

    sqlite_corp = tmp_path / "corp.sqlite"
    con_sq = sqlite3.connect(sqlite_corp)
    con_sq.execute(
        "CREATE TABLE prod_ext (id TEXT, data TEXT, status_atividade TEXT, ordem_servico TEXT, descricao_servico TEXT, equipe TEXT, origem TEXT, ciclo TEXT)"
    )
    con_sq.execute(
        "INSERT INTO prod_ext VALUES ('99', '11/10/2026', 'Concluído', 'OS-999', '513902 - SUSPENSÃO CAVALETE', 'SER101T', 'Metropolitano', '11/10/2026')"
    )
    con_sq.commit()
    con_sq.close()

    f_db = cadastrar_fonte_sync(
        nome="ERP SQLite Corporativo",
        tipo="banco_corporativo",
        contrato_id=CONTRATO_CORTE,
        configuracao={
            "tipo_banco": "sqlite",
            "conexao": str(sqlite_corp),
            "query_sql": "SELECT * FROM prod_ext",
        },
        caminho=sync_cfg,
    )
    res_db = executar_sincronizacao_fonte(
        f_db["id"],
        caminho=sync_cfg,
        caminho_banco_corte=db_corte,
    )
    assert res_db["status"] == "sucesso"
    assert "11/10/2026" in res_db["detalhes"]["ciclos_carregados"]

    pasta_drop = tmp_path / "drop_fte"
    pasta_drop.mkdir()
    (pasta_drop / "lote_dia12.csv").write_text(
        "NRVISITA;AGENTE;SITUACAO;FASE;DATAHORAFIM;tipoApontamento;municipio\n"
        "V-901;DANILO ANDRADE DE OLIVEIRA;SE LIGA - RECADASTRO;1° Visita;12/10/2026 08:30:00;;Estância\n",
        encoding="utf-8",
    )
    f_pasta = cadastrar_fonte_sync(
        nome="Pasta Rede FTE",
        tipo="pasta_monitorada",
        contrato_id=CONTRATO_FTE,
        configuracao={"pasta": str(pasta_drop), "padrao": "*.csv"},
        caminho=sync_cfg,
    )
    res_pasta = executar_sincronizacao_fonte(f_pasta["id"], caminho=sync_cfg, caminho_banco_fte=db_fte)
    assert res_pasta["status"] == "sucesso"
    assert len(listar_historico_sync(limite=10, caminho=sync_cfg)) >= 4


def test_resumo_executivo_top10_piores_carro_moto_dias_e_projecao_ciclo_em_andamento(
    tmp_path: Path,
) -> None:
    """Valida Top 10 piores equipes (Carro e Moto), dias trabalhados, R$/dia e projeção em ciclo em andamento."""
    from datetime import date, timedelta

    fech_xlsx = tmp_path / "fech_projecao.xlsx"
    eq_xlsx = tmp_path / "eq_projecao.xlsx"
    db_corte = tmp_path / "corte_projecao.duckdb"

    def _gerar_dias_uteis(inicio: date, qtd: int) -> list[date]:
        dias: list[date] = []
        d = inicio
        while len(dias) < qtd:
            if d.weekday() < 5:
                dias.append(d)
            d += timedelta(days=1)
        return dias

    # 12 equipes Carro + 12 equipes Moto (7ª coluna = Veículo, conforme aba Códigos TOA)
    equipes_cfg: list[dict[str, str]] = []
    for i in range(1, 13):
        equipes_cfg.append(
            {
                "Código": f"SER2{i:02d}C",
                "Colaborador": f"EQUIPE CARRO {i:02d}",
                "Função": "AGENTE",
                "Contrato": "CORTE",
                "Cidade": "ARACAJU",
                "META": "",
                "Veículo": "Carro",
            }
        )
        equipes_cfg.append(
            {
                "Código": f"SER1{i:02d}T",
                "Colaborador": f"EQUIPE MOTO {i:02d}",
                "Função": "AGENTE",
                "Contrato": "CORTE",
                "Cidade": "ARACAJU",
                "META": "",
                "Veículo": "Moto",
            }
        )

    linhas: list[dict[str, Any]] = []
    seq = 1

    # 2 ciclos anteriores fechados com exatamente 22 dias úteis cada
    for ciclo_nome, data_ini in [("10/08/2026", date(2026, 8, 10)), ("10/09/2026", date(2026, 9, 10))]:
        for d in _gerar_dias_uteis(data_ini, 22):
            linhas.append(
                {
                    "id": str(seq),
                    "data": d.strftime("%d/%m/%Y"),
                    "status_atividade": "Concluído",
                    "nome_morador": "MORADOR_SECRETO_CORTE",
                    "endereco": "RUA_PRIVADA_CORTE_999",
                    "bairro": "Centro",
                    "cidade": "Aracaju",
                    "tipo_atividade": "Suspensão",
                    "ordem_servico": f"OS-ANT-{seq}",
                    "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                    "equipe": "SER201C",
                    "origem": "Metropolitano",
                    "Valor Item": 100.00,
                    "ciclo": ciclo_nome,
                }
            )
            seq += 1

    # Ciclo atual em andamento: 10 dias úteis trabalhados
    dias_atual = _gerar_dias_uteis(date(2026, 10, 10), 10)
    for i in range(1, 13):
        # Equipe i faz i OS no ciclo (CAR01/MOT01 são as piores, CAR12/MOT12 as melhores)
        for k in range(i):
            d = dias_atual[k % len(dias_atual)]
            linhas.append(
                {
                    "id": str(seq),
                    "data": d.strftime("%d/%m/%Y"),
                    "status_atividade": "Concluído",
                    "nome_morador": "MORADOR_SECRETO_CORTE",
                    "endereco": "RUA_PRIVADA_CORTE_999",
                    "bairro": "Centro",
                    "cidade": "Aracaju",
                    "tipo_atividade": "Suspensão",
                    "ordem_servico": f"OS-CAR-{i}-{k}",
                    "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                    "equipe": f"SER2{i:02d}C",
                    "origem": "Metropolitano",
                    "Valor Item": 50.00,
                    "ciclo": "10/10/2026",
                }
            )
            seq += 1
            linhas.append(
                {
                    "id": str(seq),
                    "data": d.strftime("%d/%m/%Y"),
                    "status_atividade": "Concluído",
                    "nome_morador": "MORADOR_SECRETO_CORTE",
                    "endereco": "RUA_PRIVADA_CORTE_999",
                    "bairro": "Centro",
                    "cidade": "Aracaju",
                    "tipo_atividade": "Suspensão",
                    "ordem_servico": f"OS-MOT-{i}-{k}",
                    "descricao_servico": "513902 - SUSPENSÃO CAVALETE",
                    "equipe": f"SER1{i:02d}T",
                    "origem": "Metropolitano",
                    "Valor Item": 20.00,
                    "ciclo": "10/10/2026",
                }
            )
            seq += 1

    df_all = pd.DataFrame(linhas)
    with pd.ExcelWriter(fech_xlsx, engine="openpyxl") as wr:
        for aba, cic in [("08", "10/08/2026"), ("09", "10/09/2026"), ("10", "10/10/2026")]:
            df_all[df_all["ciclo"] == cic].to_excel(wr, sheet_name=aba, index=False)

    with pd.ExcelWriter(eq_xlsx, engine="openpyxl") as wr:
        pd.DataFrame(equipes_cfg).to_excel(wr, sheet_name="Códigos TOA", index=False)

    banco.reconstruir_banco_completo(fech_xlsx, fonte_equipes=eq_xlsx, caminho_banco=db_corte)

    # 1) Ciclo em andamento (10/10/2026): 10 dias trabalhados sobre base padrão de 24 dias úteis
    dados = montar_dados_resumo_executivo_corte(
        db_corte,
        ciclo="10/10/2026",
        metas_config={"Moto": 500, "Carro": 60},
    )
    assert dados["encontrado"] is True
    proj = dados["projecao"]
    assert proj["ciclo_em_andamento"] is True
    assert proj["dias_trabalhados_ciclo"] == 10
    assert proj["dias_uteis_referencia"] == 24
    assert proj["dias_restantes"] == 14
    assert proj["progresso_ciclo_pct"] == pytest.approx(41.7)

    # Total faturamento ciclo atual = sum(1..12)*(50+20) = 78 * 70 = R$ 5.460,00 -> R$ 546,00/dia -> 24d = R$ 13.104,00
    assert dados["kpis"]["faturamento_total"] == pytest.approx(5460.0)
    assert dados["kpis"]["faturamento_por_dia"] == pytest.approx(546.0)
    assert proj["projecao_faturamento"] == pytest.approx(13104.0)
    # Total OS concluídas = 78*2 = 156 -> 15.6/dia -> 24d = 374 OS
    assert proj["projecao_os_concluidas"] == 374

    # Top 10 piores divididos em Carro e Moto
    piores_carro = dados["ofensores"]["top_piores_carro"]
    piores_moto = dados["ofensores"]["top_piores_moto"]
    assert len(piores_carro) == 10
    assert len(piores_moto) == 10
    assert all(e["tipo_veiculo"] == "Carro" for e in piores_carro)
    assert all(e["tipo_veiculo"] == "Moto" for e in piores_moto)
    assert piores_carro[0]["equipe"] == "EQUIPE CARRO 01"
    assert piores_carro[0]["dias_trabalhados"] == 1
    assert piores_carro[0]["faturamento_por_dia"] == pytest.approx(50.0)
    assert piores_carro[-1]["equipe"] == "EQUIPE CARRO 10"
    assert piores_moto[0]["equipe"] == "EQUIPE MOTO 01"
    assert piores_moto[0]["faturamento_por_dia"] == pytest.approx(20.0)
    assert piores_moto[-1]["equipe"] == "EQUIPE MOTO 10"

    # Markdown e PDF com todas as seções novas e 100% LGPD-safe
    md_txt = gerar_resumo_executivo_markdown(dados)
    assert "Projeção de Fechamento (Ciclo em Andamento)" in md_txt
    assert "10 de 24 dias úteis" in md_txt
    assert "R$ 546,00" in md_txt
    assert "R$ 13.104,00" in md_txt
    assert "p,p," not in md_txt
    assert "Top 10 Piores Equipes — Carro" in md_txt
    assert "Top 10 Piores Equipes — Moto" in md_txt
    assert "EQUIPE CARRO 01" in md_txt
    assert "EQUIPE MOTO 01" in md_txt
    _garantir_sem_lgpd(md_txt)

    pdf_bytes = gerar_resumo_executivo_pdf(dados)
    assert pdf_bytes.startswith(b"%PDF")
    txt_pdf = _extrair_texto_pdf(pdf_bytes)
    assert "PROJECAO DE FECHAMENTO" in txt_pdf
    assert "Ticket Medio / OS: R$ 35,00" in txt_pdf
    assert "p,p," not in txt_pdf
    assert "Auditoria de Campo:" not in txt_pdf
    assert "Pendencias de Cadastro:" not in txt_pdf
    assert "Top 10 Piores Equipes - Carro" in txt_pdf
    assert "Top 10 Piores Equipes - Moto" in txt_pdf
    assert "EQUIPE CARRO 01" in txt_pdf
    assert "EQUIPE MOTO 01" in txt_pdf
    _garantir_sem_lgpd(pdf_bytes)

    # 2) Ciclo anterior fechado (10/09/2026) NÃO deve gerar projeção
    dados_fechado = montar_dados_resumo_executivo_corte(
        db_corte,
        ciclo="10/09/2026",
        metas_config={"Moto": 500, "Carro": 60},
    )
    assert dados_fechado["projecao"]["ciclo_em_andamento"] is False
    md_fechado = gerar_resumo_executivo_markdown(dados_fechado)
    assert "Projeção de Fechamento (Ciclo em Andamento)" not in md_fechado
    pdf_fechado = gerar_resumo_executivo_pdf(dados_fechado)
    txt_pdf_fechado = _extrair_texto_pdf(pdf_fechado)
    assert "PROJECAO DE FECHAMENTO" not in txt_pdf_fechado
    assert "Ciclo Finalizado" in txt_pdf_fechado
