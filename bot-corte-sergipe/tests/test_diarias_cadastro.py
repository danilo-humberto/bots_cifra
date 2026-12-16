"""Carga manual de Cadastro com arquivos sintéticos e bancos temporários."""

import csv
from decimal import Decimal
from io import BytesIO, StringIO

import pytest
from openpyxl import Workbook

from core.contratos import CONTRATO_CADASTRO
from dominio.cadastro.banco import inicializar_banco_cadastro, adicionar_ou_atualizar_ciclo_cadastro
from dominio.corte import banco as db
from dominio.corte.diarias import (
    conferir_lote, consultar_auxiliares, importar_lote, ler_diaria, prever_faturamento_cadastro,
)


SERVICO = "510601 - VIABILIDADE TÉCNICA DE LIGAÇÃO DE ÁGUA"
CAB = ["Recurso", "Data", "Status da Atividade", "Tipo de Atividade", "Ordem de Serviço",
       "Descrição do Serviço", "Motivo da Não Execução SER", "Valor Item"]


def linha(os, status="Concluído", motivo="", valor="", servico=SERVICO, equipe="1048"):
    return [equipe, "11/12/26", status, "Viabilidade" if os else "DDS", os, servico, motivo, valor]


def arquivo(*registros, excel=False):
    if excel:
        wb = Workbook()
        wb.active.append(["Equipe", *CAB[1:]])
        for registro in registros:
            wb.active.append(registro)
        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()
    texto = StringIO()
    csv.writer(texto, delimiter=";").writerows([CAB, *registros])
    return texto.getvalue().encode("cp1252")


def diaria(*registros):
    return ler_diaria("Cadastro_Norte.csv", arquivo(*registros), "Norte", contrato_id=CONTRATO_CADASTRO)


@pytest.fixture
def banco(tmp_path):
    caminho = tmp_path / "producao_cadastro.duckdb"
    inicializar_banco_cadastro(caminho)
    return caminho


def test_faturamento_diario_e_substituicao_cadastro(banco):
    norte = diaria(
        linha("01"), linha("02", "Não Concluído", "Ausente"),
        linha("03", "Não Concluído", " INEXISTÊNCIA  DE REDE - POSTERGAR "),
        linha("04", valor="125,50"), linha("05", valor="0"),
        linha("06", "Pendente", valor="90"), linha("07", "Cancelado", valor="100"),
        linha("", servico="", equipe=""), linha("08", "Não Concluído", "Ausente", servico="Novo"),
    )
    sul = ler_diaria("Sul.xlsx", arquivo(linha("09"), excel=True), "Sul", contrato_id=CONTRATO_CADASTRO)
    lote = [norte, sul]
    estados = conferir_lote(banco, lote)
    previa = prever_faturamento_cadastro(banco, lote, estados)
    assert previa == [(Decimal("180.26"), 0), (Decimal("31.12"), 0)]
    importar_lote(banco, lote, estados, previa=previa)
    assert len(consultar_auxiliares(banco)) == 1
    assert norte.canceladas == 1
    assert db.consultar_painel_producao_banco(
        banco, dia="2026-12-11", tipo_meta="faturamento"
    )["kpis"]["faturamento_total"] == pytest.approx(211.38)
    importar_lote(banco, lote, conferir_lote(banco, lote), previa=previa)
    novo = [diaria(linha("01", "Não Concluído", "Ausente"))]
    importar_lote(banco, novo, conferir_lote(banco, novo))
    assert consultar_auxiliares(banco).empty
    assert db.consultar_faturamento_banco(banco, ciclo="10/12/2026")["valor_total"] == pytest.approx(42.94)
    oficial = b"data;ciclo;equipe;status_atividade;ordem_servico;descricao_servico\n11/12/26;10/12/26;1048;concluido;10;Teste"
    adicionar_ou_atualizar_ciclo_cadastro(BytesIO(oficial), caminho_banco=banco, nome_arquivo="base.csv")
    with pytest.raises(ValueError, match="oficial"):
        conferir_lote(banco, lote)


def test_alerta_de_precos_e_isolamento(banco):
    with pytest.raises(ValueError, match="Valor Item"):
        diaria(linha("01", valor="inválido"))
    corte = ler_diaria("Norte.csv", arquivo(linha("01")), "Norte")
    with pytest.raises(ValueError, match="contrato"):
        conferir_lote(banco, [corte])
    lote = [diaria(linha("01"), linha("02", servico="Serviço desconhecido"))]
    estados = conferir_lote(banco, lote)
    previa = prever_faturamento_cadastro(banco, lote, estados)
    assert previa == [(Decimal("31.12"), 1)]
    with db._usar_conexao(banco, read_only=False) as con:
        con.execute("UPDATE servicos_valores SET valor_concluido=42 WHERE codigo_servico='510601'")
    with pytest.raises(ValueError, match="faturamento mudou"):
        importar_lote(banco, lote, estados, previa=previa)
    assert db.listar_ciclos_banco(banco)["ciclos"] == []


def test_tela_cadastro_excel_e_csv(banco):
    from streamlit.testing.v1 import AppTest

    if not hasattr(AppTest, "file_uploader"):
        pytest.skip("Esta versão de AppTest não simula upload.")
    tela = AppTest.from_string(
        "from dominio.corte.ui_diarias import renderizar_diarias\n"
        f"renderizar_diarias({str(banco)!r}, contrato_id={CONTRATO_CADASTRO!r})", default_timeout=60,
    ).run()
    tela.file_uploader[0].upload("Norte.csv", arquivo(linha("01")), "text/csv")
    tela.file_uploader[0].upload("Sul.xlsx", arquivo(linha("02", "Não Concluído", "Ausente"), excel=True)).run()
    assert not tela.exception and not tela.error
    assert "Cadastro" in tela.subheader[0].value
    assert tela.dataframe[0].value["Faturamento (R$)"].tolist() == ["31,12", "11,82"]
    tela.button[0].click().run()
    assert not tela.exception and not tela.error
    assert db.consultar_faturamento_banco(banco, ciclo="10/12/2026")["valor_total"] == pytest.approx(42.94)
