import csv
from datetime import date
from io import BytesIO, StringIO

import pytest
from openpyxl import Workbook

from dominio.corte import banco as db
from dominio.corte.diarias import (
    ciclo_diario, conferir_lote, consultar_auxiliares, importar_lote, ler_diaria, sugerir_regional,
)


def arquivo(*linhas, recurso="Recurso"):
    wb = Workbook()
    wb.active.append([recurso, "Data", "Status da Atividade", "Tipo de Atividade",
                      "Ordem de Serviço", "Descrição do Serviço", "Motivo Não Execução",
                      "Motivo da Não Execução SER", "Coordenada X", "Coordenada Y"])
    for dia, status, os in linhas:
        wb.active.append(["SER108T", dia, status, "Religação" if os else "DDS", os,
                          "513902 - SUSPENSÃO ABASTECIMENTO CAVALETE" if os else None,
                          None, "Ausente" if status == "Não Concluído" else None, -37.02, -10.91])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def base(regional, *linhas):
    return ler_diaria(f"Atividades_{regional}.xlsx", arquivo(*linhas), regional)


@pytest.fixture
def banco(tmp_path):
    caminho = tmp_path / "corte.duckdb"
    db.inicializar_banco_corte(caminho)
    return caminho


def salvar(banco, *lote):
    importar_lote(banco, lote, conferir_lote(banco, lote))


def test_modelo():
    assert sugerir_regional("Atividades-Cifra - Corte e Religação_Norte_09_12_26.xlsx") == "Norte"
    assert sugerir_regional("Norte_Sul.xlsx") is None
    assert sugerir_regional("atividades.xlsx") is None
    assert ciclo_diario(date(2027, 1, 9)) == "10/12/2026"
    assert ciclo_diario(date(2027, 1, 10)) == "10/01/2027"
    linha = ("09/12/26", "Concluído", 100)
    with pytest.raises(ValueError, match="Recurso"):
        ler_diaria("a.xlsx", arquivo(linha, recurso="Solicitante"), "Sul")
    with pytest.raises(ValueError, match="dia"):
        base("Norte", linha, ("10/12/26", "pendente", 101))
    with pytest.raises(ValueError, match="regional"):
        base("", linha)
    with pytest.raises(ValueError, match="válido"):
        ler_diaria("a.xlsx", b"quebrado", "Norte")


def test_carga_regional_e_reimportacao(banco):
    dia = "09/12/26"
    norte = base("Norte", (dia, " concluído ", 1), (dia, "Não Concluído", 2),
                 (dia, "Concluído", None), (dia, " CANCELADO ", 3))
    sul = base("Sul", (dia, "concluido", 4))
    metro = base("Metropolitana", (dia, "Em rota", 5))
    outro = base("Norte", ("10/12/26", "Concluído", 6))
    anterior = base("Norte", ("08/12/26", "Concluído", 7))
    assert norte.canceladas == 1 and norte.ciclo == "10/11/2026"
    assert norte.ordens.motivo_nao_execucao.dropna().tolist() == ["Ausente"]
    salvar(banco, norte, sul, metro, outro, anterior)
    salvar(banco, norte)
    assert len(consultar_auxiliares(banco)) == 1
    assert db.obter_opcoes_filtros_painel_banco(banco, ciclo=norte.ciclo)["dias"] == ["2026-12-09", "2026-12-08"]
    k = db.consultar_painel_producao_banco(banco, dia="2026-12-09")["kpis"]
    assert (k["total_os"], k["concluidas"], k["improdutivas"]) == (4, 2, 1)
    antiga = conferir_lote(banco, [norte])
    salvar(banco, base("Norte", (dia, "Cancelado", 1), (dia, "Concluído", 2)))
    with pytest.raises(ValueError, match="mudou"):
        importar_lote(banco, [norte], antiga)
    assert consultar_auxiliares(banco).empty
    with db._usar_conexao(banco) as con:
        assert con.execute("SELECT ordem_servico FROM fechamento ORDER BY 1").fetchall() == [
            ("2",), ("4",), ("5",), ("6",), ("7",)]
    salvar(banco, base("Norte", (dia, "cancelado", 2)))
    assert db.consultar_painel_producao_banco(banco)["kpis"]["total_os"] == 4


