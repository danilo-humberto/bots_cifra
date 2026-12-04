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

from banco import (
    agrupar_por_dimensao_banco,
    avaliar_metas_banco,
    consultar_faturamento_banco,
    contar_os_ciclo_banco,
    os_por_ciclo_banco,
    ranking_equipes_banco,
    resumo_banco,
)
from config import MODO_CONTAGEM_UNICA, VEICULO_PADRAO
from dados import (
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
)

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
    texto = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def _classificar_faixa_atingimento(percentual: float, os_realizadas: int) -> str:
    """Classifica o percentual atingido em faixas gerenciais acionáveis."""
    if os_realizadas <= 0 or percentual <= 0:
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

        # Garante ordenação consistente: maior % atingido -> maior OS -> nome da equipe
        combinado.sort(key=lambda x: (-x["percentual_atingido"], -x["os_realizadas"], x["equipe"]))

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
                "meta": int(item["meta"]),
                "percentual_atingido": float(item["percentual_atingido"]),
                "status_meta": "Bateu a meta" if item["bateu_meta"] else "Abaixo da meta",
                "faixa": _classificar_faixa_atingimento(
                    float(item["percentual_atingido"]),
                    int(item["os_realizadas"]),
                ),
                "saldo_faltante": int(item["saldo_faltante"]),
                "excedente": int(item["excedente"]),
                "rotulo": f"{_formatar_numero(item['os_realizadas'])} ({item['percentual_atingido']:.1f}%)",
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
                exemplos_faixas[faixa].append(f"{d['equipe']} ({d['os_realizadas']})")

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
        if usar_panorama_completo:
            subtitulo = (
                f"Ciclo {res['ciclo']} | 100% das {total_recorte} equipe(s) representadas "
                f"({total_bateram} bateram | {total_abaixo} abaixo) | "
                f"Critério: {criterio_txt} | Metas: Moto={res['metas_aplicadas']['Moto']}, "
                f"Carro={res['metas_aplicadas']['Carro']}"
            )
            titulo = f"Panorama Completo de Metas — Ciclo {res['ciclo']}"
        else:
            subtitulo = (
                f"Ciclo {res['ciclo']} | {len(recorte)} de {len(combinado)} equipe(s) ({rotulo_filtro}) | "
                f"Critério: {criterio_txt} | Metas: Moto={res['metas_aplicadas']['Moto']}, "
                f"Carro={res['metas_aplicadas']['Carro']}"
            )
            titulo = f"Desempenho vs. Meta por Equipe — Ciclo {res['ciclo']}"

        spec = EspecificacaoGrafico(
            tipo="metas_equipes",
            titulo=titulo,
            subtitulo=subtitulo,
            dados=dados_chart,
            metadados={
                "ciclo": res["ciclo"],
                "modo_visual": "panorama_completo" if usar_panorama_completo else "barras_detalhadas",
                "total_equipes": total_recorte,
                "total_bateram_meta": total_bateram,
                "total_nao_bateram_meta": total_abaixo,
                "dados_proporcao": dados_proporcao,
                "dados_faixas": dados_faixas,
                "meta_moto": int(res["metas_aplicadas"]["Moto"]),
                "meta_carro": int(res["metas_aplicadas"]["Carro"]),
                "tem_moto": "Moto" in veiculos_presentes,
                "tem_carro": "Carro" in veiculos_presentes,
            },
        )
        payload_llm = {
            "gerado": True,
            "tipo": "metas_equipes",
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

    # 6. Produção por Dimensão (cidade, bairro, tipo_atividade, origem)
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
            tooltip=[
                alt.Tooltip("posicao:Q", title="Posição"),
                alt.Tooltip("equipe:N", title="Equipe"),
                alt.Tooltip("tipo_veiculo:N", title="Veículo"),
                alt.Tooltip("os_realizadas:Q", title="OS Concluídas", format=","),
                alt.Tooltip("meta:Q", title="Meta", format=","),
                alt.Tooltip("percentual_atingido:Q", title="% Atingido", format=".1f"),
                alt.Tooltip("saldo_faltante:Q", title="Faltante", format=","),
                alt.Tooltip("excedente:Q", title="Excedente", format=","),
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

    todas_equipes = alt.layer(barras_todas, linha_meta, rotulo_meta).properties(
        title=f"Visão Completa de Todas as {total_eq} Equipes — Ciclo {spec.metadados['ciclo']}",
        height=320,
    )

    return {
        "rosca": rosca,
        "faixas": faixas,
        "todas_equipes": todas_equipes,
    }


def construir_grafico_altair(spec: EspecificacaoGrafico) -> alt.Chart | alt.LayerChart:
    """Constrói o objeto Altair/Vega-Lite interativo a partir de uma EspecificacaoGrafico."""
    df_plot = pd.DataFrame(spec.dados)
    if df_plot.empty:
        raise ValueError("Especificação de gráfico sem dados para renderizar.")

    if spec.tipo == "metas_equipes":
        if spec.metadados.get("modo_visual") == "panorama_completo":
            return construir_paineis_metas(spec)["todas_equipes"]

        altura = _altura_barras_horizontais(len(df_plot))
        ordem_equipes = df_plot["equipe"].tolist()
        max_valor = max(
            int(df_plot["os_realizadas"].max()),
            int(spec.metadados.get("meta_moto", 0)) if spec.metadados.get("tem_moto") else 0,
            int(spec.metadados.get("meta_carro", 0)) if spec.metadados.get("tem_carro") else 0,
            1,
        )
        escala_x = alt.Scale(domain=[0, int(max_valor * 1.25) + 1])

        barras = (
            alt.Chart(df_plot)
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes, title="Equipe"),
                x=alt.X("os_realizadas:Q", title="OS Concluídas", scale=escala_x),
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
                    alt.Tooltip("os_realizadas:Q", title="OS Concluídas", format=","),
                    alt.Tooltip("meta:Q", title="Meta", format=","),
                    alt.Tooltip("percentual_atingido:Q", title="% Atingido", format=".1f"),
                    alt.Tooltip("saldo_faltante:Q", title="Faltante", format=","),
                    alt.Tooltip("excedente:Q", title="Excedente", format=","),
                ],
            )
        )

        rotulos = (
            alt.Chart(df_plot)
            .mark_text(align="left", baseline="middle", dx=6, fontSize=11, fontWeight="bold")
            .encode(
                y=alt.Y("equipe:N", sort=ordem_equipes),
                x=alt.X("os_realizadas:Q", scale=escala_x),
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
            regras_meta.append({"valor": int(spec.metadados["meta_moto"]), "label": "Meta Moto"})
        if spec.metadados.get("tem_carro"):
            regras_meta.append({"valor": int(spec.metadados["meta_carro"]), "label": "Meta Carro"})

        if regras_meta:
            df_regras = pd.DataFrame(regras_meta)
            linhas = (
                alt.Chart(df_regras)
                .mark_rule(strokeDash=[6, 4], strokeWidth=2, color="#f59e0b")
                .encode(
                    x="valor:Q",
                    tooltip=[
                        alt.Tooltip("label:N", title="Referência"),
                        alt.Tooltip("valor:Q", title="Meta (OS)", format=","),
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
