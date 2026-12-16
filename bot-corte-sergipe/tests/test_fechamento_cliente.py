from decimal import Decimal

import duckdb
import pytest
from openpyxl import Workbook

from dominio.corte import banco as db
from dominio.corte.fechamento_cliente import importar_fechamento_cliente, listar_fechamentos_cliente


@pytest.fixture
def banco(tmp_path):
    path = tmp_path / "teste.duckdb"
    db.inicializar_banco_corte(path)
    with duckdb.connect(str(path)) as con:
        con.execute("""
            INSERT INTO fechamento (ciclo, _ciclo_norm, _status_norm, _data_atividade, id,
                                     ordem_servico, descricao_servico, valor_item, bairro)
            SELECT '10/11/2026', '10/11/2026', 'concluido', DATE '2026-11-11', id, os,
                   'Servico', valor, 'Centro'
            FROM (VALUES ('1','R321/1',13.37),('2','321',64.02),('3',NULL,NULL)) t(id,os,valor)
        """)
    return path


def boletim(path, linhas):
    wb = Workbook()
    ws = wb.active
    ws.title = "BM - GERAL"
    ws.append(["id", "ordem_servico", "ciclo", "data", "status_atividade", "descricao_servico",
               "Valor", "Valor a ser pago", "Tipo de Contrato", "Status Sansys"])
    for i, pago in linhas:
        ws.append([i, 321, "10/11/2026", "11/11/2026", "Concluído", "Servico", 64.02, pago,
                   "Capex", "Encerrado"])
    wb.save(path)
    return path


def test_reenvio_e_retificacao(banco, tmp_path):
    path = tmp_path / "bm.xlsx"
    with duckdb.connect(str(banco)) as con:
        antes = con.execute("SELECT * FROM servicos_valores ORDER BY 1").fetchall()
    for valor in ("96,03", "96,03", "95,1254"):
        info = importar_fechamento_cliente(boletim(path, [(1, 0), (2, valor)]), caminho_banco=banco)
        assert info["previsto"] == Decimal("77.39")
        assert info["aprovado"] == Decimal(valor.replace(",", "."))
    assert listar_fechamentos_cliente(banco)[0][-1] == Decimal("17.7354")
    with duckdb.connect(str(banco)) as con:
        assert con.execute("SELECT * FROM servicos_valores ORDER BY 1").fetchall() == antes
        assert con.execute("SELECT valor_item FROM fechamento ORDER BY id").fetchall() == [
            (0,), (Decimal("95.1254"),), (None,)]
        assert con.execute("SELECT count(*) FROM fechamento WHERE bairro='Centro'").fetchone()[0] == 3
        assert db.ciclo_aprovado(con, "10/11/2026")
    csv = tmp_path / "novo.csv"
    csv.write_text("equipe,ciclo,status_atividade,ordem_servico\nA,10/11/2026,Concluído,321", encoding="utf8")
    with pytest.raises(ValueError, match="aprovado"):
        db.adicionar_ou_atualizar_ciclo_fechamento(csv, caminho_banco=banco)


@pytest.mark.parametrize("linhas", [
    [(1, 0)], [(1, 0), (1, 10)], [(1, 0), (4, 11)], [(1, 0), (2, None)], [(1, -1), (2, 1)],
    [(1, 0), (2, "1.00499")],
])
def test_invalido_nao_altera_banco(banco, tmp_path, linhas):
    with pytest.raises(ValueError):
        importar_fechamento_cliente(boletim(tmp_path / "bm.xlsx", linhas), caminho_banco=banco)
    assert not listar_fechamentos_cliente(banco)
    with duckdb.connect(str(banco)) as con:
        assert con.execute("SELECT sum(valor_item) FROM fechamento").fetchone()[0] == Decimal("77.39")
