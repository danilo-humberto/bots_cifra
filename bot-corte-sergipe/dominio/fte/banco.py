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
import threading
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

from dominio.fte.agentes_padrao import AGENTES_FTE_PADRAO
from core.config import META_AGENTE_FTE_PADRAO
from core.geo import (
    ORDEM_CATEGORIAS_FTE,
    construir_rota_cronologica_dia_fte,
    coordenada_dentro_de_sergipe,
    gerar_link_google_maps,
    obter_cor_categoria_fte,
    obter_rotulo_categoria_fte,
)
from dominio.corte.banco import (
    ErroSegurancaSQL,
    FUNCOES_SQL_PROIBIDAS,
    LIMITE_LINHAS_SQL_MAXIMO,
    LIMITE_LINHAS_SQL_PADRAO,
    MAX_TAMANHO_SQL_CARACTERES,
    PALAVRAS_SQL_PROIBIDAS,
    PREFIXOS_FUNCAO_SQL_PROIBIDOS,
    TIMEOUT_SQL_ANALITICO_MAXIMO_SEGUNDOS,
    TIMEOUT_SQL_ANALITICO_SEGUNDOS,
    TIPOS_NO_CONSULTA_SQL_PERMITIDOS,
    _desambiguar_colunas_sql,
    _limpar_cerca_markdown_sql,
    _remover_comentarios_e_strings_sql,
    _serializar_valor_sql,
    _usar_conexao_sql_segura,
)

from core.config import RAIZ_PROJETO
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

OBJETOS_SQL_ANALITICO_FTE_PERMITIDOS: frozenset[str] = frozenset(
    {
        VIEW_VISITAS_FTE,
        TABELA_AGENTES_FTE,
        VIEW_FORA_LISTA_FTE,
    }
)

COLUNAS_LGPD_FTE_SQL_PROIBIDAS: frozenset[str] = COLUNAS_LGPD_FTE_BLOQUEADAS | {
    "moradorcpfcnpj_sl_rec",
    "nomemorador_sl_rec",
    "nomemae_sl_rec",
    "nomepai_sl_rec",
    "datanascimento_sl_rec",
    "telefonecelular_sl_rec",
    "endereco",
    "numimovel",
    "numhidrometro",
    "observacao",
    "cpf",
    "cnpj",
}

DIMENSOES_DETALHAMENTO_FTE_PERMITIDAS: tuple[str, ...] = (
    "tipo_apontamento",
    "fase",
    "sit_imovel",
    "matricula",
    "possui_hidrometro",
    "sp_alvo_supressao",
    "municipio",
    "bairro",
    "categoria_principal",
    "fraude_constatada",
    "regional",
    "equipe",
    "dia_semana",
    "nome_arquivo",
)

NIVEIS_RANKING_FTE_PERMITIDOS: tuple[str, ...] = (
    "regional",
    "equipe",
    "agente",
    "municipio",
)

