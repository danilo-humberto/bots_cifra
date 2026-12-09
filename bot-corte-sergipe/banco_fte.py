"""Motor de dados e ingestão isolado do contrato FTE & Recadastro (DuckDB).

Responsabilidades:
- Gerenciar o banco DuckDB isolado `producao_fte_recadastro.duckdb` via migration
  `migrations/fte/001_schema_fte.sql`.
- Pré-popular os 108 agentes oficiais, 23 equipes, 3 regionais e 5 aliases do
  `PAINEL FTE - ATUALIZADO METRO.html`.
- Ler múltiplos arquivos CSV (`;` UTF-8 / ISO-8859-1) e Excel (`.xlsx`/`.xls`),
  aplicando coalescência automática dos 3 blocos de formulário empilhados e
  classificação 100% idêntica ao painel HTML (`VENDAS`, `AUSENTE`, `RECUSA`,
  `FRAUDE`, `OUTROS`).
- Realizar carga incremental idempotente com deduplicação por `NRVISITA`
  (ou chave composta quando `NRVISITA` vier vazio) e CRUD completo de agentes/aliases.
- Garantir blindagem estrita de LGPD nas views e exportações consolidadas.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Iterator, Sequence

import duckdb
import pandas as pd
from python_calamine import CalamineWorkbook

from agentes_fte_padrao import AGENTES_FTE_PADRAO

RAIZ_PROJETO: Path = Path(__file__).resolve().parent
BANCO_FTE_PADRAO_PATH: Path = RAIZ_PROJETO / "producao_fte_recadastro.duckdb"
MIGRATIONS_FTE_DIR: Path = RAIZ_PROJETO / "migrations" / "fte"
MIGRATION_FTE_001_PATH: Path = MIGRATIONS_FTE_DIR / "001_schema_fte.sql"

TABELA_VISITAS_FTE: str = "visitas_fte"
TABELA_AGENTES_FTE: str = "agentes_fte"
TABELA_ALIASES_FTE: str = "agentes_fte_aliases"
TABELA_ARQUIVOS_FTE: str = "arquivos_carga_fte"
TABELA_METADADOS_FTE: str = "_metadados_carga"
VIEW_VISITAS_FTE: str = "vw_visitas_fte_enriquecida"
VIEW_FORA_LISTA_FTE: str = "vw_agentes_fte_fora_lista"

CLASSIFICACOES_FTE: tuple[str, ...] = ("VENDAS", "AUSENTE", "RECUSA", "FRAUDE", "OUTROS")

# Colunas pessoais/sensíveis que permanecem estritamente locais na tabela `visitas_fte`
# e NUNCA podem aparecer em `vw_visitas_fte_enriquecida`, `vw_agentes_fte_fora_lista`
# ou exportações LGPD-safe.
COLUNAS_LGPD_FTE_BLOQUEADAS: frozenset[str] = frozenset(
    {
        "ligacao",
        "latitude",
        "longitude",
        "_lat_norm",
        "_lon_norm",
        "morador_cpf_cnpj_sl_rec",
        "nome_morador_sl_rec",
        "nome_mae_sl_rec",
        "nome_pai_sl_rec",
        "data_nascimento_sl_rec",
        "telefone_celular_sl_rec",
        "email_sl_rec",
        "endereco_base",
        "cmr_clas_endereco",
        "endereco_sl_rec",
        "endereco_coalescido",
        "num_imovel_base",
        "cmr_clas_num_imovel",
        "num_imovel_sl_rec",
        "complemento_base",
        "cmr_clas_complemento",
        "complemento_sl_rec",
        "cep_base",
        "cep_sl_rec",
        "num_hidrometro_base",
        "cmr_clas_num_hidrometro",
        "observacao_base",
        "cmr_clas_observacao",
        "observacao_sl_rec",
    }
)

_DIAS_SEMANA_PT: tuple[str, ...] = (
    "Segunda",
    "Terça",
    "Quarta",
    "Quinta",
    "Sexta",
    "Sábado",
    "Domingo",
)

_VALORES_NULOS_TEXTO: frozenset[str] = frozenset({"", "nan", "none", "null", "nat"})

_COLUNAS_INSERT_VISITAS: tuple[str, ...] = (
    "id_registro",
    "id_arquivo",
    "nr_visita",
    "nr_visita_original",
    "_chave_dedup",
    "agente",
    "_agente_norm",
    "situacao",
    "fase",
    "data_hora_fim",
    "_data_visita",
    "_data_iso",
    "_hora_str",
    "_hora_cheia",
    "_minuto_key",
    "_segundos_dia",
    "_dia_semana",
    "_ts_ordem",
    "tipo_apontamento_base",
    "tipo_apontamento_sl_rec",
    "tipo_apontamento_detalhado",
    "classificacao",
    "fraude_constatada",
    "municipio_base",
    "cmr_clas_municipio",
    "municipio_sl_rec",
    "municipio",
    "_municipio_norm",
    "bairro_base",
    "cmr_clas_bairro",
    "bairro_sl_rec",
    "bairro",
    "estado",
    "sit_imovel_base",
    "cmr_clas_sit_imovel",
    "sit_imovel_sl_rec",
    "sit_imovel",
    "categoria_principal",
    "qtd_economias",
    "fonte_agua_propria",
    "caixa_inspecao",
    "possui_caixa_inspecao",
    "matricula",
    "possui_hidrometro",
    "sit_hidrometro",
    "abrigo_hidrometro",
    "posicao_instal_hidrometro",
    "sp_alvo_supressao",
    "qualifica_entrevistado",
    "tipo_domicilio",
    "tipo_area",
    "possui_caixa_correio",
    "num_sala_quarto_leito",
    "num_banheiro",
    "num_moradores",
    "negociacao",
    "parcelamento",
    "_possui_gps",
    "ligacao",
    "latitude",
    "longitude",
    "_lat_norm",
    "_lon_norm",
    "morador_cpf_cnpj_sl_rec",
    "nome_morador_sl_rec",
    "nome_mae_sl_rec",
    "nome_pai_sl_rec",
    "data_nascimento_sl_rec",
    "telefone_celular_sl_rec",
    "email_sl_rec",
    "endereco_base",
    "cmr_clas_endereco",
    "endereco_sl_rec",
    "endereco_coalescido",
    "num_imovel_base",
    "cmr_clas_num_imovel",
    "num_imovel_sl_rec",
    "complemento_base",
    "cmr_clas_complemento",
    "complemento_sl_rec",
    "cep_base",
    "cep_sl_rec",
    "num_hidrometro_base",
    "cmr_clas_num_hidrometro",
    "observacao_base",
    "cmr_clas_observacao",
    "observacao_sl_rec",
)


# -----------------------------------------------------------------------------
# Normalização, Parsing e Classificação (Fidelidade 100% ao HTML)
# -----------------------------------------------------------------------------
def normalizar_nome_fte(texto: Any) -> str:
    """Equivalente Python exato de `normalizarNome` do HTML FTE."""
    if texto is None:
        return ""
    if isinstance(texto, float) and pd.isna(texto):
        return ""
    s = unicodedata.normalize("NFD", str(texto))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s).strip().upper()
    return s


def _normalizar_chave_coluna(nome: Any) -> str:
    """Normaliza nome de coluna preservando apenas letras/dígitos/espaços para casar cabeçalhos."""
    texto = normalizar_nome_fte(nome)
    texto = re.sub(r"[^A-Z0-9]+", " ", texto).strip()
    return texto


def _limpar_texto(valor: Any) -> str:
    """Converte valor de célula em string limpa, removendo `.0` de inteiros vindos do Excel."""
    if valor is None:
        return ""
    if isinstance(valor, float) and pd.isna(valor):
        return ""
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        if valor.is_integer():
            return str(int(valor))
        return str(valor).strip()
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")

    s = str(valor).strip()
    if s.casefold() in _VALORES_NULOS_TEXTO:
        return ""
    if re.fullmatch(r"-?\d+\.0+", s):
        return s.split(".", 1)[0]
    return s


def _coalescer(*valores: str) -> str:
    """Retorna o primeiro valor textual não vazio."""
    for v in valores:
        if v and v.strip():
            return v.strip()
    return ""


def classificar_registro_fte(tipo_apontamento_base: Any, situacao: Any) -> str:
    """Classifica o registro usando regra 100% idêntica a `classificarRegistro` do HTML.

    IMPORTANTE: `tipo_apontamento_base` deve ser o campo base `tipoApontamento` (sem
    coalescer com `tipoApontamento_Sl_rec`), pois no relatório oficial os registros de
    `SE LIGA - RECADASTRO` têm `tipoApontamento` vazio e `tipoApontamento_Sl_rec`
    preenchido (ex.: 'Ligação Nova' / 'Ativação Comercial').
    """
    norm_tipo = normalizar_nome_fte(tipo_apontamento_base)
    norm_sit = normalizar_nome_fte(situacao)

    if "FRAUDE" in norm_tipo or "FRAUDE" in norm_sit:
        return "FRAUDE"
    if norm_tipo == "CLIENTE AUSENTE" or (norm_tipo == "" and norm_sit == "CLIENTE AUSENTE"):
        return "AUSENTE"
    if norm_tipo == "RECUSA" or (norm_tipo == "" and norm_sit == "RECUSA"):
        return "RECUSA"
    if norm_tipo == "" and (
        "SE LIGA - RECADASTRO" in norm_sit or "SE LIGA-RECADASTRAR" in norm_sit
    ):
        return "VENDAS"
    return "OUTROS"


def extrair_data_iso_fte(data_hora_str: Any) -> str:
    """Extrai data ISO `YYYY-MM-DD` de `DATAHORAFIM`, aceitando BR e ISO."""
    s = _limpar_texto(data_hora_str)
    if not s:
        return ""
    m = re.search(r"(\d{2})[/\-](\d{2})[/\-](\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.search(r"(\d{4})[/\-](\d{2})[/\-](\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""


def _parsear_date_iso(data_iso: str) -> date | None:
    if not data_iso:
        return None
    try:
        return datetime.strptime(data_iso, "%Y-%m-%d").date()
    except ValueError:
        return None


def extrair_horario_fte(data_hora_str: Any) -> dict[str, Any] | None:
    """Extrai horário em segundos e chave HH:MM de `DATAHORAFIM`."""
    s = _limpar_texto(data_hora_str)
    if not s:
        return None
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})", s)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    ss = int(m.group(3))
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        return None
    hh_s = f"{hh:02d}"
    mm_s = f"{mm:02d}"
    ss_s = f"{ss:02d}"
    return {
        "hora_str": f"{hh_s}:{mm_s}:{ss_s}",
        "hora_cheia": hh,
        "minuto_key": f"{hh_s}:{mm_s}",
        "segundos_dia": hh * 3600 + mm * 60 + ss,
    }


def formatar_coordenada_fte(val: Any) -> float | None:
    """Equivalente Python de `formatCoordinates` do HTML FTE."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip()
    if not s or s in {"0", "0.0", "0,0"}:
        return None

    sep_matches = re.findall(r"[.,]", s)
    if len(sep_matches) == 1:
        try:
            dec = float(s.replace(",", "."))
            if dec != 0 and 1 <= abs(dec) <= 75:
                return dec
        except ValueError:
            pass

    clean = re.sub(r"[.,\s]", "", s)
    if not clean or clean in {"0", "-0"}:
        return None

    sign = "-" if clean.startswith("-") else ""
    digits = re.sub(r"^[+-]", "", clean)
    if not re.fullmatch(r"\d+", digits) or int(digits) == 0:
        return None

    int_len = 1 if digits[0] in {"7", "8", "9"} else 2
    if len(digits) > int_len:
        return float(f"{sign}{digits[:int_len]}.{digits[int_len:]}")
    return float(f"{sign}{digits}")


