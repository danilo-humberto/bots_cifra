"""Motor geoespacial determinístico e exportadores LGPD-safe (Fase 5).

Responsabilidades:
- Normalização de coordenadas de Sergipe sem ponto decimal (ex.: `-1071296` -> `-10.71296`
  e `-3731189` -> `-37.31189`, incluindo formatos de 6 dígitos como `-377493` e `-999709`)
  com validação estrita pela caixa geográfica de Sergipe.
- Classificação de marcadores por cor voltada à operação de corte e religação:
  `Suspensão Concluída`, `Religação Concluída`, `Não Concluído / Improdutiva`,
  `Fora do SLA` (e `Outros Concluídos` para atividades residuais).
- Construção da Rota Cronológica do Dia (`1 -> 2 -> 3...` via `inicio_fim`) com
  cálculo geodésico de distâncias (Haversine).
- Geometria da Seleção em Laço (*Lasso*) por algoritmo *Ray-Casting*.
- Exportação LGPD-safe dos pontos circulados em CSV (`;`, UTF-8 BOM) e PDF A4 Paisagem
  (`297x210mm`) com link clicável do Google Maps — sem jamais incluir dados pessoais
  de moradores (`nome_morador`, `endereco`, `matricula`, `hidrometro`, `referencia`).
"""

from __future__ import annotations

import csv
import io
import math
import re
import unicodedata
from datetime import datetime
from typing import Any, Sequence

from fpdf import FPDF

from dominio.corte.relatorios import _texto_pdf

# -----------------------------------------------------------------------------
# Caixa geográfica de Sergipe (com margem segura para divisas BA/AL)
# Estado de Sergipe real: Lat ~[-11.57, -9.51], Lon ~[-38.25, -36.39]
# -----------------------------------------------------------------------------
SERGIPE_LAT_MIN: float = -11.75
SERGIPE_LAT_MAX: float = -9.35
SERGIPE_LON_MIN: float = -38.45
SERGIPE_LON_MAX: float = -36.20
SERGIPE_CENTRO: tuple[float, float] = (-10.9167, -37.0500)  # Aracaju / SE

# -----------------------------------------------------------------------------
# Categorias de marcadores voltadas à operação de corte e religação
# -----------------------------------------------------------------------------
CATEGORIA_SUSPENSAO: str = "suspensao_concluida"
CATEGORIA_RELIGACAO: str = "religacao_concluida"
CATEGORIA_IMPRODUTIVA: str = "nao_concluido"
CATEGORIA_FORA_SLA: str = "fora_sla"
CATEGORIA_OUTROS: str = "outros_concluidos"

ORDEM_CATEGORIAS: tuple[str, ...] = (
    CATEGORIA_SUSPENSAO,
    CATEGORIA_RELIGACAO,
    CATEGORIA_IMPRODUTIVA,
    CATEGORIA_FORA_SLA,
    CATEGORIA_OUTROS,
)

METADADOS_CATEGORIAS: dict[str, dict[str, Any]] = {
    CATEGORIA_SUSPENSAO: {
        "rotulo": "Suspensão Concluída",
        "rotulo_curto": "Suspensão",
        "cor": "#3B82F6",
        "cor_rgb": (59, 130, 246),
    },
    CATEGORIA_RELIGACAO: {
        "rotulo": "Religação Concluída",
        "rotulo_curto": "Religação",
        "cor": "#10B981",
        "cor_rgb": (16, 185, 129),
    },
    CATEGORIA_IMPRODUTIVA: {
        "rotulo": "Não Concluído / Improdutiva",
        "rotulo_curto": "Improdutiva",
        "cor": "#EF4444",
        "cor_rgb": (239, 68, 68),
    },
    CATEGORIA_FORA_SLA: {
        "rotulo": "Fora do SLA",
        "rotulo_curto": "Fora do SLA",
        "cor": "#F59E0B",
        "cor_rgb": (245, 158, 11),
    },
    CATEGORIA_OUTROS: {
        "rotulo": "Outros Concluídos",
        "rotulo_curto": "Outros",
        "cor": "#8B5CF6",
        "cor_rgb": (139, 92, 246),
    },
}

# -----------------------------------------------------------------------------
# Categorias de marcadores para a operação de Cadastro & Vistoria
# -----------------------------------------------------------------------------
CATEGORIA_CAD_VIABILIDADE: str = "cad_viabilidade"
CATEGORIA_CAD_COMERCIAL: str = "cad_servicos_comerciais"
CATEGORIA_CAD_VISTORIA: str = "cad_vistoria"
CATEGORIA_CAD_VERIFICACAO: str = "cad_verificacao"
CATEGORIA_CAD_IMPRODUTIVA: str = "cad_nao_concluido"
CATEGORIA_CAD_FORA_SLA: str = "cad_fora_sla"
CATEGORIA_CAD_OUTROS: str = "cad_outros"

ORDEM_CATEGORIAS_CADASTRO: tuple[str, ...] = (
    CATEGORIA_CAD_VIABILIDADE,
    CATEGORIA_CAD_COMERCIAL,
    CATEGORIA_CAD_VISTORIA,
    CATEGORIA_CAD_VERIFICACAO,
    CATEGORIA_CAD_IMPRODUTIVA,
    CATEGORIA_CAD_FORA_SLA,
    CATEGORIA_CAD_OUTROS,
)

METADADOS_CATEGORIAS_CADASTRO: dict[str, dict[str, Any]] = {
    CATEGORIA_CAD_VIABILIDADE: {
        "rotulo": "Viabilidade",
        "rotulo_curto": "Viabilidade",
        "cor": "#3B82F6",
        "cor_rgb": (59, 130, 246),
    },
    CATEGORIA_CAD_COMERCIAL: {
        "rotulo": "Serviços Comerciais",
        "rotulo_curto": "Serv. Comerciais",
        "cor": "#10B981",
        "cor_rgb": (16, 185, 129),
    },
    CATEGORIA_CAD_VISTORIA: {
        "rotulo": "Vistoria",
        "rotulo_curto": "Vistoria",
        "cor": "#8B5CF6",
        "cor_rgb": (139, 92, 246),
    },
    CATEGORIA_CAD_VERIFICACAO: {
        "rotulo": "Verificação",
        "rotulo_curto": "Verificação",
        "cor": "#06B6D4",
        "cor_rgb": (6, 182, 212),
    },
    CATEGORIA_CAD_IMPRODUTIVA: {
        "rotulo": "Não Concluído / Improdutiva",
        "rotulo_curto": "Improdutiva",
        "cor": "#EF4444",
        "cor_rgb": (239, 68, 68),
    },
    CATEGORIA_CAD_FORA_SLA: {
        "rotulo": "Fora do SLA",
        "rotulo_curto": "Fora do SLA",
        "cor": "#F59E0B",
        "cor_rgb": (245, 158, 11),
    },
    CATEGORIA_CAD_OUTROS: {
        "rotulo": "Outros Concluídos",
        "rotulo_curto": "Outros",
        "cor": "#64748B",
        "cor_rgb": (100, 116, 139),
    },
}

_TODOS_METADADOS_CATEGORIAS: dict[str, dict[str, Any]] = {
    **METADADOS_CATEGORIAS,
    **METADADOS_CATEGORIAS_CADASTRO,
}