def test_fechamento_oficial_tem_prioridade(banco):
    lote = base("Norte", ("09/12/26", "Concluído", 1), ("09/12/26", "Concluído", None))
    salvar(banco, lote)
    oficial = (b"data;ciclo;status_atividade;equipe;ordem_servico;descricao_servico\n"
               b"08/12/26;10/11/2026;concluido;SER108T;999;513902 - TESTE")
    db.adicionar_ou_atualizar_ciclo_fechamento(BytesIO(oficial), caminho_banco=banco, nome_arquivo="ciclo.csv")
    with pytest.raises(ValueError, match="oficial"):
        salvar(banco, lote)
    assert consultar_auxiliares(banco).empty
    with db._usar_conexao(banco) as con:
        assert con.execute("SELECT ordem_servico FROM fechamento").fetchall() == [("999",)]


def test_erro_no_segundo_arquivo_desfaz_lote(banco, monkeypatch):
    a = base("Sul", ("09/12/26", "concluido", 1))
    b = base("Norte", ("09/12/26", "concluido", 2))
    with pytest.raises(ValueError, match="apenas um"):
        salvar(banco, a, a)
    original = db._inserir_fechamento

    def falhar(con, df):
        if df.origem.iloc[0] == "Norte":
            raise RuntimeError("falha simulada")
        original(con, df)

    monkeypatch.setattr(db, "_inserir_fechamento", falhar)
    with pytest.raises(RuntimeError, match="simulada"):
        salvar(banco, a, b)
    assert conferir_lote(banco, [a, b]) == [None, None]
    with db._usar_conexao(banco) as con:
        assert con.execute("SELECT COUNT(*) FROM fechamento").fetchone() == (0,)


def arquivo_csv(separador=";", encoding="utf-8"):
    buf = StringIO(newline="")
    writer = csv.writer(buf, delimiter=separador)
    writer.writerow(["Recurso", "Data", "Status da Atividade", "Tipo de Atividade",
                     "Ordem de Serviço", "Descrição do Serviço", "Motivo da Não Execução SER"])
    writer.writerow(["SER108T", "09/12/26", "Não Concluído", "Religação", "0009",
                     "513902 - TESTE", "Ausente, sem acesso;\nretornar"])
    writer.writerow(["SER108T", "09/12/26", "Cancelado", "Religação", "0010", "Teste", ""])
    writer.writerow(["SER108T", "09/12/26", "Concluído", "DDS", "", "", ""])
    return buf.getvalue().encode(encoding)


@pytest.mark.parametrize("sep,encoding", [(";", "cp1252"), (",", "utf-8-sig"), ("\t", "utf-8")])
def test_csv_diario(sep, encoding):
    d = ler_diaria("Norte.CSV", arquivo_csv(sep, encoding), "Norte")
    assert d.ordens.ordem_servico.tolist() == ["0009"]
    assert d.ordens.motivo_nao_execucao.tolist() == ["Ausente, sem acesso;\nretornar"]
    assert d.canceladas == len(d.auxiliares) == 1
    assert d.ciclo == "10/11/2026" and d.concluidas == 0


def test_csv_incompleto():
    with pytest.raises(ValueError, match="colunas incorreta"):
        ler_diaria("Sul.csv", arquivo_csv() + b"SER108T;09/12/26\r\n", "Sul")
    with pytest.raises(ValueError, match="aspas"):
        ler_diaria("Sul.csv", arquivo_csv() + b'"sem fechar', "Sul")


def test_previa_streamlit_e_alerta_de_reducao(banco):
    from streamlit.testing.v1 import AppTest

    if not hasattr(AppTest, "file_uploader"):
        pytest.skip("Esta versão de AppTest não simula upload.")
    script = (
        "from dominio.corte.ui_diarias import renderizar_diarias\n"
        f"renderizar_diarias({str(banco)!r})"
    )
    dia = "09/12/26"
    nome = "Atividades_Norte_09_12_26.xlsx"
    tela = AppTest.from_string(script, default_timeout=60).run()
    tela.file_uploader[0].upload(nome, arquivo((dia, "Concluído", 1), (dia, "Pendente", 2)))
    tela.file_uploader[0].upload("Sul.csv", b"sep=;\r\n" + arquivo_csv(), "text/csv").run()
    assert not tela.exception and tela.selectbox[0].value == "Norte"
    assert tela.selectbox[1].value == "Sul"
    assert db.listar_ciclos_banco(banco)["ciclos"] == []
    tela.button[0].click().run()
    assert not tela.exception and not tela.error
    assert db.consultar_painel_producao_banco(banco)["kpis"]["total_os"] == 3
    tela.run()
    tela.file_uploader[0].upload(nome, arquivo((dia, "Concluído", 1))).run()
    assert tela.warning and not tela.button
    tela.checkbox[0].check().run()
    tela.button[0].click().run()
    assert not tela.exception and not tela.error
    assert db.consultar_painel_producao_banco(banco)["kpis"]["total_os"] == 2
