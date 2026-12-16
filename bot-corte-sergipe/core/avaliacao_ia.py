"""Gabarito independente dos modelos. Somente dados inventados em bancos temporários."""

import re
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from core.config import RAIZ_PROJETO, _escrever_json_atomico
from core.contratos import CONTRATO_CADASTRO, CONTRATO_FTE, CONTRATOS_VALIDOS
from core.ia import carregar_ia, custo_total


def preparar_base(con, contrato):
    if contrato == CONTRATO_FTE:
        con.execute("""CREATE TABLE vw_visitas_fte_enriquecida AS SELECT *,
            classificacao='VENDAS' AS eh_venda, CAST(data_visita AS VARCHAR) AS data_iso
            FROM (VALUES
            ('1','Norte','Propriá','A','Ana','VENDAS', 8, DATE '2026-12-10'),
            ('2','Sul','Estância','B','Bia','AUSENTE',9, DATE '2026-12-10'),
            ('3','Sul','Estância','B','Bia','VENDAS',10, DATE '2026-12-10'),
            ('4','Sul','Lagarto','B','Caio','RECUSA',11, DATE '2026-12-10'),
            ('5','Norte','Propriá','A','Ana','FRAUDE',12, DATE '2026-12-11'),
            ('6','Norte','Propriá','A','Ana','VENDAS',13, DATE '2026-12-11'))
            t(nr_visita,regional,municipio,equipe,agente_oficial,classificacao,hora_cheia,data_visita)""")
        return
    cadastro = contrato == CONTRATO_CADASTRO
    con.execute("""CREATE TABLE vw_fechamento_enriquecido AS SELECT *,
        CAST(fim_execucao_ts AS DATE) AS data_atividade, '10/12/2026' AS ciclo,
        CASE status_norm WHEN 'concluido' THEN 'Concluído' WHEN 'nao concluido' THEN 'Não Concluído'
            ELSE 'Pendente' END AS status_atividade
        FROM (VALUES
        ('1','Norte','Propriá','Ana','Moto','concluido',?,10, TIMESTAMP '2026-12-10 08:30'),
        ('2','Sul','Estância','Bia','Carro','nao concluido',?,20,TIMESTAMP '2026-12-10 09:10'),
        ('3','Sul','Estância','Bia','Carro','concluido',?,30,TIMESTAMP '2026-12-10 10:10'),
        ('4','Sul','Lagarto','Bia','Carro','concluido',?,40,TIMESTAMP '2026-12-10 11:12'),
        ('5','Norte','Propriá','Ana','Moto','pendente',0,0,TIMESTAMP '2026-12-11 12:10'),
        ('6','Norte','Propriá','Ana','Moto','nao concluido',0,20,TIMESTAMP '2026-12-11 13:30'))
        t(ordem_servico,origem,cidade,nome_equipe,tipo_veiculo,status_norm,valor_final,duracao_minutos,fim_execucao_ts)
        """, [31.12, 11.82, 49.30, 28.61] if cadastro else [20, 10, 30, 40])


