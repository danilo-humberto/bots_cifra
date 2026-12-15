"""Testes da Fase 7 — Arquitetura Multi-Contrato, Capacidades e Motor de Dados FTE."""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import dominio.fte.banco as banco_fte  # noqa: E402
from dominio.fte.agentes_padrao import AGENTES_FTE_PADRAO  # noqa: E402
from dominio.corte.banco import BANCO_PADRAO_PATH  # noqa: E402
from core.config import (  # noqa: E402
    CONFIG_FTE_PADRAO_PATH,
    CONFIG_PADRAO_PATH,
    META_AGENTE_FTE_PADRAO,
    carregar_config,
    carregar_config_fte,
    config_fte_padrao,
    salvar_config,
    salvar_config_fte,
    sanitizar_config_fte,
)
from core.contratos import (  # noqa: E402
    CAMPOS_CAPACIDADE,
    CONTRATO_CORTE,
    CONTRATO_FTE,
    CONTRATOS_VALIDOS,
    descrever_capacidades_ausentes,
    listar_contratos,
    mensagem_capacidade_ausente,
    obter_contrato,
    resumo_capacidades_para_ui,
    verificar_capacidade,
)


def _montar_csv_bytes(
    linhas: list[dict[str, str]],
    encoding: str = "utf-8-sig",
    coluna_vazia_final: bool = True,
) -> bytes:
    """Gera CSV separado por `;` simulando exatamente o relatório de Recadastro."""
    colunas = [
        "NRVISITA",
        "NRVISITAORIGINAL",
        "AGENTE",
        "SITUACAO",
        "FASE",
        "LIGACAO",
        "LATITUDE",
        "LONGITUDE",
        "DATAHORAFIM",
        "tipoApontamento",
        "tipoApontamento_Sl_rec",
        "fraudeConstatada",
        "estado",
        "municipio",
        "cmrClas_municipio",
        "municipio_Sl_rec",
        "bairro",
        "cmrClas_Bairro",
        "bairro_Sl_rec",
        "sitImovel",
        "cmrClas_sitImovel",
        "sitImovel_Sl_rec",
        "categoriaPrincipal_Sl_rec",
        "cmrClas_categoriaPrincipal",
        "qntdEconomias_Sl_rec",
        "cmrClas_qtdEconomias",
        "fonteAguaPropria",
        "cmrClas_fonteAguaPropria",
        "fonAguaProria_Sl_rec",
        "caixaInspecao",
        "caixaInspecao_Sl_rec",
        "possuiCaixaInspecao",
        "matricula",
        "possuiHidrometro",
        "sp_AlvoSupressao",
        "moradorCpfCnpj_Sl_rec",
        "nomeMorador_Sl_rec",
        "nomeMae_Sl_rec",
        "nomePai_Sl_rec",
        "dataNascimento_Sl_rec",
        "telefoneCelular_Sl_rec",
        "email_sl_rec",
        "endereco",
        "cmrClas_endereco",
        "endereco_Sl_rec",
        "numImovel",
        "cmrClas_´numImovel",
        "numImovel_Sl_rec",
        "complemento",
        "cmrClas_complemento",
        "complemento_Sl_rec",
        "cep",
        "cep_Sl_rec",
        "numHidrometro",
        "cmrClas_numHidrometro",
        "observacao",
        "cmrClas_observacao",
        "observacao_Sl_rec",
    ]
    buf = io.StringIO()
    if coluna_vazia_final:
        buf.write(";".join(colunas) + ";\n")
        for row in linhas:
            vals = [row.get(c, "") for c in colunas]
            buf.write(";".join(vals) + ";\n")
    else:
        writer = csv.DictWriter(buf, fieldnames=colunas, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for row in linhas:
            writer.writerow({c: row.get(c, "") for c in colunas})
    return buf.getvalue().encode(encoding)


def _montar_xlsx_bytes(linhas: list[dict[str, str]]) -> bytes:
    df = pd.DataFrame(linhas)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Recadastro")
    return buf.getvalue()


# =============================================================================
# 1. Catálogo de Contratos, Isolamento de Caminhos e Matriz de Capacidades
# =============================================================================
def test_contratos_registry_e_isolamento_fisico() -> None:
    perfis = listar_contratos()
    assert [p.id for p in perfis] == list(CONTRATOS_VALIDOS)

    corte = obter_contrato(CONTRATO_CORTE)
    fte = obter_contrato(CONTRATO_FTE)

    assert corte.caminho_banco == BANCO_PADRAO_PATH
    assert fte.caminho_banco == banco_fte.BANCO_FTE_PADRAO_PATH
    assert corte.caminho_banco != fte.caminho_banco
    assert corte.caminho_config == CONFIG_PADRAO_PATH
    assert fte.caminho_config == CONFIG_FTE_PADRAO_PATH
    assert corte.caminho_config != fte.caminho_config
    assert corte.migracoes_dir != fte.migracoes_dir

    with pytest.raises(ValueError, match="Contrato inválido"):
        obter_contrato("contrato_inexistente")


def test_matriz_capacidades_e_mensagens_amigaveis() -> None:
    # Corte possui faturamento, SLA, duração, veículo, ciclo e GPS; não possui conversão de vendas
    assert verificar_capacidade(CONTRATO_CORTE, "tem_faturamento") is True
    assert verificar_capacidade(CONTRATO_CORTE, "tem_sla") is True
    assert verificar_capacidade(CONTRATO_CORTE, "tem_veiculo") is True
    assert verificar_capacidade(CONTRATO_CORTE, "tem_conversao_vendas") is False
    assert mensagem_capacidade_ausente(CONTRATO_CORTE, "tem_faturamento") is None
    msg_conv = mensagem_capacidade_ausente(CONTRATO_CORTE, "tem_conversao_vendas")
    assert msg_conv and "Corte & Religação" in msg_conv

    # FTE possui GPS e conversão de vendas; não possui faturamento, SLA, duração, veículo nem ciclo
    assert obter_contrato(CONTRATO_FTE).nome == "FTE"
    assert verificar_capacidade(CONTRATO_FTE, "tem_gps") is True
    assert verificar_capacidade(CONTRATO_FTE, "tem_conversao_vendas") is True
    for ausente in ("tem_faturamento", "tem_sla", "tem_duracao", "tem_veiculo", "tem_ciclo_explicito"):
        assert verificar_capacidade(CONTRATO_FTE, ausente) is False
        msg = mensagem_capacidade_ausente(CONTRATO_FTE, ausente)
        assert msg is not None and "**FTE**" in msg and "FTE & Recadastro" not in msg

    ausentes_fte = descrever_capacidades_ausentes(CONTRATO_FTE)
    assert set(ausentes_fte.keys()) == {
        "tem_faturamento",
        "tem_sla",
        "tem_duracao",
        "tem_veiculo",
        "tem_ciclo_explicito",
    }

    resumo_ui = resumo_capacidades_para_ui(CONTRATO_FTE)
    assert [item["capacidade"] for item in resumo_ui] == list(CAMPOS_CAPACIDADE)

    with pytest.raises(ValueError, match="Capacidade desconhecida"):
        verificar_capacidade(CONTRATO_FTE, "campo_inventado")


def test_config_fte_isolada_do_config_corte(tmp_path: Path) -> None:
    cfg_corte_path = tmp_path / "config.json"
    cfg_fte_path = tmp_path / "config_fte.json"

    assert carregar_config_fte(cfg_fte_path) == config_fte_padrao()
    assert sanitizar_config_fte({"meta_por_agente": -10, "deduplicar_por_nr_visita_automatico": "sim"}) == {
        "meta_por_agente": META_AGENTE_FTE_PADRAO,
        "deduplicar_por_nr_visita_automatico": True,
    }

    salvo_corte = salvar_config({"metas": {"Moto": 650, "Carro": 90}}, cfg_corte_path)
    salvo_fte = salvar_config_fte(
        {"meta_por_agente": 75, "deduplicar_por_nr_visita_automatico": False},
        cfg_fte_path,
    )

    assert salvo_corte["metas"]["Moto"] == 650
    assert salvo_fte["meta_por_agente"] == 75
    assert carregar_config(cfg_corte_path)["metas"]["Moto"] == 650
    assert carregar_config_fte(cfg_fte_path) == {
        "meta_por_agente": 75,
        "deduplicar_por_nr_visita_automatico": False,
    }


# =============================================================================
# 2. Schema FTE, Seed dos 108 Agentes Oficiais e Classificação Fiel ao HTML
# =============================================================================
def test_seed_108_agentes_23_equipes_3_regionais_5_aliases(tmp_path: Path) -> None:
    db_fte = tmp_path / "fte.duckdb"
    info_1 = banco_fte.inicializar_banco_fte(db_fte, popular_agentes_padrao=True)
    # Segunda chamada deve ser idempotente
    info_2 = banco_fte.inicializar_banco_fte(db_fte, popular_agentes_padrao=True)

    assert info_1["total_agentes"] == 108
    assert info_1["agentes_inseridos"] == 108
    assert info_2["total_agentes"] == 108
    assert info_2["agentes_inseridos"] == 0
    assert banco_fte.banco_fte_existe_e_valido(db_fte) is True

    agentes = banco_fte.listar_agentes_fte(db_fte)
    assert len(agentes) == 108
    assert {a["regional"] for a in agentes} == {
        "REGIONAL SUL",
        "REGIONAL NORTE",
        "REGIONAL METROPOLITANA",
    }
    assert len({(a["regional"], a["equipe"]) for a in agentes}) == 23

    aliases_encontrados = {al for a in agentes for al in a["aliases"]}
    assert aliases_encontrados == {
        "JAFET RAMOS DE JESUS",
        "RAIYANY BATISTA COSTA DE OLIVEIRA",
        "JULIANA IDALINO",
        "VALBER BATISTA SANTOS",
        "RAYSSA RHAYANNY PEREIRA DE SILVA",
    }
    assert len(AGENTES_FTE_PADRAO) == 108


def test_classificacao_fte_identica_ao_html() -> None:
    # Casos críticos validados contra o HTML e CSV real
    assert banco_fte.classificar_registro_fte("", "SE LIGA - RECADASTRO") == "VENDAS"
    assert banco_fte.classificar_registro_fte("", "SE LIGA-RECADASTRAR") == "VENDAS"
    # Mesmo se tipoApontamento_Sl_rec for 'Ligação Nova', tipoApontamento base está vazio!
    assert banco_fte.classificar_registro_fte("Ligação Nova", "SE LIGA - RECADASTRO") == "OUTROS"

    assert banco_fte.classificar_registro_fte("Cliente Ausente", "SE LIGA") == "AUSENTE"
    assert banco_fte.classificar_registro_fte("", "CLIENTE AUSENTE") == "AUSENTE"
    assert banco_fte.classificar_registro_fte("Recusa", "SE LIGA") == "RECUSA"
    assert banco_fte.classificar_registro_fte("", "RECUSA") == "RECUSA"
    assert banco_fte.classificar_registro_fte("Fraude de By-pass", "SE LIGA") == "FRAUDE"
    assert banco_fte.classificar_registro_fte("", "FRAUDE CONSTATADA") == "FRAUDE"
    assert banco_fte.classificar_registro_fte("Situação Regular", "SE LIGA") == "OUTROS"
    assert banco_fte.classificar_registro_fte("Lixo Cadastral", "SE LIGA") == "OUTROS"


# =============================================================================
# 3. Coalescência, Multi-CSV/Excel, Deduplicação NRVISITA e CRUD de Agentes
# =============================================================================
def test_ingestao_multi_csv_excel_coalescencia_e_dedup_nrvisita(tmp_path: Path) -> None:
    db_fte = tmp_path / "fte_ingest.duckdb"
    db_corte = tmp_path / "corte_intacto.duckdb"

    # Arquivo 1: CSV UTF-8 BOM com ';' e coluna final vazia, contendo coalescência dos 3 blocos + alias
    csv1 = _montar_csv_bytes(
        [
            {
                "NRVISITA": "3133202.0",  # artefato numérico Excel
                "AGENTE": "JULIANA IDALINO",  # alias oficial -> JULIANA IDALINO DE FRANCA
                "SITUACAO": "SE LIGA - RECADASTRO",
                "FASE": "1° Visita",
                "LIGACAO": "998877",
                "LATITUDE": "-1090123",
                "LONGITUDE": "-3710456",
                "DATAHORAFIM": "2026-12-07 08:58:07.0",
                "tipoApontamento": "",
                "tipoApontamento_Sl_rec": "Ligação Nova",
                "municipio": "",
                "cmrClas_municipio": "",
                "municipio_Sl_rec": "NOSSA SENHORA DO SOCORRO",
                "bairro": "",
                "cmrClas_Bairro": "",
                "bairro_Sl_rec": "MARCOS FREIRE",
                "sitImovel": "",
                "cmrClas_sitImovel": "",
                "sitImovel_Sl_rec": "Ocupado",
                "categoriaPrincipal_Sl_rec": "Residencial",
                "fonAguaProria_Sl_rec": "Não",
                "moradorCpfCnpj_Sl_rec": "123.456.789-00",
                "nomeMorador_Sl_rec": "MARIA TESTE LGPD",
                "telefoneCelular_Sl_rec": "79999990000",
                "email_sl_rec": "maria@teste.invalid",
                "endereco_Sl_rec": "RUA SECRETA 100",
                "observacao_Sl_rec": "OBS PRIVADA",
            },
            {
                "NRVISITA": "3133203",
                "AGENTE": "RUAN SANTANA SANTOS",
                "SITUACAO": "SE LIGA",
                "FASE": "3° Visita",
                "DATAHORAFIM": "2026-12-07 09:15:00",
                "tipoApontamento": "Cliente Ausente",
                "municipio": "",
                "cmrClas_municipio": "LAGARTO",
                "bairro": "",
                "cmrClas_Bairro": "CENTRO",
                "sitImovel": "",
                "cmrClas_sitImovel": "Ocupado",
                "cmrClas_categoriaPrincipal": "Comercial",
                "cmrClas_fonteAguaPropria": "Sim",
            },
            {
                # Linha sem agente deve ser ignorada
                "NRVISITA": "9999999",
                "AGENTE": "   ",
                "SITUACAO": "SE LIGA",
            },
        ],
        encoding="utf-8-sig",
        coluna_vazia_final=True,
    )

    # Arquivo 2: CSV ISO-8859-1 com acentos, 1 duplicado (NRVISITA 3133202) + 1 novo fora da lista
    csv2 = _montar_csv_bytes(
        [
            {
                "NRVISITA": "3133202",  # duplicado do arquivo 1 -> deve ser ignorado!
                "AGENTE": "JULIANA IDALINO",
                "SITUACAO": "SE LIGA - RECADASTRO",
                "DATAHORAFIM": "2026-12-07 08:58:07",
                "tipoApontamento": "",
                "tipoApontamento_Sl_rec": "Ligação Nova",
            },
            {
                "NRVISITA": "3133204",
                "AGENTE": "AGENTE NOVO SÃO CRISTÓVÃO",
                "SITUACAO": "SE LIGA",
                "DATAHORAFIM": "07/12/2026 10:20:30",
                "tipoApontamento": "Recusa",
                "municipio": "São Cristóvão",
                "bairro": "Eduardo Gomes",
                "sitImovel": "Ocupado",
            },
        ],
        encoding="iso-8859-1",
        coluna_vazia_final=False,
    )

    # Arquivo 3: Excel (.xlsx) com fraude
    xlsx3 = _montar_xlsx_bytes(
        [
            {
                "NRVISITA": "3133205",
                "AGENTE": "KELLY OLIVEIRA SANTOS",
                "SITUACAO": "SE LIGA",
                "DATAHORAFIM": "2026-12-07 11:00:00",
                "tipoApontamento": "Fraude Identificada",
                "municipio": "Lagarto",
                "bairro": "Novo Horizonte",
                "sitImovel": "Ocupado",
            }
        ]
    )

    res = banco_fte.carregar_arquivos_fte(
        [("lote1.csv", csv1), ("lote2.csv", csv2), ("lote3.xlsx", xlsx3)],
        caminho_banco=db_fte,
        modo="acumular",
        deduplicar_nr_visita=True,
    )

    assert res["total_arquivos"] == 3
    assert res["total_inseridos"] == 4
    assert res["duplicados_ignorados"] == 1
    assert not db_corte.exists()

    resumo = banco_fte.resumo_banco_fte(db_fte)
    assert resumo["total_visitas"] == 4
    assert resumo["total_vendas"] == 1
    assert resumo["taxa_conversao_pct"] == 25.0
    assert resumo["classificacoes"] == {"VENDAS": 1, "AUSENTE": 1, "RECUSA": 1, "FRAUDE": 1}
    assert resumo["agentes_fora_lista"] == 1

    # Confere coalescência, resolução de alias e preservação de tipo_apontamento detalhado
    with banco_fte.abrir_conexao_fte(db_fte, read_only=True) as con:
        rows = con.execute(
            """
            SELECT
                nr_visita, agente_oficial, regional, equipe, agente_cadastrado,
                correspondencia_por_alias, classificacao, tipo_apontamento,
                municipio, bairro, sit_imovel, categoria_principal, fonte_agua_propria, possui_gps
            FROM vw_visitas_fte_enriquecida
            ORDER BY nr_visita
            """
        ).fetchall()

    r_venda = rows[0]
    assert r_venda[0] == "3133202"
    assert r_venda[1] == "JULIANA IDALINO DE FRANCA"
    assert r_venda[2] == "REGIONAL METROPOLITANA"
    assert r_venda[3] == "Equipe 1"
    assert r_venda[4] is True
    assert r_venda[5] is True
    assert r_venda[6] == "VENDAS"
    assert r_venda[7] == "Ligação Nova"
    assert r_venda[8] == "NOSSA SENHORA DO SOCORRO"
    assert r_venda[9] == "MARCOS FREIRE"
    assert r_venda[10] == "Ocupado"
    assert r_venda[11] == "Residencial"
    assert r_venda[12] == "Não"
    assert r_venda[13] is True

    # Recarga com deduplicação desligada permite testar remover_duplicados_fte()
    res_dup = banco_fte.carregar_arquivos_fte(
        [("lote_dup.csv", csv2)],
        caminho_banco=db_fte,
        modo="acumular",
        deduplicar_nr_visita=False,
    )
    assert res_dup["total_inseridos"] == 2
    assert banco_fte.resumo_banco_fte(db_fte)["total_visitas"] == 6

    limpeza = banco_fte.remover_duplicados_fte(db_fte)
    assert limpeza["antes"] == 6
    assert limpeza["depois"] == 4
    assert limpeza["removidos"] == 2

    # Modo substituir limpa visitas mas mantém os 108 agentes cadastrados
    res_sub = banco_fte.carregar_arquivos_fte(
        [("apenas_xlsx.xlsx", xlsx3)],
        caminho_banco=db_fte,
        modo="substituir",
        deduplicar_nr_visita=True,
    )
    assert res_sub["total_inseridos"] == 1
    resumo_pos_sub = banco_fte.resumo_banco_fte(db_fte)
    assert resumo_pos_sub["total_visitas"] == 1
    assert resumo_pos_sub["total_agentes_cadastrados"] == 108


def test_crud_agentes_aliases_fora_lista_e_backup_json(tmp_path: Path) -> None:
    db_fte = tmp_path / "fte_crud.duckdb"
    csv_fora = _montar_csv_bytes(
        [
            {
                "NRVISITA": "5001",
                "AGENTE": "JAFET RAMOS DE JESUS",  # alias padrão do HTML
                "SITUACAO": "SE LIGA - RECADASTRO",
                "DATAHORAFIM": "2026-12-08 09:00:00",
            },
            {
                "NRVISITA": "5002",
                "AGENTE": "JULIANA APELIDO",
                "SITUACAO": "SE LIGA - RECADASTRO",
                "DATAHORAFIM": "2026-12-08 09:10:00",
            },
            {
                "NRVISITA": "5003",
                "AGENTE": "AGENTE EXTERNO NOVO",
                "SITUACAO": "SE LIGA",
                "tipoApontamento": "Recusa",
                "DATAHORAFIM": "2026-12-08 09:20:00",
            },
        ]
    )
    banco_fte.carregar_arquivos_fte([("teste.csv", csv_fora)], caminho_banco=db_fte)

    fora = banco_fte.listar_agentes_fora_lista_fte(db_fte)
    assert {f["agente_original"] for f in fora} == {"JULIANA APELIDO", "AGENTE EXTERNO NOVO"}

    # 1. Vincular alias recalcula na hora
    banco_fte.vincular_alias_agente_fte(
        "JULIANA IDALINO DE FRANCA",
        "JULIANA APELIDO",
        caminho_banco=db_fte,
    )
    fora_apos_alias = banco_fte.listar_agentes_fora_lista_fte(db_fte)
    assert [f["agente_original"] for f in fora_apos_alias] == ["AGENTE EXTERNO NOVO"]

    # 2. Cadastrar novo agente recalcula na hora
    banco_fte.salvar_agente_fte(
        nome_oficial="AGENTE EXTERNO NOVO",
        regional="REGIONAL SUL",
        equipe="Itabaiana",
        caminho_banco=db_fte,
    )
    assert banco_fte.listar_agentes_fora_lista_fte(db_fte) == []
    assert len(banco_fte.listar_agentes_fte(db_fte)) == 109

    # 3. Exportação / Importação JSON compatível com HTML e restauração padrão
    bkp_bytes = banco_fte.exportar_agentes_fte_json(db_fte)
    payload = json.loads(bkp_bytes.decode("utf-8"))
    assert len(payload) == 109
    assert {"regional", "equipe", "nome"}.issubset(payload[0].keys())

    banco_fte.remover_agente_fte("AGENTE EXTERNO NOVO", caminho_banco=db_fte)
    assert len(banco_fte.listar_agentes_fte(db_fte)) == 108

    qtd_imp = banco_fte.importar_agentes_fte_json(bkp_bytes, caminho_banco=db_fte)
    assert qtd_imp == 109

    qtd_rest = banco_fte.restaurar_agentes_padrao_fte(db_fte)
    assert qtd_rest == 108
    assert len(banco_fte.listar_agentes_fte(db_fte)) == 108


# =============================================================================
# 4. Blindagem LGPD Estrita (Views e Exportações)
# =============================================================================
def test_blindagem_lgpd_views_e_exportacoes_fte(tmp_path: Path) -> None:
    db_fte = tmp_path / "fte_lgpd.duckdb"
    marcador_cpf = "999.888.777-66"
    marcador_nome = "MORADOR SIGILOSO LGPD"
    marcador_mae = "MAE SIGILOSA"
    marcador_pai = "PAI SIGILOSO"
    marcador_tel = "79988887777"
    marcador_email = "sigilo@lgpd.invalid"
    marcador_end = "RUA ULTRA SECRETA 404"
    marcador_hidro = "HIDRO-987654"
    marcador_obs = "OBSERVACAO CONFIDENCIAL"
    marcador_ligacao = "LIG-555111"

    csv_pii = _montar_csv_bytes(
        [
            {
                "NRVISITA": "77001",
                "AGENTE": "RUAN SANTANA SANTOS",
                "SITUACAO": "SE LIGA - RECADASTRO",
                "LIGACAO": marcador_ligacao,
                "LATITUDE": "-1091234",
                "LONGITUDE": "-3705123",
                "DATAHORAFIM": "2026-12-08 14:00:00",
                "municipio": "Aracaju",
                "bairro": "Centro",
                "sitImovel": "Ocupado",
                "moradorCpfCnpj_Sl_rec": marcador_cpf,
                "nomeMorador_Sl_rec": marcador_nome,
                "nomeMae_Sl_rec": marcador_mae,
                "nomePai_Sl_rec": marcador_pai,
                "dataNascimento_Sl_rec": "1985-05-12",
                "telefoneCelular_Sl_rec": marcador_tel,
                "email_sl_rec": marcador_email,
                "endereco": marcador_end,
                "numImovel": "404",
                "complemento": "APT 12",
                "cep": "49000-000",
                "numHidrometro": marcador_hidro,
                "observacao": marcador_obs,
            }
        ]
    )
    banco_fte.carregar_arquivos_fte([("pii.csv", csv_pii)], caminho_banco=db_fte)

    with banco_fte.abrir_conexao_fte(db_fte, read_only=True) as con:
        cols_view_visitas = {
            r[0]
            for r in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'vw_visitas_fte_enriquecida'"
            ).fetchall()
        }
        cols_view_fora = {
            r[0]
            for r in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'vw_agentes_fte_fora_lista'"
            ).fetchall()
        }

    assert cols_view_visitas.isdisjoint(banco_fte.COLUNAS_LGPD_FTE_BLOQUEADAS)
    assert cols_view_fora.isdisjoint(banco_fte.COLUNAS_LGPD_FTE_BLOQUEADAS)

    csv_exp = banco_fte.exportar_consolidado_fte_lgpd_safe(db_fte, formato="csv").decode("utf-8-sig")
    xlsx_exp = banco_fte.exportar_consolidado_fte_lgpd_safe(db_fte, formato="xlsx")
    df_xlsx = pd.read_excel(io.BytesIO(xlsx_exp))
    texto_xlsx = df_xlsx.to_string()

    for segredo in (
        marcador_cpf,
        marcador_nome,
        marcador_mae,
        marcador_pai,
        marcador_tel,
        marcador_email,
        marcador_end,
        marcador_hidro,
        marcador_obs,
        marcador_ligacao,
        "-10.91234",
        "-37.05123",
    ):
        assert segredo not in csv_exp
        assert segredo not in texto_xlsx
