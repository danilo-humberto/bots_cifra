"""Conferência manual das extrações de Corte e Cadastro antes de gravar o lote."""

import hashlib

import duckdb
import streamlit as st

from core.contratos import CONTRATO_CADASTRO, CONTRATO_CORTE
from dominio.corte.diarias import (
    REGIONAIS, conferir_lote, importar_lote, ler_diaria, prever_faturamento_cadastro, sugerir_regional,
)


def renderizar_diarias(caminho, *, contrato_id=CONTRATO_CORTE) -> bool:
    cadastro = contrato_id == CONTRATO_CADASTRO
    chave_aviso = f"diarias_aviso_{contrato_id}"
    chave_rodada = f"diarias_rodada_{contrato_id}"
    with st.container(border=True):
        st.subheader("Importar produção diária de Cadastro" if cadastro else "Importar produção diária de Corte")
        st.caption(
            "Envie a extração acumulada completa de cada regional, com a coluna Recurso. "
            "Cada arquivo substitui somente o dia e a regional indicados. "
            "O horário de extração não vem no modelo. Confira se escolheu a versão mais recente."
        )
        if cadastro:
            st.caption(
                "Também aceita Equipe no lugar de Recurso. Valor Item preenchido prevalece para OS encerradas. "
                "Sem ele, usamos a tabela de Cadastro e R$ 11,82 por visita improdutiva, "
                "com R$ 0,00 para Inexistência de Rede - Postergar."
            )
        if aviso := st.session_state.pop(chave_aviso, None):
            st.success(aviso)
        rodada = st.session_state.get(chave_rodada, 0)
        arquivos = st.file_uploader(
            "Bases diárias (.xlsx ou .csv)", type=["xlsx", "csv"], accept_multiple_files=True,
            help="Pode misturar Excel e CSV. Use ponto e vírgula, vírgula ou tabulação no CSV.",
            key=f"diarias_upload_{contrato_id}_{rodada}",
        )
        if not arquivos:
            return False
        lote = []
        for i, arq in enumerate(arquivos):
            sugerida = sugerir_regional(arq.name)
            regional = st.selectbox(
                f"Regional de {arq.name}", REGIONAIS,
                index=REGIONAIS.index(sugerida) if sugerida else None,
                placeholder="Selecione a regional", key=f"reg_{contrato_id}_{rodada}_{i}_{arq.file_id}",
            )
            if not regional:
                continue
            if sugerida and regional != sugerida:
                st.warning(f"O nome indica {sugerida}. A carga será feita em {regional}.")
            try:
                lote.append(ler_diaria(arq.name, arq.getvalue(), regional, contrato_id=contrato_id))
            except ValueError as exc:
                st.error(f"{arq.name} — {exc}")
        if len(lote) != len(arquivos):
            return False

        try:
            estados = conferir_lote(caminho, lote)
            previa = prever_faturamento_cadastro(caminho, lote, estados) if cadastro else None
        except ValueError as exc:
            st.error(str(exc))
            return False
        except duckdb.Error:
            st.error("Não foi possível consultar o banco. Tente novamente.")
            return False

        linhas = []
        avisos = []
        concluidas_por_dia = set()
        for i, (d, anterior) in enumerate(zip(lote, estados)):
            if anterior and (len(d.ordens) < anterior.quantidade or d.concluidas < anterior.concluidas):
                avisos.append(f"{d.regional} em {d.dia:%d/%m} tem menos OS ou conclusões que a carga anterior.")
            elif d.ordens.empty:
                avisos.append(f"{d.regional} em {d.dia:%d/%m} não contém OS válidas.")
            encerradas = d.ordens.loc[d.ordens["_status_norm"] == "concluido", "ordem_servico"]
            chaves = {(d.dia, numero) for numero in encerradas}
            if len(chaves) < len(encerradas) or chaves & concluidas_por_dia:
                avisos.append(f"Há OS concluídas repetidas em {d.dia:%d/%m} no lote. Confira o faturamento antes de prosseguir.")
            concluidas_por_dia.update(chaves)
            linhas.append({
                "Regional": d.regional, "Dia": d.dia.strftime("%d/%m/%Y"), "Ciclo": d.ciclo,
                "OS anteriores": anterior.quantidade if anterior else 0, "OS na base": len(d.ordens),
                "Concluídas": d.concluidas, "Não concluídas": int((d.ordens["_status_norm"] == "nao concluido").sum()),
                "Auxiliares": len(d.auxiliares), "Canceladas": d.canceladas,
                "Ação": "Manter" if anterior and anterior.assinatura == d.assinatura else
                        "Substituir" if anterior else "Adicionar",
                "Arquivo": d.nome,
            })
            if previa is not None:
                financeiro = previa[i]
                linhas[-1]["Faturamento (R$)"] = f"{financeiro.valor:.2f}".replace(".", ",")
                linhas[-1]["Sem preço"] = financeiro.sem_preco
                if financeiro.sem_preco:
                    avisos.append(f"{d.regional} tem {financeiro.sem_preco} OS sem preço. O faturamento é parcial.")
                sem_codigo = int(d.ordens["_codigo_equipe_norm"].isna().sum())
                if sem_codigo:
                    avisos.append(f"{d.regional} tem {sem_codigo} OS com recurso sem código. "
                                  "O valor entra no total, sem vínculo automático com o operador.")
                sem_motivo = d.ordens["_status_norm"].eq("nao concluido") & d.ordens.motivo_nao_execucao.isna()
                if sem_motivo.any():
                    avisos.append(f"{d.regional} tem {int(sem_motivo.sum())} visitas improdutivas sem motivo. Confira a remuneração.")
        st.dataframe(linhas, hide_index=True, width="stretch")
        st.caption("Canceladas são descartadas. Atividades sem OS ficam separadas na Auditoria.")
        if all(linha["Ação"] == "Manter" for linha in linhas):
            st.info("Todos os arquivos já estão atualizados.")
            return False
        # A confirmação do navegador só vale para as versões exibidas naquela prévia.
        chave = hashlib.sha256(repr((contrato_id, estados, previa, [(d.assinatura, d.regional) for d in lote])).encode()).hexdigest()
        if avisos:
            for aviso in avisos:
                st.warning(aviso)
            if not st.checkbox("Conferi os avisos e quero usar esta extração.", key=f"avisos_{chave}"):
                return False
        if not st.button("Confirmar importação diária", type="primary", key=f"importar_{chave}"):
            return False
        try:
            importar_lote(caminho, lote, estados, previa=previa)
        except ValueError as exc:
            st.error(str(exc))
            return False
        except duckdb.Error:
            st.error("O lote não foi gravado. Confira se há outra importação em andamento e tente novamente.")
            return False
        st.session_state[chave_rodada] = rodada + 1
        st.session_state[chave_aviso] = f"Importação concluída. {sum(len(d.ordens) for d in lote)} registros de OS no lote."
        return True