def coordenada_valida_fte(lat: float | None, lon: float | None) -> bool:
    """Equivalente Python de `isValidCoord` do HTML FTE (Brasil / Sergipe)."""
    return (
        lat is not None
        and lon is not None
        and lat != 0
        and lon != 0
        and -35.0 <= lat <= 6.0
        and -75.0 <= lon <= -30.0
    )


# -----------------------------------------------------------------------------
# Mapeamento de Colunas e Leitura Multi-CSV / Excel
# -----------------------------------------------------------------------------
_ESPEC_COLUNAS_FTE: dict[str, tuple[str, ...]] = {
    "nr_visita": ("NRVISITA", "nrvisita", "nr visita", "visita", "NR_VISITA"),
    "nr_visita_original": ("NRVISITAORIGINAL", "nr visita original", "NR_VISITA_ORIGINAL"),
    "agente": ("AGENTE", "agente", "nomeAgente", "usuario", "nome"),
    "situacao": ("SITUACAO", "situacao", "status"),
    "fase": ("FASE", "fase"),
    "ligacao": ("LIGACAO", "ligacao", "ligação"),
    "lat": ("LATITUDE", "latitude", "lat"),
    "lng": ("LONGITUDE", "longitude", "lng", "lon"),
    "data_hora": ("DATAHORAFIM", "datahorafim", "data hora fim", "DATA_HORA_FIM", "DATAHORA", "data"),
    "tipo_base": ("tipoApontamento", "tipo_apontamento", "apontamento", "TIPO"),
    "tipo_sl_rec": ("tipoApontamento_Sl_rec",),
    "fraude_constatada": ("fraudeConstatada",),
    "estado": ("estado",),
    "municipio_base": ("municipio", "cidade", "MUNICIPIO"),
    "cmr_clas_municipio": ("cmrClas_municipio",),
    "municipio_sl_rec": ("municipio_Sl_rec",),
    "bairro_base": ("bairro", "BAIRRO"),
    "cmr_clas_bairro": ("cmrClas_Bairro",),
    "bairro_sl_rec": ("bairro_Sl_rec",),
    "sit_imovel_base": ("sitImovel",),
    "cmr_clas_sit_imovel": ("cmrClas_sitImovel",),
    "sit_imovel_sl_rec": ("sitImovel_Sl_rec",),
    "categoria_principal_sl_rec": ("categoriaPrincipal_Sl_rec",),
    "cmr_clas_categoria_principal": ("cmrClas_categoriaPrincipal",),
    "qntd_economias_sl_rec": ("qntdEconomias_Sl_rec",),
    "cmr_clas_qtd_economias": ("cmrClas_qtdEconomias",),
    "fonte_agua_propria_base": ("fonteAguaPropria",),
    "cmr_clas_fonte_agua_propria": ("cmrClas_fonteAguaPropria",),
    "fon_agua_proria_sl_rec": ("fonAguaProria_Sl_rec", "fonteAguaPropria_Sl_rec"),
    "caixa_inspecao_base": ("caixaInspecao",),
    "caixa_inspecao_sl_rec": ("caixaInspecao_Sl_rec",),
    "possui_caixa_inspecao": ("possuiCaixaInspecao",),
    "matricula": ("matricula",),
    "possui_hidrometro": ("possuiHidrometro",),
    "sit_hidrometro": ("sitHidrometro",),
    "abrigo_hidrometro": ("abrigoHidrometro",),
    "posicao_instal_hidrometro": ("posicaoInstalHidrometro",),
    "sp_alvo_supressao": ("sp_AlvoSupressao",),
    "qualifica_entrevistado": ("qualificaEntrevistado_Sl_rec",),
    "tipo_domicilio": ("tipoDomocilio_Sl_rec", "tipoDomicilio_Sl_rec"),
    "tipo_area": ("tipoArea_Sl_rec",),
    "possui_caixa_correio": ("possuiCaixaCorreio_Sl_rec",),
    "num_sala_quarto_leito": ("numSalaQuartoLeito_Sl_rec",),
    "num_banheiro": ("numBanheiro_Sl_rec",),
    "num_moradores": ("numMoradores_Sl_rec",),
    "negociacao": ("negociacao_Sl_rec",),
    "parcelamento": ("parcelamento_Sl_rec",),
    # Colunas sensíveis locais (LGPD)
    "morador_cpf_cnpj_sl_rec": ("moradorCpfCnpj_Sl_rec",),
    "nome_morador_sl_rec": ("nomeMorador_Sl_rec",),
    "nome_mae_sl_rec": ("nomeMae_Sl_rec",),
    "nome_pai_sl_rec": ("nomePai_Sl_rec",),
    "data_nascimento_sl_rec": ("dataNascimento_Sl_rec",),
    "telefone_celular_sl_rec": ("telefoneCelular_Sl_rec",),
    "email_sl_rec": ("email_Sl_rec",),
    "endereco_base": ("endereco", "ENDERECO", "logradouro"),
    "cmr_clas_endereco": ("cmrClas_endereco",),
    "endereco_sl_rec": ("endereco_Sl_rec",),
    "num_imovel_base": ("numImovel",),
    "cmr_clas_num_imovel": ("cmrClas_´numImovel", "cmrClas_numImovel"),
    "num_imovel_sl_rec": ("numImovel_Sl_rec",),
    "complemento_base": ("complemento",),
    "cmr_clas_complemento": ("cmrClas_complemento",),
    "complemento_sl_rec": ("complemento_Sl_rec",),
    "cep_base": ("cep",),
    "cep_sl_rec": ("cep_Sl_rec",),
    "num_hidrometro_base": ("numHidrometro",),
    "cmr_clas_num_hidrometro": ("cmrClas_numHidrometro",),
    "observacao_base": ("observacao", "OBSERVACAO", "OBS", "DETALHE"),
    "cmr_clas_observacao": ("cmrClas_observacao",),
    "observacao_sl_rec": ("observacao_Sl_rec",),
}


