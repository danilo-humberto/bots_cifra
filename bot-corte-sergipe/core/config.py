"""Gerenciamento de configurações e persistência local em config.json.

Define as metas padrão por tipo de veículo (Moto e Carro), o tipo de veículo
padrão para equipes ainda não mapeadas manualmente e o critério de contagem de
Ordens de Serviço (OS únicas vs. todas as linhas concluídas).
"""

from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

META_MOTO_PADRAO: int = 500
META_CARRO_PADRAO: int = 60
VEICULO_PADRAO: str = "Moto"
VEICULOS_VALIDOS: tuple[str, ...] = ("Moto", "Carro")

MODO_CONTAGEM_UNICA: str = "os_unica"
MODO_CONTAGEM_LINHAS: str = "todas_linhas"
MODOS_CONTAGEM_VALIDOS: tuple[str, ...] = (MODO_CONTAGEM_UNICA, MODO_CONTAGEM_LINHAS)
MODO_CONTAGEM_PADRAO: str = MODO_CONTAGEM_UNICA

RAIZ_PROJETO: Path = Path(__file__).resolve().parent.parent
CONFIG_PADRAO_PATH: Path = RAIZ_PROJETO / "config.json"

META_AGENTE_FTE_PADRAO: int = 50
CONFIG_FTE_PADRAO_PATH: Path = RAIZ_PROJETO / "config_fte.json"

META_MOTO_CADASTRO_PADRAO: int = 10000
META_CARRO_CADASTRO_PADRAO: int = 24000
CONFIG_CADASTRO_PADRAO_PATH: Path = RAIZ_PROJETO / "config_cadastro.json"


def config_padrao() -> dict[str, Any]:
    """Retorna uma cópia limpa das configurações padrão do sistema."""
    return {
        "metas": {
            "Moto": META_MOTO_PADRAO,
            "Carro": META_CARRO_PADRAO,
        },
        "veiculo_padrao": VEICULO_PADRAO,
        "mapa_veiculos": {},
        "modo_contagem_os": MODO_CONTAGEM_PADRAO,
    }


def _normalizar_veiculo(valor: Any, fallback: str = VEICULO_PADRAO) -> str:
    """Normaliza o texto do tipo de veículo para 'Moto' ou 'Carro'."""
    if not isinstance(valor, str):
        return fallback
    limpo = valor.strip().casefold()
    if limpo == "moto":
        return "Moto"
    if limpo == "carro":
        return "Carro"
    return fallback


def _normalizar_meta(valor: Any, fallback: int) -> int:
    """Valida e converte uma meta para inteiro não-negativo."""
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return fallback
    return numero if numero >= 0 else fallback


def sanitizar_config(dados: dict[str, Any] | None) -> dict[str, Any]:
    """Garante integridade estrutural da configuração aplicando fallbacks seguros."""
    base = config_padrao()
    if not isinstance(dados, dict):
        return base

    metas_raw = dados.get("metas", {})
    if isinstance(metas_raw, dict):
        base["metas"]["Moto"] = _normalizar_meta(metas_raw.get("Moto"), META_MOTO_PADRAO)
        base["metas"]["Carro"] = _normalizar_meta(metas_raw.get("Carro"), META_CARRO_PADRAO)

    base["veiculo_padrao"] = _normalizar_veiculo(dados.get("veiculo_padrao"), VEICULO_PADRAO)

    mapa_raw = dados.get("mapa_veiculos", {})
    mapa_limpo: dict[str, str] = {}
    if isinstance(mapa_raw, dict):
        for equipe, veiculo in mapa_raw.items():
            if not isinstance(equipe, str):
                continue
            nome_equipe = equipe.strip()
            if not nome_equipe:
                continue
            mapa_limpo[nome_equipe] = _normalizar_veiculo(veiculo, base["veiculo_padrao"])
    base["mapa_veiculos"] = mapa_limpo

    modo = dados.get("modo_contagem_os")
    if isinstance(modo, str) and modo in MODOS_CONTAGEM_VALIDOS:
        base["modo_contagem_os"] = modo

    return base