METRICAS_RANKING_FTE_PERMITIDAS: tuple[str, ...] = (
    "total_visitas",
    "vendas",
    "taxa_conversao_pct",
    "ausente",
    "recusa",
    "fraude",
    "outros",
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


# -----------------------------------------------------------------------------
# Consultas Analíticas Determinísticas FTE (Chatbot & Gráficos — Fase 8)
# -----------------------------------------------------------------------------
_ORDEM_DIAS_SEMANA_SQL = """
CASE dia_semana
    WHEN 'Segunda' THEN 1
    WHEN 'Terça' THEN 2
    WHEN 'Quarta' THEN 3
    WHEN 'Quinta' THEN 4
    WHEN 'Sexta' THEN 5
    WHEN 'Sábado' THEN 6
    WHEN 'Domingo' THEN 7
    ELSE 8
END
"""

_ALIASES_DIMENSAO_FTE: dict[str, str] = {
    "tipo_apontamento": "tipo_apontamento",
    "tipoapontamento": "tipo_apontamento",
    "apontamento": "tipo_apontamento",
    "fase": "fase",
    "sit_imovel": "sit_imovel",
    "sitimovel": "sit_imovel",
    "situacao_imovel": "sit_imovel",
    "matricula": "matricula",
    "possui_hidrometro": "possui_hidrometro",
    "possuihidrometro": "possui_hidrometro",
    "hidrometro": "possui_hidrometro",
    "sp_alvo_supressao": "sp_alvo_supressao",
    "sp_alvosupressao": "sp_alvo_supressao",
    "alvo_supressao": "sp_alvo_supressao",
    "supressao": "sp_alvo_supressao",
    "municipio": "municipio",
    "cidade": "municipio",
    "bairro": "bairro",
    "categoria_principal": "categoria_principal",
    "categoriaprincipal": "categoria_principal",
    "fraude_constatada": "fraude_constatada",
    "fraudeconstatada": "fraude_constatada",
    "regional": "regional",
    "equipe": "equipe",
    "dia_semana": "dia_semana",
    "diasemana": "dia_semana",
    "nome_arquivo": "nome_arquivo",
    "arquivo": "nome_arquivo",
}

_ALIASES_NIVEL_RANKING_FTE: dict[str, str] = {
    "regional": "regional",
    "regionais": "regional",
    "equipe": "equipe",
    "equipes": "equipe",
    "agente": "agente",
    "agentes": "agente",
    "colaborador": "agente",
    "municipio": "municipio",
    "municipios": "municipio",
    "cidade": "municipio",
    "cidades": "municipio",
}

_ALIASES_METRICA_RANKING_FTE: dict[str, str] = {
    "total_visitas": "total_visitas",
    "visitas": "total_visitas",
    "total": "total_visitas",
    "producao": "total_visitas",
    "vendas": "vendas",
    "venda": "vendas",
    "se_liga": "vendas",
    "taxa_conversao_pct": "taxa_conversao_pct",
    "taxa_conversao": "taxa_conversao_pct",
    "conversao": "taxa_conversao_pct",
    "ausente": "ausente",
    "ausentes": "ausente",
    "recusa": "recusa",
    "recusas": "recusa",
    "fraude": "fraude",
    "fraudes": "fraude",
    "outros": "outros",
}


def _taxa_pct(parte: int | float, total: int | float, casas: int = 2) -> float:
    if not total:
        return 0.0
    return round((float(parte) / float(total)) * 100.0, casas)


def _variacao_pct_fte(base: float, atual: float) -> float | None:
    if base == 0:
        return None if atual == 0 else 100.0
    return round(((atual - base) / abs(base)) * 100.0, 2)


def _obter_datas_disponiveis_con(con: duckdb.DuckDBPyConnection) -> list[str]:
    rows = con.execute(
        f"""
        SELECT DISTINCT data_iso
        FROM {VIEW_VISITAS_FTE}
        WHERE data_iso IS NOT NULL AND data_iso <> ''
        ORDER BY data_iso ASC
        """
    ).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def _normalizar_data_filtro_fte(
    valor: Any,
    datas_disponiveis: Sequence[str] | None = None,
) -> str | None:
    """Normaliza data de filtro (`YYYY-MM-DD`, `DD/MM/YYYY` ou termos relativos) para ISO."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()

    texto = str(valor).strip()
    if not texto:
        return None

    chave = normalizar_nome_fte(texto).lower()
    datas = list(datas_disponiveis or [])
    if datas:
        if chave in {"ultima", "ultima data", "ultimo dia", "mais recente", "hoje", "atual"}:
            return datas[-1]
        if chave in {"anterior", "penultima", "penultima data", "penultimo dia", "dia anterior", "ontem"}:
            if len(datas) >= 2:
                return datas[-2]
            raise ValueError(
                f"Não há data anterior disponível; a base possui apenas a data {datas[0]}."
            )
        if chave in {"primeira", "primeira data", "primeiro dia", "inicial"}:
            return datas[0]

    m_iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", texto)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
        except ValueError as exc:
            raise ValueError(f"Data inválida: '{texto}'.") from exc

    m_br = re.fullmatch(r"(\d{2})[/\-](\d{2})[/\-](\d{4})", texto)
    if m_br:
        try:
            return date(int(m_br.group(3)), int(m_br.group(2)), int(m_br.group(1))).isoformat()
        except ValueError as exc:
            raise ValueError(f"Data inválida: '{texto}'.") from exc

    raise ValueError(
        f"Formato de data não reconhecido: '{texto}'. Use YYYY-MM-DD, DD/MM/YYYY ou 'última'/'anterior'."
    )


def _normalizar_classificacao_fte(valor: str | None) -> str | None:
    if valor is None or not str(valor).strip():
        return None
    chave = normalizar_nome_fte(valor)
    mapa = {
        "VENDA": "VENDAS",
        "VENDAS": "VENDAS",
        "SE LIGA": "VENDAS",
        "SE LIGA - RECADASTRO": "VENDAS",
        "AUSENTE": "AUSENTE",
        "CLIENTE AUSENTE": "AUSENTE",
        "RECUSA": "RECUSA",
        "FRAUDE": "FRAUDE",
        "OUTRO": "OUTROS",
        "OUTROS": "OUTROS",
    }
    if chave in mapa:
        return mapa[chave]
    validas = ", ".join(CLASSIFICACOES_FTE)
    raise ValueError(f"Classificação inválida: '{valor}'. Valores aceitos: {validas}.")


def _construir_where_visitas_fte(
    con: duckdb.DuckDBPyConnection,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    agente: str | None = None,
    municipio: str | None = None,
    fase: str | None = None,
    classificacao: str | None = None,
    arquivo: str | None = None,
    alias: str = "",
) -> tuple[str, list[Any], dict[str, Any]]:
    """Constrói cláusula WHERE parametrizada segura sobre `vw_visitas_fte_enriquecida`."""
    datas_disp = _obter_datas_disponiveis_con(con)
    di = _normalizar_data_filtro_fte(data_inicio, datas_disp)
    df_ = _normalizar_data_filtro_fte(data_fim, datas_disp)
    if di and not df_ and data_inicio and normalizar_nome_fte(data_inicio) in {
        "ULTIMA",
        "ULTIMA DATA",
        "ULTIMO DIA",
        "MAIS RECENTE",
        "HOJE",
        "ATUAL",
        "ANTERIOR",
        "PENULTIMA",
        "PENULTIMA DATA",
        "PENULTIMO DIA",
        "DIA ANTERIOR",
        "ONTEM",
        "PRIMEIRA",
        "PRIMEIRA DATA",
        "PRIMEIRO DIA",
        "INICIAL",
    }:
        df_ = di
    if di and df_ and di > df_:
        raise ValueError(f"Período inválido: data inicial ({di}) é posterior à data final ({df_}).")

    cls_norm = _normalizar_classificacao_fte(classificacao)
    pref = f"{alias}." if alias else ""

    conds: list[str] = []
    params: list[Any] = []
    filtros_aplicados: dict[str, Any] = {}

    if di:
        conds.append(f"{pref}data_iso >= ?")
        params.append(di)
        filtros_aplicados["data_inicio"] = di
    if df_:
        conds.append(f"{pref}data_iso <= ?")
        params.append(df_)
        filtros_aplicados["data_fim"] = df_
    if regional and str(regional).strip():
        reg_norm = normalizar_nome_fte(regional)
        conds.append(f"UPPER(strip_accents(COALESCE({pref}regional, ''))) LIKE ?")
        params.append(f"%{reg_norm}%")
        filtros_aplicados["regional"] = str(regional).strip()
    if equipe and str(equipe).strip():
        eq_norm = normalizar_nome_fte(equipe)
        conds.append(f"UPPER(strip_accents(COALESCE({pref}equipe, ''))) LIKE ?")
        params.append(f"%{eq_norm}%")
        filtros_aplicados["equipe"] = str(equipe).strip()
    if agente and str(agente).strip():
        ag_norm = normalizar_nome_fte(agente)
        conds.append(
            f"(UPPER(strip_accents(COALESCE({pref}agente_oficial, ''))) LIKE ? "
            f"OR UPPER(strip_accents(COALESCE({pref}agente_original, ''))) LIKE ?)"
        )
        params.extend([f"%{ag_norm}%", f"%{ag_norm}%"])
        filtros_aplicados["agente"] = str(agente).strip()
    if municipio and str(municipio).strip():
        mun_norm = normalizar_nome_fte(municipio)
        conds.append(f"UPPER(strip_accents(COALESCE({pref}municipio, ''))) LIKE ?")
        params.append(f"%{mun_norm}%")
        filtros_aplicados["municipio"] = str(municipio).strip()
    if fase and str(fase).strip():
        fase_norm = normalizar_nome_fte(fase)
        conds.append(f"UPPER(strip_accents(COALESCE({pref}fase, ''))) LIKE ?")
        params.append(f"%{fase_norm}%")
        filtros_aplicados["fase"] = str(fase).strip()
    if cls_norm:
        conds.append(f"{pref}classificacao = ?")
        params.append(cls_norm)
        filtros_aplicados["classificacao"] = cls_norm
    if arquivo and str(arquivo).strip():
        arq_norm = normalizar_nome_fte(arquivo)
        conds.append(f"UPPER(strip_accents(COALESCE({pref}nome_arquivo, ''))) LIKE ?")
        params.append(f"%{arq_norm}%")
        filtros_aplicados["arquivo"] = str(arquivo).strip()

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    return where_sql, params, filtros_aplicados


def _resolver_dimensao_fte(dimensao: str) -> str:
    chave = normalizar_nome_fte(dimensao).lower().replace(" ", "_")
    canon = _ALIASES_DIMENSAO_FTE.get(chave)
    if canon and canon in DIMENSOES_DETALHAMENTO_FTE_PERMITIDAS:
        return canon
    permitidas = ", ".join(DIMENSOES_DETALHAMENTO_FTE_PERMITIDAS)
    raise ValueError(f"Dimensão inválida: '{dimensao}'. Dimensões permitidas: {permitidas}.")


def listar_periodos_fte(caminho_banco: Path | str | None = None) -> dict[str, Any]:
    """Lista todas as datas, arquivos carregados e resumo diário da base FTE & Recadastro."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
            "total_visitas": 0,
            "total_dias": 0,
            "datas_disponiveis": [],
            "por_data": [],
            "arquivos": [],
            "regionais_disponiveis": [],
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        total_visitas = int(con.execute(f"SELECT COUNT(*) FROM {VIEW_VISITAS_FTE}").fetchone()[0] or 0)
        rows_datas = con.execute(
            f"""
            SELECT
                data_iso,
                MIN(dia_semana) AS dia_semana,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT agente_norm) AS agentes_ativos
            FROM {VIEW_VISITAS_FTE}
            WHERE data_iso IS NOT NULL AND data_iso <> ''
            GROUP BY data_iso
            ORDER BY data_iso ASC
            """
        ).fetchall()

        arquivos_rows = con.execute(
            f"""
            SELECT
                nome_arquivo,
                formato,
                total_linhas_lidas,
                total_registros_validos,
                duplicados_ignorados
            FROM {TABELA_ARQUIVOS_FTE}
            ORDER BY carregado_em DESC, nome_arquivo ASC
            """
        ).fetchall()

        regionais_rows = con.execute(
            f"""
            SELECT DISTINCT regional
            FROM {TABELA_AGENTES_FTE}
            ORDER BY regional ASC
            """
        ).fetchall()

    por_data: list[dict[str, Any]] = []
    for data_iso, dia_sem, total, vendas, ausente, recusa, fraude, outros, ag_ativos in rows_datas:
        tot_i = int(total or 0)
        ven_i = int(vendas or 0)
        por_data.append(
            {
                "data_iso": str(data_iso),
                "dia_semana": str(dia_sem or ""),
                "total_visitas": tot_i,
                "vendas": ven_i,
                "ausente": int(ausente or 0),
                "recusa": int(recusa or 0),
                "fraude": int(fraude or 0),
                "outros": int(outros or 0),
                "taxa_conversao_pct": _taxa_pct(ven_i, tot_i),
                "agentes_ativos": int(ag_ativos or 0),
            }
        )

    datas_disponiveis = [item["data_iso"] for item in por_data]
    arquivos = [
        {
            "nome_arquivo": str(r[0]),
            "formato": str(r[1]),
            "total_linhas_lidas": int(r[2] or 0),
            "total_registros_validos": int(r[3] or 0),
            "duplicados_ignorados": int(r[4] or 0),
        }
        for r in arquivos_rows
    ]

    return {
        "encontrado": total_visitas > 0,
        "total_visitas": total_visitas,
        "total_dias": len(datas_disponiveis),
        "data_min": datas_disponiveis[0] if datas_disponiveis else None,
        "data_max": datas_disponiveis[-1] if datas_disponiveis else None,
        "datas_disponiveis": datas_disponiveis,
        "por_data": por_data,
        "arquivos": arquivos,
        "regionais_disponiveis": [str(r[0]) for r in regionais_rows if r[0]],
    }


def contar_agentes_equipes_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
) -> dict[str, Any]:
    """Conta agentes, equipes e regionais cadastradas vs. ativas em campo (com fora-da-lista)."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        where_vis, params_vis, filtros_apl = _construir_where_visitas_fte(
            con,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
        )

        conds_cad: list[str] = ["COALESCE(ativo, TRUE) = TRUE"]
        params_cad: list[Any] = []
        if regional and str(regional).strip():
            conds_cad.append("UPPER(strip_accents(COALESCE(regional, ''))) LIKE ?")
            params_cad.append(f"%{normalizar_nome_fte(regional)}%")
        if equipe and str(equipe).strip():
            conds_cad.append("UPPER(strip_accents(COALESCE(equipe, ''))) LIKE ?")
            params_cad.append(f"%{normalizar_nome_fte(equipe)}%")
        where_cad = f"WHERE {' AND '.join(conds_cad)}"

        cad_rows = con.execute(
            f"""
            SELECT nome_oficial_norm, nome_oficial, regional, equipe
            FROM {TABELA_AGENTES_FTE}
            {where_cad}
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """,
            params_cad,
        ).fetchall()

        ativos_rows = con.execute(
            f"""
            SELECT
                COALESCE(agente_oficial_norm, agente_norm) AS chave,
                MIN(agente_oficial) AS agente_nome,
                MIN(regional) AS regional,
                MIN(equipe) AS equipe,
                BOOL_OR(agente_cadastrado) AS cadastrado,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas
            FROM {VIEW_VISITAS_FTE}
            {where_vis}
            GROUP BY 1
            """,
            params_vis,
        ).fetchall()

    mapa_ativos_cad: dict[str, dict[str, Any]] = {}
    fora_lista: list[dict[str, Any]] = []
    for chave, ag_nome, reg, eq, cadastrado, tot_v, ven_v in ativos_rows:
        if bool(cadastrado):
            mapa_ativos_cad[str(chave)] = {
                "total_visitas": int(tot_v or 0),
                "vendas": int(ven_v or 0),
                "regional": str(reg or ""),
                "equipe": str(eq or ""),
            }
        else:
            fora_lista.append(
                {
                    "agente": str(ag_nome or chave),
                    "total_visitas": int(tot_v or 0),
                    "vendas": int(ven_v or 0),
                }
            )

    fora_lista.sort(key=lambda x: (-x["total_visitas"], x["agente"]))

    resumo_reg: dict[str, dict[str, Any]] = {}
    resumo_eq: dict[tuple[str, str], dict[str, Any]] = {}
    agentes_cadastrados_ativos = 0

    for norm, nome_of, reg, eq in cad_rows:
        stats = mapa_ativos_cad.get(str(norm))
        ativo_campo = stats is not None
        if ativo_campo:
            agentes_cadastrados_ativos += 1

        reg_bucket = resumo_reg.setdefault(
            str(reg),
            {
                "regional": str(reg),
                "equipes_set": set(),
                "equipes_ativas_set": set(),
                "agentes_cadastrados": 0,
                "agentes_ativos": 0,
                "total_visitas": 0,
                "vendas": 0,
            },
        )
        reg_bucket["equipes_set"].add(str(eq))
        reg_bucket["agentes_cadastrados"] += 1
        if ativo_campo:
            reg_bucket["equipes_ativas_set"].add(str(eq))
            reg_bucket["agentes_ativos"] += 1
            reg_bucket["total_visitas"] += stats["total_visitas"]
            reg_bucket["vendas"] += stats["vendas"]

        eq_key = (str(reg), str(eq))
        eq_bucket = resumo_eq.setdefault(
            eq_key,
            {
                "regional": str(reg),
                "equipe": str(eq),
                "agentes_cadastrados": 0,
                "agentes_ativos": 0,
                "total_visitas": 0,
                "vendas": 0,
            },
        )
        eq_bucket["agentes_cadastrados"] += 1
        if ativo_campo:
            eq_bucket["agentes_ativos"] += 1
            eq_bucket["total_visitas"] += stats["total_visitas"]
            eq_bucket["vendas"] += stats["vendas"]

    por_regional = []
    for item in sorted(resumo_reg.values(), key=lambda r: (-r["total_visitas"], r["regional"])):
        por_regional.append(
            {
                "regional": item["regional"],
                "equipes_cadastradas": len(item["equipes_set"]),
                "equipes_ativas": len(item["equipes_ativas_set"]),
                "agentes_cadastrados": item["agentes_cadastrados"],
                "agentes_ativos": item["agentes_ativos"],
                "total_visitas": item["total_visitas"],
                "vendas": item["vendas"],
                "taxa_conversao_pct": _taxa_pct(item["vendas"], item["total_visitas"]),
            }
        )

    por_equipe = []
    for item in sorted(resumo_eq.values(), key=lambda e: (-e["total_visitas"], e["equipe"])):
        por_equipe.append(
            {
                "regional": item["regional"],
                "equipe": item["equipe"],
                "agentes_cadastrados": item["agentes_cadastrados"],
                "agentes_ativos": item["agentes_ativos"],
                "total_visitas": item["total_visitas"],
                "vendas": item["vendas"],
                "taxa_conversao_pct": _taxa_pct(item["vendas"], item["total_visitas"]),
            }
        )

    total_cad = len(cad_rows)
    total_eq_cad = len(resumo_eq)
    total_reg_cad = len(resumo_reg)
    total_eq_ativas = sum(1 for e in resumo_eq.values() if e["agentes_ativos"] > 0)
    total_reg_ativas = sum(1 for r in resumo_reg.values() if r["agentes_ativos"] > 0)

    return {
        "encontrado": total_cad > 0 or len(ativos_rows) > 0,
        "total_agentes_cadastrados": total_cad,
        "total_equipes_cadastradas": total_eq_cad,
        "total_regionais_cadastradas": total_reg_cad,
        "agentes_cadastrados_ativos": agentes_cadastrados_ativos,
        "agentes_cadastrados_sem_visita": max(0, total_cad - agentes_cadastrados_ativos),
        "agentes_fora_lista": len(fora_lista),
        "total_agentes_ativos": agentes_cadastrados_ativos + len(fora_lista),
        "total_equipes_ativas": total_eq_ativas,
        "total_regionais_ativas": total_reg_ativas,
        "lista_agentes_fora_lista": fora_lista,
        "por_regional": por_regional,
        "por_equipe": por_equipe,
        "filtros_aplicados": filtros_apl,
    }


def consultar_producao_categorias_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    municipio: str | None = None,
    fase: str | None = None,
    agente: str | None = None,
    arquivo: str | None = None,
) -> dict[str, Any]:
    """Retorna produção pelas 5 categorias oficiais FTE e Taxa de Conversão (%)."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        where_sql, params, filtros_apl = _construir_where_visitas_fte(
            con,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
            agente=agente,
            municipio=municipio,
            fase=fase,
            arquivo=arquivo,
        )

        tot_row = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS total_vendas,
                COUNT(DISTINCT agente_norm) AS agentes_ativos,
                COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_com_producao,
                SUM(CASE WHEN possui_gps THEN 1 ELSE 0 END) AS total_gps
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            """,
            params,
        ).fetchone()

        cls_rows = con.execute(
            f"""
            SELECT classificacao, COUNT(*) AS qtd
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            GROUP BY classificacao
            """,
            params,
        ).fetchall()

    total_visitas = int(tot_row[0] or 0)
    total_vendas = int(tot_row[1] or 0)
    agentes_ativos = int(tot_row[2] or 0)
    dias_prod = int(tot_row[3] or 0)
    total_gps = int(tot_row[4] or 0)

    contagens = {cat: 0 for cat in CLASSIFICACOES_FTE}
    for cat, qtd in cls_rows:
        if cat in contagens:
            contagens[cat] = int(qtd or 0)

    categorias = [
        {
            "classificacao": cat,
            "quantidade": contagens[cat],
            "percentual_pct": _taxa_pct(contagens[cat], total_visitas),
        }
        for cat in CLASSIFICACOES_FTE
    ]

    return {
        "encontrado": total_visitas > 0,
        "total_visitas": total_visitas,
        "total_vendas": total_vendas,
        "taxa_conversao_pct": _taxa_pct(total_vendas, total_visitas),
        "categorias": categorias,
        "categorias_mapa": contagens,
        "agentes_ativos": agentes_ativos,
        "dias_com_producao": dias_prod,
        "media_visitas_por_dia": round(total_visitas / dias_prod, 2) if dias_prod > 0 else 0.0,
        "cobertura_gps_pct": _taxa_pct(total_gps, total_visitas, casas=1),
        "observacao_vendas": "VENDAS corresponde exclusivamente aos registros com situação 'SE LIGA - RECADASTRO'.",
        "filtros_aplicados": filtros_apl,
    }


def consultar_detalhamento_campo_fte(
    caminho_banco: Path | str | None = None,
    *,
    dimensao: str,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    classificacao: str | None = None,
    top_n: int = 15,
) -> dict[str, Any]:
    """Detalha visitas e conversão por um campo operacional seguro (ex.: fase, sit_imovel, matricula)."""
    dim_canon = _resolver_dimensao_fte(dimensao)
    limite = max(1, min(int(top_n or 15), 100))

    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        where_sql, params, filtros_apl = _construir_where_visitas_fte(
            con,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
            classificacao=classificacao,
        )

        expr_bruta = f"NULLIF(TRIM(CAST({dim_canon} AS VARCHAR)), '')"
        if dim_canon == "tipo_apontamento":
            expr_grupo = f"UPPER(COALESCE({expr_bruta}, '(Não informado)'))"
            expr_rotulo = f"MODE(COALESCE({expr_bruta}, '(Não informado)'))"
        else:
            expr_grupo = f"COALESCE({expr_bruta}, '(Não informado)')"
            expr_rotulo = expr_grupo

        tot_row = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN {expr_bruta} IS NOT NULL THEN 1 ELSE 0 END) AS preenchidos
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            """,
            params,
        ).fetchone()

        total_visitas = int(tot_row[0] or 0)
        preenchidos = int(tot_row[1] or 0)
        nao_informados = max(0, total_visitas - preenchidos)

        rows = con.execute(
            f"""
            SELECT
                {expr_rotulo} AS valor,
                COUNT(*) AS quantidade,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            GROUP BY {expr_grupo}
            ORDER BY quantidade DESC, valor ASC
            """,
            params,
        ).fetchall()

    itens = []
    for valor, qtd, vendas, ausente, recusa, fraude, outros in rows[:limite]:
        qtd_i = int(qtd or 0)
        ven_i = int(vendas or 0)
        itens.append(
            {
                "valor": str(valor),
                "quantidade": qtd_i,
                "percentual_pct": _taxa_pct(qtd_i, total_visitas),
                "vendas": ven_i,
                "ausente": int(ausente or 0),
                "recusa": int(recusa or 0),
                "fraude": int(fraude or 0),
                "outros": int(outros or 0),
                "taxa_conversao_pct": _taxa_pct(ven_i, qtd_i),
            }
        )

    return {
        "encontrado": total_visitas > 0,
        "dimensao": dim_canon,
        "total_visitas": total_visitas,
        "registros_preenchidos": preenchidos,
        "registros_nao_informados": nao_informados,
        "cobertura_pct": _taxa_pct(preenchidos, total_visitas, casas=1),
        "total_categorias_distintas": len(rows),
        "itens": itens,
        "filtros_aplicados": filtros_apl,
    }