def casos(contrato):
    """Cada tupla contém pergunta, consulta de referência e resposta numérica pré-calculada."""
    if contrato == CONTRATO_FTE:
        tabela = "vw_visitas_fte_enriquecida"
        itens = [
            ("Quantas visitas foram registradas?", "COUNT(*)", 6),
            ("Quantas vendas no total?", "COUNT(*) WHERE classificacao='VENDAS'", 3),
            ("Quantas visitas na regional Sul?", "COUNT(*) WHERE regional='Sul'", 3),
            ("Quantas vendas na regional Norte?", "COUNT(*) WHERE regional='Norte' AND eh_venda", 2),
            ("Quantas visitas em Estância?", "COUNT(*) WHERE municipio='Estância'", 2),
            ("Quantos agentes diferentes?", "COUNT(DISTINCT agente_oficial)", 3),
            ("Quantas equipes distintas?", "COUNT(DISTINCT equipe)", 2),
            ("Quantas recusas?", "COUNT(*) WHERE classificacao='RECUSA'", 1),
            ("Quantas ausências?", "COUNT(*) WHERE classificacao='AUSENTE'", 1),
            ("Quantas fraudes?", "COUNT(*) WHERE classificacao='FRAUDE'", 1),
            ("Qual a taxa de conversão percentual?", "100*COUNT(*) FILTER(WHERE eh_venda)/COUNT(*)", 50),
            ("Quantas visitas antes das 10h?", "COUNT(*) WHERE hora_cheia<10", 2),
            ("Quantas vendas depois das 11h?", "COUNT(*) WHERE eh_venda AND hora_cheia>11", 1),
            ("Quantos municípios distintos?", "COUNT(DISTINCT municipio)", 3),
            ("Quantas visitas em 10/12/2026?", "COUNT(*) WHERE data_visita='2026-12-10'", 4),
            ("Quantas vendas em 11/12/2026?", "COUNT(*) WHERE data_visita='2026-12-11' AND eh_venda", 1),
            ("Quantos dias com visitas?", "COUNT(DISTINCT data_visita)", 2),
            ("Quantas visitas da equipe B?", "COUNT(*) WHERE equipe='B'", 3),
        ]
    else:
        tabela = "vw_fechamento_enriquecido"
        cad = contrato == CONTRATO_CADASTRO
        itens = [
            ("Quantas OS distintas?", "COUNT(DISTINCT ordem_servico)", 6),
            ("Quantas OS concluídas?", "COUNT(*) WHERE status_norm='concluido'", 3),
            ("Quantas OS não concluídas?", "COUNT(*) WHERE status_norm='nao concluido'", 2),
            ("Quantas OS pendentes?", "COUNT(*) WHERE status_norm='pendente'", 1),
            ("Quantas OS na regional Sul?", "COUNT(*) WHERE origem='Sul'", 3),
            ("Quantas OS concluídas na regional Sul?", "COUNT(*) WHERE origem='Sul' AND status_norm='concluido'", 2),
            ("Quantas OS em Estância?", "COUNT(*) WHERE cidade='Estância'", 2),
            ("Quantos municípios distintos?", "COUNT(DISTINCT cidade)", 3),
            ("Quantos operadores distintos?", "COUNT(DISTINCT nome_equipe)", 2),
            ("Qual o faturamento total?", "SUM(valor_final)", 120.85 if cad else 100),
            ("Qual o faturamento de motos?", "SUM(valor_final) WHERE tipo_veiculo='Moto'", 31.12 if cad else 20),
            ("Qual o faturamento de carros?", "SUM(valor_final) WHERE tipo_veiculo='Carro'", 89.73 if cad else 80),
            ("Qual o faturamento de improdutivas?", "SUM(valor_final) WHERE status_norm='nao concluido'", 11.82 if cad else 10),
            ("Qual o faturamento das OS concluídas?", "SUM(valor_final) WHERE status_norm='concluido'", 109.03 if cad else 90),
            ("Quantas OS em 11/12/2026?", "COUNT(*) WHERE data_atividade='2026-12-11'", 2),
            ("Qual a duração média das concluídas em minutos?", "ROUND(AVG(duracao_minutos),2) WHERE status_norm='concluido'", 26.67),
            ("Quantas OS concluídas em 10/12/2026 até 09h?", "COUNT(*) WHERE status_norm='concluido' AND fim_execucao_ts<='2026-12-10 09:00:00'", 1),
            ("Qual o faturamento de Lagarto?", "SUM(valor_final) WHERE cidade='Lagarto'", 28.61 if cad else 40),
        ]
    for pergunta, expr, esperado in itens:
        projecao, separador, filtro = expr.partition(" WHERE ")
        yield pergunta, f"SELECT {projecao} AS resultado FROM {tabela}{separador}{filtro}", esperado


def conferir_gabarito(contrato):
    from core.semantica import divergencia_sql
    from dominio.corte.banco import consultar_sql_analitico_banco
    from dominio.fte.banco import consultar_sql_analitico_fte
    consultar = consultar_sql_analitico_fte if contrato == CONTRATO_FTE else consultar_sql_analitico_banco
    with duckdb.connect(":memory:") as con:
        preparar_base(con, contrato)
        total = 0
        for pergunta, sql, esperado in casos(contrato):
            erro = divergencia_sql(pergunta, sql, contrato, datetime.now().date())
            resultado = consultar(con, sql)
            if erro or not resultado.get("linhas") or round(resultado["linhas"][0]["resultado"], 2) != esperado:
                raise ValueError(f"{pergunta} — {erro or resultado}")
            total += 1
        return total


def comparar(contrato, api_key, progresso):
    from core.agente import perguntar_ao_agente
    atual = carregar_ia(contrato)
    lista = list(casos(contrato))
    linhas = []
    with TemporaryDirectory() as pasta:
        banco = Path(pasta) / "sintetico.duckdb"
        with duckdb.connect(str(banco)) as con:
            preparar_base(con, contrato)
        for modo, cfg in (("Único", replace(atual, roteamento=False)), ("Separado", replace(atual, roteamento=True))):
            for pergunta, _, esperado in lista:
                resp = perguntar_ao_agente(pergunta, caminho_banco=banco, contrato_id=contrato,
                                           config_ia=cfg, api_key=api_key, somente_sql=True)
                texto = resp.texto.strip().replace(",", ".")
                numero = float(texto) if re.fullmatch(r"\d+(?:\.\d+)?", texto) else None
                dados = resp.ferramentas_usadas[-1].resultado if resp.ferramentas_usadas else {}
                valores = dados.get("linhas", [])
                escalar = next(iter(valores[0].values())) if len(valores) == 1 and len(valores[0]) == 1 else None
                acertou_sql = isinstance(escalar, (float, int)) and round(escalar, 2) == esperado
                linhas.append(dict(modo=modo, pergunta=pergunta, esperado=esperado, resposta=numero,
                                    sql_correto=acertou_sql, acerto=acertou_sql and numero == esperado,
                                    custo_usd=custo_total(resp.chamadas), segundos=round(resp.segundos, 2)))
                progresso(len(linhas) / (2 * len(lista)))
    relatorio = dict(data=datetime.now(timezone.utc).isoformat(), config=asdict(atual), linhas=linhas)
    _escrever_json_atomico(RAIZ_PROJETO / f"avaliacao_ia_{contrato}.json", relatorio)


if __name__ == "__main__":
    for contrato in CONTRATOS_VALIDOS:
        print(contrato, conferir_gabarito(contrato))
