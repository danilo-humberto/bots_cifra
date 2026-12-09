"""Geradores de resumo para WhatsApp, CSV e relatórios PDF (Mobile 120x215mm e A4 Paisagem) para FTE & Recadastro.

Todos os relatórios consomem exclusivamente o payload agregado LGPD-safe produzido por
`banco_fte.consultar_painel_producao_fte(...)`, sem nunca expor CPF/CNPJ, nomes/contatos
de moradores, endereços, hidrômetros, `LIGACAO` ou coordenadas GPS.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from fpdf import FPDF

# Dimensões oficiais (mm)
PDF_MOBILE_LARGURA_MM: float = 120.0
PDF_MOBILE_ALTURA_MM: float = 215.0

# Paleta visual (RGB) alinhada ao PAINEL FTE - ATUALIZADO METRO.html
_COR_PRIMARIA = (6, 78, 59)        # Verde-esmeralda escuro (#064E3B)
_COR_SECUNDARIA = (15, 41, 66)     # Azul petróleo escuro (#0F2942)
_COR_ACENTO = (37, 99, 235)        # Azul Outros (#2563EB)
_COR_VENDAS = (21, 128, 61)        # Verde Vendas (#15803D)
_COR_AUSENTE = (217, 119, 6)       # Laranja Ausente (#D97706)
_COR_RECUSA = (185, 28, 28)        # Vermelho Recusa (#B91C1C)
_COR_FRAUDE = (124, 58, 237)       # Roxo Fraude (#7C3AED)
_COR_AMBAR = (180, 83, 9)          # Âmbar em andamento (#B45309)
_COR_TEXTO = (30, 41, 59)          # Slate 800
_COR_MUTED = (100, 116, 139)       # Slate 500
_COR_FUNDO_CARD = (241, 245, 249)  # Slate 100
_COR_FUNDO_REG = (226, 232, 240)   # Slate 200
_COR_FUNDO_EQ = (236, 253, 245)    # Emerald 50
_COR_BORDA = (203, 213, 225)       # Slate 300
_COR_ZEBRA = (248, 250, 252)       # Slate 50
_COR_BRANCO = (255, 255, 255)


def _fmt_int(valor: int | float) -> str:
    return f"{int(round(valor)):,}".replace(",", ".")


def _fmt_pct(valor: float | None) -> str:
    if valor is None:
        return "N/D"
    return f"{float(valor):.1f}%".replace(".", ",")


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
        "\u00a0": " ",
    }
    for origem, destino in substituicoes.items():
        s = s.replace(origem, destino)
    s = s.encode("latin-1", errors="ignore").decode("latin-1").strip()
    if max_len is not None and len(s) > max_len:
        s = s[: max(1, max_len - 3)].rstrip() + "..."
    return s


def _cor_progresso(pct_meta: float) -> tuple[int, int, int]:
    if pct_meta >= 100.0:
        return _COR_VENDAS
    if pct_meta >= 70.0:
        return _COR_AMBAR
    return _COR_RECUSA


def _resumo_filtros_texto_fte(
    dados_painel: dict[str, Any],
    filtros: dict[str, Any] | None,
) -> str:
    partes: list[str] = [f"Período: {dados_painel.get('periodo_label', 'Todo o período')}"]
    if not filtros:
        return " | ".join(partes)

    def _add(rotulo: str, lista: list[str] | None) -> None:
        if lista:
            if len(lista) <= 2:
                partes.append(f"{rotulo}: {', '.join(str(x) for x in lista)}")
            else:
                partes.append(f"{rotulo}: {lista[0]} +{len(lista) - 1}")

    _add("Arquivo", filtros.get("arquivos"))
    _add("Regional", filtros.get("regionais"))
    _add("Equipe", filtros.get("equipes"))
    _add("Classificação", filtros.get("classificacoes"))
    _add("Município", filtros.get("municipios"))
    if filtros.get("busca_agente"):
        partes.append(f"Busca: {filtros['busca_agente']}")
    if filtros.get("ocultar_zerados"):
        partes.append("Sem zerados")
    return " | ".join(partes)


# -----------------------------------------------------------------------------
# 1. Resumo Estruturado para WhatsApp
# -----------------------------------------------------------------------------
def gerar_resumo_whatsapp_fte(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
) -> str:
    """Gera texto estruturado pronto para colar nos grupos de coordenação do WhatsApp."""
    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []
    agentes = dados_painel.get("agentes") or []
    eq_unica = dados_painel.get("detalhes_equipe_unica")
    meta_ag = int(dados_painel.get("meta_por_agente", 50))
    fora_lista = dados_painel.get("agentes_fora_lista") or []
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")

    linhas: list[str] = [
        "📋 *RESUMO DE PRODUÇÃO & METAS — FTE & RECADASTRO*",
        f"📅 *{_resumo_filtros_texto_fte(dados_painel, filtros)}*",
        f"🎯 Meta individual: *{_fmt_int(meta_ag)}* visitas/agente",
        "",
        "📊 *INDICADORES CONSOLIDADOS*",
        f"• Total de Visitas: *{_fmt_int(kpis.get('total', 0))}*",
        (
            f"• 🟢 Vendas (Se Liga - Recadastro): *{_fmt_int(kpis.get('vendas', 0))}* "
            f"(Conv.: *{_fmt_pct(kpis.get('taxa_conversao_pct', 0.0))}*)"
        ),
        f"• 🟠 Ausente: *{_fmt_int(kpis.get('ausente', 0))}* ({_fmt_pct(kpis.get('pct_ausente', 0.0))})",
        f"• 🔴 Recusa: *{_fmt_int(kpis.get('recusa', 0))}* ({_fmt_pct(kpis.get('pct_recusa', 0.0))})",
        f"• 🟣 Fraude: *{_fmt_int(kpis.get('fraude', 0))}* ({_fmt_pct(kpis.get('pct_fraude', 0.0))})",
        f"• 🔵 Outros: *{_fmt_int(kpis.get('outros', 0))}* ({_fmt_pct(kpis.get('pct_outros', 0.0))})",
    ]

    if eq_unica is not None:
        status_meta = (
            "✅ META BATIDA"
            if eq_unica["bateu_meta"]
            else f"⚠️ Faltam {_fmt_int(eq_unica['saldo_meta'])} visitas"
        )
        linhas.extend(
            [
                "",
                f"👥 *EQUIPE: {eq_unica['equipe']}* ({eq_unica['regional']})",
                (
                    f"• Meta Proporcional: *{_fmt_int(eq_unica['total'])} / {_fmt_int(eq_unica['meta_equipe'])}* "
                    f"({_fmt_pct(eq_unica['pct_meta'])}) — {status_meta}"
                ),
                f"• Agentes na meta: *{eq_unica['agentes_bateram_meta']} de {eq_unica['agentes_cadastrados']}*",
                f"• Municípios: {eq_unica.get('municipios_str') or '—'}",
                "",
                "👤 *PRODUÇÃO POR AGENTE:*",
            ]
        )
        for ag in eq_unica.get("agentes") or []:
            selo = "✅" if ag["bateu_meta"] else "🔸"
            linhas.append(
                f"  {selo} *{ag['nome']}*: {_fmt_int(ag['total'])}/{_fmt_int(ag['meta'])} "
                f"({_fmt_pct(ag['pct_meta'])}) | Vendas: {_fmt_int(ag['vendas'])} ({_fmt_pct(ag['taxa_conversao_pct'])})"
            )

        top_ap = eq_unica.get("top_apontamentos") or []
        if top_ap:
            linhas.extend(["", "🏷️ *Principais Tipos de Apontamento:*"])
            for item in top_ap[:5]:
                linhas.append(f"  - {item['tipo_apontamento']}: {_fmt_int(item['qtd'])}")
    else:
        ag_cad = int(kpis.get("agentes_cadastrados", 0))
        ag_bat = int(kpis.get("agentes_bateram_meta", 0))
        linhas.append(
            f"• Agentes na Meta: *{ag_bat} de {ag_cad}* "
            f"(Meta geral: {_fmt_pct(kpis.get('pct_meta_geral', 0.0))})"
        )

        if regionais:
            linhas.extend(["", "🗺️ *QUEBRA POR REGIONAL*"])
            for reg in regionais:
                meta_txt = (
                    f" | Meta {_fmt_pct(reg['pct_meta'])}"
                    if not reg.get("eh_sem_cadastro")
                    else " | Sem cadastro"
                )
                linhas.append(
                    f"▸ *{reg['regional']}* ({reg['total_equipes']} eq. | {reg['agentes_bateram_meta']}/{reg['agentes_cadastrados']} na meta): "
                    f"*{_fmt_int(reg['total'])}* vis. | Vendas *{_fmt_int(reg['vendas'])}* ({_fmt_pct(reg['taxa_conversao_pct'])})"
                    f"{meta_txt}"
                )

        cadastrados = [a for a in agentes if a.get("agente_cadastrado", True)]
        if cadastrados:
            top_ag = sorted(cadastrados, key=lambda a: (-a["total"], -a["vendas"], a["nome"]))[:5]
            linhas.extend(["", "🏆 *TOP 5 AGENTES (PRODUÇÃO)*"])
            for idx, a in enumerate(top_ag, start=1):
                selo = "✅" if a["bateu_meta"] else "🔸"
                linhas.append(
                    f"{idx}. {selo} *{a['nome']}* ({a['equipe']}): "
                    f"{_fmt_int(a['total'])}/{_fmt_int(a['meta'])} ({_fmt_pct(a['pct_meta'])}) | "
                    f"Vendas: {_fmt_int(a['vendas'])}"
                )

            abaixo = [a for a in cadastrados if not a["bateu_meta"] and a["total"] > 0]
            if abaixo:
                criticos = sorted(abaixo, key=lambda a: (a["pct_meta"], -a["saldo_meta"], a["nome"]))[:5]
                linhas.extend(["", "🚨 *ATENÇÃO (ABAIXO DA META COM PRODUÇÃO)*"])
                for a in criticos:
                    linhas.append(
                        f"• *{a['nome']}* ({a['equipe']}): "
                        f"{_fmt_int(a['total'])}/{_fmt_int(a['meta'])} ({_fmt_pct(a['pct_meta'])}) — "
                        f"faltam {_fmt_int(a['saldo_meta'])}"
                    )

    if fora_lista:
        linhas.append("")
        linhas.append(
            f"⚠️ _Existem {len(fora_lista)} agente(s) fora da lista oficial aguardando vínculo/cadastro._"
        )

    linhas.extend(["", f"_Gerado via Bot Corte Sergipe (FTE & Recadastro) em {agora} • LGPD-safe_"])
    return "\n".join(linhas)


# -----------------------------------------------------------------------------
# 2. Exportação CSV Operacional (LGPD-Safe)
# -----------------------------------------------------------------------------
def gerar_csv_producao_fte(dados_painel: dict[str, Any]) -> bytes:
    """Gera CSV operacional (separador `;`, UTF-8 BOM) 100% LGPD-safe."""
    buf = io.StringIO()
    colunas = [
        "Regional",
        "Equipe",
        "Agente",
        "Cadastrado",
        "Vendas",
        "Ausente",
        "Recusa",
        "Fraude",
        "Outros",
        "Total",
        "Conversao_Pct",
        "Meta",
        "Progresso_Meta_Pct",
        "Saldo_Meta",
        "Status_Meta",
        "Dias_Trabalhados",
        "Media_Diaria",
        "Municipios_Atuacao",
    ]
    writer = csv.DictWriter(buf, fieldnames=colunas, delimiter=";", lineterminator="\n")
    writer.writeheader()

    for ag in dados_painel.get("agentes") or []:
        cadastrado = bool(ag.get("agente_cadastrado", True))
        if not cadastrado:
            status = "Fora da Lista"
        elif ag.get("bateu_meta"):
            status = "Bateu Meta"
        else:
            status = f"Faltam {int(ag.get('saldo_meta', 0))}"

        writer.writerow(
            {
                "Regional": ag.get("regional", ""),
                "Equipe": ag.get("equipe", ""),
                "Agente": ag.get("nome", ""),
                "Cadastrado": "Sim" if cadastrado else "Nao",
                "Vendas": int(ag.get("vendas", 0)),
                "Ausente": int(ag.get("ausente", 0)),
                "Recusa": int(ag.get("recusa", 0)),
                "Fraude": int(ag.get("fraude", 0)),
                "Outros": int(ag.get("outros", 0)),
                "Total": int(ag.get("total", 0)),
                "Conversao_Pct": str(ag.get("taxa_conversao_pct", 0.0)).replace(".", ","),
                "Meta": int(ag.get("meta", 0)),
                "Progresso_Meta_Pct": str(ag.get("pct_meta", 0.0)).replace(".", ","),
                "Saldo_Meta": int(ag.get("saldo_meta", 0)),
                "Status_Meta": status,
                "Dias_Trabalhados": int(ag.get("dias_trabalhados", 0)),
                "Media_Diaria": str(ag.get("media_diaria", 0.0)).replace(".", ","),
                "Municipios_Atuacao": ag.get("municipios_str", "—"),
            }
        )

    return buf.getvalue().encode("utf-8-sig")


# -----------------------------------------------------------------------------
# Helpers Visuais de PDF (fpdf2)
# -----------------------------------------------------------------------------
def _desenhar_barra_progresso(
    pdf: FPDF,
    x: float,
    y: float,
    w: float,
    h: float,
    pct: float,
) -> None:
    """Desenha barra de progresso vetorial com cor semântica."""
    pdf.set_fill_color(*_COR_FUNDO_REG)
    pdf.set_draw_color(*_COR_BORDA)
    pdf.rect(x, y, w, h, style="DF")

    frac = max(0.0, min(1.0, float(pct) / 100.0))
    if frac > 0:
        cor = _cor_progresso(pct)
        pdf.set_fill_color(*cor)
        pdf.rect(x, y, max(0.8, w * frac), h, style="F")


def _desenhar_card_kpi(
    pdf: FPDF,
    x: float,
    y: float,
    w: float,
    h: float,
    titulo: str,
    valor: str,
    *,
    cor_borda_esq: tuple[int, int, int] = _COR_ACENTO,
    tamanho_valor: float = 10.5,
    tamanho_titulo: float = 6.2,
) -> None:
    pdf.set_fill_color(*_COR_FUNDO_CARD)
    pdf.set_draw_color(*_COR_BORDA)
    pdf.rect(x, y, w, h, style="DF")

    pdf.set_fill_color(*cor_borda_esq)
    pdf.rect(x, y, 1.8, h, style="F")

    pdf.set_xy(x + 3.0, y + 1.4)
    pdf.set_font("Helvetica", "B", tamanho_titulo)
    pdf.set_text_color(*_COR_MUTED)
    pdf.cell(w - 3.8, 3.4, _texto_pdf(titulo.upper()), new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(x + 3.0, y + h * 0.43)
    pdf.set_font("Helvetica", "B", tamanho_valor)
    pdf.set_text_color(*_COR_TEXTO)
    pdf.cell(w - 3.8, h * 0.48, _texto_pdf(valor), new_x="LMARGIN", new_y="NEXT")


# -----------------------------------------------------------------------------
# 3. PDF Mobile (120 x 215 mm — 1 página única quando 1 equipe selecionada)
# -----------------------------------------------------------------------------
class _PDFMobileFTE(FPDF):
    def __init__(self, rodape_texto: str) -> None:
        super().__init__(
            orientation="P",
            unit="mm",
            format=(PDF_MOBILE_LARGURA_MM, PDF_MOBILE_ALTURA_MM),
        )
        self._rodape_texto = rodape_texto
        self.set_margins(6.0, 6.0, 6.0)

    def footer(self) -> None:
        self.set_y(-8.0)
        self.set_font("Helvetica", "", 6.2)
        self.set_text_color(*_COR_MUTED)
        self.cell(
            0,
            4.0,
            _texto_pdf(f"{self._rodape_texto}  |  Pag. {self.page_no()}/{{nb}}"),
            align="C",
        )


def gerar_pdf_mobile_fte(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
) -> bytes:
    """Gera PDF Mobile vertical compacto (120x215mm).

    Quando exatamente 1 equipe está no resultado (`detalhes_equipe_unica`), garante
    resumo executivo completo em **1 página única**.
    """
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    pdf = _PDFMobileFTE(f"FTE & Recadastro - {agora}")
    pdf.alias_nb_pages()

    eq_unica = dados_painel.get("detalhes_equipe_unica")
    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []
    meta_ag = int(dados_painel.get("meta_por_agente", 50))

    if eq_unica is not None:
        # Modo 1 equipe: layout cirúrgico garantido em 1 página única (120x215mm)
        pdf.set_auto_page_break(auto=False)
        pdf.add_page()

        # Banner superior (0..25mm)
        pdf.set_fill_color(*_COR_PRIMARIA)
        pdf.rect(0, 0, PDF_MOBILE_LARGURA_MM, 25.0, style="F")
        pdf.set_xy(6.0, 3.8)
        pdf.set_font("Helvetica", "B", 10.5)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.cell(108.0, 5.2, _texto_pdf(eq_unica["equipe"], max_len=36), new_x="LMARGIN", new_y="NEXT")

        pdf.set_xy(6.0, 9.8)
        pdf.set_font("Helvetica", "", 7.8)
        pdf.set_text_color(209, 250, 229)
        sub1 = f"{eq_unica['regional']} | {dados_painel.get('periodo_label', 'Todo periodo')}"
        pdf.cell(108.0, 4.2, _texto_pdf(sub1, max_len=54), new_x="LMARGIN", new_y="NEXT")

        pdf.set_xy(6.0, 14.8)
        pdf.set_font("Helvetica", "B", 7.2)
        pdf.set_text_color(167, 243, 208)
        muns_txt = eq_unica.get("municipios_str") or "-"
        pdf.cell(108.0, 4.2, _texto_pdf(f"Municipios: {muns_txt}", max_len=56), new_x="LMARGIN", new_y="NEXT")

        # Grade 2x3 de KPIs (y=28..77mm)
        y_kpi = 28.0
        card_w = 52.5
        card_h = 14.5
        gap = 3.0
        cards_spec = [
            ("Total Visitas", _fmt_int(eq_unica["total"]), _COR_ACENTO),
            (
                "Vendas (Se Liga)",
                f"{_fmt_int(eq_unica['vendas'])} ({_fmt_pct(eq_unica['taxa_conversao_pct'])})",
                _COR_VENDAS,
            ),
            ("Ausente", _fmt_int(eq_unica["ausente"]), _COR_AUSENTE),
            ("Recusa", _fmt_int(eq_unica["recusa"]), _COR_RECUSA),
            ("Fraude", _fmt_int(eq_unica["fraude"]), _COR_FRAUDE),
            ("Outros", _fmt_int(eq_unica["outros"]), _COR_SECUNDARIA),
        ]
        for idx, (tit, val, cor) in enumerate(cards_spec):
            col = idx % 2
            row = idx // 2
            _desenhar_card_kpi(
                pdf,
                6.0 + col * (card_w + gap),
                y_kpi + row * (card_h + 2.2),
                card_w,
                card_h,
                tit,
                val,
                cor_borda_esq=cor,
                tamanho_valor=9.8 if len(val) <= 13 else 8.4,
                tamanho_titulo=5.9,
            )

        # Card Meta Proporcional da Equipe (y=79..102mm)
        y_meta = 79.0
        pdf.set_fill_color(*_COR_FUNDO_CARD)
        pdf.set_draw_color(*_COR_BORDA)
        pdf.rect(6.0, y_meta, 108.0, 23.0, style="DF")

        cor_status = _cor_progresso(eq_unica["pct_meta"])
        status_txt = "META BATIDA" if eq_unica["bateu_meta"] else f"FALTAM {_fmt_int(eq_unica['saldo_meta'])}"

        pdf.set_xy(9.0, y_meta + 2.2)
        pdf.set_font("Helvetica", "B", 7.8)
        pdf.set_text_color(*_COR_TEXTO)
        pdf.cell(62.0, 4.2, _texto_pdf(f"META EQUIPE: {_fmt_int(eq_unica['total'])} / {_fmt_int(eq_unica['meta_equipe'])}"))

        pdf.set_font("Helvetica", "B", 7.8)
        pdf.set_text_color(*cor_status)
        pdf.cell(40.0, 4.2, _texto_pdf(f"{_fmt_pct(eq_unica['pct_meta'])} - {status_txt}", max_len=24), align="R")

        _desenhar_barra_progresso(pdf, 9.0, y_meta + 8.0, 102.0, 5.2, eq_unica["pct_meta"])

        pdf.set_xy(9.0, y_meta + 15.2)
        pdf.set_font("Helvetica", "", 7.1)
        pdf.set_text_color(*_COR_MUTED)
        sub_meta = (
            f"Agentes na meta: {eq_unica['agentes_bateram_meta']}/{eq_unica['agentes_cadastrados']}  |  "
            f"Meta/agente: {_fmt_int(meta_ag)}"
        )
        pdf.cell(102.0, 4.0, _texto_pdf(sub_meta))

        # Mini-tabela dos Agentes (y=105..158mm — espaço máximo 53mm)
        y_ags = 105.0
        pdf.set_xy(6.0, y_ags)
        pdf.set_fill_color(*_COR_SECUNDARIA)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.2)
        pdf.cell(108.0, 5.0, "  PRODUCAO POR AGENTE DA EQUIPE", fill=True, new_x="LMARGIN", new_y="NEXT")

        pdf.set_fill_color(*_COR_FUNDO_REG)
        pdf.set_text_color(*_COR_TEXTO)
        pdf.set_font("Helvetica", "B", 6.1)
        pdf.cell(44.0, 4.2, " Agente", fill=True)
        pdf.cell(9.0, 4.2, "Ven", align="R", fill=True)
        pdf.cell(9.0, 4.2, "Aus", align="R", fill=True)
        pdf.cell(9.0, 4.2, "Rec", align="R", fill=True)
        pdf.cell(8.0, 4.2, "Fra", align="R", fill=True)
        pdf.cell(9.0, 4.2, "Out", align="R", fill=True)
        pdf.cell(10.0, 4.2, "Tot", align="R", fill=True)
        pdf.cell(10.0, 4.2, "Meta%", align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        ags_eq = eq_unica.get("agentes") or []
        limite_linhas = 9
        exibir_ags = ags_eq[:limite_linhas]
        extras = max(0, len(ags_eq) - limite_linhas)
        if extras > 0:
            exibir_ags = ags_eq[: limite_linhas - 1]
            extras = len(ags_eq) - len(exibir_ags)

        qtd_linhas_render = len(exibir_ags) + (1 if extras > 0 else 0)
        h_linha = 4.6 if qtd_linhas_render <= 7 else 4.1

        for i, ag in enumerate(exibir_ags):
            pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
            pdf.set_text_color(*_COR_TEXTO)
            pdf.set_font("Helvetica", "", 6.3)
            pdf.cell(44.0, h_linha, _texto_pdf(f" {ag['nome']}", max_len=24), fill=True)
            pdf.cell(9.0, h_linha, _fmt_int(ag["vendas"]), align="R", fill=True)
            pdf.cell(9.0, h_linha, _fmt_int(ag["ausente"]), align="R", fill=True)
            pdf.cell(9.0, h_linha, _fmt_int(ag["recusa"]), align="R", fill=True)
            pdf.cell(8.0, h_linha, _fmt_int(ag["fraude"]), align="R", fill=True)
            pdf.cell(9.0, h_linha, _fmt_int(ag["outros"]), align="R", fill=True)
            pdf.set_font("Helvetica", "B", 6.3)
            pdf.cell(10.0, h_linha, _fmt_int(ag["total"]), align="R", fill=True)
            pdf.set_text_color(*_cor_progresso(ag["pct_meta"]))
            pdf.cell(10.0, h_linha, _fmt_pct(ag["pct_meta"]), align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        if extras > 0:
            pdf.set_fill_color(*_COR_FUNDO_CARD)
            pdf.set_text_color(*_COR_MUTED)
            pdf.set_font("Helvetica", "I", 6.2)
            pdf.cell(
                108.0,
                h_linha,
                _texto_pdf(f" + {extras} outro(s) agente(s) da equipe (consulte o PDF A4 para lista integral)."),
                fill=True,
                new_x="LMARGIN",
                new_y="NEXT",
            )

        # Top Apontamentos Detalhados (y=161..192mm)
        y_ap = 161.0
        pdf.set_xy(6.0, y_ap)
        pdf.set_fill_color(*_COR_PRIMARIA)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.2)
        pdf.cell(108.0, 5.0, "  PRINCIPAIS TIPOS DE APONTAMENTO", fill=True, new_x="LMARGIN", new_y="NEXT")

        top_ap = eq_unica.get("top_apontamentos") or []
        if not top_ap:
            pdf.set_font("Helvetica", "", 7.0)
            pdf.set_text_color(*_COR_MUTED)
            pdf.cell(108.0, 5.0, "  Nenhum apontamento registrado neste recorte.", new_x="LMARGIN", new_y="NEXT")
        else:
            for i, item in enumerate(top_ap[:4]):
                pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
                pdf.set_text_color(*_COR_TEXTO)
                pdf.set_font("Helvetica", "", 7.0)
                pdf.cell(88.0, 4.8, _texto_pdf(f" {item['tipo_apontamento']}", max_len=46), fill=True)
                pdf.set_font("Helvetica", "B", 7.0)
                pdf.cell(20.0, 4.8, _fmt_int(item["qtd"]), align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        # Selo LGPD + Capacidade da base (y=196mm)
        pdf.set_xy(6.0, 196.0)
        pdf.set_font("Helvetica", "I", 5.8)
        pdf.set_text_color(*_COR_MUTED)
        pdf.cell(
            108.0,
            3.8,
            "Relatorio agregado LGPD-safe | Faturamento (R$) e SLA nao constam na base FTE.",
            align="C",
        )
        return bytes(pdf.output())

    # Modo Múltiplas Equipes: compacto multipágina 120x215mm
    pdf.set_auto_page_break(auto=True, margin=12.0)
    pdf.add_page()

    pdf.set_fill_color(*_COR_PRIMARIA)
    pdf.rect(0, 0, PDF_MOBILE_LARGURA_MM, 24.0, style="F")
    pdf.set_xy(6.0, 4.0)
    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.cell(108.0, 5.2, "PRODUCAO & METAS - FTE & RECADASTRO", new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(6.0, 10.2)
    pdf.set_font("Helvetica", "", 7.0)
    pdf.set_text_color(209, 250, 229)
    pdf.cell(108.0, 4.2, _texto_pdf(_resumo_filtros_texto_fte(dados_painel, filtros), max_len=66), new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(6.0, 15.2)
    pdf.set_font("Helvetica", "B", 7.0)
    pdf.set_text_color(167, 243, 208)
    pdf.cell(
        108.0,
        4.2,
        _texto_pdf(
            f"Meta/agente: {_fmt_int(meta_ag)} | Na meta: {kpis.get('agentes_bateram_meta', 0)}/{kpis.get('agentes_cadastrados', 0)} | "
            f"Conv.: {_fmt_pct(kpis.get('taxa_conversao_pct', 0.0))}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    y_kpi = 28.0
    card_w = 52.5
    card_h = 13.5
    gap = 3.0
    cards_spec = [
        ("Total Visitas", _fmt_int(kpis.get("total", 0)), _COR_ACENTO),
        (
            "Vendas (Se Liga)",
            f"{_fmt_int(kpis.get('vendas', 0))} ({_fmt_pct(kpis.get('taxa_conversao_pct', 0.0))})",
            _COR_VENDAS,
        ),
        ("Ausente", _fmt_int(kpis.get("ausente", 0)), _COR_AUSENTE),
        ("Recusa", _fmt_int(kpis.get("recusa", 0)), _COR_RECUSA),
        ("Fraude", _fmt_int(kpis.get("fraude", 0)), _COR_FRAUDE),
        ("Outros", _fmt_int(kpis.get("outros", 0)), _COR_SECUNDARIA),
    ]
    for idx, (tit, val, cor) in enumerate(cards_spec):
        col = idx % 2
        row = idx // 2
        _desenhar_card_kpi(
            pdf,
            6.0 + col * (card_w + gap),
            y_kpi + row * (card_h + 2.2),
            card_w,
            card_h,
            tit,
            val,
            cor_borda_esq=cor,
            tamanho_valor=9.4 if len(val) <= 13 else 8.2,
            tamanho_titulo=5.9,
        )

    pdf.set_y(y_kpi + 3 * (card_h + 2.2) + 3.0)

    for reg in regionais:
        if pdf.get_y() > 186.0:
            pdf.add_page()

        pdf.set_fill_color(*_COR_SECUNDARIA)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.6)
        tit_reg = (
            f" {reg['regional']}  "
            f"({reg['total_equipes']} eq | {_fmt_int(reg['total'])} vis | "
            f"Ven {_fmt_int(reg['vendas'])} / {_fmt_pct(reg['taxa_conversao_pct'])})"
        )
        pdf.cell(108.0, 5.6, _texto_pdf(tit_reg, max_len=64), fill=True, new_x="LMARGIN", new_y="NEXT")

        for eq in reg.get("equipes") or []:
            if pdf.get_y() > 188.0:
                pdf.add_page()

            pdf.set_fill_color(*_COR_FUNDO_EQ)
            pdf.set_text_color(*_COR_PRIMARIA)
            pdf.set_font("Helvetica", "B", 6.9)
            meta_eq_txt = (
                f"{_fmt_int(eq['total'])}/{_fmt_int(eq['meta_equipe'])} ({_fmt_pct(eq['pct_meta'])})"
                if not eq.get("eh_sem_cadastro")
                else "Sem cadastro"
            )
            pdf.cell(
                108.0,
                4.8,
                _texto_pdf(f" {eq['equipe']}  |  {meta_eq_txt}", max_len=60),
                fill=True,
                new_x="LMARGIN",
                new_y="NEXT",
            )

            pdf.set_fill_color(*_COR_FUNDO_REG)
            pdf.set_text_color(*_COR_TEXTO)
            pdf.set_font("Helvetica", "B", 6.1)
            pdf.cell(48.0, 4.0, " Agente", fill=True)
            pdf.cell(10.0, 4.0, "Ven", align="R", fill=True)
            pdf.cell(10.0, 4.0, "Aus", align="R", fill=True)
            pdf.cell(10.0, 4.0, "Rec", align="R", fill=True)
            pdf.cell(12.0, 4.0, "Tot", align="R", fill=True)
            pdf.cell(18.0, 4.0, "Meta", align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

            for i, ag in enumerate(eq.get("agentes") or []):
                if pdf.get_y() > 196.0:
                    pdf.add_page()
                pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
                pdf.set_text_color(*_COR_TEXTO)
                pdf.set_font("Helvetica", "", 6.3)
                pdf.cell(48.0, 4.6, _texto_pdf(f" {ag['nome']}", max_len=27), fill=True)
                pdf.cell(10.0, 4.6, _fmt_int(ag["vendas"]), align="R", fill=True)
                pdf.cell(10.0, 4.6, _fmt_int(ag["ausente"]), align="R", fill=True)
                pdf.cell(10.0, 4.6, _fmt_int(ag["recusa"]), align="R", fill=True)
                pdf.set_font("Helvetica", "B", 6.3)
                pdf.cell(12.0, 4.6, _fmt_int(ag["total"]), align="R", fill=True)
                if ag.get("agente_cadastrado", True):
                    pdf.set_text_color(*_cor_progresso(ag["pct_meta"]))
                    pdf.cell(18.0, 4.6, _fmt_pct(ag["pct_meta"]), align="R", fill=True, new_x="LMARGIN", new_y="NEXT")
                else:
                    pdf.set_text_color(*_COR_MUTED)
                    pdf.cell(18.0, 4.6, "S/Cad", align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        pdf.ln(2.2)

    return bytes(pdf.output())


# -----------------------------------------------------------------------------
# 4. PDF A4 Clássico (Paisagem — 297 x 210 mm)
# -----------------------------------------------------------------------------
class _PDFA4PaisagemFTE(FPDF):
    def __init__(self, subtitulo: str, rodape_texto: str) -> None:
        super().__init__(orientation="L", unit="mm", format="A4")
        self._subtitulo = subtitulo
        self._rodape_texto = rodape_texto
        self.set_margins(10.0, 10.0, 10.0)
        self.set_auto_page_break(auto=True, margin=14.0)

    def header(self) -> None:
        self.set_fill_color(*_COR_PRIMARIA)
        self.rect(0, 0, 297.0, 19.0, style="F")
        self.set_xy(10.0, 3.5)
        self.set_font("Helvetica", "B", 12.0)
        self.set_text_color(*_COR_BRANCO)
        self.cell(185.0, 6.0, "RELATORIO DE PRODUCAO & METAS - FTE & RECADASTRO")
        self.set_font("Helvetica", "", 8.0)
        self.set_text_color(167, 243, 208)
        self.cell(92.0, 6.0, "Contrato FTE & Recadastro | LGPD-Safe", align="R", new_x="LMARGIN", new_y="NEXT")

        self.set_xy(10.0, 11.0)
        self.set_font("Helvetica", "", 7.8)
        self.set_text_color(209, 250, 229)
        self.cell(277.0, 5.0, _texto_pdf(self._subtitulo, max_len=148), new_x="LMARGIN", new_y="NEXT")
        self.set_y(22.0)

    def footer(self) -> None:
        self.set_y(-10.0)
        self.set_font("Helvetica", "", 7.3)
        self.set_text_color(*_COR_MUTED)
        self.cell(190.0, 5.0, _texto_pdf(self._rodape_texto), align="L")
        self.cell(87.0, 5.0, f"Pagina {self.page_no()}/{{nb}}", align="R")


def _desenhar_cabecalho_tabela_a4_fte(pdf: FPDF) -> None:
    pdf.set_fill_color(*_COR_SECUNDARIA)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 7.5)
    # Soma exata = 277.0 mm (largura útil A4 paisagem com margens 10mm)
    colunas = [
        ("Regional / Equipe / Agente", 68.0, "L"),
        ("Municipios", 38.0, "L"),
        ("Vendas", 15.0, "R"),
        ("Aus.", 14.0, "R"),
        ("Rec.", 14.0, "R"),
        ("Fra.", 13.0, "R"),
        ("Out.", 14.0, "R"),
        ("Total", 16.0, "R"),
        ("Conv.%", 16.0, "R"),
        ("Meta", 16.0, "R"),
        ("Progresso Meta", 37.0, "C"),
        ("Status", 16.0, "C"),
    ]
    for tit, larg, align in colunas:
        pdf.cell(larg, 6.2, _texto_pdf(tit), align=align, fill=True)
    pdf.ln()


def gerar_pdf_a4_paisagem_fte(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
) -> bytes:
    """Gera relatório executivo em PDF A4 paisagem (297x210mm) hierárquico Regional -> Equipe -> Agente."""
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    meta_ag = int(dados_painel.get("meta_por_agente", 50))
    subtitulo = f"{_resumo_filtros_texto_fte(dados_painel, filtros)}  |  Meta/agente: {_fmt_int(meta_ag)}"
    pdf = _PDFA4PaisagemFTE(
        subtitulo,
        f"Bot Corte Sergipe (FTE & Recadastro) - Emitido em {agora} (DuckDB local • LGPD-safe)",
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []

    # Faixa dos 6 cartões KPI
    y_kpi = pdf.get_y()
    card_w = 44.0
    card_h = 15.0
    gap = 2.6
    cards_spec = [
        ("Total Visitas", _fmt_int(kpis.get("total", 0)), _COR_ACENTO),
        (
            "Vendas (Se Liga)",
            f"{_fmt_int(kpis.get('vendas', 0))} ({_fmt_pct(kpis.get('taxa_conversao_pct', 0.0))})",
            _COR_VENDAS,
        ),
        ("Ausente", _fmt_int(kpis.get("ausente", 0)), _COR_AUSENTE),
        ("Recusa", _fmt_int(kpis.get("recusa", 0)), _COR_RECUSA),
        ("Fraude", _fmt_int(kpis.get("fraude", 0)), _COR_FRAUDE),
        ("Outros", _fmt_int(kpis.get("outros", 0)), _COR_SECUNDARIA),
    ]
    for idx, (tit, val, cor) in enumerate(cards_spec):
        _desenhar_card_kpi(
            pdf,
            10.0 + idx * (card_w + gap),
            y_kpi,
            card_w,
            card_h,
            tit,
            val,
            cor_borda_esq=cor,
            tamanho_valor=9.8 if len(val) <= 12 else 8.4,
            tamanho_titulo=6.2,
        )

    pdf.set_y(y_kpi + card_h + 4.0)
    _desenhar_cabecalho_tabela_a4_fte(pdf)

    for reg in regionais:
        if pdf.get_y() > 184.0:
            pdf.add_page()
            _desenhar_cabecalho_tabela_a4_fte(pdf)

        # Linha da Regional
        y_reg = pdf.get_y()
        pdf.set_fill_color(*_COR_FUNDO_REG)
        pdf.set_text_color(*_COR_SECUNDARIA)
        pdf.set_font("Helvetica", "B", 7.6)
        pdf.cell(68.0, 6.0, _texto_pdf(f"{reg['regional']} ({reg['total_equipes']} eq.)", max_len=36), fill=True)
        pdf.cell(38.0, 6.0, _texto_pdf(reg.get("municipios_str") or "-", max_len=21), fill=True)
        pdf.cell(15.0, 6.0, _fmt_int(reg["vendas"]), align="R", fill=True)
        pdf.cell(14.0, 6.0, _fmt_int(reg["ausente"]), align="R", fill=True)
        pdf.cell(14.0, 6.0, _fmt_int(reg["recusa"]), align="R", fill=True)
        pdf.cell(13.0, 6.0, _fmt_int(reg["fraude"]), align="R", fill=True)
        pdf.cell(14.0, 6.0, _fmt_int(reg["outros"]), align="R", fill=True)
        pdf.cell(16.0, 6.0, _fmt_int(reg["total"]), align="R", fill=True)
        pdf.cell(16.0, 6.0, _fmt_pct(reg["taxa_conversao_pct"]), align="R", fill=True)
        pdf.cell(16.0, 6.0, _fmt_int(reg["meta_regional"]), align="R", fill=True)
        pdf.cell(37.0, 6.0, "", fill=True)
        if not reg.get("eh_sem_cadastro"):
            _desenhar_barra_progresso(pdf, 10.0 + 224.0 + 1.5, y_reg + 1.5, 20.0, 3.0, reg["pct_meta"])
            pdf.set_xy(10.0 + 224.0 + 22.5, y_reg)
            pdf.set_text_color(*_cor_progresso(reg["pct_meta"]))
            pdf.cell(14.5, 6.0, _fmt_pct(reg["pct_meta"]), align="R")
        else:
            pdf.set_xy(10.0 + 224.0, y_reg)
            pdf.set_text_color(*_COR_MUTED)
            pdf.cell(37.0, 6.0, "Sem cadastro", align="C")
        pdf.set_xy(10.0 + 261.0, y_reg)
        pdf.set_text_color(*_COR_SECUNDARIA)
        pdf.cell(16.0, 6.0, f"{reg['agentes_bateram_meta']}/{reg['agentes_cadastrados']}", align="C", fill=True)
        pdf.ln()

        for eq in reg.get("equipes") or []:
            if pdf.get_y() > 184.0:
                pdf.add_page()
                _desenhar_cabecalho_tabela_a4_fte(pdf)

            # Linha da Equipe
            y_eq = pdf.get_y()
            pdf.set_fill_color(*_COR_FUNDO_EQ)
            pdf.set_text_color(*_COR_PRIMARIA)
            pdf.set_font("Helvetica", "B", 7.3)
            pdf.cell(68.0, 5.6, _texto_pdf(f"  Equipe: {eq['equipe']}", max_len=36), fill=True)
            pdf.cell(38.0, 5.6, _texto_pdf(eq.get("municipios_str") or "-", max_len=21), fill=True)
            pdf.cell(15.0, 5.6, _fmt_int(eq["vendas"]), align="R", fill=True)
            pdf.cell(14.0, 5.6, _fmt_int(eq["ausente"]), align="R", fill=True)
            pdf.cell(14.0, 5.6, _fmt_int(eq["recusa"]), align="R", fill=True)
            pdf.cell(13.0, 5.6, _fmt_int(eq["fraude"]), align="R", fill=True)
            pdf.cell(14.0, 5.6, _fmt_int(eq["outros"]), align="R", fill=True)
            pdf.cell(16.0, 5.6, _fmt_int(eq["total"]), align="R", fill=True)
            pdf.cell(16.0, 5.6, _fmt_pct(eq["taxa_conversao_pct"]), align="R", fill=True)
            pdf.cell(16.0, 5.6, _fmt_int(eq["meta_equipe"]), align="R", fill=True)
            pdf.cell(37.0, 5.6, "", fill=True)
            if not eq.get("eh_sem_cadastro"):
                _desenhar_barra_progresso(pdf, 10.0 + 224.0 + 1.5, y_eq + 1.4, 20.0, 2.8, eq["pct_meta"])
                pdf.set_xy(10.0 + 224.0 + 22.5, y_eq)
                pdf.set_text_color(*_cor_progresso(eq["pct_meta"]))
                pdf.cell(14.5, 5.6, _fmt_pct(eq["pct_meta"]), align="R")
            else:
                pdf.set_xy(10.0 + 224.0, y_eq)
                pdf.set_text_color(*_COR_MUTED)
                pdf.cell(37.0, 5.6, "Sem cadastro", align="C")
            pdf.set_xy(10.0 + 261.0, y_eq)
            pdf.set_text_color(*_COR_PRIMARIA)
            pdf.cell(16.0, 5.6, f"{eq['agentes_bateram_meta']}/{eq['agentes_cadastrados']}", align="C", fill=True)
            pdf.ln()

            # Linhas dos Agentes
            for i, ag in enumerate(eq.get("agentes") or []):
                if pdf.get_y() > 188.0:
                    pdf.add_page()
                    _desenhar_cabecalho_tabela_a4_fte(pdf)

                y_row = pdf.get_y()
                pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
                pdf.set_text_color(*_COR_TEXTO)
                pdf.set_font("Helvetica", "", 7.1)
                pdf.cell(68.0, 5.2, _texto_pdf(f"     {ag['nome']}", max_len=38), fill=True)
                pdf.cell(38.0, 5.2, _texto_pdf(ag.get("municipios_str") or "-", max_len=21), fill=True)
                pdf.cell(15.0, 5.2, _fmt_int(ag["vendas"]), align="R", fill=True)
                pdf.cell(14.0, 5.2, _fmt_int(ag["ausente"]), align="R", fill=True)
                pdf.cell(14.0, 5.2, _fmt_int(ag["recusa"]), align="R", fill=True)
                pdf.cell(13.0, 5.2, _fmt_int(ag["fraude"]), align="R", fill=True)
                pdf.cell(14.0, 5.2, _fmt_int(ag["outros"]), align="R", fill=True)
                pdf.set_font("Helvetica", "B", 7.1)
                pdf.cell(16.0, 5.2, _fmt_int(ag["total"]), align="R", fill=True)
                pdf.set_font("Helvetica", "", 7.1)
                pdf.cell(16.0, 5.2, _fmt_pct(ag["taxa_conversao_pct"]), align="R", fill=True)
                pdf.cell(16.0, 5.2, _fmt_int(ag["meta"]), align="R", fill=True)
                pdf.cell(37.0, 5.2, "", fill=True)
                if ag.get("agente_cadastrado", True):
                    _desenhar_barra_progresso(pdf, 10.0 + 224.0 + 1.5, y_row + 1.2, 20.0, 2.6, ag["pct_meta"])
                    pdf.set_xy(10.0 + 224.0 + 22.5, y_row)
                    pdf.set_font("Helvetica", "B", 7.0)
                    pdf.set_text_color(*_cor_progresso(ag["pct_meta"]))
                    pdf.cell(14.5, 5.2, _fmt_pct(ag["pct_meta"]), align="R")
                    status_ag = "OK" if ag["bateu_meta"] else f"-{_fmt_int(ag['saldo_meta'])}"
                else:
                    pdf.set_xy(10.0 + 224.0, y_row)
                    pdf.set_text_color(*_COR_MUTED)
                    pdf.cell(37.0, 5.2, "Fora da lista", align="C")
                    status_ag = "Pendente"
                pdf.set_xy(10.0 + 261.0, y_row)
                pdf.set_font("Helvetica", "", 7.0)
                pdf.set_text_color(*_COR_TEXTO)
                pdf.cell(16.0, 5.2, status_ag, align="C", fill=True)
                pdf.ln()

    # Linha Total Geral
    if pdf.get_y() > 185.0:
        pdf.add_page()
        _desenhar_cabecalho_tabela_a4_fte(pdf)

    pdf.set_fill_color(*_COR_PRIMARIA)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 7.8)
    pdf.cell(68.0, 6.4, f"TOTAL GERAL ({kpis.get('agentes_exibidos', 0)} agentes)", fill=True)
    pdf.cell(38.0, 6.4, f"{kpis.get('total_equipes', 0)} equipe(s)", fill=True)
    pdf.cell(15.0, 6.4, _fmt_int(kpis.get("vendas", 0)), align="R", fill=True)
    pdf.cell(14.0, 6.4, _fmt_int(kpis.get("ausente", 0)), align="R", fill=True)
    pdf.cell(14.0, 6.4, _fmt_int(kpis.get("recusa", 0)), align="R", fill=True)
    pdf.cell(13.0, 6.4, _fmt_int(kpis.get("fraude", 0)), align="R", fill=True)
    pdf.cell(14.0, 6.4, _fmt_int(kpis.get("outros", 0)), align="R", fill=True)
    pdf.cell(16.0, 6.4, _fmt_int(kpis.get("total", 0)), align="R", fill=True)
    pdf.cell(16.0, 6.4, _fmt_pct(kpis.get("taxa_conversao_pct", 0.0)), align="R", fill=True)
    pdf.cell(16.0, 6.4, _fmt_int(kpis.get("meta_total", 0)), align="R", fill=True)
    pdf.cell(37.0, 6.4, _fmt_pct(kpis.get("pct_meta_geral", 0.0)), align="C", fill=True)
    pdf.cell(
        16.0,
        6.4,
        f"{kpis.get('agentes_bateram_meta', 0)}/{kpis.get('agentes_cadastrados', 0)}",
        align="C",
        fill=True,
    )
    pdf.ln(3.0)

    pdf.set_font("Helvetica", "I", 6.8)
    pdf.set_text_color(*_COR_MUTED)
    pdf.cell(
        277.0,
        4.5,
        "Observacao: Faturamento (R$) e Controle de SLA nao constam na base FTE & Recadastro. Relatorio 100% LGPD-safe.",
        align="L",
    )

    return bytes(pdf.output())