def avaliar_metas_fte(
    caminho_banco: Path | str | None = None,
    *,
    meta_por_agente: int = 50,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    incluir_zerados: bool = True,
    agrupar_por: str = "agente",
) -> dict[str, Any]:
    """Avalia o atingimento da meta individual por agente (e proporcional por equipe/regional)."""
    meta_eff = max(0, int(meta_por_agente))
    agrup_norm = normalizar_nome_fte(agrupar_por or "agente").lower()
    if agrup_norm not in {"agente", "equipe", "regional"}:
        raise ValueError("`agrupar_por` deve ser 'agente', 'equipe' ou 'regional'.")

    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        total_banco = int(con.execute(f"SELECT COUNT(*) FROM {VIEW_VISITAS_FTE}").fetchone()[0] or 0)
        if total_banco == 0:
            return {
                "encontrado": False,
                "erro": "Nenhuma visita carregada na base FTE ainda. Importe arquivos CSV/Excel em Painel & Configurações.",
                "meta_por_agente": meta_eff,
            }

        where_vis, params_vis, filtros_apl = _construir_where_visitas_fte(
            con,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
        )

        conds_cad: list[str] = ["COALESCE(ativo, TRUE) = TRUE"]
        params_cad: list[Any] = []
        if regional and str(regional).strip():
            conds_cad.append("UPPER(strip_accents(COALESCE(regional, ''))) LIKE ?")
            params_cad.append(f"%{normalizar_nome_fte(regional)}%")
        if equipe and str(equipe).strip():
            conds_cad.append("UPPER(strip_accents(COALESCE(equipe, ''))) LIKE ?")
            params_cad.append(f"%{normalizar_nome_fte(equipe)}%")
        where_cad = f"WHERE {' AND '.join(conds_cad)}"

        agentes_rows = con.execute(
            f"""
            SELECT nome_oficial_norm, nome_oficial, regional, equipe
            FROM {TABELA_AGENTES_FTE}
            {where_cad}
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """,
            params_cad,
        ).fetchall()

        visitas_rows = con.execute(
            f"""
            SELECT
                agente_oficial_norm,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_trabalhados
            FROM {VIEW_VISITAS_FTE}
            {where_vis}
            {"AND" if where_vis else "WHERE"} agente_cadastrado = TRUE
            GROUP BY agente_oficial_norm
            """,
            params_vis,
        ).fetchall()

        fora_rows = con.execute(
            f"""
            SELECT
                MIN(agente_original) AS agente_original,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas
            FROM {VIEW_VISITAS_FTE}
            {where_vis}
            {"AND" if where_vis else "WHERE"} agente_cadastrado = FALSE
            GROUP BY agente_norm
            ORDER BY total_visitas DESC, agente_original ASC
            """,
            params_vis,
        ).fetchall()

    mapa_vis = {
        str(r[0]): {
            "total_visitas": int(r[1] or 0),
            "vendas": int(r[2] or 0),
            "ausente": int(r[3] or 0),
            "recusa": int(r[4] or 0),
            "fraude": int(r[5] or 0),
            "outros": int(r[6] or 0),
            "dias_trabalhados": int(r[7] or 0),
        }
        for r in visitas_rows
        if r[0]
    }

    todos_agentes_completo: list[dict[str, Any]] = []
    por_eq_map: dict[tuple[str, str], dict[str, Any]] = {}
    por_reg_map: dict[str, dict[str, Any]] = {}

    for norm, nome_of, reg, eq in agentes_rows:
        st = mapa_vis.get(str(norm), {})
        tot = int(st.get("total_visitas", 0))
        ven = int(st.get("vendas", 0))
        aus = int(st.get("ausente", 0))
        rec = int(st.get("recusa", 0))
        fra = int(st.get("fraude", 0))
        out = int(st.get("outros", 0))
        dias = int(st.get("dias_trabalhados", 0))

        pct_meta = _taxa_pct(tot, meta_eff, casas=1) if meta_eff > 0 else (100.0 if tot >= 0 else 0.0)
        bateu = tot >= meta_eff
        faltante = max(0, meta_eff - tot)
        excedente = max(0, tot - meta_eff)
        media_dia = round(tot / dias, 2) if dias > 0 else 0.0

        item_ag = {
            "agente_oficial": str(nome_of),
            "regional": str(reg),
            "equipe": str(eq),
            "total_visitas": tot,
            "vendas": ven,
            "ausente": aus,
            "recusa": rec,
            "fraude": fra,
            "outros": out,
            "taxa_conversao_pct": _taxa_pct(ven, tot),
            "meta": meta_eff,
            "percentual_atingido": pct_meta,
            "saldo_faltante": faltante,
            "excedente": excedente,
            "bateu_meta": bateu,
            "dias_trabalhados": dias,
            "media_diaria_visitas": media_dia,
        }
        todos_agentes_completo.append(item_ag)

        eq_b = por_eq_map.setdefault(
            (str(reg), str(eq)),
            {
                "equipe": str(eq),
                "regional": str(reg),
                "agentes_cadastrados": 0,
                "agentes_ativos": 0,
                "agentes_bateram_meta": 0,
                "total_visitas": 0,
                "vendas": 0,
                "ausente": 0,
                "recusa": 0,
                "fraude": 0,
                "outros": 0,
            },
        )
        eq_b["agentes_cadastrados"] += 1
        if tot > 0:
            eq_b["agentes_ativos"] += 1
        if bateu:
            eq_b["agentes_bateram_meta"] += 1
        eq_b["total_visitas"] += tot
        eq_b["vendas"] += ven
        eq_b["ausente"] += aus
        eq_b["recusa"] += rec
        eq_b["fraude"] += fra
        eq_b["outros"] += out

        reg_b = por_reg_map.setdefault(
            str(reg),
            {
                "regional": str(reg),
                "equipes_set": set(),
                "agentes_cadastrados": 0,
                "agentes_ativos": 0,
                "agentes_bateram_meta": 0,
                "total_visitas": 0,
                "vendas": 0,
                "ausente": 0,
                "recusa": 0,
                "fraude": 0,
                "outros": 0,
            },
        )
        reg_b["equipes_set"].add(str(eq))
        reg_b["agentes_cadastrados"] += 1
        if tot > 0:
            reg_b["agentes_ativos"] += 1
        if bateu:
            reg_b["agentes_bateram_meta"] += 1
        reg_b["total_visitas"] += tot
        reg_b["vendas"] += ven
        reg_b["ausente"] += aus
        reg_b["recusa"] += rec
        reg_b["fraude"] += fra
        reg_b["outros"] += out

    todos_agentes_completo.sort(
        key=lambda x: (-x["total_visitas"], -x["percentual_atingido"], x["agente_oficial"])
    )
    bateram = [a for a in todos_agentes_completo if a["bateu_meta"]]
    nao_bateram_completo = [a for a in todos_agentes_completo if not a["bateu_meta"]]
    total_zerados = sum(1 for a in todos_agentes_completo if a["total_visitas"] == 0)

    todos_exibidos = (
        todos_agentes_completo
        if incluir_zerados
        else [a for a in todos_agentes_completo if a["total_visitas"] > 0]
    )
    nao_bateram_exibidos = (
        nao_bateram_completo
        if incluir_zerados
        else [a for a in nao_bateram_completo if a["total_visitas"] > 0]
    )

    por_equipe: list[dict[str, Any]] = []
    for item in por_eq_map.values():
        meta_eq = meta_eff * item["agentes_cadastrados"]
        tot = item["total_visitas"]
        pct = _taxa_pct(tot, meta_eq, casas=1) if meta_eq > 0 else (100.0 if tot >= 0 else 0.0)
        por_equipe.append(
            {
                **item,
                "taxa_conversao_pct": _taxa_pct(item["vendas"], tot),
                "meta_equipe": meta_eq,
                "percentual_atingido": pct,
                "saldo_faltante": max(0, meta_eq - tot),
                "excedente": max(0, tot - meta_eq),
                "bateu_meta": tot >= meta_eq,
            }
        )
    por_equipe.sort(key=lambda e: (-e["percentual_atingido"], -e["total_visitas"], e["equipe"]))

    por_regional: list[dict[str, Any]] = []
    for item in por_reg_map.values():
        meta_reg = meta_eff * item["agentes_cadastrados"]
        tot = item["total_visitas"]
        pct = _taxa_pct(tot, meta_reg, casas=1) if meta_reg > 0 else (100.0 if tot >= 0 else 0.0)
        por_regional.append(
            {
                "regional": item["regional"],
                "equipes_cadastradas": len(item["equipes_set"]),
                "agentes_cadastrados": item["agentes_cadastrados"],
                "agentes_ativos": item["agentes_ativos"],
                "agentes_bateram_meta": item["agentes_bateram_meta"],
                "total_visitas": tot,
                "vendas": item["vendas"],
                "ausente": item["ausente"],
                "recusa": item["recusa"],
                "fraude": item["fraude"],
                "outros": item["outros"],
                "taxa_conversao_pct": _taxa_pct(item["vendas"], tot),
                "meta_regional": meta_reg,
                "percentual_atingido": pct,
                "saldo_faltante": max(0, meta_reg - tot),
                "excedente": max(0, tot - meta_reg),
                "bateu_meta": tot >= meta_reg,
            }
        )
    por_regional.sort(key=lambda r: (-r["percentual_atingido"], -r["total_visitas"], r["regional"]))

    fora_periodo = [
        {
            "agente": str(r[0]),
            "total_visitas": int(r[1] or 0),
            "vendas": int(r[2] or 0),
        }
        for r in fora_rows
    ]

    total_vis_cad = sum(a["total_visitas"] for a in todos_agentes_completo)
    total_ven_cad = sum(a["vendas"] for a in todos_agentes_completo)
    total_vis_periodo = total_vis_cad + sum(f["total_visitas"] for f in fora_periodo)
    total_ven_periodo = total_ven_cad + sum(f["vendas"] for f in fora_periodo)
    total_avaliados = len(todos_agentes_completo)

    return {
        "encontrado": total_avaliados > 0,
        "meta_por_agente": meta_eff,
        "agrupar_por": agrup_norm,
        "incluir_zerados": bool(incluir_zerados),
        "total_visitas_periodo": total_vis_periodo,
        "total_vendas_periodo": total_ven_periodo,
        "taxa_conversao_periodo_pct": _taxa_pct(total_ven_periodo, total_vis_periodo),
        "total_agentes_avaliados": total_avaliados,
        "total_bateram_meta": len(bateram),
        "total_nao_bateram_meta": len(nao_bateram_completo),
        "total_zerados": total_zerados,
        "taxa_atingimento_agentes_pct": _taxa_pct(len(bateram), total_avaliados, casas=1),
        "bateram_meta": bateram,
        "nao_bateram_meta": nao_bateram_exibidos,
        "todos_agentes": todos_exibidos,
        "por_equipe": por_equipe,
        "por_regional": por_regional,
        "agentes_fora_lista_no_periodo": fora_periodo,
        "filtros_aplicados": filtros_apl,
    }


