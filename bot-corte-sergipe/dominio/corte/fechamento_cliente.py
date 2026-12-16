"""Conciliação local do boletim de medição com as atividades já carregadas."""
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import time

import pandas as pd

from . import banco as db


def _numero(valor):
    texto = str(valor).strip().removeprefix("R$").strip()
    if "," in texto:
        if not re.fullmatch(r"(?:\d+|\d{1,3}(?:\.\d{3})+),\d+", texto):
            raise ValueError("Separadores inválidos no valor da medição.")
        texto = texto.replace(".", "").replace(",", ".")
    try:
        n = Decimal(texto)
        if n.is_finite() and n >= 0:
            return n.quantize(Decimal("0.000001"))
    except InvalidOperation:
        pass
    raise ValueError("Valor ausente, negativo ou inválido na medição.")


def _linhas(wb, nome):
    linhas = iter(wb.get_sheet_by_name(nome).to_python())
    campos = [db.normalizar_chave_texto(x).replace("_", " ") for x in next(linhas, [])]
    nomes = [c for c in campos if c]
    if len(set(nomes)) != len(nomes):
        raise ValueError(f"Cabeçalhos repetidos em {nome}.")
    for linha in linhas:
        if any(v not in (None, "") for v in linha):
            yield dict(zip(campos, linha))


def ler_boletim(fonte):
    wb = db._abrir_workbook_calamine(fonte)
    gerais = [s for s in wb.sheet_names if db.normalizar_chave_texto(s).endswith("geral")]
    if len(gerais) != 1:
        raise ValueError("Esperada uma única aba GERAL do boletim do cliente.")
    itens = {}
    for r in _linhas(wb, gerais[0]):
        chave = db._limpar_str(r.get("id"))
        data = db.parsear_data_excel(r.get("data"))
        ciclo = db.parsear_data_excel(r.get("ciclo"))
        os = db._limpar_str(r.get("ordem servico"))
        if not chave or chave in itens:
            raise ValueError("ID ausente ou repetido no boletim.")
        if not data or not ciclo or not os:
            raise ValueError("Confira data, ciclo e ordem_servico da aba GERAL.")
        itens[chave] = dict(
            id=chave, ciclo=ciclo.strftime("%d/%m/%Y"), dia=data, os=os,
            status=db.normalizar_chave_texto(r.get("status atividade")),
            servico=db._limpar_str(r.get("descricao servico")),
            aprovado=_numero(r.get("valor a ser pago")),
            unitario=_numero(r.get("valor")),
            contrato=db._limpar_str(r.get("tipo de contrato")),
            sansys=db._limpar_str(r.get("status sansys")),
            pavimento=None, comprimento=None, largura=None, area=None,
        )
    if len({x["ciclo"] for x in itens.values()}) != 1:
        raise ValueError("Envie um único ciclo não vazio.")
    for nome in wb.sheet_names:
        if db.normalizar_chave_texto(nome) != "recomposicao":
            continue
        for r in _linhas(wb, nome):
            item = itens.get(db._limpar_str(r.get("id")))
            if not item or item["area"] is not None or item["ciclo"] != db.normalizar_ciclo_br(r.get("ciclo")):
                raise ValueError("Recomposição repetida ou sem vínculo com a medição.")
            if _numero(r.get("valor final")) != item["aprovado"]:
                raise ValueError("Valor final da recomposição diverge da aba GERAL.")
            item.update(pavimento=db._limpar_str(r.get("tp. pavimento 1")),
                        comprimento=_numero(r.get("comp. area 1")),
                        largura=_numero(r.get("larg. area 1")), area=_numero(r.get("area total")))
    return pd.DataFrame(itens.values()), gerais[0]


def _validar(con, ciclo):
    # O cliente pode retirar o prefixo R e o sufixo de tentativa da OS.
    con.execute("""
        CREATE TEMP TABLE base_ciclo AS
        SELECT id, ordem_servico, valor_item, _data_atividade, _status_norm, descricao_servico
        FROM fechamento WHERE ciclo=?
    """, [ciclo])
    ausentes, duplicados, extras = con.execute("""
        SELECT countif(m.id IS NULL AND (b.ordem_servico IS NOT NULL OR coalesce(b.valor_item,0)<>0)),
               count(m.id)-count(DISTINCT m.id), countif(b.id IS NULL AND m.id IS NOT NULL)
        FROM base_ciclo b FULL JOIN medicao m USING(id)
    """).fetchone()
    if ausentes or duplicados or extras:
        raise ValueError(f"Ciclo incompatível. Ausentes no boletim: {ausentes}, "
                         f"duplicados no banco: {duplicados}, IDs desconhecidos: {extras}.")
    conflitos = con.execute("""
        SELECT count(*) FROM base_ciclo b JOIN medicao m USING(id)
        WHERE b._data_atividade IS DISTINCT FROM m.dia
           OR b._status_norm IS DISTINCT FROM m.status
           OR b.descricao_servico IS DISTINCT FROM m.servico
           OR (b.ordem_servico IS DISTINCT FROM m.os AND
               regexp_replace(regexp_replace(b.ordem_servico, '^R', ''), '/[0-9]+$', '')
               IS DISTINCT FROM m.os)
    """).fetchone()[0]
    if conflitos:
        raise ValueError(f"{conflitos} conflitos de OS, data, serviço ou status para o mesmo ID.")


