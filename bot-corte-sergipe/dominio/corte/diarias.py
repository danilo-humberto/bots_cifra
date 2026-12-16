"""Extrações acumulativas de Corte e Cadastro, isoladas pelo banco de cada contrato."""

import csv
import hashlib
import re
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO
from pathlib import Path
from typing import NamedTuple

import pandas as pd

from core.contratos import CONTRATO_CADASTRO, CONTRATO_CORTE, obter_contrato
from dominio.cadastro.cadastros_padrao import (
    MOTIVOS_IMPRODUTIVA_NAO_REMUNERADOS_CADASTRO,
    VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
)
from dominio.corte import banco as db

REGIONAIS = ("Norte", "Sul", "Metropolitana", "Sertaneja")
PRECOS_CADASTRO = {
    "valor_improdutiva_fallback": VALOR_IMPRODUTIVA_CADASTRO_PADRAO,
    "motivos_improdutiva_zerados": MOTIVOS_IMPRODUTIVA_NAO_REMUNERADOS_CADASTRO,
}


def sugerir_regional(nome: str) -> str | None:
    palavras = re.findall("[a-z]+", db.normalizar_chave_texto(Path(nome).stem))
    if "metropolitano" in palavras:
        palavras.append("metropolitana")
    candidatas = [r for r in REGIONAIS if r.lower() in palavras]
    return candidatas[0] if len(candidatas) == 1 else None


def ciclo_diario(dia: date) -> str:
    mes = dia if dia.day >= 10 else dia.replace(day=1) - timedelta(days=1)
    return mes.replace(day=10).strftime("%d/%m/%Y")


class VersaoDiaria(NamedTuple):
    versao: str
    quantidade: int
    concluidas: int
    assinatura: str


@dataclass
class Diaria:
    nome: str
    assinatura: str
    dia: date
    regional: str
    canceladas: int
    ordens: pd.DataFrame
    auxiliares: pd.DataFrame
    contrato_id: str = CONTRATO_CORTE

    @property
    def ciclo(self) -> str:
        return ciclo_diario(self.dia)

    @property
    def chave(self) -> tuple[date, str]:
        return (self.dia, self.regional)

    @property
    def concluidas(self) -> int:
        return int((self.ordens["_status_norm"] == "concluido").sum())


def _linhas_csv(conteudo: bytes) -> list[list[str]]:
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = conteudo.decode("cp1252")
    arquivo = StringIO(texto.lstrip("\r\n"), newline="")
    primeira = arquivo.readline().rstrip("\r\n")
    if not primeira:
        raise ValueError("CSV sem atividades.")
    diretiva = re.fullmatch(r"sep=([;,\t])", primeira, re.IGNORECASE)
    if diretiva:
        separador = diretiva.group(1)
    else:
        arquivo.seek(0)
        # Apenas o cabeçalho decide o formato. Coordenadas podem usar vírgula decimal.
        separador = max((";", ",", "\t"), key=primeira.count)
    leitor = csv.reader(arquivo, delimiter=separador, strict=True)
    linhas = []
    try:
        for linha in leitor:
            if not any(c.strip() for c in linha):
                continue
            if linhas and len(linha) != len(linhas[0]):
                raise ValueError(f"CSV com quantidade de colunas incorreta na linha {leitor.line_num}.")
            linhas.append(linha)
    except csv.Error as exc:
        raise ValueError(f"CSV inválido perto da linha {leitor.line_num}. Confira as aspas e o separador.") from exc
    if linhas and len(linhas[0]) == 1:
        raise ValueError("Use ponto e vírgula, vírgula ou tabulação para separar as colunas do CSV.")
    return linhas


def _ler_linhas(nome: str, conteudo: bytes) -> list[list]:
    extensao = Path(nome).suffix.lower()
    if extensao == ".csv":
        return _linhas_csv(conteudo)
    if extensao != ".xlsx":
        raise ValueError("Envie um arquivo .xlsx ou .csv.")
    try:
        wb = db._abrir_workbook_calamine(BytesIO(conteudo))
        if len(wb.sheet_names) != 1:
            raise ValueError
        return wb.get_sheet_by_index(0).to_python()
    except Exception as exc:
        raise ValueError("Envie um Excel válido com uma única aba de atividades.") from exc