def consultar_ritmo_fte(
    caminho_banco: Path | str | None = None,
    *,
    granularidade: str = "ambos",
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    agente: str | None = None,
) -> dict[str, Any]:
    """Calcula ritmo diário, horário (via DATAHORAFIM) e por dia da semana no contrato FTE."""
    gran = normalizar_nome_fte(granularidade or "ambos").lower()
    if gran not in {"diario", "horario", "ambos"}:
        raise ValueError("`granularidade` deve ser 'diario', 'horario' ou 'ambos'.")

    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        where_sql, params, filtros_apl = _construir_where_visitas_fte(
            con,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
            agente=agente,
        )

        tot_row = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS total_vendas,
                COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_com_producao
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            """,
            params,
        ).fetchone()

        dias_rows = con.execute(
            f"""
            SELECT
                data_iso,
                MIN(dia_semana) AS dia_semana,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT agente_norm) AS agentes_ativos
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            {"AND" if where_sql else "WHERE"} data_iso IS NOT NULL AND data_iso <> ''
            GROUP BY data_iso
            ORDER BY data_iso ASC
            """,
            params,
        ).fetchall()

        horas_rows = con.execute(
            f"""
            SELECT
                hora_cheia,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT agente_norm) AS agentes_ativos
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            {"AND" if where_sql else "WHERE"} hora_cheia IS NOT NULL
            GROUP BY hora_cheia
            ORDER BY hora_cheia ASC
            """,
            params,
        ).fetchall()

        dsem_rows = con.execute(
            f"""
            SELECT
                dia_semana,
                {_ORDEM_DIAS_SEMANA_SQL} AS ord_dia,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas,
                COUNT(DISTINCT data_iso) AS qtd_datas
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            {"AND" if where_sql else "WHERE"} dia_semana IS NOT NULL AND dia_semana <> ''
            GROUP BY dia_semana, ord_dia
            ORDER BY ord_dia ASC
            """,
            params,
        ).fetchall()

    total_visitas = int(tot_row[0] or 0)
    total_vendas = int(tot_row[1] or 0)
    dias_prod = int(tot_row[2] or 0)

    por_dia = []
    for data_iso, dsem, tot, ven, aus, rec, fra, out, ags in dias_rows:
        tot_i = int(tot or 0)
        ven_i = int(ven or 0)
        ags_i = int(ags or 0)
        por_dia.append(
            {
                "data_iso": str(data_iso),
                "dia_semana": str(dsem or ""),
                "total_visitas": tot_i,
                "vendas": ven_i,
                "ausente": int(aus or 0),
                "recusa": int(rec or 0),
                "fraude": int(fra or 0),
                "outros": int(out or 0),
                "taxa_conversao_pct": _taxa_pct(ven_i, tot_i),
                "agentes_ativos": ags_i,
                "media_por_agente": round(tot_i / ags_i, 2) if ags_i > 0 else 0.0,
            }
        )

    por_hora = []
    for hora_cheia, tot, ven, aus, rec, fra, out, ags in horas_rows:
        hh = int(hora_cheia)
        tot_i = int(tot or 0)
        ven_i = int(ven or 0)
        por_hora.append(
            {
                "hora_cheia": hh,
                "hora_rotulo": f"{hh:02d}h",
                "total_visitas": tot_i,
                "vendas": ven_i,
                "ausente": int(aus or 0),
                "recusa": int(rec or 0),
                "fraude": int(fra or 0),
                "outros": int(out or 0),
                "taxa_conversao_pct": _taxa_pct(ven_i, tot_i),
                "agentes_ativos": int(ags or 0),
            }
        )

    por_dia_semana = []
    for dsem, _, tot, ven, qtd_datas in dsem_rows:
        tot_i = int(tot or 0)
        ven_i = int(ven or 0)
        qd = int(qtd_datas or 0)
        por_dia_semana.append(
            {
                "dia_semana": str(dsem),
                "total_visitas": tot_i,
                "vendas": ven_i,
                "taxa_conversao_pct": _taxa_pct(ven_i, tot_i),
                "qtd_datas": qd,
                "media_visitas_por_data": round(tot_i / qd, 2) if qd > 0 else 0.0,
            }
        )

    dia_pico = max(por_dia, key=lambda x: x["total_visitas"]) if por_dia else None
    hora_pico = max(por_hora, key=lambda x: x["total_visitas"]) if por_hora else None

    return {
        "encontrado": total_visitas > 0,
        "granularidade": gran,
        "total_visitas": total_visitas,
        "total_vendas": total_vendas,
        "taxa_conversao_pct": _taxa_pct(total_vendas, total_visitas),
        "dias_com_producao": dias_prod,
        "media_visitas_por_dia": round(total_visitas / dias_prod, 2) if dias_prod > 0 else 0.0,
        "media_vendas_por_dia": round(total_vendas / dias_prod, 2) if dias_prod > 0 else 0.0,
        "dia_pico": dia_pico,
        "hora_pico": hora_pico,
        "por_dia": por_dia if gran in {"diario", "ambos"} else [],
        "por_hora": por_hora if gran in {"horario", "ambos"} else [],
        "por_dia_semana": por_dia_semana,
        "filtros_aplicados": filtros_apl,
    }


def comparar_periodos_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio_base: str | None = None,
    data_fim_base: str | None = None,
    data_inicio_comparado: str | None = None,
    data_fim_comparado: str | None = None,
    regional: str | None = None,
    top_n: int = 10,
) -> dict[str, Any]:
    """Compara dois períodos/datas no contrato FTE (padrão: penúltima vs. última data)."""
    limite = max(1, min(int(top_n or 10), 50))
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        if not datas_disp:
            return {
                "encontrado": False,
                "erro": "Nenhuma visita com data válida carregada na base FTE.",
                "datas_disponiveis": [],
            }

        todos_vazios = not any([data_inicio_base, data_fim_base, data_inicio_comparado, data_fim_comparado])
        if todos_vazios:
            if len(datas_disp) < 2:
                return {
                    "encontrado": False,
                    "erro": (
                        f"A base possui apenas 1 data ({datas_disp[0]}). Para comparar dois períodos "
                        "ou dias, carregue relatórios de pelo menos duas datas distintas."
                    ),
                    "datas_disponiveis": datas_disp,
                }
            di_base = df_base = datas_disp[-2]
            di_comp = df_comp = datas_disp[-1]
        else:
            di_base = _normalizar_data_filtro_fte(data_inicio_base, datas_disp)
            df_base = _normalizar_data_filtro_fte(data_fim_base, datas_disp) or di_base
            di_base = di_base or df_base
            di_comp = _normalizar_data_filtro_fte(data_inicio_comparado, datas_disp)
            df_comp = _normalizar_data_filtro_fte(data_fim_comparado, datas_disp) or di_comp
            di_comp = di_comp or df_comp
            if not di_base or not df_base or not di_comp or not df_comp:
                raise ValueError(
                    "Informe datas para os dois períodos (base e comparado) ou omita todas para comparar as duas últimas datas."
                )

        def _resumir_periodo(d_ini: str, d_fim: str) -> dict[str, Any]:
            w_sql, params, _ = _construir_where_visitas_fte(
                con,
                data_inicio=d_ini,
                data_fim=d_fim,
                regional=regional,
            )
            row = con.execute(
                f"""
                SELECT
                    COUNT(*) AS total_visitas,
                    SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                    SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                    SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                    SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                    SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                    COUNT(DISTINCT agente_norm) AS agentes_ativos,
                    COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_ativos
                FROM {VIEW_VISITAS_FTE}
                {w_sql}
                """,
                params,
            ).fetchone()
            tot = int(row[0] or 0)
            ven = int(row[1] or 0)
            return {
                "data_inicio": d_ini,
                "data_fim": d_fim,
                "rotulo": d_ini if d_ini == d_fim else f"{d_ini} a {d_fim}",
                "total_visitas": tot,
                "vendas": ven,
                "ausente": int(row[2] or 0),
                "recusa": int(row[3] or 0),
                "fraude": int(row[4] or 0),
                "outros": int(row[5] or 0),
                "taxa_conversao_pct": _taxa_pct(ven, tot),
                "agentes_ativos": int(row[6] or 0),
                "dias_ativos": int(row[7] or 0),
            }

        def _agrupar_periodo(d_ini: str, d_fim: str, col_grupo: str) -> dict[str, dict[str, int]]:
            w_sql, params, _ = _construir_where_visitas_fte(
                con,
                data_inicio=d_ini,
                data_fim=d_fim,
                regional=regional,
            )
            if col_grupo == "tipo_apontamento":
                expr_g = "UPPER(COALESCE(NULLIF(TRIM(tipo_apontamento), ''), '(Não informado)'))"
                expr_r = "MODE(COALESCE(NULLIF(TRIM(tipo_apontamento), ''), '(Não informado)'))"
            elif col_grupo == "agente":
                expr_g = "agente_oficial"
                expr_r = "agente_oficial"
            else:
                expr_g = f"COALESCE(NULLIF(TRIM({col_grupo}), ''), 'SEM CADASTRO')"
                expr_r = expr_g
            rows = con.execute(
                f"""
                SELECT
                    {expr_g} AS chave,
                    {expr_r} AS rotulo,
                    MIN(regional) AS regional,
                    MIN(equipe) AS equipe,
                    COUNT(*) AS total_visitas,
                    SUM(CASE WHEN eh_venda THEN 1 ELSE 0 END) AS vendas
                FROM {VIEW_VISITAS_FTE}
                {w_sql}
                GROUP BY {expr_g}
                """,
                params,
            ).fetchall()
            return {
                str(r[0]): {
                    "rotulo": str(r[1]),
                    "regional": str(r[2] or ""),
                    "equipe": str(r[3] or ""),
                    "total_visitas": int(r[4] or 0),
                    "vendas": int(r[5] or 0),
                }
                for r in rows
            }

        p_base = _resumir_periodo(di_base, df_base)
        p_comp = _resumir_periodo(di_comp, df_comp)

        reg_base = _agrupar_periodo(di_base, df_base, "regional")
        reg_comp = _agrupar_periodo(di_comp, df_comp, "regional")
        eq_base = _agrupar_periodo(di_base, df_base, "equipe")
        eq_comp = _agrupar_periodo(di_comp, df_comp, "equipe")
        ag_base = _agrupar_periodo(di_base, df_base, "agente")
        ag_comp = _agrupar_periodo(di_comp, df_comp, "agente")
        ap_base = _agrupar_periodo(di_base, df_base, "tipo_apontamento")
        ap_comp = _agrupar_periodo(di_comp, df_comp, "tipo_apontamento")

    def _montar_deltas(
        mapa_b: dict[str, dict[str, Any]],
        mapa_c: dict[str, dict[str, Any]],
        campo_nome: str,
        incluir_equipe: bool = False,
    ) -> list[dict[str, Any]]:
        chaves = sorted(set(mapa_b.keys()) | set(mapa_c.keys()))
        lista: list[dict[str, Any]] = []
        for k in chaves:
            b = mapa_b.get(k, {})
            c = mapa_c.get(k, {})
            vb = int(b.get("total_visitas", 0))
            vc = int(c.get("total_visitas", 0))
            ven_b = int(b.get("vendas", 0))
            ven_c = int(c.get("vendas", 0))
            item: dict[str, Any] = {
                campo_nome: c.get("rotulo") or b.get("rotulo") or k,
                "visitas_base": vb,
                "visitas_comparado": vc,
                "delta_visitas": vc - vb,
                "variacao_visitas_pct": _variacao_pct_fte(vb, vc),
                "vendas_base": ven_b,
                "vendas_comparado": ven_c,
                "delta_vendas": ven_c - ven_b,
            }
            reg_val = c.get("regional") or b.get("regional")
            if reg_val and campo_nome != "regional":
                item["regional"] = reg_val
            if incluir_equipe:
                item["equipe"] = c.get("equipe") or b.get("equipe") or ""
            lista.append(item)
        return lista

    deltas_reg = sorted(
        _montar_deltas(reg_base, reg_comp, "regional"),
        key=lambda x: (-abs(x["delta_visitas"]), x["regional"]),
    )
    deltas_eq = _montar_deltas(eq_base, eq_comp, "equipe")
    deltas_ag = _montar_deltas(ag_base, ag_comp, "agente", incluir_equipe=True)
    deltas_ap = sorted(
        _montar_deltas(ap_base, ap_comp, "tipo_apontamento"),
        key=lambda x: (-abs(x["delta_visitas"]), x["tipo_apontamento"]),
    )[:limite]

    altas_eq = sorted(
        [x for x in deltas_eq if x["delta_visitas"] > 0],
        key=lambda x: (-x["delta_visitas"], x["equipe"]),
    )[:limite]
    quedas_eq = sorted(
        [x for x in deltas_eq if x["delta_visitas"] < 0],
        key=lambda x: (x["delta_visitas"], x["equipe"]),
    )[:limite]

    altas_ag = sorted(
        [x for x in deltas_ag if x["delta_visitas"] > 0],
        key=lambda x: (-x["delta_visitas"], x["agente"]),
    )[:limite]
    quedas_ag = sorted(
        [x for x in deltas_ag if x["delta_visitas"] < 0],
        key=lambda x: (x["delta_visitas"], x["agente"]),
    )[:limite]

    variacao_geral = {
        "delta_visitas": p_comp["total_visitas"] - p_base["total_visitas"],
        "variacao_visitas_pct": _variacao_pct_fte(p_base["total_visitas"], p_comp["total_visitas"]),
        "delta_vendas": p_comp["vendas"] - p_base["vendas"],
        "variacao_vendas_pct": _variacao_pct_fte(p_base["vendas"], p_comp["vendas"]),
        "delta_conversao_pp": round(p_comp["taxa_conversao_pct"] - p_base["taxa_conversao_pct"], 2),
        "delta_ausente": p_comp["ausente"] - p_base["ausente"],
        "delta_recusa": p_comp["recusa"] - p_base["recusa"],
        "delta_fraude": p_comp["fraude"] - p_base["fraude"],
        "delta_outros": p_comp["outros"] - p_base["outros"],
        "delta_agentes_ativos": p_comp["agentes_ativos"] - p_base["agentes_ativos"],
    }

    return {
        "encontrado": (p_base["total_visitas"] + p_comp["total_visitas"]) > 0,
        "datas_disponiveis": datas_disp,
        "regional_filtro": regional,
        "periodo_base": p_base,
        "periodo_comparado": p_comp,
        "variacao_geral": variacao_geral,
        "por_regional": deltas_reg,
        "maiores_altas_equipes": altas_eq,
        "maiores_quedas_equipes": quedas_eq,
        "maiores_altas_agentes": altas_ag,
        "maiores_quedas_agentes": quedas_ag,
        "variacao_tipos_apontamento": deltas_ap,
    }


def consultar_ranking_fte(
    caminho_banco: Path | str | None = None,
    *,
    nivel: str = "equipe",
    metrica: str = "total_visitas",
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    top_n: int = 15,
    ordem: str = "desc",
) -> dict[str, Any]:
    """Gera ranking determinístico por regional, equipe, agente ou município."""
    nivel_chave = normalizar_nome_fte(nivel or "equipe").lower().replace(" ", "_")
    nivel_canon = _ALIASES_NIVEL_RANKING_FTE.get(nivel_chave)
    if not nivel_canon:
        raise ValueError(
            f"Nível de ranking inválido: '{nivel}'. Use: {', '.join(NIVEIS_RANKING_FTE_PERMITIDOS)}."
        )

    met_chave = normalizar_nome_fte(metrica or "total_visitas").lower().replace(" ", "_")
    met_canon = _ALIASES_METRICA_RANKING_FTE.get(met_chave)
    if not met_canon:
        raise ValueError(
            f"Métrica de ranking inválida: '{metrica}'. Use: {', '.join(METRICAS_RANKING_FTE_PERMITIDAS)}."
        )

    ord_norm = normalizar_nome_fte(ordem or "desc").lower()
    if ord_norm not in {"desc", "asc"}:
        ord_norm = "desc"
    limite = max(1, min(int(top_n or 15), 100))

    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "encontrado": False,
            "erro": "Banco FTE ainda não inicializado.",
        }

    if nivel_canon == "regional":
        expr_nome = "COALESCE(NULLIF(TRIM(regional), ''), 'SEM CADASTRO')"
        extra_cols = ""
    elif nivel_canon == "equipe":
        expr_nome = "COALESCE(NULLIF(TRIM(equipe), ''), 'SEM CADASTRO')"
        extra_cols = ", MIN(regional) AS regional"
    elif nivel_canon == "agente":
        expr_nome = "agente_oficial"
        extra_cols = ", MIN(regional) AS regional, MIN(equipe) AS equipe"
    else:
        expr_nome = "COALESCE(NULLIF(TRIM(municipio), ''), '(Não informado)')"
        extra_cols = ""

    with abrir_conexao_fte(destino, read_only=True) as con:
        where_sql, params, filtros_apl = _construir_where_visitas_fte(
            con,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
        )

        rows = con.execute(
            f"""
            SELECT
                {expr_nome} AS nome,
                COUNT(*) AS total_visitas,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_trabalhados
                {extra_cols}
            FROM {VIEW_VISITAS_FTE}
            {where_sql}
            GROUP BY {expr_nome}
            """,
            params,
        ).fetchall()

    total_geral = sum(int(r[1] or 0) for r in rows)
    itens_brutos: list[dict[str, Any]] = []
    for r in rows:
        tot = int(r[1] or 0)
        ven = int(r[2] or 0)
        dias = int(r[7] or 0)
        item: dict[str, Any] = {
            "nome": str(r[0]),
            "total_visitas": tot,
            "vendas": ven,
            "ausente": int(r[3] or 0),
            "recusa": int(r[4] or 0),
            "fraude": int(r[5] or 0),
            "outros": int(r[6] or 0),
            "taxa_conversao_pct": _taxa_pct(ven, tot),
            "participacao_pct": _taxa_pct(tot, total_geral),
            "dias_trabalhados": dias,
            "media_diaria_visitas": round(tot / dias, 2) if dias > 0 else 0.0,
        }
        if nivel_canon == "equipe":
            item["regional"] = str(r[8] or "")
        elif nivel_canon == "agente":
            item["regional"] = str(r[8] or "")
            item["equipe"] = str(r[9] or "")
        itens_brutos.append(item)

    reverso = ord_norm == "desc"
    itens_ordenados = sorted(
        itens_brutos,
        key=lambda x: (-x[met_canon], -x["total_visitas"], x["nome"])
        if reverso
        else (x[met_canon], x["total_visitas"], x["nome"]),
    )

    itens_finais = []
    for idx, item in enumerate(itens_ordenados[:limite], start=1):
        itens_finais.append({"posicao": idx, **item})

    return {
        "encontrado": total_geral > 0,
        "nivel": nivel_canon,
        "metrica": met_canon,
        "ordem": ord_norm,
        "total_itens_distintos": len(itens_ordenados),
        "total_visitas_geral": total_geral,
        "itens": itens_finais,
        "filtros_aplicados": filtros_apl,
    }


# -----------------------------------------------------------------------------
# Painel de Produção, Metas & Relatórios FTE (Fase 9 — 100% LGPD-Safe)
# -----------------------------------------------------------------------------
_ORDEM_REGIONAIS_FTE: tuple[str, ...] = (
    "REGIONAL SUL",
    "REGIONAL NORTE",
    "REGIONAL METROPOLITANA",
)

_MAPA_ALIAS_REGIONAL_FTE: dict[str, str] = {
    "SUL": "REGIONAL SUL",
    "REGIONAL SUL": "REGIONAL SUL",
    "NORTE": "REGIONAL NORTE",
    "REGIONAL NORTE": "REGIONAL NORTE",
    "METROPOLITANA": "REGIONAL METROPOLITANA",
    "METROPOLITANO": "REGIONAL METROPOLITANA",
    "REGIONAL METROPOLITANA": "REGIONAL METROPOLITANA",
    "METRO": "REGIONAL METROPOLITANA",
    "SEM CADASTRO": "SEM CADASTRO",
}


def _ordenar_regionais_fte(regionais: Sequence[str]) -> list[str]:
    """Ordena regionais seguindo a ordem oficial (Sul, Norte, Metropolitana) e SEM CADASTRO ao final."""
    ordem_map = {reg: idx for idx, reg in enumerate(_ORDEM_REGIONAIS_FTE)}
    unicas = {str(r).strip() for r in regionais if str(r or "").strip()}

    def _chave(reg: str) -> tuple[int, int, str]:
        norm = normalizar_nome_fte(reg)
        if norm == "SEM CADASTRO":
            return (2, 0, norm)
        if norm in ordem_map:
            return (0, ordem_map[norm], norm)
        return (1, 0, norm)

    return sorted(unicas, key=_chave)


def _normalizar_filtro_regionais_fte(regionais: Sequence[str] | None) -> set[str]:
    """Normaliza nomes curtos ou completos de regionais para filtragem consistente."""
    resultado: set[str] = set()
    for reg in regionais or ():
        norm = normalizar_nome_fte(reg)
        if not norm:
            continue
        resultado.add(_MAPA_ALIAS_REGIONAL_FTE.get(norm, norm))
        resultado.add(norm)
    return resultado


def _higienizar_lista_municipios(valores: Any) -> list[str]:
    """Higieniza listas retornadas por DuckDB `LIST(DISTINCT ...)` removendo nulos e vazios."""
    if valores is None:
        return []
    unicos: set[str] = set()
    for item in valores:
        if item is None:
            continue
        txt = str(item).strip()
        if txt:
            unicos.add(txt)
    return sorted(unicos, key=lambda x: normalizar_nome_fte(x))


def _formatar_data_br_iso(data_iso: str) -> str:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(data_iso or "").strip())
    if not m:
        return str(data_iso or "")
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"


def _formatar_periodo_label_fte(
    data_inicio: str | None,
    data_fim: str | None,
    datas_encontradas: Sequence[str],
) -> str:
    """Formata o rótulo legível do período selecionado em DD/MM/AAAA."""
    di = data_inicio or (datas_encontradas[0] if datas_encontradas else None)
    df_ = data_fim or (datas_encontradas[-1] if datas_encontradas else None)
    if di and df_:
        if di == df_:
            return _formatar_data_br_iso(di)
        return f"{_formatar_data_br_iso(di)} a {_formatar_data_br_iso(df_)}"
    if di:
        return f"A partir de {_formatar_data_br_iso(di)}"
    if df_:
        return f"Até {_formatar_data_br_iso(df_)}"
    return "Todo o período"


def obter_opcoes_filtros_painel_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
) -> dict[str, Any]:
    """Retorna opções de filtros dinâmicos do painel `Produção & Metas` FTE (100% LGPD-safe)."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    if not banco_fte_existe_e_valido(destino):
        return {
            "datas_disponiveis": [],
            "data_min": None,
            "data_max": None,
            "arquivos": [],
            "nomes_arquivos": [],
            "regionais": [],
            "equipes": [],
            "equipes_por_regional": {},
            "classificacoes": list(CLASSIFICACOES_FTE),
            "municipios": [],
        }

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None

        arquivos_rows = con.execute(
            f"""
            SELECT id_arquivo, nome_arquivo, total_registros_validos
            FROM {TABELA_ARQUIVOS_FTE}
            ORDER BY carregado_em DESC, nome_arquivo ASC
            """
        ).fetchall()
        arquivos_lista = [
            {
                "id_arquivo": str(r[0]),
                "nome_arquivo": str(r[1]),
                "total_registros_validos": int(r[2] or 0),
            }
            for r in arquivos_rows
        ]
        nomes_arquivos = sorted({a["nome_arquivo"] for a in arquivos_lista})

        ag_rows = con.execute(
            f"""
            SELECT DISTINCT regional, equipe
            FROM {TABELA_AGENTES_FTE}
            WHERE COALESCE(ativo, TRUE) = TRUE
            ORDER BY regional ASC, equipe ASC
            """
        ).fetchall()

        conds_vis: list[str] = ["municipio IS NOT NULL", "TRIM(municipio) <> ''"]
        params_vis: list[Any] = []
        if di:
            conds_vis.append("data_iso >= ?")
            params_vis.append(di)
        if df_:
            conds_vis.append("data_iso <= ?")
            params_vis.append(df_)
        where_mun = f"WHERE {' AND '.join(conds_vis)}"
        mun_rows = con.execute(
            f"SELECT DISTINCT TRIM(municipio) AS mun FROM {VIEW_VISITAS_FTE} {where_mun} ORDER BY 1",
            params_vis,
        ).fetchall()
        municipios_raw = [str(r[0]).strip() for r in mun_rows if r[0] and str(r[0]).strip()]

        fora_count = int(
            con.execute(
                f"SELECT COUNT(*) FROM {VIEW_VISITAS_FTE} WHERE agente_cadastrado = FALSE"
            ).fetchone()[0]
            or 0
        )

    regionais_set: set[str] = set()
    equipes_set: set[str] = set()
    equipes_por_regional: dict[str, set[str]] = {}
    for reg, eq in ag_rows:
        reg_s = str(reg or "").strip()
        eq_s = str(eq or "").strip()
        if not reg_s or not eq_s:
            continue
        regionais_set.add(reg_s)
        equipes_set.add(eq_s)
        equipes_por_regional.setdefault(reg_s, set()).add(eq_s)

    if fora_count > 0:
        regionais_set.add("SEM CADASTRO")
        equipes_set.add("SEM CADASTRO")
        equipes_por_regional.setdefault("SEM CADASTRO", set()).add("SEM CADASTRO")

    regionais_ord = _ordenar_regionais_fte(list(regionais_set))
    eq_por_reg_ord = {
        reg: sorted(equipes_por_regional.get(reg, set()))
        for reg in regionais_ord
    }

    return {
        "datas_disponiveis": datas_disp,
        "data_min": datas_disp[0] if datas_disp else None,
        "data_max": datas_disp[-1] if datas_disp else None,
        "arquivos": arquivos_lista,
        "nomes_arquivos": nomes_arquivos,
        "regionais": regionais_ord,
        "equipes": sorted(equipes_set),
        "equipes_por_regional": eq_por_reg_ord,
        "classificacoes": list(CLASSIFICACOES_FTE),
        "municipios": sorted(municipios_raw, key=lambda m: normalizar_nome_fte(m)),
    }