def listar_fechamentos_cliente(caminho):
    with db._usar_conexao(caminho) as con:
        if not con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='fechamento_cliente'").fetchone():
            return []
        return con.execute("""
            SELECT ciclo, count(*), sum(valor_previsto), sum(valor_aprovado), sum(diferenca)
            FROM fechamento_cliente GROUP BY ciclo ORDER BY strptime(ciclo, '%d/%m/%Y') DESC
        """).fetchall()


def importar_fechamento_cliente(fonte, *, caminho_banco, nome_arquivo=None):
    inicio = time.perf_counter()
    itens, aba = ler_boletim(fonte)
    ciclo = itens.iloc[0]["ciclo"]
    arquivo = nome_arquivo or (Path(fonte).name if isinstance(fonte, (str, Path)) else "BM.xlsx")
    if not Path(caminho_banco).is_file():
        raise FileNotFoundError("Banco de corte não encontrado.")
    db.aplicar_migrations_banco(caminho_banco)
    with db._usar_conexao(caminho_banco, read_only=False) as con:
        con.register("medicao", itens)
        con.execute("BEGIN TRANSACTION")
        try:
            _validar(con, ciclo)
            # Na retificação, preservar inclusive o NULL do valor original.
            con.execute("""
                INSERT INTO fechamento_cliente BY NAME
                SELECT m.ciclo, m.id,
                       CASE WHEN a.id IS NULL THEN b.valor_item ELSE a.valor_item_anterior END AS valor_item_anterior,
                       coalesce(a.valor_previsto, v.valor_final, 0) AS valor_previsto,
                       m.aprovado AS valor_aprovado, m.unitario AS valor_unitario,
                       m.contrato AS tipo_contrato, m.sansys AS status_sansys,
                       m.pavimento, m.comprimento, m.largura, m.area AS area_total
                FROM medicao m JOIN base_ciclo b USING(id)
                JOIN vw_fechamento_enriquecido v ON v.id=m.id AND v.ciclo=m.ciclo
                LEFT JOIN fechamento_cliente a ON a.id=m.id AND a.ciclo=m.ciclo
                ON CONFLICT (ciclo,id) DO UPDATE SET
                    valor_aprovado=excluded.valor_aprovado, valor_unitario=excluded.valor_unitario,
                    tipo_contrato=coalesce(excluded.tipo_contrato, fechamento_cliente.tipo_contrato),
                    status_sansys=coalesce(excluded.status_sansys, fechamento_cliente.status_sansys),
                    pavimento=coalesce(excluded.pavimento, fechamento_cliente.pavimento),
                    comprimento=coalesce(excluded.comprimento, fechamento_cliente.comprimento),
                    largura=coalesce(excluded.largura, fechamento_cliente.largura),
                    area_total=coalesce(excluded.area_total, fechamento_cliente.area_total)
            """)
            con.execute("""
                UPDATE fechamento f SET valor_item=cast(m.aprovado AS DECIMAL(12,4))
                FROM medicao m WHERE f.ciclo=m.ciclo AND f.id=m.id
                  AND f.valor_item IS DISTINCT FROM cast(m.aprovado AS DECIMAL(12,4))
            """)
            n, previsto, pago, divergencias = con.execute("""
                SELECT count(*), sum(a.valor_previsto), sum(a.valor_aprovado),
                       countif(v.valor_final IS DISTINCT FROM cast(m.aprovado AS DECIMAL(12,4))
                               OR a.valor_aprovado IS DISTINCT FROM m.aprovado)
                FROM fechamento_cliente a JOIN medicao m USING(ciclo,id)
                JOIN vw_fechamento_enriquecido v USING(ciclo,id)
            """).fetchone()
            total = con.execute("""
                SELECT round(sum(valor_final),2) FROM vw_fechamento_enriquecido WHERE ciclo=?
            """, [ciclo]).fetchone()[0]
            if n != len(itens) or divergencias or total != round(pago, 2):
                raise ValueError("O total do ciclo ou os pagamentos por ID não conferem.")
            db._registrar_carga(con, tabela_destino="fechamento_cliente", arquivo_origem=arquivo,
                                aba_origem=aba, ciclo_referencia=ciclo, total_linhas=n,
                                duracao_segundos=time.perf_counter()-inicio)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return dict(ciclo=ciclo, registros=n, previsto=previsto, aprovado=pago, diferenca=pago-previsto)