def ler_diaria(nome: str, conteudo: bytes, regional: str, *, contrato_id: str = CONTRATO_CORTE) -> Diaria:
    if contrato_id not in (CONTRATO_CORTE, CONTRATO_CADASTRO):
        raise ValueError("Contrato sem importação diária de OS.")
    cadastro = contrato_id == CONTRATO_CADASTRO
    if regional not in REGIONAIS:
        raise ValueError("Selecione uma regional para cada arquivo.")
    linhas = _ler_linhas(nome, conteudo)
    if len(linhas) < 2:
        raise ValueError("Arquivo sem atividades.")
    cab = [db.normalizar_chave_texto(c) for c in linhas[0]]
    if cadastro:
        # Também aceita os cabeçalhos da base de medição do Cadastro.
        aliases = {
            "equipe": "recurso", "status atividade": "status da atividade",
            "tipo atividade": "tipo de atividade", "ordem servico": "ordem de servico",
            "descricao servico": "descricao do servico", "motivo da nao execucao": "motivo nao execucao",
        }
        cab = [aliases.get(c, c) for c in (campo.replace("_", " ") for campo in cab)]
        if cab.count("valor item") > 1:
            raise ValueError("Coluna Valor Item duplicada.")
    campos = ("recurso", "data", "status da atividade", "tipo de atividade",
              "ordem de servico", "descricao do servico")
    for campo in campos:
        if cab.count(campo) != 1:
            raise ValueError(f"Coluna ausente ou duplicada — {campo.title()}.")
    if "equipe" in cab:
        raise ValueError("Use apenas a coluna Recurso para identificar a equipe.")
    idx = {c: cab.index(c) for c in campos}
    mapa = db._mapear_cabecalho_fechamento(linhas[0])
    mapa[idx["recurso"]] = "equipe"
    # Valor Item é tratado à parte para diferenciar uma célula vazia de zero explícito.
    idx_valor = cab.index("valor item") if cadastro and "valor item" in cab else None
    precos = []
    permitidas = {"data", "equipe", "status_atividade", "tipo_atividade", "ordem_servico",
                  "descricao_servico", "cidade", "bairro", "inicio_fim", "inicio_sla", "fim_sla",
                  "duracao", "tempo_deslocamento", "coordenada_x", "coordenada_y"}
    mapa = {i: c for i, c in mapa.items() if c in permitidas}
    motivos = [cab.index(c) for c in ("motivo nao execucao padronizado", "motivo da nao execucao ser",
                                      "motivo nao execucao") if c in cab]
    dados = [[*mapa.values(), "motivo_nao_execucao", "origem", "ciclo"]]
    dia = None
    canceladas = 0
    for n, linha in enumerate(linhas[1:], 2):
        if not any(str(v or "").strip() for v in linha):
            continue
        data = db.parsear_data_excel(linha[idx["data"]])
        if not data or (dia and dia != data):
            raise ValueError(f"Linha {n} com data inválida ou diferente. Envie um dia por arquivo.")
        dia = data
        status = db.normalizar_chave_texto(linha[idx["status da atividade"]])
        if status in {"cancelado", "cancelada"}:
            canceladas += 1
            continue
        if status not in {"concluido", "nao concluido", "pendente", "em rota", "iniciado"}:
            raise ValueError(f"Status desconhecido na linha {n}.")
        tem_os = db._limpar_ordem_servico(linha[idx["ordem de servico"]]) is not None
        recurso = linha[idx["recurso"]]
        if cadastro and tem_os and not db._limpar_str(recurso):
            raise ValueError(f"Recurso vazio na linha {n}.")
        if not cadastro and not db.normalizar_codigo_equipe(recurso):
            raise ValueError(f"Recurso sem código na linha {n}.")
        if idx_valor is not None:
            bruto = linha[idx_valor]
            preco = None
            if tem_os and status in {"concluido", "nao concluido"} and db._limpar_str(bruto):
                try:
                    preco = db.parsear_decimal_br(bruto, casas=4)
                except InvalidOperation:
                    preco = None
                if preco is None or not 0 <= preco < 100_000_000:
                    raise ValueError(f"Valor Item inválido na linha {n}.")
            precos.append(preco)
        motivo = next((linha[i] for i in motivos if db._limpar_str(linha[i])), None)
        valores = [dia.isoformat() if c == "data" else linha[i] for i, c in mapa.items()]
        dados.append([*valores, motivo, regional, ciclo_diario(dia)])
    if dia is None:
        raise ValueError("Arquivo sem atividades.")
    if len(dados) == 1:
        df = pd.DataFrame(columns=db.COLUNAS_FECHAMENTO_COMPLETAS)
    else:
        df = db._processar_linhas_aba_fechamento(dados, "diaria")
        if idx_valor is not None:
            df["valor_item"] = precos
    auxiliares = df[df.ordem_servico.isna()].copy()
    ordens = df[df.ordem_servico.notna()].copy()
    if auxiliares.descricao_servico.notna().any():
        raise ValueError("Há serviços sem número de OS. Confira a exportação.")
    if ordens.descricao_servico.isna().any():
        raise ValueError("Há OS sem descrição de serviço.")
    return Diaria(nome, hashlib.sha256(conteudo).hexdigest(), dia, regional,
                  canceladas, ordens, auxiliares, contrato_id)