def consultar_painel_producao_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    arquivos: Sequence[str] | None = None,
    regionais: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    classificacoes: Sequence[str] | None = None,
    municipios: Sequence[str] | None = None,
    busca_agente: str | None = None,
    meta_por_agente: int = 50,
    ocultar_zerados: bool = False,
    incluir_fora_lista_na_tabela: bool = True,
) -> dict[str, Any]:
    """Consulta agregada 100% LGPD-safe para a visão `Produção & Metas` do FTE & Recadastro."""
    meta_eff = max(0, int(meta_por_agente))
    destino = _resolver_caminho_banco_fte(caminho_banco)

    retorno_vazio = {
        "encontrado": False,
        "periodo_label": "Sem dados",
        "meta_por_agente": meta_eff,
        "filtros_aplicados": {},
        "kpis": {
            "total": 0,
            "vendas": 0,
            "ausente": 0,
            "recusa": 0,
            "fraude": 0,
            "outros": 0,
            "taxa_conversao_pct": 0.0,
            "pct_ausente": 0.0,
            "pct_recusa": 0.0,
            "pct_fraude": 0.0,
            "pct_outros": 0.0,
            "total_regionais": 0,
            "total_equipes": 0,
            "agentes_cadastrados": 0,
            "agentes_exibidos": 0,
            "agentes_ativos": 0,
            "agentes_bateram_meta": 0,
            "meta_total": 0,
            "pct_meta_geral": 0.0,
            "total_visitas_fora_lista": 0,
            "agentes_fora_lista_no_recorte": 0,
        },
        "regionais": [],
        "equipes": [],
        "agentes": [],
        "detalhes_equipe_unica": None,
        "agentes_fora_lista": [],
    }

    if not banco_fte_existe_e_valido(destino):
        return retorno_vazio

    with abrir_conexao_fte(destino, read_only=True) as con:
        total_banco = int(con.execute(f"SELECT COUNT(*) FROM {VIEW_VISITAS_FTE}").fetchone()[0] or 0)
        if total_banco == 0:
            retorno_vazio["agentes_fora_lista"] = []
            return retorno_vazio

        datas_disp = _obter_datas_disponiveis_con(con)
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None
        if di and df_ and di > df_:
            raise ValueError(f"Período inválido: data inicial ({di}) é posterior à data final ({df_}).")

        # Cláusulas de filtro sobre `vw_visitas_fte_enriquecida`
        conds_vis: list[str] = []
        params_vis: list[Any] = []
        filtros_apl: dict[str, Any] = {}

        if di:
            conds_vis.append("data_iso >= ?")
            params_vis.append(di)
            filtros_apl["data_inicio"] = di
        if df_:
            conds_vis.append("data_iso <= ?")
            params_vis.append(df_)
            filtros_apl["data_fim"] = df_

        arqs_limpos = [str(a).strip() for a in (arquivos or ()) if str(a or "").strip()]
        if arqs_limpos:
            ph = ", ".join(["?"] * len(arqs_limpos))
            conds_vis.append(f"(nome_arquivo IN ({ph}) OR id_arquivo IN ({ph}))")
            params_vis.extend(arqs_limpos)
            params_vis.extend(arqs_limpos)
            filtros_apl["arquivos"] = arqs_limpos

        cls_limpas: list[str] = []
        for c in (classificacoes or ()):
            c_norm = _normalizar_classificacao_fte(c)
            if c_norm and c_norm not in cls_limpas:
                cls_limpas.append(c_norm)
        if cls_limpas:
            ph = ", ".join(["?"] * len(cls_limpas))
            conds_vis.append(f"classificacao IN ({ph})")
            params_vis.extend(cls_limpas)
            filtros_apl["classificacoes"] = cls_limpas

        muns_norm = [normalizar_nome_fte(m) for m in (municipios or ()) if normalizar_nome_fte(m)]
        if muns_norm:
            ph = ", ".join(["?"] * len(muns_norm))
            conds_vis.append(f"UPPER(strip_accents(COALESCE(municipio, ''))) IN ({ph})")
            params_vis.extend(muns_norm)
            filtros_apl["municipios"] = [str(m).strip() for m in (municipios or ()) if str(m or "").strip()]

        where_vis_base = f"WHERE {' AND '.join(conds_vis)}" if conds_vis else ""
        and_or_where = "AND" if where_vis_base else "WHERE"

        # Cadastro completo de agentes ativos
        agentes_rows = con.execute(
            f"""
            SELECT nome_oficial_norm, nome_oficial, regional, equipe, aliases_json
            FROM {TABELA_AGENTES_FTE}
            WHERE COALESCE(ativo, TRUE) = TRUE
            ORDER BY regional ASC, equipe ASC, nome_oficial ASC
            """
        ).fetchall()

        # Agregação de visitas por agente cadastrado no recorte
        vis_cad_rows = con.execute(
            f"""
            SELECT
                agente_oficial_norm,
                COUNT(*) AS total,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_trabalhados,
                LIST(DISTINCT NULLIF(TRIM(municipio), ''))
                    FILTER (WHERE NULLIF(TRIM(municipio), '') IS NOT NULL) AS municipios_lista
            FROM {VIEW_VISITAS_FTE}
            {where_vis_base}
            {and_or_where} agente_cadastrado = TRUE
            GROUP BY agente_oficial_norm
            """,
            params_vis,
        ).fetchall()

        # Agregação de visitas fora da lista no recorte
        vis_fora_rows = con.execute(
            f"""
            SELECT
                agente_norm,
                MIN(agente_original) AS agente_original,
                COUNT(*) AS total,
                SUM(CASE WHEN classificacao = 'VENDAS' THEN 1 ELSE 0 END) AS vendas,
                SUM(CASE WHEN classificacao = 'AUSENTE' THEN 1 ELSE 0 END) AS ausente,
                SUM(CASE WHEN classificacao = 'RECUSA' THEN 1 ELSE 0 END) AS recusa,
                SUM(CASE WHEN classificacao = 'FRAUDE' THEN 1 ELSE 0 END) AS fraude,
                SUM(CASE WHEN classificacao = 'OUTROS' THEN 1 ELSE 0 END) AS outros,
                COUNT(DISTINCT NULLIF(data_iso, '')) AS dias_trabalhados,
                LIST(DISTINCT NULLIF(TRIM(municipio), ''))
                    FILTER (WHERE NULLIF(TRIM(municipio), '') IS NOT NULL) AS municipios_lista
            FROM {VIEW_VISITAS_FTE}
            {where_vis_base}
            {and_or_where} agente_cadastrado = FALSE
            GROUP BY agente_norm
            ORDER BY total DESC, agente_original ASC
            """,
            params_vis,
        ).fetchall()

        # Pendências globais (para alerta proativo no topo)
        fora_global_rows = con.execute(
            f"""
            SELECT
                agente_norm,
                agente_original,
                total_registros,
                total_vendas,
                ultima_data
            FROM {VIEW_FORA_LISTA_FTE}
            """
        ).fetchall()

        agentes_fora_lista = [
            {
                "agente_norm": str(r[0] or ""),
                "agente_original": str(r[1] or ""),
                "total_registros": int(r[2] or 0),
                "total_vendas": int(r[3] or 0),
                "ultima_data": str(r[4] or ""),
            }
            for r in fora_global_rows
        ]

        # Mapa de produção por agente cadastrado
        mapa_cad_vis: dict[str, dict[str, Any]] = {}
        for r in vis_cad_rows:
            if not r[0]:
                continue
            mapa_cad_vis[str(r[0])] = {
                "total": int(r[1] or 0),
                "vendas": int(r[2] or 0),
                "ausente": int(r[3] or 0),
                "recusa": int(r[4] or 0),
                "fraude": int(r[5] or 0),
                "outros": int(r[6] or 0),
                "dias_trabalhados": int(r[7] or 0),
                "municipios": _higienizar_lista_municipios(r[8]),
            }

        reg_filtro_set = _normalizar_filtro_regionais_fte(regionais)
        eq_filtro_set = {normalizar_nome_fte(e) for e in (equipes or ()) if normalizar_nome_fte(e)}
        busca_norm = normalizar_nome_fte(busca_agente) if busca_agente and str(busca_agente).strip() else ""

        if reg_filtro_set:
            filtros_apl["regionais"] = [str(r).strip() for r in (regionais or ()) if str(r or "").strip()]
        if eq_filtro_set:
            filtros_apl["equipes"] = [str(e).strip() for e in (equipes or ()) if str(e or "").strip()]
        if busca_norm:
            filtros_apl["busca_agente"] = str(busca_agente).strip()
        if ocultar_zerados:
            filtros_apl["ocultar_zerados"] = True

        # Agrupar agentes cadastrados por (regional, equipe)
        por_eq_cad: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for norm, nome_of, reg, eq, aliases_json in agentes_rows:
            reg_s = str(reg or "").strip()
            eq_s = str(eq or "").strip()
            nome_s = str(nome_of or "").strip()
            norm_s = str(norm or "").strip()

            reg_norm = normalizar_nome_fte(reg_s)
            if reg_filtro_set and _MAPA_ALIAS_REGIONAL_FTE.get(reg_norm, reg_norm) not in reg_filtro_set and reg_norm not in reg_filtro_set:
                continue
            if eq_filtro_set and normalizar_nome_fte(eq_s) not in eq_filtro_set:
                continue

            aliases_list: list[str] = []
            if aliases_json:
                try:
                    parsed = json.loads(aliases_json)
                    if isinstance(parsed, list):
                        aliases_list = [str(a).strip() for a in parsed if str(a or "").strip()]
                except json.JSONDecodeError:
                    aliases_list = []

            if busca_norm:
                match_nome = busca_norm in norm_s
                match_eq = busca_norm in normalizar_nome_fte(eq_s)
                match_alias = any(busca_norm in normalizar_nome_fte(al) for al in aliases_list)
                if not (match_nome or match_eq or match_alias):
                    continue

            st_vis = mapa_cad_vis.get(norm_s, {})
            tot = int(st_vis.get("total", 0))
            ven = int(st_vis.get("vendas", 0))
            aus = int(st_vis.get("ausente", 0))
            rec = int(st_vis.get("recusa", 0))
            fra = int(st_vis.get("fraude", 0))
            out = int(st_vis.get("outros", 0))
            dias = int(st_vis.get("dias_trabalhados", 0))
            muns = list(st_vis.get("municipios", []))

            # Quando há filtro de município ou classificação ou arquivo ativo, agentes com 0 visitas no recorte
            # ainda compõem o efetivo da equipe (para meta proporcional); ocultar_zerados controla a exibição.
            pct_meta = _taxa_pct(tot, meta_eff, casas=1) if meta_eff > 0 else (100.0 if tot >= 0 else 0.0)
            bateu = tot >= meta_eff

            item_ag = {
                "nome": nome_s,
                "nome_norm": norm_s,
                "regional": reg_s,
                "equipe": eq_s,
                "agente_cadastrado": True,
                "aliases": aliases_list,
                "vendas": ven,
                "ausente": aus,
                "recusa": rec,
                "fraude": fra,
                "outros": out,
                "total": tot,
                "taxa_conversao_pct": _taxa_pct(ven, tot, casas=1),
                "meta": meta_eff,
                "pct_meta": pct_meta,
                "saldo_meta": max(0, meta_eff - tot),
                "excedente": max(0, tot - meta_eff),
                "bateu_meta": bateu,
                "dias_trabalhados": dias,
                "media_diaria": round(tot / dias, 1) if dias > 0 else 0.0,
                "municipios": muns,
                "municipios_str": ", ".join(muns) if muns else "—",
            }
            por_eq_cad.setdefault((reg_s, eq_s), []).append(item_ag)

        # Construir estruturas de Equipe e Regional mantendo a meta proporcional sobre os agentes cadastrados!
        por_regional_eqs: dict[str, list[dict[str, Any]]] = {}
        equipes_planas: list[dict[str, Any]] = []
        agentes_planos: list[dict[str, Any]] = []

        for (reg_s, eq_s), ags_todos in por_eq_cad.items():
            ags_exibidos = [a for a in ags_todos if a["total"] > 0] if ocultar_zerados else list(ags_todos)
            if ocultar_zerados and not ags_exibidos:
                continue

            tot_eq = sum(a["total"] for a in ags_todos)
            ven_eq = sum(a["vendas"] for a in ags_todos)
            aus_eq = sum(a["ausente"] for a in ags_todos)
            rec_eq = sum(a["recusa"] for a in ags_todos)
            fra_eq = sum(a["fraude"] for a in ags_todos)
            out_eq = sum(a["outros"] for a in ags_todos)
            n_cad = len(ags_todos)
            n_ativos = sum(1 for a in ags_todos if a["total"] > 0)
            n_bateram = sum(1 for a in ags_todos if a["bateu_meta"])
            meta_eq = meta_eff * n_cad
            pct_meta_eq = _taxa_pct(tot_eq, meta_eq, casas=1) if meta_eq > 0 else (100.0 if tot_eq >= 0 else 0.0)
            muns_eq = sorted({m for a in ags_todos for m in a["municipios"]}, key=lambda x: normalizar_nome_fte(x))

            eq_dict = {
                "regional": reg_s,
                "equipe": eq_s,
                "eh_sem_cadastro": False,
                "agentes_cadastrados": n_cad,
                "agentes_exibidos": len(ags_exibidos),
                "agentes_ativos": n_ativos,
                "agentes_bateram_meta": n_bateram,
                "vendas": ven_eq,
                "ausente": aus_eq,
                "recusa": rec_eq,
                "fraude": fra_eq,
                "outros": out_eq,
                "total": tot_eq,
                "taxa_conversao_pct": _taxa_pct(ven_eq, tot_eq, casas=1),
                "meta_equipe": meta_eq,
                "pct_meta": pct_meta_eq,
                "saldo_meta": max(0, meta_eq - tot_eq),
                "bateu_meta": tot_eq >= meta_eq,
                "municipios": muns_eq,
                "municipios_str": ", ".join(muns_eq) if muns_eq else "—",
                "agentes": sorted(ags_exibidos, key=lambda x: (-x["total"], -x["vendas"], x["nome"])),
            }
            por_regional_eqs.setdefault(reg_s, []).append(eq_dict)
            equipes_planas.append(eq_dict)
            agentes_planos.extend(ags_exibidos)

        # Agentes fora da lista no recorte (bloco SEM CADASTRO)
        agentes_fora_no_recorte: list[dict[str, Any]] = []
        if incluir_fora_lista_na_tabela:
            pode_sem_cad = (
                (not reg_filtro_set or "SEM CADASTRO" in reg_filtro_set)
                and (not eq_filtro_set or "SEM CADASTRO" in eq_filtro_set)
            )
            if pode_sem_cad:
                for r in vis_fora_rows:
                    norm_f = str(r[0] or "")
                    nome_orig_f = str(r[1] or norm_f)
                    if busca_norm and busca_norm not in norm_f and busca_norm not in normalizar_nome_fte(nome_orig_f):
                        continue
                    tot_f = int(r[2] or 0)
                    if ocultar_zerados and tot_f <= 0:
                        continue
                    ven_f = int(r[3] or 0)
                    aus_f = int(r[4] or 0)
                    rec_f = int(r[5] or 0)
                    fra_f = int(r[6] or 0)
                    out_f = int(r[7] or 0)
                    dias_f = int(r[8] or 0)
                    muns_f = _higienizar_lista_municipios(r[9])
                    agentes_fora_no_recorte.append(
                        {
                            "nome": nome_orig_f,
                            "nome_norm": norm_f,
                            "regional": "SEM CADASTRO",
                            "equipe": "SEM CADASTRO",
                            "agente_cadastrado": False,
                            "aliases": [],
                            "vendas": ven_f,
                            "ausente": aus_f,
                            "recusa": rec_f,
                            "fraude": fra_f,
                            "outros": out_f,
                            "total": tot_f,
                            "taxa_conversao_pct": _taxa_pct(ven_f, tot_f, casas=1),
                            "meta": 0,
                            "pct_meta": 0.0,
                            "saldo_meta": 0,
                            "excedente": 0,
                            "bateu_meta": False,
                            "dias_trabalhados": dias_f,
                            "media_diaria": round(tot_f / dias_f, 1) if dias_f > 0 else 0.0,
                            "municipios": muns_f,
                            "municipios_str": ", ".join(muns_f) if muns_f else "—",
                        }
                    )

        if agentes_fora_no_recorte:
            tot_sc = sum(a["total"] for a in agentes_fora_no_recorte)
            ven_sc = sum(a["vendas"] for a in agentes_fora_no_recorte)
            aus_sc = sum(a["ausente"] for a in agentes_fora_no_recorte)
            rec_sc = sum(a["recusa"] for a in agentes_fora_no_recorte)
            fra_sc = sum(a["fraude"] for a in agentes_fora_no_recorte)
            out_sc = sum(a["outros"] for a in agentes_fora_no_recorte)
            muns_sc = sorted(
                {m for a in agentes_fora_no_recorte for m in a["municipios"]},
                key=lambda x: normalizar_nome_fte(x),
            )
            eq_sem_cad = {
                "regional": "SEM CADASTRO",
                "equipe": "SEM CADASTRO",
                "eh_sem_cadastro": True,
                "agentes_cadastrados": 0,
                "agentes_exibidos": len(agentes_fora_no_recorte),
                "agentes_ativos": len(agentes_fora_no_recorte),
                "agentes_bateram_meta": 0,
                "vendas": ven_sc,
                "ausente": aus_sc,
                "recusa": rec_sc,
                "fraude": fra_sc,
                "outros": out_sc,
                "total": tot_sc,
                "taxa_conversao_pct": _taxa_pct(ven_sc, tot_sc, casas=1),
                "meta_equipe": 0,
                "pct_meta": 0.0,
                "saldo_meta": 0,
                "bateu_meta": False,
                "municipios": muns_sc,
                "municipios_str": ", ".join(muns_sc) if muns_sc else "—",
                "agentes": sorted(agentes_fora_no_recorte, key=lambda x: (-x["total"], x["nome"])),
            }
            por_regional_eqs.setdefault("SEM CADASTRO", []).append(eq_sem_cad)
            equipes_planas.append(eq_sem_cad)
            agentes_planos.extend(agentes_fora_no_recorte)

        # Estruturar Regionais na ordem oficial
        regionais_estruturadas: list[dict[str, Any]] = []
        for reg_nome in _ordenar_regionais_fte(list(por_regional_eqs.keys())):
            eqs_r = por_regional_eqs[reg_nome]
            tot_r = sum(e["total"] for e in eqs_r)
            ven_r = sum(e["vendas"] for e in eqs_r)
            aus_r = sum(e["ausente"] for e in eqs_r)
            rec_r = sum(e["recusa"] for e in eqs_r)
            fra_r = sum(e["fraude"] for e in eqs_r)
            out_r = sum(e["outros"] for e in eqs_r)
            ag_cad_r = sum(e["agentes_cadastrados"] for e in eqs_r)
            ag_exib_r = sum(e["agentes_exibidos"] for e in eqs_r)
            ag_at_r = sum(e["agentes_ativos"] for e in eqs_r)
            ag_bat_r = sum(e["agentes_bateram_meta"] for e in eqs_r)
            meta_r = sum(e["meta_equipe"] for e in eqs_r)
            pct_meta_r = _taxa_pct(tot_r, meta_r, casas=1) if meta_r > 0 else 0.0
            muns_r = sorted({m for e in eqs_r for m in e["municipios"]}, key=lambda x: normalizar_nome_fte(x))

            regionais_estruturadas.append(
                {
                    "regional": reg_nome,
                    "eh_sem_cadastro": reg_nome == "SEM CADASTRO",
                    "total_equipes": len(eqs_r),
                    "agentes_cadastrados": ag_cad_r,
                    "agentes_exibidos": ag_exib_r,
                    "agentes_ativos": ag_at_r,
                    "agentes_bateram_meta": ag_bat_r,
                    "vendas": ven_r,
                    "ausente": aus_r,
                    "recusa": rec_r,
                    "fraude": fra_r,
                    "outros": out_r,
                    "total": tot_r,
                    "taxa_conversao_pct": _taxa_pct(ven_r, tot_r, casas=1),
                    "meta_regional": meta_r,
                    "pct_meta": pct_meta_r,
                    "saldo_meta": max(0, meta_r - tot_r),
                    "bateu_meta": tot_r >= meta_r if meta_r > 0 else False,
                    "municipios": muns_r,
                    "municipios_str": ", ".join(muns_r) if muns_r else "—",
                    "equipes": sorted(eqs_r, key=lambda e: (-e["total"], -e["pct_meta"], e["equipe"])),
                }
            )

        # KPIs consolidados
        tot_g = sum(e["total"] for e in equipes_planas)
        ven_g = sum(e["vendas"] for e in equipes_planas)
        aus_g = sum(e["ausente"] for e in equipes_planas)
        rec_g = sum(e["recusa"] for e in equipes_planas)
        fra_g = sum(e["fraude"] for e in equipes_planas)
        out_g = sum(e["outros"] for e in equipes_planas)
        ag_cad_g = sum(e["agentes_cadastrados"] for e in equipes_planas)
        ag_exib_g = sum(e["agentes_exibidos"] for e in equipes_planas)
        ag_at_g = sum(e["agentes_ativos"] for e in equipes_planas)
        ag_bat_g = sum(e["agentes_bateram_meta"] for e in equipes_planas)
        meta_g = sum(e["meta_equipe"] for e in equipes_planas)
        pct_meta_g = _taxa_pct(tot_g, meta_g, casas=1) if meta_g > 0 else 0.0
        tot_fora_g = sum(a["total"] for a in agentes_fora_no_recorte)

        # Detalhes de Equipe Única (para PDF Mobile de 1 página)
        equipes_cadastradas_no_recorte = [e for e in equipes_planas if not e["eh_sem_cadastro"]]
        detalhes_equipe_unica: dict[str, Any] | None = None
        if len(equipes_cadastradas_no_recorte) == 1 and not agentes_fora_no_recorte:
            eq_u = equipes_cadastradas_no_recorte[0]
            conds_eq = list(conds_vis) + [
                "agente_cadastrado = TRUE",
                "UPPER(strip_accents(COALESCE(equipe, ''))) = ?",
            ]
            params_eq = list(params_vis) + [normalizar_nome_fte(eq_u["equipe"])]
            where_eq = f"WHERE {' AND '.join(conds_eq)}"

            top_ap_rows = con.execute(
                f"""
                SELECT tipo_apontamento, COUNT(*) AS qtd
                FROM {VIEW_VISITAS_FTE}
                {where_eq}
                GROUP BY tipo_apontamento
                ORDER BY qtd DESC, tipo_apontamento ASC
                LIMIT 5
                """,
                params_eq,
            ).fetchall()

            top_mun_rows = con.execute(
                f"""
                SELECT COALESCE(NULLIF(TRIM(municipio), ''), '(Não informado)') AS mun, COUNT(*) AS qtd
                FROM {VIEW_VISITAS_FTE}
                {where_eq}
                GROUP BY 1
                ORDER BY qtd DESC, 1 ASC
                LIMIT 5
                """,
                params_eq,
            ).fetchall()

            detalhes_equipe_unica = {
                **eq_u,
                "top_apontamentos": [
                    {"tipo_apontamento": str(r[0] or "N/I"), "qtd": int(r[1] or 0)}
                    for r in top_ap_rows
                ],
                "top_municipios": [
                    {"municipio": str(r[0] or "N/I"), "qtd": int(r[1] or 0)}
                    for r in top_mun_rows
                ],
            }

        datas_encontradas = [d for d in datas_disp if (not di or d >= di) and (not df_ or d <= df_)]
        periodo_label = _formatar_periodo_label_fte(di, df_, datas_encontradas)

    return {
        "encontrado": len(equipes_planas) > 0,
        "periodo_label": periodo_label,
        "meta_por_agente": meta_eff,
        "filtros_aplicados": filtros_apl,
        "kpis": {
            "total": tot_g,
            "vendas": ven_g,
            "ausente": aus_g,
            "recusa": rec_g,
            "fraude": fra_g,
            "outros": out_g,
            "taxa_conversao_pct": _taxa_pct(ven_g, tot_g, casas=1),
            "pct_ausente": _taxa_pct(aus_g, tot_g, casas=1),
            "pct_recusa": _taxa_pct(rec_g, tot_g, casas=1),
            "pct_fraude": _taxa_pct(fra_g, tot_g, casas=1),
            "pct_outros": _taxa_pct(out_g, tot_g, casas=1),
            "total_regionais": len(regionais_estruturadas),
            "total_equipes": len(equipes_planas),
            "agentes_cadastrados": ag_cad_g,
            "agentes_exibidos": ag_exib_g,
            "agentes_ativos": ag_at_g,
            "agentes_bateram_meta": ag_bat_g,
            "meta_total": meta_g,
            "pct_meta_geral": pct_meta_g,
            "total_visitas_fora_lista": tot_fora_g,
            "agentes_fora_lista_no_recorte": len(agentes_fora_no_recorte),
        },
        "regionais": regionais_estruturadas,
        "equipes": equipes_planas,
        "agentes": agentes_planos,
        "detalhes_equipe_unica": detalhes_equipe_unica,
        "agentes_fora_lista": agentes_fora_lista,
    }