def resolver_colunas_fte(cabecalhos: Sequence[str]) -> dict[str, str | None]:
    """Resolve mapeamento tolerante de colunas de CSV/Excel para os campos canônicos FTE."""
    mapa_norm: dict[str, str] = {}
    for col in cabecalhos:
        col_str = str(col or "").strip()
        if not col_str:
            continue
        chave = _normalizar_chave_coluna(col_str)
        if chave and chave not in mapa_norm:
            mapa_norm[chave] = col_str

    resultado: dict[str, str | None] = {}
    for campo, candidatas in _ESPEC_COLUNAS_FTE.items():
        encontrada: str | None = None
        for cand in candidatas:
            chave_cand = _normalizar_chave_coluna(cand)
            if chave_cand in mapa_norm:
                encontrada = mapa_norm[chave_cand]
                break
        resultado[campo] = encontrada
    return resultado


def detectar_encoding_csv(conteudo: bytes) -> tuple[str, str]:
    """Detecta encoding de CSV testando UTF-8 (com/sem BOM) e caindo para ISO-8859-1."""
    if conteudo.startswith(b"\xef\xbb\xbf"):
        try:
            return conteudo.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass
    try:
        return conteudo.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return conteudo.decode("iso-8859-1", errors="replace"), "iso-8859-1"


def detectar_delimitador_csv(texto: str) -> str:
    """Detecta delimitador CSV priorizando `;` (padrão dos relatórios de Recadastro)."""
    primeira_linha = ""
    for linha in texto.splitlines():
        if linha.strip():
            primeira_linha = linha
            break
    if not primeira_linha:
        return ";"
    cont_pv = primeira_linha.count(";")
    cont_virg = primeira_linha.count(",")
    cont_tab = primeira_linha.count("\t")
    if cont_pv >= cont_virg and cont_pv >= cont_tab and cont_pv > 0:
        return ";"
    if cont_tab > cont_virg and cont_tab > 0:
        return "\t"
    return "," if cont_virg > 0 else ";"


def _ler_conteudo_arquivo(fonte: Path | str | bytes | Any, nome_arquivo: str | None = None) -> tuple[bytes, str]:
    if isinstance(fonte, (str, Path)):
        caminho = Path(fonte)
        return caminho.read_bytes(), nome_arquivo or caminho.name
    if isinstance(fonte, (bytes, bytearray)):
        return bytes(fonte), nome_arquivo or "upload.csv"
    # File-like / UploadedFile
    nome = nome_arquivo or getattr(fonte, "name", None) or "upload.csv"
    if hasattr(fonte, "getvalue"):
        return bytes(fonte.getvalue()), str(nome)
    pos = fonte.tell() if hasattr(fonte, "tell") else None
    if hasattr(fonte, "seek"):
        fonte.seek(0)
    conteudo = fonte.read()
    if pos is not None and hasattr(fonte, "seek"):
        fonte.seek(pos)
    if isinstance(conteudo, str):
        return conteudo.encode("utf-8"), str(nome)
    return bytes(conteudo), str(nome)


def _ler_linhas_csv(conteudo: bytes) -> tuple[list[str], list[dict[str, Any]], str]:
    texto, encoding = detectar_encoding_csv(conteudo)
    delimitador = detectar_delimitador_csv(texto)
    leitor = csv.reader(io.StringIO(texto, newline=""), delimiter=delimitador)
    bruto = list(leitor)
    if not bruto:
        return [], [], encoding

    cabecalho_raw = [str(c).strip() for c in bruto[0]]
    # Remove colunas finais vazias geradas por `;` extra no final da linha
    indices_validos = [i for i, c in enumerate(cabecalho_raw) if c]
    cabecalho = [cabecalho_raw[i] for i in indices_validos]

    linhas: list[dict[str, Any]] = []
    for row in bruto[1:]:
        if not any(str(c).strip() for c in row):
            continue
        registro: dict[str, Any] = {}
        for idx in indices_validos:
            registro[cabecalho_raw[idx]] = row[idx] if idx < len(row) else ""
        linhas.append(registro)

    return cabecalho, linhas, encoding


def _ler_linhas_excel(conteudo: bytes, nome_arquivo: str) -> tuple[list[str], list[dict[str, Any]], str]:
    try:
        wb = CalamineWorkbook.from_filelike(BytesIO(conteudo))
        aba = wb.sheet_names[0]
        dados = wb.get_sheet_by_name(aba).to_python()
        if not dados:
            return [], [], "excel-calamine"
        cabecalho_raw = [str(c or "").strip() for c in dados[0]]
        indices_validos = [i for i, c in enumerate(cabecalho_raw) if c]
        cabecalho = [cabecalho_raw[i] for i in indices_validos]
        linhas: list[dict[str, Any]] = []
        for row in dados[1:]:
            if not any(v is not None and str(v).strip() for v in row):
                continue
            registro = {
                cabecalho_raw[idx]: (row[idx] if idx < len(row) else "")
                for idx in indices_validos
            }
            linhas.append(registro)
        return cabecalho, linhas, "excel-calamine"
    except Exception:
        df = pd.read_excel(BytesIO(conteudo), dtype=object)
        cabecalho = [str(c).strip() for c in df.columns if str(c).strip()]
        df = df[cabecalho]
        return cabecalho, df.to_dict(orient="records"), "excel-pandas"


