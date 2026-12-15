"""Geração determinística de gráficos interativos (Altair / Vega-Lite) para o chat.

Princípios:
- Todos os dados exibidos nos gráficos vêm diretamente de consultas determinísticas
  no DuckDB (ou pandas), nunca de números gerados pelo LLM.
- Para metas com muitas equipes (ex.: 131 equipes), monta um panorama completo
  representando 100% das equipes (Rosca de proporção + Distribuição por faixas
  de atingimento + Visão completa ranqueada com linha da meta), sem esconder
  quem ficou abaixo da meta.
- Rótulos de texto usam cores de alto contraste legíveis tanto em tema escuro
  quanto em tema claro, e ordenação explícita por valor decrescente.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd

from dominio.corte.banco import (
    LIMITE_LINHAS_SQL_MAXIMO,
    agrupar_por_dimensao_banco,
    avaliar_metas_banco,
    comparar_ciclos_banco,
    consultar_faturamento_banco,
    consultar_sql_analitico_banco,
    contar_os_ciclo_banco,
    os_por_ciclo_banco,
    ranking_equipes_banco,
    resumo_banco,
)
from core.config import MODO_CONTAGEM_UNICA, VEICULO_PADRAO
from core.dados import (
    DIMENSOES_GRAFICO_PERMITIDAS,
    agrupar_por_dimensao,
    avaliar_metas,
    contar_os_ciclo,
    normalizar_chave_texto,
    os_por_ciclo,
    ranking_equipes,
    resumo_planilha,
)

TIPOS_GRAFICO_VALIDOS: tuple[str, ...] = (
    "metas_equipes",
    "os_por_ciclo",
    "faturamento_por_ciclo",
    "faturamento_por_servico",
    "status_atividades",
    "ranking_equipes",
    "motivos_nao_execucao",
    "producao_por_dimensao",
    "comparativo_ciclos",
)

TIPOS_GRAFICO_DINAMICO: tuple[str, ...] = (
    "barras",
    "barras_horizontais",
    "linhas",
    "dispersao",
)

FORMATOS_VALOR_GRAFICO: tuple[str, ...] = (
    "numero",
    "moeda",
    "percentual",
    "decimal",
)

METRICAS_COMPARATIVO_VALIDAS: tuple[str, ...] = (
    "producao",
    "faturamento",
)

_ALIASES_TIPO_DINAMICO: dict[str, str] = {
    "barra": "barras",
    "barras": "barras",
    "barras_verticais": "barras",
    "colunas": "barras",
    "barra_horizontal": "barras_horizontais",
    "barras_horizontais": "barras_horizontais",
    "horizontal": "barras_horizontais",
    "linha": "linhas",
    "linhas": "linhas",
    "evolucao": "linhas",
    "dispersao": "dispersao",
    "scatter": "dispersao",
    "pontos": "dispersao",
}

ROTULOS_DIMENSAO: dict[str, str] = {
    "motivo_nao_execucao": "Motivo de Não Execução",
    "cidade": "Cidade",
    "bairro": "Bairro",
    "tipo_atividade": "Tipo de Atividade",
    "origem": "Origem",
}

ORDEM_FAIXAS_META: tuple[str, ...] = (
    "0% (Sem OS)",
    "1%–25%",
    "26%–50%",
    "51%–75%",
    "76%–99% (Quase lá)",
    "100%–120% (Bateu)",
    "> 120% (Superou)",
)

CORES_FAIXAS_META: dict[str, str] = {
    "0% (Sem OS)": "#991b1b",
    "1%–25%": "#dc2626",
    "26%–50%": "#ef4444",
    "51%–75%": "#f97316",
    "76%–99% (Quase lá)": "#f59e0b",
    "100%–120% (Bateu)": "#22c55e",
    "> 120% (Superou)": "#10b981",
}


@dataclass
class EspecificacaoGrafico:
    """Especificação leve de um gráfico pronto para renderização no Streamlit."""

    tipo: str
    titulo: str
    subtitulo: str
    dados: list[dict[str, Any]]
    metadados: dict[str, Any] = field(default_factory=dict)


def _formatar_numero(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _formatar_brl(valor: float) -> str:
    num = float(valor)
    sinal = "-" if num < 0 else ""
    texto = f"{abs(num):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{sinal}R$ {texto}"


def _formatar_valor_dinamico(valor: float, formato: str) -> str:
    num = float(valor)
    if formato == "moeda":
        return _formatar_brl(num)
    if formato == "percentual":
        return f"{num:.1f}%".replace(".", ",")
    if formato == "decimal":
        return f"{num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if abs(num - round(num)) < 1e-6:
        return _formatar_numero(int(round(num)))
    return f"{num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _formatar_delta_comparativo(valor: float, metrica: str) -> str:
    num = float(valor)
    prefixo = "+" if num > 0 else ""
    if metrica == "faturamento":
        return f"{prefixo}{_formatar_brl(num)}"
    return f"{prefixo}{_formatar_numero(int(round(num)))} OS"


def _tooltip_format_altair(formato: str) -> str:
    if formato in {"moeda", "decimal"}:
        return ",.2f"
    if formato == "percentual":
        return ".1f"
    return ","


def _classificar_faixa_atingimento(percentual: float, realizado_meta: int | float) -> str:
    """Classifica o percentual atingido em faixas gerenciais acionáveis."""
    if realizado_meta <= 0 or percentual <= 0:
        return "0% (Sem OS)"
    if percentual <= 25.0:
        return "1%–25%"
    if percentual <= 50.0:
        return "26%–50%"
    if percentual <= 75.0:
        return "51%–75%"
    if percentual < 100.0:
        return "76%–99% (Quase lá)"
    if percentual <= 120.0:
        return "100%–120% (Bateu)"
    return "> 120% (Superou)"


def gerar_especificacao_grafico(
    tipo: str,
    config: dict[str, Any],
    *,
    caminho_banco: Path | str | None = None,
    df: pd.DataFrame | None = None,
    ciclo: str | None = None,
    top_n: int | None = None,
    dimensao: str | None = None,
    filtro_meta: str = "todos",
    ciclo_base: str | None = None,
    ciclo_comparado: str | None = None,
    metrica_comparativo: str = "producao",
    tipo_meta: str | None = None,
) -> tuple[dict[str, Any], EspecificacaoGrafico | None]:
    """Consulta a fonte determinística e monta o payload JSON (LLM) + EspecificacaoGrafico."""
    tipo_norm = normalizar_chave_texto(tipo).replace(" ", "_")
    if tipo_norm not in TIPOS_GRAFICO_VALIDOS:
        return (
            {
                "gerado": False,
                "erro": (
                    f"Tipo de gráfico '{tipo}' inválido. "
                    f"Tipos suportados: {', '.join(TIPOS_GRAFICO_VALIDOS)}."
                ),
            },
            None,
        )

    metas = config.get("metas", {"Moto": 500, "Carro": 60})
    mapa_veiculos = config.get("mapa_veiculos", {})
    veiculo_padrao = config.get("veiculo_padrao", VEICULO_PADRAO)
    deduplicar_os = config.get("modo_contagem_os", MODO_CONTAGEM_UNICA) == MODO_CONTAGEM_UNICA
    tipo_meta_ef = (
        "faturamento"
        if str(tipo_meta or config.get("tipo_meta") or "").strip().lower() == "faturamento"
        else "os"
    )
    eh_fat_meta = tipo_meta_ef == "faturamento"
    criterio_txt = "OS únicas" if deduplicar_os else "todas as linhas concluídas"

    if caminho_banco is None and df is None:
        return {"gerado": False, "erro": "Nenhuma base de dados conectada."}, None

    # 1. Gráfico de Metas por Equipe no Ciclo
    if tipo_norm == "metas_equipes":
        if not ciclo or not str(ciclo).strip():
            ciclos_info = (
                resumo_banco(caminho_banco)["ciclos"]
                if caminho_banco is not None
                else resumo_planilha(df)["ciclos"]  # type: ignore[arg-type]
            )
            if len(ciclos_info) == 1:
                ciclo = ciclos_info[0]
            else:
                return (
                    {
                        "gerado": False,
                        "erro": "Informe o ciclo para gerar o gráfico de metas por equipe.",
                        "ciclos_disponiveis": ciclos_info,
                    },
                    None,
                )

        res = (
            avaliar_metas_banco(
                caminho_banco,
                ciclo=ciclo,
                metas_config=metas,
                mapa_veiculos=mapa_veiculos,
                veiculo_padrao=veiculo_padrao,
                deduplicar_os=deduplicar_os,
                tipo_meta=tipo_meta_ef,
            )
            if caminho_banco is not None
            else avaliar_metas(
                df,  # type: ignore[arg-type]
                ciclo=ciclo,
                metas_config=metas,
                mapa_veiculos=mapa_veiculos,
                veiculo_padrao=veiculo_padrao,
                deduplicar_os=deduplicar_os,
            )
        )
        if not res.get("encontrado"):
            return {"gerado": False, **res}, None

        filtro_norm = normalizar_chave_texto(filtro_meta).replace(" ", "_")
        if filtro_norm == "bateram":
            combinado = list(res["bateram_meta"])
            rotulo_filtro = "apenas equipes que bateram a meta"
        elif filtro_norm in {"nao_bateram", "abaixo"}:
            combinado = list(res["nao_bateram_meta"])
            rotulo_filtro = "apenas equipes abaixo da meta"
        else:
            combinado = list(res["bateram_meta"]) + list(res["nao_bateram_meta"])
            rotulo_filtro = "todas as equipes"

        if not combinado:
            return (
                {
                    "gerado": False,
                    "ciclo": res["ciclo"],
                    "erro": f"Nenhuma equipe encontrada para o filtro '{rotulo_filtro}' no ciclo {res['ciclo']}.",
                },
                None,
            )

        # Garante ordenação consistente: maior % atingido -> maior realizado -> nome da equipe
        combinado.sort(
            key=lambda x: (
                -x["percentual_atingido"],
                -(x.get("valor_total", 0.0) if eh_fat_meta else x["os_realizadas"]),
                x["equipe"],
            )
        )

        # Quando filtro é "todos" (visão geral), usa o Panorama Completo (100% das equipes)
        # para nunca esconder quem ficou abaixo da meta. Para filtros específicos ou bases
        # bem pequenas (<= 15 equipes), mantém barras horizontais detalhadas.
        usar_panorama_completo = filtro_norm not in {"bateram", "nao_bateram", "abaixo"} and (
            len(combinado) > 15 or (res["total_bateram_meta"] > 0 and res["total_nao_bateram_meta"] > 0)
        )

        if usar_panorama_completo:
            recorte = combinado  # 100% das equipes representadas!
        else:
            limite = max(1, min(int(top_n or 25), 60))
            recorte = combinado[:limite]

        dados_chart = [
            {
                "posicao": idx,
                "equipe": item["equipe"],
                "tipo_veiculo": item["tipo_veiculo"],
                "os_realizadas": int(item["os_realizadas"]),
                "valor_total": round(float(item.get("valor_total", 0.0)), 2),
                "realizado_meta": round(float(item.get("valor_total", 0.0)), 2)
                if eh_fat_meta
                else int(item["os_realizadas"]),
                "meta": round(float(item["meta"]), 2) if eh_fat_meta else int(item["meta"]),
                "percentual_atingido": float(item["percentual_atingido"]),
                "status_meta": "Bateu a meta" if item["bateu_meta"] else "Abaixo da meta",
                "faixa": _classificar_faixa_atingimento(
                    float(item["percentual_atingido"]),
                    float(item.get("valor_total", 0.0)) if eh_fat_meta else int(item["os_realizadas"]),
                ),
                "saldo_faltante": round(float(item["saldo_faltante"]), 2)
                if eh_fat_meta
                else int(item["saldo_faltante"]),
                "excedente": round(float(item["excedente"]), 2) if eh_fat_meta else int(item["excedente"]),
                "rotulo": (
                    f"{_formatar_brl(item.get('valor_total', 0.0))} ({item['percentual_atingido']:.1f}%)"
                    if eh_fat_meta
                    else f"{_formatar_numero(item['os_realizadas'])} ({item['percentual_atingido']:.1f}%)"
                ),
            }
            for idx, item in enumerate(recorte, start=1)
        ]

        # Distribuição por faixas sobre 100% das equipes do ciclo
        contagem_faixas = {f: 0 for f in ORDEM_FAIXAS_META}
        exemplos_faixas: dict[str, list[str]] = {f: [] for f in ORDEM_FAIXAS_META}
        for d in dados_chart:
            faixa = d["faixa"]
            contagem_faixas[faixa] += 1
            if len(exemplos_faixas[faixa]) < 5:
                val_exemplo = _formatar_brl(d["valor_total"]) if eh_fat_meta else str(d["os_realizadas"])
                exemplos_faixas[faixa].append(f"{d['equipe']} ({val_exemplo})")

        total_recorte = len(dados_chart)
        dados_faixas = [
            {
                "faixa": faixa,
                "equipes": contagem_faixas[faixa],
                "percentual": round((contagem_faixas[faixa] / total_recorte) * 100, 1)
                if total_recorte > 0
                else 0.0,
                "rotulo": f"{contagem_faixas[faixa]} ({(contagem_faixas[faixa] / total_recorte) * 100:.1f}%)"
                if total_recorte > 0
                else "0 (0.0%)",
                "exemplos": ", ".join(exemplos_faixas[faixa]) or "—",
            }
            for faixa in ORDEM_FAIXAS_META
            if contagem_faixas[faixa] > 0
        ]

        total_bateram = sum(1 for d in dados_chart if d["status_meta"] == "Bateu a meta")
        total_abaixo = total_recorte - total_bateram
        dados_proporcao = [
            {
                "status_meta": "Bateu a meta",
                "equipes": total_bateram,
                "percentual": round((total_bateram / total_recorte) * 100, 1),
                "rotulo": f"{total_bateram} ({(total_bateram / total_recorte) * 100:.1f}%)",
            },
            {
                "status_meta": "Abaixo da meta",
                "equipes": total_abaixo,
                "percentual": round((total_abaixo / total_recorte) * 100, 1),
                "rotulo": f"{total_abaixo} ({(total_abaixo / total_recorte) * 100:.1f}%)",
            },
        ]

        veiculos_presentes = {d["tipo_veiculo"] for d in dados_chart}
        metas_app = res["metas_aplicadas"]
        txt_metas_sub = (
            f"Metas: Moto={_formatar_brl(metas_app['Moto'])}, Carro={_formatar_brl(metas_app['Carro'])}"
            if eh_fat_meta
            else f"Metas: Moto={metas_app['Moto']}, Carro={metas_app['Carro']}"
        )
        if usar_panorama_completo:
            subtitulo = (
                f"Ciclo {res['ciclo']} | 100% das {total_recorte} equipe(s) representadas "
                f"({total_bateram} bateram | {total_abaixo} abaixo) | "
                f"Critério: {criterio_txt} | {txt_metas_sub}"
            )
            titulo = f"Panorama Completo de Metas — Ciclo {res['ciclo']}"
        else:
            subtitulo = (
                f"Ciclo {res['ciclo']} | {len(recorte)} de {len(combinado)} equipe(s) ({rotulo_filtro}) | "
                f"Critério: {criterio_txt} | {txt_metas_sub}"
            )
            titulo = f"Desempenho vs. Meta por Equipe — Ciclo {res['ciclo']}"

        spec = EspecificacaoGrafico(
            tipo="metas_equipes",
            titulo=titulo,
            subtitulo=subtitulo,
            dados=dados_chart,
            metadados={
                "ciclo": res["ciclo"],
                "tipo_meta": tipo_meta_ef,
                "modo_visual": "panorama_completo" if usar_panorama_completo else "barras_detalhadas",
                "total_equipes": total_recorte,
                "total_bateram_meta": total_bateram,
                "total_nao_bateram_meta": total_abaixo,
                "dados_proporcao": dados_proporcao,
                "dados_faixas": dados_faixas,
                "meta_moto": float(metas_app["Moto"]) if eh_fat_meta else int(metas_app["Moto"]),
                "meta_carro": float(metas_app["Carro"]) if eh_fat_meta else int(metas_app["Carro"]),
                "tem_moto": "Moto" in veiculos_presentes,
                "tem_carro": "Carro" in veiculos_presentes,
            },
        )
        payload_llm = {
            "gerado": True,
            "tipo": "metas_equipes",
            "tipo_meta": tipo_meta_ef,
            "modo_visual": spec.metadados["modo_visual"],
            "titulo": spec.titulo,
            "ciclo": res["ciclo"],
            "criterio_contagem": res["criterio_contagem"],
            "metas_aplicadas": res["metas_aplicadas"],
            "total_equipes_ciclo": res["total_equipes"],
            "total_bateram_meta": res["total_bateram_meta"],
            "total_nao_bateram_meta": res["total_nao_bateram_meta"],
            "equipes_exibidas_no_grafico": len(dados_chart),
            "equipes_usando_veiculo_padrao": res["equipes_usando_veiculo_padrao"],
            "distribuicao_por_faixas": dados_faixas,
            "top_5_melhores": dados_chart[:5],
            "quase_la_abaixo_da_meta": [
                d for d in dados_chart if d["status_meta"] == "Abaixo da meta"
            ][:5],
        }
        return payload_llm, spec

    # 2. Evolução de OS Realizadas por Ciclo
    if tipo_norm == "os_por_ciclo":
        res = (
            os_por_ciclo_banco(caminho_banco, deduplicar_os=deduplicar_os)
            if caminho_banco is not None
            else os_por_ciclo(df, deduplicar_os=deduplicar_os)  # type: ignore[arg-type]
        )
        itens = res.get("itens", [])
        if not itens:
            return {"gerado": False, "erro": "Nenhum ciclo encontrado para plotar."}, None

        dados_chart = [
            {
                "ciclo": item["ciclo"],
                "os_realizadas": int(item["os_realizadas"]),
                "os_realizadas_unicas": int(item["os_realizadas_unicas"]),
                "linhas_concluidas": int(item["linhas_concluidas"]),
                "rotulo": _formatar_numero(item["os_realizadas"]),
            }
            for item in itens
        ]
        spec = EspecificacaoGrafico(
            tipo="os_por_ciclo",
            titulo="Ordens de Serviço Concluídas por Ciclo",
            subtitulo=f"Total de {len(dados_chart)} ciclo(s) | Critério: {criterio_txt}",
            dados=dados_chart,
            metadados={"criterio_contagem": res["criterio_contagem"]},
        )
        return (
            {
                "gerado": True,
                "tipo": "os_por_ciclo",
                "titulo": spec.titulo,
                "criterio_contagem": res["criterio_contagem"],
                "total_ciclos": len(dados_chart),
                "itens": dados_chart,
            },
            spec,
        )

    # 2B. Evolução de Faturamento (R$) por Ciclo
    if tipo_norm == "faturamento_por_ciclo":
        if caminho_banco is None:
            return {"gerado": False, "erro": "Gráfico de faturamento requer o banco DuckDB conectado."}, None
        res = os_por_ciclo_banco(caminho_banco, deduplicar_os=deduplicar_os)
        itens = res.get("itens", [])
        if not itens:
            return {"gerado": False, "erro": "Nenhum ciclo encontrado para plotar faturamento."}, None

        dados_chart = [
            {
                "ciclo": item["ciclo"],
                "valor_total": round(float(item.get("valor_total", 0.0)), 2),
                "os_realizadas": int(item["os_realizadas"]),
                "rotulo": _formatar_brl(item.get("valor_total", 0.0)),
            }
            for item in itens
        ]
        total_geral = round(sum(d["valor_total"] for d in dados_chart), 2)
        spec = EspecificacaoGrafico(
            tipo="faturamento_por_ciclo",
            titulo="Faturamento Total por Ciclo (R$)",
            subtitulo=f"Total acumulado: {_formatar_brl(total_geral)} em {len(dados_chart)} ciclo(s)",
            dados=dados_chart,
            metadados={"valor_total_acumulado": total_geral},
        )
        return (
            {
                "gerado": True,
                "tipo": "faturamento_por_ciclo",
                "titulo": spec.titulo,
                "valor_total_acumulado": total_geral,
                "itens": dados_chart,
            },
            spec,
        )

    # 2C. Top Serviços por Faturamento (R$)
    if tipo_norm == "faturamento_por_servico":
        if caminho_banco is None:
            return {"gerado": False, "erro": "Gráfico de faturamento requer o banco DuckDB conectado."}, None
        limite = max(1, min(int(top_n or 12), 30))
        res = consultar_faturamento_banco(caminho_banco, ciclo=ciclo, top_n=limite)
        if not res.get("encontrado"):
            return {"gerado": False, **res}, None
        top_serv = [s for s in res.get("top_servicos", []) if s["valor_total"] > 0]
        if not top_serv:
            return {"gerado": False, "erro": "Nenhum serviço com valor financeiro encontrado no recorte."}, None

        total_recorte = float(res["valor_total"]) or 1.0
        dados_chart = [
            {
                "categoria": s["servico"],
                "valor_total": round(float(s["valor_total"]), 2),
                "quantidade": int(s["quantidade"]),
                "percentual": round((float(s["valor_total"]) / total_recorte) * 100, 1),
                "rotulo": f"{_formatar_brl(s['valor_total'])} ({(float(s['valor_total']) / total_recorte) * 100:.1f}%)",
            }
            for s in top_serv
        ]
        spec = EspecificacaoGrafico(
            tipo="faturamento_por_servico",
            titulo=f"Top {len(dados_chart)} Serviços por Faturamento — {res['ciclo']}",
            subtitulo=f"Faturamento total no recorte: {_formatar_brl(res['valor_total'])}",
            dados=dados_chart,
            metadados={"ciclo": res["ciclo"], "valor_total": res["valor_total"]},
        )
        return (
            {
                "gerado": True,
                "tipo": "faturamento_por_servico",
                "titulo": spec.titulo,
                "ciclo": res["ciclo"],
                "valor_total": res["valor_total"],
                "itens": dados_chart,
            },
            spec,
        )

    # 3. Distribuição por status_atividade (geral ou por ciclo)
    if tipo_norm == "status_atividades":
        if ciclo and str(ciclo).strip():
            res = (
                contar_os_ciclo_banco(caminho_banco, ciclo=ciclo, deduplicar_os=deduplicar_os)
                if caminho_banco is not None
                else contar_os_ciclo(df, ciclo=ciclo, deduplicar_os=deduplicar_os)  # type: ignore[arg-type]
            )
            if not res.get("encontrado"):
                return {"gerado": False, **res}, None
            mapa_status = res["resumo_por_status"]
            rotulo_ciclo = res["ciclo"]
        else:
            res_geral = (
                resumo_banco(caminho_banco)
                if caminho_banco is not None
                else resumo_planilha(df)  # type: ignore[arg-type]
            )
            mapa_status = res_geral["status_encontrados"]
            rotulo_ciclo = "Todos os ciclos"

        total_reg = sum(int(v) for v in mapa_status.values())
        if total_reg == 0:
            return {"gerado": False, "erro": "Nenhum registro encontrado para gerar gráfico de status."}, None

        ordenado = sorted(
            ((str(k), int(v)) for k, v in mapa_status.items()),
            key=lambda x: (-x[1], x[0]),
        )
        dados_chart = [
            {
                "status": st_nome,
                "quantidade": qtd,
                "percentual": round((qtd / total_reg) * 100, 2),
                "rotulo": f"{_formatar_numero(qtd)} ({(qtd / total_reg) * 100:.1f}%)",
            }
            for st_nome, qtd in ordenado
        ]
        spec = EspecificacaoGrafico(
            tipo="status_atividades",
            titulo=f"Distribuição por Status das Atividades — {rotulo_ciclo}",
            subtitulo=f"Total de {_formatar_numero(total_reg)} registro(s)",
            dados=dados_chart,
            metadados={"ciclo": rotulo_ciclo, "total_registros": total_reg},
        )
        return (
            {
                "gerado": True,
                "tipo": "status_atividades",
                "titulo": spec.titulo,
                "ciclo": rotulo_ciclo,
                "total_registros": total_reg,
                "itens": dados_chart,
            },
            spec,
        )

    # 4. Ranking de Equipes por OS Realizadas
    if tipo_norm == "ranking_equipes":
        limite = max(1, min(int(top_n or 15), 50))
        res = (
            ranking_equipes_banco(
                caminho_banco,
                ciclo=ciclo,
                top_n=limite,
                deduplicar_os=deduplicar_os,
            )
            if caminho_banco is not None
            else ranking_equipes(
                df,  # type: ignore[arg-type]
                ciclo=ciclo,
                top_n=limite,
                deduplicar_os=deduplicar_os,
            )
        )
        if not res.get("encontrado"):
            return {"gerado": False, **res}, None
        itens = res.get("itens", [])
        if not itens:
            return {"gerado": False, "erro": "Nenhuma equipe com OS concluídas encontrada."}, None

        dados_chart = [
            {
                "equipe": item["equipe"],
                "os_realizadas": int(item["os_realizadas"]),
                "os_realizadas_unicas": int(item["os_realizadas_unicas"]),
                "linhas_concluidas": int(item["linhas_concluidas"]),
                "rotulo": _formatar_numero(item["os_realizadas"]),
            }
            for item in itens
        ]
        spec = EspecificacaoGrafico(
            tipo="ranking_equipes",
            titulo=f"Top {len(dados_chart)} Equipes por OS Concluídas — {res['ciclo']}",
            subtitulo=(
                f"Exibindo {len(dados_chart)} de {res['total_equipes']} equipe(s) com produção | "
                f"Critério: {criterio_txt}"
            ),
            dados=dados_chart,
            metadados={"ciclo": res["ciclo"]},
        )
        return (
            {
                "gerado": True,
                "tipo": "ranking_equipes",
                "titulo": spec.titulo,
                "ciclo": res["ciclo"],
                "criterio_contagem": res["criterio_contagem"],
                "total_equipes_com_producao": res["total_equipes"],
                "itens": dados_chart,
            },
            spec,
        )

    # 5. Motivos de Não Execução (usa registros com motivo preenchido, não apenas Concluído)
    if tipo_norm == "motivos_nao_execucao":
        limite = max(1, min(int(top_n or 12), 30))
        res = (
            agrupar_por_dimensao_banco(
                caminho_banco,
                dimensao="motivo_nao_execucao",
                ciclo=ciclo,
                apenas_concluidas=False,
                top_n=limite,
                deduplicar_os=False,
            )
            if caminho_banco is not None
            else agrupar_por_dimensao(
                df,  # type: ignore[arg-type]
                dimensao="motivo_nao_execucao",
                ciclo=ciclo,
                apenas_concluidas=False,
                top_n=limite,
                deduplicar_os=False,
            )
        )
        if not res.get("encontrado"):
            return {"gerado": False, **res}, None
        itens = res.get("itens", [])
        if not itens:
            return {"gerado": False, "erro": "Nenhum motivo de não execução preenchido no recorte selecionado."}, None

        dados_chart = [
            {
                "categoria": item["categoria"],
                "quantidade": int(item["quantidade"]),
                "percentual": float(item["percentual"]),
                "rotulo": f"{_formatar_numero(item['quantidade'])} ({item['percentual']:.1f}%)",
            }
            for item in itens
        ]
        spec = EspecificacaoGrafico(
            tipo="motivos_nao_execucao",
            titulo=f"Principais Motivos de Não Execução — {res['ciclo']}",
            subtitulo=(
                f"Top {len(dados_chart)} de {res['total_categorias']} motivo(s) | "
                f"Total de {_formatar_numero(res['total_registros'])} ocorrência(s)"
            ),
            dados=dados_chart,
            metadados={"ciclo": res["ciclo"], "dimensao": "motivo_nao_execucao"},
        )
        return (
            {
                "gerado": True,
                "tipo": "motivos_nao_execucao",
                "titulo": spec.titulo,
                "ciclo": res["ciclo"],
                "total_ocorrencias": res["total_registros"],
                "itens": dados_chart,
            },
            spec,
        )

    # 6. Comparativo Divergente entre Dois Ciclos (Altas vs. Quedas por Equipe)
    if tipo_norm == "comparativo_ciclos":
        if caminho_banco is None:
            return {
                "gerado": False,
                "erro": "Gráfico comparativo entre ciclos requer o banco DuckDB conectado.",
            }, None

        metrica_norm = normalizar_chave_texto(metrica_comparativo or "producao").replace(" ", "_")
        if metrica_norm in {"os", "os_realizadas", "producao"}:
            metrica_norm = "producao"
        elif metrica_norm in {"valor", "receita", "faturamento"}:
            metrica_norm = "faturamento"
        else:
            return {
                "gerado": False,
                "erro": (
                    f"Métrica comparativa '{metrica_comparativo}' inválida. "
                    f"Use: {', '.join(METRICAS_COMPARATIVO_VALIDAS)}."
                ),
            }, None

        limite_lado = max(1, min(int(top_n or 10), 20))
        res_comp = comparar_ciclos_banco(
            caminho_banco,
            ciclo_base=ciclo_base,
            ciclo_comparado=ciclo_comparado or ciclo,
            top_n=limite_lado,
            deduplicar_os=deduplicar_os,
        )
        if not res_comp.get("encontrado"):
            return {"gerado": False, **res_comp}, None

        if metrica_norm == "faturamento":
            altas = list(res_comp["maiores_altas_faturamento"])
            quedas = list(res_comp["maiores_quedas_faturamento"])
            chave_delta = "delta_valor"
            chave_base = "valor_base"
            chave_atual = "valor_comparado"
            chave_pct = "variacao_valor_pct"
            rotulo_metrica = "Faturamento (R$)"
        else:
            altas = list(res_comp["maiores_altas_producao"])
            quedas = list(res_comp["maiores_quedas_producao"])
            chave_delta = "delta_os"
            chave_base = "os_base"
            chave_atual = "os_comparado"
            chave_pct = "variacao_os_pct"
            rotulo_metrica = "Produção (OS)"

        combinados = altas + sorted(quedas, key=lambda x: (-x[chave_delta], x["equipe"]))
        if not combinados:
            return {
                "gerado": False,
                "ciclo_base": res_comp["ciclo_base"],
                "ciclo_comparado": res_comp["ciclo_comparado"],
                "erro": (
                    f"Nenhuma variação de {metrica_norm} entre {res_comp['ciclo_base']} e "
                    f"{res_comp['ciclo_comparado']} para equipes ativas nos dois ciclos."
                ),
            }, None

        dados_chart = [
            {
                "equipe": item["equipe"],
                "tipo_veiculo": item["tipo_veiculo"],
                "valor_base": item[chave_base],
                "valor_comparado": item[chave_atual],
                "delta": float(item[chave_delta]),
                "variacao_pct": item[chave_pct],
                "dias_base": int(item["dias_trabalhados_base"]),
                "dias_comparado": int(item["dias_trabalhados_comparado"]),
                "direcao": "Alta" if float(item[chave_delta]) >= 0 else "Queda",
                "rotulo": _formatar_delta_comparativo(float(item[chave_delta]), metrica_norm),
            }
            for item in combinados
        ]
        # Ordena da maior alta (topo) até a maior queda (base)
        dados_chart.sort(key=lambda x: (-x["delta"], x["equipe"]))

        c_base = res_comp["ciclo_base"]
        c_comp = res_comp["ciclo_comparado"]
        var_g = res_comp["resumo_geral"]["variacao"]
        resumo_delta_txt = (
            f"Variação geral: {_formatar_delta_comparativo(var_g['delta_valor_total'], 'faturamento')}"
            if metrica_norm == "faturamento"
            else f"Variação geral: {_formatar_delta_comparativo(var_g['delta_os'], 'producao')}"
        )
        spec = EspecificacaoGrafico(
            tipo="comparativo_ciclos",
            titulo=f"Maiores Altas e Quedas de {rotulo_metrica} — {c_base} → {c_comp}",
            subtitulo=(
                f"Top {len(altas)} alta(s) e Top {len(quedas)} queda(s) entre equipes ativas nos dois ciclos | "
                f"{resumo_delta_txt} | Improdutividade: {var_g['delta_taxa_improdutividade_pp']:+.2f} p.p."
            ),
            dados=dados_chart,
            metadados={
                "ciclo_base": c_base,
                "ciclo_comparado": c_comp,
                "metrica": metrica_norm,
                "rotulo_metrica": rotulo_metrica,
            },
        )
        return (
            {
                "gerado": True,
                "tipo": "comparativo_ciclos",
                "metrica": metrica_norm,
                "titulo": spec.titulo,
                "ciclo_base": c_base,
                "ciclo_comparado": c_comp,
                "variacao_geral": var_g,
                "total_equipes_exibidas": len(dados_chart),
                "itens": dados_chart,
            },
            spec,
        )

    # 7. Produção por Dimensão (cidade, bairro, tipo_atividade, origem)
    dim_alvo = normalizar_chave_texto(dimensao or "cidade").replace(" ", "_")
    if dim_alvo not in DIMENSOES_GRAFICO_PERMITIDAS:
        return (
            {
                "gerado": False,
                "erro": (
                    f"Dimensão '{dimensao}' inválida. "
                    f"Use uma das seguintes: {', '.join(DIMENSOES_GRAFICO_PERMITIDAS)}."
                ),
            },
            None,
        )

    limite = max(1, min(int(top_n or 15), 30))
    apenas_conc = dim_alvo != "motivo_nao_execucao"
    res = (
        agrupar_por_dimensao_banco(
            caminho_banco,
            dimensao=dim_alvo,
            ciclo=ciclo,
            apenas_concluidas=apenas_conc,
            top_n=limite,
            deduplicar_os=deduplicar_os if apenas_conc else False,
        )
        if caminho_banco is not None
        else agrupar_por_dimensao(
            df,  # type: ignore[arg-type]
            dimensao=dim_alvo,
            ciclo=ciclo,
            apenas_concluidas=apenas_conc,
            top_n=limite,
            deduplicar_os=deduplicar_os if apenas_conc else False,
        )
    )
    if not res.get("encontrado"):
        return {"gerado": False, **res}, None
    itens = res.get("itens", [])
    if not itens:
        return {"gerado": False, "erro": f"Nenhum dado encontrado para a dimensão '{dim_alvo}'."}, None

    rotulo_dim = ROTULOS_DIMENSAO.get(dim_alvo, dim_alvo)
    dados_chart = [
        {
            "categoria": item["categoria"],
            "quantidade": int(item["quantidade"]),
            "percentual": float(item["percentual"]),
            "rotulo": f"{_formatar_numero(item['quantidade'])} ({item['percentual']:.1f}%)",
        }
        for item in itens
    ]
    spec = EspecificacaoGrafico(
        tipo="producao_por_dimensao",
        titulo=f"OS Concluídas por {rotulo_dim} — {res['ciclo']}",
        subtitulo=(
            f"Top {len(dados_chart)} de {res['total_categorias']} categoria(s) | "
            f"Critério: {criterio_txt}"
        ),
        dados=dados_chart,
        metadados={"ciclo": res["ciclo"], "dimensao": dim_alvo, "rotulo_dim": rotulo_dim},
    )
    return (
        {
            "gerado": True,
            "tipo": "producao_por_dimensao",
            "dimensao": dim_alvo,
            "titulo": spec.titulo,
            "ciclo": res["ciclo"],
            "total_registros": res["total_registros"],
            "itens": dados_chart,
        },
        spec,
    )


def _resolver_coluna_resultado(nome_solicitado: str | None, colunas: list[str]) -> str | None:
    """Resolve um nome de coluna do resultado SQL (exato ou case-insensitive)."""
    if not nome_solicitado or not str(nome_solicitado).strip():
        return None
    alvo = str(nome_solicitado).strip()
    if alvo in colunas:
        return alvo
    mapa_lower = {c.lower(): c for c in colunas}
    return mapa_lower.get(alvo.lower())


def gerar_grafico_dinamico_sql(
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
    """Executa uma consulta DuckDB SQL segura (read-only + LGPD-safe) e monta gráfico dinâmico.

    Suporta:
    - `barras`: gráfico de barras verticais (com séries agrupadas opcionais via `coluna_cor`).
    - `barras_horizontais`: gráfico de barras horizontais (ideal para rankings e rótulos longos).
    - `linhas`: evolução/tendência em linha com marcadores (com multi-séries via `coluna_cor`).
    - `dispersao`: gráfico de dispersão (X e Y quantitativos, com `coluna_cor` e `coluna_rotulo`).
    """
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
    res_sql = consultar_sql_analitico_banco(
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
                "erro": (
                    f"coluna_cor='{coluna_cor}' não encontrada no resultado SQL. "
                    f"Colunas disponíveis: {', '.join(colunas)}."
                ),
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
                "erro": (
                    f"coluna_rotulo='{coluna_rotulo}' não encontrada no resultado SQL. "
                    f"Colunas disponíveis: {', '.join(colunas)}."
                ),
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
                "erro": (
                    f"A coluna Y '{col_y}' não possui valores numéricos válidos para plotagem."
                ),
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
                    "erro": (
                        f"Gráfico de dispersão exige valores numéricos em coluna_x ('{col_x}')."
                    ),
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
    titulo_limpo = str(titulo or "").strip() or f"Gráfico Dinâmico ({rotulos_tipo[tipo_canon]})"
    tx = str(titulo_x).strip() if titulo_x and str(titulo_x).strip() else col_x
    ty = str(titulo_y).strip() if titulo_y and str(titulo_y).strip() else col_y
    aviso_trunc = " | ⚠️ resultado limitado" if res_sql.get("truncado") else ""
    subtitulo = f"{len(dados_finais)} registro(s) exibido(s){aviso_trunc}"

    spec = EspecificacaoGrafico(
        tipo="dinamico",
        titulo=titulo_limpo,
        subtitulo=subtitulo,
        dados=dados_finais,
        metadados={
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

    # Limita linhas devolvidas no payload JSON do LLM para não inflar tokens em scatter grande,
    # mantendo 100% dos pontos em `spec.dados` para renderização no Streamlit.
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


def _altura_barras_horizontais(qtd_itens: int) -> int:
    """Calcula altura proporcional para manter rótulos legíveis em gráficos horizontais."""
    return max(260, min(720, qtd_itens * 30 + 70))


def construir_paineis_metas(spec: EspecificacaoGrafico) -> dict[str, alt.Chart | alt.LayerChart]:
    """Constrói os 3 painéis do Panorama Completo de Metas (100% das equipes visíveis).

    Retorna dicionário com chaves:
    - 'rosca': proporção geral (Bateu vs. Abaixo da Meta)
    - 'faixas': distribuição das equipes por faixa de % da meta
    - 'todas_equipes': gráfico ranqueado de TODAS as equipes (1º ao último) vs linha de 100%
    """
    df_equipes = pd.DataFrame(spec.dados)
    df_prop = pd.DataFrame(spec.metadados["dados_proporcao"])
    df_faixas = pd.DataFrame(spec.metadados["dados_faixas"])
    total_eq = int(spec.metadados["total_equipes"])

    # 1. Gráfico de Rosca (Proporção Bateu vs. Abaixo)
    arco = (
        alt.Chart(df_prop)
        .mark_arc(innerRadius=62, outerRadius=105, stroke="#0f172a", strokeWidth=2)
        .encode(
            theta=alt.Theta("equipes:Q", stack=True),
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
                alt.Tooltip("equipes:Q", title="Equipes", format=","),
                alt.Tooltip("percentual:Q", title="Participação (%)", format=".1f"),
            ],
        )
    )
    centro_num = (
        alt.Chart(pd.DataFrame([{"txt": _formatar_numero(total_eq)}]))
        .mark_text(fontSize=24, fontWeight="bold", color="#94a3b8", dy=-6)
        .encode(text="txt:N")
    )
    centro_sub = (
        alt.Chart(pd.DataFrame([{"txt": "equipes"}]))
        .mark_text(fontSize=12, color="#94a3b8", dy=14)
        .encode(text="txt:N")
    )
    rosca = alt.layer(arco, centro_num, centro_sub).properties(
        title="Proporção Geral (Bateu vs. Abaixo)",
        height=300,
    )

    # 2. Distribuição por Faixas de Atingimento da Meta
    ordem_faixas = [f for f in ORDEM_FAIXAS_META if f in set(df_faixas["faixa"].tolist())]
    paleta_faixas = [CORES_FAIXAS_META[f] for f in ordem_faixas]
    max_faixa = max(int(df_faixas["equipes"].max()), 1)
    escala_x_faixa = alt.Scale(domain=[0, int(max_faixa * 1.28) + 1])

    barras_faixa = (
        alt.Chart(df_faixas)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            y=alt.Y("faixa:N", sort=ordem_faixas, title="Faixa de Atingimento"),
            x=alt.X("equipes:Q", title="Quantidade de Equipes", scale=escala_x_faixa),
            color=alt.Color(
                "faixa:N",
                legend=None,
                scale=alt.Scale(domain=ordem_faixas, range=paleta_faixas),
            ),
            tooltip=[
                alt.Tooltip("faixa:N", title="Faixa"),
                alt.Tooltip("equipes:Q", title="Equipes", format=","),
                alt.Tooltip("percentual:Q", title="% das Equipes", format=".1f"),
                alt.Tooltip("exemplos:N", title="Exemplos (OS)"),
            ],
        )
    )
    rotulos_faixa = (
        alt.Chart(df_faixas)
        .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
        .encode(
            y=alt.Y("faixa:N", sort=ordem_faixas),
            x=alt.X("equipes:Q", scale=escala_x_faixa),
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
        .properties(title="Distribuição das Equipes por Faixa da Meta", height=300)
        .configure_axis(labelLimit=180)
    )

    # 3. Curva/Barras de TODAS as Equipes Ranqueadas (1º ao último) vs Linha de 100%
    max_pct = max(float(df_equipes["percentual_atingido"].max()), 115.0)
    escala_y_pct = alt.Scale(domain=[0, round(max_pct * 1.08, 0)])

    eh_fat = spec.metadados.get("tipo_meta") == "faturamento"
    tooltip_todas = [
        alt.Tooltip("posicao:Q", title="Posição"),
        alt.Tooltip("equipe:N", title="Equipe"),
        alt.Tooltip("tipo_veiculo:N", title="Veículo"),
        alt.Tooltip(
            "valor_total:Q" if eh_fat else "os_realizadas:Q",
            title="Faturamento (R$)" if eh_fat else "OS Concluídas",
            format=",.2f" if eh_fat else ",",
        ),
        alt.Tooltip("meta:Q", title="Meta (R$)" if eh_fat else "Meta", format=",.2f" if eh_fat else ","),
        alt.Tooltip("percentual_atingido:Q", title="% Atingido", format=".1f"),
        alt.Tooltip("saldo_faltante:Q", title="Faltante (R$)" if eh_fat else "Faltante", format=",.2f" if eh_fat else ","),
        alt.Tooltip("excedente:Q", title="Excedente (R$)" if eh_fat else "Excedente", format=",.2f" if eh_fat else ","),
    ]
    barras_todas = (
        alt.Chart(df_equipes)
        .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
        .encode(
            x=alt.X(
                "posicao:O",
                title=f"Todas as {total_eq} Equipes (ordenadas da maior para a menor — passe o mouse para inspecionar)",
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
            tooltip=tooltip_todas,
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

    todas_equipes = alt.layer(barras_todas, linha_meta, rotulo_meta).properties(
        title=f"Visão Completa de Todas as {total_eq} Equipes — Ciclo {spec.metadados['ciclo']}",
        height=320,
    )

    return {
        "rosca": rosca,
        "faixas": faixas,
        "todas_equipes": todas_equipes,
    }


def _calcular_dominio_numerico(
    valores: pd.Series,
    *,
    incluir_zero: bool = True,
    margem: float = 0.24,
) -> list[float]:
    """Calcula domínio numérico com folga para rótulos, suportando valores negativos e zeros."""
    vals = pd.to_numeric(valores, errors="coerce").dropna()
    if vals.empty:
        return [0.0, 1.0]
    vmin = float(vals.min())
    vmax = float(vals.max())
    lo = min(0.0, vmin) if incluir_zero else vmin
    hi = max(0.0, vmax) if incluir_zero else vmax
    span = max(hi - lo, abs(hi), abs(lo), 1.0)
    pad = span * margem

    if lo < 0 or not incluir_zero:
        lo -= pad
    if hi > 0 or not incluir_zero:
        hi += pad
    if lo == hi:
        lo -= 1.0
        hi += 1.0
    return [round(lo, 4), round(hi, 4)]


def _construir_grafico_dinamico(spec: EspecificacaoGrafico) -> alt.Chart | alt.LayerChart:
    """Renderiza gráfico Altair/Vega-Lite dinâmico (`barras`, `barras_horizontais`, `linhas`, `dispersao`)."""
    meta = spec.metadados
    tipo_graf = str(meta.get("tipo_grafico") or "barras")
    col_x = str(meta["coluna_x"])
    col_y = str(meta["coluna_y"])
    col_cor = meta.get("coluna_cor")
    col_rotulo = meta.get("coluna_rotulo")
    titulo_x = str(meta.get("titulo_x") or col_x)
    titulo_y = str(meta.get("titulo_y") or col_y)
    formato_y = str(meta.get("formato_y") or "numero")
    formato_x = str(meta.get("formato_x") or "auto")

    df_orig = pd.DataFrame(spec.dados)
    if df_orig.empty:
        raise ValueError("Especificação de gráfico dinâmico sem dados.")

    # Usa aliases internos seguros (`_x`, `_y`, `_cor`, `_rotulo`, `_txt`) para blindar contra
    # nomes de coluna SQL contendo pontos, espaços ou caracteres especiais do Vega-Lite.
    df_plot = pd.DataFrame()
    if tipo_graf == "dispersao":
        df_plot["_x"] = pd.to_numeric(df_orig[col_x], errors="coerce")
    else:
        df_plot["_x"] = df_orig[col_x].astype(str)
    df_plot["_y"] = pd.to_numeric(df_orig[col_y], errors="coerce")
    df_plot["_txt"] = df_plot["_y"].map(lambda v: _formatar_valor_dinamico(float(v), formato_y))

    if col_cor:
        df_plot["_cor"] = df_orig[col_cor].fillna("(Vazio)").astype(str)
    if col_rotulo:
        df_plot["_rotulo"] = df_orig[col_rotulo].fillna("").astype(str)

    # Colunas extras do SQL entram no tooltip com aliases internos seguros
    colunas_usadas = {col_x, col_y}
    if col_cor:
        colunas_usadas.add(col_cor)
    if col_rotulo:
        colunas_usadas.add(col_rotulo)

    extras_tooltip: list[alt.Tooltip] = []
    idx_extra = 0
    for col_extra in df_orig.columns:
        if col_extra in colunas_usadas or idx_extra >= 4:
            continue
        alias_e = f"_extra_{idx_extra}"
        df_plot[alias_e] = df_orig[col_extra]
        if pd.api.types.is_numeric_dtype(df_orig[col_extra]):
            extras_tooltip.append(alt.Tooltip(f"{alias_e}:Q", title=str(col_extra), format=",.2f"))
        else:
            extras_tooltip.append(alt.Tooltip(f"{alias_e}:N", title=str(col_extra)))
        idx_extra += 1

    tooltips: list[alt.Tooltip] = []
    if col_rotulo:
        tooltips.append(alt.Tooltip("_rotulo:N", title=str(col_rotulo)))
    if tipo_graf == "dispersao":
        fmt_x_eff = formato_x if formato_x != "auto" else "decimal"
        tooltips.append(alt.Tooltip("_x:Q", title=titulo_x, format=_tooltip_format_altair(fmt_x_eff)))
    else:
        tooltips.append(alt.Tooltip("_x:N", title=titulo_x))
    tooltips.append(alt.Tooltip("_y:Q", title=titulo_y, format=_tooltip_format_altair(formato_y)))
    if col_cor:
        tooltips.append(alt.Tooltip("_cor:N", title=str(col_cor)))
    tooltips.extend(extras_tooltip)

    tem_negativos = bool((df_plot["_y"] < 0).any())
    tem_positivos = bool((df_plot["_y"] > 0).any())
    cruza_zero = tem_negativos and tem_positivos

    # 1. Dispersão (Scatter Plot: X quantitativo x Y quantitativo)
    if tipo_graf == "dispersao":
        dom_x = _calcular_dominio_numerico(df_plot["_x"], incluir_zero=False, margem=0.10)
        dom_y = _calcular_dominio_numerico(df_plot["_y"], incluir_zero=False, margem=0.12)
        enc_pts: dict[str, Any] = {
            "x": alt.X("_x:Q", title=titulo_x, scale=alt.Scale(domain=dom_x, zero=False)),
            "y": alt.Y("_y:Q", title=titulo_y, scale=alt.Scale(domain=dom_y, zero=False)),
            "tooltip": tooltips,
        }
        if col_cor:
            enc_pts["color"] = alt.Color(
                "_cor:N",
                title=str(col_cor),
                legend=alt.Legend(orient="top"),
            )
            pontos = alt.Chart(df_plot).mark_circle(size=90, opacity=0.82).encode(**enc_pts)
        else:
            pontos = alt.Chart(df_plot).mark_circle(size=90, opacity=0.82, color="#3b82f6").encode(
                **enc_pts
            )

        camadas: list[alt.Chart] = [pontos]
        if col_rotulo and len(df_plot) <= 20:
            rotulos = (
                alt.Chart(df_plot)
                .mark_text(align="left", dx=7, dy=-4, fontSize=10, color="#cbd5e1")
                .encode(
                    x=alt.X("_x:Q", scale=alt.Scale(domain=dom_x, zero=False)),
                    y=alt.Y("_y:Q", scale=alt.Scale(domain=dom_y, zero=False)),
                    text="_rotulo:N",
                )
            )
            camadas.append(rotulos)
        else:
            # Adiciona linha sutil de mediana em Y para referência visual executiva
            med_y = float(df_plot["_y"].median())
            regra_med = (
                alt.Chart(pd.DataFrame([{"med_y": med_y, "ref": f"Mediana {titulo_y}: {_formatar_valor_dinamico(med_y, formato_y)}"}]))
                .mark_rule(strokeDash=[5, 4], strokeWidth=1.5, color="#f59e0b", opacity=0.7)
                .encode(y="med_y:Q", tooltip=[alt.Tooltip("ref:N", title="Referência")])
            )
            camadas.append(regra_med)

        return alt.layer(*camadas).properties(title=spec.titulo, height=400).interactive()

    # Preserva a ordem exata retornada pela query SQL
    ordem_x = list(dict.fromkeys(df_plot["_x"].tolist()))
    dom_y = _calcular_dominio_numerico(df_plot["_y"], incluir_zero=True, margem=0.22)

    # 2. Linhas (Série única ou multi-séries via `coluna_cor`)
    if tipo_graf == "linhas":
        enc_linha: dict[str, Any] = {
            "x": alt.X("_x:N", sort=ordem_x, title=titulo_x, axis=alt.Axis(labelAngle=-25)),
            "y": alt.Y("_y:Q", title=titulo_y, scale=alt.Scale(domain=dom_y)),
        }
        enc_ponto: dict[str, Any] = {
            "x": alt.X("_x:N", sort=ordem_x),
            "y": alt.Y("_y:Q", scale=alt.Scale(domain=dom_y)),
            "tooltip": tooltips,
        }
        if col_cor:
            cor_enc = alt.Color("_cor:N", title=str(col_cor), legend=alt.Legend(orient="top"))
            enc_linha["color"] = cor_enc
            enc_ponto["color"] = cor_enc
            linha = alt.Chart(df_plot).mark_line(strokeWidth=2.5).encode(**enc_linha)
            pontos = alt.Chart(df_plot).mark_circle(size=75).encode(**enc_ponto)
        else:
            linha = alt.Chart(df_plot).mark_line(strokeWidth=2.5, color="#3b82f6").encode(**enc_linha)
            pontos = alt.Chart(df_plot).mark_circle(size=75, color="#60a5fa").encode(**enc_ponto)

        camadas_l: list[alt.Chart] = [linha, pontos]
        if cruza_zero:
            camadas_l.append(
                alt.Chart(pd.DataFrame([{"z": 0.0}]))
                .mark_rule(color="#94a3b8", strokeDash=[4, 4], strokeWidth=1.2)
                .encode(y="z:Q")
            )
        if not col_cor and len(df_plot) <= 20:
            rotulos = (
                alt.Chart(df_plot)
                .mark_text(dy=-10, fontSize=11, fontWeight="bold", color="#60a5fa")
                .encode(
                    x=alt.X("_x:N", sort=ordem_x),
                    y=alt.Y("_y:Q", scale=alt.Scale(domain=dom_y)),
                    text="_txt:N",
                )
            )
            camadas_l.append(rotulos)

        return (
            alt.layer(*camadas_l)
            .properties(title=spec.titulo, height=380)
            .configure_axis(labelLimit=220)
        )

    # 3. Barras Horizontais
    if tipo_graf == "barras_horizontais":
        altura = _altura_barras_horizontais(len(ordem_x))
        eh_agrupado = bool(col_cor and df_plot["_x"].duplicated().any())
        escala_x = alt.Scale(domain=dom_y)

        enc_bh: dict[str, Any] = {
            "y": alt.Y("_x:N", sort=ordem_x, title=titulo_x),
            "x": alt.X("_y:Q", title=titulo_y, scale=escala_x),
            "tooltip": tooltips,
        }
        if col_cor:
            enc_bh["color"] = alt.Color("_cor:N", title=str(col_cor), legend=alt.Legend(orient="top"))
            if eh_agrupado:
                enc_bh["yOffset"] = alt.YOffset("_cor:N")
            barras_h = alt.Chart(df_plot).mark_bar(cornerRadiusEnd=4).encode(**enc_bh)
        else:
            barras_h = alt.Chart(df_plot).mark_bar(cornerRadiusEnd=4, color="#3b82f6").encode(**enc_bh)

        camadas_bh: list[alt.Chart] = [barras_h]
        if cruza_zero or tem_negativos:
            camadas_bh.append(
                alt.Chart(pd.DataFrame([{"z": 0.0}]))
                .mark_rule(color="#94a3b8", strokeWidth=1.4)
                .encode(x="z:Q")
            )

        if not eh_agrupado and len(df_plot) <= 30:
            df_pos = df_plot[df_plot["_y"] >= 0]
            df_neg = df_plot[df_plot["_y"] < 0]
            if not df_pos.empty:
                camadas_bh.append(
                    alt.Chart(df_pos)
                    .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color="#60a5fa")
                    .encode(
                        y=alt.Y("_x:N", sort=ordem_x),
                        x=alt.X("_y:Q", scale=escala_x),
                        text="_txt:N",
                    )
                )
            if not df_neg.empty:
                camadas_bh.append(
                    alt.Chart(df_neg)
                    .mark_text(align="right", baseline="middle", dx=-6, fontSize=11, fontWeight="bold", color="#f87171")
                    .encode(
                        y=alt.Y("_x:N", sort=ordem_x),
                        x=alt.X("_y:Q", scale=escala_x),
                        text="_txt:N",
                    )
                )

        return (
            alt.layer(*camadas_bh)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=260)
        )

    # 4. Barras Verticais (padrão `barras`)
    eh_agrupado = bool(col_cor and df_plot["_x"].duplicated().any())
    escala_y = alt.Scale(domain=dom_y)
    angulo_x = -25 if (len(ordem_x) > 5 or any(len(lbl) > 12 for lbl in ordem_x)) else 0

    enc_bv: dict[str, Any] = {
        "x": alt.X("_x:N", sort=ordem_x, title=titulo_x, axis=alt.Axis(labelAngle=angulo_x)),
        "y": alt.Y("_y:Q", title=titulo_y, scale=escala_y),
        "tooltip": tooltips,
    }
    if col_cor:
        enc_bv["color"] = alt.Color("_cor:N", title=str(col_cor), legend=alt.Legend(orient="top"))
        if eh_agrupado:
            enc_bv["xOffset"] = alt.XOffset("_cor:N")
        barras_v = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
            .encode(**enc_bv)
        )
    else:
        barras_v = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, color="#3b82f6")
            .encode(**enc_bv)
        )

    camadas_bv: list[alt.Chart] = [barras_v]
    if cruza_zero or tem_negativos:
        camadas_bv.append(
            alt.Chart(pd.DataFrame([{"z": 0.0}]))
            .mark_rule(color="#94a3b8", strokeWidth=1.4)
            .encode(y="z:Q")
        )

    if not eh_agrupado and len(df_plot) <= 25:
        df_pos = df_plot[df_plot["_y"] >= 0]
        df_neg = df_plot[df_plot["_y"] < 0]
        if not df_pos.empty:
            camadas_bv.append(
                alt.Chart(df_pos)
                .mark_text(dy=-8, fontSize=11, fontWeight="bold", color="#60a5fa")
                .encode(
                    x=alt.X("_x:N", sort=ordem_x),
                    y=alt.Y("_y:Q", scale=escala_y),
                    text="_txt:N",
                )
            )
        if not df_neg.empty:
            camadas_bv.append(
                alt.Chart(df_neg)
                .mark_text(dy=12, fontSize=11, fontWeight="bold", color="#f87171")
                .encode(
                    x=alt.X("_x:N", sort=ordem_x),
                    y=alt.Y("_y:Q", scale=escala_y),
                    text="_txt:N",
                )
            )

    return (
        alt.layer(*camadas_bv)
        .properties(title=spec.titulo, height=380)
        .configure_axis(labelLimit=220)
    )


def construir_grafico_altair(spec: EspecificacaoGrafico) -> alt.Chart | alt.LayerChart:
    """Constrói o objeto Altair/Vega-Lite interativo a partir de uma EspecificacaoGrafico."""
    df_plot = pd.DataFrame(spec.dados)
    if df_plot.empty:
        raise ValueError("Especificação de gráfico sem dados para renderizar.")

    if spec.tipo == "dinamico":
        return _construir_grafico_dinamico(spec)

    if spec.tipo == "comparativo_ciclos":
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_equipes = df_plot["equipe"].tolist()
        dom_x = _calcular_dominio_numerico(df_plot["delta"], incluir_zero=True, margem=0.30)
        escala_x = alt.Scale(domain=dom_x)
        metrica = str(spec.metadados.get("metrica") or "producao")
        rotulo_m = str(spec.metadados.get("rotulo_metrica") or "Produção (OS)")
        c_base = str(spec.metadados.get("ciclo_base") or "Base")
        c_comp = str(spec.metadados.get("ciclo_comparado") or "Comparado")
        fmt_val = ",.2f" if metrica == "faturamento" else ","

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes, title="Equipe"),
                x=alt.X("delta:Q", title=f"Variação de {rotulo_m} ({c_base} → {c_comp})", scale=escala_x),
                color=alt.Color(
                    "direcao:N",
                    title="Tendência",
                    scale=alt.Scale(domain=["Alta", "Queda"], range=["#22c55e", "#ef4444"]),
                    legend=alt.Legend(orient="top"),
                ),
                tooltip=[
                    alt.Tooltip("equipe:N", title="Equipe"),
                    alt.Tooltip("tipo_veiculo:N", title="Veículo"),
                    alt.Tooltip("valor_base:Q", title=f"{c_base}", format=fmt_val),
                    alt.Tooltip("valor_comparado:Q", title=f"{c_comp}", format=fmt_val),
                    alt.Tooltip("delta:Q", title="Variação", format=fmt_val),
                    alt.Tooltip("variacao_pct:Q", title="Variação (%)", format=".1f"),
                    alt.Tooltip("dias_base:Q", title=f"Dias ({c_base})"),
                    alt.Tooltip("dias_comparado:Q", title=f"Dias ({c_comp})"),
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
                .encode(
                    y=alt.Y("equipe:N", sort=ordem_equipes),
                    x=alt.X("delta:Q", scale=escala_x),
                    text="rotulo:N",
                )
            )
        if not df_neg.empty:
            camadas_comp.append(
                alt.Chart(df_neg)
                .mark_text(align="right", baseline="middle", dx=-6, fontSize=11, fontWeight="bold", color="#f87171")
                .encode(
                    y=alt.Y("equipe:N", sort=ordem_equipes),
                    x=alt.X("delta:Q", scale=escala_x),
                    text="rotulo:N",
                )
            )
        return (
            alt.layer(*camadas_comp)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=240)
        )

    if spec.tipo == "metas_equipes":
        if spec.metadados.get("modo_visual") == "panorama_completo":
            return construir_paineis_metas(spec)["todas_equipes"]

        eh_fat = spec.metadados.get("tipo_meta") == "faturamento"
        campo_x = "valor_total" if (eh_fat and "valor_total" in df_plot.columns) else "os_realizadas"
        titulo_x = "Faturamento (R$)" if eh_fat else "OS Concluídas"
        fmt_x = ",.2f" if eh_fat else ","
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_equipes = df_plot["equipe"].tolist()
        max_valor = max(
            float(df_plot[campo_x].max()),
            float(spec.metadados.get("meta_moto", 0)) if spec.metadados.get("tem_moto") else 0.0,
            float(spec.metadados.get("meta_carro", 0)) if spec.metadados.get("tem_carro") else 0.0,
            1.0,
        )
        escala_x = alt.Scale(domain=[0, round(max_valor * 1.25, 2) + 1])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes, title="Equipe"),
                x=alt.X(f"{campo_x}:Q", title=titulo_x, scale=escala_x),
                color=alt.Color(
                    "status_meta:N",
                    title="Situação",
                    scale=alt.Scale(
                        domain=["Bateu a meta", "Abaixo da meta"],
                        range=["#22c55e", "#ef4444"],
                    ),
                ),
                tooltip=[
                    alt.Tooltip("equipe:N", title="Equipe"),
                    alt.Tooltip("tipo_veiculo:N", title="Veículo"),
                    alt.Tooltip(f"{campo_x}:Q", title=titulo_x, format=fmt_x),
                    alt.Tooltip("meta:Q", title="Meta (R$)" if eh_fat else "Meta", format=fmt_x),
                    alt.Tooltip("percentual_atingido:Q", title="% Atingido", format=".1f"),
                    alt.Tooltip("saldo_faltante:Q", title="Faltante (R$)" if eh_fat else "Faltante", format=fmt_x),
                    alt.Tooltip("excedente:Q", title="Excedente (R$)" if eh_fat else "Excedente", format=fmt_x),
                ],
            )
        )

        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes),
                x=alt.X(f"{campo_x}:Q", scale=escala_x),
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

        regras_meta = []
        if spec.metadados.get("tem_moto"):
            regras_meta.append({"valor": float(spec.metadados["meta_moto"]), "label": "Meta Moto"})
        if spec.metadados.get("tem_carro"):
            regras_meta.append({"valor": float(spec.metadados["meta_carro"]), "label": "Meta Carro"})

        if regras_meta:
            df_regras = pd.DataFrame(regras_meta)
            linhas = (
                alt.Chart(df_regras)
                .mark_rule(strokeDash=[6, 4], strokeWidth=2, color="#f59e0b")
                .encode(
                    x="valor:Q",
                    tooltip=[
                        alt.Tooltip("label:N", title="Referência"),
                        alt.Tooltip("valor:Q", title="Meta (R$)" if eh_fat else "Meta (OS)", format=fmt_x),
                    ],
                )
            )
            camadas.append(linhas)

        return (
            alt.layer(*camadas)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=220)
        )

    if spec.tipo == "os_por_ciclo":
        max_valor = max(int(df_plot["os_realizadas"].max()), 1)
        escala_y = alt.Scale(domain=[0, int(max_valor * 1.18) + 1])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5, color="#3b82f6")
            .encode(
                x=alt.X("ciclo:N", sort=None, title="Ciclo", axis=alt.Axis(labelAngle=-25)),
                y=alt.Y("os_realizadas:Q", title="OS Concluídas", scale=escala_y),
                tooltip=[
                    alt.Tooltip("ciclo:N", title="Ciclo"),
                    alt.Tooltip("os_realizadas:Q", title="OS Contabilizadas", format=","),
                    alt.Tooltip("os_realizadas_unicas:Q", title="OS Únicas", format=","),
                    alt.Tooltip("linhas_concluidas:Q", title="Linhas Concluídas", format=","),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(dy=-8, fontSize=11, fontWeight="bold", color="#60a5fa")
            .encode(
                x=alt.X("ciclo:N", sort=None),
                y=alt.Y("os_realizadas:Q", scale=escala_y),
                text="rotulo:N",
            )
        )
        return alt.layer(barras, rotulos).properties(title=spec.titulo, height=360)

    if spec.tipo == "faturamento_por_ciclo":
        max_valor = max(float(df_plot["valor_total"].max()), 1.0)
        escala_y = alt.Scale(domain=[0, round(max_valor * 1.2, 2)])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5, color="#10b981")
            .encode(
                x=alt.X("ciclo:N", sort=None, title="Ciclo", axis=alt.Axis(labelAngle=-25)),
                y=alt.Y("valor_total:Q", title="Faturamento (R$)", scale=escala_y),
                tooltip=[
                    alt.Tooltip("ciclo:N", title="Ciclo"),
                    alt.Tooltip("valor_total:Q", title="Faturamento (R$)", format=",.2f"),
                    alt.Tooltip("os_realizadas:Q", title="OS Concluídas", format=","),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(dy=-8, fontSize=11, fontWeight="bold", color="#34d399")
            .encode(
                x=alt.X("ciclo:N", sort=None),
                y=alt.Y("valor_total:Q", scale=escala_y),
                text="rotulo:N",
            )
        )
        return alt.layer(barras, rotulos).properties(title=spec.titulo, height=360)

    if spec.tipo == "faturamento_por_servico":
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_cat = df_plot["categoria"].tolist()
        max_valor = max(float(df_plot["valor_total"].max()), 1.0)
        escala_x = alt.Scale(domain=[0, round(max_valor * 1.32, 2)])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4, color="#10b981")
            .encode(
                y=alt.Y("categoria:N", sort=ordem_cat, title="Serviço"),
                x=alt.X("valor_total:Q", title="Faturamento (R$)", scale=escala_x),
                tooltip=[
                    alt.Tooltip("categoria:N", title="Serviço"),
                    alt.Tooltip("valor_total:Q", title="Faturamento (R$)", format=",.2f"),
                    alt.Tooltip("quantidade:Q", title="Registros", format=","),
                    alt.Tooltip("percentual:Q", title="Participação (%)", format=".1f"),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color="#34d399")
            .encode(
                y=alt.Y("categoria:N", sort=ordem_cat),
                x=alt.X("valor_total:Q", scale=escala_x),
                text="rotulo:N",
            )
        )
        return (
            alt.layer(barras, rotulos)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=280)
        )

    if spec.tipo == "status_atividades":
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_status = df_plot["status"].tolist()
        max_valor = max(int(df_plot["quantidade"].max()), 1)
        escala_x = alt.Scale(domain=[0, int(max_valor * 1.28) + 1])

        cores_status = {
            "Concluído": "#22c55e",
            "Não Concluído": "#f59e0b",
            "Cancelado": "#ef4444",
            "Pendente": "#94a3b8",
            "Em rota": "#3b82f6",
            "Iniciado": "#06b6d4",
        }
        paleta = [cores_status.get(st_nome, "#a78bfa") for st_nome in ordem_status]

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("status:N", sort=ordem_status, title="Status"),
                x=alt.X("quantidade:Q", title="Registros", scale=escala_x),
                color=alt.Color(
                    "status:N",
                    legend=None,
                    scale=alt.Scale(domain=ordem_status, range=paleta),
                ),
                tooltip=[
                    alt.Tooltip("status:N", title="Status"),
                    alt.Tooltip("quantidade:Q", title="Registros", format=","),
                    alt.Tooltip("percentual:Q", title="Participação (%)", format=".2f"),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
            .encode(
                y=alt.Y("status:N", sort=ordem_status),
                x=alt.X("quantidade:Q", scale=escala_x),
                text="rotulo:N",
                color=alt.Color(
                    "status:N",
                    legend=None,
                    scale=alt.Scale(domain=ordem_status, range=paleta),
                ),
            )
        )
        return (
            alt.layer(barras, rotulos)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=220)
        )

    if spec.tipo == "ranking_equipes":
        altura = _altura_barras_horizontais(len(df_plot))
        ordem_equipes = df_plot["equipe"].tolist()
        max_valor = max(int(df_plot["os_realizadas"].max()), 1)
        escala_x = alt.Scale(domain=[0, int(max_valor * 1.2) + 1])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4, color="#3b82f6")
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes, title="Equipe"),
                x=alt.X("os_realizadas:Q", title="OS Concluídas", scale=escala_x),
                tooltip=[
                    alt.Tooltip("equipe:N", title="Equipe"),
                    alt.Tooltip("os_realizadas:Q", title="OS Contabilizadas", format=","),
                    alt.Tooltip("os_realizadas_unicas:Q", title="OS Únicas", format=","),
                    alt.Tooltip("linhas_concluidas:Q", title="Linhas Concluídas", format=","),
                ],
            )
        )
        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color="#60a5fa")
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes),
                x=alt.X("os_realizadas:Q", scale=escala_x),
                text="rotulo:N",
            )
        )
        return (
            alt.layer(barras, rotulos)
            .properties(title=spec.titulo, height=altura)
            .configure_axis(labelLimit=220)
        )

    # motivos_nao_execucao ou producao_por_dimensao
    altura = _altura_barras_horizontais(len(df_plot))
    ordem_cat = df_plot["categoria"].tolist()
    max_valor = max(int(df_plot["quantidade"].max()), 1)
    escala_x = alt.Scale(domain=[0, int(max_valor * 1.28) + 1])
    cor_barra = "#f97316" if spec.tipo == "motivos_nao_execucao" else "#06b6d4"
    cor_texto = "#fb923c" if spec.tipo == "motivos_nao_execucao" else "#22d3ee"
    titulo_eixo_y = spec.metadados.get("rotulo_dim", "Categoria")
    titulo_eixo_x = (
        "Ocorrências" if spec.tipo == "motivos_nao_execucao" else "OS Concluídas"
    )

    barras = (
        alt.Chart(df_plot)
        .mark_bar(cornerRadiusEnd=4, color=cor_barra)
        .encode(
            y=alt.Y("categoria:N", sort=ordem_cat, title=titulo_eixo_y),
            x=alt.X("quantidade:Q", title=titulo_eixo_x, scale=escala_x),
            tooltip=[
                alt.Tooltip("categoria:N", title=titulo_eixo_y),
                alt.Tooltip("quantidade:Q", title=titulo_eixo_x, format=","),
                alt.Tooltip("percentual:Q", title="Participação (%)", format=".2f"),
            ],
        )
    )
    rotulos = (
        alt.Chart(df_plot)
        .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold", color=cor_texto)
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