# Campos estritamente operacionais permitidos em exportações da Seleção em Laço (LGPD-safe)
COLUNAS_EXPORTACAO_LACO: tuple[tuple[str, str], ...] = (
    ("ordem_servico", "Ordem de Serviço"),
    ("data", "Data"),
    ("inicio_fim", "Horário (Início - Fim)"),
    ("equipe", "Equipe / Colaborador"),
    ("codigo_equipe", "Código Equipe"),
    ("tipo_veiculo", "Veículo"),
    ("regional", "Regional"),
    ("cidade", "Cidade"),
    ("bairro", "Bairro"),
    ("tipo_atividade", "Tipo de Atividade"),
    ("descricao_servico", "Descrição do Serviço"),
    ("status_atividade", "Status"),
    ("categoria_rotulo", "Classificação Mapa"),
    ("sla_status", "SLA"),
    ("motivo_nao_execucao", "Motivo Não Execução"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    ("google_maps_url", "Link Google Maps"),
)

_REGEX_INICIO_FIM = re.compile(
    r"^\s*([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\s*-\s*([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\s*$"
)
_REGEX_INTEIRO_ZERO_DECIMAL = re.compile(r"^[+-]?\d+\.0+$")


# -----------------------------------------------------------------------------
# 1. Normalização de Coordenadas e Validação Geográfica (Sergipe)
# -----------------------------------------------------------------------------
def _normalizar_texto_chave(texto: Any) -> str:
    if texto is None:
        return ""
    s = unicodedata.normalize("NFKD", str(texto).strip())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(s.lower().split())


def _normalizar_eixo(raw: Any, vmin: float, vmax: float) -> float | None:
    """Normaliza uma coordenada isolada (latitude ou longitude) para a faixa `[vmin, vmax]`.

    Regras defensivas:
    - Aceita ponto ou vírgula como separador decimal.
    - Só reescalona por potência de 10 (`v / 10^k`) quando o valor veio sem ponto decimal
      (ex.: `-1071296`, `-3731189`, `-377493`, `-999709`) ou com artefato `.0` de Excel
      para números fora da faixa `[-90, 90]`.
    - Se o texto já veio com decimal real fora de Sergipe (ex.: `-48.71914`), rejeita
      para evitar distorcer coordenadas corrompidas de outros estados/países.
    """
    if raw is None:
        return None
    s = str(raw).strip().replace(" ", "").replace(",", ".")
    if not s or s.lower() in {"nan", "none", "null", "na", "-"}:
        return None

    try:
        valor = float(s)
    except ValueError:
        return None

    if not math.isfinite(valor) or valor == 0.0:
        return None

    # Caso 1: já está dentro da caixa esperada
    if vmin <= valor <= vmax:
        return round(valor, 6)

    # Caso 2: veio sem o sinal negativo (hemisfério Sul/Oeste)
    if vmin <= -valor <= vmax:
        return round(-valor, 6)

    # Determina se o dado original era inteiro sem separador decimal (ou artefato `.0` do Excel)
    tem_ponto = "." in s
    eh_inteiro_ou_artefato_excel = (not tem_ponto) or (
        bool(_REGEX_INTEIRO_ZERO_DECIMAL.match(s)) and abs(valor) > 90.0
    )
    if not eh_inteiro_ou_artefato_excel:
        return None

    # Caso 3: sem ponto decimal -> reescalona por 10^k (trata 6, 7, 8+ dígitos e lat -9.xxx)
    for k in range(1, 10):
        cand = valor / (10**k)
        if vmin <= cand <= vmax:
            return round(cand, 6)
        if vmin <= -cand <= vmax:
            return round(-cand, 6)

    return None


def normalizar_coordenada_sergipe(
    coord_x: Any,
    coord_y: Any,
) -> tuple[float, float] | None:
    """Normaliza `(coordenada_x, coordenada_y)` para `(lat, lon)` válidos em Sergipe.

    Na base TOA de Sergipe, `coordenada_x` representa a longitude (ex.: `-3731189` -> `-37.31189`)
    e `coordenada_y` representa a latitude (ex.: `-1071296` -> `-10.71296`).
    Como as faixas de latitude (`[-11.75, -9.35]`) e longitude (`[-38.45, -36.20]`) são
    completamente disjuntas, também detecta e corrige automaticamente caso `x` e `y` venham
    trocados em alguma carga futura.

    Retorna `(lat, lon)` arredondados para 6 casas decimais ou `None` se ausente/inválido/fora
    da caixa geográfica de Sergipe.
    """
    if coord_x is None or coord_y is None:
        return None

    lon = _normalizar_eixo(coord_x, SERGIPE_LON_MIN, SERGIPE_LON_MAX)
    lat = _normalizar_eixo(coord_y, SERGIPE_LAT_MIN, SERGIPE_LAT_MAX)
    if lat is not None and lon is not None:
        return (lat, lon)

    # Fallback seguro: verifica se X veio como latitude e Y como longitude
    lat_inv = _normalizar_eixo(coord_x, SERGIPE_LAT_MIN, SERGIPE_LAT_MAX)
    lon_inv = _normalizar_eixo(coord_y, SERGIPE_LON_MIN, SERGIPE_LON_MAX)
    if lat_inv is not None and lon_inv is not None:
        return (lat_inv, lon_inv)

    return None


def coordenada_dentro_de_sergipe(lat: float, lon: float) -> bool:
    """Valida se um par `(lat, lon)` está dentro da caixa geográfica de Sergipe."""
    return (
        SERGIPE_LAT_MIN <= float(lat) <= SERGIPE_LAT_MAX
        and SERGIPE_LON_MIN <= float(lon) <= SERGIPE_LON_MAX
    )


def gerar_link_google_maps(lat: float, lon: float) -> str:
    """Gera URL direta clicável para abrir o ponto no Google Maps."""
    return f"https://www.google.com/maps?q={float(lat):.6f},{float(lon):.6f}"


# -----------------------------------------------------------------------------
# 2. Classificação de Marcadores para a Operação de Corte e Religação
# -----------------------------------------------------------------------------
def classificar_marcador_operacao(
    status_norm: str | None,
    tipo_atividade: str | None,
    dentro_do_sla: bool | None,
    *,
    destacar_fora_sla: bool = True,
) -> str:
    """Classifica uma OS em uma das categorias de cor operacionais do mapa.

    Ordem de precedência (quando `destacar_fora_sla=True`):
    1. `nao_concluido`: `status_norm == 'nao concluido'` (Improdutiva).
    2. `fora_sla`: `dentro_do_sla is False` em atividades concluídas.
    3. `suspensao_concluida`: concluída do tipo Suspensão / Supressão / Corte.
    4. `religacao_concluida`: concluída do tipo Religação.
    5. `outros_concluidos`: demais atividades concluídas ou outros status.
    """
    st_chave = _normalizar_texto_chave(status_norm)
    tipo_chave = _normalizar_texto_chave(tipo_atividade)

    if st_chave in {"nao concluido", "improdutiva", "improdutivo"}:
        return CATEGORIA_IMPRODUTIVA

    if destacar_fora_sla and dentro_do_sla is False:
        return CATEGORIA_FORA_SLA

    if st_chave == "concluido":
        if any(tok in tipo_chave for tok in ("suspens", "supress", "corte")):
            return CATEGORIA_SUSPENSAO
        if "relig" in tipo_chave:
            return CATEGORIA_RELIGACAO
        return CATEGORIA_OUTROS

    if "nao" in st_chave and "concluid" in st_chave:
        return CATEGORIA_IMPRODUTIVA

    return CATEGORIA_OUTROS


def classificar_marcador_cadastro(
    status_norm: str | None,
    tipo_atividade: str | None,
    dentro_do_sla: bool | None,
    *,
    destacar_fora_sla: bool = True,
) -> str:
    """Classifica uma OS de Cadastro & Vistoria nas categorias operacionais do mapa."""
    st_chave = _normalizar_texto_chave(status_norm)
    tipo_chave = _normalizar_texto_chave(tipo_atividade)

    if st_chave in {"nao concluido", "improdutiva", "improdutivo"} or (
        "nao" in st_chave and "concluid" in st_chave
    ):
        return CATEGORIA_CAD_IMPRODUTIVA

    if destacar_fora_sla and dentro_do_sla is False:
        return CATEGORIA_CAD_FORA_SLA

    if "viabilidade" in tipo_chave:
        return CATEGORIA_CAD_VIABILIDADE
    if "comerc" in tipo_chave:
        return CATEGORIA_CAD_COMERCIAL
    if "vistoria" in tipo_chave:
        return CATEGORIA_CAD_VISTORIA
    if "verific" in tipo_chave:
        return CATEGORIA_CAD_VERIFICACAO
    return CATEGORIA_CAD_OUTROS


def obter_cor_categoria(categoria: str) -> str:
    return str(_TODOS_METADADOS_CATEGORIAS.get(categoria, METADADOS_CATEGORIAS[CATEGORIA_OUTROS])["cor"])


def obter_rotulo_categoria(categoria: str) -> str:
    return str(_TODOS_METADADOS_CATEGORIAS.get(categoria, METADADOS_CATEGORIAS[CATEGORIA_OUTROS])["rotulo"])


# -----------------------------------------------------------------------------
# 3. Rota Cronológica do Dia (via `inicio_fim`) e Distância Haversine
# -----------------------------------------------------------------------------
def extrair_horario_inicio_fim(
    inicio_fim: str | None,
) -> tuple[int | None, int | None, str, str]:
    """Extrai minutos desde 00:00 e strings `HH:MM` de um campo `inicio_fim`.

    Trata virada de meia-noite (`fim < inicio` -> `min_fim += 1440`).
    Retorna `(min_inicio, min_fim, hora_inicio, hora_fim)`.
    """
    if not inicio_fim:
        return (None, None, "", "")

    match = _REGEX_INICIO_FIM.match(str(inicio_fim))
    if not match:
        return (None, None, "", "")

    h1, m1 = int(match.group(1)), int(match.group(2))
    h2, m2 = int(match.group(4)), int(match.group(5))
    min_ini = h1 * 60 + m1
    min_fim = h2 * 60 + m2
    if min_fim < min_ini:
        min_fim += 1440

    return (min_ini, min_fim, f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}")


def distancia_haversine_km(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
    """Calcula a distância geodésica em quilômetros entre dois pontos `(lat, lon)`."""
    raio_terra_km = 6371.0088
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    d_phi = math.radians(float(lat2) - float(lat1))
    d_lambda = math.radians(float(lon2) - float(lon1))

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(raio_terra_km * c, 3)


def construir_rota_cronologica_dia(pontos: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Ordena pontos de 1 equipe em 1 dia por `inicio_fim` e numera `1 -> 2 -> 3...`.

    Calcula distância em linha reta entre paradas consecutivas (Haversine), distância total
    estimada da rota, primeiro/último horário e resumo de execução.
    """
    enriquecidos: list[tuple[tuple[int, int, int, str], dict[str, Any]]] = []
    for idx, pt in enumerate(pontos):
        min_ini, min_fim, h_ini, h_fim = extrair_horario_inicio_fim(pt.get("inicio_fim"))
        tem_hora = min_ini is not None
        chave_ord = (
            0 if tem_hora else 1,
            min_ini if min_ini is not None else 999999,
            min_fim if min_fim is not None else 999999,
            str(pt.get("ordem_servico") or pt.get("id") or f"{idx:06d}"),
        )
        copia = dict(pt)
        copia["min_inicio"] = min_ini
        copia["min_fim"] = min_fim
        copia["hora_inicio"] = h_ini
        copia["hora_fim"] = h_fim
        copia["tem_horario"] = tem_hora
        enriquecidos.append((chave_ord, copia))

    enriquecidos.sort(key=lambda item: item[0])

    pontos_ordenados: list[dict[str, Any]] = []
    coords_linha: list[list[float]] = []
    distancia_acumulada = 0.0
    prev: dict[str, Any] | None = None

    for seq, (_, item) in enumerate(enriquecidos, start=1):
        item["ordem_rota"] = seq
        if prev is not None:
            dist_km = distancia_haversine_km(
                prev["lat"],
                prev["lon"],
                item["lat"],
                item["lon"],
            )
            distancia_acumulada = round(distancia_acumulada + dist_km, 3)
            item["distancia_anterior_km"] = dist_km
            item["distancia_acumulada_km"] = distancia_acumulada

            if prev["min_fim"] is not None and item["min_inicio"] is not None:
                item["intervalo_anterior_min"] = item["min_inicio"] - prev["min_fim"]
            else:
                item["intervalo_anterior_min"] = None
        else:
            item["distancia_anterior_km"] = 0.0
            item["distancia_acumulada_km"] = 0.0
            item["intervalo_anterior_min"] = None

        pontos_ordenados.append(item)
        coords_linha.append([float(item["lat"]), float(item["lon"])])
        prev = item

    com_horario = [p for p in pontos_ordenados if p["tem_horario"]]
    hora_inicio = com_horario[0]["hora_inicio"] if com_horario else ""
    hora_fim = com_horario[-1]["hora_fim"] if com_horario else ""
    concluidas = sum(1 for p in pontos_ordenados if p.get("status_norm") == "concluido")
    improdutivas = sum(1 for p in pontos_ordenados if p.get("status_norm") == "nao concluido")
    fora_sla = sum(1 for p in pontos_ordenados if p.get("dentro_do_sla") is False)

    return {
        "ativa": len(pontos_ordenados) > 0,
        "total_paradas": len(pontos_ordenados),
        "paradas_com_horario": len(com_horario),
        "paradas_sem_horario": len(pontos_ordenados) - len(com_horario),
        "distancia_total_km": round(distancia_acumulada, 2),
        "hora_inicio": hora_inicio,
        "hora_fim": hora_fim,
        "concluidas": concluidas,
        "improdutivas": improdutivas,
        "fora_sla": fora_sla,
        "coordenadas_linha": coords_linha,
        "pontos": pontos_ordenados,
    }


# -----------------------------------------------------------------------------
# 4. Geometria da Seleção em Laço (Ray-Casting)
# -----------------------------------------------------------------------------
def ponto_no_poligono(
    lat: float,
    lon: float,
    poligono: Sequence[Sequence[float]],
) -> bool:
    """Verifica se `(lat, lon)` está dentro do polígono fechado usando *Ray-Casting*."""
    n = len(poligono)
    if n < 3:
        return False

    x = float(lon)
    y = float(lat)
    dentro = False

    j = n - 1
    for i in range(n):
        yi = float(poligono[i][0])
        xi = float(poligono[i][1])
        yj = float(poligono[j][0])
        xj = float(poligono[j][1])

        # Trata vértice exato
        if abs(x - xi) < 1e-12 and abs(y - yi) < 1e-12:
            return True

        cruza_y = (yi > y) != (yj > y)
        if cruza_y:
            denom = (yj - yi) if (yj - yi) != 0 else 1e-15
            x_intersec = xi + (y - yi) * (xj - xi) / denom
            if abs(x - x_intersec) < 1e-12:
                return True
            if x < x_intersec:
                dentro = not dentro
        j = i

    return dentro


def filtrar_pontos_no_poligono(
    pontos: Sequence[dict[str, Any]],
    poligono: Sequence[Sequence[float]],
) -> list[dict[str, Any]]:
    """Filtra apenas os pontos cujo `(lat, lon)` cai dentro do polígono do Laço."""
    if len(poligono) < 3:
        return []

    lats = [float(p[0]) for p in poligono]
    lons = [float(p[1]) for p in poligono]
    lat_min, lat_max = min(lats), max(lats)
    lon_min, lon_max = min(lons), max(lons)

    selecionados: list[dict[str, Any]] = []
    for pt in pontos:
        lat = float(pt["lat"])
        lon = float(pt["lon"])
        # Pré-filtro rápido por bounding box antes do Ray-Casting
        if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
            continue
        if ponto_no_poligono(lat, lon, poligono):
            selecionados.append(pt)
    return selecionados


# -----------------------------------------------------------------------------
# 5. Exportadores LGPD-Safe da Seleção em Laço (CSV e PDF A4 Paisagem + Google Maps)
# -----------------------------------------------------------------------------
def _sla_texto(dentro_do_sla: bool | None) -> str:
    if dentro_do_sla is True:
        return "Dentro do SLA"
    if dentro_do_sla is False:
        return "Fora do SLA"
    return "Sem SLA"


def sanitizar_ponto_para_exportacao(pt: dict[str, Any]) -> dict[str, Any]:
    """Projeta apenas campos operacionais permitidos (blindagem LGPD) + link Google Maps."""
    lat = round(float(pt["lat"]), 6)
    lon = round(float(pt["lon"]), 6)
    cat = str(pt.get("categoria") or CATEGORIA_OUTROS)
    return {
        "ordem_servico": str(pt.get("ordem_servico") or pt.get("id") or "—"),
        "data": str(pt.get("data") or ""),
        "inicio_fim": str(pt.get("inicio_fim") or ""),
        "equipe": str(pt.get("equipe") or ""),
        "codigo_equipe": str(pt.get("codigo_equipe") or ""),
        "tipo_veiculo": str(pt.get("tipo_veiculo") or ""),
        "regional": str(pt.get("regional") or ""),
        "cidade": str(pt.get("cidade") or ""),
        "bairro": str(pt.get("bairro") or ""),
        "tipo_atividade": str(pt.get("tipo_atividade") or ""),
        "descricao_servico": str(pt.get("descricao_servico") or ""),
        "status_atividade": str(pt.get("status_atividade") or ""),
        "categoria": cat,
        "categoria_rotulo": obter_rotulo_categoria(cat),
        "sla_status": _sla_texto(pt.get("dentro_do_sla")),
        "motivo_nao_execucao": str(pt.get("motivo_nao_execucao") or ""),
        "lat": lat,
        "lon": lon,
        "google_maps_url": str(pt.get("google_maps_url") or gerar_link_google_maps(lat, lon)),
        "ordem_rota": pt.get("ordem_rota"),
    }


def gerar_csv_selecao_laco(pontos: Sequence[dict[str, Any]]) -> bytes:
    """Exporta os pontos selecionados no Laço em CSV (`;`, UTF-8 BOM, 100% LGPD-safe)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([rotulo for _, rotulo in COLUNAS_EXPORTACAO_LACO])

    for pt in pontos:
        seguro = sanitizar_ponto_para_exportacao(pt)
        writer.writerow([seguro.get(chave, "") for chave, _ in COLUNAS_EXPORTACAO_LACO])

    return buffer.getvalue().encode("utf-8-sig")


# Paleta e Helpers do PDF A4 Paisagem do Laço (alinhada aos relatórios A4)
_PDF_COR_PRIMARIA = (15, 41, 66)
_PDF_COR_SECUNDARIA = (30, 64, 102)
_PDF_COR_ACENTO = (14, 116, 144)
_PDF_COR_LINK = (29, 78, 216)
_PDF_COR_TEXTO = (30, 41, 59)
_PDF_COR_MUTED = (100, 116, 139)
_PDF_COR_CARD = (241, 245, 249)
_PDF_COR_BORDA = (203, 213, 225)
_PDF_COR_ZEBRA = (248, 250, 252)
_PDF_COR_BRANCO = (255, 255, 255)
_PDF_LARGURA_UTIL_A4_MM = 277.0


class _PDFA4PaisagemLaco(FPDF):
    def __init__(
        self,
        *,
        titulo: str,
        subtitulo: str,
        rodape: str,
        cor_primaria: tuple[int, int, int],
        cor_subtitulo: tuple[int, int, int],
        contrato_tag: str,
    ) -> None:
        super().__init__(orientation="L", unit="mm", format="A4")
        self._titulo = titulo
        self._subtitulo = subtitulo
        self._rodape = rodape
        self._cor_primaria = cor_primaria
        self._cor_subtitulo = cor_subtitulo
        self._contrato_tag = contrato_tag
        self.set_margins(10.0, 10.0, 10.0)
        self.set_auto_page_break(auto=True, margin=14.0)

    def header(self) -> None:
        self.set_fill_color(*self._cor_primaria)
        self.rect(0, 0, 297.0, 19.0, style="F")
        self.set_xy(10.0, 3.5)
        self.set_font("Helvetica", "B", 11.5)
        self.set_text_color(*_PDF_COR_BRANCO)
        self.cell(190.0, 6.0, _texto_pdf(self._titulo, 68))

        self.set_font("Helvetica", "", 8.0)
        self.set_text_color(*self._cor_subtitulo)
        self.cell(87.0, 6.0, _texto_pdf(self._contrato_tag, 36), align="R", new_x="LMARGIN", new_y="NEXT")

        self.set_xy(10.0, 11.0)
        self.set_font("Helvetica", "", 7.8)
        self.set_text_color(*self._cor_subtitulo)
        self.cell(_PDF_LARGURA_UTIL_A4_MM, 5.0, _texto_pdf(self._subtitulo, 145), new_x="LMARGIN", new_y="NEXT")
        self.set_y(22.0)

    def footer(self) -> None:
        self.set_y(-10.0)
        self.set_font("Helvetica", "", 7.5)
        self.set_text_color(*_PDF_COR_MUTED)
        self.cell(190.0, 5.0, _texto_pdf(self._rodape), align="L")
        self.cell(87.0, 5.0, f"Pagina {self.page_no()}/{{nb}}", align="R")


def _desenhar_faixa_kpis_laco(
    pdf: FPDF,
    kpis_topo: Sequence[tuple[str, str, tuple[int, int, int]]],
    *,
    y_kpi: float = 23.0,
) -> float:
    gap = 2.5
    card_w = (_PDF_LARGURA_UTIL_A4_MM - gap * (len(kpis_topo) - 1)) / len(kpis_topo)
    card_h = 13.5
    for idx, (rot, val, cor_faixa) in enumerate(kpis_topo):
        cx = 10.0 + idx * (card_w + gap)
        pdf.set_fill_color(*_PDF_COR_CARD)
        pdf.set_draw_color(*_PDF_COR_BORDA)
        pdf.rect(cx, y_kpi, card_w, card_h, style="DF")
        pdf.set_fill_color(*cor_faixa)
        pdf.rect(cx, y_kpi, 1.8, card_h, style="F")

        pdf.set_xy(cx + 3.2, y_kpi + 1.8)
        pdf.set_font("Helvetica", "B", 6.3)
        pdf.set_text_color(*_PDF_COR_MUTED)
        pdf.cell(card_w - 4.5, 3.6, _texto_pdf(rot, 24))

        pdf.set_xy(cx + 3.2, y_kpi + 6.2)
        pdf.set_font("Helvetica", "B", 10.0 if len(val) <= 12 else 8.8)
        pdf.set_text_color(*_PDF_COR_TEXTO)
        pdf.cell(card_w - 4.5, 5.5, _texto_pdf(val, 22))
    return y_kpi + card_h


def _desenhar_cabecalho_tabela_laco(
    pdf: FPDF,
    colunas: Sequence[tuple[str, float, str]],
    *,
    cor_fundo: tuple[int, int, int],
) -> None:
    pdf.set_fill_color(*cor_fundo)
    pdf.set_text_color(*_PDF_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 7.3)
    for tit, larg, align in colunas:
        pdf.cell(larg, 6.2, _texto_pdf(tit), align=align, fill=True)
    pdf.ln()


_COLUNAS_TABELA_LACO_CORTE: tuple[tuple[str, float, str], ...] = (
    ("#", 10.0, "C"),
    ("OS", 26.0, "L"),
    ("Classificacao", 28.0, "L"),
    ("Atividade / Status", 44.0, "L"),
    ("Data / Horario", 27.0, "C"),
    ("Equipe (Veic.)", 34.0, "L"),
    ("Bairro / Cidade", 36.0, "L"),
    ("Motivo / SLA", 36.0, "L"),
    ("Google Maps", 36.0, "C"),
)


def _desenhar_cabecalho_tabela_laco_corte(pdf: FPDF) -> None:
    _desenhar_cabecalho_tabela_laco(
        pdf,
        _COLUNAS_TABELA_LACO_CORTE,
        cor_fundo=_PDF_COR_SECUNDARIA,
    )


def gerar_pdf_a4_paisagem_laco(
    pontos: Sequence[dict[str, Any]],
    *,
    contexto: dict[str, Any] | None = None,
    nome_sistema: str = "BOT CORTE SERGIPE",
    contrato_rotulo: str = "Contrato Corte & Religacao",
) -> bytes:
    """Gera PDF A4 Paisagem (`297x210mm`) dos pontos selecionados no Laço/Rota com link clicável do Google Maps.

    100% LGPD-safe: nunca inclui nome de morador, endereço, matrícula ou hidrômetro — apenas
    dados operacionais (OS, bairro/cidade, equipe, atividade, status/motivo, horário e link Maps).
    """
    itens = [sanitizar_ponto_para_exportacao(p) for p in pontos]
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    ctx = contexto or {}
    ciclo_txt = str(ctx.get("ciclo") or "Todos os ciclos")
    titulo_area = str(ctx.get("titulo") or "SELECAO EM LACO - CAMPO")
    eh_cadastro = str(ctx.get("modo_categorias") or "").strip().lower() == "cadastro"
    if eh_cadastro and contrato_rotulo == "Contrato Corte & Religacao":
        contrato_rotulo = "Contrato Cadastro & Vistoria"
    if eh_cadastro and nome_sistema == "BOT CORTE SERGIPE":
        nome_sistema = "BOT CADASTRO SERGIPE"
    rodape_base = "Cadastro & Vistoria" if eh_cadastro else "Corte & Religacao"
    subtitulo = f"Ciclo: {ciclo_txt}  |  {len(itens)} OS selecionada(s)  |  Gerado em {agora}"

    pdf = _PDFA4PaisagemLaco(
        titulo=f"{titulo_area} ({nome_sistema})" if nome_sistema != "BOT CORTE SERGIPE" else titulo_area,
        subtitulo=subtitulo,
        rodape=f"{rodape_base} - Emitido em {agora}",
        cor_primaria=(76, 29, 149) if eh_cadastro else _PDF_COR_PRIMARIA,
        cor_subtitulo=(221, 214, 254) if eh_cadastro else (203, 213, 225),
        contrato_tag=contrato_rotulo,
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    # Contadores KPI da área circulada / rota
    qtd_total = len(itens)
    if eh_cadastro:
        qtd_viab = sum(1 for i in itens if i["categoria"] == CATEGORIA_CAD_VIABILIDADE)
        qtd_com = sum(1 for i in itens if i["categoria"] == CATEGORIA_CAD_COMERCIAL)
        qtd_vist_ver = sum(
            1 for i in itens if i["categoria"] in {CATEGORIA_CAD_VISTORIA, CATEGORIA_CAD_VERIFICACAO}
        )
        qtd_improd = sum(1 for i in itens if i["categoria"] == CATEGORIA_CAD_IMPRODUTIVA)
        qtd_fora_sla = sum(1 for i in itens if i["categoria"] == CATEGORIA_CAD_FORA_SLA)
        kpis_topo = [
            ("TOTAL OS", str(qtd_total), _PDF_COR_ACENTO),
            ("VIABILIDADE", str(qtd_viab), METADADOS_CATEGORIAS_CADASTRO[CATEGORIA_CAD_VIABILIDADE]["cor_rgb"]),
            ("COMERCIAIS", str(qtd_com), METADADOS_CATEGORIAS_CADASTRO[CATEGORIA_CAD_COMERCIAL]["cor_rgb"]),
            ("VIST. / VERIF.", str(qtd_vist_ver), METADADOS_CATEGORIAS_CADASTRO[CATEGORIA_CAD_VISTORIA]["cor_rgb"]),
            ("IMPROD. / SLA", f"{qtd_improd} / {qtd_fora_sla}", METADADOS_CATEGORIAS_CADASTRO[CATEGORIA_CAD_IMPRODUTIVA]["cor_rgb"]),
        ]
    else:
        qtd_improd = sum(1 for i in itens if i["categoria"] == CATEGORIA_IMPRODUTIVA)
        qtd_fora_sla = sum(1 for i in itens if i["categoria"] == CATEGORIA_FORA_SLA)
        qtd_susp = sum(1 for i in itens if i["categoria"] == CATEGORIA_SUSPENSAO)
        qtd_relig = sum(1 for i in itens if i["categoria"] == CATEGORIA_RELIGACAO)
        kpis_topo = [
            ("TOTAL OS", str(qtd_total), _PDF_COR_ACENTO),
            ("SUSPENSOES", str(qtd_susp), METADADOS_CATEGORIAS[CATEGORIA_SUSPENSAO]["cor_rgb"]),
            ("RELIGACOES", str(qtd_relig), METADADOS_CATEGORIAS[CATEGORIA_RELIGACAO]["cor_rgb"]),
            ("IMPRODUTIVAS", str(qtd_improd), METADADOS_CATEGORIAS[CATEGORIA_IMPRODUTIVA]["cor_rgb"]),
            ("FORA DO SLA", str(qtd_fora_sla), METADADOS_CATEGORIAS[CATEGORIA_FORA_SLA]["cor_rgb"]),
        ]
    equipes_unicas = sorted({i["equipe"] for i in itens if i["equipe"]})
    bairros_unicos = sorted({i["bairro"] for i in itens if i["bairro"]})
    y_apos_kpi = _desenhar_faixa_kpis_laco(pdf, kpis_topo)

    # Linha secundária de resumo
    pdf.set_xy(10.0, y_apos_kpi + 2.5)
    pdf.set_font("Helvetica", "", 7.3)
    pdf.set_text_color(*_PDF_COR_TEXTO)
    bairros_resumo = ", ".join(bairros_unicos[:5])
    if len(bairros_unicos) > 5:
        bairros_resumo += f" +{len(bairros_unicos) - 5}"
    if not bairros_resumo:
        bairros_resumo = "Nao informado"
    linha_resumo = (
        f"Equipes: {len(equipes_unicas)} | Bairros: {bairros_resumo} | "
        "Clique em 'Abrir no Google Maps' em qualquer OS para navegar em campo."
    )
    pdf.cell(_PDF_LARGURA_UTIL_A4_MM, 4.5, _texto_pdf(linha_resumo, 150), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2.0)

    if not itens:
        pdf.set_font("Helvetica", "I", 9.0)
        pdf.set_text_color(*_PDF_COR_MUTED)
        pdf.cell(_PDF_LARGURA_UTIL_A4_MM, 10.0, _texto_pdf("Nenhum ponto selecionado no laco."), align="C")
        return bytes(pdf.output())

    _desenhar_cabecalho_tabela_laco_corte(pdf)

    altura_linha = 6.2
    for idx, item in enumerate(itens, start=1):
        if pdf.get_y() > 186.0:
            pdf.add_page()
            _desenhar_cabecalho_tabela_laco_corte(pdf)

        y0 = pdf.get_y()
        cor_cat = _TODOS_METADADOS_CATEGORIAS.get(
            item["categoria"], METADADOS_CATEGORIAS[CATEGORIA_OUTROS]
        )["cor_rgb"]
        pdf.set_fill_color(*(_PDF_COR_ZEBRA if idx % 2 == 1 else _PDF_COR_BRANCO))

        prefixo = f"#{item['ordem_rota']}" if item.get("ordem_rota") else f"#{idx}"
        ativ_txt = f"{item['tipo_atividade'] or 'Servico'} ({item['status_atividade']})"
        data_hora_txt = f"{item['data']} {item['inicio_fim']}".strip()
        equipe_txt = f"{item['equipe'] or 'N/D'} ({item['tipo_veiculo'] or '-'})"
        local_txt = " - ".join(p for p in (item["bairro"], item["cidade"]) if p) or "Nao informado"
        detalhe = (
            item["motivo_nao_execucao"]
            if item["motivo_nao_execucao"]
            else f"SLA: {item['sla_status']} | {item['regional'] or 'N/D'}"
        )

        pdf.set_font("Helvetica", "B", 6.8)
        pdf.set_text_color(*_PDF_COR_TEXTO)
        pdf.cell(10.0, altura_linha, _texto_pdf(prefixo, 6), align="C", fill=True)
        pdf.cell(26.0, altura_linha, _texto_pdf(item["ordem_servico"], 15), align="L", fill=True)

        pdf.set_font("Helvetica", "B", 6.6)
        pdf.set_text_color(*cor_cat)
        pdf.cell(28.0, altura_linha, _texto_pdf(item["categoria_rotulo"], 18), align="L", fill=True)

        pdf.set_font("Helvetica", "", 6.7)
        pdf.set_text_color(*_PDF_COR_TEXTO)
        pdf.cell(44.0, altura_linha, _texto_pdf(ativ_txt, 28), align="L", fill=True)
        pdf.cell(27.0, altura_linha, _texto_pdf(data_hora_txt, 20), align="C", fill=True)
        pdf.cell(34.0, altura_linha, _texto_pdf(equipe_txt, 22), align="L", fill=True)
        pdf.cell(36.0, altura_linha, _texto_pdf(local_txt, 23), align="L", fill=True)

        pdf.set_text_color(*_PDF_COR_MUTED)
        pdf.cell(36.0, altura_linha, _texto_pdf(detalhe, 23), align="L", fill=True)

        pdf.set_font("Helvetica", "BU", 6.8)
        pdf.set_text_color(*_PDF_COR_LINK)
        pdf.cell(
            36.0,
            altura_linha,
            _texto_pdf("Abrir no Google Maps"),
            align="C",
            fill=True,
            link=item["google_maps_url"],
        )

        # Filete lateral da categoria por cima do fundo da linha
        pdf.set_fill_color(*cor_cat)
        pdf.rect(10.0, y0, 1.5, altura_linha, style="F")
        pdf.ln()

    return bytes(pdf.output())


# =============================================================================
# 6. Extensões Geoespaciais & Exportadores LGPD-Safe — Contrato FTE (Fase 10)
# =============================================================================
ORDEM_CATEGORIAS_FTE: tuple[str, ...] = ("VENDAS", "AUSENTE", "RECUSA", "FRAUDE", "OUTROS")

METADADOS_CATEGORIAS_FTE: dict[str, dict[str, Any]] = {
    "VENDAS": {
        "rotulo": "Vendas (Se Liga - Recadastro)",
        "rotulo_curto": "Vendas",
        "cor": "#22c55e",
        "cor_rgb": (34, 197, 94),
    },
    "AUSENTE": {
        "rotulo": "Ausente",
        "rotulo_curto": "Ausente",
        "cor": "#f97316",
        "cor_rgb": (249, 115, 22),
    },
    "RECUSA": {
        "rotulo": "Recusa",
        "rotulo_curto": "Recusa",
        "cor": "#ef4444",
        "cor_rgb": (239, 68, 68),
    },
    "FRAUDE": {
        "rotulo": "Fraude",
        "rotulo_curto": "Fraude",
        "cor": "#a855f7",
        "cor_rgb": (168, 85, 247),
    },
    "OUTROS": {
        "rotulo": "Outros",
        "rotulo_curto": "Outros",
        "cor": "#3b82f6",
        "cor_rgb": (59, 130, 246),
    },
}

COLUNAS_EXPORTACAO_LACO_FTE: tuple[tuple[str, str], ...] = (
    ("nr_visita", "Nr. Visita"),
    ("data", "Data"),
    ("hora_str", "Horário (HH:MM:SS)"),
    ("agente", "Agente"),
    ("equipe", "Equipe"),
    ("regional", "Regional"),
    ("municipio", "Município"),
    ("bairro", "Bairro"),
    ("classificacao_rotulo", "Classificação"),
    ("tipo_apontamento", "Tipo de Apontamento"),
    ("fase", "Fase"),
    ("sit_imovel", "Situação do Imóvel"),
    ("lat", "Latitude"),
    ("lon", "Longitude"),
    ("google_maps_url", "Link Google Maps"),
)

_REGEX_HORA_SEGUNDOS_FTE = re.compile(r"(?:^|\s|T)([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?(?:\.\d+)?(?:\s|$)")
_PDF_FTE_COR_PRIMARIA = (6, 78, 59)
_PDF_FTE_COR_ACENTO = (16, 185, 129)


def obter_cor_categoria_fte(classificacao: str) -> str:
    chave = str(classificacao or "").strip().upper()
    meta = METADADOS_CATEGORIAS_FTE.get(chave, METADADOS_CATEGORIAS_FTE["OUTROS"])
    return str(meta["cor"])


def obter_rotulo_categoria_fte(classificacao: str) -> str:
    chave = str(classificacao or "").strip().upper()
    meta = METADADOS_CATEGORIAS_FTE.get(chave, METADADOS_CATEGORIAS_FTE["OUTROS"])
    return str(meta["rotulo"])


def extrair_segundos_datahorafim(valor: str | None) -> tuple[int | None, str]:
    """Extrai `(segundos_dia, 'HH:MM:SS')` a partir de `DATAHORAFIM` ou `hora_str`."""
    if valor is None:
        return (None, "")
    s = str(valor).strip()
    if not s:
        return (None, "")
    m = _REGEX_HORA_SEGUNDOS_FTE.search(s)
    if not m:
        return (None, "")
    hh = int(m.group(1))
    mm = int(m.group(2))
    ss = int(m.group(3)) if m.group(3) is not None else 0
    segundos = hh * 3600 + mm * 60 + ss
    return (segundos, f"{hh:02d}:{mm:02d}:{ss:02d}")


def formatar_intervalo_segundos(segundos: int | None) -> str:
    """Formata um intervalo em segundos de forma compacta (`45s`, `3m 12s`, `1h 05m`)."""
    if segundos is None:
        return "—"
    neg = segundos < 0
    total = abs(int(segundos))
    if total < 60:
        txt = f"{total}s"
    elif total < 3600:
        mins = total // 60
        segs = total % 60
        txt = f"{mins}m {segs:02d}s" if segs else f"{mins}m"
    else:
        horas = total // 3600
        mins = (total % 3600) // 60
        txt = f"{horas}h {mins:02d}m" if mins else f"{horas}h"
    return f"-{txt}" if neg else txt


def construir_rota_cronologica_dia_fte(pontos: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Ordena visitas de 1 agente em 1 dia pelo carimbo exato `HH:MM:SS` de `DATAHORAFIM`."""
    enriquecidos: list[tuple[tuple[int, int, str, str, int], dict[str, Any]]] = []
    for pos, pt in enumerate(pontos):
        seg_raw = pt.get("segundos_dia")
        hora_raw = str(pt.get("hora_str") or "").strip()
        if seg_raw is not None and not isinstance(seg_raw, bool):
            try:
                seg_val: int | None = int(seg_raw)
            except (TypeError, ValueError):
                seg_val = None
            if seg_val is not None and not hora_raw:
                h_i = (seg_val // 3600) % 24
                m_i = (seg_val % 3600) // 60
                s_i = seg_val % 60
                hora_raw = f"{h_i:02d}:{m_i:02d}:{s_i:02d}"
        else:
            seg_val, hora_parsed = extrair_segundos_datahorafim(hora_raw or pt.get("data_hora_fim"))
            if not hora_raw:
                hora_raw = hora_parsed

        tem_hora = seg_val is not None
        ts_ord = str(pt.get("ts_ordem") or "")
        nr_vis = str(pt.get("nr_visita") or "")
        chave_ord = (
            0 if tem_hora else 1,
            seg_val if seg_val is not None else 999999,
            ts_ord,
            nr_vis,
            int(pt.get("idx") if pt.get("idx") is not None else pos),
        )
        copia = dict(pt)
        copia["segundos_dia"] = seg_val
        copia["hora_str"] = hora_raw
        copia["tem_horario"] = tem_hora
        enriquecidos.append((chave_ord, copia))

    enriquecidos.sort(key=lambda item: item[0])

    pontos_ordenados: list[dict[str, Any]] = []
    coords_linha: list[list[float]] = []
    distancia_acumulada = 0.0
    prev: dict[str, Any] | None = None

    for seq, (_, item) in enumerate(enriquecidos, start=1):
        item["ordem_rota"] = seq
        if prev is not None:
            dist_km = distancia_haversine_km(
                prev["lat"],
                prev["lon"],
                item["lat"],
                item["lon"],
            )
            distancia_acumulada = round(distancia_acumulada + dist_km, 3)
            item["distancia_anterior_km"] = dist_km
            item["distancia_acumulada_km"] = distancia_acumulada

            if prev["segundos_dia"] is not None and item["segundos_dia"] is not None:
                interv_seg = int(item["segundos_dia"]) - int(prev["segundos_dia"])
                item["intervalo_anterior_seg"] = interv_seg
                item["intervalo_anterior_min"] = round(interv_seg / 60.0, 2)
            else:
                item["intervalo_anterior_seg"] = None
                item["intervalo_anterior_min"] = None
        else:
            item["distancia_anterior_km"] = 0.0
            item["distancia_acumulada_km"] = 0.0
            item["intervalo_anterior_seg"] = None
            item["intervalo_anterior_min"] = None

        pontos_ordenados.append(item)
        coords_linha.append([float(item["lat"]), float(item["lon"])])
        prev = item

    com_horario = [p for p in pontos_ordenados if p["tem_horario"]]
    hora_inicio = com_horario[0]["hora_str"] if com_horario else ""
    hora_fim = com_horario[-1]["hora_str"] if com_horario else ""

    contagem_categorias = {cat: 0 for cat in ORDEM_CATEGORIAS_FTE}
    for p in pontos_ordenados:
        cls = str(p.get("classificacao") or "OUTROS").strip().upper()
        if cls not in contagem_categorias:
            cls = "OUTROS"
        contagem_categorias[cls] += 1

    total_paradas = len(pontos_ordenados)
    vendas = contagem_categorias["VENDAS"]
    taxa_conversao_pct = round((vendas / total_paradas) * 100.0, 1) if total_paradas > 0 else 0.0

    return {
        "ativa": total_paradas > 0,
        "total_paradas": total_paradas,
        "paradas_com_horario": len(com_horario),
        "paradas_sem_horario": total_paradas - len(com_horario),
        "distancia_total_km": round(distancia_acumulada, 2),
        "hora_inicio": hora_inicio,
        "hora_fim": hora_fim,
        "contagem_categorias": contagem_categorias,
        "taxa_conversao_pct": taxa_conversao_pct,
        "coordenadas_linha": coords_linha,
        "pontos": pontos_ordenados,
    }


def sanitizar_ponto_fte_para_exportacao(pt: dict[str, Any]) -> dict[str, Any]:
    """Projeta apenas campos operacionais FTE permitidos (LGPD-safe) + link Google Maps."""
    lat = round(float(pt["lat"]), 6)
    lon = round(float(pt["lon"]), 6)
    cls = str(pt.get("classificacao") or "OUTROS").strip().upper()
    if cls not in METADADOS_CATEGORIAS_FTE:
        cls = "OUTROS"
    return {
        "nr_visita": str(pt.get("nr_visita") or "—"),
        "data": str(pt.get("data") or ""),
        "hora_str": str(pt.get("hora_str") or ""),
        "agente": str(pt.get("agente") or ""),
        "equipe": str(pt.get("equipe") or ""),
        "regional": str(pt.get("regional") or ""),
        "municipio": str(pt.get("municipio") or ""),
        "bairro": str(pt.get("bairro") or ""),
        "classificacao": cls,
        "classificacao_rotulo": obter_rotulo_categoria_fte(cls),
        "tipo_apontamento": str(pt.get("tipo_apontamento") or ""),
        "fase": str(pt.get("fase") or ""),
        "sit_imovel": str(pt.get("sit_imovel") or ""),
        "lat": lat,
        "lon": lon,
        "google_maps_url": str(pt.get("google_maps_url") or gerar_link_google_maps(lat, lon)),
        "ordem_rota": pt.get("ordem_rota"),
    }


def gerar_csv_selecao_laco_fte(pontos: Sequence[dict[str, Any]]) -> bytes:
    """Exporta pontos FTE da Seleção em Laço / Rota em CSV (`;`, UTF-8 BOM, 100% LGPD-safe)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([rotulo for _, rotulo in COLUNAS_EXPORTACAO_LACO_FTE])

    for pt in pontos:
        seguro = sanitizar_ponto_fte_para_exportacao(pt)
        writer.writerow([seguro.get(chave, "") for chave, _ in COLUNAS_EXPORTACAO_LACO_FTE])

    return buffer.getvalue().encode("utf-8-sig")


_COLUNAS_TABELA_LACO_FTE: tuple[tuple[str, float, str], ...] = (
    ("#", 10.0, "C"),
    ("Nr. Visita", 24.0, "L"),
    ("Classificacao", 28.0, "L"),
    ("Apontamento", 40.0, "L"),
    ("Data / Hora", 27.0, "C"),
    ("Agente / Equipe", 42.0, "L"),
    ("Bairro / Municipio", 36.0, "L"),
    ("Fase / Imovel", 34.0, "L"),
    ("Google Maps", 36.0, "C"),
)


def _desenhar_cabecalho_tabela_laco_fte(pdf: FPDF) -> None:
    _desenhar_cabecalho_tabela_laco(
        pdf,
        _COLUNAS_TABELA_LACO_FTE,
        cor_fundo=_PDF_FTE_COR_PRIMARIA,
    )


def gerar_pdf_a4_paisagem_laco_fte(
    pontos: Sequence[dict[str, Any]],
    *,
    contexto: dict[str, Any] | None = None,
) -> bytes:
    """Gera PDF A4 Paisagem (`297x210mm`) para Seleção em Laço / Rota FTE com links do Google Maps."""
    itens = [sanitizar_ponto_fte_para_exportacao(p) for p in pontos]
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    ctx = contexto or {}
    periodo_txt = str(ctx.get("periodo") or "Todo o periodo")
    titulo_area = str(ctx.get("titulo") or "SELECAO EM LACO - FTE")
    subtitulo = f"Periodo: {periodo_txt}  |  {len(itens)} visita(s)  |  Gerado em {agora}"

    pdf = _PDFA4PaisagemLaco(
        titulo=titulo_area,
        subtitulo=subtitulo,
        rodape=f"FTE - Emitido em {agora}",
        cor_primaria=_PDF_FTE_COR_PRIMARIA,
        cor_subtitulo=(209, 250, 229),
        contrato_tag="Contrato FTE",
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    # Contadores KPI da área circulada / rota
    qtd_total = len(itens)
    qtd_vendas = sum(1 for i in itens if i["classificacao"] == "VENDAS")
    qtd_ausente = sum(1 for i in itens if i["classificacao"] == "AUSENTE")
    qtd_recusa = sum(1 for i in itens if i["classificacao"] == "RECUSA")
    qtd_fraude = sum(1 for i in itens if i["classificacao"] == "FRAUDE")
    qtd_outros = sum(1 for i in itens if i["classificacao"] == "OUTROS")
    conv_pct = round((qtd_vendas / qtd_total) * 100.0, 1) if qtd_total > 0 else 0.0
    agentes_unicos = sorted({i["agente"] for i in itens if i["agente"]})
    municipios_unicos = sorted({i["municipio"] for i in itens if i["municipio"]})

    kpis_topo = [
        ("TOTAL VISITAS", str(qtd_total), _PDF_FTE_COR_ACENTO),
        ("VENDAS / CONV.", f"{qtd_vendas} ({str(conv_pct).replace('.', ',')}%)", METADADOS_CATEGORIAS_FTE["VENDAS"]["cor_rgb"]),
        ("AUSENTE", str(qtd_ausente), METADADOS_CATEGORIAS_FTE["AUSENTE"]["cor_rgb"]),
        ("RECUSA", str(qtd_recusa), METADADOS_CATEGORIAS_FTE["RECUSA"]["cor_rgb"]),
        ("FRAUDE / OUTROS", f"{qtd_fraude} / {qtd_outros}", METADADOS_CATEGORIAS_FTE["FRAUDE"]["cor_rgb"]),
    ]
    y_apos_kpi = _desenhar_faixa_kpis_laco(pdf, kpis_topo)

    pdf.set_xy(10.0, y_apos_kpi + 2.5)
    pdf.set_font("Helvetica", "", 7.3)
    pdf.set_text_color(*_PDF_COR_TEXTO)
    muns_resumo = ", ".join(municipios_unicos[:5])
    if len(municipios_unicos) > 5:
        muns_resumo += f" +{len(municipios_unicos) - 5}"
    if not muns_resumo:
        muns_resumo = "Nao informado"
    linha_resumo = (
        f"Agentes: {len(agentes_unicos)} | Municipios: {muns_resumo} | "
        "Clique em 'Abrir no Google Maps' em qualquer visita para navegar em campo."
    )
    pdf.cell(_PDF_LARGURA_UTIL_A4_MM, 4.5, _texto_pdf(linha_resumo, 150), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2.0)

    if not itens:
        pdf.set_font("Helvetica", "I", 9.0)
        pdf.set_text_color(*_PDF_COR_MUTED)
        pdf.cell(_PDF_LARGURA_UTIL_A4_MM, 10.0, _texto_pdf("Nenhum ponto selecionado no laco."), align="C")
        return bytes(pdf.output())

    _desenhar_cabecalho_tabela_laco_fte(pdf)

    altura_linha = 6.2
    for idx, item in enumerate(itens, start=1):
        if pdf.get_y() > 186.0:
            pdf.add_page()
            _desenhar_cabecalho_tabela_laco_fte(pdf)

        y0 = pdf.get_y()
        cor_cat = METADADOS_CATEGORIAS_FTE.get(
            item["classificacao"], METADADOS_CATEGORIAS_FTE["OUTROS"]
        )["cor_rgb"]
        pdf.set_fill_color(*(_PDF_COR_ZEBRA if idx % 2 == 1 else _PDF_COR_BRANCO))

        prefixo = f"#{item['ordem_rota']}" if item.get("ordem_rota") else f"#{idx}"
        apont_txt = item["tipo_apontamento"] or item["classificacao_rotulo"]
        data_hora_txt = f"{item['data']} {item['hora_str']}".strip()
        agente_txt = f"{item['agente'] or 'N/D'} ({item['equipe'] or '-'})"
        local_txt = " - ".join(p for p in (item["bairro"], item["municipio"]) if p) or "Nao informado"

        detalhes = []
        if item["fase"]:
            detalhes.append(item["fase"])
        if item["sit_imovel"]:
            detalhes.append(item["sit_imovel"])
        if item["regional"]:
            detalhes.append(item["regional"])
        fase_imovel_txt = " | ".join(detalhes) if detalhes else "Registro operacional FTE"

        pdf.set_font("Helvetica", "B", 6.8)
        pdf.set_text_color(*_PDF_COR_TEXTO)
        pdf.cell(10.0, altura_linha, _texto_pdf(prefixo, 6), align="C", fill=True)
        pdf.cell(24.0, altura_linha, _texto_pdf(item["nr_visita"], 14), align="L", fill=True)

        pdf.set_font("Helvetica", "B", 6.6)
        pdf.set_text_color(*cor_cat)
        pdf.cell(28.0, altura_linha, _texto_pdf(item["classificacao_rotulo"], 18), align="L", fill=True)

        pdf.set_font("Helvetica", "", 6.7)
        pdf.set_text_color(*_PDF_COR_TEXTO)
        pdf.cell(40.0, altura_linha, _texto_pdf(apont_txt, 25), align="L", fill=True)
        pdf.cell(27.0, altura_linha, _texto_pdf(data_hora_txt, 20), align="C", fill=True)
        pdf.cell(42.0, altura_linha, _texto_pdf(agente_txt, 27), align="L", fill=True)
        pdf.cell(36.0, altura_linha, _texto_pdf(local_txt, 23), align="L", fill=True)

        pdf.set_text_color(*_PDF_COR_MUTED)
        pdf.cell(34.0, altura_linha, _texto_pdf(fase_imovel_txt, 22), align="L", fill=True)

        pdf.set_font("Helvetica", "BU", 6.8)
        pdf.set_text_color(*_PDF_COR_LINK)
        pdf.cell(
            36.0,
            altura_linha,
            _texto_pdf("Abrir no Google Maps"),
            align="C",
            fill=True,
            link=item["google_maps_url"],
        )

        # Filete lateral da categoria por cima do fundo da linha
        pdf.set_fill_color(*cor_cat)
        pdf.rect(10.0, y0, 1.5, altura_linha, style="F")
        pdf.ln()

    return bytes(pdf.output())