def _extrair_registro_visita(
    row: dict[str, Any],
    cols: dict[str, str | None],
    id_arquivo: str,
) -> dict[str, Any] | None:
    def get(campo: str) -> str:
        col_nome = cols.get(campo)
        if not col_nome:
            return ""
        return _limpar_texto(row.get(col_nome))

    agente = get("agente")
    if not agente:
        return None

    agente_norm = normalizar_nome_fte(agente)
    nr_visita_original = get("nr_visita")
    nr_visita = nr_visita_original
    nr_visita_orig_alt = get("nr_visita_original")

    data_hora_fim = get("data_hora")
    data_iso = extrair_data_iso_fte(data_hora_fim)
    data_visita = _parsear_date_iso(data_iso)
    info_hora = extrair_horario_fte(data_hora_fim)
    hora_str = info_hora["hora_str"] if info_hora else ""
    hora_cheia = info_hora["hora_cheia"] if info_hora else None
    minuto_key = info_hora["minuto_key"] if info_hora else ""
    segundos_dia = info_hora["segundos_dia"] if info_hora else None
    dia_semana = _DIAS_SEMANA_PT[data_visita.weekday()] if data_visita else ""
    ts_ordem = f"{data_iso or '0000-00-00'}T{hora_str or '00:00:00'}"

    situacao = get("situacao")
    fase = get("fase")
    tipo_base = get("tipo_base")
    tipo_sl_rec = get("tipo_sl_rec")
    classificacao = classificar_registro_fte(tipo_base, situacao)
    tipo_detalhado = _coalescer(tipo_base, tipo_sl_rec, situacao, "REGISTRO NORMAL")
    fraude_constatada = get("fraude_constatada")

    municipio_base = get("municipio_base")
    cmr_clas_municipio = get("cmr_clas_municipio")
    municipio_sl_rec = get("municipio_sl_rec")
    municipio = _coalescer(municipio_base, cmr_clas_municipio, municipio_sl_rec)
    municipio_norm = normalizar_nome_fte(municipio)

    bairro_base = get("bairro_base")
    cmr_clas_bairro = get("cmr_clas_bairro")
    bairro_sl_rec = get("bairro_sl_rec")
    bairro = _coalescer(bairro_base, cmr_clas_bairro, bairro_sl_rec)

    sit_imovel_base = get("sit_imovel_base")
    cmr_clas_sit_imovel = get("cmr_clas_sit_imovel")
    sit_imovel_sl_rec = get("sit_imovel_sl_rec")
    sit_imovel = _coalescer(sit_imovel_base, cmr_clas_sit_imovel, sit_imovel_sl_rec)

    categoria_principal = _coalescer(
        get("categoria_principal_sl_rec"),
        get("cmr_clas_categoria_principal"),
    )
    qtd_economias = _coalescer(
        get("qntd_economias_sl_rec"),
        get("cmr_clas_qtd_economias"),
    )
    fonte_agua_propria = _coalescer(
        get("fonte_agua_propria_base"),
        get("cmr_clas_fonte_agua_propria"),
        get("fon_agua_proria_sl_rec"),
    )
    caixa_inspecao = _coalescer(
        get("caixa_inspecao_base"),
        get("caixa_inspecao_sl_rec"),
    )

    endereco_base = get("endereco_base")
    cmr_clas_endereco = get("cmr_clas_endereco")
    endereco_sl_rec = get("endereco_sl_rec")
    endereco_coalescido = _coalescer(endereco_base, cmr_clas_endereco, endereco_sl_rec)

    lat_raw = row.get(cols["lat"]) if cols.get("lat") else None
    lng_raw = row.get(cols["lng"]) if cols.get("lng") else None
    lat_str = _limpar_texto(lat_raw)
    lng_str = _limpar_texto(lng_raw)
    lat_norm = formatar_coordenada_fte(lat_raw)
    lon_norm = formatar_coordenada_fte(lng_raw)
    possui_gps = coordenada_valida_fte(lat_norm, lon_norm)
    if not possui_gps:
        lat_norm = None
        lon_norm = None

    ligacao = get("ligacao")
    if nr_visita:
        chave_dedup = f"NR:{nr_visita}"
    else:
        lat_k = f"{lat_norm:.6f}" if lat_norm is not None else ""
        lon_k = f"{lon_norm:.6f}" if lon_norm is not None else ""
        chave_dedup = f"CMP:{data_hora_fim}|{agente_norm}|{ligacao}|{lat_k}|{lon_k}|{tipo_detalhado}"

    return {
        "id_registro": str(uuid.uuid4()),
        "id_arquivo": id_arquivo,
        "nr_visita": nr_visita or None,
        "nr_visita_original": nr_visita_orig_alt or None,
        "_chave_dedup": chave_dedup,
        "agente": agente,
        "_agente_norm": agente_norm,
        "situacao": situacao or None,
        "fase": fase or None,
        "data_hora_fim": data_hora_fim or None,
        "_data_visita": data_visita,
        "_data_iso": data_iso or None,
        "_hora_str": hora_str or None,
        "_hora_cheia": hora_cheia,
        "_minuto_key": minuto_key or None,
        "_segundos_dia": segundos_dia,
        "_dia_semana": dia_semana or None,
        "_ts_ordem": ts_ordem,
        "tipo_apontamento_base": tipo_base or None,
        "tipo_apontamento_sl_rec": tipo_sl_rec or None,
        "tipo_apontamento_detalhado": tipo_detalhado,
        "classificacao": classificacao,
        "fraude_constatada": fraude_constatada or None,
        "municipio_base": municipio_base or None,
        "cmr_clas_municipio": cmr_clas_municipio or None,
        "municipio_sl_rec": municipio_sl_rec or None,
        "municipio": municipio or None,
        "_municipio_norm": municipio_norm or None,
        "bairro_base": bairro_base or None,
        "cmr_clas_bairro": cmr_clas_bairro or None,
        "bairro_sl_rec": bairro_sl_rec or None,
        "bairro": bairro or None,
        "estado": get("estado") or None,
        "sit_imovel_base": sit_imovel_base or None,
        "cmr_clas_sit_imovel": cmr_clas_sit_imovel or None,
        "sit_imovel_sl_rec": sit_imovel_sl_rec or None,
        "sit_imovel": sit_imovel or None,
        "categoria_principal": categoria_principal or None,
        "qtd_economias": qtd_economias or None,
        "fonte_agua_propria": fonte_agua_propria or None,
        "caixa_inspecao": caixa_inspecao or None,
        "possui_caixa_inspecao": get("possui_caixa_inspecao") or None,
        "matricula": get("matricula") or None,
        "possui_hidrometro": get("possui_hidrometro") or None,
        "sit_hidrometro": get("sit_hidrometro") or None,
        "abrigo_hidrometro": get("abrigo_hidrometro") or None,
        "posicao_instal_hidrometro": get("posicao_instal_hidrometro") or None,
        "sp_alvo_supressao": get("sp_alvo_supressao") or None,
        "qualifica_entrevistado": get("qualifica_entrevistado") or None,
        "tipo_domicilio": get("tipo_domicilio") or None,
        "tipo_area": get("tipo_area") or None,
        "possui_caixa_correio": get("possui_caixa_correio") or None,
        "num_sala_quarto_leito": get("num_sala_quarto_leito") or None,
        "num_banheiro": get("num_banheiro") or None,
        "num_moradores": get("num_moradores") or None,
        "negociacao": get("negociacao") or None,
        "parcelamento": get("parcelamento") or None,
        "_possui_gps": possui_gps,
        "ligacao": ligacao or None,
        "latitude": lat_str or None,
        "longitude": lng_str or None,
        "_lat_norm": lat_norm,
        "_lon_norm": lon_norm,
        "morador_cpf_cnpj_sl_rec": get("morador_cpf_cnpj_sl_rec") or None,
        "nome_morador_sl_rec": get("nome_morador_sl_rec") or None,
        "nome_mae_sl_rec": get("nome_mae_sl_rec") or None,
        "nome_pai_sl_rec": get("nome_pai_sl_rec") or None,
        "data_nascimento_sl_rec": get("data_nascimento_sl_rec") or None,
        "telefone_celular_sl_rec": get("telefone_celular_sl_rec") or None,
        "email_sl_rec": get("email_sl_rec") or None,
        "endereco_base": endereco_base or None,
        "cmr_clas_endereco": cmr_clas_endereco or None,
        "endereco_sl_rec": endereco_sl_rec or None,
        "endereco_coalescido": endereco_coalescido or None,
        "num_imovel_base": get("num_imovel_base") or None,
        "cmr_clas_num_imovel": get("cmr_clas_num_imovel") or None,
        "num_imovel_sl_rec": get("num_imovel_sl_rec") or None,
        "complemento_base": get("complemento_base") or None,
        "cmr_clas_complemento": get("cmr_clas_complemento") or None,
        "complemento_sl_rec": get("complemento_sl_rec") or None,
        "cep_base": get("cep_base") or None,
        "cep_sl_rec": get("cep_sl_rec") or None,
        "num_hidrometro_base": get("num_hidrometro_base") or None,
        "cmr_clas_num_hidrometro": get("cmr_clas_num_hidrometro") or None,
        "observacao_base": get("observacao_base") or None,
        "cmr_clas_observacao": get("cmr_clas_observacao") or None,
        "observacao_sl_rec": get("observacao_sl_rec") or None,
    }


