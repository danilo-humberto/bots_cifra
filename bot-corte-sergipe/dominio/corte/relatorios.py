"""Geradores de resumo para WhatsApp e relatório PDF A4 Paisagem (297x210mm).

Todos os relatórios consomem exclusivamente o payload agregado LGPD-safe produzido por
`banco.consultar_painel_producao_banco(...)`, sem nunca expor dados pessoais de moradores.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fpdf import FPDF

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


def _consolidar_equipes_para_ranking(
    equipes: list[dict[str, Any]],
    *,
    tipo_meta: str = "os",
) -> list[dict[str, Any]]:
    """Consolida equipes que atuaram em múltiplas regionais para evitar distorção no ranking."""
    eh_fat = tipo_meta == "faturamento"
    grupos: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in equipes:
        nome = str(item.get("nome_equipe") or "").strip()
        veiculo_norm = str(item.get("tipo_veiculo") or "").strip().casefold()
        grupos.setdefault((nome, veiculo_norm), []).append(item)

    consolidadas: list[dict[str, Any]] = []
    for grupo in grupos.values():
        primeiro = grupo[0]
        if len(grupo) == 1:
            copia = dict(primeiro)
            copia["regional"] = str(copia.get("regional") or "").strip() or "Sem Regional"
            consolidadas.append(copia)
            continue

        concluidas = sum(int(i.get("concluidas", 0) or 0) for i in grupo)
        faturamento = round(sum(float(i.get("faturamento", 0.0) or 0.0) for i in grupo), 2)
        meta = (
            round(max(float(i.get("meta", 0.0) or 0.0) for i in grupo), 2)
            if eh_fat
            else max(int(i.get("meta", 0) or 0) for i in grupo)
        )
        realizado = faturamento if eh_fat else concluidas
        pct_meta = round((realizado / meta) * 100.0, 1) if meta > 0 else 0.0
        saldo_meta = (
            round(max(0.0, float(meta) - float(realizado)), 2)
            if eh_fat
            else max(0, int(meta) - concluidas)
        )
        bateu_meta = realizado >= meta if meta > 0 else True

        regionais_unicas: list[str] = []
        for i in grupo:
            reg = str(i.get("regional") or "").strip()
            if reg and reg not in regionais_unicas:
                regionais_unicas.append(reg)

        consolidadas.append(
            {
                "nome_equipe": str(primeiro.get("nome_equipe") or "").strip(),
                "tipo_veiculo": str(primeiro.get("tipo_veiculo") or "").strip(),
                "regional": " / ".join(regionais_unicas) if regionais_unicas else "Sem Regional",
                "concluidas": concluidas,
                "faturamento": faturamento,
                "meta": meta,
                "pct_meta": pct_meta,
                "saldo_meta": saldo_meta,
                "bateu_meta": bateu_meta,
            }
        )

    return consolidadas


def _formatar_bloco_piores_veiculo(
    equipes_consolidadas: list[dict[str, Any]],
    *,
    tipo_veiculo: str,
    titulo: str,
    limite: int = 10,
    tipo_meta: str = "os",
) -> list[str]:
    """Formata o ranking das piores equipes para um tipo de veículo específico."""
    eh_fat = tipo_meta == "faturamento"
    filtradas = [
        e
        for e in equipes_consolidadas
        if str(e.get("tipo_veiculo") or "").strip().casefold() == tipo_veiculo.casefold()
    ]
    if not filtradas:
        return []

    piores = sorted(
        filtradas,
        key=lambda e: (
            float(e.get("pct_meta", 0.0)),
            float(e.get("faturamento", 0.0)) if eh_fat else int(e.get("concluidas", 0)),
            -float(e.get("saldo_meta", 0.0)),
            str(e.get("nome_equipe") or ""),
        ),
    )[:limite]

    linhas: list[str] = ["", titulo]
    for idx, e in enumerate(piores, start=1):
        realizado_txt = _fmt_brl(e.get("faturamento", 0.0)) if eh_fat else _fmt_int(e["concluidas"])
        meta_txt = _fmt_brl(e["meta"]) if eh_fat else _fmt_int(e["meta"])
        saldo_txt = _fmt_brl(e["saldo_meta"]) if eh_fat else _fmt_int(e["saldo_meta"])
        if e.get("bateu_meta"):
            linhas.append(
                f"{idx}. ✅ *{e['nome_equipe']}* ({e['regional']}): "
                f"{realizado_txt}/{meta_txt} ({_fmt_pct(e['pct_meta'])}) — meta batida"
            )
        else:
            linhas.append(
                f"{idx}. 🔻 *{e['nome_equipe']}* ({e['regional']}): "
                f"{realizado_txt}/{meta_txt} ({_fmt_pct(e['pct_meta'])}) — "
                f"faltam {saldo_txt}"
            )
    return linhas


# -----------------------------------------------------------------------------
# 1. Resumo Estruturado para WhatsApp
# -----------------------------------------------------------------------------
def gerar_resumo_whatsapp(
    dados_painel: dict[str, Any],
    *,
    filtros: dict[str, Any] | None = None,
    metas_config: dict[str, int | float] | None = None,
    nome_contrato: str = "CORTE SERGIPE",
    nome_sistema: str = "Bot Corte Sergipe",
    tipo_meta: str | None = None,
) -> str:
    """Gera texto estruturado pronto para colar nos grupos de coordenação do WhatsApp."""
    kpis = dados_painel.get("kpis") or {}
    regionais = dados_painel.get("regionais") or []
    equipes = dados_painel.get("equipes") or []
    eq_unica = dados_painel.get("detalhes_equipe_unica")
    tipo_meta_ef = (
        "faturamento"
        if str(tipo_meta or dados_painel.get("tipo_meta") or "").strip().lower() == "faturamento"
        else "os"
    )
    eh_fat = tipo_meta_ef == "faturamento"
    metas = metas_config or dados_painel.get("metas_aplicadas") or (
        {"Moto": 10000, "Carro": 24000} if eh_fat else {"Moto": 500, "Carro": 60}
    )
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")

    meta_moto_txt = _fmt_brl(metas.get("Moto", 10000)) if eh_fat else _fmt_int(metas.get("Moto", 500))
    meta_carro_txt = _fmt_brl(metas.get("Carro", 24000)) if eh_fat else _fmt_int(metas.get("Carro", 60))

    linhas: list[str] = [
        f"⚡ *RESUMO DE PRODUÇÃO & METAS — {nome_contrato}*",
        f"📅 *{_resumo_filtros_texto(dados_painel, filtros)}*",
        f"🎯 Metas: Moto {meta_moto_txt} | Carro {meta_carro_txt}",
        "",
        "📊 *INDICADORES CONSOLIDADOS*",
        f"• Total OS: *{_fmt_int(kpis.get('total_os', 0))}*",
        f"• Concluídas: *{_fmt_int(kpis.get('concluidas', 0))}* ({_fmt_pct(kpis.get('taxa_execucao_pct', 0.0))} execução)",
        f"• Improdutivas: *{_fmt_int(kpis.get('improdutivas', 0))}*",
        f"• SLA no Prazo: *{_fmt_pct(kpis.get('sla_pct'))}*",
        f"• Faturamento: *{_fmt_brl(kpis.get('faturamento_total', 0.0))}*",
    ]

    if eq_unica is not None:
        if eh_fat:
            status_meta = (
                "✅ META BATIDA"
                if eq_unica["bateu_meta"]
                else f"⚠️ Faltam {_fmt_brl(eq_unica['saldo_meta'])}"
            )
            media_fat = eq_unica.get("media_diaria_faturamento", 0.0)
            linhas.extend(
                [
                    "",
                    f"👤 *EQUIPE: {eq_unica['nome_equipe']}* ({eq_unica['tipo_veiculo']})",
                    f"• Meta: *{_fmt_brl(eq_unica['faturamento'])} / {_fmt_brl(eq_unica['meta'])}* ({_fmt_pct(eq_unica['pct_meta'])}) — {status_meta}",
                    f"• Ritmo: *{_fmt_int(eq_unica['dias_trabalhados'])}* dia(s) trabalhado(s) | Média *{_fmt_brl(media_fat)}*/dia",
                ]
            )
        else:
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
            equipes_rank = _consolidar_equipes_para_ranking(equipes, tipo_meta=tipo_meta_ef)
            linhas.extend(
                _formatar_bloco_piores_veiculo(
                    equipes_rank,
                    tipo_veiculo="Carro",
                    titulo="🚗 *TOP 10 PIORES EQUIPES — CARRO*",
                    limite=10,
                    tipo_meta=tipo_meta_ef,
                )
            )
            linhas.extend(
                _formatar_bloco_piores_veiculo(
                    equipes_rank,
                    tipo_veiculo="Moto",
                    titulo="🏍️ *TOP 10 PIORES EQUIPES — MOTO*",
                    limite=10,
                    tipo_meta=tipo_meta_ef,
                )
            )

    linhas.extend(["", f"_Gerado via {nome_sistema} em {agora}_"])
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
# 2. PDF A4 Clássico (Paisagem — 297 x 210 mm)
# -----------------------------------------------------------------------------
class _PDFA4Paisagem(FPDF):
    def __init__(
        self,
        subtitulo: str,
        rodape_texto: str,
        *,
        nome_sistema: str = "BOT CORTE SERGIPE",
        titulo_contrato: str = "Contrato Corte & Religacao",
        cor_primaria: tuple[int, int, int] = _COR_PRIMARIA,
    ) -> None:
        super().__init__(orientation="L", unit="mm", format="A4")
        self._subtitulo = subtitulo
        self._rodape_texto = rodape_texto
        self._nome_sistema = nome_sistema
        self._titulo_contrato = titulo_contrato
        self._cor_primaria = cor_primaria
        self.set_margins(10.0, 10.0, 10.0)
        self.set_auto_page_break(auto=True, margin=14.0)

    def header(self) -> None:
        self.set_fill_color(*self._cor_primaria)
        self.rect(0, 0, 297.0, 19.0, style="F")
        self.set_xy(10.0, 3.5)
        self.set_font("Helvetica", "B", 12.0)
        self.set_text_color(*_COR_BRANCO)
        self.cell(190.0, 6.0, _texto_pdf(f"RELATORIO EXECUTIVO DE PRODUCAO & METAS - {self._nome_sistema}"))
        self.set_font("Helvetica", "", 8.0)
        self.set_text_color(186, 230, 253)
        self.cell(87.0, 6.0, _texto_pdf(self._titulo_contrato), align="R", new_x="LMARGIN", new_y="NEXT")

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


def _desenhar_cabecalho_tabela_a4(pdf: FPDF, *, eh_fat: bool = False) -> None:
    pdf.set_fill_color(*_COR_SECUNDARIA)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 7.8)
    if eh_fat:
        colunas = [
            ("Regional / Equipe (Colaborador)", 68.0, "L"),
            ("Veic.", 14.0, "C"),
            ("Total OS", 16.0, "R"),
            ("Concl.", 16.0, "R"),
            ("Improd.", 16.0, "R"),
            ("Exec.%", 16.0, "R"),
            ("SLA%", 15.0, "R"),
            ("Faturamento", 28.0, "R"),
            ("Meta (R$)", 26.0, "R"),
            ("Progresso Meta", 39.0, "C"),
            ("Media R$/Dia", 23.0, "R"),
        ]
    else:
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
    metas_config: dict[str, int | float] | None = None,
    nome_sistema: str = "BOT CORTE SERGIPE",
    titulo_contrato: str = "Contrato Corte & Religacao",
    tipo_meta: str | None = None,
) -> bytes:
    """Gera relatório executivo em PDF A4 paisagem (297x210mm) com tabela hierárquica e barras de meta."""
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    tipo_meta_ef = (
        "faturamento"
        if str(tipo_meta or dados_painel.get("tipo_meta") or "").strip().lower() == "faturamento"
        else "os"
    )
    eh_fat = tipo_meta_ef == "faturamento"
    metas = metas_config or dados_painel.get("metas_aplicadas") or (
        {"Moto": 10000, "Carro": 24000} if eh_fat else {"Moto": 500, "Carro": 60}
    )
    meta_moto_txt = _fmt_brl(metas.get("Moto", 10000)) if eh_fat else _fmt_int(metas.get("Moto", 500))
    meta_carro_txt = _fmt_brl(metas.get("Carro", 24000)) if eh_fat else _fmt_int(metas.get("Carro", 60))
    subtitulo = (
        f"{_resumo_filtros_texto(dados_painel, filtros)}  |  "
        f"Metas: Moto {meta_moto_txt} / Carro {meta_carro_txt}"
    )
    eh_cadastro = "CADASTRO" in nome_sistema.upper() or "CADASTRO" in titulo_contrato.upper()
    cor_tema = (76, 29, 149) if eh_cadastro else _COR_PRIMARIA
    rodape_nome = "Bot Cadastro Sergipe" if eh_cadastro else "Bot Corte Sergipe"
    pdf = _PDFA4Paisagem(
        subtitulo,
        f"{rodape_nome} - Emitido em {agora}",
        nome_sistema=nome_sistema,
        titulo_contrato=titulo_contrato,
        cor_primaria=cor_tema,
    )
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
        ("Faturamento", _fmt_brl(kpis.get("faturamento_total", 0.0)), cor_tema),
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
    _desenhar_cabecalho_tabela_a4(pdf, eh_fat=eh_fat)

    w_nome = 68.0 if eh_fat else 74.0
    w_veic = 14.0 if eh_fat else 15.0
    w_num = 16.0 if eh_fat else 18.0
    w_exec = 16.0 if eh_fat else 17.0
    w_sla = 15.0 if eh_fat else 16.0
    w_fat = 28.0
    w_meta = 26.0 if eh_fat else 16.0
    w_prog = 39.0
    w_med = 23.0 if eh_fat else 18.0
    x_prog = 10.0 + w_nome + w_veic + 3 * w_num + w_exec + w_sla + w_fat + w_meta
    x_med = x_prog + w_prog

    for reg in regionais:
        if pdf.get_y() > 184.0:
            pdf.add_page()
            _desenhar_cabecalho_tabela_a4(pdf, eh_fat=eh_fat)

        # Linha de subtotal da Regional
        y_reg = pdf.get_y()
        pdf.set_fill_color(*_COR_FUNDO_REG)
        pdf.set_text_color(*cor_tema)
        pdf.set_font("Helvetica", "B", 7.8)
        pdf.cell(
            w_nome,
            6.2,
            _texto_pdf(f"REGIONAL: {reg['regional'].upper()} ({reg['total_equipes']} eq.)", max_len=36 if eh_fat else 40),
            fill=True,
        )
        pdf.cell(w_veic, 6.2, f"{reg['equipes_bateram_meta']}/{reg['total_equipes']}", align="C", fill=True)
        pdf.cell(w_num, 6.2, _fmt_int(reg["total_os"]), align="R", fill=True)
        pdf.cell(w_num, 6.2, _fmt_int(reg["concluidas"]), align="R", fill=True)
        pdf.cell(w_num, 6.2, _fmt_int(reg["improdutivas"]), align="R", fill=True)
        pdf.cell(w_exec, 6.2, _fmt_pct(reg["taxa_execucao_pct"]), align="R", fill=True)
        pdf.cell(w_sla, 6.2, _fmt_pct(reg["sla_pct"]), align="R", fill=True)
        pdf.cell(w_fat, 6.2, _fmt_brl(reg["faturamento"]), align="R", fill=True)
        meta_reg_txt = _fmt_brl(reg["meta_total"]) if eh_fat else _fmt_int(reg["meta_total"])
        pdf.cell(w_meta, 6.2, meta_reg_txt, align="R", fill=True)
        pdf.cell(w_prog, 6.2, "", fill=True)
        _desenhar_barra_progresso(pdf, x_prog + 1.5, y_reg + 1.5, 22.0, 3.2, reg["pct_meta"])
        pdf.set_xy(x_prog + 24.5, y_reg)
        pdf.set_text_color(*_cor_progresso(reg["pct_meta"]))
        pdf.cell(14.5, 6.2, _fmt_pct(reg["pct_meta"]), align="R")
        pdf.set_xy(x_med, y_reg)
        pdf.set_text_color(*cor_tema)
        pdf.cell(w_med, 6.2, "-", align="R", fill=True)
        pdf.ln()

        # Linhas das equipes da Regional
        for i, eq in enumerate(reg.get("equipes") or []):
            if pdf.get_y() > 188.0:
                pdf.add_page()
                _desenhar_cabecalho_tabela_a4(pdf, eh_fat=eh_fat)

            y_row = pdf.get_y()
            pdf.set_fill_color(*(_COR_ZEBRA if i % 2 == 0 else _COR_BRANCO))
            pdf.set_text_color(*_COR_TEXTO)
            pdf.set_font("Helvetica", "", 7.5)
            cod_prefix = f"[{eq['codigo_equipe_norm']}] " if eq.get("codigo_equipe_norm") else ""
            pdf.cell(w_nome, 5.6, _texto_pdf(f"   {cod_prefix}{eq['nome_equipe']}", max_len=38 if eh_fat else 42), fill=True)
            pdf.cell(w_veic, 5.6, eq["tipo_veiculo"], align="C", fill=True)
            pdf.cell(w_num, 5.6, _fmt_int(eq["total_os"]), align="R", fill=True)
            pdf.cell(w_num, 5.6, _fmt_int(eq["concluidas"]), align="R", fill=True)
            pdf.cell(w_num, 5.6, _fmt_int(eq["improdutivas"]), align="R", fill=True)
            pdf.cell(w_exec, 5.6, _fmt_pct(eq["taxa_execucao_pct"]), align="R", fill=True)
            pdf.cell(w_sla, 5.6, _fmt_pct(eq["sla_pct"]), align="R", fill=True)
            pdf.cell(w_fat, 5.6, _fmt_brl(eq["faturamento"]), align="R", fill=True)
            meta_eq_txt = _fmt_brl(eq["meta"]) if eh_fat else _fmt_int(eq["meta"])
            pdf.cell(w_meta, 5.6, meta_eq_txt, align="R", fill=True)
            pdf.cell(w_prog, 5.6, "", fill=True)
            _desenhar_barra_progresso(pdf, x_prog + 1.5, y_row + 1.4, 22.0, 2.8, eq["pct_meta"])
            pdf.set_xy(x_prog + 24.5, y_row)
            pdf.set_font("Helvetica", "B", 7.3)
            pdf.set_text_color(*_cor_progresso(eq["pct_meta"]))
            pdf.cell(14.5, 5.6, _fmt_pct(eq["pct_meta"]), align="R")
            pdf.set_xy(x_med, y_row)
            pdf.set_font("Helvetica", "", 7.5)
            pdf.set_text_color(*_COR_TEXTO)
            med_txt = (
                _fmt_brl(eq.get("media_diaria_faturamento", 0.0))
                if eh_fat
                else str(eq["media_diaria"]).replace(".", ",")
            )
            pdf.cell(w_med, 5.6, med_txt, align="R", fill=True)
            pdf.ln()

    # Total Geral
    if pdf.get_y() > 186.0:
        pdf.add_page()
        _desenhar_cabecalho_tabela_a4(pdf, eh_fat=eh_fat)

    pdf.set_fill_color(*cor_tema)
    pdf.set_text_color(*_COR_BRANCO)
    pdf.set_font("Helvetica", "B", 8.0)
    pdf.cell(w_nome, 6.8, f"TOTAL GERAL ({kpis.get('total_equipes', 0)} equipes)", fill=True)
    pdf.cell(w_veic, 6.8, f"{kpis.get('equipes_bateram_meta', 0)}/{kpis.get('total_equipes', 0)}", align="C", fill=True)
    pdf.cell(w_num, 6.8, _fmt_int(kpis.get("total_os", 0)), align="R", fill=True)
    pdf.cell(w_num, 6.8, _fmt_int(kpis.get("concluidas", 0)), align="R", fill=True)
    pdf.cell(w_num, 6.8, _fmt_int(kpis.get("improdutivas", 0)), align="R", fill=True)
    pdf.cell(w_exec, 6.8, _fmt_pct(kpis.get("taxa_execucao_pct", 0.0)), align="R", fill=True)
    pdf.cell(w_sla, 6.8, _fmt_pct(kpis.get("sla_pct")), align="R", fill=True)
    pdf.cell(w_fat, 6.8, _fmt_brl(kpis.get("faturamento_total", 0.0)), align="R", fill=True)
    meta_geral_txt = _fmt_brl(kpis.get("meta_total", 0)) if eh_fat else _fmt_int(kpis.get("meta_total", 0))
    pdf.cell(w_meta, 6.8, meta_geral_txt, align="R", fill=True)
    pdf.cell(w_prog, 6.8, _fmt_pct(kpis.get("pct_meta_geral", 0.0)), align="C", fill=True)
    pdf.cell(w_med, 6.8, "-", align="R", fill=True)
    pdf.ln()

    return bytes(pdf.output())