# -----------------------------------------------------------------------------
# Text-to-SQL Seguro FTE (Somente Leitura + Whitelist AST + Blindagem LGPD)
# -----------------------------------------------------------------------------
def _validar_ast_sql_fte_recursivo(
    no: Any,
    ctes_em_escopo: frozenset[str],
) -> None:
    """Percorre a AST JSON do DuckDB aplicando lista branca estrita de objetos FTE e LGPD."""
    if isinstance(no, list):
        for item in no:
            _validar_ast_sql_fte_recursivo(item, ctes_em_escopo)
        return

    if not isinstance(no, dict):
        return

    tipo = no.get("type")
    classe = no.get("class")

    if tipo == "SHOW_REF":
        raise ErroSegurancaSQL(
            "Comandos DESCRIBE, SUMMARIZE e SHOW não são permitidos. Utilize apenas SELECT ou WITH."
        )

    if tipo == "TABLE_FUNCTION":
        fn_nome = str((no.get("function") or {}).get("function_name") or "desconhecida")
        raise ErroSegurancaSQL(
            f"Função de tabela '{fn_nome}' não é permitida por segurança. "
            "Consulte apenas as views/tabelas analíticas FTE autorizadas."
        )

    if isinstance(tipo, str) and tipo.endswith("_NODE") and tipo not in TIPOS_NO_CONSULTA_SQL_PERMITIDOS:
        raise ErroSegurancaSQL(f"Operação SQL '{tipo}' não é permitida. Utilize apenas SELECT/WITH.")

    if classe == "FUNCTION" or tipo == "FUNCTION":
        fn_nome = str(no.get("function_name") or "").strip().lower()
        fn_schema = str(no.get("schema") or "").strip().lower()
        fn_catalog = str(no.get("catalog") or "").strip().lower()
        if fn_catalog or (fn_schema and fn_schema != "main"):
            raise ErroSegurancaSQL(
                f"Chamada de função qualificada por catálogo/schema externo ('{fn_catalog}.{fn_schema}.{fn_nome}') não é permitida."
            )
        if fn_nome in FUNCOES_SQL_PROIBIDAS or any(
            fn_nome.startswith(pref) for pref in PREFIXOS_FUNCAO_SQL_PROIBIDOS
        ):
            raise ErroSegurancaSQL(
                f"Função SQL '{fn_nome}' bloqueada por segurança (acesso externo ou metadados de sistema)."
            )

    if classe == "COLUMN_REF" or tipo == "COLUMN_REF":
        nomes_col = no.get("column_names") or []
        for nome_col in nomes_col:
            col_lower = str(nome_col).strip().lower()
            if col_lower in COLUNAS_LGPD_FTE_SQL_PROIBIDAS:
                raise ErroSegurancaSQL(
                    f"Acesso negado por política de privacidade (LGPD): a coluna '{col_lower}' "
                    "contém dado pessoal/sensível ou coordenada restrita e nunca pode ser consultada pela IA."
                )

    if tipo == "BASE_TABLE":
        catalog = str(no.get("catalog_name") or "").strip().lower()
        schema = str(no.get("schema_name") or "").strip().lower()
        tabela = str(no.get("table_name") or "").strip().lower()

        if catalog:
            raise ErroSegurancaSQL(f"Acesso a catálogo externo '{catalog}' não é permitido.")
        if schema and schema != "main":
            raise ErroSegurancaSQL(
                f"Acesso ao schema '{schema}' não é permitido (apenas objetos analíticos do schema principal)."
            )

        eh_cte_local = (not schema) and (tabela in ctes_em_escopo)
        if not eh_cte_local and tabela not in OBJETOS_SQL_ANALITICO_FTE_PERMITIDOS:
            if tabela == TABELA_VISITAS_FTE:
                raise ErroSegurancaSQL(
                    "Acesso bloqueado por LGPD: a tabela bruta `visitas_fte` contém CPF/CNPJ, "
                    "dados pessoais de moradores e coordenadas GPS. Consulte exclusivamente a view "
                    "`vw_visitas_fte_enriquecida`."
                )
            permitidos_txt = ", ".join(sorted(OBJETOS_SQL_ANALITICO_FTE_PERMITIDOS))
            raise ErroSegurancaSQL(
                f"Objeto '{tabela}' não autorizado no contrato FTE. Objetos permitidos: {permitidos_txt}."
            )

    novo_escopo = set(ctes_em_escopo)
    cte_map = no.get("cte_map")
    if isinstance(cte_map, dict) and isinstance(cte_map.get("map"), list):
        for entrada in cte_map["map"]:
            if not isinstance(entrada, dict):
                continue
            nome_cte = str(entrada.get("key") or "").strip().lower()
            if nome_cte == TABELA_VISITAS_FTE or nome_cte.startswith("_"):
                raise ErroSegurancaSQL(
                    f"Nome de CTE '{nome_cte}' reservado/proibido por segurança."
                )
            novo_escopo.add(nome_cte)
            _validar_ast_sql_fte_recursivo(entrada.get("value"), frozenset(novo_escopo))

    escopo_filhos = frozenset(novo_escopo)
    for chave, valor in no.items():
        if chave == "cte_map":
            continue
        _validar_ast_sql_fte_recursivo(valor, escopo_filhos)