# -----------------------------------------------------------------------------
# Conexão, Migrações e Seed Oficial de Agentes
# -----------------------------------------------------------------------------
def _resolver_caminho_banco_fte(caminho_banco: Path | str | None = None) -> Path:
    return Path(caminho_banco) if caminho_banco is not None else BANCO_FTE_PADRAO_PATH


@contextmanager
def abrir_conexao_fte(
    caminho_banco: Path | str | None = None,
    read_only: bool = False,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Abre conexão DuckDB isolada para o banco FTE & Recadastro."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not read_only:
        destino.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(destino), read_only=read_only)
    try:
        yield con
    finally:
        con.close()


def _popular_agentes_na_conexao(
    con: duckdb.DuckDBPyConnection,
    agentes: Sequence[dict[str, Any]],
    origem_cadastro: str = "PADRAO_HTML",
    substituir: bool = False,
) -> int:
    if substituir:
        con.execute(f"DELETE FROM {TABELA_ALIASES_FTE}")
        con.execute(f"DELETE FROM {TABELA_AGENTES_FTE}")

    rows_agentes: list[tuple[Any, ...]] = []
    rows_aliases: list[tuple[Any, ...]] = []
    nomes_vistos: set[str] = set()
    aliases_vistos: set[str] = set()

    for item in agentes:
        nome = str(item.get("nome") or "").strip().upper()
        regional = str(item.get("regional") or "").strip().upper()
        equipe = str(item.get("equipe") or "").strip()
        if not nome or not regional or not equipe:
            continue
        nome_norm = normalizar_nome_fte(nome)
        if not nome_norm or nome_norm in nomes_vistos:
            continue
        nomes_vistos.add(nome_norm)

        aliases_brutos = item.get("aliases") or []
        aliases_limpos: list[str] = []
        for al in aliases_brutos:
            al_txt = str(al or "").strip().upper()
            al_norm = normalizar_nome_fte(al_txt)
            if (
                al_norm
                and al_norm != nome_norm
                and al_norm not in aliases_vistos
            ):
                aliases_vistos.add(al_norm)
                aliases_limpos.append(al_txt)
                rows_aliases.append((al_norm, nome_norm, al_txt))

        rows_agentes.append(
            (
                nome_norm,
                nome,
                regional,
                equipe,
                json.dumps(aliases_limpos, ensure_ascii=False),
                True,
                origem_cadastro,
            )
        )

    if rows_agentes:
        con.executemany(
            f"""
            INSERT OR REPLACE INTO {TABELA_AGENTES_FTE} (
                nome_oficial_norm, nome_oficial, regional, equipe,
                aliases_json, ativo, origem_cadastro, atualizado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            rows_agentes,
        )
    if rows_aliases:
        con.executemany(
            f"""
            INSERT OR REPLACE INTO {TABELA_ALIASES_FTE} (
                alias_norm, nome_oficial_norm, alias_original, atualizado_em
            ) VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            """,
            rows_aliases,
        )
    return len(rows_agentes)


def aplicar_migrations_banco_fte(caminho_banco: Path | str | None = None) -> list[str]:
    """Aplica todas as migrations SQL pendentes do contrato FTE de forma idempotente."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    migrations = sorted(MIGRATIONS_FTE_DIR.glob("*.sql"))
    aplicadas_agora: list[str] = []

    with abrir_conexao_fte(destino, read_only=False) as con:
        tabelas = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        ja_aplicadas: set[str] = set()
        if "_schema_migrations" in tabelas:
            ja_aplicadas = {
                row[0] for row in con.execute("SELECT versao FROM _schema_migrations").fetchall()
            }

        for sql_path in migrations:
            versao = sql_path.stem
            if versao in ja_aplicadas:
                continue
            sql = sql_path.read_text(encoding="utf-8")
            con.execute(sql)
            aplicadas_agora.append(versao)

    return aplicadas_agora


def inicializar_banco_fte(
    caminho_banco: Path | str | None = None,
    popular_agentes_padrao: bool = True,
) -> dict[str, Any]:
    """Inicializa o banco FTE aplicando migrations e populando os 108 agentes padrão se vazio."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    migrations_aplicadas = aplicar_migrations_banco_fte(destino)
    agentes_inseridos = 0

    with abrir_conexao_fte(destino, read_only=False) as con:
        total_atual = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_AGENTES_FTE}").fetchone()[0])
        if popular_agentes_padrao and total_atual == 0:
            con.execute("BEGIN TRANSACTION")
            try:
                agentes_inseridos = _popular_agentes_na_conexao(
                    con,
                    AGENTES_FTE_PADRAO,
                    origem_cadastro="PADRAO_HTML",
                    substituir=False,
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        total_agentes = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_AGENTES_FTE}").fetchone()[0])

    return {
        "caminho_banco": str(destino),
        "migrations_aplicadas": migrations_aplicadas,
        "agentes_inseridos": agentes_inseridos,
        "total_agentes": total_agentes,
    }


def banco_fte_existe_e_valido(caminho_banco: Path | str | None = None) -> bool:
    """Verifica se o arquivo `.duckdb` do FTE existe e possui as tabelas/views obrigatórias."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not destino.exists() or destino.stat().st_size == 0:
        return False
    try:
        with abrir_conexao_fte(destino, read_only=True) as con:
            objetos = {
                row[0]
                for row in con.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
                ).fetchall()
            }
            esperados = {
                TABELA_VISITAS_FTE,
                TABELA_AGENTES_FTE,
                TABELA_ALIASES_FTE,
                TABELA_ARQUIVOS_FTE,
                VIEW_VISITAS_FTE,
                VIEW_FORA_LISTA_FTE,
            }
            return esperados.issubset(objetos)
    except Exception:
        return False


