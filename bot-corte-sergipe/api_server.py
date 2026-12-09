"""API REST em FastAPI (Fase 11 — Escala de Arquitetura Multi-Contrato & LGPD-Safe).

Expõe a camada de dados determinística (`banco.py`, `banco_fte.py`, `auditoria.py`,
`auditoria_fte.py`, `resumo_executivo.py`), o agente conversacional (`agente.py`)
e a sincronização externa (`sincronizacao.py`), servindo também o front-end Web
unificado Dark/Light em `/`.

Uso local:
    .\\.venv\\Scripts\\uvicorn.exe api_server:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import math
import os
import threading
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agente import (
    MODELO_PADRAO,
    montar_atalhos_executivos,
    montar_atalhos_executivos_fte,
    perguntar_ao_agente,
)
from auditoria import detectar_anomalias_banco
from auditoria_fte import detectar_anomalias_fte
from banco import (
    BANCO_PADRAO_PATH,
    banco_existe_e_valido,
    consultar_painel_producao_banco,
    obter_opcoes_filtros_painel_banco,
    resumo_banco,
)
from banco_fte import (
    BANCO_FTE_PADRAO_PATH,
    banco_fte_existe_e_valido,
    consultar_painel_producao_fte,
    obter_opcoes_filtros_painel_fte,
    resumo_banco_fte,
)
from config import (
    CONFIG_FTE_PADRAO_PATH,
    CONFIG_PADRAO_PATH,
    MODO_CONTAGEM_UNICA,
    carregar_config,
    carregar_config_fte,
)
from contratos import (
    CONTRATO_CORTE,
    CONTRATO_FTE,
    listar_contratos,
    obter_contrato,
    resumo_capacidades_para_ui,
    validar_contrato_id,
)
from resumo_executivo import (
    gerar_resumo_executivo_markdown,
    gerar_resumo_executivo_pdf,
    montar_dados_resumo_executivo_corte,
    montar_dados_resumo_executivo_fte,
)
from sincronizacao import (
    SYNC_CONFIG_PADRAO_PATH,
    executar_sincronizacao_fonte,
    executar_todas_sincronizacoes,
    listar_fontes_sync,
    listar_historico_sync,
)

load_dotenv()

RAIZ_PROJETO: Path = Path(__file__).resolve().parent
WEB_DIR: Path = RAIZ_PROJETO / "web"


class ChatRequest(BaseModel):
    pergunta: str = Field(..., min_length=1)
    interaction_id: str | None = None
    modelo: str | None = None


class SyncExecutarRequest(BaseModel):
    fonte_id: str | None = None
    forcar: bool = False


def _sanitizar_json(obj: Any) -> Any:
    """Converte dataclasses, datas, Decimals e NaN para JSON válido."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return _sanitizar_json(asdict(obj))
    if isinstance(obj, dict):
        return {str(k): _sanitizar_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_sanitizar_json(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if hasattr(obj, "item") and callable(obj.item):
        return _sanitizar_json(obj.item())
    return obj


def criar_app(
    *,
    caminho_banco_corte: Path | str | None = None,
    caminho_banco_fte: Path | str | None = None,
    caminho_config_corte: Path | str | None = None,
    caminho_config_fte: Path | str | None = None,
    caminho_sync_config: Path | str | None = None,
    client_factory: Callable[[], Any] | None = None,
) -> FastAPI:
    """Cria instância configurável da API FastAPI (isolada para produção e testes)."""
    db_corte = Path(caminho_banco_corte) if caminho_banco_corte else BANCO_PADRAO_PATH
    db_fte = Path(caminho_banco_fte) if caminho_banco_fte else BANCO_FTE_PADRAO_PATH
    cfg_corte_path = Path(caminho_config_corte) if caminho_config_corte else CONFIG_PADRAO_PATH
    cfg_fte_path = Path(caminho_config_fte) if caminho_config_fte else CONFIG_FTE_PADRAO_PATH
    sync_cfg_path = Path(caminho_sync_config) if caminho_sync_config else SYNC_CONFIG_PADRAO_PATH

    write_lock = threading.RLock()

    api = FastAPI(
        title="Bot Corte Sergipe — API Analítica Multi-Contrato",
        description=(
            "API REST LGPD-safe para os contratos Corte & Religação e FTE & Recadastro, "
            "com Resumo Executivo (Markdown/PDF), Chat Gemini e Sincronização Externa."
        ),
        version="11.0.0",
    )

    origens_raw = (os.getenv("API_CORS_ORIGINS") or "*").strip()
    origens = [o.strip() for o in origens_raw.split(",") if o.strip()] or ["*"]
    api.add_middleware(
        CORSMiddleware,
        allow_origins=origens,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if WEB_DIR.exists():
        api.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    def _validar_contrato(contrato_id: str) -> str:
        try:
            return validar_contrato_id(contrato_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @api.get("/", include_in_schema=False)
    def servir_webapp() -> Response:
        index_file = WEB_DIR / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file), media_type="text/html")
        return PlainTextResponse("API Bot Corte Sergipe ativa. Consulte /docs.")

    @api.get("/api/v1/health")
    def healthcheck() -> dict[str, Any]:
        return {
            "status": "ok",
            "versao": "11.0.0",
            "bancos": {
                CONTRATO_CORTE: banco_existe_e_valido(db_corte),
                CONTRATO_FTE: banco_fte_existe_e_valido(db_fte),
            },
        }

    @api.get("/api/v1/contratos")
    def listar_contratos_disponiveis() -> dict[str, Any]:
        saida: list[dict[str, Any]] = []
        for perfil in listar_contratos():
            ativo = (
                banco_existe_e_valido(db_corte)
                if perfil.id == CONTRATO_CORTE
                else banco_fte_existe_e_valido(db_fte)
            )
            saida.append(
                {
                    "id": perfil.id,
                    "nome": perfil.nome,
                    "icone": perfil.icone,
                    "cor_destaque": perfil.cor_destaque,
                    "descricao": perfil.descricao,
                    "banco_disponivel": ativo,
                    "capacidades": perfil.capacidades.como_dict(),
                    "capacidades_ui": resumo_capacidades_para_ui(perfil),
                    "metricas_disponiveis": list(perfil.metricas_disponiveis),
                }
            )
        return {"contratos": saida}

    @api.get("/api/v1/{contrato_id}/resumo")
    def obter_resumo_contrato(contrato_id: str) -> dict[str, Any]:
        cid = _validar_contrato(contrato_id)
        perfil = obter_contrato(cid)
        if cid == CONTRATO_CORTE:
            if not banco_existe_e_valido(db_corte):
                return {"contrato_id": cid, "disponivel": False, "ciclos": [], "atalhos": []}
            res = resumo_banco(db_corte)
            opcoes = obter_opcoes_filtros_painel_banco(db_corte)
            atalhos_exec, atalhos_vis = montar_atalhos_executivos(res.get("ciclos") or [])
            return _sanitizar_json(
                {
                    "contrato_id": cid,
                    "nome": perfil.nome,
                    "disponivel": True,
                    "resumo": res,
                    "opcoes_filtros": opcoes,
                    "atalhos": [*atalhos_exec, *atalhos_vis],
                }
            )

        if not banco_fte_existe_e_valido(db_fte):
            return {"contrato_id": cid, "disponivel": False, "datas": [], "atalhos": []}
        res_f = resumo_banco_fte(db_fte)
        opcoes_f = obter_opcoes_filtros_painel_fte(db_fte)
        atalhos_exec_f, atalhos_vis_f = montar_atalhos_executivos_fte(res_f)
        return _sanitizar_json(
            {
                "contrato_id": cid,
                "nome": perfil.nome,
                "disponivel": True,
                "resumo": res_f,
                "opcoes_filtros": opcoes_f,
                "atalhos": [*atalhos_exec_f, *atalhos_vis_f],
            }
        )

    @api.get("/api/v1/{contrato_id}/painel")
    def obter_painel_contrato(
        contrato_id: str,
        ciclo: str | None = Query(default=None),
        regional: str | None = Query(default=None),
        busca: str | None = Query(default=None),
        data_inicio: str | None = Query(default=None),
        data_fim: str | None = Query(default=None),
        ocultar_zerados: bool = Query(default=False),
    ) -> dict[str, Any]:
        cid = _validar_contrato(contrato_id)
        regs = [r.strip() for r in regional.split(",") if r.strip()] if regional else None

        if cid == CONTRATO_CORTE:
            if not banco_existe_e_valido(db_corte):
                raise HTTPException(status_code=404, detail="Base do Corte não carregada.")
            cfg = carregar_config(cfg_corte_path)
            ciclo_alvo = ciclo
            if not ciclo_alvo:
                ciclos = resumo_banco(db_corte).get("ciclos") or []
                ciclo_alvo = ciclos[-1] if ciclos else None
            dados = consultar_painel_producao_banco(
                db_corte,
                ciclo=ciclo_alvo,
                regionais=regs,
                metas_config=cfg.get("metas"),
                mapa_veiculos=cfg.get("mapa_veiculos"),
                modo_contagem_os=cfg.get("modo_contagem_os", MODO_CONTAGEM_UNICA),
                ocultar_zerados=ocultar_zerados,
            )
            if busca and busca.strip():
                termo = busca.strip().casefold()
                dados["equipes"] = [
                    eq
                    for eq in (dados.get("equipes") or [])
                    if termo in str(eq.get("nome_equipe") or "").casefold()
                    or termo in str(eq.get("codigo_equipe") or "").casefold()
                ]
            return _sanitizar_json(dados)

        if not banco_fte_existe_e_valido(db_fte):
            raise HTTPException(status_code=404, detail="Base FTE não carregada.")
        cfg_f = carregar_config_fte(cfg_fte_path)
        dados_f = consultar_painel_producao_fte(
            db_fte,
            data_inicio=data_inicio,
            data_fim=data_fim,
            regionais=regs,
            busca_agente=busca,
            meta_por_agente=int(cfg_f.get("meta_por_agente", 50)),
            ocultar_zerados=ocultar_zerados,
        )
        return _sanitizar_json(dados_f)

    @api.get("/api/v1/{contrato_id}/auditoria")
    def obter_auditoria_contrato(
        contrato_id: str,
        ciclo: str | None = Query(default=None),
        data_inicio: str | None = Query(default=None),
        data_fim: str | None = Query(default=None),
        tipo_anomalia: str | None = Query(default=None),
        busca: str | None = Query(default=None),
        pagina: int = Query(default=1, ge=1),
        tamanho_pagina: int = Query(default=25, ge=5, le=200),
    ) -> dict[str, Any]:
        cid = _validar_contrato(contrato_id)
        tipos = [tipo_anomalia] if tipo_anomalia and tipo_anomalia.strip() else None

        if cid == CONTRATO_CORTE:
            if not banco_existe_e_valido(db_corte):
                raise HTTPException(status_code=404, detail="Base do Corte não carregada.")
            cfg = carregar_config(cfg_corte_path)
            res = detectar_anomalias_banco(
                db_corte,
                ciclo=ciclo,
                tipos_anomalia=tipos,
                busca_texto=busca,
                mapa_veiculos=cfg.get("mapa_veiculos"),
                pagina=pagina,
                tamanho_pagina=tamanho_pagina,
            )
            return _sanitizar_json(res)

        if not banco_fte_existe_e_valido(db_fte):
            raise HTTPException(status_code=404, detail="Base FTE não carregada.")
        res_f = detectar_anomalias_fte(
            db_fte,
            data_inicio=data_inicio,
            data_fim=data_fim,
            tipos_anomalia=tipos,
            busca_texto=busca,
            pagina=pagina,
            tamanho_pagina=tamanho_pagina,
        )
        return _sanitizar_json(res_f)

    @api.get("/api/v1/{contrato_id}/resumo-executivo")
    def exportar_resumo_executivo_endpoint(
        contrato_id: str,
        formato: str = Query(default="json"),
        ciclo: str | None = Query(default=None),
        ciclo_comparacao: str | None = Query(default=None),
        data_inicio: str | None = Query(default=None),
        data_fim: str | None = Query(default=None),
    ) -> Response:
        cid = _validar_contrato(contrato_id)
        fmt = formato.strip().lower()
        if fmt not in {"json", "markdown", "md", "pdf"}:
            raise HTTPException(
                status_code=400,
                detail="Formato inválido. Use 'json', 'markdown' ou 'pdf'.",
            )

        if cid == CONTRATO_CORTE:
            if not banco_existe_e_valido(db_corte):
                raise HTTPException(status_code=404, detail="Base do Corte não carregada.")
            cfg = carregar_config(cfg_corte_path)
            dados = montar_dados_resumo_executivo_corte(
                db_corte,
                ciclo=ciclo,
                ciclo_comparacao=ciclo_comparacao,
                metas_config=cfg.get("metas"),
            )
        else:
            if not banco_fte_existe_e_valido(db_fte):
                raise HTTPException(status_code=404, detail="Base FTE não carregada.")
            cfg_f = carregar_config_fte(cfg_fte_path)
            dados = montar_dados_resumo_executivo_fte(
                db_fte,
                data_inicio=data_inicio,
                data_fim=data_fim,
                meta_por_agente=int(cfg_f.get("meta_por_agente", 50)),
            )

        if fmt == "json":
            return JSONResponse(content=_sanitizar_json(dados))
        if fmt in {"markdown", "md"}:
            md_txt = gerar_resumo_executivo_markdown(dados)
            return PlainTextResponse(
                content=md_txt,
                media_type="text/markdown; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="resumo_executivo_{cid}.md"'
                },
            )
        pdf_bytes = gerar_resumo_executivo_pdf(dados)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="resumo_executivo_{cid}.pdf"'
            },
        )

    @api.post("/api/v1/{contrato_id}/chat")
    def chat_endpoint(contrato_id: str, body: ChatRequest) -> dict[str, Any]:
        cid = _validar_contrato(contrato_id)
        caminho_db = db_corte if cid == CONTRATO_CORTE else db_fte
        if cid == CONTRATO_CORTE and not banco_existe_e_valido(db_corte):
            raise HTTPException(status_code=404, detail="Base do Corte não carregada.")
        if cid == CONTRATO_FTE and not banco_fte_existe_e_valido(db_fte):
            raise HTTPException(status_code=404, detail="Base FTE não carregada.")

        cfg = (
            carregar_config(cfg_corte_path)
            if cid == CONTRATO_CORTE
            else carregar_config_fte(cfg_fte_path)
        )
        cliente_custom = client_factory() if client_factory is not None else None
        try:
            resp = perguntar_ao_agente(
                pergunta=body.pergunta,
                config=cfg,
                caminho_banco=caminho_db,
                previous_interaction_id=body.interaction_id,
                modelo=body.modelo or MODELO_PADRAO,
                client=cliente_custom,
                contrato_id=cid,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao consultar IA: {exc}") from exc

        return _sanitizar_json(
            {
                "contrato_id": cid,
                "texto": resp.texto,
                "interaction_id": resp.interaction_id,
                "graficos": resp.graficos,
                "ferramentas_resumo": [
                    {"nome": f.nome, "erro": f.erro}
                    for f in resp.ferramentas_usadas
                ],
            }
        )

    @api.get("/api/v1/sync/fontes")
    def listar_sync_endpoint() -> dict[str, Any]:
        return {
            "fontes": listar_fontes_sync(sync_cfg_path),
            "historico": listar_historico_sync(limite=20, caminho=sync_cfg_path),
        }

    @api.post("/api/v1/sync/executar")
    def executar_sync_endpoint(body: SyncExecutarRequest) -> dict[str, Any]:
        with write_lock:
            if body.fonte_id:
                try:
                    res = executar_sincronizacao_fonte(
                        body.fonte_id,
                        caminho=sync_cfg_path,
                        caminho_banco_corte=db_corte,
                        caminho_banco_fte=db_fte,
                        forcar=body.forcar,
                    )
                except KeyError as exc:
                    raise HTTPException(status_code=404, detail=str(exc)) from exc
                resultados = [res]
            else:
                resultados = executar_todas_sincronizacoes(
                    caminho=sync_cfg_path,
                    caminho_banco_corte=db_corte,
                    caminho_banco_fte=db_fte,
                    forcar=body.forcar,
                )
        return {"resultados": resultados}

    return api


app: FastAPI = criar_app()
