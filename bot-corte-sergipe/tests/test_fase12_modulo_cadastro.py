"""Testes automatizados da Fase 12 — Módulo Cadastro & Vistoria (CONTRATO_CADASTRO)."""

from __future__ import annotations

import json
import re
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import dominio.cadastro.banco as banco_cadastro  # noqa: E402
import dominio.corte.banco as banco_corte  # noqa: E402
from core.agente import (  # noqa: E402
    montar_atalhos_executivos_cadastro,
    obter_configuracao_agente_contrato,
    perguntar_ao_agente,
)
from core.config import (  # noqa: E402
    META_CARRO_CADASTRO_PADRAO,
    META_MOTO_CADASTRO_PADRAO,
    carregar_config_cadastro,
    config_cadastro_padrao,
    salvar_config_cadastro,
)
from core.contratos import (  # noqa: E402
    CONTRATO_CADASTRO,
    CONTRATOS_VALIDOS,
    listar_contratos,
    mensagem_capacidade_ausente,
    obter_contrato,
    verificar_capacidade,
)
from core.geo import (  # noqa: E402
    CATEGORIA_CAD_COMERCIAL,
    CATEGORIA_CAD_FORA_SLA,
    CATEGORIA_CAD_IMPRODUTIVA,
    CATEGORIA_CAD_OUTROS,
    CATEGORIA_CAD_VERIFICACAO,
    CATEGORIA_CAD_VIABILIDADE,
    CATEGORIA_CAD_VISTORIA,
    ORDEM_CATEGORIAS_CADASTRO,
    classificar_marcador_cadastro,
    gerar_pdf_a4_paisagem_laco,
)
from core.resumo_executivo import (  # noqa: E402
    gerar_resumo_executivo_markdown,
    gerar_resumo_executivo_pdf,
    montar_dados_resumo_executivo_cadastro,
)
from core.sincronizacao import cadastrar_fonte_sync, executar_sincronizacao_fonte  # noqa: E402
from dominio.corte.auditoria import consultar_monitoramento_ritmo_ciclo_banco  # noqa: E402
from dominio.corte.graficos import construir_grafico_altair, gerar_especificacao_grafico  # noqa: E402
from dominio.corte.relatorios import gerar_pdf_a4_paisagem, gerar_resumo_whatsapp  # noqa: E402

