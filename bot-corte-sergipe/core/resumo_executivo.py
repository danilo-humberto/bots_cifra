"""Gerador de Resumo Executivo de Fechamento em Markdown e PDF (Fase 11).

Consome exclusivamente dados agregados e LGPD-safe de `banco.py`, `auditoria.py`,
`banco_fte.py` e `auditoria_fte.py` para produzir relatórios gerenciais prontos para
diretoria e coordenação em Markdown (`.md`) e PDF A4 Retrato (`.pdf`).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from fpdf import FPDF

from dominio.corte.auditoria import detectar_anomalias_banco
from dominio.fte.auditoria import detectar_anomalias_fte
from dominio.corte.banco import (
    agrupar_por_dimensao_banco,
    avaliar_metas_banco,
    comparar_ciclos_banco,
    consultar_faturamento_banco,
    consultar_painel_producao_banco,
    consultar_pendencias_cadastro_banco,
    consultar_tempos_e_sla_banco,
    listar_ciclos_banco,
    obter_dias_operacao_por_ciclo_banco,
)
from dominio.fte.banco import (
    avaliar_metas_fte,
    comparar_periodos_fte,
    consultar_painel_producao_fte,
    consultar_producao_categorias_fte,
    consultar_ranking_fte,
    listar_agentes_fora_lista_fte,
    listar_periodos_fte,
)
from core.config import (
    MODO_CONTAGEM_UNICA,
    carregar_config,
    carregar_config_cadastro,
    carregar_config_fte,
)
from core.contratos import (
    CONTRATO_CADASTRO,
    CONTRATO_CORTE,
    CONTRATO_FTE,
    mensagem_capacidade_ausente,
)

# Paleta visual corporativa para PDF Executivo A4
_COR_CORTE = (15, 41, 66)        # Azul petróleo (#0F2942)
_COR_FTE = (6, 78, 59)           # Verde esmeralda (#064E3B)
_COR_CADASTRO = (76, 29, 149)    # Roxo corporativo (#4C1D95)
_COR_ACENTO = (14, 116, 144)     # Ciano escuro (#0E7490)
_COR_VERDE = (21, 128, 61)
_COR_AMBAR = (180, 83, 9)
_COR_VERMELHO = (185, 28, 28)
_COR_ROXO = (124, 58, 237)
_COR_TEXTO = (30, 41, 59)
_COR_MUTED = (100, 116, 139)
_COR_CARD = (241, 245, 249)
_COR_BORDA = (203, 213, 225)
_COR_ZEBRA = (248, 250, 252)
_COR_BRANCO = (255, 255, 255)

DIAS_UTEIS_PROJECAO_PADRAO = 24


def _fmt_dec(valor: Any, casas: int = 1) -> str:
    try:
        num = float(valor or 0.0)
    except (TypeError, ValueError):
        num = 0.0
    return f"{num:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_int(valor: Any) -> str:
    try:
        return f"{int(round(float(valor or 0))):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "0"


def _fmt_brl(valor: Any) -> str:
    try:
        num = float(valor or 0.0)
    except (TypeError, ValueError):
        num = 0.0
    texto = f"{num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def _fmt_pct(valor: Any) -> str:
    if valor is None:
        return "N/D"
    try:
        return f"{float(valor):.1f}%".replace(".", ",")
    except (TypeError, ValueError):
        return "N/D"


def _fmt_delta_int(valor: Any) -> str:
    if valor is None:
        return "N/D"
    try:
        n = int(round(float(valor)))
    except (TypeError, ValueError):
        return "N/D"
    sinal = "+" if n > 0 else ""
    return f"{sinal}{_fmt_int(n)}"


def _fmt_delta_pp(valor: Any) -> str:
    if valor is None:
        return "N/D"
    try:
        n = float(valor)
    except (TypeError, ValueError):
        return "N/D"
    sinal = "+" if n > 0 else ""
    return f"{sinal}{n:.2f}".replace(".", ",") + " p.p."


def _fmt_delta_brl(valor: Any) -> str:
    if valor is None:
        return "N/D"
    try:
        n = float(valor)
    except (TypeError, ValueError):
        return "N/D"
    sinal = "+" if n > 0 else ("-" if n < 0 else "")
    texto = f"{abs(n):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{sinal}R$ {texto}"


def _texto_pdf(texto: Any, max_len: int | None = None) -> str:
    """Sanitiza texto para Helvetica Latin-1 preservando acentos PT-BR."""
    s = "" if texto is None else str(texto)
    substituicoes = {
        "—": "-",
        "–": "-",
        "→": "->",
        "•": "|",
        "…": "...",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "°": "o",
        "º": "o",
        "ª": "a",
        "\u00a0": " ",
    }
    for orig, dest in substituicoes.items():
        s = s.replace(orig, dest)
    s = s.encode("latin-1", errors="ignore").decode("latin-1").strip()
    if max_len is not None and len(s) > max_len:
        s = s[: max(1, max_len - 3)].rstrip() + "..."
    return s


# -----------------------------------------------------------------------------
# 1. Montagem de Dados Executivos — Corte & Religação
# -----------------------------------------------------------------------------
def montar_dados_resumo_executivo_corte(
    caminho_banco: Path | str,
    *,
    ciclo: str | None = None,
    ciclo_comparacao: str | None = None,
    metas_config: dict[str, int | float] | None = None,
    deduplicar_os: bool = True,
    incluir_auditoria: bool = True,
    top_n: int = 5,
    top_piores_n: int = 10,
    dias_uteis_referencia: int | None = None,
    contrato_id: str = CONTRATO_CORTE,
) -> dict[str, Any]:
    """Consolida KPIs, metas, faturamento, SLA, comparativo e ofensores do Corte ou Cadastro (LGPD-safe)."""
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    tipo_meta = "faturamento" if eh_cadastro else "os"
    contrato_nome = "Cadastro & Vistoria" if eh_cadastro else "Corte & Religação"
    cfg = carregar_config_cadastro() if eh_cadastro else carregar_config()
    metas_padrao = {"Moto": 10000, "Carro": 24000} if eh_cadastro else {"Moto": 500, "Carro": 60}
    metas = dict(metas_config or cfg.get("metas") or metas_padrao)
    modo_contagem = (
        MODO_CONTAGEM_UNICA
        if deduplicar_os
        else cfg.get("modo_contagem_os", MODO_CONTAGEM_UNICA)
    )
    limite = max(3, min(int(top_n), 15))
    limite_piores = max(1, min(int(top_piores_n), 20))
    ciclos_info = listar_ciclos_banco(caminho_banco)
    ciclos_disp: list[str] = list(ciclos_info.get("ciclos") or [])
    dias_por_ciclo = obter_dias_operacao_por_ciclo_banco(caminho_banco)

    if not ciclos_disp:
        return {
            "encontrado": False,
            "contrato_id": contrato_id,
            "contrato_nome": contrato_nome,
            "tipo_meta": tipo_meta,
            "titulo": f"Resumo Executivo de Fechamento — {contrato_nome}",
            "periodo_label": "Base vazia",
            "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "erro": f"Nenhum ciclo carregado na base do contrato {contrato_nome}.",
        }

    ciclo_alvo = ciclo.strip() if ciclo and ciclo.strip() else ciclos_disp[-1]
    painel = consultar_painel_producao_banco(
        caminho_banco,
        ciclo=ciclo_alvo,
        metas_config=metas,
        modo_contagem_os=modo_contagem,
        tipo_meta=tipo_meta,
    )
    if not painel.get("encontrado"):
        return {
            "encontrado": False,
            "contrato_id": contrato_id,
            "contrato_nome": contrato_nome,
            "tipo_meta": tipo_meta,
            "titulo": f"Resumo Executivo de Fechamento — {contrato_nome}",
            "periodo_label": str(ciclo_alvo),
            "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "erro": painel.get("erro") or f"Ciclo '{ciclo_alvo}' não encontrado.",
        }

    ciclo_efetivo = str(painel.get("ciclo_selecionado") or ciclo_alvo)
    metas_res = avaliar_metas_banco(
        caminho_banco,
        ciclo=ciclo_efetivo,
        metas_config=metas,
        deduplicar_os=deduplicar_os,
        tipo_meta=tipo_meta,
    )
    fat_res = consultar_faturamento_banco(caminho_banco, ciclo=ciclo_efetivo, top_n=limite)
    tempos_res = consultar_tempos_e_sla_banco(caminho_banco, ciclo=ciclo_efetivo)
    motivos_res = agrupar_por_dimensao_banco(
        caminho_banco,
        dimensao="motivo_nao_execucao",
        ciclo=ciclo_efetivo,
        apenas_concluidas=False,
        top_n=limite,
        deduplicar_os=deduplicar_os,
    )
    pendencias_res = consultar_pendencias_cadastro_banco(caminho_banco)

    # Comparativo automático contra ciclo anterior (ou informado)
    ciclo_base_comp: str | None = None
    if ciclo_comparacao and str(ciclo_comparacao).strip():
        ciclo_base_comp = str(ciclo_comparacao).strip()
    elif ciclo_efetivo in ciclos_disp:
        idx_c = ciclos_disp.index(ciclo_efetivo)
        if idx_c > 0:
            ciclo_base_comp = ciclos_disp[idx_c - 1]
    elif len(ciclos_disp) >= 2:
        ciclo_base_comp = ciclos_disp[-2]

    comparativo_res: dict[str, Any] | None = None
    if ciclo_base_comp and ciclo_base_comp != ciclo_efetivo:
        comp_raw = comparar_ciclos_banco(
            caminho_banco,
            ciclo_base=ciclo_base_comp,
            ciclo_comparado=ciclo_efetivo,
            deduplicar_os=deduplicar_os,
            top_n=limite,
        )
        if comp_raw.get("encontrado"):
            comparativo_res = comp_raw

    anomalias_resumo: dict[str, Any] = {
        "total_anomalias": 0,
        "equipes_com_anomalias": 0,
        "contagem_por_tipo": {},
    }
    if incluir_auditoria:
        aud = detectar_anomalias_banco(caminho_banco, ciclo=ciclo_efetivo, tamanho_pagina=10)
        if aud.get("encontrado"):
            res_aud = aud.get("resumo") or {}
            anomalias_resumo = {
                "total_anomalias": int(res_aud.get("total_anomalias_escopo", 0)),
                "equipes_com_anomalias": int(res_aud.get("equipes_com_anomalias", 0)),
                "contagem_por_tipo": dict(res_aud.get("contagem_por_tipo") or {}),
                "ranking_equipes": list((aud.get("ranking_equipes") or [])[:limite]),
            }

    kpis_painel = painel.get("kpis") or {}
    total_os = int(kpis_painel.get("total_os", 0))
    concluidas = int(kpis_painel.get("concluidas", 0))
    fat_total = float(fat_res.get("valor_total", 0.0))
    ticket_medio = round(fat_total / concluidas, 2) if concluidas > 0 else 0.0

    dias_operacao_ciclo = int(metas_res.get("dias_operacao_ciclo", 0))
    media_dias_trabalhados = float(metas_res.get("media_dias_trabalhados", 0.0))
    faturamento_por_dia = round(fat_total / dias_operacao_ciclo, 2) if dias_operacao_ciclo > 0 else 0.0
    os_concluidas_por_dia = round(concluidas / dias_operacao_ciclo, 2) if dias_operacao_ciclo > 0 else 0.0
    total_os_por_dia = round(total_os / dias_operacao_ciclo, 2) if dias_operacao_ciclo > 0 else 0.0

    # Projeção exclusivamente para ciclo em andamento, com base padrão em 24 dias úteis
    idx_efetivo = (
        ciclos_disp.index(ciclo_efetivo)
        if ciclo_efetivo in ciclos_disp
        else max(len(ciclos_disp) - 1, 0)
    )
    ciclos_anteriores = ciclos_disp[:idx_efetivo]
    ciclos_anteriores_base = [
        {"ciclo": c, "dias_uteis": int(dias_por_ciclo[c]["dias_operacao"])}
        for c in ciclos_anteriores
        if c in dias_por_ciclo and int(dias_por_ciclo[c].get("dias_operacao") or 0) > 0
    ]
    dias_ref_final = (
        int(dias_uteis_referencia)
        if (dias_uteis_referencia is not None and int(dias_uteis_referencia) > 0)
        else DIAS_UTEIS_PROJECAO_PADRAO
    )
    eh_ultimo_ciclo = bool(ciclos_disp and ciclo_efetivo == ciclos_disp[-1])
    ciclo_em_andamento = bool(
        eh_ultimo_ciclo and dias_ref_final > 0 and 0 < dias_operacao_ciclo < dias_ref_final
    )
    dias_restantes = max(dias_ref_final - dias_operacao_ciclo, 0) if ciclo_em_andamento else 0
    progresso_ciclo_pct = (
        round((dias_operacao_ciclo / dias_ref_final) * 100.0, 1)
        if (ciclo_em_andamento and dias_ref_final > 0)
        else 100.0
    )
    projecao_faturamento = (
        round(faturamento_por_dia * dias_ref_final, 2) if ciclo_em_andamento else round(fat_total, 2)
    )
    projecao_os_concluidas = (
        int(round(os_concluidas_por_dia * dias_ref_final)) if ciclo_em_andamento else concluidas
    )
    projecao_total_os = (
        int(round(total_os_por_dia * dias_ref_final)) if ciclo_em_andamento else total_os
    )

    bateram = list(metas_res.get("bateram_meta") or [])
    nao_bateram = list(metas_res.get("nao_bateram_meta") or [])
    criticas_meta = sorted(
        nao_bateram,
        key=lambda e: (e.get("percentual_atingido", 0.0), -e.get("saldo_faltante", 0)),
    )[:limite]

    eh_fat_meta = tipo_meta == "faturamento"

    def _enriquecer_equipe_resumo(eq: dict[str, Any]) -> dict[str, Any]:
        dias_trab = int(eq.get("dias_trabalhados") or 0)
        valor_eq = round(float(eq.get("valor_total") or 0.0), 2)
        os_eq = int(eq.get("os_realizadas") or 0)
        fat_dia_eq = round(
            float(
                eq.get("media_diaria_faturamento")
                if eq.get("media_diaria_faturamento") is not None
                else (valor_eq / dias_trab if dias_trab > 0 else 0.0)
            ),
            2,
        )
        os_dia_eq = round(
            float(
                eq.get("media_diaria_os")
                if eq.get("media_diaria_os") is not None
                else (os_eq / dias_trab if dias_trab > 0 else 0.0)
            ),
            2,
        )
        meta_eq = float(eq.get("meta") or 0.0)
        if ciclo_em_andamento and dias_trab > 0:
            proj_fat_eq = round(valor_eq + fat_dia_eq * dias_restantes, 2)
            proj_os_eq = int(round(os_eq + os_dia_eq * dias_restantes))
            base_proj = proj_fat_eq if eh_fat_meta else float(proj_os_eq)
            pct_proj_eq = round((base_proj / meta_eq) * 100.0, 1) if meta_eq > 0 else 100.0
        else:
            proj_fat_eq = valor_eq
            proj_os_eq = os_eq
            pct_proj_eq = round(float(eq.get("percentual_atingido") or 0.0), 1)
        return {
            "equipe": str(eq.get("equipe") or ""),
            "tipo_veiculo": str(eq.get("tipo_veiculo") or "Moto"),
            "os_realizadas": os_eq,
            "valor_total": valor_eq,
            "meta": eq.get("meta", 0),
            "percentual_atingido": round(float(eq.get("percentual_atingido") or 0.0), 1),
            "saldo_faltante": eq.get("saldo_faltante", 0),
            "bateu_meta": bool(eq.get("bateu_meta", False)),
            "dias_trabalhados": dias_trab,
            "faturamento_por_dia": fat_dia_eq,
            "os_por_dia": os_dia_eq,
            "ciclo_parcial": bool(eq.get("ciclo_parcial", False)),
            "projecao_faturamento": proj_fat_eq,
            "projecao_os": proj_os_eq,
            "pct_projecao": pct_proj_eq,
        }

    todas_equipes_enriq = [_enriquecer_equipe_resumo(e) for e in (bateram + nao_bateram)]
    chave_piores = lambda e: (
        e["percentual_atingido"],
        e["valor_total"] if eh_fat_meta else e["os_realizadas"],
        e["faturamento_por_dia"],
        e["equipe"],
    )
    top_piores_carro = sorted(
        [e for e in todas_equipes_enriq if e["tipo_veiculo"] == "Carro"],
        key=chave_piores,
    )[:limite_piores]
    top_piores_moto = sorted(
        [e for e in todas_equipes_enriq if e["tipo_veiculo"] != "Carro"],
        key=chave_piores,
    )[:limite_piores]

    sla_info = tempos_res.get("sla") or {}
    tempos_info = tempos_res.get("tempos") or {}

    return {
        "encontrado": True,
        "contrato_id": contrato_id,
        "contrato_nome": contrato_nome,
        "tipo_meta": tipo_meta,
        "titulo": f"Resumo Executivo de Fechamento — Ciclo {ciclo_efetivo}",
        "periodo_label": ciclo_efetivo,
        "ciclo_comparacao": comparativo_res.get("ciclo_base") if comparativo_res else None,
        "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "metas_aplicadas": metas,
        "kpis": {
            "total_os": total_os,
            "concluidas": concluidas,
            "improdutivas": int(kpis_painel.get("improdutivas", 0)),
            "taxa_execucao_pct": float(kpis_painel.get("taxa_execucao_pct", 0.0)),
            "sla_pct": kpis_painel.get("sla_pct"),
            "sla_avaliados": int(kpis_painel.get("sla_avaliados", 0)),
            "duracao_media_min": tempos_info.get("duracao_media_minutos"),
            "deslocamento_medio_min": tempos_info.get("deslocamento_medio_minutos"),
            "faturamento_total": fat_total,
            "valor_concluido": float(fat_res.get("valor_concluido", 0.0)),
            "valor_nao_concluido": float(fat_res.get("valor_nao_concluido", 0.0)),
            "ticket_medio_os": ticket_medio,
            "dias_operacao_ciclo": dias_operacao_ciclo,
            "media_dias_trabalhados": media_dias_trabalhados,
            "faturamento_por_dia": faturamento_por_dia,
            "os_concluidas_por_dia": os_concluidas_por_dia,
            "total_equipes": int(kpis_painel.get("total_equipes", 0)),
            "equipes_bateram_meta": int(kpis_painel.get("equipes_bateram_meta", 0)),
            "pct_meta_geral": float(kpis_painel.get("pct_meta_geral", 0.0)),
            "taxa_dentro_sla_pct": sla_info.get("taxa_dentro_sla_pct"),
        },
        "projecao": {
            "ciclo_em_andamento": ciclo_em_andamento,
            "dias_trabalhados_ciclo": dias_operacao_ciclo,
            "media_dias_trabalhados_equipes": media_dias_trabalhados,
            "dias_uteis_referencia": dias_ref_final,
            "dias_restantes": dias_restantes,
            "progresso_ciclo_pct": progresso_ciclo_pct,
            "ciclos_anteriores_base": ciclos_anteriores_base,
            "faturamento_por_dia": faturamento_por_dia,
            "os_concluidas_por_dia": os_concluidas_por_dia,
            "projecao_faturamento": projecao_faturamento,
            "projecao_os_concluidas": projecao_os_concluidas,
            "projecao_total_os": projecao_total_os,
        },
        "metas": {
            "total_equipes": int(metas_res.get("total_equipes", 0)),
            "total_bateram_meta": int(metas_res.get("total_bateram_meta", 0)),
            "total_nao_bateram_meta": int(metas_res.get("total_nao_bateram_meta", 0)),
            "equipes_ciclo_parcial_abaixo_meta": int(
                metas_res.get("equipes_ciclo_parcial_abaixo_meta", 0)
            ),
            "dias_operacao_ciclo": dias_operacao_ciclo,
            "media_dias_trabalhados": media_dias_trabalhados,
            "top_destaques": bateram[:limite],
        },
        "faturamento": {
            "valor_total": fat_total,
            "valor_concluido": float(fat_res.get("valor_concluido", 0.0)),
            "valor_nao_concluido": float(fat_res.get("valor_nao_concluido", 0.0)),
            "faturamento_por_dia": faturamento_por_dia,
            "ticket_medio_os": ticket_medio,
            "registros_sem_valor": int(fat_res.get("registros_sem_valor", 0)),
            "top_servicos": list(fat_res.get("top_servicos") or [])[:limite],
            "top_equipes": list(fat_res.get("top_equipes") or [])[:limite],
        },
        "regionais": [
            {
                "regional": r.get("regional", "Sem Regional"),
                "total_equipes": int(r.get("total_equipes", 0)),
                "equipes_bateram_meta": int(r.get("equipes_bateram_meta", 0)),
                "total_os": int(r.get("total_os", 0)),
                "concluidas": int(r.get("concluidas", 0)),
                "improdutivas": int(r.get("improdutivas", 0)),
                "taxa_execucao_pct": float(r.get("taxa_execucao_pct", 0.0)),
                "sla_pct": r.get("sla_pct"),
                "faturamento": float(r.get("faturamento", 0.0)),
                "pct_meta": float(r.get("pct_meta", 0.0)),
            }
            for r in (painel.get("regionais") or [])
        ],
        "comparativo": comparativo_res,
        "ofensores": {
            "top_motivos_nao_execucao": list(motivos_res.get("itens") or [])[:limite],
            "equipes_criticas_meta": criticas_meta,
            "top_piores_carro": top_piores_carro,
            "top_piores_moto": top_piores_moto,
            "quedas_producao": (
                list((comparativo_res or {}).get("maiores_quedas_producao") or [])[:limite]
            ),
            "pendencias_cadastro": {
                "equipes_sem_cadastro": int(pendencias_res.get("total_equipes_sem_cadastro", 0)),
                "servicos_sem_valor": int(pendencias_res.get("total_servicos_sem_valor", 0)),
            },
            "auditoria": anomalias_resumo,
        },
        "avisos_capacidades": [],
    }


def montar_dados_resumo_executivo_cadastro(
    caminho_banco: Path | str,
    *,
    ciclo: str | None = None,
    ciclo_comparacao: str | None = None,
    metas_config: dict[str, int | float] | None = None,
    deduplicar_os: bool = True,
    incluir_auditoria: bool = True,
    top_n: int = 5,
    top_piores_n: int = 10,
    dias_uteis_referencia: int | None = None,
) -> dict[str, Any]:
    """Consolida KPIs, metas financeiras (R$), faturamento, SLA e ofensores de Cadastro."""
    return montar_dados_resumo_executivo_corte(
        caminho_banco,
        ciclo=ciclo,
        ciclo_comparacao=ciclo_comparacao,
        metas_config=metas_config,
        deduplicar_os=deduplicar_os,
        incluir_auditoria=incluir_auditoria,
        top_n=top_n,
        top_piores_n=top_piores_n,
        dias_uteis_referencia=dias_uteis_referencia,
        contrato_id=CONTRATO_CADASTRO,
    )


# -----------------------------------------------------------------------------
# 2. Montagem de Dados Executivos — FTE
# -----------------------------------------------------------------------------
def montar_dados_resumo_executivo_fte(
    caminho_banco: Path | str,
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    data_inicio_base: str | None = None,
    data_fim_base: str | None = None,
    meta_por_agente: int | None = None,
    incluir_auditoria: bool = True,
    top_n: int = 5,
) -> dict[str, Any]:
    """Consolida KPIs, metas, categorias, comparativo e ofensores do FTE (LGPD-safe)."""
    cfg_fte = carregar_config_fte()
    meta_eff = int(meta_por_agente if meta_por_agente is not None else cfg_fte.get("meta_por_agente", 50))
    limite = max(3, min(int(top_n), 15))

    periodos = listar_periodos_fte(caminho_banco)
    datas_disp: list[str] = list(periodos.get("datas_disponiveis") or [])
    if not datas_disp:
        return {
            "encontrado": False,
            "contrato_id": CONTRATO_FTE,
            "contrato_nome": "FTE",
            "titulo": "Resumo Executivo de Fechamento — FTE",
            "periodo_label": "Base vazia",
            "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "erro": "Nenhuma visita carregada na base do contrato FTE.",
        }

    painel = consultar_painel_producao_fte(
        caminho_banco,
        data_inicio=data_inicio,
        data_fim=data_fim,
        meta_por_agente=meta_eff,
    )
    prod = consultar_producao_categorias_fte(
        caminho_banco,
        data_inicio=data_inicio,
        data_fim=data_fim,
    )
    metas_res = avaliar_metas_fte(
        caminho_banco,
        meta_por_agente=meta_eff,
        data_inicio=data_inicio,
        data_fim=data_fim,
        incluir_zerados=True,
    )
    ranking_eq = consultar_ranking_fte(
        caminho_banco,
        nivel="equipe",
        metrica="total_visitas",
        data_inicio=data_inicio,
        data_fim=data_fim,
        top_n=limite,
    )
    fora_lista = listar_agentes_fora_lista_fte(caminho_banco)

    comparativo_res: dict[str, Any] | None = None
    if len(datas_disp) >= 2:
        di_comp = data_inicio or datas_disp[-1]
        df_comp = data_fim or datas_disp[-1]
        di_base = data_inicio_base or datas_disp[-2]
        df_base = data_fim_base or datas_disp[-2]
        if (di_base, df_base) != (di_comp, df_comp):
            comp_raw = comparar_periodos_fte(
                caminho_banco,
                data_inicio_base=di_base,
                data_fim_base=df_base,
                data_inicio_comparado=di_comp,
                data_fim_comparado=df_comp,
                top_n=limite,
            )
            if comp_raw.get("encontrado"):
                comparativo_res = comp_raw

    anomalias_resumo: dict[str, Any] = {
        "total_anomalias": 0,
        "agentes_com_anomalias": 0,
        "contagem_por_tipo": {},
    }
    if incluir_auditoria:
        aud = detectar_anomalias_fte(
            caminho_banco,
            data_inicio=data_inicio,
            data_fim=data_fim,
            tamanho_pagina=10,
        )
        if aud.get("encontrado"):
            res_aud = aud.get("resumo") or {}
            anomalias_resumo = {
                "total_anomalias": int(res_aud.get("total_anomalias_escopo", 0)),
                "agentes_com_anomalias": int(res_aud.get("agentes_com_anomalias", 0)),
                "contagem_por_tipo": dict(res_aud.get("contagem_por_tipo") or {}),
                "ranking_agentes": list((aud.get("ranking_agentes") or [])[:limite]),
            }

    kpis_p = painel.get("kpis") or {}
    nao_bateram = list(metas_res.get("nao_bateram_meta") or [])
    criticos_meta = sorted(
        nao_bateram,
        key=lambda a: (a.get("percentual_atingido", 0.0), -a.get("saldo_faltante", 0)),
    )[:limite]
    bateram = list(metas_res.get("bateram_meta") or [])

    avisos_cap = [
        msg
        for msg in (
            mensagem_capacidade_ausente(CONTRATO_FTE, "tem_faturamento"),
            mensagem_capacidade_ausente(CONTRATO_FTE, "tem_sla"),
        )
        if msg
    ]

    periodo_label = str(painel.get("periodo_label") or "Todo o período")
    return {
        "encontrado": True,
        "contrato_id": CONTRATO_FTE,
        "contrato_nome": "FTE",
        "titulo": f"Resumo Executivo de Fechamento — FTE ({periodo_label})",
        "periodo_label": periodo_label,
        "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "meta_por_agente": meta_eff,
        "kpis": {
            "total_visitas": int(kpis_p.get("total", prod.get("total_visitas", 0))),
            "vendas": int(kpis_p.get("vendas", prod.get("total_vendas", 0))),
            "ausente": int(kpis_p.get("ausente", 0)),
            "recusa": int(kpis_p.get("recusa", 0)),
            "fraude": int(kpis_p.get("fraude", 0)),
            "outros": int(kpis_p.get("outros", 0)),
            "taxa_conversao_pct": float(kpis_p.get("taxa_conversao_pct", prod.get("taxa_conversao_pct", 0.0))),
            "agentes_cadastrados": int(kpis_p.get("agentes_cadastrados", 0)),
            "agentes_ativos": int(kpis_p.get("agentes_ativos", prod.get("agentes_ativos", 0))),
            "agentes_bateram_meta": int(kpis_p.get("agentes_bateram_meta", 0)),
            "meta_total": int(kpis_p.get("meta_total", 0)),
            "pct_meta_geral": float(kpis_p.get("pct_meta_geral", 0.0)),
            "cobertura_gps_pct": float(prod.get("cobertura_gps_pct", 0.0)),
        },
        "metas": {
            "total_agentes_avaliados": int(metas_res.get("total_agentes_avaliados", 0)),
            "total_bateram_meta": int(metas_res.get("total_bateram_meta", 0)),
            "total_nao_bateram_meta": int(metas_res.get("total_nao_bateram_meta", 0)),
            "total_zerados": int(metas_res.get("total_zerados", 0)),
            "top_destaques": bateram[:limite],
            "top_equipes": list(ranking_eq.get("itens") or [])[:limite],
        },
        "regionais": [
            {
                "regional": r.get("regional", "Sem Regional"),
                "total_equipes": int(r.get("total_equipes", 0)),
                "agentes_ativos": int(r.get("agentes_ativos", 0)),
                "agentes_bateram_meta": int(r.get("agentes_bateram_meta", 0)),
                "total": int(r.get("total", 0)),
                "vendas": int(r.get("vendas", 0)),
                "ausente": int(r.get("ausente", 0)),
                "recusa": int(r.get("recusa", 0)),
                "fraude": int(r.get("fraude", 0)),
                "taxa_conversao_pct": float(r.get("taxa_conversao_pct", 0.0)),
                "pct_meta": float(r.get("pct_meta", 0.0)),
            }
            for r in (painel.get("regionais") or [])
        ],
        "comparativo": comparativo_res,
        "ofensores": {
            "agentes_criticos_meta": criticos_meta,
            "quedas_equipes": (
                list((comparativo_res or {}).get("maiores_quedas_equipes") or [])[:limite]
            ),
            "agentes_fora_lista": len(fora_lista),
            "auditoria": anomalias_resumo,
        },
        "avisos_capacidades": avisos_cap,
    }


# -----------------------------------------------------------------------------
# 3. Renderização em Markdown
# -----------------------------------------------------------------------------
def gerar_resumo_executivo_markdown(dados: dict[str, Any]) -> str:
    """Formata o relatório executivo de fechamento em Markdown estruturado (LGPD-safe)."""
    if not dados.get("encontrado"):
        return (
            f"# {dados.get('titulo', 'Resumo Executivo')}\n\n"
            f"⚠️ {dados.get('erro', 'Sem dados disponíveis para gerar o resumo.')}\n"
        )

    contrato_id = dados.get("contrato_id", CONTRATO_CORTE)
    linhas: list[str] = [
        f"# {dados['titulo']}",
        "",
        f"- **Contrato:** {dados.get('contrato_nome')}",
        f"- **Período / Ciclo:** {dados.get('periodo_label')}",
        f"- **Gerado em:** {dados.get('gerado_em')}",
        "- **Conformidade:** Relatório agregado LGPD-safe (sem dados pessoais de moradores).",
        "",
    ]

    kpis = dados.get("kpis") or {}
    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        eh_fat = contrato_id == CONTRATO_CADASTRO or dados.get("tipo_meta") == "faturamento"
        metas_app = dados.get("metas_aplicadas") or (
            {"Moto": 10000, "Carro": 24000} if eh_fat else {"Moto": 500, "Carro": 60}
        )
        meta_moto_txt = _fmt_brl(metas_app.get("Moto", 10000)) if eh_fat else _fmt_int(metas_app.get("Moto", 500))
        meta_carro_txt = _fmt_brl(metas_app.get("Carro", 24000)) if eh_fat else _fmt_int(metas_app.get("Carro", 60))
        proj = dados.get("projecao") or {}
        dias_op = int(proj.get("dias_trabalhados_ciclo", kpis.get("dias_operacao_ciclo", 0)))
        media_dias_eq = float(proj.get("media_dias_trabalhados_equipes", kpis.get("media_dias_trabalhados", 0.0)))
        fat_dia = float(proj.get("faturamento_por_dia", kpis.get("faturamento_por_dia", 0.0)))
        os_dia = float(proj.get("os_concluidas_por_dia", kpis.get("os_concluidas_por_dia", 0.0)))
        dias_ref = int(proj.get("dias_uteis_referencia", 0))
        em_andamento = bool(proj.get("ciclo_em_andamento", False))
        media_dias_txt = f"{media_dias_eq:.1f}".replace(".", ",")
        os_dia_txt = f"{os_dia:.1f}".replace(".", ",")
        dias_ciclo_txt = (
            f"{dias_op} de {dias_ref} dias úteis ({_fmt_pct(proj.get('progresso_ciclo_pct'))} • média {media_dias_txt} d/equipe)"
            if em_andamento and dias_ref > 0
            else f"{dias_op} dia(s) (média {media_dias_txt} d/equipe)"
        )
        linhas.extend(
            [
                "## 1. Indicadores Consolidados (KPIs)",
                "",
                "| Indicador | Valor |",
                "| :--- | ---: |",
                f"| Total de OS no ciclo | {_fmt_int(kpis.get('total_os'))} |",
                f"| OS Concluídas | {_fmt_int(kpis.get('concluidas'))} |",
                f"| OS Improdutivas (Não Concluído) | {_fmt_int(kpis.get('improdutivas'))} |",
                f"| Taxa de Execução | {_fmt_pct(kpis.get('taxa_execucao_pct'))} |",
                f"| SLA no Prazo | {_fmt_pct(kpis.get('sla_pct'))} |",
                f"| Faturamento Total | {_fmt_brl(kpis.get('faturamento_total'))} |",
                f"| Faturamento Médio por Dia (R$/dia) | {_fmt_brl(fat_dia)} |",
                f"| OS Concluídas por Dia | {os_dia_txt} OS/dia |",
                f"| Dias Trabalhados no Ciclo | {dias_ciclo_txt} |",
                f"| Ticket Médio por OS Concluída | {_fmt_brl(kpis.get('ticket_medio_os'))} |",
                f"| Equipes na Meta (Moto: {meta_moto_txt} / Carro: {meta_carro_txt}) | {kpis.get('equipes_bateram_meta', 0)} de {kpis.get('total_equipes', 0)} ({_fmt_pct(kpis.get('pct_meta_geral'))} geral) |",
                "",
            ]
        )

        if em_andamento and dias_ref > 0:
            total_os_dia_txt = _fmt_dec(float(kpis.get("total_os", 0)) / max(dias_op, 1), 1)
            linhas.extend(
                [
                    "### Projeção de Fechamento (Ciclo em Andamento)",
                    "",
                    f"> Ciclo em andamento com **{dias_op} de {dias_ref} dias úteis** "
                    f"({_fmt_pct(proj.get('progresso_ciclo_pct'))} decorrido; restam **{proj.get('dias_restantes', 0)} dia(s)** "
                    f"— projeção calculada sobre base de **{dias_ref} dias úteis**).",
                    "",
                    f"| Indicador Projetado | Ritmo Atual (/dia) | Projeção ({dias_ref} dias úteis) |",
                    "| :--- | ---: | ---: |",
                    f"| Faturamento | {_fmt_brl(fat_dia)} | {_fmt_brl(proj.get('projecao_faturamento'))} |",
                    f"| OS Concluídas | {_fmt_dec(os_dia, 1)} OS/dia | {_fmt_int(proj.get('projecao_os_concluidas'))} OS |",
                    f"| Total de OS | {total_os_dia_txt} OS/dia | {_fmt_int(proj.get('projecao_total_os'))} OS |",
                    "",
                ]
            )

        fat = dados.get("faturamento") or {}
        linhas.extend(
            [
                "## 2. Faturamento & Top Serviços",
                "",
                f"- **Faturamento em OS Concluídas:** {_fmt_brl(fat.get('valor_concluido'))}",
                f"- **Faturamento em Improdutivas:** {_fmt_brl(fat.get('valor_nao_concluido'))}",
                f"- **Registros sem preço unitário:** {_fmt_int(fat.get('registros_sem_valor'))}",
                "",
            ]
        )
        if fat.get("top_servicos"):
            linhas.extend(
                [
                    "| Serviço | Qtd. | Faturamento |",
                    "| :--- | ---: | ---: |",
                ]
            )
            for s in fat["top_servicos"]:
                linhas.append(
                    f"| {s['servico']} | {_fmt_int(s['quantidade'])} | {_fmt_brl(s['valor_total'])} |"
                )
            linhas.append("")

        regionais = dados.get("regionais") or []
        if regionais:
            linhas.extend(
                [
                    "## 3. Desempenho por Regional",
                    "",
                    "| Regional | Equipes (Meta) | Concluídas | Total OS | Execução | SLA | Faturamento | Meta % |",
                    "| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for reg in regionais:
                linhas.append(
                    f"| {reg['regional']} | {reg['equipes_bateram_meta']}/{reg['total_equipes']} | "
                    f"{_fmt_int(reg['concluidas'])} | {_fmt_int(reg['total_os'])} | "
                    f"{_fmt_pct(reg['taxa_execucao_pct'])} | {_fmt_pct(reg['sla_pct'])} | "
                    f"{_fmt_brl(reg['faturamento'])} | {_fmt_pct(reg['pct_meta'])} |"
                )
            linhas.append("")

        comp = dados.get("comparativo")
        linhas.append("## 4. Comparativo entre Ciclos")
        linhas.append("")
        if comp:
            var = comp.get("variacao_geral") or (comp.get("resumo_geral") or {}).get("variacao") or {}
            linhas.extend(
                [
                    f"Comparação de **{comp['ciclo_comparado']}** frente ao ciclo base **{comp['ciclo_base']}**:",
                    "",
                    f"- **Variação de OS Concluídas:** {_fmt_delta_int(var.get('delta_os'))} ({_fmt_pct(var.get('variacao_os_pct'))})",
                    f"- **Variação de Faturamento:** {_fmt_brl(var.get('delta_valor_total'))} ({_fmt_pct(var.get('variacao_valor_pct'))})",
                    f"- **Variação da Improdutividade:** {_fmt_delta_pp(var.get('delta_taxa_improdutividade_pp'))}",
                    f"- **Variação de SLA:** {_fmt_delta_pp(var.get('delta_taxa_sla_pp'))}",
                    "",
                ]
            )
            altas = comp.get("maiores_altas_producao") or []
            if altas:
                linhas.append("**Maiores Altas de Produção:**")
                for item in altas:
                    linhas.append(
                        f"- {item['equipe']} ({item.get('tipo_veiculo', 'Moto')}): "
                        f"{_fmt_int(item.get('os_base'))} -> {_fmt_int(item.get('os_comparado'))} OS "
                        f"({_fmt_delta_int(item.get('delta_os'))})"
                    )
                linhas.append("")
        else:
            linhas.append("Apenas 1 ciclo disponível no recorte — comparativo não aplicável.\n")

        of = dados.get("ofensores") or {}
        linhas.extend(["## 5. Principais Ofensores & Auditoria", ""])
        motivos = of.get("top_motivos_nao_execucao") or []
        if motivos:
            linhas.append("**Top Motivos de Improdutiva / Não Execução:**")
            for m in motivos:
                qtd_m = m.get("quantidade") if m.get("quantidade") is not None else m.get("valor", 0)
                linhas.append(f"- {m.get('categoria')}: {_fmt_int(qtd_m)} registros")
            linhas.append("")
        quedas = of.get("quedas_producao") or []
        if quedas:
            linhas.append("**Maiores Quedas de Produção frente ao Ciclo Anterior:**")
            for q in quedas:
                linhas.append(
                    f"- {q['equipe']} ({q.get('tipo_veiculo', 'Moto')}): "
                    f"{_fmt_int(q.get('os_base'))} -> {_fmt_int(q.get('os_comparado'))} OS "
                    f"({_fmt_delta_int(q.get('delta_os'))})"
                )
            linhas.append("")
        crit = of.get("equipes_criticas_meta") or []
        if crit:
            linhas.append("**Equipes Abaixo da Meta (Maior Distância):**")
            for c in crit:
                parcial = " *(ciclo parcial)*" if c.get("ciclo_parcial") else ""
                if eh_fat:
                    linhas.append(
                        f"- {c['equipe']} ({c['tipo_veiculo']}): {_fmt_brl(c.get('valor_total', 0.0))}/{_fmt_brl(c['meta'])} "
                        f"({_fmt_pct(c['percentual_atingido'])}) — faltam {_fmt_brl(c['saldo_faltante'])}{parcial}"
                    )
                else:
                    linhas.append(
                        f"- {c['equipe']} ({c['tipo_veiculo']}): {_fmt_int(c['os_realizadas'])}/{_fmt_int(c['meta'])} "
                        f"({_fmt_pct(c['percentual_atingido'])}) — faltam {_fmt_int(c['saldo_faltante'])}{parcial}"
                    )
            linhas.append("")

        def _render_tabela_piores_md(titulo_bloco: str, lista_eq: list[dict[str, Any]]) -> None:
            if not lista_eq:
                return
            linhas.append(f"### {titulo_bloco}")
            linhas.append("")
            if em_andamento:
                if eh_fat:
                    linhas.append("| # | Equipe | Faturamento | Meta | % Meta | Dias Trab. | R$/dia | Projeção |")
                    linhas.append("| :---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
                else:
                    linhas.append("| # | Equipe | OS | Meta | % Meta | Dias Trab. | R$/dia | Projeção |")
                    linhas.append("| :---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
                for idx_p, eq in enumerate(lista_eq, start=1):
                    real_txt = _fmt_brl(eq.get("valor_total", 0.0)) if eh_fat else _fmt_int(eq.get("os_realizadas", 0))
                    meta_txt = _fmt_brl(eq.get("meta", 0.0)) if eh_fat else _fmt_int(eq.get("meta", 0))
                    proj_txt = (
                        f"{_fmt_brl(eq.get('projecao_faturamento', 0.0))} ({_fmt_pct(eq.get('pct_projecao'))})"
                        if eh_fat
                        else f"{_fmt_int(eq.get('projecao_os', 0))} OS ({_fmt_pct(eq.get('pct_projecao'))})"
                    )
                    linhas.append(
                        f"| {idx_p} | {eq['equipe']} | {real_txt} | {meta_txt} | "
                        f"{_fmt_pct(eq.get('percentual_atingido'))} | {_fmt_int(eq.get('dias_trabalhados', 0))} | "
                        f"{_fmt_brl(eq.get('faturamento_por_dia', 0.0))} | {proj_txt} |"
                    )
            else:
                if eh_fat:
                    linhas.append("| # | Equipe | Faturamento | Meta | % Meta | Dias Trab. | R$/dia |")
                    linhas.append("| :---: | :--- | ---: | ---: | ---: | ---: | ---: |")
                    for idx_p, eq in enumerate(lista_eq, start=1):
                        linhas.append(
                            f"| {idx_p} | {eq['equipe']} | {_fmt_brl(eq.get('valor_total', 0.0))} | "
                            f"{_fmt_brl(eq.get('meta', 0.0))} | {_fmt_pct(eq.get('percentual_atingido'))} | "
                            f"{_fmt_int(eq.get('dias_trabalhados', 0))} | {_fmt_brl(eq.get('faturamento_por_dia', 0.0))} |"
                        )
                else:
                    linhas.append("| # | Equipe | OS | Meta | % Meta | Dias Trab. | Faturamento | R$/dia |")
                    linhas.append("| :---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
                    for idx_p, eq in enumerate(lista_eq, start=1):
                        linhas.append(
                            f"| {idx_p} | {eq['equipe']} | {_fmt_int(eq.get('os_realizadas', 0))} | "
                            f"{_fmt_int(eq.get('meta', 0))} | {_fmt_pct(eq.get('percentual_atingido'))} | "
                            f"{_fmt_int(eq.get('dias_trabalhados', 0))} | {_fmt_brl(eq.get('valor_total', 0.0))} | "
                            f"{_fmt_brl(eq.get('faturamento_por_dia', 0.0))} |"
                        )
            linhas.append("")

        _render_tabela_piores_md("Top 10 Piores Equipes — Carro", list(of.get("top_piores_carro") or []))
        _render_tabela_piores_md("Top 10 Piores Equipes — Moto", list(of.get("top_piores_moto") or []))

        aud = of.get("auditoria") or {}
        pend = of.get("pendencias_cadastro") or {}
        linhas.append(
            f"- **Pendências de cadastro:** {_fmt_int(pend.get('equipes_sem_cadastro'))} equipe(s) sem TOA | "
            f"{_fmt_int(pend.get('servicos_sem_valor'))} serviço(s) sem valor."
        )
        linhas.append(
            f"- **Auditoria de Campo:** {_fmt_int(aud.get('total_anomalias'))} apontamento(s) em "
            f"{_fmt_int(aud.get('equipes_com_anomalias'))} equipe(s)."
        )
    else:
        linhas.extend(
            [
                "## 1. Indicadores Consolidados (KPIs)",
                "",
                "| Indicador | Valor |",
                "| :--- | ---: |",
                f"| Total de Visitas | {_fmt_int(kpis.get('total_visitas'))} |",
                f"| Vendas (Se Liga - Recadastro) | {_fmt_int(kpis.get('vendas'))} ({_fmt_pct(kpis.get('taxa_conversao_pct'))} conversão) |",
                f"| Ausente | {_fmt_int(kpis.get('ausente'))} |",
                f"| Recusa | {_fmt_int(kpis.get('recusa'))} |",
                f"| Fraude | {_fmt_int(kpis.get('fraude'))} |",
                f"| Outros | {_fmt_int(kpis.get('outros'))} |",
                f"| Agentes na Meta (Meta individual: {_fmt_int(dados.get('meta_por_agente', 50))}) | {kpis.get('agentes_bateram_meta', 0)} de {kpis.get('agentes_cadastrados', 0)} ({_fmt_pct(kpis.get('pct_meta_geral'))} geral) |",
                f"| Cobertura GPS | {_fmt_pct(kpis.get('cobertura_gps_pct'))} |",
                "",
            ]
        )

        regionais = dados.get("regionais") or []
        if regionais:
            linhas.extend(
                [
                    "## 2. Desempenho por Regional",
                    "",
                    "| Regional | Agentes (Meta) | Visitas | Vendas | Conversão | Ausente | Recusa | Meta % |",
                    "| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for reg in regionais:
                linhas.append(
                    f"| {reg['regional']} | {reg['agentes_bateram_meta']}/{reg['agentes_ativos']} | "
                    f"{_fmt_int(reg['total'])} | {_fmt_int(reg['vendas'])} | "
                    f"{_fmt_pct(reg['taxa_conversao_pct'])} | {_fmt_int(reg['ausente'])} | "
                    f"{_fmt_int(reg['recusa'])} | {_fmt_pct(reg['pct_meta'])} |"
                )
            linhas.append("")

        comp = dados.get("comparativo")
        linhas.extend(["## 3. Comparativo entre Datas", ""])
        if comp:
            var = comp.get("variacao_geral") or {}
            pb = comp.get("periodo_base") or {}
            pc = comp.get("periodo_comparado") or {}
            rot_comp = pc.get("rotulo") or pc.get("label") or ""
            rot_base = pb.get("rotulo") or pb.get("label") or ""
            linhas.extend(
                [
                    f"Comparação de **{rot_comp}** frente a **{rot_base}**:",
                    f"- **Variação de Visitas:** {_fmt_delta_int(var.get('delta_visitas'))} ({_fmt_pct(var.get('variacao_visitas_pct'))})",
                    f"- **Variação de Vendas:** {_fmt_delta_int(var.get('delta_vendas'))} ({_fmt_pct(var.get('variacao_vendas_pct'))})",
                    f"- **Variação na Taxa de Conversão:** {_fmt_delta_pp(var.get('delta_conversao_pp'))}",
                    "",
                ]
            )
        else:
            linhas.append("Apenas 1 data disponível — comparativo não aplicável.\n")

        of = dados.get("ofensores") or {}
        aud = of.get("auditoria") or {}
        linhas.extend(["## 4. Principais Ofensores & Auditoria", ""])
        crit_ag = of.get("agentes_criticos_meta") or []
        if crit_ag:
            linhas.append("**Agentes Abaixo da Meta (Maior Distância):**")
            for a in crit_ag:
                nome_ag = a.get("agente_oficial") or a.get("agente") or "Sem nome"
                linhas.append(
                    f"- {nome_ag} ({a['equipe']}): {_fmt_int(a['total_visitas'])}/{_fmt_int(a['meta'])} "
                    f"({_fmt_pct(a['percentual_atingido'])}) — faltam {_fmt_int(a['saldo_faltante'])}"
                )
            linhas.append("")
        linhas.append(
            f"- **Agentes fora da lista oficial:** {_fmt_int(of.get('agentes_fora_lista'))}"
        )
        linhas.append(
            f"- **Auditoria de Campo:** {_fmt_int(aud.get('total_anomalias'))} apontamento(s) em "
            f"{_fmt_int(aud.get('agentes_com_anomalias'))} agente(s)."
        )

        avisos = dados.get("avisos_capacidades") or []
        if avisos:
            linhas.extend(["", "## 5. Notas da Base do Contrato", ""])
            for av in avisos:
                linhas.append(f"- {av}")

    return "\n".join(linhas).strip() + "\n"


# -----------------------------------------------------------------------------
# 4. Renderização em PDF Executivo A4 (fpdf2)
# -----------------------------------------------------------------------------
class _PDFExecutivoA4(FPDF):
    def __init__(self, rodape: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self._rodape = rodape
        self.set_margins(12.0, 12.0, 12.0)
        self.set_auto_page_break(auto=True, margin=14.0)

    def footer(self) -> None:
        self.set_y(-10.0)
        self.set_font("Helvetica", "", 7.5)
        self.set_text_color(*_COR_MUTED)
        self.cell(
            0,
            5.0,
            _texto_pdf(f"{self._rodape}  |  Pag. {self.page_no()}/{{nb}}"),
            align="C",
        )


def _desenhar_card_kpi_exec(
    pdf: FPDF,
    x: float,
    y: float,
    w: float,
    h: float,
    titulo: str,
    valor: str,
    subtitulo: str,
    cor_borda: tuple[int, int, int],
) -> None:
    pdf.set_fill_color(*_COR_CARD)
    pdf.set_draw_color(*_COR_BORDA)
    pdf.rect(x, y, w, h, style="DF")
    pdf.set_fill_color(*cor_borda)
    pdf.rect(x, y, 2.0, h, style="F")

    pdf.set_xy(x + 3.5, y + 2.0)
    pdf.set_font("Helvetica", "B", 6.8)
    pdf.set_text_color(*_COR_MUTED)
    pdf.cell(w - 5.0, 3.8, _texto_pdf(titulo.upper(), 28))

    pdf.set_xy(x + 3.5, y + 6.4)
    pdf.set_font("Helvetica", "B", 11.0)
    pdf.set_text_color(*_COR_TEXTO)
    pdf.cell(w - 5.0, 5.2, _texto_pdf(valor, 22))

    pdf.set_xy(x + 3.5, y + 12.0)
    pdf.set_font("Helvetica", "", 6.5)
    pdf.set_text_color(*_COR_MUTED)
    pdf.cell(w - 5.0, 3.5, _texto_pdf(subtitulo, 32))


def _desenhar_titulo_secao(pdf: FPDF, titulo: str, cor: tuple[int, int, int]) -> None:
    if pdf.get_y() > 265:
        pdf.add_page()
    pdf.ln(3.0)
    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(*cor)
    pdf.cell(0, 6.0, _texto_pdf(titulo), new_x="LMARGIN", new_y="NEXT")
    y_linha = pdf.get_y()
    pdf.set_draw_color(*_COR_BORDA)
    pdf.line(12.0, y_linha, 198.0, y_linha)
    pdf.ln(2.0)


def gerar_resumo_executivo_pdf(dados: dict[str, Any]) -> bytes:
    """Gera o Resumo Executivo de Fechamento em PDF A4 Retrato (LGPD-safe)."""
    contrato_id = dados.get("contrato_id", CONTRATO_CORTE)
    eh_cadastro = contrato_id == CONTRATO_CADASTRO
    eh_fat = eh_cadastro or dados.get("tipo_meta") == "faturamento"
    cor_tema = (
        _COR_CADASTRO
        if eh_cadastro
        else (_COR_CORTE if contrato_id == CONTRATO_CORTE else _COR_FTE)
    )
    agora = str(dados.get("gerado_em") or datetime.now().strftime("%d/%m/%Y %H:%M"))

    pdf = _PDFExecutivoA4(f"Bot Gestao Sergipe - {dados.get('contrato_nome', '')} - {agora}")
    pdf.alias_nb_pages()
    pdf.add_page()

    # Cabeçalho Executivo
    pdf.set_fill_color(*cor_tema)
    pdf.rect(12.0, 12.0, 186.0, 22.0, style="F")
    pdf.set_xy(16.0, 14.5)
    pdf.set_font("Helvetica", "B", 13.0)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.cell(178.0, 6.5, _texto_pdf(dados.get("titulo", "Resumo Executivo de Fechamento"), 76), new_x="LMARGIN", new_y="NEXT")

    pdf.set_x(16.0)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.cell(
        178.0,
        5.0,
        _texto_pdf(
            f"Contrato: {dados.get('contrato_nome')}  |  Periodo: {dados.get('periodo_label')}  |  Gerado em: {agora}",
            110,
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_y(37.0)

    if not dados.get("encontrado"):
        pdf.set_font("Helvetica", "", 10.0)
        pdf.set_text_color(*_COR_TEXTO)
        pdf.multi_cell(186.0, 6.0, _texto_pdf(dados.get("erro", "Base sem registros.")))
        return bytes(pdf.output())

    kpis = dados.get("kpis") or {}

    # Grade de 6 KPIs (2 linhas x 3 colunas = 186mm)
    y_base = pdf.get_y()
    w_card = 60.0
    gap = 3.0
    h_card = 17.0

    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        proj = dados.get("projecao") or {}
        dias_op = int(proj.get("dias_trabalhados_ciclo", kpis.get("dias_operacao_ciclo", 0)))
        fat_dia = float(proj.get("faturamento_por_dia", kpis.get("faturamento_por_dia", 0.0)))
        media_dias_eq = float(proj.get("media_dias_trabalhados_equipes", kpis.get("media_dias_trabalhados", 0.0)))
        cards = [
            ("Total de OS", _fmt_int(kpis.get("total_os")), f"{_fmt_int(kpis.get('improdutivas'))} improdutivas", _COR_ACENTO),
            ("OS Concluidas", _fmt_int(kpis.get("concluidas")), f"Execucao: {_fmt_pct(kpis.get('taxa_execucao_pct'))}", _COR_VERDE),
            ("SLA no Prazo", _fmt_pct(kpis.get("sla_pct")), f"{_fmt_int(kpis.get('sla_avaliados'))} OS avaliadas", _COR_AMBAR),
            ("Faturamento Total", _fmt_brl(kpis.get("faturamento_total")), f"R$/dia: {_fmt_brl(fat_dia)}", _COR_ROXO),
            ("Equipes na Meta", f"{kpis.get('equipes_bateram_meta', 0)} / {kpis.get('total_equipes', 0)}", f"Geral: {_fmt_pct(kpis.get('pct_meta_geral'))}", _COR_VERDE),
            (
                "Dias Trabalhados",
                f"{dias_op} / {int(proj.get('dias_uteis_referencia', 0))} d"
                if (proj.get("ciclo_em_andamento") and int(proj.get("dias_uteis_referencia", 0)) > 0)
                else f"{dias_op} dia(s)",
                f"Media eq.: {f'{media_dias_eq:.1f}'.replace('.', ',')}d | Dur.: {kpis.get('duracao_media_min') or 'N/D'}m",
                _COR_ACENTO,
            ),
        ]
    else:
        cards = [
            ("Total de Visitas", _fmt_int(kpis.get("total_visitas")), f"GPS: {_fmt_pct(kpis.get('cobertura_gps_pct'))}", _COR_ACENTO),
            ("Vendas (Se Liga)", _fmt_int(kpis.get("vendas")), f"Conversao: {_fmt_pct(kpis.get('taxa_conversao_pct'))}", _COR_VERDE),
            ("Ausente / Recusa", f"{_fmt_int(kpis.get('ausente'))} / {_fmt_int(kpis.get('recusa'))}", f"Fraude: {_fmt_int(kpis.get('fraude'))}", _COR_AMBAR),
            ("Agentes na Meta", f"{kpis.get('agentes_bateram_meta', 0)} / {kpis.get('agentes_cadastrados', 0)}", f"Geral: {_fmt_pct(kpis.get('pct_meta_geral'))}", _COR_VERDE),
            ("Agentes Ativos", _fmt_int(kpis.get("agentes_ativos")), f"Meta indiv.: {_fmt_int(dados.get('meta_por_agente', 50))}", _COR_ROXO),
            ("Outros", _fmt_int(kpis.get("outros")), "Classificacao oficial", _COR_ACENTO),
        ]

    for idx, (tit, val, sub, cor_c) in enumerate(cards):
        col_i = idx % 3
        row_i = idx // 3
        _desenhar_card_kpi_exec(
            pdf,
            12.0 + col_i * (w_card + gap),
            y_base + row_i * (h_card + gap),
            w_card,
            h_card,
            tit,
            val,
            sub,
            cor_c,
        )
    pdf.set_y(y_base + 2 * (h_card + gap) + 1.0)

    # Faixa de Ritmo Diario e Projecao (Corte / Cadastro)
    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        proj = dados.get("projecao") or {}
        dias_op = int(proj.get("dias_trabalhados_ciclo", kpis.get("dias_operacao_ciclo", 0)))
        dias_ref = int(proj.get("dias_uteis_referencia", 0))
        em_andamento = bool(proj.get("ciclo_em_andamento", False))
        fat_dia = float(proj.get("faturamento_por_dia", kpis.get("faturamento_por_dia", 0.0)))
        os_dia = float(proj.get("os_concluidas_por_dia", kpis.get("os_concluidas_por_dia", 0.0)))
        y_box = pdf.get_y() + 1.0
        if em_andamento and dias_ref > 0:
            h_box = 18.5
            pdf.set_fill_color(*_COR_CARD)
            pdf.set_draw_color(*_COR_BORDA)
            pdf.rect(12.0, y_box, 186.0, h_box, style="DF")
            pdf.set_fill_color(*_COR_AMBAR)
            pdf.rect(12.0, y_box, 2.2, h_box, style="F")

            pdf.set_xy(16.0, y_box + 2.0)
            pdf.set_font("Helvetica", "B", 7.8)
            pdf.set_text_color(*_COR_AMBAR)
            pdf.cell(
                180.0,
                4.5,
                _texto_pdf(
                    f"PROJECAO DE FECHAMENTO (CICLO EM ANDAMENTO: {dias_op} de {dias_ref} dias uteis | "
                    f"{_fmt_pct(proj.get('progresso_ciclo_pct'))} | faltam {proj.get('dias_restantes', 0)} dia(s))",
                    120,
                ),
            )

            col_proj = [
                ("Faturamento Projetado", _fmt_brl(proj.get("projecao_faturamento")), f"Ritmo: {_fmt_brl(fat_dia)}/dia", 66.0),
                ("OS Concluidas Projetadas", _fmt_int(proj.get("projecao_os_concluidas")), f"Ritmo: {_fmt_dec(os_dia, 1)} OS/dia", 64.0),
                ("Ticket Medio / OS", _fmt_brl(kpis.get("ticket_medio_os")), f"Base: {dias_ref} dias uteis", 50.0),
            ]
            x_cur = 16.0
            for rot_p, val_p, sub_p, w_p in col_proj:
                pdf.set_xy(x_cur, y_box + 7.2)
                pdf.set_font("Helvetica", "B", 7.8)
                pdf.set_text_color(*_COR_TEXTO)
                pdf.cell(w_p, 4.4, _texto_pdf(f"{rot_p}: {val_p}", 42))
                pdf.set_xy(x_cur, y_box + 11.8)
                pdf.set_font("Helvetica", "", 7.2)
                pdf.set_text_color(*_COR_MUTED)
                pdf.cell(w_p, 4.0, _texto_pdf(sub_p, 40))
                x_cur += w_p
            pdf.set_y(y_box + h_box + 1.5)
        else:
            h_box = 9.0
            pdf.set_fill_color(*_COR_CARD)
            pdf.set_draw_color(*_COR_BORDA)
            pdf.rect(12.0, y_box, 186.0, h_box, style="DF")
            pdf.set_fill_color(*_COR_ACENTO)
            pdf.rect(12.0, y_box, 2.2, h_box, style="F")
            blocos_ritmo = [
                (f"Ciclo Finalizado ({dias_op}d)", 42.0, True),
                (f"Faturamento/dia: {_fmt_brl(fat_dia)}", 52.0, False),
                (f"OS Concl./dia: {_fmt_dec(os_dia, 1)}", 44.0, False),
                (f"Ticket Medio: {_fmt_brl(kpis.get('ticket_medio_os'))}", 42.0, False),
            ]
            x_cur = 16.0
            for txt_r, w_r, negrito_r in blocos_ritmo:
                pdf.set_xy(x_cur, y_box + 2.2)
                pdf.set_font("Helvetica", "B" if negrito_r else "", 7.5)
                pdf.set_text_color(*(_COR_ACENTO if negrito_r else _COR_TEXTO))
                pdf.cell(w_r, 4.6, _texto_pdf(txt_r, 34))
                x_cur += w_r
            pdf.set_y(y_box + h_box + 1.5)

    # Tabela por Regional
    regionais = dados.get("regionais") or []
    if regionais:
        _desenhar_titulo_secao(pdf, "1. Desempenho por Regional", cor_tema)
        pdf.set_fill_color(*cor_tema)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.5)
        if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
            col_w = [44.0, 22.0, 22.0, 22.0, 20.0, 18.0, 22.0, 16.0]
            headers = ["Regional", "Meta Eq.", "Concl.", "Total OS", "Exec.%", "SLA%", "Faturamento", "Meta%"]
        else:
            col_w = [52.0, 24.0, 22.0, 22.0, 20.0, 22.0, 24.0]
            headers = ["Regional", "Meta Ag.", "Visitas", "Vendas", "Conv.%", "Ausente", "Meta%"]

        for w, h in zip(col_w, headers):
            pdf.cell(w, 6.0, _texto_pdf(h), border=0, fill=True, align="L" if h == "Regional" else "R")
        pdf.ln()

        pdf.set_font("Helvetica", "", 7.5)
        for i, reg in enumerate(regionais):
            fill_bg = i % 2 == 1
            pdf.set_fill_color(*(_COR_ZEBRA if fill_bg else _COR_BRANCO))
            pdf.set_text_color(*_COR_TEXTO)
            if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
                vals = [
                    reg["regional"],
                    f"{reg['equipes_bateram_meta']}/{reg['total_equipes']}",
                    _fmt_int(reg["concluidas"]),
                    _fmt_int(reg["total_os"]),
                    _fmt_pct(reg["taxa_execucao_pct"]),
                    _fmt_pct(reg["sla_pct"]),
                    _fmt_brl(reg["faturamento"]),
                    _fmt_pct(reg["pct_meta"]),
                ]
            else:
                vals = [
                    reg["regional"],
                    f"{reg['agentes_bateram_meta']}/{reg['agentes_ativos']}",
                    _fmt_int(reg["total"]),
                    _fmt_int(reg["vendas"]),
                    _fmt_pct(reg["taxa_conversao_pct"]),
                    _fmt_int(reg["ausente"]),
                    _fmt_pct(reg["pct_meta"]),
                ]
            for j, (w, val) in enumerate(zip(col_w, vals)):
                pdf.cell(w, 5.5, _texto_pdf(val, 26), border=0, fill=fill_bg, align="L" if j == 0 else "R")
            pdf.ln()

    # Comparativo entre Ciclos/Datas
    comp = dados.get("comparativo")
    if comp:
        if pdf.get_y() > 245:
            pdf.add_page()
        _desenhar_titulo_secao(
            pdf,
            "2. Comparativo Frente ao Periodo Anterior",
            cor_tema,
        )
        if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
            var = comp.get("variacao_geral") or (comp.get("resumo_geral") or {}).get("variacao") or {}
            pdf.set_font("Helvetica", "I", 7.8)
            pdf.set_text_color(*_COR_MUTED)
            pdf.cell(
                186.0,
                4.5,
                _texto_pdf(f"Ciclo {comp['ciclo_comparado']} frente ao ciclo base {comp['ciclo_base']}"),
                new_x="LMARGIN",
                new_y="NEXT",
            )
            pdf.ln(1.0)

            d_os = float(var.get("delta_os") or 0)
            d_fat = float(var.get("delta_valor_total") or 0)
            d_imp = float(var.get("delta_taxa_improdutividade_pp") or 0)
            d_sla = float(var.get("delta_taxa_sla_pp") or 0)
            comp_cards = [
                (
                    "OS Concluidas",
                    _fmt_delta_int(var.get("delta_os")),
                    f"Variacao: {_fmt_pct(var.get('variacao_os_pct'))}",
                    _COR_VERDE if d_os >= 0 else _COR_VERMELHO,
                ),
                (
                    "Faturamento",
                    _fmt_delta_brl(var.get("delta_valor_total")),
                    f"Variacao: {_fmt_pct(var.get('variacao_valor_pct'))}",
                    _COR_VERDE if d_fat >= 0 else _COR_VERMELHO,
                ),
                (
                    "Improdutividade",
                    _fmt_delta_pp(var.get("delta_taxa_improdutividade_pp")),
                    "Menor e melhor" if d_imp > 0 else "Reducao positiva",
                    _COR_VERDE if d_imp <= 0 else _COR_VERMELHO,
                ),
                (
                    "SLA no Prazo",
                    _fmt_delta_pp(var.get("delta_taxa_sla_pp")),
                    "Melhora no prazo" if d_sla >= 0 else "Atencao ao prazo",
                    _COR_VERDE if d_sla >= 0 else _COR_VERMELHO,
                ),
            ]
            y_comp = pdf.get_y()
            w_cc = 44.25
            gap_cc = 3.0
            h_cc = 15.5
            for idx_c, (tit_c, val_c, sub_c, cor_cc) in enumerate(comp_cards):
                x_cc = 12.0 + idx_c * (w_cc + gap_cc)
                pdf.set_fill_color(*_COR_CARD)
                pdf.set_draw_color(*_COR_BORDA)
                pdf.rect(x_cc, y_comp, w_cc, h_cc, style="DF")
                pdf.set_fill_color(*cor_cc)
                pdf.rect(x_cc, y_comp, 1.8, h_cc, style="F")

                pdf.set_xy(x_cc + 3.0, y_comp + 1.6)
                pdf.set_font("Helvetica", "B", 6.5)
                pdf.set_text_color(*_COR_MUTED)
                pdf.cell(w_cc - 4.0, 3.4, _texto_pdf(tit_c.upper(), 22))

                pdf.set_xy(x_cc + 3.0, y_comp + 5.5)
                pdf.set_font("Helvetica", "B", 9.2)
                pdf.set_text_color(*cor_cc)
                pdf.cell(w_cc - 4.0, 4.6, _texto_pdf(val_c, 18))

                pdf.set_xy(x_cc + 3.0, y_comp + 10.6)
                pdf.set_font("Helvetica", "", 6.4)
                pdf.set_text_color(*_COR_MUTED)
                pdf.cell(w_cc - 4.0, 3.4, _texto_pdf(sub_c, 24))
            pdf.set_y(y_comp + h_cc + 1.5)
        else:
            pdf.set_font("Helvetica", "", 8.2)
            pdf.set_text_color(*_COR_TEXTO)
            var = comp.get("variacao_geral") or {}
            pb = comp.get("periodo_base") or {}
            pc = comp.get("periodo_comparado") or {}
            rot_comp = pc.get("rotulo") or pc.get("label") or ""
            rot_base = pb.get("rotulo") or pb.get("label") or ""
            texto_comp = (
                f"{rot_comp} vs {rot_base}: "
                f"Visitas {_fmt_delta_int(var.get('delta_visitas'))} ({_fmt_pct(var.get('variacao_visitas_pct'))}) | "
                f"Vendas {_fmt_delta_int(var.get('delta_vendas'))} ({_fmt_pct(var.get('variacao_vendas_pct'))}) | "
                f"Conversao {_fmt_delta_pp(var.get('delta_conversao_pp'))}"
            )
            pdf.multi_cell(186.0, 4.8, _texto_pdf(texto_comp))

    # Principais Ofensores
    of = dados.get("ofensores") or {}
    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        motivos_top = list((of.get("top_motivos_nao_execucao") or [])[:5])
        quedas_top = list((of.get("quedas_producao") or [])[:5])
        if motivos_top or quedas_top:
            if pdf.get_y() > 235:
                pdf.add_page()
            _desenhar_titulo_secao(pdf, "3. Principais Ofensores", cor_tema)

            y_tab_of = pdf.get_y()
            y_fim_esq = y_tab_of
            y_fim_dir = y_tab_of

            # Mini-tabela esquerda: Top Motivos de Improdutiva (90 mm)
            if motivos_top:
                x_esq = 12.0
                pdf.set_xy(x_esq, y_tab_of)
                pdf.set_font("Helvetica", "B", 7.8)
                pdf.set_text_color(*cor_tema)
                pdf.cell(90.0, 4.8, _texto_pdf("Top Motivos de Improdutiva"))
                y_cur = y_tab_of + 5.0

                pdf.set_xy(x_esq, y_cur)
                pdf.set_fill_color(*cor_tema)
                pdf.set_text_color(*_COR_BRANCO)
                pdf.set_font("Helvetica", "B", 7.0)
                pdf.cell(72.0, 5.2, _texto_pdf("Motivo"), fill=True, align="L")
                pdf.cell(18.0, 5.2, _texto_pdf("Reg."), fill=True, align="R")
                y_cur += 5.2

                pdf.set_font("Helvetica", "", 7.0)
                for idx_m, m in enumerate(motivos_top):
                    fill_bg = idx_m % 2 == 1
                    pdf.set_fill_color(*(_COR_ZEBRA if fill_bg else _COR_BRANCO))
                    pdf.set_text_color(*_COR_TEXTO)
                    qtd_m = m.get("quantidade") if m.get("quantidade") is not None else m.get("valor", 0)
                    pdf.set_xy(x_esq, y_cur)
                    pdf.cell(72.0, 5.0, _texto_pdf(m.get("categoria", ""), 42), fill=fill_bg, align="L")
                    pdf.cell(18.0, 5.0, _texto_pdf(_fmt_int(qtd_m)), fill=fill_bg, align="R")
                    y_cur += 5.0
                y_fim_esq = y_cur

            # Mini-tabela direita: Maiores Quedas vs Ciclo Anterior (90 mm)
            if quedas_top:
                x_dir = 108.0
                pdf.set_xy(x_dir, y_tab_of)
                pdf.set_font("Helvetica", "B", 7.8)
                pdf.set_text_color(*cor_tema)
                pdf.cell(90.0, 4.8, _texto_pdf("Maiores Quedas vs. Ciclo Anterior"))
                y_cur = y_tab_of + 5.0

                pdf.set_xy(x_dir, y_cur)
                pdf.set_fill_color(*cor_tema)
                pdf.set_text_color(*_COR_BRANCO)
                pdf.set_font("Helvetica", "B", 7.0)
                pdf.cell(48.0, 5.2, _texto_pdf("Equipe"), fill=True, align="L")
                pdf.cell(26.0, 5.2, _texto_pdf("Antes -> Atual"), fill=True, align="R")
                pdf.cell(16.0, 5.2, _texto_pdf("Var."), fill=True, align="R")
                y_cur += 5.2

                pdf.set_font("Helvetica", "", 7.0)
                for idx_q, q in enumerate(quedas_top):
                    fill_bg = idx_q % 2 == 1
                    pdf.set_fill_color(*(_COR_ZEBRA if fill_bg else _COR_BRANCO))
                    pdf.set_xy(x_dir, y_cur)
                    pdf.set_text_color(*_COR_TEXTO)
                    pdf.cell(48.0, 5.0, _texto_pdf(q.get("equipe", ""), 26), fill=fill_bg, align="L")
                    pdf.cell(
                        26.0,
                        5.0,
                        _texto_pdf(f"{_fmt_int(q.get('os_base'))} -> {_fmt_int(q.get('os_comparado'))}"),
                        fill=fill_bg,
                        align="R",
                    )
                    pdf.set_text_color(*_COR_VERMELHO)
                    pdf.cell(16.0, 5.0, _texto_pdf(_fmt_delta_int(q.get("delta_os"))), fill=fill_bg, align="R")
                    y_cur += 5.0
                y_fim_dir = y_cur

            pdf.set_y(max(y_fim_esq, y_fim_dir) + 2.0)
    else:
        _desenhar_titulo_secao(pdf, "3. Principais Ofensores, Metas Criticas & Auditoria", cor_tema)
        pdf.set_font("Helvetica", "", 8.0)
        pdf.set_text_color(*_COR_TEXTO)
        linhas_ofensores: list[str] = []
        for a in (of.get("agentes_criticos_meta") or [])[:5]:
            nome_ag = a.get("agente_oficial") or a.get("agente") or "Sem nome"
            linhas_ofensores.append(
                f"Abaixo da Meta: {nome_ag} ({a['equipe']}) - {_fmt_int(a['total_visitas'])}/{_fmt_int(a['meta'])} ({_fmt_pct(a['percentual_atingido'])})"
            )
        for q in (of.get("quedas_equipes") or [])[:4]:
            linhas_ofensores.append(
                f"Queda Equipe: {q['equipe']} ({_fmt_int(q.get('visitas_base'))} -> {_fmt_int(q.get('visitas_comparado'))}, {_fmt_delta_int(q.get('delta_visitas'))})"
            )
        aud = of.get("auditoria") or {}
        linhas_ofensores.append(
            f"Auditoria & Lista: {_fmt_int(aud.get('total_anomalias'))} anomalias em {_fmt_int(aud.get('agentes_com_anomalias'))} agente(s) | "
            f"{_fmt_int(of.get('agentes_fora_lista'))} agente(s) fora da lista"
        )
        for linha_of in linhas_ofensores:
            pdf.cell(186.0, 4.8, _texto_pdf(f"- {linha_of}", 115), new_x="LMARGIN", new_y="NEXT")

    # Top 10 Piores Equipes — Dividido em Carro e Moto (Corte / Cadastro)
    if contrato_id in {CONTRATO_CORTE, CONTRATO_CADASTRO}:
        proj = dados.get("projecao") or {}
        em_andamento = bool(proj.get("ciclo_em_andamento", False))

        def _desenhar_tabela_piores_pdf(titulo_sec: str, lista_eq: list[dict[str, Any]]) -> None:
            if not lista_eq:
                return
            if pdf.get_y() > 240:
                pdf.add_page()
            _desenhar_titulo_secao(pdf, titulo_sec, cor_tema)
            pdf.set_fill_color(*cor_tema)
            pdf.set_text_color(*_COR_BRANCO)
            pdf.set_font("Helvetica", "B", 7.2)

            if em_andamento:
                col_w = [8.0, 50.0, 22.0, 20.0, 14.0, 12.0, 24.0, 36.0]
                headers = [
                    "#",
                    "Equipe",
                    "Faturamento" if eh_fat else "OS",
                    "Meta",
                    "%Meta",
                    "Dias",
                    "R$/dia",
                    "Projecao",
                ]
            elif eh_fat:
                col_w = [8.0, 64.0, 28.0, 26.0, 18.0, 16.0, 26.0]
                headers = ["#", "Equipe", "Faturamento", "Meta", "%Meta", "Dias", "R$/dia"]
            else:
                col_w = [8.0, 54.0, 18.0, 18.0, 16.0, 14.0, 30.0, 28.0]
                headers = ["#", "Equipe", "OS", "Meta", "%Meta", "Dias", "Faturamento", "R$/dia"]

            for w, h in zip(col_w, headers):
                pdf.cell(w, 5.8, _texto_pdf(h), border=0, fill=True, align="L" if h in {"#", "Equipe"} else "R")
            pdf.ln()

            pdf.set_font("Helvetica", "", 7.2)
            for idx_p, eq in enumerate(lista_eq, start=1):
                if pdf.get_y() > 276:
                    pdf.add_page()
                fill_bg = idx_p % 2 == 0
                pdf.set_fill_color(*(_COR_ZEBRA if fill_bg else _COR_BRANCO))
                pdf.set_text_color(*_COR_TEXTO)
                real_txt = _fmt_brl(eq.get("valor_total", 0.0)) if eh_fat else _fmt_int(eq.get("os_realizadas", 0))
                meta_txt = _fmt_brl(eq.get("meta", 0.0)) if eh_fat else _fmt_int(eq.get("meta", 0))
                if em_andamento:
                    proj_txt = (
                        f"{_fmt_brl(eq.get('projecao_faturamento', 0.0))} ({_fmt_pct(eq.get('pct_projecao'))})"
                        if eh_fat
                        else f"{_fmt_int(eq.get('projecao_os', 0))} OS ({_fmt_pct(eq.get('pct_projecao'))})"
                    )
                    vals = [
                        str(idx_p),
                        eq.get("equipe", ""),
                        real_txt,
                        meta_txt,
                        _fmt_pct(eq.get("percentual_atingido")),
                        _fmt_int(eq.get("dias_trabalhados", 0)),
                        _fmt_brl(eq.get("faturamento_por_dia", 0.0)),
                        proj_txt,
                    ]
                elif eh_fat:
                    vals = [
                        str(idx_p),
                        eq.get("equipe", ""),
                        real_txt,
                        meta_txt,
                        _fmt_pct(eq.get("percentual_atingido")),
                        _fmt_int(eq.get("dias_trabalhados", 0)),
                        _fmt_brl(eq.get("faturamento_por_dia", 0.0)),
                    ]
                else:
                    vals = [
                        str(idx_p),
                        eq.get("equipe", ""),
                        real_txt,
                        meta_txt,
                        _fmt_pct(eq.get("percentual_atingido")),
                        _fmt_int(eq.get("dias_trabalhados", 0)),
                        _fmt_brl(eq.get("valor_total", 0.0)),
                        _fmt_brl(eq.get("faturamento_por_dia", 0.0)),
                    ]
                for j, (w, val) in enumerate(zip(col_w, vals)):
                    max_c = 28 if j == 1 else 24
                    pdf.cell(
                        w,
                        5.2,
                        _texto_pdf(val, max_c),
                        border=0,
                        fill=fill_bg,
                        align="L" if j in {0, 1} else "R",
                    )
                pdf.ln()

        _desenhar_tabela_piores_pdf(
            "4. Top 10 Piores Equipes - Carro",
            list(of.get("top_piores_carro") or []),
        )
        _desenhar_tabela_piores_pdf(
            "5. Top 10 Piores Equipes - Moto",
            list(of.get("top_piores_moto") or []),
        )

    avisos = dados.get("avisos_capacidades") or []
    if avisos:
        pdf.ln(2.0)
        pdf.set_font("Helvetica", "I", 7.5)
        pdf.set_text_color(*_COR_MUTED)
        for av in avisos:
            pdf.multi_cell(186.0, 4.2, _texto_pdf(av.replace("**", "")))

    return bytes(pdf.output())