def _ler_json_com_fallback(destino: Path) -> dict[str, Any] | None:
    if not destino.exists():
        return None
    try:
        conteudo = json.loads(destino.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return conteudo if isinstance(conteudo, dict) else None


def _escrever_json_atomico(destino: Path, dados: dict[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=destino.parent, prefix=".config_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arquivo_tmp:
            json.dump(dados, arquivo_tmp, ensure_ascii=False, indent=2)
        os.replace(tmp_path, destino)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def carregar_config(caminho: Path | str | None = None) -> dict[str, Any]:
    """Lê config.json do disco com fallback seguro caso o arquivo não exista ou esteja corrompido."""
    destino = Path(caminho) if caminho is not None else CONFIG_PADRAO_PATH
    conteudo = _ler_json_com_fallback(destino)
    if conteudo is None:
        return config_padrao()
    return sanitizar_config(conteudo)


def salvar_config(config: dict[str, Any], caminho: Path | str | None = None) -> dict[str, Any]:
    """Sanitiza e salva a configuração de forma atômica em config.json."""
    destino = Path(caminho) if caminho is not None else CONFIG_PADRAO_PATH
    config_limpa = sanitizar_config(deepcopy(config))
    _escrever_json_atomico(destino, config_limpa)
    return config_limpa


def config_fte_padrao() -> dict[str, Any]:
    """Retorna uma cópia limpa das configurações padrão do contrato FTE."""
    return {
        "meta_por_agente": META_AGENTE_FTE_PADRAO,
        "deduplicar_por_nr_visita_automatico": True,
    }


def sanitizar_config_fte(dados: dict[str, Any] | None) -> dict[str, Any]:
    """Garante integridade estrutural da configuração FTE aplicando fallbacks seguros."""
    base = config_fte_padrao()
    if not isinstance(dados, dict):
        return base

    base["meta_por_agente"] = _normalizar_meta(
        dados.get("meta_por_agente"),
        META_AGENTE_FTE_PADRAO,
    )
    dedup_raw = dados.get("deduplicar_por_nr_visita_automatico")
    if isinstance(dedup_raw, bool):
        base["deduplicar_por_nr_visita_automatico"] = dedup_raw

    return base


def carregar_config_fte(caminho: Path | str | None = None) -> dict[str, Any]:
    """Lê config_fte.json do disco com fallback seguro caso não exista ou esteja corrompido."""
    destino = Path(caminho) if caminho is not None else CONFIG_FTE_PADRAO_PATH
    conteudo = _ler_json_com_fallback(destino)
    if conteudo is None:
        return config_fte_padrao()
    return sanitizar_config_fte(conteudo)


def salvar_config_fte(config: dict[str, Any], caminho: Path | str | None = None) -> dict[str, Any]:
    """Sanitiza e salva a configuração FTE de forma atômica em config_fte.json."""
    destino = Path(caminho) if caminho is not None else CONFIG_FTE_PADRAO_PATH
    config_limpa = sanitizar_config_fte(deepcopy(config))
    _escrever_json_atomico(destino, config_limpa)
    return config_limpa


def _normalizar_meta_financeira(valor: Any, fallback: int | float) -> int | float:
    """Valida e converte uma meta financeira (R$) para número não-negativo."""
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return fallback
    if numero < 0:
        return fallback
    arredondado = round(numero, 2)
    return int(arredondado) if arredondado.is_integer() else arredondado


def config_cadastro_padrao() -> dict[str, Any]:
    """Retorna uma cópia limpa das configurações padrão do contrato Cadastro & Vistoria."""
    return {
        "metas": {
            "Moto": META_MOTO_CADASTRO_PADRAO,
            "Carro": META_CARRO_CADASTRO_PADRAO,
        },
        "veiculo_padrao": VEICULO_PADRAO,
        "mapa_veiculos": {},
        "modo_contagem_os": MODO_CONTAGEM_PADRAO,
        "tipo_meta": "faturamento",
    }


def sanitizar_config_cadastro(dados: dict[str, Any] | None) -> dict[str, Any]:
    """Garante integridade estrutural da configuração do Cadastro aplicando fallbacks seguros."""
    base = config_cadastro_padrao()
    if not isinstance(dados, dict):
        return base

    metas_raw = dados.get("metas", {})
    if isinstance(metas_raw, dict):
        base["metas"]["Moto"] = _normalizar_meta_financeira(
            metas_raw.get("Moto"),
            META_MOTO_CADASTRO_PADRAO,
        )
        base["metas"]["Carro"] = _normalizar_meta_financeira(
            metas_raw.get("Carro"),
            META_CARRO_CADASTRO_PADRAO,
        )

    base["veiculo_padrao"] = _normalizar_veiculo(dados.get("veiculo_padrao"), VEICULO_PADRAO)

    mapa_raw = dados.get("mapa_veiculos", {})
    mapa_limpo: dict[str, str] = {}
    if isinstance(mapa_raw, dict):
        for equipe, veiculo in mapa_raw.items():
            if not isinstance(equipe, str):
                continue
            nome_equipe = equipe.strip()
            if not nome_equipe:
                continue
            mapa_limpo[nome_equipe] = _normalizar_veiculo(veiculo, base["veiculo_padrao"])
    base["mapa_veiculos"] = mapa_limpo

    modo = dados.get("modo_contagem_os")
    if isinstance(modo, str) and modo in MODOS_CONTAGEM_VALIDOS:
        base["modo_contagem_os"] = modo

    base["tipo_meta"] = "faturamento"
    return base


def carregar_config_cadastro(caminho: Path | str | None = None) -> dict[str, Any]:
    """Lê config_cadastro.json do disco com fallback seguro caso não exista ou esteja corrompido."""
    destino = Path(caminho) if caminho is not None else CONFIG_CADASTRO_PADRAO_PATH
    conteudo = _ler_json_com_fallback(destino)
    if conteudo is None:
        return config_cadastro_padrao()
    return sanitizar_config_cadastro(conteudo)


def salvar_config_cadastro(
    config: dict[str, Any],
    caminho: Path | str | None = None,
) -> dict[str, Any]:
    """Sanitiza e salva a configuração do Cadastro de forma atômica em config_cadastro.json."""
    destino = Path(caminho) if caminho is not None else CONFIG_CADASTRO_PADRAO_PATH
    config_limpa = sanitizar_config_cadastro(deepcopy(config))
    _escrever_json_atomico(destino, config_limpa)
    return config_limpa