def _tem_diarias(con):
    return bool(con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='_corte_diarias'").fetchone())


def _conferir(con, lote):
    if not lote or len({d.chave for d in lote}) != len(lote):
        raise ValueError("Selecione apenas um arquivo por dia e regional.")
    if len({d.assinatura for d in lote}) != len(lote):
        raise ValueError("O mesmo arquivo foi selecionado mais de uma vez.")
    if len({d.contrato_id for d in lote}) != 1:
        raise ValueError("Envie arquivos de um único contrato por lote.")
    outro = CONTRATO_CORTE if lote[0].contrato_id == CONTRATO_CADASTRO else CONTRATO_CADASTRO
    if con.execute("SELECT current_database()").fetchone()[0] == obter_contrato(outro).caminho_banco.stem:
        raise ValueError("O contrato do lote não corresponde ao banco de destino.")
    estados = []
    existente = _tem_diarias(con)
    for d in lote:
        # Uma linha sem vínculo com o lote diário pertence ao fechamento oficial.
        if db.ciclo_aprovado(con, d.ciclo):
            raise ValueError(f"Ciclo {d.ciclo} com fechamento oficial. Importação diária bloqueada.")
        diaria = """AND NOT EXISTS (SELECT 1 FROM _corte_diarias AS d
                    WHERE d.versao=f._aba_origem AND d.dia=f._data_atividade
                    AND d.regional=f.origem)""" if existente else ""
        if con.execute(f"""SELECT 1 FROM fechamento f WHERE (f.ciclo=? OR f._data_atividade=?)
                          {diaria} LIMIT 1""", [d.ciclo, d.dia]).fetchone():
            raise ValueError(f"Ciclo {d.ciclo} com fechamento oficial. Importação diária bloqueada.")
        anterior = None
        if existente:
            anterior = con.execute("""SELECT versao, quantidade, concluidas, assinatura
                FROM _corte_diarias WHERE dia=? AND regional=?""", d.chave).fetchone()
            if con.execute("""SELECT 1 FROM _corte_diarias WHERE assinatura=? AND regional<>?""",
                           [d.assinatura, d.regional]).fetchone():
                raise ValueError("Este arquivo já está em outra regional. Confira a seleção.")
        estados.append(VersaoDiaria(*anterior) if anterior else None)
    return estados


def conferir_lote(caminho: Path, lote: list[Diaria]) -> list[VersaoDiaria | None]:
    with db._usar_conexao(caminho) as con:
        return _conferir(con, lote)


class PreviaFinanceira(NamedTuple):
    valor: Decimal
    sem_preco: int


def prever_faturamento_cadastro(caminho, lote, estados) -> list[PreviaFinanceira]:
    """Para arquivos mantidos, mostrar os preços já gravados, mesmo após reajustes."""
    valor_sql, params = db._sql_valor_fechamento(**PRECOS_CADASTRO)
    resultados = []
    with db._usar_conexao(caminho) as con:
        for d, anterior in zip(lote, estados, strict=True):
            if d.contrato_id != CONTRATO_CADASTRO:
                raise ValueError("A prévia financeira é exclusiva do Cadastro.")
            if anterior and anterior.assinatura == d.assinatura:
                valor, faltantes = con.execute(f"""
                    SELECT SUM(valor_final), COUNT(*) FILTER (WHERE valor_final IS NULL)
                    FROM {db.VIEW_ENRIQUECIDA} WHERE aba_origem=?
                """, [anterior.versao]).fetchall()[0]
            elif d.ordens.empty:
                valor, faltantes = 0, 0
            else:
                con.register("_previa_cadastro", d.ordens)
                try:
                    valor, faltantes = con.execute(f"""
                        SELECT SUM(valor), COUNT(*) FILTER (WHERE valor IS NULL)
                        FROM (SELECT {valor_sql} AS valor FROM _previa_cadastro t
                              LEFT JOIN servicos_valores sv ON t._descricao_servico_norm=sv.descricao_servico_norm)
                    """, params).fetchall()[0]
                finally:
                    con.unregister("_previa_cadastro")
            resultados.append(PreviaFinanceira(valor or Decimal(0), faltantes))
    return resultados


def importar_lote(caminho: Path, lote: list[Diaria], estados: list[VersaoDiaria | None],
                  *, previa: list[PreviaFinanceira] | None = None) -> None:
    """Confere novamente dentro da transação para rejeitar prévias desatualizadas."""
    with db._usar_conexao(caminho, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            if _conferir(con, lote) != estados:
                raise ValueError("A base mudou desde a prévia. Confira novamente.")
            if previa is not None and prever_faturamento_cadastro(con, lote, estados) != previa:
                raise ValueError("O faturamento mudou desde a prévia. Confira os valores novamente.")
            con.execute("""CREATE TABLE IF NOT EXISTS _corte_diarias (
                dia DATE, regional VARCHAR, ciclo VARCHAR, versao VARCHAR, assinatura VARCHAR UNIQUE,
                quantidade INTEGER, concluidas INTEGER, PRIMARY KEY (dia, regional))""")
            con.execute("""CREATE TABLE IF NOT EXISTS _corte_auxiliares (
                dia DATE, regional VARCHAR, ciclo VARCHAR, codigo VARCHAR, recurso VARCHAR,
                atividade VARCHAR, situacao VARCHAR, horario VARCHAR, duracao VARCHAR)""")
            for d, anterior in zip(lote, estados):
                if anterior and anterior.assinatura == d.assinatura:
                    continue
                inicio = time.perf_counter()
                if anterior:
                    con.execute("DELETE FROM fechamento WHERE _aba_origem=? AND _data_atividade=? AND origem=?",
                                [anterior.versao, *d.chave])
                    con.execute("DELETE FROM _corte_auxiliares WHERE dia=? AND regional=?", d.chave)
                versao = "diaria-" + uuid.uuid4().hex
                con.execute("""INSERT INTO _corte_diarias VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT (dia, regional) DO UPDATE SET versao=excluded.versao,
                    assinatura=excluded.assinatura, quantidade=excluded.quantidade,
                    concluidas=excluded.concluidas""",
                            [*d.chave, d.ciclo, versao, d.assinatura, len(d.ordens), d.concluidas])
                regras = PRECOS_CADASTRO if d.contrato_id == CONTRATO_CADASTRO else {}
                db._inserir_fechamento(con, d.ordens.assign(_aba_origem=versao), **regras)
                if not d.auxiliares.empty:
                    con.register("_aux", d.auxiliares)
                    con.execute("""INSERT INTO _corte_auxiliares SELECT _data_atividade, origem,
                        ciclo, _codigo_equipe_norm, equipe, tipo_atividade, status_atividade,
                        inicio_fim, duracao FROM _aux""")
                    con.unregister("_aux")
                db._registrar_carga(con, tabela_destino="fechamento", arquivo_origem=d.nome,
                                    aba_origem=d.regional, ciclo_referencia=d.ciclo,
                                    total_linhas=len(d.ordens), duracao_segundos=time.perf_counter()-inicio)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


def consultar_auxiliares(caminho, ciclo=None):
    with db._usar_conexao(caminho) as con:
        if not _tem_diarias(con):
            return pd.DataFrame()
        return con.execute("""SELECT a.dia AS Data, a.regional AS Regional,
            COALESCE(e.colaborador, a.recurso) AS Equipe, e.tipo_veiculo AS Veiculo,
            a.atividade AS Atividade, a.situacao AS Status, a.horario AS Horario, a.duracao AS Duracao
            FROM _corte_auxiliares a LEFT JOIN equipes e ON e.codigo_equipe_norm=a.codigo
            WHERE (? IS NULL OR a.ciclo=?) ORDER BY a.dia DESC, a.regional, Equipe, a.horario""",
            [ciclo, ciclo]).df()