def validar_sql_analitico_fte(sql: str) -> str:
    """Valida uma consulta SQL FTE em múltiplas camadas (lexical + AST DuckDB + LGPD).

    Objetos permitidos: `vw_visitas_fte_enriquecida`, `agentes_fte`, `vw_agentes_fte_fora_lista`.
    Bloqueia `visitas_fte`, colunas LGPD/GPS, DDL/DML, múltiplos comandos e I/O externo.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ErroSegurancaSQL("A consulta SQL não pode estar vazia.")

    sql_limpo = _limpar_cerca_markdown_sql(sql)
    if len(sql_limpo) > MAX_TAMANHO_SQL_CARACTERES:
        raise ErroSegurancaSQL(
            f"Consulta SQL excede o tamanho máximo permitido ({MAX_TAMANHO_SQL_CARACTERES} caracteres)."
        )

    sem_strings = _remover_comentarios_e_strings_sql(sql_limpo).strip()
    if not sem_strings:
        raise ErroSegurancaSQL("A consulta SQL não contém instruções executáveis.")

    if sem_strings.endswith(";"):
        sem_strings = sem_strings[:-1].rstrip()
        sql_limpo = re.sub(r";\s*$", "", sql_limpo).rstrip()
    if ";" in sem_strings:
        raise ErroSegurancaSQL("Múltiplos comandos SQL separados por ';' não são permitidos.")

    m_inicio = re.match(r"^\s*([A-Za-z_]+)\b", sem_strings)
    primeiro_token = m_inicio.group(1).lower() if m_inicio else ""
    if primeiro_token not in {"select", "with"}:
        raise ErroSegurancaSQL(
            f"Comando '{primeiro_token or 'desconhecido'}' não permitido. "
            "Apenas consultas de leitura iniciadas com SELECT ou WITH são aceitas."
        )

    tokens = {t.lower() for t in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", sem_strings)}
    proibidos_encontrados = sorted(tokens & PALAVRAS_SQL_PROIBIDAS)
    if proibidos_encontrados:
        raise ErroSegurancaSQL(
            f"Palavra-chave SQL proibida detectada: {', '.join(proibidos_encontrados).upper()}. "
            "Apenas consultas SELECT/WITH de leitura são permitidas."
        )

    con_parser = duckdb.connect(":memory:", config={"enable_external_access": "false"})
    try:
        ast_json_str = con_parser.execute("SELECT json_serialize_sql(?)", [sql_limpo]).fetchone()[0]
    except Exception as exc:
        raise ErroSegurancaSQL(f"Não foi possível analisar a sintaxe SQL: {exc}") from exc
    finally:
        con_parser.close()

    ast = json.loads(ast_json_str)
    if ast.get("error"):
        msg = str(ast.get("error_message") or "Erro de sintaxe SQL.")
        if "only select statements" in msg.lower():
            raise ErroSegurancaSQL(
                "Apenas instruções SELECT/WITH são permitidas (comandos de escrita ou sistema bloqueados)."
            )
        raise ErroSegurancaSQL(f"Consulta SQL inválida: {msg}")

    statements = ast.get("statements") or []
    if len(statements) != 1:
        raise ErroSegurancaSQL("Apenas uma única consulta SELECT por chamada é permitida.")

    _validar_ast_sql_fte_recursivo(statements[0], frozenset())
    return sql_limpo


def consultar_sql_analitico_fte(
    fonte: Path | str | duckdb.DuckDBPyConnection | None = None,
    sql: str = "",
    *,
    limite_linhas: int = LIMITE_LINHAS_SQL_PADRAO,
    timeout_segundos: float = TIMEOUT_SQL_ANALITICO_SEGUNDOS,
) -> dict[str, Any]:
    """Executa uma consulta DuckDB SQL somente leitura e LGPD-safe sobre as views FTE autorizadas."""
    inicio = time.perf_counter()
    try:
        sql_validado = validar_sql_analitico_fte(sql)
    except ErroSegurancaSQL as exc:
        return {
            "encontrado": False,
            "bloqueado_seguranca": True,
            "erro": str(exc),
            "sql_solicitado": str(sql or "").strip(),
        }

    alvo: Path | duckdb.DuckDBPyConnection = (
        fonte if isinstance(fonte, duckdb.DuckDBPyConnection) else _resolver_caminho_banco_fte(fonte)
    )
    limite_efetivo = max(1, min(int(limite_linhas), LIMITE_LINHAS_SQL_MAXIMO))
    timeout_efetivo = max(0.05, min(float(timeout_segundos), TIMEOUT_SQL_ANALITICO_MAXIMO_SEGUNDOS))

    sql_encapsulado = (
        f"SELECT * FROM (\n{sql_validado}\n) AS _consulta_analitica_fte\n"
        f"LIMIT {limite_efetivo + 1}"
    )

    try:
        with _usar_conexao_sql_segura(alvo) as con:
            concluido = threading.Event()

            def _watchdog_timeout() -> None:
                if concluido.wait(timeout_efetivo):
                    return
                while not concluido.is_set():
                    try:
                        con.interrupt()
                    except Exception:
                        break
                    if concluido.wait(0.05):
                        break

            watchdog = threading.Thread(target=_watchdog_timeout, daemon=True)
            watchdog.start()
            try:
                cursor = con.execute(sql_encapsulado)
                desc = cursor.description or []
                colunas_brutas = [str(d[0]) for d in desc]
                linhas_raw = cursor.fetchall()
            finally:
                concluido.set()
                watchdog.join(timeout=1.0)
    except duckdb.InterruptException:
        return {
            "encontrado": False,
            "bloqueado_seguranca": False,
            "timeout_excedido": True,
            "erro": (
                f"A consulta excedeu o tempo máximo permitido ({timeout_efetivo:.1f}s) e foi interrompida. "
                "Simplifique a consulta, adicione filtros (ex.: por data ou regional) ou agregue os dados."
            ),
            "sql_executado": sql_validado,
        }
    except Exception as exc:
        return {
            "encontrado": False,
            "bloqueado_seguranca": False,
            "erro": f"Erro ao executar consulta SQL analítica FTE: {exc}",
            "sql_executado": sql_validado,
        }

    for col_bruta in colunas_brutas:
        if col_bruta.strip().lower() in COLUNAS_LGPD_FTE_SQL_PROIBIDAS:
            return {
                "encontrado": False,
                "bloqueado_seguranca": True,
                "erro": (
                    f"Bloqueio LGPD pós-execução: coluna restrita '{col_bruta}' detectada no resultado."
                ),
                "sql_executado": sql_validado,
            }

    truncado = len(linhas_raw) > limite_efetivo
    linhas_finais = linhas_raw[:limite_efetivo]
    colunas = _desambiguar_colunas_sql(colunas_brutas)

    linhas_serializadas = [
        {col: _serializar_valor_sql(val) for col, val in zip(colunas, row)}
        for row in linhas_finais
    ]

    duracao_ms = round((time.perf_counter() - inicio) * 1000, 1)
    return {
        "encontrado": True,
        "bloqueado_seguranca": False,
        "sql_executado": sql_validado,
        "limite_aplicado": limite_efetivo,
        "colunas": colunas,
        "total_linhas_retornadas": len(linhas_serializadas),
        "truncado": truncado,
        "duracao_ms": duracao_ms,
        "linhas": linhas_serializadas,
    }


# -----------------------------------------------------------------------------
# Consultas Geoespaciais Locais — Mapa & Rota do Dia FTE (Fase 10 — LGPD-Safe)
# -----------------------------------------------------------------------------
def _filtrar_regiao_fte_item(regional: str, reg_filtro_set: set[str]) -> bool:
    if not reg_filtro_set:
        return True
    norm = normalizar_nome_fte(regional)
    return _MAPA_ALIAS_REGIONAL_FTE.get(norm, norm) in reg_filtro_set or norm in reg_filtro_set


def obter_opcoes_filtros_mapa_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
) -> dict[str, Any]:
    """Retorna opções de filtros e cobertura GPS para `🗺️ Mapa & Rota do Dia` FTE (100% LGPD-safe)."""
    destino = _resolver_caminho_banco_fte(caminho_banco)
    vazio = {
        "datas": [],
        "datas_disponiveis": [],
        "data_min": None,
        "data_max": None,
        "nomes_arquivos": [],
        "regionais": [],
        "equipes": [],
        "equipes_por_regional": {},
        "agentes": [],
        "municipios": [],
        "bairros": [],
        "classificacoes": list(CLASSIFICACOES_FTE),
        "cobertura_gps_geral": {"total": 0, "com_gps": 0, "pct": 0.0},
    }
    if not banco_fte_existe_e_valido(destino):
        return vazio

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None

        conds: list[str] = []
        params: list[Any] = []
        if di:
            conds.append("v._data_iso >= ?")
            params.append(di)
        if df_:
            conds.append("v._data_iso <= ?")
            params.append(df_)
        where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
        and_prefix = "AND" if where_sql else "WHERE"

        cov_row = con.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE COALESCE(v._possui_gps, FALSE) = TRUE AND v._lat_norm IS NOT NULL AND v._lon_norm IS NOT NULL) AS com_gps
            FROM {TABELA_VISITAS_FTE} AS v
            {where_sql}
            """,
            params,
        ).fetchone()
        tot_geral = int(cov_row[0] or 0) if cov_row else 0
        gps_geral = int(cov_row[1] or 0) if cov_row else 0
        pct_geral = round((gps_geral / tot_geral) * 100.0, 1) if tot_geral > 0 else 0.0

        datas_rows = con.execute(
            f"""
            SELECT
                v._data_iso,
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE COALESCE(v._possui_gps, FALSE) = TRUE AND v._lat_norm IS NOT NULL AND v._lon_norm IS NOT NULL) AS com_coord,
                COUNT(DISTINCT COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente)) AS agentes
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            {where_sql}
            {and_prefix} v._data_iso IS NOT NULL AND v._data_iso <> ''
            GROUP BY 1
            ORDER BY 1 DESC
            """,
            params,
        ).fetchall()

        arquivos_rows = con.execute(
            f"SELECT DISTINCT nome_arquivo FROM {TABELA_ARQUIVOS_FTE} ORDER BY nome_arquivo ASC"
        ).fetchall()

        ag_rows = con.execute(
            f"""
            SELECT DISTINCT
                COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente_oficial
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            {where_sql}
            ORDER BY 1, 2, 3
            """,
            params,
        ).fetchall()

        mun_rows = con.execute(
            f"""
            SELECT DISTINCT TRIM(v.municipio) AS mun
            FROM {TABELA_VISITAS_FTE} AS v
            {where_sql}
            {and_prefix} v.municipio IS NOT NULL AND TRIM(v.municipio) <> ''
            ORDER BY 1
            """,
            params,
        ).fetchall()

        bairro_rows = con.execute(
            f"""
            SELECT DISTINCT TRIM(v.bairro) AS bairro
            FROM {TABELA_VISITAS_FTE} AS v
            {where_sql}
            {and_prefix} v.bairro IS NOT NULL AND TRIM(v.bairro) <> ''
            ORDER BY 1
            """,
            params,
        ).fetchall()

    datas_fmt = [
        {
            "data_iso": str(r[0]),
            "rotulo": _formatar_data_br_iso(str(r[0])),
            "total": int(r[1] or 0),
            "com_coord": int(r[2] or 0),
            "agentes": int(r[3] or 0),
        }
        for r in datas_rows
    ]

    reg_set: set[str] = set()
    eq_set: set[str] = set()
    eq_por_reg: dict[str, set[str]] = {}
    agentes_set: set[str] = set()
    for reg, eq, ag in ag_rows:
        r_s = str(reg or "").strip() or "SEM CADASTRO"
        e_s = str(eq or "").strip() or "SEM CADASTRO"
        a_s = str(ag or "").strip()
        reg_set.add(r_s)
        eq_set.add(e_s)
        eq_por_reg.setdefault(r_s, set()).add(e_s)
        if a_s:
            agentes_set.add(a_s)

    regionais_ord = _ordenar_regionais_fte(list(reg_set))
    eq_por_reg_ord = {reg: sorted(eq_por_reg.get(reg, set())) for reg in regionais_ord}

    return {
        "datas": datas_fmt,
        "datas_disponiveis": datas_disp,
        "data_min": datas_disp[0] if datas_disp else None,
        "data_max": datas_disp[-1] if datas_disp else None,
        "nomes_arquivos": [str(r[0]) for r in arquivos_rows if r[0]],
        "regionais": regionais_ord,
        "equipes": sorted(eq_set),
        "equipes_por_regional": eq_por_reg_ord,
        "agentes": sorted(agentes_set, key=lambda s: normalizar_nome_fte(s)),
        "municipios": sorted({str(r[0]).strip() for r in mun_rows if r[0]}, key=lambda s: normalizar_nome_fte(s)),
        "bairros": sorted({str(r[0]).strip() for r in bairro_rows if r[0]}, key=lambda s: normalizar_nome_fte(s)),
        "classificacoes": list(CLASSIFICACOES_FTE),
        "cobertura_gps_geral": {
            "total": tot_geral,
            "com_gps": gps_geral,
            "pct": pct_geral,
        },
    }


