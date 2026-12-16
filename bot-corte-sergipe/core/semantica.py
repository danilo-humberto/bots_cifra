"""Regras de negócio para instruções, validação de consultas e gráficos."""

import re
from datetime import date, timedelta

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from core.contratos import CONTRATO_CADASTRO, CONTRATO_FTE
from core.dados import normalizar_chave_texto


def dicionario(contrato: str) -> dict[str, str]:
    fte = contrato == CONTRATO_FTE
    campos = {
        "regional": "regional" if fte else "origem",
        "município do atendimento": "municipio" if fte else "cidade",
        "operador": "agente_oficial" if fte else "nome_equipe",
        "dia": "data_visita" if fte else "data_atividade",
        "hoje e ontem": "datas locais de Sergipe, sem substituir pelo último dia com registros",
    }
    if fte:
        campos.update({
            "visitas": "COUNT(*) na vw_visitas_fte_enriquecida",
            "vendas": "classificacao = 'VENDAS'",
            "conversão": "100 * vendas / NULLIF(total de visitas, 0)",
            "meta": "visitas por agente, proporcional por equipe e regional",
            "horário": "hora_str ou ts_ordem",
            "indisponíveis": "faturamento, veículo, SLA e ciclo de OS",
        })
    else:
        campos.update({
            "veículo": "tipo_veiculo",
            "produção realizada": "status_norm = 'concluido', contar ordem_servico distinta por padrão",
            "improdutivas": "status_norm = 'nao concluido'",
            "demanda distribuída": "todas as OS válidas, inclusive pendente, iniciado e em rota",
            "efetividade": "100 * concluídas / NULLIF(concluídas + não concluídas, 0)",
            "faturamento": "SUM(valor_final) incluindo visitas improdutivas remuneradas",
            "meta": "faturamento em R$" if contrato == CONTRATO_CADASTRO else "quantidade de OS concluídas",
            "ciclo": "dia 10 até dia 9 do mês seguinte",
            "até um horário": "fim_execucao_ts para encerradas. Não inferir estados passados de uma extração atual",
        })
    return campos


def instrucoes(contrato):
    return "\nDicionário operacional obrigatório\n" + "\n".join(
        f"- {k} = {v}" for k, v in dicionario(contrato).items()
    )


def dimensao_pedida(texto):
    regional = r"(?:regiona(?:l|is)|regiao|regioes)"
    cidade = r"(?:cidades?|municipios?)"
    for padrao, nome in ((cidade, "município do atendimento"), (regional, "regional")):
        if re.search(rf"\b(?:por|cada|qual|quais|entre|ranking de|comparar|compare) (?:a |o |as |os )?{padrao}\b", texto):
            return nome
    return None


def _colunas(no):
    return {c.name.lower() for c in no.find_all(exp.Column)}


def _agrupadas(arvore):
    campos = set()
    for select in arvore.find_all(exp.Select):
        grupo = select.args.get("group")
        if not grupo:
            continue
        aliases = {x.alias.lower(): x for x in select.expressions if x.alias}
        for expr in grupo.expressions:
            if expr.is_int and 1 <= int(expr.this) <= len(select.expressions):
                expr = select.expressions[int(expr.this) - 1]
            elif isinstance(expr, exp.Column) and expr.name.lower() in aliases:
                expr = aliases[expr.name.lower()]
            campos.update(_colunas(expr))
    return campos


def divergencia_sql(pergunta: str, sql: str, contrato: str, hoje: date, *, vendas_apuradas=False) -> str | None:
    """Verifica intenção após a barreira de segurança. Nunca executa SQL."""
    texto = normalizar_chave_texto(pergunta)
    campos = dicionario(contrato)
    try:
        arvore = sqlglot.parse_one(sql, read="duckdb")
    except (SqlglotError, RecursionError):
        return "Simplifique a consulta para validar as regras de negócio."
    colunas = _colunas(arvore)
    dimensao = dimensao_pedida(texto)
    if dimensao and campos[dimensao] not in _agrupadas(arvore):
        return f"A pergunta pede {dimensao}. Agrupe por {campos[dimensao]}."
    filtros = list(arvore.find_all(exp.Where))
    atributos = set().union(*(_colunas(f) for f in filtros))
    fte = contrato == CONTRATO_FTE
    literais = {normalizar_chave_texto(v.this) for v in arvore.find_all(exp.Literal) if v.is_string}
    regiao = re.search(r"\b(?:regional|regiao) (norte|sul|metropolitana|sertaneja)\b", texto)
    if regiao:
        valores = {normalizar_chave_texto(v.this).strip("%") for f in filtros
                   for v in f.find_all(exp.Literal) if v.is_string}
        if campos["regional"] not in atributos or not any(regiao[1] in v for v in valores):
            return f"Filtre {campos['regional']} pela regional {regiao[1]}."
    if re.search(r"\bhoje\b|\bontem\b", texto):
        datas = {"data_visita", "data_iso", "ts_ordem"} if fte else {"data_atividade", "fim_execucao_ts"}
        if not atributos & datas:
            return f"Filtre {campos['dia']} pelo dia solicitado."
        if not ("hoje" in texto and "ontem" in texto):
            dia = hoje - timedelta(days=int("ontem" in texto))
            datas_filtro = {v.this for f in filtros for v in f.find_all(exp.Literal)
                            if v.is_string and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.this)}
            if datas_filtro and dia.isoformat() not in datas_filtro:
                return f"Use a data solicitada {dia.isoformat()}."
            if not datas_filtro and not any(f.find(exp.CurrentDate) for f in filtros):
                return f"Use uma data explícita para o recorte solicitado, {dia.isoformat()}."
            if not datas_filtro and "ontem" in texto:
                return f"Para ontem use a data explícita {dia.isoformat()}."
    if fte:
        if (not vendas_apuradas and re.search(r"\b(vendas?|conversao)\b", texto)
                and "eh_venda" not in colunas and not ("classificacao" in colunas and "vendas" in literais)):
            return "Use classificacao = 'VENDAS' ou eh_venda para contar vendas."
    else:
        if re.search(r"\b(faturamento|faturou|faturado|receita)\b", texto) and "valor_final" not in colunas:
            return "Use valor_final para calcular o faturamento."
        if re.search(r"\b(produziu|concluidas?|realizadas?)\b", texto) and not colunas & {"status_norm", "status_atividade"}:
            return "Filtre ou agregue por status_norm para distinguir conclusões de outras atividades."
        if re.search(r"\b(nao concluidas?|improdutivas?)\b", texto) and "nao concluido" not in literais:
            return "Use status_norm = 'nao concluido' para improdutivas."
        if (re.search(r"\b(produziu|concluidas?|realizadas?)\b", re.sub(r"nao concluidas?", "", texto))
                and "concluido" not in literais and "status_norm" not in _agrupadas(arvore)):
            return "Use status_norm = 'concluido' para as OS realizadas."
        if re.search(r"\bate (?:as )?\d{1,2}[:h]", texto) and "fim_execucao_ts" not in atributos and "concluid" in texto:
            return "Filtre o horário das conclusões com fim_execucao_ts."
    return None
