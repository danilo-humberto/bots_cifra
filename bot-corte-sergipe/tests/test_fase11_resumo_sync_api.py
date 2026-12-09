"""Testes automatizados da Fase 11 — Resumo Executivo, Sincronização Externa e API REST FastAPI + Web App."""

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
from fastapi.testclient import TestClient

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import banco  # noqa: E402
import banco_fte  # noqa: E402
from api_server import criar_app  # noqa: E402
from contratos import CONTRATO_CORTE, CONTRATO_FTE  # noqa: E402
from resumo_executivo import (  # noqa: E402
    gerar_resumo_executivo_markdown,
    gerar_resumo_executivo_pdf,
    montar_dados_resumo_executivo_corte,
    montar_dados_resumo_executivo_fte,
)
from sincronizacao import (  # noqa: E402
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
    assert "FTE & Recadastro" in md_f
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


def test_api_rest_fastapi_e_webapp_sem_rbac_ou_canais(tmp_path: Path) -> None:
    db_corte, db_fte = _criar_bancos_sinteticos(tmp_path)
    arq_sync = tmp_path / "api_sync.json"

    fake_client_factory = lambda: SimpleNamespace(
        interactions=SimpleNamespace(
            create=lambda **_: SimpleNamespace(id="api_int_1", steps=[], output_text="Resposta determinística via API.")
        )
    )

    app_api = criar_app(
        caminho_banco_corte=db_corte,
        caminho_banco_fte=db_fte,
        caminho_sync_config=arq_sync,
        client_factory=fake_client_factory,
    )
    client = TestClient(app_api)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Central Analítica Operacional" in r_root.text
    assert "login-modal" not in r_root.text
    assert "simulador-form" not in r_root.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200

    r_health = client.get("/api/v1/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"
    assert "auth_habilitado" not in r_health.json()

    # Rotas de autenticação, governança e canais não existem mais
    assert client.post("/api/v1/auth/login", json={"username": "a", "password": "b"}).status_code == 404
    assert client.get("/api/v1/governanca/usuarios").status_code == 404
    assert client.post("/api/v1/canais/simular", json={"texto": "/status"}).status_code == 404

    r_contratos = client.get("/api/v1/contratos")
    assert r_contratos.status_code == 200
    assert len(r_contratos.json()["contratos"]) == 2

    r_painel_c = client.get(f"/api/v1/{CONTRATO_CORTE}/painel")
    assert r_painel_c.status_code == 200
    assert r_painel_c.json()["kpis"]["faturamento_total"] == pytest.approx(65.0)
    _garantir_sem_lgpd(r_painel_c.json())

    r_painel_fte = client.get(f"/api/v1/{CONTRATO_FTE}/painel")
    assert r_painel_fte.status_code == 200
    assert r_painel_fte.json()["kpis"]["total"] == 3
    _garantir_sem_lgpd(r_painel_fte.json())

    r_aud = client.get(f"/api/v1/{CONTRATO_CORTE}/auditoria")
    assert r_aud.status_code == 200
    _garantir_sem_lgpd(r_aud.json())

    r_md = client.get(f"/api/v1/{CONTRATO_CORTE}/resumo-executivo?formato=markdown")
    assert r_md.status_code == 200
    assert "Resumo Executivo" in r_md.text
    _garantir_sem_lgpd(r_md.text)

    r_pdf = client.get(f"/api/v1/{CONTRATO_FTE}/resumo-executivo?formato=pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.content.startswith(b"%PDF")
    _garantir_sem_lgpd(r_pdf.content)

    r_chat = client.post(
        f"/api/v1/{CONTRATO_CORTE}/chat",
        json={"pergunta": "Resumo do ciclo"},
    )
    assert r_chat.status_code == 200
    assert "Resposta determinística via API" in r_chat.json()["texto"]

    r_sync = client.get("/api/v1/sync/fontes")
    assert r_sync.status_code == 200
    assert "fontes" in r_sync.json()