def consultar_pontos_mapa_fte(
    caminho_banco: Path | str | None = None,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    data_unica: date | datetime | str | None = None,
    arquivos: Sequence[str] | None = None,
    regionais: Sequence[str] | None = None,
    equipes: Sequence[str] | None = None,
    agentes: Sequence[str] | None = None,
    municipios: Sequence[str] | None = None,
    bairros: Sequence[str] | None = None,
    classificacoes: Sequence[str] | None = None,
    apenas_sergipe: bool = True,
) -> dict[str, Any]:
    """Consulta geoespacial estritamente local para `🗺️ Mapa & Rota do Dia` FTE (100% LGPD-safe).

    Nunca lê ou retorna CPF/CNPJ, nome/contatos de moradores, endereços, hidrômetros,
    `ligacao` ou observações livres. Quando o recorte possui 1 agente em 1 dia, gera
    automaticamente a `rota_dia` cronológica (`1 -> 2 -> 3...`) via `DATAHORAFIM` (`HH:MM:SS`).
    """
    destino = _resolver_caminho_banco_fte(caminho_banco)
    retorno_vazio = {
        "encontrado": False,
        "pontos": [],
        "resumo": {
            "total_registros_recorte": 0,
            "total_com_gps_valido": 0,
            "total_sem_gps": 0,
            "total_fora_sergipe": 0,
            "total_pontos_exibidos": 0,
            "cobertura_gps_pct": 0.0,
            "contagem_categorias": {c: 0 for c in ORDEM_CATEGORIAS_FTE},
            "taxa_conversao_pct": 0.0,
            "agentes_distintos": 0,
            "datas_distintas": 0,
        },
        "rota_dia": None,
        "agentes_no_recorte": [],
        "datas_no_recorte": [],
    }
    if not banco_fte_existe_e_valido(destino):
        return retorno_vazio

    with abrir_conexao_fte(destino, read_only=True) as con:
        datas_disp = _obter_datas_disponiveis_con(con)
        data_unica_iso = _normalizar_data_filtro_fte(data_unica, datas_disp) if data_unica else None
        di = _normalizar_data_filtro_fte(data_inicio, datas_disp) if data_inicio else None
        df_ = _normalizar_data_filtro_fte(data_fim, datas_disp) if data_fim else None
        if di and df_ and di > df_:
            raise ValueError(f"Período inválido: data inicial ({di}) é posterior à data final ({df_}).")

        conds: list[str] = ["1 = 1"]
        params: list[Any] = []
        if data_unica_iso:
            conds.append("v._data_iso = ?")
            params.append(data_unica_iso)
        else:
            if di:
                conds.append("v._data_iso >= ?")
                params.append(di)
            if df_:
                conds.append("v._data_iso <= ?")
                params.append(df_)

        arqs_limpos = [str(a).strip() for a in (arquivos or ()) if str(a or "").strip()]
        if arqs_limpos:
            ph = ", ".join(["?"] * len(arqs_limpos))
            conds.append(f"(ac.nome_arquivo IN ({ph}) OR v.id_arquivo IN ({ph}))")
            params.extend(arqs_limpos)
            params.extend(arqs_limpos)

        muns_norm = [normalizar_nome_fte(m) for m in (municipios or ()) if normalizar_nome_fte(m)]
        if muns_norm:
            ph = ", ".join(["?"] * len(muns_norm))
            conds.append(f"UPPER(strip_accents(COALESCE(v.municipio, ''))) IN ({ph})")
            params.extend(muns_norm)

        bairros_norm = [normalizar_nome_fte(b) for b in (bairros or ()) if normalizar_nome_fte(b)]
        if bairros_norm:
            ph = ", ".join(["?"] * len(bairros_norm))
            conds.append(f"UPPER(strip_accents(COALESCE(v.bairro, ''))) IN ({ph})")
            params.extend(bairros_norm)

        # ATENÇÃO LGPD: projeção estritamente operacional (zero PII de moradores)
        sql = f"""
            SELECT
                v.id_registro,
                v.nr_visita,
                v._data_iso,
                v.data_hora_fim,
                v._hora_str,
                v._segundos_dia,
                v._ts_ordem,
                COALESCE(a_dir.nome_oficial, a_al.nome_oficial, v.agente) AS agente_oficial,
                COALESCE(a_dir.equipe, a_al.equipe, 'SEM CADASTRO') AS equipe,
                COALESCE(a_dir.regional, a_al.regional, 'SEM CADASTRO') AS regional,
                (a_dir.nome_oficial_norm IS NOT NULL OR a_al.nome_oficial_norm IS NOT NULL) AS agente_cadastrado,
                v.classificacao,
                v.tipo_apontamento_detalhado,
                v.fase,
                v.sit_imovel,
                v.municipio,
                v.bairro,
                ac.nome_arquivo,
                v._possui_gps,
                v._lat_norm,
                v._lon_norm
            FROM {TABELA_VISITAS_FTE} AS v
            LEFT JOIN {TABELA_ARQUIVOS_FTE} AS ac ON v.id_arquivo = ac.id_arquivo
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_dir ON v._agente_norm = a_dir.nome_oficial_norm
            LEFT JOIN {TABELA_ALIASES_FTE} AS al ON v._agente_norm = al.alias_norm
            LEFT JOIN {TABELA_AGENTES_FTE} AS a_al ON al.nome_oficial_norm = a_al.nome_oficial_norm
            WHERE {' AND '.join(conds)}
            ORDER BY v._ts_ordem ASC, v.nr_visita ASC, v.id_registro ASC
        """
        rows = con.execute(sql, params).fetchall()

    reg_filtro_set = _normalizar_filtro_regionais_fte(regionais)
    eq_filtro_set = {normalizar_nome_fte(e) for e in (equipes or ()) if normalizar_nome_fte(e)}
    ag_filtro_set = {normalizar_nome_fte(a) for a in (agentes or ()) if normalizar_nome_fte(a)}
    cls_filtro_set: set[str] = set()
    for c in (classificacoes or ()):
        c_norm = _normalizar_classificacao_fte(c)
        if c_norm:
            cls_filtro_set.add(c_norm)

    total_recorte = 0
    total_sem_gps = 0
    total_fora_sergipe = 0
    total_gps_valido = 0
    contagem_categorias: dict[str, int] = {c: 0 for c in ORDEM_CATEGORIAS_FTE}
    pontos_filtrados: list[dict[str, Any]] = []
    agentes_set: set[str] = set()
    datas_set: set[str] = set()

    for r in rows:
        agente_nome = str(r[7] or "").strip()
        equipe_nome = str(r[8] or "SEM CADASTRO").strip()
        regional_nome = str(r[9] or "SEM CADASTRO").strip()

        if not _filtrar_regiao_fte_item(regional_nome, reg_filtro_set):
            continue
        if eq_filtro_set and normalizar_nome_fte(equipe_nome) not in eq_filtro_set:
            continue
        if ag_filtro_set and normalizar_nome_fte(agente_nome) not in ag_filtro_set:
            continue

        total_recorte += 1
        possui_gps = bool(r[18])
        lat_raw = r[19]
        lon_raw = r[20]
        if not possui_gps or lat_raw is None or lon_raw is None:
            total_sem_gps += 1
            continue

        lat = round(float(lat_raw), 6)
        lon = round(float(lon_raw), 6)
        if apenas_sergipe and not coordenada_dentro_de_sergipe(lat, lon):
            total_fora_sergipe += 1
            continue

        total_gps_valido += 1
        cls = str(r[11] or "OUTROS").strip().upper()
        if cls not in contagem_categorias:
            cls = "OUTROS"
        contagem_categorias[cls] += 1

        if cls_filtro_set and cls not in cls_filtro_set:
            continue

        data_iso = str(r[2] or "").strip()
        data_br = _formatar_data_br_iso(data_iso) if data_iso else ""
        if agente_nome:
            agentes_set.add(agente_nome)
        if data_iso:
            datas_set.add(data_iso)

        idx_seq = len(pontos_filtrados)
        pontos_filtrados.append(
            {
                "idx": idx_seq,
                "id_registro": str(r[0] or f"fte_{idx_seq}"),
                "nr_visita": str(r[1] or "").strip(),
                "data_iso": data_iso,
                "data": data_br,
                "data_hora_fim": str(r[3] or "").strip(),
                "hora_str": str(r[4] or "").strip(),
                "segundos_dia": int(r[5]) if r[5] is not None else None,
                "ts_ordem": str(r[6] or "").strip(),
                "agente": agente_nome,
                "equipe": equipe_nome,
                "regional": regional_nome,
                "agente_cadastrado": bool(r[10]),
                "classificacao": cls,
                "categoria": cls,
                "categoria_rotulo": obter_rotulo_categoria_fte(cls),
                "cor": obter_cor_categoria_fte(cls),
                "tipo_apontamento": str(r[12] or "").strip(),
                "fase": str(r[13] or "").strip(),
                "sit_imovel": str(r[14] or "").strip(),
                "municipio": str(r[15] or "").strip(),
                "bairro": str(r[16] or "").strip(),
                "nome_arquivo": str(r[17] or "").strip(),
                "lat": lat,
                "lon": lon,
                "google_maps_url": gerar_link_google_maps(lat, lon),
            }
        )

    cobertura_pct = round((total_gps_valido / total_recorte) * 100.0, 1) if total_recorte > 0 else 0.0
    total_exibidos = len(pontos_filtrados)
    vendas_exibidas = sum(1 for p in pontos_filtrados if p["classificacao"] == "VENDAS")
    taxa_conv_pct = round((vendas_exibidas / total_exibidos) * 100.0, 1) if total_exibidos > 0 else 0.0

    rota_dia: dict[str, Any] | None = None
    agente_unico_ativo = len(agentes_set) == 1
    dia_unico_selecionado = (
        bool(data_unica_iso)
        or (bool(di) and bool(df_) and di == df_)
        or len(datas_set) == 1
    )
    if pontos_filtrados and agente_unico_ativo and dia_unico_selecionado:
        rota_dia = construir_rota_cronologica_dia_fte(pontos_filtrados)
        pontos_filtrados = rota_dia["pontos"]

    return {
        "encontrado": True,
        "pontos": pontos_filtrados,
        "resumo": {
            "total_registros_recorte": total_recorte,
            "total_com_gps_valido": total_gps_valido,
            "total_sem_gps": total_sem_gps,
            "total_fora_sergipe": total_fora_sergipe,
            "total_pontos_exibidos": total_exibidos,
            "cobertura_gps_pct": cobertura_pct,
            "contagem_categorias": contagem_categorias,
            "taxa_conversao_pct": taxa_conv_pct,
            "agentes_distintos": len(agentes_set),
            "datas_distintas": len(datas_set),
        },
        "rota_dia": rota_dia,
        "agentes_no_recorte": sorted(agentes_set, key=lambda s: normalizar_nome_fte(s)),
        "datas_no_recorte": sorted(datas_set, reverse=True),
    }
