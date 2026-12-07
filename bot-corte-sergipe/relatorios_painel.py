"""Geradores de resumo para WhatsApp e relatórios PDF (Mobile 120x215mm e A4 Paisagem).

Todos os relatórios consomem exclusivamente o payload agregado LGPD-safe produzido por
`banco.consultar_painel_producao_banco(...)`, sem nunca expor dados pessoais de moradores.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fpdf import FPDF

# Dimensões oficiais (mm)
PDF_MOBILE_LARGURA_MM: float = 120.0
PDF_MOBILE_ALTURA_MM: float = 215.0

# Paleta visual (RGB) inspirada no Painel Integrado FTE
_COR_PRIMARIA = (15, 41, 66)       # Azul petróleo escuro (#0F2942)
_COR_SECUNDARIA = (30, 64, 102)    # Azul corporativo (#1E4066)
_COR_ACENTO = (14, 116, 144)       # Ciano escuro (#0E7490)
_COR_VERDE = (21, 128, 61)         # Meta batida (#15803D)
_COR_AMBAR = (180, 83, 9)          # Atenção / em andamento (#B45309)
_COR_VERMELHO = (185, 28, 28)      # Crítico / abaixo (#B91C1C)
_COR_TEXTO = (30, 41, 59)          # Slate 800
_COR_MUTED = (100, 116, 139)       # Slate 500
_COR_FUNDO_CARD = (241, 245, 249)  # Slate 100
_COR_FUNDO_REG = (226, 232, 240)   # Slate 200
_COR_BORDA = (203, 213, 225)       # Slate 300
_COR_ZEBRA = (248, 250, 252)       # Slate 50
_COR_BRANCO = (255, 255, 255)


def _fmt_int(valor: int | float) -> str:
    return f"{int(round(valor)):,}".replace(",", ".")


def _fmt_brl(valor: float) -> str:
    texto = f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def _fmt_brl_curto(valor: float) -> str:
    val = float(valor)
    if abs(val) >= 1_000_000:
        return f"R$ {val / 1_000_000:.2f}M".replace(".", ",")
    if abs(val) >= 10_000:
        return f"R$ {val / 1_000:.1f}k".replace(".", ",")
    return _fmt_brl(val)


def _fmt_pct(valor: float | None) -> str:
    if valor is None:
        return "N/D"
    return f"{float(valor):.1f}%".replace(".", ",")


def _texto_pdf(texto: Any, max_len: int | None = None) -> str:
    """Sanitiza texto para Helvetica Latin-1 (preserva acentos PT-BR, evita erro Unicode)."""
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
        return _COR_VERDE
    if pct_meta >= 70.0:
        return _COR_AMBAR
    return _COR_VERMELHO


def _resumo_filtros_texto(dados_painel: dict[str, Any], filtros: dict[str, Any] | None) -> str:
    partes: list[str] = [f"Ciclo: {dados_painel.get('ciclo_selecionado', 'Todos')}"]
    if not filtros:
        return " | ".join(partes)

    def _add(rotulo: str, lista: list[str] | None) -> None:
        if lista:
            if len(lista) <= 2:
                partes.append(f"{rotulo}: {', '.join(lista)}")
            else:
                partes.append(f"{rotulo}: {lista[0]} +{len(lista) - 1}")

    _add("Regional", filtros.get("regionais"))
    _add("Veículo", filtros.get("veiculos"))
    _add("Equipe", filtros.get("equipes"))
    _add("Cidade", filtros.get("cidades"))
    _add("Atividade", filtros.get("tipos_atividade"))
    if filtros.get("ocultar_zerados"):
        partes.append("Sem zerados")
    return " | ".join(partes)


# -----------------------------------------------------------------------------
# 1. Resumo Estruturado para WhatsApp
# -----------------------------------------------------------------------------
def gerar_resumo_whatsapp(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
    metas_config: dict[str, int] | None = None,
) -> str:
    """Gera texto estruturado pronto para colar nos grupos de coordenação do WhatsApp."""
    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []
    equipes = dados_painel.get("equipes") or []
    eq_unica = dados_painel.get("detalhes_equipe_unica")
    metas = metas_config or dados_painel.get("metas_aplicadas") or {"Moto": 500, "Carro": 60}
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")

    linhas: list[str] = [
        "⚡ *RESUMO DE PRODUÇÃO & METAS — CORTE SERGIPE*",
        f"📅 *{_resumo_filtros_texto(dados_painel, filtros)}*",
        f"🎯 Metas: Moto {_fmt_int(metas.get('Moto', 500))} | Carro {_fmt_int(metas.get('Carro', 60))}",
        "",
        "📊 *INDICADORES CONSOLIDADOS*",
        f"• Total OS: *{_fmt_int(kpis.get('total_os', 0))}*",
        f"• Concluídas: *{_fmt_int(kpis.get('concluidas', 0))}* ({_fmt_pct(kpis.get('taxa_execucao_pct', 0.0))} execução)",
        f"• Improdutivas: *{_fmt_int(kpis.get('improdutivas', 0))}*",
        f"• SLA no Prazo: *{_fmt_pct(kpis.get('sla_pct'))}*",
        f"• Faturamento: *{_fmt_brl(kpis.get('faturamento_total', 0.0))}*",
    ]

    if eq_unica is not None:
        status_meta = "✅ META BATIDA" if eq_unica["bateu_meta"] else f"⚠️ Faltam {_fmt_int(eq_unica['saldo_meta'])} OS"
        linhas.extend(
            [
                "",
                f"👤 *EQUIPE: {eq_unica['nome_equipe']}* ({eq_unica['tipo_veiculo']})",
                f"• Meta: *{_fmt_int(eq_unica['concluidas'])} / {_fmt_int(eq_unica['meta'])}* ({_fmt_pct(eq_unica['pct_meta'])}) — {status_meta}",
                f"• Ritmo: *{_fmt_int(eq_unica['dias_trabalhados'])}* dia(s) trabalhado(s) | Média *{str(eq_unica['media_diaria']).replace('.', ',')}* OS/dia",
            ]
        )
        top_srv = eq_unica.get("top_servicos") or []
        if top_srv:
            linhas.append("")
            linhas.append("🔧 *Principais Atividades Concluídas:*")
            for s in top_srv[:5]:
                linhas.append(f"  - {s['servico']}: {_fmt_int(s['qtd'])} ({_fmt_brl(s['faturamento'])})")

        top_mot = eq_unica.get("top_motivos_improd") or []
        if top_mot:
            linhas.append("")
            linhas.append("🚫 *Principais Motivos de Improdutiva:*")
            for m in top_mot[:5]:
                linhas.append(f"  - {m['motivo']}: {_fmt_int(m['qtd'])}")
    else:
        tot_eq = int(kpis.get("total_equipes", 0))
        bateram = int(kpis.get("equipes_bateram_meta", 0))
        linhas.append(f"• Equipes na Meta: *{bateram} de {tot_eq}*")

        if regionais:
            linhas.append("")
            linhas.append("🗺️ *QUEBRA POR REGIONAL*")
            for reg in regionais:
                linhas.append(
                    f"▸ *{reg['regional']}* ({reg['total_equipes']} eq. | {reg['equipes_bateram_meta']} na meta): "
                    f"*{_fmt_int(reg['concluidas'])}* concl. | "
                    f"Exec. {_fmt_pct(reg['taxa_execucao_pct'])} | "
                    f"SLA {_fmt_pct(reg['sla_pct'])} | "
                    f"{_fmt_brl(reg['faturamento'])}"
                )

        if equipes:
            top_eq = sorted(equipes, key=lambda e: (-e["pct_meta"], -e["concluidas"]))[:5]
            linhas.append("")
            linhas.append("🏆 *TOP 5 EQUIPES (% META)*")
            for idx, e in enumerate(top_eq, start=1):
                selo = "✅" if e["bateu_meta"] else "🔸"
                linhas.append(
                    f"{idx}. {selo} *{e['nome_equipe']}* ({e['tipo_veiculo']}): "
                    f"{_fmt_int(e['concluidas'])}/{_fmt_int(e['meta'])} ({_fmt_pct(e['pct_meta'])})"
                )

            abaixo = [e for e in equipes if not e["bateu_meta"]]
            if abaixo:
                criticas = sorted(abaixo, key=lambda e: (e["pct_meta"], -e["saldo_meta"]))[:5]
                linhas.append("")
                linhas.append("🚨 *PONTO DE ATENÇÃO (MAIOR DISTÂNCIA DA META)*")
                for e in criticas:
                    linhas.append(
                        f"• *{e['nome_equipe']}* ({e['tipo_veiculo']} - {e['regional']}): "
                        f"{_fmt_int(e['concluidas'])}/{_fmt_int(e['meta'])} ({_fmt_pct(e['pct_meta'])}) — "
                        f"faltam {_fmt_int(e['saldo_meta'])}"
                    )

    linhas.extend(["", f"_Gerado via Bot Corte Sergipe em {agora}_"])
    return "\n".join(linhas)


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
    """Desenha barra de progresso vetorial com cor semântica (verde/âmbar/vermelho)."""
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
    tamanho_valor: float = 11.0,
    tamanho_titulo: float = 6.5,
) -> None:
    pdf.set_fill_color(*_COR_FUNDO_CARD)
    pdf.set_draw_color(*_COR_BORDA)
    pdf.rect(x, y, w, h, style="DF")

    # Faixa lateral colorida
    pdf.set_fill_color(*cor_borda_esq)
    pdf.rect(x, y, 1.8, h, style="F")

    pdf.set_xy(x + 3.2, y + 1.5)
    pdf.set_font("Helvetica", "B", tamanho_titulo)
    pdf.set_text_color(*_COR_MUTED)
    pdf.cell(w - 4.0, 3.6, _texto_pdf(titulo.upper()), new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(x + 3.2, y + h * 0.44)
    pdf.set_font("Helvetica", "B", tamanho_valor)
    pdf.set_text_color(*_COR_TEXTO)
    pdf.cell(w - 4.0, h * 0.48, _texto_pdf(valor), new_x="LMARGIN", new_y="NEXT")


# -----------------------------------------------------------------------------
# 2. PDF Mobile (120 x 215 mm — 1 página única quando 1 equipe selecionada)
# -----------------------------------------------------------------------------
class _PDFMobile(FPDF):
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
        self.set_font("Helvetica", "", 6.5)
        self.set_text_color(*_COR_MUTED)
        self.cell(
            0,
            4.0,
            _texto_pdf(f"{self._rodape_texto}  |  Pag. {self.page_no()}/{{nb}}"),
            align="C",
        )


def gerar_pdf_mobile(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
    metas_config: dict[str, int] | None = None,
) -> bytes:
    """Gera relatório PDF Mobile vertical compacto (120x215mm) para leitura no celular sem zoom.

    Quando exatamente 1 equipe está no resultado (`detalhes_equipe_unica`), garante um cartão
    executivo completo em **1 página única**.
    """
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    pdf = _PDFMobile(f"Bot Corte Sergipe - {agora}")
    pdf.alias_nb_pages()

    eq_unica = dados_painel.get("detalhes_equipe_unica")
    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []
    metas = metas_config or dados_painel.get("metas_aplicadas") or {"Moto": 500, "Carro": 60}

    if eq_unica is not None:
        # Modo 1 equipe: layout cirúrgico garantido em 1 página única (120x215mm)
        pdf.set_auto_page_break(auto=False)
        pdf.add_page()

        # Banner superior
        pdf.set_fill_color(*_COR_PRIMARIA)
        pdf.rect(0, 0, PDF_MOBILE_LARGURA_MM, 26.0, style="F")
        pdf.set_xy(6.0, 4.0)
        pdf.set_font("Helvetica", "B", 11.0)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.cell(108.0, 5.5, _texto_pdf(eq_unica["nome_equipe"], max_len=36), new_x="LMARGIN", new_y="NEXT")

        cod_txt = f"Cod. {eq_unica['codigo_equipe_norm']} | " if eq_unica.get("codigo_equipe_norm") else ""
        regs_txt = ", ".join(eq_unica.get("regionais") or [])
        sub1 = f"{cod_txt}{eq_unica['tipo_veiculo']} | {regs_txt or 'Sem Regional'}"
        pdf.set_xy(6.0, 10.5)
        pdf.set_font("Helvetica", "", 8.0)
        pdf.set_text_color(203, 213, 225)
        pdf.cell(108.0, 4.5, _texto_pdf(sub1, max_len=52), new_x="LMARGIN", new_y="NEXT")

        sub2 = f"Ciclo: {dados_painel.get('ciclo_selecionado', 'Todos')}"
        if eq_unica.get("cidade_equipe"):
            sub2 += f" | {eq_unica['cidade_equipe']}"
        pdf.set_xy(6.0, 16.0)
        pdf.set_font("Helvetica", "B", 7.5)
        pdf.set_text_color(125, 211, 252)
        pdf.cell(108.0, 4.5, _texto_pdf(sub2, max_len=54), new_x="LMARGIN", new_y="NEXT")

        # Grade 2x3 de KPIs
        y_kpi = 30.0
        card_w = 52.5
        card_h = 15.5
        gap = 3.0
        cards_spec = [
            ("Total OS", _fmt_int(eq_unica["total_os"]), _COR_SECUNDARIA),
            ("Concluidas", _fmt_int(eq_unica["concluidas"]), _COR_VERDE),
            ("Improdutivas", _fmt_int(eq_unica["improdutivas"]), _COR_VERMELHO),
            ("Taxa Execucao", _fmt_pct(eq_unica["taxa_execucao_pct"]), _COR_ACENTO),
            ("SLA no Prazo", _fmt_pct(eq_unica["sla_pct"]), _COR_AMBAR),
            ("Faturamento", _fmt_brl(eq_unica["faturamento"]), _COR_PRIMARIA),
        ]
        for idx, (tit, val, cor) in enumerate(cards_spec):
            col = idx % 2
            row = idx // 2
            cx = 6.0 + col * (card_w + gap)
            cy = y_kpi + row * (card_h + 2.5)
            _desenhar_card_kpi(
                pdf,
                cx,
                cy,
                card_w,
                card_h,
                tit,
                val,
                cor_borda_esq=cor,
                tamanho_valor=10.5 if len(val) <= 12 else 9.0,
                tamanho_titulo=6.2,
            )

        # Card de Progresso de Meta
        y_meta = 85.5
        pdf.set_fill_color(*_COR_FUNDO_CARD)
        pdf.set_draw_color(*_COR_BORDA)
        pdf.rect(6.0, y_meta, 108.0, 26.5, style="DF")

        cor_status = _cor_progresso(eq_unica["pct_meta"])
        status_txt = "META BATIDA" if eq_unica["bateu_meta"] else f"FALTAM {_fmt_int(eq_unica['saldo_meta'])} OS"

        pdf.set_xy(9.0, y_meta + 2.5)
        pdf.set_font("Helvetica", "B", 8.0)
        pdf.set_text_color(*_COR_TEXTO)
        pdf.cell(62.0, 4.5, _texto_pdf(f"META ({eq_unica['tipo_veiculo'].upper()}): {_fmt_int(eq_unica['concluidas'])} / {_fmt_int(eq_unica['meta'])}"))

        pdf.set_font("Helvetica", "B", 8.0)
        pdf.set_text_color(*cor_status)
        pdf.cell(40.0, 4.5, _texto_pdf(f"{_fmt_pct(eq_unica['pct_meta'])} - {status_txt}", max_len=24), align="R")

        _desenhar_barra_progresso(pdf, 9.0, y_meta + 9.0, 102.0, 6.0, eq_unica["pct_meta"])

        pdf.set_xy(9.0, y_meta + 17.5)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(*_COR_MUTED)
        ritmo_txt = (
            f"Dias trabalhados: {_fmt_int(eq_unica['dias_trabalhados'])}  |  "
            f"Media diaria: {str(eq_unica['media_diaria']).replace('.', ',')} OS/dia"
        )
        pdf.cell(102.0, 4.5, _texto_pdf(ritmo_txt))

        # Top 5 Atividades Concluídas
        y_srv = 116.0
        pdf.set_xy(6.0, y_srv)
        pdf.set_fill_color(*_COR_SECUNDARIA)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.5)
        pdf.cell(108.0, 5.5, "  PRINCIPAIS ATIVIDADES CONCLUIDAS", fill=True, new_x="LMARGIN", new_y="NEXT")

        top_srv = eq_unica.get("top_servicos") or []
        if not top_srv:
            pdf.set_font("Helvetica", "", 7.5)
            pdf.set_text_color(*_COR_MUTED)
            pdf.cell(108.0, 5.5, "  Nenhuma atividade concluida neste recorte.", new_x="LMARGIN", new_y="NEXT")
        else:
            for i, s in enumerate(top_srv[:5]):
                pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
                pdf.set_text_color(*_COR_TEXTO)
                pdf.set_font("Helvetica", "", 7.3)
                pdf.cell(64.0, 5.2, _texto_pdf(f" {s['servico']}", max_len=34), fill=True)
                pdf.set_font("Helvetica", "B", 7.3)
                pdf.cell(16.0, 5.2, _fmt_int(s["qtd"]), align="R", fill=True)
                pdf.set_font("Helvetica", "", 7.3)
                pdf.cell(28.0, 5.2, _fmt_brl(s["faturamento"]), align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        # Top 5 Motivos de Improdutiva
        y_mot = 154.0
        pdf.set_xy(6.0, y_mot)
        pdf.set_fill_color(*_COR_VERMELHO)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.5)
        pdf.cell(108.0, 5.5, "  PRINCIPAIS MOTIVOS DE IMPRODUTIVA", fill=True, new_x="LMARGIN", new_y="NEXT")

        top_mot = eq_unica.get("top_motivos_improd") or []
        if not top_mot:
            pdf.set_font("Helvetica", "", 7.5)
            pdf.set_text_color(*_COR_MUTED)
            pdf.cell(108.0, 5.5, "  Nenhuma improdutiva registrada neste recorte.", new_x="LMARGIN", new_y="NEXT")
        else:
            for i, m in enumerate(top_mot[:5]):
                pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
                pdf.set_text_color(*_COR_TEXTO)
                pdf.set_font("Helvetica", "", 7.3)
                pdf.cell(88.0, 5.2, _texto_pdf(f" {m['motivo']}", max_len=46), fill=True)
                pdf.set_font("Helvetica", "B", 7.3)
                pdf.cell(20.0, 5.2, _fmt_int(m["qtd"]), align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        # Selo LGPD no rodapé acima do footer
        pdf.set_xy(6.0, 198.0)
        pdf.set_font("Helvetica", "I", 6.2)
        pdf.set_text_color(*_COR_MUTED)
        pdf.cell(108.0, 4.0, "Relatorio agregado LGPD-safe (zero dados pessoais de moradores).", align="C")

        return bytes(pdf.output())

    # Modo Múltiplas Equipes: compacto multipágina 120x215mm
    pdf.set_auto_page_break(auto=True, margin=12.0)
    pdf.add_page()

    # Cabeçalho compacto
    pdf.set_fill_color(*_COR_PRIMARIA)
    pdf.rect(0, 0, PDF_MOBILE_LARGURA_MM, 24.0, style="F")
    pdf.set_xy(6.0, 4.0)
    pdf.set_font("Helvetica", "B", 11.0)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.cell(108.0, 5.5, "PRODUCAO & METAS - CORTE SERGIPE", new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(6.0, 10.5)
    pdf.set_font("Helvetica", "", 7.2)
    pdf.set_text_color(203, 213, 225)
    pdf.cell(108.0, 4.2, _texto_pdf(_resumo_filtros_texto(dados_painel, filtros), max_len=66), new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(6.0, 15.5)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.set_text_color(125, 211, 252)
    pdf.cell(
        108.0,
        4.2,
        _texto_pdf(
            f"Metas: Moto {_fmt_int(metas.get('Moto', 500))} | Carro {_fmt_int(metas.get('Carro', 60))} | "
            f"Na Meta: {kpis.get('equipes_bateram_meta', 0)}/{kpis.get('total_equipes', 0)}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    # KPIs 2x3
    y_kpi = 28.0
    card_w = 52.5
    card_h = 13.5
    gap = 3.0
    cards_spec = [
        ("Total OS", _fmt_int(kpis.get("total_os", 0)), _COR_SECUNDARIA),
        ("Concluidas", _fmt_int(kpis.get("concluidas", 0)), _COR_VERDE),
        ("Improdutivas", _fmt_int(kpis.get("improdutivas", 0)), _COR_VERMELHO),
        ("Taxa Execucao", _fmt_pct(kpis.get("taxa_execucao_pct", 0.0)), _COR_ACENTO),
        ("SLA no Prazo", _fmt_pct(kpis.get("sla_pct")), _COR_AMBAR),
        ("Faturamento", _fmt_brl_curto(kpis.get("faturamento_total", 0.0)), _COR_PRIMARIA),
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
            tamanho_valor=9.8,
            tamanho_titulo=6.0,
        )

    pdf.set_y(y_kpi + 3 * (card_h + 2.2) + 3.0)

    # Blocos por Regional -> Equipes
    for reg in regionais:
        if pdf.get_y() > 188.0:
            pdf.add_page()

        pdf.set_fill_color(*_COR_SECUNDARIA)
        pdf.set_text_color(*_COR_BRANCO)
        pdf.set_font("Helvetica", "B", 7.8)
        tit_reg = (
            f" {reg['regional'].upper()}  "
            f"({reg['total_equipes']} eq | {_fmt_int(reg['concluidas'])} concl | "
            f"Exec {_fmt_pct(reg['taxa_execucao_pct'])})"
        )
        pdf.cell(108.0, 5.8, _texto_pdf(tit_reg, max_len=62), fill=True, new_x="LMARGIN", new_y="NEXT")

        # Cabeçalho mini-tabela
        pdf.set_fill_color(*_COR_FUNDO_REG)
        pdf.set_text_color(*_COR_TEXTO)
        pdf.set_font("Helvetica", "B", 6.5)
        pdf.cell(44.0, 4.5, " Equipe", fill=True)
        pdf.cell(12.0, 4.5, "Veic", align="C", fill=True)
        pdf.cell(18.0, 4.5, "Conc/Meta", align="R", fill=True)
        pdf.cell(20.0, 4.5, "Progresso", align="C", fill=True)
        pdf.cell(14.0, 4.5, "Exec%", align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        for i, eq in enumerate(reg.get("equipes") or []):
            if pdf.get_y() > 196.0:
                pdf.add_page()
            y_row = pdf.get_y()
            pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
            pdf.set_text_color(*_COR_TEXTO)
            pdf.set_font("Helvetica", "", 6.7)
            pdf.cell(44.0, 5.2, _texto_pdf(f" {eq['nome_equipe']}", max_len=24), fill=True)
            pdf.cell(12.0, 5.2, eq["tipo_veiculo"][:4], align="C", fill=True)
            pdf.cell(18.0, 5.2, f"{_fmt_int(eq['concluidas'])}/{_fmt_int(eq['meta'])}", align="R", fill=True)
            pdf.cell(20.0, 5.2, "", fill=True)
            _desenhar_barra_progresso(pdf, 6.0 + 44.0 + 12.0 + 18.0 + 1.5, y_row + 1.3, 17.0, 2.6, eq["pct_meta"])
            pdf.set_xy(6.0 + 44.0 + 12.0 + 18.0 + 20.0, y_row)
            pdf.cell(14.0, 5.2, _fmt_pct(eq["taxa_execucao_pct"]), align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        pdf.ln(2.5)

    return bytes(pdf.output())


# -----------------------------------------------------------------------------
# 3. PDF A4 Clássico (Paisagem — 297 x 210 mm)
# -----------------------------------------------------------------------------
class _PDFA4Paisagem(FPDF):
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
        self.cell(190.0, 6.0, "RELATORIO EXECUTIVO DE PRODUCAO & METAS - BOT CORTE SERGIPE")
        self.set_font("Helvetica", "", 8.0)
        self.set_text_color(186, 230, 253)
        self.cell(87.0, 6.0, "Contrato Corte & Religacao | LGPD-Safe", align="R", new_x="LMARGIN", new_y="NEXT")

        self.set_xy(10.0, 11.0)
        self.set_font("Helvetica", "", 8.0)
        self.set_text_color(203, 213, 225)
        self.cell(277.0, 5.0, _texto_pdf(self._subtitulo, max_len=145), new_x="LMARGIN", new_y="NEXT")
        self.set_y(22.0)

    def footer(self) -> None:
        self.set_y(-10.0)
        self.set_font("Helvetica", "", 7.5)
        self.set_text_color(*_COR_MUTED)
        self.cell(190.0, 5.0, _texto_pdf(self._rodape_texto), align="L")
        self.cell(87.0, 5.0, f"Pagina {self.page_no()}/{{nb}}", align="R")


def _desenhar_cabecalho_tabela_a4(pdf: FPDF) -> None:
    pdf.set_fill_color(*_COR_SECUNDARIA)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 7.8)
    colunas = [
        ("Regional / Equipe (Colaborador)", 74.0, "L"),
        ("Veic.", 15.0, "C"),
        ("Total OS", 18.0, "R"),
        ("Concl.", 18.0, "R"),
        ("Improd.", 18.0, "R"),
        ("Exec.%", 17.0, "R"),
        ("SLA%", 16.0, "R"),
        ("Faturamento", 28.0, "R"),
        ("Meta", 16.0, "R"),
        ("Progresso Meta", 39.0, "C"),
        ("Media/Dia", 18.0, "R"),
    ]
    for tit, larg, align in colunas:
        pdf.cell(larg, 6.5, _texto_pdf(tit), align=align, fill=True)
    pdf.ln()


def gerar_pdf_a4_paisagem(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
    metas_config: dict[str, int] | None = None,
) -> bytes:
    """Gera relatório executivo em PDF A4 paisagem (297x210mm) com tabela hierárquica e barras de meta."""
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    metas = metas_config or dados_painel.get("metas_aplicadas") or {"Moto": 500, "Carro": 60}
    subtitulo = (
        f"{_resumo_filtros_texto(dados_painel, filtros)}  |  "
        f"Metas: Moto {_fmt_int(metas.get('Moto', 500))} / Carro {_fmt_int(metas.get('Carro', 60))}"
    )
    pdf = _PDFA4Paisagem(subtitulo, f"Bot Corte Sergipe - Emitido em {agora} (DuckDB local)")
    pdf.alias_nb_pages()
    pdf.add_page()

    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []

    # Faixa de 6 cartões KPI
    y_kpi = pdf.get_y()
    card_w = 44.0
    card_h = 15.0
    gap = 2.6
    cards_spec = [
        ("Total OS", _fmt_int(kpis.get("total_os", 0)), _COR_SECUNDARIA),
        ("Concluidas", _fmt_int(kpis.get("concluidas", 0)), _COR_VERDE),
        ("Improdutivas", _fmt_int(kpis.get("improdutivas", 0)), _COR_VERMELHO),
        ("Taxa Execucao", _fmt_pct(kpis.get("taxa_execucao_pct", 0.0)), _COR_ACENTO),
        ("SLA no Prazo", _fmt_pct(kpis.get("sla_pct")), _COR_AMBAR),
        ("Faturamento", _fmt_brl(kpis.get("faturamento_total", 0.0)), _COR_PRIMARIA),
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
            tamanho_valor=10.5 if len(val) <= 13 else 9.0,
            tamanho_titulo=6.5,
        )

    pdf.set_y(y_kpi + card_h + 4.5)
    _desenhar_cabecalho_tabela_a4(pdf)

    for reg in regionais:
        if pdf.get_y() > 184.0:
            pdf.add_page()
            _desenhar_cabecalho_tabela_a4(pdf)

        # Linha de subtotal da Regional
        y_reg = pdf.get_y()
        pdf.set_fill_color(*_COR_FUNDO_REG)
        pdf.set_text_color(*_COR_PRIMARIA)
        pdf.set_font("Helvetica", "B", 7.8)
        pdf.cell(
            74.0,
            6.2,
            _texto_pdf(f"REGIONAL: {reg['regional'].upper()} ({reg['total_equipes']} eq.)", max_len=40),
            fill=True,
        )
        pdf.cell(15.0, 6.2, f"{reg['equipes_bateram_meta']}/{reg['total_equipes']}", align="C", fill=True)
        pdf.cell(18.0, 6.2, _fmt_int(reg["total_os"]), align="R", fill=True)
        pdf.cell(18.0, 6.2, _fmt_int(reg["concluidas"]), align="R", fill=True)
        pdf.cell(18.0, 6.2, _fmt_int(reg["improdutivas"]), align="R", fill=True)
        pdf.cell(17.0, 6.2, _fmt_pct(reg["taxa_execucao_pct"]), align="R", fill=True)
        pdf.cell(16.0, 6.2, _fmt_pct(reg["sla_pct"]), align="R", fill=True)
        pdf.cell(28.0, 6.2, _fmt_brl(reg["faturamento"]), align="R", fill=True)
        pdf.cell(16.0, 6.2, _fmt_int(reg["meta_total"]), align="R", fill=True)
        pdf.cell(39.0, 6.2, "", fill=True)
        _desenhar_barra_progresso(pdf, 10.0 + 220.0 + 1.5, y_reg + 1.5, 22.0, 3.2, reg["pct_meta"])
        pdf.set_xy(10.0 + 220.0 + 24.5, y_reg)
        pdf.set_text_color(*_cor_progresso(reg["pct_meta"]))
        pdf.cell(14.5, 6.2, _fmt_pct(reg["pct_meta"]), align="R")
        pdf.set_xy(10.0 + 259.0, y_reg)
        pdf.set_text_color(*_COR_PRIMARIA)
        pdf.cell(18.0, 6.2, "-", align="R", fill=True)
        pdf.ln()

        # Linhas das equipes da Regional
        for i, eq in enumerate(reg.get("equipes") or []):
            if pdf.get_y() > 188.0:
                pdf.add_page()
                _desenhar_cabecalho_tabela_a4(pdf)

            y_row = pdf.get_y()
            pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
            pdf.set_text_color(*_COR_TEXTO)
            pdf.set_font("Helvetica", "", 7.5)
            cod_prefix = f"[{eq['codigo_equipe_norm']}] " if eq.get("codigo_equipe_norm") else ""
            pdf.cell(74.0, 5.6, _texto_pdf(f"   {cod_prefix}{eq['nome_equipe']}", max_len=42), fill=True)
            pdf.cell(15.0, 5.6, eq["tipo_veiculo"], align="C", fill=True)
            pdf.cell(18.0, 5.6, _fmt_int(eq["total_os"]), align="R", fill=True)
            pdf.cell(18.0, 5.6, _fmt_int(eq["concluidas"]), align="R", fill=True)
            pdf.cell(18.0, 5.6, _fmt_int(eq["improdutivas"]), align="R", fill=True)
            pdf.cell(17.0, 5.6, _fmt_pct(eq["taxa_execucao_pct"]), align="R", fill=True)
            pdf.cell(16.0, 5.6, _fmt_pct(eq["sla_pct"]), align="R", fill=True)
            pdf.cell(28.0, 5.6, _fmt_brl(eq["faturamento"]), align="R", fill=True)
            pdf.cell(16.0, 5.6, _fmt_int(eq["meta"]), align="R", fill=True)
            pdf.cell(39.0, 5.6, "", fill=True)
            _desenhar_barra_progresso(pdf, 10.0 + 220.0 + 1.5, y_row + 1.4, 22.0, 2.8, eq["pct_meta"])
            pdf.set_xy(10.0 + 220.0 + 24.5, y_row)
            pdf.set_font("Helvetica", "B", 7.3)
            pdf.set_text_color(*_cor_progresso(eq["pct_meta"]))
            pdf.cell(14.5, 5.6, _fmt_pct(eq["pct_meta"]), align="R")
            pdf.set_xy(10.0 + 259.0, y_row)
            pdf.set_font("Helvetica", "", 7.5)
            pdf.set_text_color(*_COR_TEXTO)
            pdf.cell(18.0, 5.6, str(eq["media_diaria"]).replace(".", ","), align="R", fill=True)
            pdf.ln()

    # Total Geral
    if pdf.get_y() > 186.0:
        pdf.add_page()
        _desenhar_cabecalho_tabela_a4(pdf)

    pdf.set_fill_color(*_COR_PRIMARIA)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 8.0)
    pdf.cell(74.0, 6.8, f"TOTAL GERAL ({kpis.get('total_equipes', 0)} equipes)", fill=True)
    pdf.cell(15.0, 6.8, f"{kpis.get('equipes_bateram_meta', 0)}/{kpis.get('total_equipes', 0)}", align="C", fill=True)
    pdf.cell(18.0, 6.8, _fmt_int(kpis.get("total_os", 0)), align="R", fill=True)
    pdf.cell(18.0, 6.8, _fmt_int(kpis.get("concluidas", 0)), align="R", fill=True)
    pdf.cell(18.0, 6.8, _fmt_int(kpis.get("improdutivas", 0)), align="R", fill=True)
    pdf.cell(17.0, 6.8, _fmt_pct(kpis.get("taxa_execucao_pct", 0.0)), align="R", fill=True)
    pdf.cell(16.0, 6.8, _fmt_pct(kpis.get("sla_pct")), align="R", fill=True)
    pdf.cell(28.0, 6.8, _fmt_brl(kpis.get("faturamento_total", 0.0)), align="R", fill=True)
    pdf.cell(16.0, 6.8, _fmt_int(kpis.get("meta_total", 0)), align="R", fill=True)
    pdf.cell(39.0, 6.8, _fmt_pct(kpis.get("pct_meta_geral", 0.0)), align="C", fill=True)
    pdf.cell(18.0, 6.8, "-", align="R", fill=True)
    pdf.ln()

    return bytes(pdf.output())