# -----------------------------------------------------------------------------
# Ingestão Multi-CSV / Excel, Deduplicação e Gestão de Arquivos
# -----------------------------------------------------------------------------
def carregar_arquivos_fte(
    arquivos: Sequence[Path | str | tuple[str, bytes] | Any],
    caminho_banco: Path | str | None = None,
    modo: str = "acumular",
    deduplicar_nr_visita: bool = True,
) -> dict[str, Any]:
    """Ingere um ou vários CSVs/Excels no DuckDB FTE de forma atômica e idempotente.

    Args:
        arquivos: caminhos (`Path`/`str`), pares `(nome_arquivo, bytes)` ou file-likes (`UploadedFile`).
        modo: `'acumular'` (padrão) mantém arquivos anteriores; `'substituir'` limpa
            apenas `visitas_fte` e `arquivos_carga_fte` antes da carga (preservando `agentes_fte`).
        deduplicar_nr_visita: quando True, ignora registros duplicados pela chave `NRVISITA`
            (ou chave composta quando `NRVISITA` vier vazio) tanto dentro do lote quanto
            em relação aos registros já salvos no banco.
    """
    if modo not in {"acumular", "substituir"}:
        raise ValueError(f"Modo de carga inválido: '{modo}'. Use 'acumular' ou 'substituir'.")
    if not arquivos:
        raise ValueError("Nenhum arquivo informado para carga FTE.")

    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=True)

    inicio = time.perf_counter()
    lote_arquivos: list[dict[str, Any]] = []
    lote_registros: list[dict[str, Any]] = []

    with abrir_conexao_fte(destino, read_only=False) as con:
        chaves_existentes: set[str] = set()
        if deduplicar_nr_visita and modo == "acumular":
            chaves_existentes = {
                row[0]
                for row in con.execute(
                    f"SELECT DISTINCT _chave_dedup FROM {TABELA_VISITAS_FTE}"
                ).fetchall()
                if row[0]
            }

        for item in arquivos:
            if isinstance(item, tuple) and len(item) == 2:
                nome_arq, conteudo = str(item[0]), bytes(item[1])
            else:
                conteudo, nome_arq = _ler_conteudo_arquivo(item)

            ext = Path(nome_arq).suffix.lower()
            if ext in {".xlsx", ".xls", ".xlsm"}:
                cabecalho, linhas_raw, encoding_det = _ler_linhas_excel(conteudo, nome_arq)
                formato = ext.lstrip(".")
            else:
                cabecalho, linhas_raw, encoding_det = _ler_linhas_csv(conteudo)
                formato = "csv"

            cols = resolver_colunas_fte(cabecalho)
            if not cols.get("agente"):
                raise ValueError(
                    f"Arquivo '{nome_arq}' não possui coluna de agente reconhecida "
                    "(ex.: 'AGENTE', 'nomeAgente')."
                )

            id_arquivo = str(uuid.uuid4())
            hash_sha256 = hashlib.sha256(conteudo).hexdigest()
            validos_arquivo = 0
            duplicados_arquivo = 0

            for row in linhas_raw:
                reg = _extrair_registro_visita(row, cols, id_arquivo)
                if reg is None:
                    continue
                if deduplicar_nr_visita and reg["_chave_dedup"] in chaves_existentes:
                    duplicados_arquivo += 1
                    continue
                chaves_existentes.add(reg["_chave_dedup"])
                lote_registros.append(reg)
                validos_arquivo += 1

            lote_arquivos.append(
                {
                    "id_arquivo": id_arquivo,
                    "nome_arquivo": nome_arq,
                    "formato": formato,
                    "encoding_detectado": encoding_det,
                    "tamanho_bytes": len(conteudo),
                    "total_linhas_lidas": len(linhas_raw),
                    "total_registros_validos": validos_arquivo,
                    "duplicados_ignorados": duplicados_arquivo,
                    "hash_conteudo": hash_sha256,
                }
            )

        con.execute("BEGIN TRANSACTION")
        try:
            if modo == "substituir":
                con.execute(f"DELETE FROM {TABELA_VISITAS_FTE}")
                con.execute(f"DELETE FROM {TABELA_ARQUIVOS_FTE}")

            con.executemany(
                f"""
                INSERT INTO {TABELA_ARQUIVOS_FTE} (
                    id_arquivo, nome_arquivo, formato, encoding_detectado,
                    tamanho_bytes, total_linhas_lidas, total_registros_validos,
                    duplicados_ignorados, hash_conteudo
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        a["id_arquivo"],
                        a["nome_arquivo"],
                        a["formato"],
                        a["encoding_detectado"],
                        a["tamanho_bytes"],
                        a["total_linhas_lidas"],
                        a["total_registros_validos"],
                        a["duplicados_ignorados"],
                        a["hash_conteudo"],
                    )
                    for a in lote_arquivos
                ],
            )

            if lote_registros:
                df_insert = pd.DataFrame(lote_registros)[list(_COLUNAS_INSERT_VISITAS)]
                colunas_sql = ", ".join(_COLUNAS_INSERT_VISITAS)
                con.register("df_visitas_tmp", df_insert)
                try:
                    con.execute(
                        f"INSERT INTO {TABELA_VISITAS_FTE} ({colunas_sql}) "
                        f"SELECT {colunas_sql} FROM df_visitas_tmp"
                    )
                finally:
                    con.unregister("df_visitas_tmp")

            duracao = time.perf_counter() - inicio
            nomes_juntos = ", ".join(a["nome_arquivo"] for a in lote_arquivos)
            con.execute(
                f"""
                INSERT INTO {TABELA_METADADOS_FTE} (
                    id_carga, tabela_destino, arquivo_origem, aba_origem,
                    ciclo_referencia, total_linhas, duracao_segundos
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    str(uuid.uuid4()),
                    TABELA_VISITAS_FTE,
                    nomes_juntos[:250],
                    modo,
                    None,
                    len(lote_registros),
                    round(duracao, 4),
                ],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    total_lidas = sum(a["total_linhas_lidas"] for a in lote_arquivos)
    total_inseridos = sum(a["total_registros_validos"] for a in lote_arquivos)
    total_duplicados = sum(a["duplicados_ignorados"] for a in lote_arquivos)
    return {
        "arquivos": lote_arquivos,
        "modo": modo,
        "total_arquivos": len(lote_arquivos),
        "total_linhas_lidas": total_lidas,
        "total_inseridos": total_inseridos,
        "duplicados_ignorados": total_duplicados,
        "duracao_segundos": round(time.perf_counter() - inicio, 4),
    }


def remover_duplicados_fte(caminho_banco: Path | str | None = None) -> dict[str, int]:
    """Remove visitas duplicadas por `NRVISITA` (ou `_chave_dedup`) mantendo a primeira ocorrência."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=True)

    with abrir_conexao_fte(destino, read_only=False) as con:
        antes = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_VISITAS_FTE}").fetchone()[0])
        if antes == 0:
            return {"antes": 0, "depois": 0, "removidos": 0}

        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"""
                DELETE FROM {TABELA_VISITAS_FTE}
                WHERE id_registro IN (
                    SELECT id_registro
                    FROM (
                        SELECT
                            id_registro,
                            ROW_NUMBER() OVER (
                                PARTITION BY COALESCE(NULLIF(TRIM(nr_visita), ''), _chave_dedup)
                                ORDER BY _carregado_em ASC, id_registro ASC
                            ) AS rn
                        FROM {TABELA_VISITAS_FTE}
                    ) sub
                    WHERE rn > 1
                )
                """
            )
            con.execute(
                f"""
                UPDATE {TABELA_ARQUIVOS_FTE} AS ac
                SET total_registros_validos = COALESCE((
                    SELECT COUNT(*)
                    FROM {TABELA_VISITAS_FTE} AS v
                    WHERE v.id_arquivo = ac.id_arquivo
                ), 0)
                """
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise

        depois = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_VISITAS_FTE}").fetchone()[0])

    return {"antes": antes, "depois": depois, "removidos": antes - depois}


def remover_arquivo_fte(id_arquivo: str, caminho_banco: Path | str | None = None) -> dict[str, int]:
    """Remove um arquivo carregado e todas as suas visitas vinculadas."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=True)

    with abrir_conexao_fte(destino, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            qtd_visitas = int(
                con.execute(
                    f"SELECT COUNT(*) FROM {TABELA_VISITAS_FTE} WHERE id_arquivo = ?",
                    [id_arquivo],
                ).fetchone()[0]
            )
            con.execute(f"DELETE FROM {TABELA_VISITAS_FTE} WHERE id_arquivo = ?", [id_arquivo])
            con.execute(f"DELETE FROM {TABELA_ARQUIVOS_FTE} WHERE id_arquivo = ?", [id_arquivo])
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return {"visitas_removidas": qtd_visitas}


def limpar_visitas_fte(caminho_banco: Path | str | None = None) -> dict[str, int]:
    """Remove todas as visitas e arquivos carregados, mantendo `agentes_fte` intacta."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=True)

    with abrir_conexao_fte(destino, read_only=False) as con:
        qtd = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_VISITAS_FTE}").fetchone()[0])
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(f"DELETE FROM {TABELA_VISITAS_FTE}")
            con.execute(f"DELETE FROM {TABELA_ARQUIVOS_FTE}")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return {"visitas_removidas": qtd}


def listar_arquivos_fte(caminho_banco: Path | str | None = None) -> list[dict[str, Any]]:
    """Lista os arquivos importados em `arquivos_carga_fte`."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return []
    with abrir_conexao_fte(destino, read_only=True) as con:
        df = con.execute(
            f"""
            SELECT
                id_arquivo,
                nome_arquivo,
                formato,
                encoding_detectado,
                tamanho_bytes,
                total_linhas_lidas,
                total_registros_validos,
                duplicados_ignorados,
                carregado_em
            FROM {TABELA_ARQUIVOS_FTE}
            ORDER BY carregado_em DESC, nome_arquivo ASC
            """
        ).df()
    return df.to_dict(orient="records")


# -----------------------------------------------------------------------------
# CRUD de Agentes, Aliases e Backup JSON (Compatível com HTML)
# -----------------------------------------------------------------------------
def listar_agentes_fte(caminho_banco: Path | str | None = None) -> list[dict[str, Any]]:
    """Retorna os agentes cadastrados em `agentes_fte` com `aliases` decodificados."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return []
    with abrir_conexao_fte(destino, read_only=True) as con:
        rows = con.execute(
            f"""
            SELECT
                nome_oficial_norm,
                nome_oficial,
                regional,
                equipe,
                aliases_json,
                ativo,
                origem_cadastro
            FROM {TABELA_AGENTES_FTE}
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """
        ).fetchall()

    resultado: list[dict[str, Any]] = []
    for nome_norm, nome, regional, equipe, aliases_json, ativo, origem in rows:
        try:
            aliases = json.loads(aliases_json) if aliases_json else []
            if not isinstance(aliases, list):
                aliases = []
        except json.JSONDecodeError:
            aliases = []
        resultado.append(
            {
                "nome_oficial_norm": nome_norm,
                "nome_oficial": nome,
                "regional": regional,
                "equipe": equipe,
                "aliases": aliases,
                "ativo": bool(ativo),
                "origem_cadastro": origem,
            }
        )
    return resultado


def _sincronizar_aliases_do_agente(
    con: duckdb.DuckDBPyConnection,
    nome_oficial_norm: str,
    aliases: Sequence[str],
) -> list[str]:
    con.execute(
        f"DELETE FROM {TABELA_ALIASES_FTE} WHERE nome_oficial_norm = ?",
        [nome_oficial_norm],
    )
    aliases_limpos: list[str] = []
    aliases_norm_vistos: set[str] = set()
    for al in aliases:
        al_txt = str(al or "").strip().upper()
        al_norm = normalizar_nome_fte(al_txt)
        if not al_norm or al_norm == nome_oficial_norm or al_norm in aliases_norm_vistos:
            continue
        aliases_norm_vistos.add(al_norm)
        aliases_limpos.append(al_txt)
        con.execute(
            f"""
            INSERT OR REPLACE INTO {TABELA_ALIASES_FTE} (
                alias_norm, nome_oficial_norm, alias_original, atualizado_em
            ) VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            """,
            [al_norm, nome_oficial_norm, al_txt],
        )
    return aliases_limpos


def salvar_agente_fte(
    nome_oficial: str,
    regional: str,
    equipe: str,
    aliases: Sequence[str] | None = None,
    nome_anterior_norm: str | None = None,
    caminho_banco: Path | str | None = None,
) -> dict[str, Any]:
    """Cria ou atualiza um agente em `agentes_fte` mantendo `agentes_fte_aliases` sincronizada."""
    nome_limpo = str(nome_oficial or "").strip().upper()
    regional_limpa = str(regional or "").strip().upper()
    equipe_limpa = str(equipe or "").strip()
    if not nome_limpo or not regional_limpa or not equipe_limpa:
        raise ValueError("Regional, Equipe e Nome do Agente são obrigatórios.")

    nome_norm = normalizar_nome_fte(nome_limpo)
    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=True)

    with abrir_conexao_fte(destino, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            if nome_anterior_norm and nome_anterior_norm != nome_norm:
                con.execute(
                    f"DELETE FROM {TABELA_ALIASES_FTE} WHERE nome_oficial_norm = ?",
                    [nome_anterior_norm],
                )
                con.execute(
                    f"DELETE FROM {TABELA_AGENTES_FTE} WHERE nome_oficial_norm = ?",
                    [nome_anterior_norm],
                )

            aliases_lista = list(aliases or [])
            # Remove possível conflito se esse agente tinha sido alias antes
            con.execute(f"DELETE FROM {TABELA_ALIASES_FTE} WHERE alias_norm = ?", [nome_norm])
            aliases_limpos = _sincronizar_aliases_do_agente(con, nome_norm, aliases_lista)

            con.execute(
                f"""
                INSERT OR REPLACE INTO {TABELA_AGENTES_FTE} (
                    nome_oficial_norm, nome_oficial, regional, equipe,
                    aliases_json, ativo, origem_cadastro, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, TRUE, 'MANUAL', CURRENT_TIMESTAMP)
                """,
                [
                    nome_norm,
                    nome_limpo,
                    regional_limpa,
                    equipe_limpa,
                    json.dumps(aliases_limpos, ensure_ascii=False),
                ],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "nome_oficial_norm": nome_norm,
        "nome_oficial": nome_limpo,
        "regional": regional_limpa,
        "equipe": equipe_limpa,
        "aliases": aliases_limpos,
    }


def vincular_alias_agente_fte(
    nome_oficial_destino: str,
    alias_bruto: str,
    caminho_banco: Path | str | None = None,
) -> dict[str, Any]:
    """Vincula um nome não cadastrado da planilha como alias de um agente oficial existente."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=True)

    destino_norm = normalizar_nome_fte(nome_oficial_destino)
    alias_limpo = str(alias_bruto or "").strip().upper()
    alias_norm = normalizar_nome_fte(alias_limpo)
    if not destino_norm or not alias_norm:
        raise ValueError("Agente oficial de destino e alias são obrigatórios.")
    if alias_norm == destino_norm:
        raise ValueError("O alias informado já coincide com o nome oficial do agente.")

    with abrir_conexao_fte(destino, read_only=False) as con:
        row = con.execute(
            f"""
            SELECT nome_oficial, regional, equipe, aliases_json
            FROM {TABELA_AGENTES_FTE}
            WHERE nome_oficial_norm = ?
            """,
            [destino_norm],
        ).fetchone()
        if row is None:
            raise ValueError(f"Agente oficial não encontrado: '{nome_oficial_destino}'.")

        nome_of, regional, equipe, aliases_json = row
        aliases = json.loads(aliases_json) if aliases_json else []
        if not isinstance(aliases, list):
            aliases = []

        if alias_norm not in {normalizar_nome_fte(a) for a in aliases}:
            aliases.append(alias_limpo)

        con.execute("BEGIN TRANSACTION")
        try:
            aliases_limpos = _sincronizar_aliases_do_agente(con, destino_norm, aliases)
            con.execute(
                f"""
                UPDATE {TABELA_AGENTES_FTE}
                SET aliases_json = ?, atualizado_em = CURRENT_TIMESTAMP
                WHERE nome_oficial_norm = ?
                """,
                [json.dumps(aliases_limpos, ensure_ascii=False), destino_norm],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    return {
        "nome_oficial": nome_of,
        "regional": regional,
        "equipe": equipe,
        "alias_adicionado": alias_limpo,
        "aliases": aliases_limpos,
    }


def remover_agente_fte(
    nome_oficial: str,
    caminho_banco: Path | str | None = None,
) -> bool:
    """Remove um agente oficial e seus aliases do banco FTE."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return False
    nome_norm = normalizar_nome_fte(nome_oficial)
    with abrir_conexao_fte(destino, read_only=False) as con:
        existe = con.execute(
            f"SELECT 1 FROM {TABELA_AGENTES_FTE} WHERE nome_oficial_norm = ?",
            [nome_norm],
        ).fetchone()
        if existe is None:
            return False
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"DELETE FROM {TABELA_ALIASES_FTE} WHERE nome_oficial_norm = ?",
                [nome_norm],
            )
            con.execute(
                f"DELETE FROM {TABELA_AGENTES_FTE} WHERE nome_oficial_norm = ?",
                [nome_norm],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return True


def restaurar_agentes_padrao_fte(caminho_banco: Path | str | None = None) -> int:
    """Restaura a lista oficial dos 108 agentes padrão do HTML sem apagar as visitas."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=False)
    with abrir_conexao_fte(destino, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            total = _popular_agentes_na_conexao(
                con,
                AGENTES_FTE_PADRAO,
                origem_cadastro="PADRAO_HTML",
                substituir=True,
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return total


def exportar_agentes_fte_json(caminho_banco: Path | str | None = None) -> bytes:
    """Exporta agentes e aliases em JSON 100% compatível com o PAINEL FTE HTML."""
    agentes = listar_agentes_fte(caminho_banco)
    payload: list[dict[str, Any]] = []
    for ag in agentes:
        item: dict[str, Any] = {
            "regional": ag["regional"],
            "equipe": ag["equipe"],
            "nome": ag["nome_oficial"],
        }
        if ag["aliases"]:
            item["aliases"] = list(ag["aliases"])
        payload.append(item)
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def importar_agentes_fte_json(
    conteudo_json: bytes | str,
    caminho_banco: Path | str | None = None,
) -> int:
    """Importa lista JSON de agentes (no formato do HTML) substituindo o cadastro atual."""
    texto = conteudo_json.decode("utf-8") if isinstance(conteudo_json, (bytes, bytearray)) else str(conteudo_json)
    try:
        dados = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise ValueError("Arquivo JSON de agentes inválido.") from exc

    if not isinstance(dados, list) or not dados:
        raise ValueError("O JSON deve conter uma lista não vazia de agentes.")
    for item in dados:
        if not isinstance(item, dict) or not item.get("nome") or not item.get("regional") or not item.get("equipe"):
            raise ValueError("Cada item do JSON precisa ter 'regional', 'equipe' e 'nome'.")

    destino = _resolver_caminho_banco_fte(caminho_banco)
    inicializar_banco_fte(destino, popular_agentes_padrao=False)
    with abrir_conexao_fte(destino, read_only=False) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            total = _popular_agentes_na_conexao(
                con,
                dados,
                origem_cadastro="IMPORT_JSON",
                substituir=True,
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return total


# -----------------------------------------------------------------------------
# Consultas de Resumo, Pendências e Exportação Consolidada LGPD-Safe
# -----------------------------------------------------------------------------
def listar_agentes_fora_lista_fte(caminho_banco: Path | str | None = None) -> list[dict[str, Any]]:
    """Retorna agentes presentes nas visitas carregadas que não casaram com `agentes_fte`."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return []
    with abrir_conexao_fte(destino, read_only=True) as con:
        df = con.execute(
            f"""
            SELECT
                agente_norm,
                agente_original,
                total_registros,
                total_vendas,
                ultima_data
            FROM {VIEW_FORA_LISTA_FTE}
            """
        ).df()
    return df.to_dict(orient="records")


def resumo_banco_fte(caminho_banco: Path | str | None = None) -> dict[str, Any]:
    """Retorna visão executiva rápida do banco FTE & Recadastro para sidebar e painel."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "total_visitas": 0,
            "total_arquivos": 0,
            "total_agentes_cadastrados": 0,
            "total_equipes_cadastradas": 0,
            "total_regionais": 0,
            "total_vendas": 0,
            "taxa_conversao_pct": 0.0,
            "classificacoes": {},
            "datas_disponiveis": [],
            "data_min": None,
            "data_max": None,
            "agentes_fora_lista": 0,
            "cobertura_gps_pct": 0.0,
            "tamanho_banco_mb": 0.0,
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        totais = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS total_vendas,
                SUM(CASE WHEN possui_gps THEN 1 ELSE 0 END) AS total_gps,
                MIN(data_iso) AS data_min,
                MAX(data_iso) AS data_max
            FROM {VIEW_VISITAS_FTE}
            """
        ).fetchone()
        total_visitas = int(totais[0] or 0)
        total_vendas = int(totais[1] or 0)
        total_gps = int(totais[2] or 0)
        data_min = totais[3]
        data_max = totais[4]

        class_rows = con.execute(
            f"""
            SELECT classificacao, COUNT(*) AS qtd
            FROM {VIEW_VISITAS_FTE}
            GROUP BY classificacao
            """
        ).fetchall()
        classificacoes = {row[0]: int(row[1]) for row in class_rows}

        datas = [
            row[0]
            for row in con.execute(
                f"""
                SELECT DISTINCT data_iso
                FROM {VIEW_VISITAS_FTE}
                WHERE data_iso IS NOT NULL AND data_iso <> ''
                ORDER BY data_iso ASC
                """
            ).fetchall()
        ]

        cad_stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_agentes,
                COUNT(DISTINCT (regional || '|' || equipe)) AS total_equipes,
                COUNT(DISTINCT regional) AS total_regionais
            FROM {TABELA_AGENTES_FTE}
            """
        ).fetchone()
        total_arquivos = int(con.execute(f"SELECT COUNT(*) FROM {TABELA_ARQUIVOS_FTE}").fetchone()[0])
        fora_lista = int(con.execute(f"SELECT COUNT(*) FROM {VIEW_FORA_LISTA_FTE}").fetchone()[0])

    taxa_conv = round((total_vendas / total_visitas) * 100, 2) if total_visitas > 0 else 0.0
    cob_gps = round((total_gps / total_visitas) * 100, 1) if total_visitas > 0 else 0.0
    tamanho_mb = round(destino.stat().st_size / (1024 * 1024), 2) if destino.exists() else 0.0

    return {
        "total_visitas": total_visitas,
        "total_arquivos": total_arquivos,
        "total_agentes_cadastrados": int(cad_stats[0] or 0),
        "total_equipes_cadastradas": int(cad_stats[1] or 0),
        "total_regionais": int(cad_stats[2] or 0),
        "total_vendas": total_vendas,
        "taxa_conversao_pct": taxa_conv,
        "classificacoes": classificacoes,
        "datas_disponiveis": datas,
        "data_min": data_min,
        "data_max": data_max,
        "agentes_fora_lista": fora_lista,
        "cobertura_gps_pct": cob_gps,
        "tamanho_banco_mb": tamanho_mb,
    }


def exportar_consolidado_fte_lgpd_safe(
    caminho_banco: Path | str | None = None,
    formato: str = "csv",
) -> bytes:
    """Exporta visitas enriquecidas lendo EXCLUSIVAMENTE de `vw_visitas_fte_enriquecida` (LGPD-safe)."""
    fmt = str(formato or "csv").strip().lower()
    if fmt not in {"csv", "xlsx"}:
        raise ValueError(f"Formato inválido: '{formato}'. Use 'csv' ou 'xlsx'.")

    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        raise ValueError("Banco FTE ainda não inicializado.")

    with abrir_conexao_fte(destino, read_only=True) as con:
        df = con.execute(
            f"""
            SELECT
                nr_visita,
                data_iso,
                hora_str,
                dia_semana,
                regional,
                equipe,
                agente_oficial,
                agente_original,
                agente_cadastrado,
                correspondencia_por_alias,
                classificacao,
                eh_venda,
                situacao,
                fase,
                tipo_apontamento,
                municipio,
                bairro,
                estado,
                sit_imovel,
                categoria_principal,
                qtd_economias,
                fonte_agua_propria,
                caixa_inspecao,
                possui_caixa_inspecao,
                matricula,
                possui_hidrometro,
                sit_hidrometro,
                abrigo_hidrometro,
                posicao_instal_hidrometro,
                sp_alvo_supressao,
                possui_gps,
                nome_arquivo
            FROM {VIEW_VISITAS_FTE}
            ORDER BY ts_ordem ASC, nr_visita ASC
            """
        ).df()

    if fmt == "csv":
        return df.to_csv(index=False, sep=";").encode("utf-8-sig")

    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="FTE_Recadastro_LGPD_Safe")
    return buffer.getvalue()
