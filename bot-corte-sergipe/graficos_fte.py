"""Geração determinística de gráficos interativos (Altair / Vega-Lite) para FTE & Recadastro.

Princípios:
- Todos os dados plotados vêm exclusivamente de consultas determinísticas em `banco_fte.py`
  sobre `vw_visitas_fte_enriquecida` e `agentes_fte` (100% LGPD-safe).
- Reaproveita o motor de gráficos dinâmicos e a paleta de faixas de `graficos.py`,
  aplicando a paleta oficial do HTML FTE para as 5 categorias:
  VENDAS (#22c55e), AUSENTE (#f97316), RECUSA (#ef4444), FRAUDE (#a855f7) e OUTROS (#3b82f6).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd

from banco import LIMITE_LINHAS_SQL_MAXIMO
from banco_fte import (
    CLASSIFICACOES_FTE,
    avaliar_metas_fte,
    comparar_periodos_fte,
    consultar_detalhamento_campo_fte,
    consultar_producao_categorias_fte,
    consultar_ranking_fte,
    consultar_ritmo_fte,
    consultar_sql_analitico_fte,
    normalizar_nome_fte,
)
from config import META_AGENTE_FTE_PADRAO
from contratos import CONTRATO_FTE
from dados import normalizar_chave_texto
from graficos import (
    CORES_FAIXAS_META,
    FORMATOS_VALOR_GRAFICO,
    ORDEM_FAIXAS_META,
    TIPOS_GRAFICO_DINAMICO,
    EspecificacaoGrafico,
    _ALIASES_TIPO_DINAMICO,
    _altura_barras_horizontais,
    _calcular_dominio_numerico,
    _classificar_faixa_atingimento,
    _construir_grafico_dinamico,
    _formatar_numero,
    _resolver_coluna_resultado,
)

CORES_CLASSIFICACAO_FTE: dict[str, str] = {
    "VENDAS": "#22c55e",
    "AUSENTE": "#f97316",
    "RECUSA": "#ef4444",
    "FRAUDE": "#a855f7",
    "OUTROS": "#3b82f6",
}

TIPOS_GRAFICO_FTE_VALIDOS: tuple[str, ...] = (
    "metas_agentes",
    "categorias_conversao",
    "evolucao_diaria",
    "ritmo_horario",
    "ranking_equipes",
    "ranking_regionais",
    "recorte_dimensao",
    "comparativo_periodos",
)

ROTULOS_DIMENSAO_FTE: dict[str, str] = {
    "tipo_apontamento": "Tipo de Apontamento",
    "fase": "Fase da Visita",
    "sit_imovel": "Situação do Imóvel",
    "matricula": "Matrícula",
    "possui_hidrometro": "Possui Hidrômetro",
    "sp_alvo_supressao": "Alvo de Supressão",
    "municipio": "Município",
    "bairro": "Bairro",
    "categoria_principal": "Categoria Principal",
    "fraude_constatada": "Fraude Constatada",
    "regional": "Regional",
    "equipe": "Equipe",
    "dia_semana": "Dia da Semana",
    "nome_arquivo": "Arquivo de Carga",
}


def _descricao_filtros_fte(
    *,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
) -> str:
    partes: list[str] = []
    if data_inicio and data_fim:
        partes.append(data_inicio if data_inicio == data_fim else f"{data_inicio} a {data_fim}")
    elif data_inicio:
        partes.append(f"a partir de {data_inicio}")
    elif data_fim:
        partes.append(f"até {data_fim}")
    if regional:
        partes.append(f"Regional: {regional}")
    if equipe:
        partes.append(f"Equipe: {equipe}")
    return " | ".join(partes) if partes else "Base completa"


def gerar_especificacao_grafico_fte(
    tipo: str,
    config_fte: dict[str, Any] | None = None,
    *,
    caminho_banco: Path | str,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    regional: str | None = None,
    equipe: str | None = None,
    top_n: int | None = None,
    dimensao: str | None = None,
    nivel: str | None = None,
    metrica: str | None = None,
    filtro_meta: str = "todos",
    agrupar_por: str = "agente",
    data_inicio_base: str | None = None,
    data_fim_base: str | None = None,
    data_inicio_comparado: str | None = None,
    data_fim_comparado: str | None = None,
) -> tuple[dict[str, Any], EspecificacaoGrafico | None]:
    """Gera payload estruturado e EspecificacaoGrafico determinística para o contrato FTE."""
    tipo_norm = normalizar_chave_texto(tipo).replace(" ", "_")
    if tipo_norm not in TIPOS_GRAFICO_FTE_VALIDOS:
        return (
            {
                "gerado": False,
                "erro": (
                    f"Tipo de gráfico FTE '{tipo}' inválido. "
                    f"Tipos suportados: {', '.join(TIPOS_GRAFICO_FTE_VALIDOS)}."
                ),
            },
            None,
        )

    cfg = config_fte or {}
    meta_agente = int(cfg.get("meta_por_agente", META_AGENTE_FTE_PADRAO))
    contexto_filtro = _descricao_filtros_fte(
        data_inicio=data_inicio,
        data_fim=data_fim,
        regional=regional,
        equipe=equipe,
    )

    if tipo_norm == "metas_agentes":
        agrup = normalizar_nome_fte(agrupar_por or "agente").lower()
        if agrup not in {"agente", "equipe", "regional"}:
            agrup = "agente"

        res = avaliar_metas_fte(
            caminho_banco,
            meta_por_agente=meta_agente,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
            incluir_zerados=True,
            agrupar_por=agrup,
        )
        if not res.get("encontrado"):
            return {"gerado": False, **res}, None

        if agrup == "equipe":
            lista_eq = list(res.get("por_equipe") or [])
            if not lista_eq:
                return {"gerado": False, "erro": "Nenhuma equipe encontrada para os filtros."}, None
            dados = [
                {
                    "item": item["equipe"],
                    "regional": item["regional"],
                    "total_visitas": int(item["total_visitas"]),
                    "vendas": int(item["vendas"]),
                    "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                    "meta": int(item["meta_equipe"]),
                    "percentual_atingido": float(item["percentual_atingido"]),
                    "saldo_faltante": int(item["saldo_faltante"]),
                    "excedente": int(item["excedente"]),
                    "status_meta": "Bateu a meta" if item["bateu_meta"] else "Abaixo da meta",
                    "rotulo": f"{_formatar_numero(item['total_visitas'])} / {_formatar_numero(item['meta_equipe'])} ({item['percentual_atingido']:.0f}%)",
                }
                for item in lista_eq[: max(1, int(top_n or len(lista_eq)))]
            ]
            spec = EspecificacaoGrafico(
                tipo="metas_agentes",
                titulo=f"Desempenho por Equipe vs. Meta Proporcional ({contexto_filtro})",
                subtitulo=(
                    f"Meta base: {meta_agente} visitas/agente | "
                    f"Total: {_formatar_numero(res['total_visitas_periodo'])} visitas | "
                    f"Vendas: {_formatar_numero(res['total_vendas_periodo'])} ({res['taxa_conversao_periodo_pct']:.2f}%)"
                ),
                dados=dados,
                metadados={
                    "contrato": CONTRATO_FTE,
                    "modo_visual": "barras_horizontais",
                    "agrupar_por": "equipe",
                    "meta_por_agente": meta_agente,
                    "campo_categoria": "item",
                },
            )
            return {
                "gerado": True,
                "tipo": tipo_norm,
                "modo_visual": "barras_horizontais",
                "agrupar_por": "equipe",
                "total_itens": len(dados),
                "meta_por_agente": meta_agente,
                "total_visitas": res["total_visitas_periodo"],
                "total_vendas": res["total_vendas_periodo"],
                "taxa_conversao_pct": res["taxa_conversao_periodo_pct"],
            }, spec

        if agrup == "regional":
            lista_reg = list(res.get("por_regional") or [])
            dados = [
                {
                    "item": item["regional"],
                    "regional": item["regional"],
                    "total_visitas": int(item["total_visitas"]),
                    "vendas": int(item["vendas"]),
                    "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                    "meta": int(item["meta_regional"]),
                    "percentual_atingido": float(item["percentual_atingido"]),
                    "saldo_faltante": int(item["saldo_faltante"]),
                    "excedente": int(item["excedente"]),
                    "status_meta": "Bateu a meta" if item["bateu_meta"] else "Abaixo da meta",
                    "rotulo": f"{_formatar_numero(item['total_visitas'])} / {_formatar_numero(item['meta_regional'])} ({item['percentual_atingido']:.0f}%)",
                }
                for item in lista_reg
            ]
            spec = EspecificacaoGrafico(
                tipo="metas_agentes",
                titulo=f"Desempenho por Regional vs. Meta ({contexto_filtro})",
                subtitulo=(
                    f"Meta base: {meta_agente} visitas/agente | "
                    f"Total: {_formatar_numero(res['total_visitas_periodo'])} visitas"
                ),
                dados=dados,
                metadados={
                    "contrato": CONTRATO_FTE,
                    "modo_visual": "barras_horizontais",
                    "agrupar_por": "regional",
                    "meta_por_agente": meta_agente,
                    "campo_categoria": "item",
                },
            )
            return {
                "gerado": True,
                "tipo": tipo_norm,
                "modo_visual": "barras_horizontais",
                "agrupar_por": "regional",
                "total_itens": len(dados),
                "meta_por_agente": meta_agente,
            }, spec

        # Agrupamento por agente
        filtro_norm = normalizar_chave_texto(filtro_meta)
        todos_ag = list(res.get("todos_agentes") or [])
        if filtro_norm == "bateram":
            lista_ag = list(res.get("bateram_meta") or [])
            sufixo = "Agentes que bateram a meta"
        elif filtro_norm in {"nao_bateram", "abaixo"}:
            lista_ag = list(res.get("nao_bateram_meta") or [])
            sufixo = "Agentes abaixo da meta"
        else:
            lista_ag = todos_ag
            sufixo = "Todos os agentes"

        if not lista_ag:
            return {
                "gerado": False,
                "erro": f"Nenhum agente encontrado para o filtro '{filtro_meta}'.",
            }, None

        # Modo Panorama Completo quando há mais de 15 agentes e filtro = todos
        if filtro_norm in {"", "todos"} and len(lista_ag) > 15 and top_n is None:
            qtd_bateram = int(res["total_bateram_meta"])
            qtd_abaixo = int(res["total_nao_bateram_meta"])
            total_ag = len(lista_ag)

            dados_prop = [
                {
                    "status_meta": "Bateu a meta",
                    "agentes": qtd_bateram,
                    "percentual": round((qtd_bateram / total_ag) * 100, 1) if total_ag else 0.0,
                },
                {
                    "status_meta": "Abaixo da meta",
                    "agentes": qtd_abaixo,
                    "percentual": round((qtd_abaixo / total_ag) * 100, 1) if total_ag else 0.0,
                },
            ]

            contagem_faixas = {f: 0 for f in ORDEM_FAIXAS_META}
            dados_ag: list[dict[str, Any]] = []
            for idx, item in enumerate(lista_ag, start=1):
                faixa = _classificar_faixa_atingimento(
                    float(item["percentual_atingido"]),
                    int(item["total_visitas"]),
                )
                contagem_faixas[faixa] += 1
                dados_ag.append(
                    {
                        "posicao": idx,
                        "agente_oficial": item["agente_oficial"],
                        "regional": item["regional"],
                        "equipe": item["equipe"],
                        "total_visitas": int(item["total_visitas"]),
                        "vendas": int(item["vendas"]),
                        "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                        "meta": int(item["meta"]),
                        "percentual_atingido": float(item["percentual_atingido"]),
                        "saldo_faltante": int(item["saldo_faltante"]),
                        "excedente": int(item["excedente"]),
                        "status_meta": "Bateu a meta" if item["bateu_meta"] else "Abaixo da meta",
                        "faixa": faixa,
                        "rotulo": f"{item['total_visitas']} vis. ({item['percentual_atingido']:.0f}%)",
                    }
                )

            dados_faixas = []
            for faixa in ORDEM_FAIXAS_META:
                qtd_f = contagem_faixas[faixa]
                if qtd_f == 0:
                    continue
                pct_f = round((qtd_f / total_ag) * 100, 1) if total_ag else 0.0
                dados_faixas.append(
                    {
                        "faixa": faixa,
                        "agentes": qtd_f,
                        "percentual": pct_f,
                        "rotulo": f"{qtd_f} ({pct_f:.1f}%)",
                    }
                )

            spec = EspecificacaoGrafico(
                tipo="metas_agentes",
                titulo=f"Panorama Completo de Metas FTE — {total_ag} agentes ({contexto_filtro})",
                subtitulo=(
                    f"Meta por agente: {meta_agente} visitas | Bateram: {qtd_bateram} | "
                    f"Abaixo: {qtd_abaixo} | Vendas: {_formatar_numero(res['total_vendas_periodo'])} "
                    f"({res['taxa_conversao_periodo_pct']:.2f}%)"
                ),
                dados=dados_ag,
                metadados={
                    "contrato": CONTRATO_FTE,
                    "modo_visual": "panorama_completo_fte",
                    "agrupar_por": "agente",
                    "total_agentes": total_ag,
                    "bateram": qtd_bateram,
                    "nao_bateram": qtd_abaixo,
                    "meta_por_agente": meta_agente,
                    "dados_proporcao": dados_prop,
                    "dados_faixas": dados_faixas,
                    "contexto_filtro": contexto_filtro,
                },
            )
            return {
                "gerado": True,
                "tipo": tipo_norm,
                "modo_visual": "panorama_completo_fte",
                "total_agentes_representados": total_ag,
                "bateram_meta": qtd_bateram,
                "nao_bateram_meta": qtd_abaixo,
                "meta_por_agente": meta_agente,
                "distribuicao_faixas": dados_faixas,
            }, spec

        limite = max(1, int(top_n or 25))
        recorte = lista_ag[:limite]
        dados_bar = [
            {
                "item": item["agente_oficial"],
                "regional": item["regional"],
                "equipe": item["equipe"],
                "total_visitas": int(item["total_visitas"]),
                "vendas": int(item["vendas"]),
                "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                "meta": int(item["meta"]),
                "percentual_atingido": float(item["percentual_atingido"]),
                "saldo_faltante": int(item["saldo_faltante"]),
                "excedente": int(item["excedente"]),
                "status_meta": "Bateu a meta" if item["bateu_meta"] else "Abaixo da meta",
                "rotulo": f"{_formatar_numero(item['total_visitas'])} ({item['percentual_atingido']:.0f}%)",
            }
            for item in recorte
        ]
        spec = EspecificacaoGrafico(
            tipo="metas_agentes",
            titulo=f"Desempenho vs. Meta FTE — {sufixo} ({contexto_filtro})",
            subtitulo=f"Meta por agente: {meta_agente} visitas | Exibindo {len(recorte)} de {len(lista_ag)} agente(s)",
            dados=dados_bar,
            metadados={
                "contrato": CONTRATO_FTE,
                "modo_visual": "barras_horizontais",
                "agrupar_por": "agente",
                "meta_por_agente": meta_agente,
                "campo_categoria": "item",
            },
        )
        return {
            "gerado": True,
            "tipo": tipo_norm,
            "modo_visual": "barras_horizontais",
            "total_agentes_exibidos": len(recorte),
            "meta_por_agente": meta_agente,
        }, spec

    if tipo_norm == "categorias_conversao":
        res = consultar_producao_categorias_fte(
            caminho_banco,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
        )
        if not res.get("encontrado"):
            return {"gerado": False, **res}, None

        dados = [
            {
                "classificacao": item["classificacao"],
                "quantidade": int(item["quantidade"]),
                "percentual_pct": float(item["percentual_pct"]),
                "rotulo": f"{_formatar_numero(item['quantidade'])} ({item['percentual_pct']:.1f}%)",
            }
            for item in res["categorias"]
        ]
        spec = EspecificacaoGrafico(
            tipo="categorias_conversao",
            titulo=f"Distribuição das 5 Categorias FTE ({contexto_filtro})",
            subtitulo=(
                f"Total: {_formatar_numero(res['total_visitas'])} visitas | "
                f"Vendas (Se Liga - Recadastro): {_formatar_numero(res['total_vendas'])} | "
                f"Taxa de Conversão: {res['taxa_conversao_pct']:.2f}%"
            ),
            dados=dados,
            metadados={
                "contrato": CONTRATO_FTE,
                "total_visitas": res["total_visitas"],
                "total_vendas": res["total_vendas"],
                "taxa_conversao_pct": res["taxa_conversao_pct"],
            },
        )
        return {
            "gerado": True,
            "tipo": tipo_norm,
            "total_visitas": res["total_visitas"],
            "total_vendas": res["total_vendas"],
            "taxa_conversao_pct": res["taxa_conversao_pct"],
            "categorias": dados,
        }, spec

    if tipo_norm == "evolucao_diaria":
        res = consultar_ritmo_fte(
            caminho_banco,
            granularidade="diario",
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
        )
        if not res.get("encontrado") or not res.get("por_dia"):
            return {"gerado": False, "erro": "Sem dados diários para os filtros informados."}, None

        dados = [
            {
                "data_iso": item["data_iso"],
                "dia_semana": item["dia_semana"],
                "total_visitas": int(item["total_visitas"]),
                "vendas": int(item["vendas"]),
                "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                "agentes_ativos": int(item["agentes_ativos"]),
                "rotulo": _formatar_numero(item["total_visitas"]),
            }
            for item in res["por_dia"]
        ]
        spec = EspecificacaoGrafico(
            tipo="evolucao_diaria",
            titulo=f"Evolução Diária de Visitas FTE ({contexto_filtro})",
            subtitulo=(
                f"{res['dias_com_producao']} dia(s) | Média: {res['media_visitas_por_dia']:.1f} visitas/dia | "
                f"Conversão: {res['taxa_conversao_pct']:.2f}%"
            ),
            dados=dados,
            metadados={"contrato": CONTRATO_FTE},
        )
        return {
            "gerado": True,
            "tipo": tipo_norm,
            "total_dias": len(dados),
            "media_visitas_por_dia": res["media_visitas_por_dia"],
        }, spec

    if tipo_norm == "ritmo_horario":
        res = consultar_ritmo_fte(
            caminho_banco,
            granularidade="horario",
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
        )
        if not res.get("encontrado") or not res.get("por_hora"):
            return {"gerado": False, "erro": "Sem registros com horário válido (DATAHORAFIM) para os filtros."}, None

        dados = [
            {
                "hora_cheia": int(item["hora_cheia"]),
                "hora_rotulo": item["hora_rotulo"],
                "total_visitas": int(item["total_visitas"]),
                "vendas": int(item["vendas"]),
                "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                "agentes_ativos": int(item["agentes_ativos"]),
                "rotulo": _formatar_numero(item["total_visitas"]),
            }
            for item in res["por_hora"]
        ]
        pico = res.get("hora_pico")
        sub_pico = f"Pico às {pico['hora_rotulo']} ({_formatar_numero(pico['total_visitas'])} visitas)" if pico else ""
        spec = EspecificacaoGrafico(
            tipo="ritmo_horario",
            titulo=f"Ritmo Horário de Apontamentos FTE ({contexto_filtro})",
            subtitulo=sub_pico,
            dados=dados,
            metadados={"contrato": CONTRATO_FTE},
        )
        return {
            "gerado": True,
            "tipo": tipo_norm,
            "total_horas": len(dados),
            "hora_pico": pico,
        }, spec

    if tipo_norm in {"ranking_equipes", "ranking_regionais"}:
        nivel_eff = "regional" if tipo_norm == "ranking_regionais" else (nivel or "equipe")
        met_eff = metrica or "total_visitas"
        limite = int(top_n or (10 if nivel_eff == "regional" else 15))
        res = consultar_ranking_fte(
            caminho_banco,
            nivel=nivel_eff,
            metrica=met_eff,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regional=regional,
            equipe=equipe,
            top_n=limite,
        )
        if not res.get("encontrado") or not res.get("itens"):
            return {"gerado": False, "erro": "Sem dados de ranking para os filtros informados."}, None

        met_canon = res["metrica"]
        eh_pct = met_canon == "taxa_conversao_pct"
        dados = []
        for item in res["itens"]:
            val = float(item[met_canon])
            rot = f"{val:.2f}%" if eh_pct else _formatar_numero(int(val))
            dados.append(
                {
                    "nome": item["nome"],
                    "valor": round(val, 2) if eh_pct else int(val),
                    "total_visitas": int(item["total_visitas"]),
                    "vendas": int(item["vendas"]),
                    "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                    "participacao_pct": float(item["participacao_pct"]),
                    "regional": item.get("regional", ""),
                    "rotulo": rot,
                }
            )
        rot_nivel = {"regional": "Regionais", "equipe": "Equipes", "agente": "Agentes", "municipio": "Municípios"}
        rot_met = {
            "total_visitas": "Total de Visitas",
            "vendas": "Vendas (Se Liga - Recadastro)",
            "taxa_conversao_pct": "Taxa de Conversão (%)",
            "ausente": "Ausente",
            "recusa": "Recusa",
            "fraude": "Fraude",
            "outros": "Outros",
        }
        spec = EspecificacaoGrafico(
            tipo=tipo_norm,
            titulo=f"Ranking de {rot_nivel.get(res['nivel'], res['nivel'])} — {rot_met.get(met_canon, met_canon)} ({contexto_filtro})",
            subtitulo=f"Total geral no recorte: {_formatar_numero(res['total_visitas_geral'])} visitas",
            dados=dados,
            metadados={
                "contrato": CONTRATO_FTE,
                "nivel": res["nivel"],
                "metrica": met_canon,
                "eh_percentual": eh_pct,
                "titulo_metrica": rot_met.get(met_canon, met_canon),
            },
        )
        return {
            "gerado": True,
            "tipo": tipo_norm,
            "nivel": res["nivel"],
            "metrica": met_canon,
            "total_itens": len(dados),
        }, spec

    if tipo_norm == "recorte_dimensao":
        dim_escolhida = dimensao or "municipio"
        limite = int(top_n or 15)
        try:
            res = consultar_detalhamento_campo_fte(
                caminho_banco,
                dimensao=dim_escolhida,
                data_inicio=data_inicio,
                data_fim=data_fim,
                regional=regional,
                equipe=equipe,
                top_n=limite,
            )
        except ValueError as exc:
            return {"gerado": False, "erro": str(exc)}, None

        if not res.get("encontrado") or not res.get("itens"):
            return {"gerado": False, "erro": "Sem dados para a dimensão solicitada."}, None

        dim_canon = res["dimensao"]
        rot_dim = ROTULOS_DIMENSAO_FTE.get(dim_canon, dim_canon)
        dados = [
            {
                "categoria": item["valor"],
                "quantidade": int(item["quantidade"]),
                "percentual_pct": float(item["percentual_pct"]),
                "vendas": int(item["vendas"]),
                "taxa_conversao_pct": float(item["taxa_conversao_pct"]),
                "rotulo": f"{_formatar_numero(item['quantidade'])} ({item['percentual_pct']:.1f}%)",
            }
            for item in res["itens"]
        ]
        spec = EspecificacaoGrafico(
            tipo="recorte_dimensao",
            titulo=f"Visitas por {rot_dim} ({contexto_filtro})",
            subtitulo=(
                f"Cobertura preenchida: {res['cobertura_pct']:.1f}% | "
                f"Total no recorte: {_formatar_numero(res['total_visitas'])} visitas"
            ),
            dados=dados,
            metadados={
                "contrato": CONTRATO_FTE,
                "dimensao": dim_canon,
                "rotulo_dim": rot_dim,
            },
        )
        return {
            "gerado": True,
            "tipo": tipo_norm,
            "dimensao": dim_canon,
            "total_categorias": len(dados),
        }, spec

    # comparativo_periodos
    res = comparar_periodos_fte(
        caminho_banco,
        data_inicio_base=data_inicio_base,
        data_fim_base=data_fim_base,
        data_inicio_comparado=data_inicio_comparado,
        data_fim_comparado=data_fim_comparado,
        regional=regional,
        top_n=int(top_n or 10),
    )
    if not res.get("encontrado"):
        return {"gerado": False, **res}, None

    met_comp = normalizar_nome_fte(metrica or "visitas").lower()
    usar_vendas = met_comp in {"vendas", "venda"}
    campo_delta = "delta_vendas" if usar_vendas else "delta_visitas"
    campo_base = "vendas_base" if usar_vendas else "visitas_base"
    campo_comp = "vendas_comparado" if usar_vendas else "visitas_comparado"
    rot_m = "Vendas" if usar_vendas else "Visitas"

    altas = list(res.get("maiores_altas_equipes") or [])
    quedas = list(res.get("maiores_quedas_equipes") or [])
    usando_regional = False
    if not altas and not quedas:
        usando_regional = True
        regs = list(res.get("por_regional") or [])
        altas = [r for r in regs if r[campo_delta] >= 0]
        quedas = [r for r in regs if r[campo_delta] < 0]

    itens_comp: list[dict[str, Any]] = []
    for item in altas + quedas:
        delta = int(item[campo_delta])
        nome_item = item["regional"] if usando_regional else item["equipe"]
        pref = "+" if delta > 0 else ""
        itens_comp.append(
            {
                "item": nome_item,
                "regional": item.get("regional", nome_item),
                "valor_base": int(item[campo_base]),
                "valor_comparado": int(item[campo_comp]),
                "delta": delta,
                "direcao": "Alta" if delta >= 0 else "Queda",
                "rotulo": f"{pref}{_formatar_numero(delta)}",
            }
        )

    if not itens_comp:
        return {"gerado": False, "erro": "Sem variações entre os períodos selecionados."}, None

    itens_comp.sort(key=lambda x: (-x["delta"], x["item"]))
    pb = res["periodo_base"]
    pc = res["periodo_comparado"]
    vg = res["variacao_geral"]
    delta_tot = vg["delta_vendas"] if usar_vendas else vg["delta_visitas"]
    sinal = "+" if delta_tot > 0 else ""

    spec = EspecificacaoGrafico(
        tipo="comparativo_periodos",
        titulo=f"Comparativo FTE ({pb['rotulo']} → {pc['rotulo']}) — Maiores Altas e Quedas ({rot_m})",
        subtitulo=(
            f"Variação geral: {sinal}{_formatar_numero(delta_tot)} {rot_m.lower()} | "
            f"Conversão: {pb['taxa_conversao_pct']:.2f}% → {pc['taxa_conversao_pct']:.2f}%"
        ),
        dados=itens_comp,
        metadados={
            "contrato": CONTRATO_FTE,
            "rotulo_base": pb["rotulo"],
            "rotulo_comparado": pc["rotulo"],
            "rotulo_metrica": rot_m,
            "eixo_entidade": "Regional" if usando_regional else "Equipe",
        },
    )
    return {
        "gerado": True,
        "tipo": tipo_norm,
        "periodo_base": pb["rotulo"],
        "periodo_comparado": pc["rotulo"],
        "total_itens": len(itens_comp),
    }, spec


def gerar_grafico_dinamico_sql_fte(
    caminho_banco: Path | str,
    *,
    sql: str,
    tipo_grafico: str,
    titulo: str,
    coluna_x: str,
    coluna_y: str,
    coluna_cor: str | None = None,
    coluna_rotulo: str | None = None,
    titulo_x: str | None = None,
    titulo_y: str | None = None,
    formato_y: str = "numero",
    formato_x: str = "auto",
    ordenar_por_y: bool = False,
    limite_linhas: int = 50,
) -> tuple[dict[str, Any], EspecificacaoGrafico | None]:
    """Executa consulta DuckDB SQL segura no banco FTE e gera gráfico dinâmico Altair."""
    tipo_chave = normalizar_chave_texto(tipo_grafico).replace(" ", "_")
    tipo_canon = _ALIASES_TIPO_DINAMICO.get(tipo_chave)
    if tipo_canon is None:
        return (
            {
                "gerado": False,
                "erro": (
                    f"Tipo de gráfico dinâmico '{tipo_grafico}' inválido. "
                    f"Tipos suportados: {', '.join(TIPOS_GRAFICO_DINAMICO)}."
                ),
            },
            None,
        )

    fmt_y_chave = normalizar_chave_texto(formato_y or "numero").replace(" ", "_")
    if fmt_y_chave not in FORMATOS_VALOR_GRAFICO:
        fmt_y_chave = "numero"

    fmt_x_chave = normalizar_chave_texto(formato_x or "auto").replace(" ", "_")
    if fmt_x_chave not in (*FORMATOS_VALOR_GRAFICO, "auto"):
        fmt_x_chave = "auto"

    limite_efetivo = max(1, min(int(limite_linhas or 50), LIMITE_LINHAS_SQL_MAXIMO))
    res_sql = consultar_sql_analitico_fte(
        caminho_banco,
        sql=sql,
        limite_linhas=limite_efetivo,
    )
    if not res_sql.get("encontrado"):
        return {"gerado": False, **res_sql}, None

    colunas: list[str] = list(res_sql.get("colunas") or [])
    linhas: list[dict[str, Any]] = list(res_sql.get("linhas") or [])
    if not linhas:
        return (
            {
                "gerado": False,
                "encontrado": False,
                "erro": "A consulta SQL não retornou nenhuma linha para gerar o gráfico.",
                "sql_executado": res_sql.get("sql_executado", ""),
                "colunas": colunas,
            },
            None,
        )

    col_x = _resolver_coluna_resultado(coluna_x, colunas)
    col_y = _resolver_coluna_resultado(coluna_y, colunas)
    if col_x is None or col_y is None:
        faltando = []
        if col_x is None:
            faltando.append(f"coluna_x='{coluna_x}'")
        if col_y is None:
            faltando.append(f"coluna_y='{coluna_y}'")
        return (
            {
                "gerado": False,
                "encontrado": False,
                "erro": (
                    f"Coluna(s) não encontrada(s) no resultado SQL: {', '.join(faltando)}. "
                    f"Colunas disponíveis: {', '.join(colunas)}."
                ),
                "sql_executado": res_sql.get("sql_executado", ""),
                "colunas": colunas,
            },
            None,
        )

    col_cor = _resolver_coluna_resultado(coluna_cor, colunas) if coluna_cor else None
    if coluna_cor and col_cor is None:
        return (
            {
                "gerado": False,
                "encontrado": False,
                "erro": f"coluna_cor='{coluna_cor}' não encontrada. Disponíveis: {', '.join(colunas)}.",
                "sql_executado": res_sql.get("sql_executado", ""),
                "colunas": colunas,
            },
            None,
        )

    col_rotulo = _resolver_coluna_resultado(coluna_rotulo, colunas) if coluna_rotulo else None
    if coluna_rotulo and col_rotulo is None:
        return (
            {
                "gerado": False,
                "encontrado": False,
                "erro": f"coluna_rotulo='{coluna_rotulo}' não encontrada. Disponíveis: {', '.join(colunas)}.",
                "sql_executado": res_sql.get("sql_executado", ""),
                "colunas": colunas,
            },
            None,
        )

    df_res = pd.DataFrame(linhas)
    serie_y_num = pd.to_numeric(df_res[col_y], errors="coerce")
    if serie_y_num.notna().sum() == 0:
        return (
            {
                "gerado": False,
                "encontrado": False,
                "erro": f"A coluna Y '{col_y}' não possui valores numéricos válidos para plotagem.",
                "sql_executado": res_sql.get("sql_executado", ""),
                "colunas": colunas,
            },
            None,
        )

    df_res = df_res.copy()
    df_res[col_y] = serie_y_num
    mascara_valida = df_res[col_y].notna() & df_res[col_x].notna()

    if tipo_canon == "dispersao":
        serie_x_num = pd.to_numeric(df_res[col_x], errors="coerce")
        if serie_x_num.notna().sum() == 0:
            return (
                {
                    "gerado": False,
                    "encontrado": False,
                    "erro": f"Gráfico de dispersão exige valores numéricos em coluna_x ('{col_x}').",
                    "sql_executado": res_sql.get("sql_executado", ""),
                    "colunas": colunas,
                },
                None,
            )
        df_res[col_x] = serie_x_num
        mascara_valida = mascara_valida & df_res[col_x].notna()

    df_res = df_res.loc[mascara_valida].copy()
    if df_res.empty:
        return (
            {
                "gerado": False,
                "encontrado": False,
                "erro": "Todos os registros retornados têm valores nulos nos eixos X/Y.",
                "sql_executado": res_sql.get("sql_executado", ""),
                "colunas": colunas,
            },
            None,
        )

    if ordenar_por_y and tipo_canon in {"barras", "barras_horizontais"}:
        df_res = df_res.sort_values(by=col_y, ascending=False, kind="mergesort")

    dados_finais: list[dict[str, Any]] = []
    for rec in df_res.to_dict(orient="records"):
        limpo = {}
        for k, v in rec.items():
            if isinstance(v, float) and pd.isna(v):
                limpo[k] = None
            elif isinstance(v, float):
                limpo[k] = round(v, 4)
            else:
                limpo[k] = v
        dados_finais.append(limpo)

    vals_y = df_res[col_y].astype(float)
    resumo_stats = {
        "total_pontos": int(len(df_res)),
        "y_min": round(float(vals_y.min()), 4),
        "y_max": round(float(vals_y.max()), 4),
        "y_media": round(float(vals_y.mean()), 4),
        "y_mediana": round(float(vals_y.median()), 4),
        "y_soma": round(float(vals_y.sum()), 4),
    }

    rotulos_tipo = {
        "barras": "Barras",
        "barras_horizontais": "Barras horizontais",
        "linhas": "Linhas",
        "dispersao": "Dispersão",
    }
    titulo_limpo = str(titulo or "").strip() or f"Gráfico Dinâmico FTE ({rotulos_tipo[tipo_canon]})"
    tx = str(titulo_x).strip() if titulo_x and str(titulo_x).strip() else col_x
    ty = str(titulo_y).strip() if titulo_y and str(titulo_y).strip() else col_y
    aviso_trunc = " | ⚠️ resultado limitado" if res_sql.get("truncado") else ""
    subtitulo = (
        f"Gráfico dinâmico FTE ({rotulos_tipo[tipo_canon]}) sobre consulta SQL LGPD-safe | "
        f"{len(dados_finais)} registro(s) | {res_sql.get('duracao_ms', 0)} ms{aviso_trunc}"
    )

    spec = EspecificacaoGrafico(
        tipo="dinamico",
        titulo=titulo_limpo,
        subtitulo=subtitulo,
        dados=dados_finais,
        metadados={
            "contrato": CONTRATO_FTE,
            "tipo_grafico": tipo_canon,
            "coluna_x": col_x,
            "coluna_y": col_y,
            "coluna_cor": col_cor,
            "coluna_rotulo": col_rotulo,
            "titulo_x": tx,
            "titulo_y": ty,
            "formato_y": fmt_y_chave,
            "formato_x": fmt_x_chave,
            "colunas": colunas,
            "sql_executado": res_sql.get("sql_executado", ""),
            "duracao_ms": res_sql.get("duracao_ms", 0),
            "truncado": bool(res_sql.get("truncado")),
        },
    )

    max_payload_linhas = 40
    payload_llm: dict[str, Any] = {
        "gerado": True,
        "encontrado": True,
        "bloqueado_seguranca": False,
        "tipo": "dinamico",
        "tipo_grafico": tipo_canon,
        "titulo": titulo_limpo,
        "coluna_x": col_x,
        "coluna_y": col_y,
        "coluna_cor": col_cor,
        "coluna_rotulo": col_rotulo,
        "formato_y": fmt_y_chave,
        "sql_executado": res_sql.get("sql_executado", ""),
        "limite_aplicado": res_sql.get("limite_aplicado", limite_efetivo),
        "colunas": colunas,
        "total_linhas_retornadas": len(dados_finais),
        "truncado": bool(res_sql.get("truncado")),
        "duracao_ms": res_sql.get("duracao_ms", 0),
        "resumo_estatistico": resumo_stats,
        "linhas": dados_finais[:max_payload_linhas],
    }
    if len(dados_finais) > max_payload_linhas:
        payload_llm["linhas_exibidas_no_payload"] = max_payload_linhas
        payload_llm["observacao_amostra"] = (
            f"O gráfico exibe todos os {len(dados_finais)} pontos retornados; "
            f"este retorno traz uma amostra dos primeiros {max_payload_linhas} registros e o resumo estatístico."
        )

    return payload_llm, spec


# -----------------------------------------------------------------------------
# Construtores Altair / Vega-Lite FTE
# -----------------------------------------------------------------------------
def construir_paineis_metas_fte(spec: EspecificacaoGrafico) -> dict[str, alt.Chart | alt.LayerChart]:
    """Constrói os 3 painéis do Panorama Completo de Metas FTE (rosca, faixas e todos os agentes)."""
    df_agentes = pd.DataFrame(spec.dados)
    df_prop = pd.DataFrame(spec.metadados["dados_proporcao"])
    df_faixas = pd.DataFrame(spec.metadados["dados_faixas"])
    total_ag = int(spec.metadados["total_agentes"])

    arco = (
        alt.Chart(df_prop)
        .mark_arc(innerRadius=62, outerRadius=105, stroke="#0f172a", strokeWidth=2)
        .encode(
            theta=alt.Theta("agentes:Q", stack=True),
            color=alt.Color(
                "status_meta:N",
                title="Situação",
                scale=alt.Scale(
                    domain=["Bateu a meta", "Abaixo da meta"],
                    range=["#22c55e", "#ef4444"],
                ),
                legend=alt.Legend(orient="bottom"),
            ),
            tooltip=[
                alt.Tooltip("status_meta:N", title="Situação"),
                alt.Tooltip("agentes:Q", title="Agentes", format=","),
                alt.Tooltip("percentual:Q", title="Participação (%)", format=".1f"),
            ],
        )
    )
    centro_num = (
        alt.Chart(pd.DataFrame([{"txt": _formatar_numero(total_ag)}]))
        .mark_text(fontSize=24, fontWeight="bold", color="#94a3b8", dy=-6)
        .encode(text="txt:N")
    )
    centro_sub = (
        alt.Chart(pd.DataFrame([{"txt": "agentes"}]))
        .mark_text(fontSize=12, color="#94a3b8", dy=14)
        .encode(text="txt:N")
    )
    rosca = alt.layer(arco, centro_num, centro_sub).properties(
        title="Proporção Geral (Bateu vs. Abaixo)",
        height=300,
    )

    ordem_faixas = [f for f in ORDEM_FAIXAS_META if f in set(df_faixas["faixa"].tolist())]
    paleta_faixas = [CORES_FAIXAS_META[f] for f in ordem_faixas]
    max_faixa = max(int(df_faixas["agentes"].max()), 1)
    escala_x_faixa = alt.Scale(domain=[0, int(max_faixa * 1.28) + 1])

    barras_faixa = (
        alt.Chart(df_faixas)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            y=alt.Y("faixa:N", sort=ordem_faixas, title="Faixa de Atingimento"),
            x=alt.X("agentes:Q", title="Quantidade de Agentes", scale=escala_x_faixa),
            color=alt.Color(
                "faixa:N",
                legend=None,
                scale=alt.Scale(domain=ordem_faixas, range=paleta_faixas),
            ),
            tooltip=[
                alt.Tooltip("faixa:N", title="Faixa"),
                alt.Tooltip("agentes:Q", title="Agentes", format=","),
                alt.Tooltip("percentual:Q", title="% dos Agentes", format=".1f"),
            ],
        )
    )
    rotulos_faixa = (
        alt.Chart(df_faixas)
        .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
        .encode(
            y=alt.Y("faixa:N", sort=ordem_faixas),
            x=alt.X("agentes:Q", scale=escala_x_faixa),
            text="rotulo:N",
            color=alt.Color(
                "faixa:N",
                legend=None,
                scale=alt.Scale(domain=ordem_faixas, range=paleta_faixas),
            ),
        )
    )
    faixas = (
        alt.layer(barras_faixa, rotulos_faixa)
        .properties(title="Distribuição dos Agentes por Faixa da Meta", height=300)
        .configure_axis(labelLimit=180)
    )

    max_pct = max(float(df_agentes["percentual_atingido"].max()), 115.0)
    escala_y_pct = alt.Scale(domain=[0, round(max_pct * 1.08, 0)])
    barras_todos = (
        alt.Chart(df_agentes)
        .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
        .encode(
            x=alt.X(
                "posicao:O",
                title=f"Todos os {total_ag} Agentes (do 1º ao último — passe o mouse para inspecionar)",
                axis=alt.Axis(labels=False, ticks=False),
            ),
            y=alt.Y("percentual_atingido:Q", title="% da Meta Atingida", scale=escala_y_pct),
            color=alt.Color(
                "status_meta:N",
                title="Situação",
                scale=alt.Scale(
                    domain=["Bateu a meta", "Abaixo da meta"],
                    range=["#22c55e", "#ef4444"],
                ),
                legend=alt.Legend(orient="top"),
            ),
            tooltip=[
                alt.Tooltip("posicao:Q", title="Posição"),
                alt.Tooltip("agente_oficial:N", title="Agente"),
                alt.Tooltip("equipe:N", title="Equipe"),
                alt.Tooltip("regional:N", title="Regional"),
                alt.Tooltip("total_visitas:Q", title="Visitas", format=","),
                alt.Tooltip("vendas:Q", title="Vendas", format=","),
                alt.Tooltip("taxa_conversao_pct:Q", title="Conversão (%)", format=".2f"),
                alt.Tooltip("meta:Q", title="Meta", format=","),
                alt.Tooltip("percentual_atingido:Q", title="% Atingido", format=".1f"),
            ],
        )
    )
    linha_meta = (
        alt.Chart(pd.DataFrame([{"meta_pct": 100.0, "label": "Linha da Meta (100%)"}]))
        .mark_rule(strokeDash=[6, 4], strokeWidth=2, color="#f59e0b")
        .encode(
            y="meta_pct:Q",
            tooltip=[alt.Tooltip("label:N", title="Referência")],
        )
    )
    rotulo_meta = (
        alt.Chart(pd.DataFrame([{"meta_pct": 100.0, "txt": "Meta (100%)"}]))
        .mark_text(align="right", dx=-6, dy=-8, fontSize=11, fontWeight="bold", color="#f59e0b")
        .encode(x=alt.value("width"), y="meta_pct:Q", text="txt:N")
    )
    todos_agentes = alt.layer(barras_todos, linha_meta, rotulo_meta).properties(
        title=f"Visão Completa dos {total_ag} Agentes — {spec.metadados.get('contexto_filtro', 'FTE')}",
        height=320,
    )

    return {
        "rosca": rosca,
        "faixas": faixas,
        "todos_agentes": todos_agentes,
    }


def construir_grafico_altair_fte(spec: EspecificacaoGrafico) -> alt.Chart | alt.LayerChart:
    """Constrói o gráfico Altair/Vega-Lite interativo para qualquer especificação FTE."""
    df_plot = pd.DataFrame(spec.dados)
    if df_plot.empty:
        raise ValueError("Especificação de gráfico FTE sem dados para renderizar.")

    if spec.tipo == "dinamico":
        return _construir_grafico_dinamico(spec)

    if spec.tipo == "metas_agentes":
        if spec.metadados.get("modo_visual") == "panorama_completo_fte":
            return construir_paineis_metas_fte(spec)["todos_agentes"]

        altura = _altura_barras_horizontais(len(df_plot))
        ordem_itens = df_plot["item"].tolist()
        max_valor = max(int(df_plot["total_visitas"].max()), int(df_plot["meta"].max()), 1)
        escala_x = alt.Scale(domain=[0, int(max_valor * 1.28) + 1])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("item:N", sort=ordem_itens, title=str(spec.metadados.get("agrupar_por", "Agente")).title()),
                x=alt.X("total_visitas:Q", title="Total de Visitas", scale=escala_x),
                color=alt.Color(
                    "status_meta:N",
                    title="Situação",
                    scale=alt.Scale(
                        domain=["Bateu a meta", "Abaixo da meta"],
                        range=["#22c55e", "#ef4444"],
                    ),
                    legend=alt.Legend(orient="top"),
                ),
                tooltip=[
                    alt.Tooltip("item:N", title="Nome"),
                    alt.Tooltip("regional:N", title="Regional"),
                    alt.Tooltip("total_visitas:Q", title="Visitas", format=","),
                    alt.Tooltip("vendas:Q", title="Vendas", format=","),
                    alt.Tooltip("taxa_conversao_pct:Q", title="Conversão (%)", format=".2f"),
                    alt.Tooltip("meta:Q", title="Meta", format=","),
                    alt.Tooltip("percentual_atingido:Q", title="% Atingido", format=".1f"),
                    alt.Tooltip("saldo_faltante:Q", title="Faltante", format=","),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
            .encode(
                y=alt.Y("item:N", sort=ordem_itens),
                x=alt.X("total_visitas:Q", scale=escala_x),
                text="rotulo:N",
                color=alt.Color(
                    "status_meta:N",
                    legend=None,
                    scale=alt.Scale(
                        domain=["Bateu a meta", "Abaixo da meta"],
                        range=["#4ade80", "#f87171"],
                    ),
                ),
            )
        )
        camadas: list[alt.Chart] = [barras, rotulos]
        if spec.metadados.get("agrupar_por") == "agente":
            meta_v = int(spec.metadados.get("meta_por_agente", META_AGENTE_FTE_PADRAO))
            camadas.append(
                alt.Chart(pd.DataFrame([{"meta": meta_v, "lbl": "Meta por Agente"}]))
                .mark_rule(strokeDash=[6, 4], strokeWidth=2, color="#f59e0b")
                .encode(
                    x="meta:Q",
                    tooltip=[alt.Tooltip("lbl:N", title="Referência"), alt.Tooltip("meta:Q", format=",")],
                )
            )
        return (
            alt.layer(*camadas)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=240)
        )

    if spec.tipo == "categorias_conversao":
        ordem_cats = [c for c in CLASSIFICACOES_FTE if c in set(df_plot["classificacao"].tolist())]
        paleta = [CORES_CLASSIFICACAO_FTE[c] for c in ordem_cats]
        max_valor = max(int(df_plot["quantidade"].max()), 1)
        escala_x = alt.Scale(domain=[0, int(max_valor * 1.30) + 1])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("classificacao:N", sort=ordem_cats, title="Classificação Oficial"),
                x=alt.X("quantidade:Q", title="Quantidade de Visitas", scale=escala_x),
                color=alt.Color(
                    "classificacao:N",
                    legend=None,
                    scale=alt.Scale(domain=ordem_cats, range=paleta),
                ),
                tooltip=[
                    alt.Tooltip("classificacao:N", title="Categoria"),
                    alt.Tooltip("quantidade:Q", title="Visitas", format=","),
                    alt.Tooltip("percentual_pct:Q", title="Participação (%)", format=".2f"),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
            .encode(
                y=alt.Y("classificacao:N", sort=ordem_cats),
                x=alt.X("quantidade:Q", scale=escala_x),
                text="rotulo:N",
                color=alt.Color(
                    "classificacao:N",
                    legend=None,
                    scale=alt.Scale(domain=ordem_cats, range=paleta),
                ),
            )
        )
        return (
            alt.layer(barras, rotulos)
            .properties(title=spec.titulo, height=_altura_barras_horizontais(len(df_plot)))
            .configure_axis(labelLimit=220)
        )

    if spec.tipo == "evolucao_diaria":
        max_valor = max(int(df_plot["total_visitas"].max()), 1)
        escala_y = alt.Scale(domain=[0, int(max_valor * 1.20) + 1])
        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5, color="#10b981")
            .encode(
                x=alt.X("data_iso:N", sort=None, title="Data", axis=alt.Axis(labelAngle=-25)),
                y=alt.Y("total_visitas:Q", title="Visitas", scale=escala_y),
                tooltip=[
                    alt.Tooltip("data_iso:N", title="Data"),
                    alt.Tooltip("dia_semana:N", title="Dia da Semana"),
                    alt.Tooltip("total_visitas:Q", title="Total Visitas", format=","),
                    alt.Tooltip("vendas:Q", title="Vendas", format=","),
                    alt.Tooltip("taxa_conversao_pct:Q", title="Conversão (%)", format=".2f"),
                    alt.Tooltip("agentes_ativos:Q", title="Agentes Ativos", format=","),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(dy=-8, fontSize=11, fontWeight="bold", color="#34d399")
            .encode(
                x=alt.X("data_iso:N", sort=None),
                y=alt.Y("total_visitas:Q", scale=escala_y),
                text="rotulo:N",
            )
        )
        return alt.layer(barras, rotulos).properties(title=spec.titulo, height=360)

    if spec.tipo == "ritmo_horario":
        ordem_h = df_plot["hora_rotulo"].tolist()
        max_valor = max(int(df_plot["total_visitas"].max()), 1)
        escala_y = alt.Scale(domain=[0, int(max_valor * 1.20) + 1])
        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5, color="#06b6d4")
            .encode(
                x=alt.X("hora_rotulo:N", sort=ordem_h, title="Hora (DATAHORAFIM)"),
                y=alt.Y("total_visitas:Q", title="Visitas", scale=escala_y),
                tooltip=[
                    alt.Tooltip("hora_rotulo:N", title="Hora"),
                    alt.Tooltip("total_visitas:Q", title="Visitas", format=","),
                    alt.Tooltip("vendas:Q", title="Vendas", format=","),
                    alt.Tooltip("taxa_conversao_pct:Q", title="Conversão (%)", format=".2f"),
                    alt.Tooltip("agentes_ativos:Q", title="Agentes Ativos", format=","),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(dy=-8, fontSize=11, fontWeight="bold", color="#22d3ee")
            .encode(
                x=alt.X("hora_rotulo:N", sort=ordem_h),
                y=alt.Y("total_visitas:Q", scale=escala_y),
                text="rotulo:N",
            )
        )
        return alt.layer(barras, rotulos).properties(title=spec.titulo, height=360)

    if spec.tipo in {"ranking_equipes", "ranking_regionais"}:
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_n = df_plot["nome"].tolist()
        max_valor = max(float(df_plot["valor"].max()), 1.0)
        escala_x = alt.Scale(domain=[0, round(max_valor * 1.26, 2)])
        titulo_met = str(spec.metadados.get("titulo_metrica") or "Valor")
        cor_barra = "#22c55e" if spec.metadados.get("metrica") == "vendas" else "#3b82f6"
        cor_txt = "#4ade80" if spec.metadados.get("metrica") == "vendas" else "#60a5fa"

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4, color=cor_barra)
            .encode(
                y=alt.Y("nome:N", sort=ordem_n, title=str(spec.metadados.get("nivel", "Equipe")).title()),
                x=alt.X("valor:Q", title=titulo_met, scale=escala_x),
                tooltip=[
                    alt.Tooltip("nome:N", title="Nome"),
                    alt.Tooltip("total_visitas:Q", title="Total Visitas", format=","),
                    alt.Tooltip("vendas:Q", title="Vendas", format=","),
                    alt.Tooltip("taxa_conversao_pct:Q", title="Conversão (%)", format=".2f"),
                    alt.Tooltip("participacao_pct:Q", title="Participação (%)", format=".2f"),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color=cor_txt)
            .encode(
                y=alt.Y("nome:N", sort=ordem_n),
                x=alt.X("valor:Q", scale=escala_x),
                text="rotulo:N",
            )
        )
        return (
            alt.layer(barras, rotulos)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=240)
        )

    if spec.tipo == "comparativo_periodos":
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_itens = df_plot["item"].tolist()
        dom_x = _calcular_dominio_numerico(df_plot["delta"], incluir_zero=True, margem=0.30)
        escala_x = alt.Scale(domain=dom_x)
        r_base = str(spec.metadados.get("rotulo_base") or "Base")
        r_comp = str(spec.metadados.get("rotulo_comparado") or "Comparado")
        r_met = str(spec.metadados.get("rotulo_metrica") or "Visitas")
        eixo_y = str(spec.metadados.get("eixo_entidade") or "Equipe")

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("item:N", sort=ordem_itens, title=eixo_y),
                x=alt.X("delta:Q", title=f"Variação de {r_met} ({r_base} → {r_comp})", scale=escala_x),
                color=alt.Color(
                    "direcao:N",
                    title="Tendência",
                    scale=alt.Scale(domain=["Alta", "Queda"], range=["#22c55e", "#ef4444"]),
                    legend=alt.Legend(orient="top"),
                ),
                tooltip=[
                    alt.Tooltip("item:N", title=eixo_y),
                    alt.Tooltip("valor_base:Q", title=r_base, format=","),
                    alt.Tooltip("valor_comparado:Q", title=r_comp, format=","),
                    alt.Tooltip("delta:Q", title="Variação", format=","),
                ],
            )
        )
        regra_zero = (
            alt.Chart(pd.DataFrame([{"z": 0.0}]))
            .mark_rule(color="#94a3b8", strokeWidth=1.6)
            .encode(x="z:Q")
        )
        camadas_comp: list[alt.Chart] = [barras, regra_zero]
        df_pos = df_plot[df_plot["delta"] >= 0]
        df_neg = df_plot[df_plot["delta"] < 0]
        if not df_pos.empty:
            camadas_comp.append(
                alt.Chart(df_pos)
                .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color="#4ade80")
                .encode(y=alt.Y("item:N", sort=ordem_itens), x=alt.X("delta:Q", scale=escala_x), text="rotulo:N")
            )
        if not df_neg.empty:
            camadas_comp.append(
                alt.Chart(df_neg)
                .mark_text(align="right", baseline="middle", dx=-6, fontSize=11, fontWeight="bold", color="#f87171")
                .encode(y=alt.Y("item:N", sort=ordem_itens), x=alt.X("delta:Q", scale=escala_x), text="rotulo:N")
            )
        return (
            alt.layer(*camadas_comp)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=240)
        )

    # recorte_dimensao
    altura = _altura_barras_horizontais(len(df_plot))
    ordem_cat = df_plot["categoria"].tolist()
    max_valor = max(int(df_plot["quantidade"].max()), 1)
    escala_x = alt.Scale(domain=[0, int(max_valor * 1.28) + 1])
    titulo_y = str(spec.metadados.get("rotulo_dim") or "Categoria")

    barras = (
        alt.Chart(df_plot)
        .mark_bar(cornerRadiusEnd=4, color="#06b6d4")
        .encode(
            y=alt.Y("categoria:N", sort=ordem_cat, title=titulo_y),
            x=alt.X("quantidade:Q", title="Visitas", scale=escala_x),
            tooltip=[
                alt.Tooltip("categoria:N", title=titulo_y),
                alt.Tooltip("quantidade:Q", title="Visitas", format=","),
                alt.Tooltip("percentual_pct:Q", title="Participação (%)", format=".2f"),
                alt.Tooltip("vendas:Q", title="Vendas", format=","),
                alt.Tooltip("taxa_conversao_pct:Q", title="Conversão (%)", format=".2f"),
            ],
        )
    )
    rotulos = (
        alt.Chart(df_plot)
        .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color="#22d3ee")
        .encode(
            y=alt.Y("categoria:N", sort=ordem_cat),
            x=alt.X("quantidade:Q", scale=escala_x),
            text="rotulo:N",
        )
    )
    return (
        alt.layer(barras, rotulos)
        .properties(title=spec.titulo, height=altura)
        .configure_axis(labelLimit=260)
    )