_SENTINELAS_LGPD = (
    "MORADOR_SIGILOSO_CAD",
    "RUA_PRIVADA_CAD_888",
    "999.888.777-66",
    "HIDRO_SIGILOSO_123",
    "MATRICULA_PRIVADA_456",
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
        assert sent not in texto, f"Dado pessoal LGPD vazou: {sent}"


def _criar_planilha_cadastro_41_colunas(
    destino: Path,
    *,
    abas_extras_pivo: bool = True,
) -> Path:
    """Cria planilha sintética 41 colunas (sem Valor Item) com opcional de abas de tabela dinâmica."""
    linhas = [
        # 1. Moto 1048: 1 Viabilidade concluída (28.61) + 1 Lig. Esgoto 934001 (49.30) + 1 Improdutiva remunerada (11.82)
        {
            "id": "1",
            "data": "10/11/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:20",
            "inicio_sla": "10/11/2026 07:00",
            "fim_sla": "10/11/2026 12:00",
            "duracao": "00:20:00",
            "tempo_deslocamento": "00:10:00",
            "tipo_atividade": "Viabilidade",
            "ordem_servico": "OS-CAD-1",
            "descricao_servico": "510601 - VIABILIDADE TÉCNICA DE LIGAÇÃO DE ÁGUA",
            "matricula_unidade_comercial": "MATRICULA_PRIVADA_456",
            "hidrometro": "HIDRO_SIGILOSO_123",
            "motivo_nao_execucao": None,
            "referencia": "999.888.777-66",
            "coordenada_x": "-3705500",
            "coordenada_y": "-1091500",
            "equipe": "1048",
            "origem": "Metropolitano",
            "ciclo": "10/11/2026",
        },
        {
            "id": "2",
            "data": "11/11/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Jardins",
            "cidade": "Aracaju",
            "inicio_fim": "09:00 - 09:25",
            "inicio_sla": "11/11/2026 07:00",
            "fim_sla": "11/11/2026 08:30",  # Fora do SLA
            "duracao": "00:25:00",
            "tempo_deslocamento": "00:12:00",
            "tipo_atividade": "Viabilidade",
            "ordem_servico": "OS-CAD-2",
            "descricao_servico": "934001 - LIG ESGOTO - INTERLIGADO NA DRENAGEM",
            "matricula_unidade_comercial": "MATRICULA_PRIVADA_456",
            "hidrometro": "HIDRO_SIGILOSO_123",
            "motivo_nao_execucao": None,
            "referencia": "999.888.777-66",
            "coordenada_x": "-3706000",
            "coordenada_y": "-1092000",
            "equipe": "1048",
            "origem": "Metropolitano",
            "ciclo": "10/11/2026",
        },
        {
            "id": "3",
            "data": "11/11/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "10:00 - 10:10",
            "inicio_sla": "11/11/2026 07:00",
            "fim_sla": "11/11/2026 12:00",
            "duracao": "00:10:00",
            "tempo_deslocamento": "00:08:00",
            "tipo_atividade": "Vistoria",
            "ordem_servico": "OS-CAD-3",
            "descricao_servico": "931735 - VISTORIA DE LIGAÇÃO - SEM ACESSO AO HIDRÔMETRO",
            "matricula_unidade_comercial": "MATRICULA_PRIVADA_456",
            "hidrometro": "HIDRO_SIGILOSO_123",
            "motivo_nao_execucao": "Portão fechado",
            "referencia": "999.888.777-66",
            "coordenada_x": "-3707000",
            "coordenada_y": "-1093000",
            "equipe": "1048",
            "origem": "Metropolitano",
            "ciclo": "10/11/2026",
        },
        # 2. Motivo excluído do pagamento de improdutiva ('Inexistência de Rede - Postergar' => R$ 0,00)
        {
            "id": "4",
            "data": "12/11/2026",
            "status_atividade": "Não Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Farolândia",
            "cidade": "Aracaju",
            "inicio_fim": "11:00 - 11:10",
            "inicio_sla": "12/11/2026 07:00",
            "fim_sla": "12/11/2026 12:00",
            "duracao": "00:10:00",
            "tempo_deslocamento": "00:05:00",
            "tipo_atividade": "Viabilidade",
            "ordem_servico": "OS-CAD-4",
            "descricao_servico": "510601 - VIABILIDADE TÉCNICA DE LIGAÇÃO DE ÁGUA",
            "matricula_unidade_comercial": "MATRICULA_PRIVADA_456",
            "hidrometro": "HIDRO_SIGILOSO_123",
            "motivo_nao_execucao": "Inexistência de Rede - Postergar",
            "referencia": "999.888.777-66",
            "coordenada_x": "-3708000",
            "coordenada_y": "-1094000",
            "equipe": "1048",
            "origem": "Metropolitano",
            "ciclo": "10/11/2026",
        },
        # 3. Carro 112: Serviços Comerciais concluído (28.61) + Verificação concluída (28.61)
        {
            "id": "5",
            "data": "12/11/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Centro",
            "cidade": "Norte City",
            "inicio_fim": "08:30 - 09:00",
            "inicio_sla": "12/11/2026 07:00",
            "fim_sla": "12/11/2026 15:00",
            "duracao": "00:30:00",
            "tempo_deslocamento": "00:15:00",
            "tipo_atividade": "Serviços Comerciais",
            "ordem_servico": "OS-CAD-5",
            "descricao_servico": "410502 - VERIFICAÇÃO DE CATEGORIA/ECONOMIA",
            "matricula_unidade_comercial": "MATRICULA_PRIVADA_456",
            "hidrometro": "HIDRO_SIGILOSO_123",
            "motivo_nao_execucao": None,
            "referencia": "999.888.777-66",
            "coordenada_x": "-3710000",
            "coordenada_y": "-1085000",
            "equipe": "112",
            "origem": "Norte",
            "ciclo": "10/11/2026",
        },
        {
            "id": "6",
            "data": "12/11/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Centro",
            "cidade": "Norte City",
            "inicio_fim": "09:30 - 10:00",
            "inicio_sla": "12/11/2026 07:00",
            "fim_sla": "12/11/2026 15:00",
            "duracao": "00:30:00",
            "tempo_deslocamento": "00:10:00",
            "tipo_atividade": "Verificação",
            "ordem_servico": "OS-CAD-6",
            "descricao_servico": "410503 - VERIFICAÇÃO DE DADOS DA LIGAÇÃO",
            "matricula_unidade_comercial": "MATRICULA_PRIVADA_456",
            "hidrometro": "HIDRO_SIGILOSO_123",
            "motivo_nao_execucao": None,
            "referencia": "999.888.777-66",
            "coordenada_x": "-3711000",
            "coordenada_y": "-1086000",
            "equipe": "112",
            "origem": "Norte",
            "ciclo": "10/11/2026",
        },
        # 4. Linha administrativa sem OS e sem descricao_servico (R$ 0,00)
        {
            "id": "7",
            "data": "12/11/2026",
            "status_atividade": "Concluído",
            "nome_morador": None,
            "endereco": None,
            "bairro": None,
            "cidade": None,
            "inicio_fim": "12:00 - 13:00",
            "inicio_sla": None,
            "fim_sla": None,
            "duracao": "01:00:00",
            "tempo_deslocamento": None,
            "tipo_atividade": "Intervalo para almoço",
            "ordem_servico": None,
            "descricao_servico": None,
            "matricula_unidade_comercial": None,
            "hidrometro": None,
            "motivo_nao_execucao": None,
            "referencia": None,
            "coordenada_x": None,
            "coordenada_y": None,
            "equipe": "112",
            "origem": "Norte",
            "ciclo": "10/11/2026",
        },
    ]
    df_base = pd.DataFrame(linhas)
    with pd.ExcelWriter(destino, engine="openpyxl") as writer:
        if abas_extras_pivo:
            pd.DataFrame({"Resumo": ["Pivot Cadastro"]}).to_excel(writer, sheet_name="Cadastro", index=False)
            pd.DataFrame({"Visitas": ["Pivot Visitas"]}).to_excel(writer, sheet_name="Visitas", index=False)
        df_base.to_excel(writer, sheet_name="Base", index=False)
    return destino


def _criar_planilha_cadastro_46_colunas_futura(destino: Path) -> Path:
    """Simula planilha futura com coluna Valor Item explícita e novo serviço inédito."""
    linhas = [
        {
            "id": "10",
            "data": "10/12/2026",
            "status_atividade": "Concluído",
            "nome_morador": "MORADOR_SIGILOSO_CAD",
            "endereco": "RUA_PRIVADA_CAD_888",
            "bairro": "Centro",
            "cidade": "Aracaju",
            "inicio_fim": "08:00 - 08:30",
            "inicio_sla": "10/12/2026 07:00",
            "fim_sla": "10/12/2026 12:00",
            "tipo_atividade": "Vistoria",
            "ordem_servico": "OS-FUT-1",
            "descricao_servico": "999999 - NOVO SERVICO CADASTRO",
            "equipe": "1048",
            "origem": "Metropolitano",
            "ciclo": "10/12/2026",
            "CAPEX": "CAPEX",
            "OPEX": None,
            "ASD": None,
            "Valor Item": 125.50,
        },
    ]
    with pd.ExcelWriter(destino, engine="openpyxl") as writer:
        pd.DataFrame(linhas).to_excel(writer, sheet_name="12", index=False)
    return destino


def test_registro_contrato_e_config_cadastro_isolada(tmp_path: Path) -> None:
    assert CONTRATO_CADASTRO in CONTRATOS_VALIDOS
    perfis = listar_contratos()
    assert [p.id for p in perfis] == list(CONTRATOS_VALIDOS)

    perfil = obter_contrato(CONTRATO_CADASTRO)
    assert perfil.caminho_banco.name == "producao_cadastro.duckdb"
    assert perfil.caminho_config.name == "config_cadastro.json"
    assert verificar_capacidade(CONTRATO_CADASTRO, "tem_faturamento") is True
    assert verificar_capacidade(CONTRATO_CADASTRO, "tem_conversao_vendas") is False
    assert mensagem_capacidade_ausente(CONTRATO_CADASTRO, "tem_conversao_vendas") is not None

    cfg_padrao = config_cadastro_padrao()
    assert cfg_padrao["metas"]["Moto"] == META_MOTO_CADASTRO_PADRAO == 10000
    assert cfg_padrao["metas"]["Carro"] == META_CARRO_CADASTRO_PADRAO == 24000
    assert cfg_padrao["tipo_meta"] == "faturamento"

    arq_cfg = tmp_path / "config_cadastro.json"
    salvar_config_cadastro(
        {"metas": {"Moto": 12500.5, "Carro": 28000}, "mapa_veiculos": {"ALLAN": "Carro"}},
        arq_cfg,
    )
    lida = carregar_config_cadastro(arq_cfg)
    assert lida["metas"]["Moto"] == 12500.5
    assert lida["metas"]["Carro"] == 28000
    assert lida["mapa_veiculos"]["ALLAN"] == "Carro"


def test_detectar_abas_ciclo_prioriza_base_e_numericas() -> None:
    assert banco_corte.detectar_abas_ciclo(["Cadastro", "Visitas", "Base"]) == ["Base"]
    assert banco_corte.detectar_abas_ciclo(["07", "8", "10", "Resumo"]) == ["07", "8", "10"]
    assert banco_corte.detectar_abas_ciclo(["Exportacao"]) == ["Exportacao"]


def test_ingestao_cadastro_regras_precificacao_e_futura_valor_item(tmp_path: Path) -> None:
    arq_41 = _criar_planilha_cadastro_41_colunas(tmp_path / "med_nov.xlsx", abas_extras_pivo=True)
    db_cad = tmp_path / "producao_cadastro.duckdb"

    info = banco_cadastro.reconstruir_banco_cadastro_completo(arq_41, caminho_banco=db_cad)
    assert info["abas_fechamento"] == ["Base"]
    assert info["total_linhas_fechamento"] == 7

    fat = banco_corte.consultar_faturamento_banco(db_cad, ciclo="10/11/2026")
    # OS 1 (31.12) + OS 2 (49.30) + OS 5 (28.61) + OS 6 (28.61) = 137.64
    # Improdutiva OS 3 (11.82) + OS 4 Inexistência de Rede (0.00) + Almoço (0.00)
    assert fat["valor_concluido"] == pytest.approx(137.64, abs=0.01)
    assert fat["valor_nao_concluido"] == pytest.approx(11.82, abs=0.01)
    assert fat["valor_total"] == pytest.approx(149.46, abs=0.01)

    # Carga futura 46 colunas com Valor Item explícito e novo serviço
    arq_46 = _criar_planilha_cadastro_46_colunas_futura(tmp_path / "ciclo_12.xlsx")
    info_inc = banco_cadastro.adicionar_ou_atualizar_ciclo_cadastro(arq_46, caminho_banco=db_cad)
    assert info_inc["ciclos_carregados"] == ["10/12/2026"]
    fat_fut = banco_corte.consultar_faturamento_banco(db_cad, ciclo="10/12/2026")
    assert fat_fut["valor_total"] == pytest.approx(125.50, abs=0.01)

    # Garante que o histórico anterior permanece intacto e o novo serviço entrou em servicos_valores
    sv_lista = banco_corte.listar_servicos_valores_banco(db_cad)
    novos = [s for s in sv_lista if s["codigo_servico"] == "999999"]
    assert len(novos) == 1
    assert novos[0]["valor_concluido"] == pytest.approx(125.50, abs=0.01)
    assert novos[0]["valor_nao_concluido"] == pytest.approx(11.82, abs=0.01)


def test_metas_financeiras_graficos_relatorios_auditoria_e_resumo_executivo(tmp_path: Path) -> None:
    arq_41 = _criar_planilha_cadastro_41_colunas(tmp_path / "med_nov.xlsx")
    db_cad = tmp_path / "producao_cadastro.duckdb"
    banco_cadastro.reconstruir_banco_cadastro_completo(arq_41, caminho_banco=db_cad)

    # Moto meta=80 (equipe 1048 faturou 31.12 + 49.30 + 11.82 = 92.24 => bateu!)
    # Carro meta=100 (equipe 112 faturou 57.22 => abaixo!)
    metas_teste = {"Moto": 80, "Carro": 100}
    cfg_teste = {
        "metas": metas_teste,
        "veiculo_padrao": "Moto",
        "mapa_veiculos": {},
        "modo_contagem_os": "os_unica",
        "tipo_meta": "faturamento",
    }

    res_metas = banco_corte.avaliar_metas_banco(
        db_cad, "10/11/2026", metas_config=metas_teste, tipo_meta="faturamento"
    )
    assert res_metas["tipo_meta"] == "faturamento"
    assert res_metas["unidade_meta"] == "R$"
    assert res_metas["total_bateram_meta"] == 1
    assert res_metas["total_nao_bateram_meta"] == 1
    assert res_metas["bateram_meta"][0]["codigo_equipe"] == "1048"
    assert res_metas["bateram_meta"][0]["valor_total"] == pytest.approx(92.24, abs=0.01)

    painel = banco_corte.consultar_painel_producao_banco(
        db_cad, ciclo="10/11/2026", metas_config=metas_teste, tipo_meta="faturamento"
    )
    assert painel["tipo_meta"] == "faturamento"
    assert painel["kpis"]["equipes_bateram_meta"] == 1
    assert painel["kpis"]["faturamento_total"] == pytest.approx(149.46, abs=0.01)

    ritmo_dia = banco_corte.consultar_ritmo_diario_equipes_banco(
        db_cad, ciclo="10/11/2026", metas_config=metas_teste, tipo_meta="faturamento"
    )
    assert ritmo_dia["tipo_meta"] == "faturamento"
    assert ritmo_dia["itens"][0]["media_diaria_faturamento"] > 0

    mon = consultar_monitoramento_ritmo_ciclo_banco(
        db_cad, ciclo="10/11/2026", metas_config=metas_teste, tipo_meta="faturamento"
    )
    assert mon["tipo_meta"] == "faturamento"
    assert mon["resumo"]["verde"] == 1

    payload_g, spec_g = gerar_especificacao_grafico(
        "metas_equipes", cfg_teste, caminho_banco=db_cad, ciclo="10/11/2026", tipo_meta="faturamento"
    )
    assert payload_g["gerado"] is True
    assert spec_g is not None and spec_g.metadados["tipo_meta"] == "faturamento"
    assert construir_grafico_altair(spec_g) is not None

    wpp = gerar_resumo_whatsapp(
        painel, metas_config=metas_teste, nome_contrato="CADASTRO & VISTORIA SERGIPE", tipo_meta="faturamento"
    )
    assert "CADASTRO & VISTORIA SERGIPE" in wpp
    assert "R$ 80,00" in wpp
    _garantir_sem_lgpd(wpp)

    pdf_a4 = gerar_pdf_a4_paisagem(
        painel,
        metas_config=metas_teste,
        nome_sistema="BOT CADASTRO SERGIPE",
        titulo_contrato="Contrato Cadastro & Vistoria",
        tipo_meta="faturamento",
    )
    assert pdf_a4.startswith(b"%PDF")
    _garantir_sem_lgpd(pdf_a4)

    exec_cad = montar_dados_resumo_executivo_cadastro(
        db_cad, ciclo="10/11/2026", metas_config=metas_teste
    )
    assert exec_cad["encontrado"] is True
    assert exec_cad["contrato_id"] == CONTRATO_CADASTRO
    md_exec = gerar_resumo_executivo_markdown(exec_cad)
    pdf_exec = gerar_resumo_executivo_pdf(exec_cad)
    assert "Cadastro & Vistoria" in md_exec
    assert "R$ 80,00" in md_exec
    assert pdf_exec.startswith(b"%PDF")
    _garantir_sem_lgpd(exec_cad)
    _garantir_sem_lgpd(md_exec)
    _garantir_sem_lgpd(pdf_exec)


def test_mapa_cadastro_classificacao_e_lgpd(tmp_path: Path) -> None:
    assert classificar_marcador_cadastro("concluido", "Viabilidade", True) == CATEGORIA_CAD_VIABILIDADE
    assert classificar_marcador_cadastro("concluido", "Serviços Comerciais", True) == CATEGORIA_CAD_COMERCIAL
    assert classificar_marcador_cadastro("concluido", "Vistoria", True) == CATEGORIA_CAD_VISTORIA
    assert classificar_marcador_cadastro("concluido", "Verificação", True) == CATEGORIA_CAD_VERIFICACAO
    assert classificar_marcador_cadastro("nao concluido", "Vistoria", True) == CATEGORIA_CAD_IMPRODUTIVA
    assert classificar_marcador_cadastro("concluido", "Viabilidade", False, destacar_fora_sla=True) == CATEGORIA_CAD_FORA_SLA
    assert classificar_marcador_cadastro("concluido", "Outra Coisa", True) == CATEGORIA_CAD_OUTROS

    arq_41 = _criar_planilha_cadastro_41_colunas(tmp_path / "med_nov.xlsx")
    db_cad = tmp_path / "producao_cadastro.duckdb"
    banco_cadastro.reconstruir_banco_cadastro_completo(arq_41, caminho_banco=db_cad)

    mapa = banco_corte.consultar_pontos_mapa_banco(db_cad, ciclo="10/11/2026", modo_categorias="cadastro")
    assert set(mapa["resumo"]["contagem_categorias"].keys()) == set(ORDEM_CATEGORIAS_CADASTRO)
    assert mapa["resumo"]["contagem_categorias"][CATEGORIA_CAD_VIABILIDADE] == 1
    assert mapa["resumo"]["contagem_categorias"][CATEGORIA_CAD_FORA_SLA] == 1
    assert mapa["resumo"]["contagem_categorias"][CATEGORIA_CAD_IMPRODUTIVA] == 2
    assert mapa["resumo"]["contagem_categorias"][CATEGORIA_CAD_COMERCIAL] == 1
    assert mapa["resumo"]["contagem_categorias"][CATEGORIA_CAD_VERIFICACAO] == 1

    pdf_laco = gerar_pdf_a4_paisagem_laco(
        mapa["pontos"],
        contexto={"ciclo": "10/11/2026", "titulo": "LACO CADASTRO", "modo_categorias": "cadastro"},
    )
    assert pdf_laco.startswith(b"%PDF")
    _garantir_sem_lgpd(mapa)
    _garantir_sem_lgpd(pdf_laco)

    with duckdb.connect(str(db_cad), read_only=True) as con:
        cols_view = {
            r[0]
            for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'vw_fechamento_enriquecido'").fetchall()
        }
    assert "nome_morador" not in cols_view
    assert "endereco" not in cols_view
    assert "matricula_unidade_comercial" not in cols_view
    assert "hidrometro" not in cols_view


def test_agente_e_sincronizacao_cadastro(tmp_path: Path) -> None:
    prompt_cad, tools_cad = obter_configuracao_agente_contrato(CONTRATO_CADASTRO)
    assert "Cadastro & Vistoria" in prompt_cad
    assert "10.000,00" in prompt_cad
    assert len(tools_cad) > 5

    execs, vis = montar_atalhos_executivos_cadastro(["10/11/2026"])
    assert len(execs) == 4 and len(vis) == 4

    arq_41 = _criar_planilha_cadastro_41_colunas(tmp_path / "med_nov.xlsx")
    db_cad = tmp_path / "producao_cadastro.duckdb"
    banco_cadastro.reconstruir_banco_cadastro_completo(arq_41, caminho_banco=db_cad)

    class _FakeInteractions:
        def __init__(self) -> None:
            self.chamadas = 0

        def create(self, **_: Any) -> Any:
            self.chamadas += 1
            if self.chamadas == 1:
                return SimpleNamespace(
                    id="int_1",
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            name="avaliar_metas",
                            arguments={"ciclo": "10/11/2026"},
                            id="call_1",
                        )
                    ],
                )
            return SimpleNamespace(
                id="int_2",
                steps=[],
                output_text="Consulta concluída com sucesso em R$.",
            )

    fake_client = SimpleNamespace(interactions=_FakeInteractions())
    resp = perguntar_ao_agente(
        "Quem bateu a meta?",
        caminho_banco=db_cad,
        config={"metas": {"Moto": 80, "Carro": 100}},
        client=fake_client,  # type: ignore[arg-type]
        contrato_id=CONTRATO_CADASTRO,
    )
    assert len(resp.ferramentas_usadas) == 1
    assert resp.ferramentas_usadas[0].resultado["tipo_meta"] == "faturamento"
    assert resp.ferramentas_usadas[0].resultado["total_bateram_meta"] == 1

    # Sincronização externa para CONTRATO_CADASTRO (pasta monitorada)
    pasta_sync = tmp_path / "sync_cad"
    pasta_sync.mkdir()
    _criar_planilha_cadastro_46_colunas_futura(pasta_sync / "fech_futuro.xlsx")
    sync_cfg_path = tmp_path / "sync_config.json"

    fonte = cadastrar_fonte_sync(
        nome="Pasta Cadastro",
        tipo="pasta_monitorada",
        contrato_id=CONTRATO_CADASTRO,
        configuracao={"pasta": str(pasta_sync), "padrao": "*.xlsx"},
        caminho=sync_cfg_path,
    )
    res_sync = executar_sincronizacao_fonte(
        fonte["id"],
        caminho=sync_cfg_path,
        caminho_banco_cadastro=db_cad,
    )
    assert res_sync["status"] == "sucesso"
    assert "Cadastro" in res_sync["mensagem"]
    assert banco_corte.consultar_faturamento_banco(db_cad, ciclo="10/12/2026")["valor_total"] == pytest.approx(125.50, abs=0.01)
