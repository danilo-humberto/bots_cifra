"""Persistência opcional de bancos DuckDB e configs no Supabase Storage.

Resolve o disco efêmero de hospedagens gratuitas (ex.: Streamlit Community Cloud):
- No boot da aplicação, se o `.duckdb` não existir localmente, baixa automaticamente
  a versão compactada (`.gz`) de um bucket privado no Supabase Storage.
- Após cargas de planilhas ou edições cadastrais na interface, reenvia o banco
  atualizado (com `CHECKPOINT` prévio e compressão gzip em streaming para economizar RAM).
- Quando `SUPABASE_URL` ou `SUPABASE_SERVICE_KEY` não estão configuradas, todas as
  funções operam como no-op seguro, mantendo o comportamento 100% local inalterado.

Uso via CLI (para enviar os bancos locais iniciais para a nuvem):
    python -m core.storage_nuvem --push
    python -m core.storage_nuvem --pull
"""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import duckdb
import requests
from dotenv import load_dotenv

BUCKET_PADRAO: str = "bancos-duckdb"
TIMEOUT_HTTP_PADRAO: int = 120
CHUNK_BYTES: int = 1024 * 1024  # 1 MB para baixo consumo de RAM

_LOCKS_CAMINHO: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _obter_lock_caminho(caminho: Path) -> threading.Lock:
    chave = str(caminho.resolve())
    with _LOCKS_GUARD:
        lock = _LOCKS_CAMINHO.get(chave)
        if lock is None:
            lock = threading.Lock()
            _LOCKS_CAMINHO[chave] = lock
        return lock


def obter_config_storage_nuvem() -> dict[str, str]:
    """Lê credenciais do Supabase Storage a partir das variáveis de ambiente."""
    url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    chave = (os.getenv("SUPABASE_SERVICE_KEY") or "").strip()
    bucket = (os.getenv("SUPABASE_STORAGE_BUCKET") or BUCKET_PADRAO).strip().strip("/")
    return {
        "url": url,
        "chave": chave,
        "bucket": bucket or BUCKET_PADRAO,
    }


def storage_nuvem_habilitado() -> bool:
    """Retorna True quando URL e chave de serviço do Supabase estão configuradas."""
    cfg = obter_config_storage_nuvem()
    return bool(cfg["url"] and cfg["chave"])


def _headers_supabase(chave: str, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {chave}",
        "apikey": chave,
    }
    if extra:
        headers.update(extra)
    return headers


def _nome_objeto_remoto(caminho_local: Path, nome_remoto: str | None = None) -> str:
    base = (nome_remoto or caminho_local.name).strip().lstrip("/")
    return base if base.endswith(".gz") else f"{base}.gz"


def _url_objeto(cfg: dict[str, str], objeto: str) -> str:
    return f"{cfg['url']}/storage/v1/object/{cfg['bucket']}/{objeto}"


def _executar_checkpoint_duckdb(caminho_local: Path) -> None:
    """Força CHECKPOINT em bancos DuckDB para consolidar o arquivo .wal antes do upload."""
    if caminho_local.suffix.lower() != ".duckdb" or not caminho_local.exists():
        return
    try:
        con = duckdb.connect(str(caminho_local), read_only=False)
        try:
            con.execute("CHECKPOINT")
        finally:
            con.close()
    except Exception:
        # Se o arquivo estiver ocupado ou somente leitura, segue com o arquivo atual
        pass


def enviar_arquivo_para_nuvem(
    caminho_local: Path | str,
    *,
    nome_remoto: str | None = None,
    timeout: int = TIMEOUT_HTTP_PADRAO,
) -> dict[str, Any]:
    """Compacta em gzip (streaming) e envia um arquivo para o bucket privado no Supabase."""
    cfg = obter_config_storage_nuvem()
    if not (cfg["url"] and cfg["chave"]):
        return {"enviado": False, "motivo": "desabilitado"}

    origem = Path(caminho_local).resolve()
    if not origem.exists() or not origem.is_file():
        return {"enviado": False, "motivo": "arquivo_inexistente", "caminho": str(origem)}

    objeto = _nome_objeto_remoto(origem, nome_remoto)
    url = _url_objeto(cfg, objeto)
    inicio = time.perf_counter()

    with _obter_lock_caminho(origem):
        _executar_checkpoint_duckdb(origem)
        tamanho_original = origem.stat().st_size

        fd, tmp_gz_str = tempfile.mkstemp(prefix=".upload_supa_", suffix=".gz")
        os.close(fd)
        tmp_gz = Path(tmp_gz_str)
        try:
            with origem.open("rb") as f_in, gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
                shutil.copyfileobj(f_in, f_out, length=CHUNK_BYTES)

            tamanho_gz = tmp_gz.stat().st_size
            with tmp_gz.open("rb") as f_upload:
                resp = requests.post(
                    url,
                    headers=_headers_supabase(
                        cfg["chave"],
                        extra={
                            "x-upsert": "true",
                            "Content-Type": "application/gzip",
                        },
                    ),
                    data=f_upload,
                    timeout=timeout,
                )

            if resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"Falha ao enviar '{objeto}' para Supabase Storage "
                    f"(HTTP {resp.status_code}): {resp.text[:300]}"
                )
        finally:
            if tmp_gz.exists():
                tmp_gz.unlink()

    return {
        "enviado": True,
        "objeto": objeto,
        "bucket": cfg["bucket"],
        "tamanho_original_mb": round(tamanho_original / (1024 * 1024), 2),
        "tamanho_comprimido_mb": round(tamanho_gz / (1024 * 1024), 2),
        "duracao_segundos": round(time.perf_counter() - inicio, 2),
    }


def baixar_arquivo_da_nuvem(
    caminho_local: Path | str,
    *,
    nome_remoto: str | None = None,
    sobrescrever: bool = False,
    timeout: int = TIMEOUT_HTTP_PADRAO,
) -> dict[str, Any]:
    """Baixa o arquivo `.gz` do Supabase Storage e restaura atomicamente no caminho local."""
    cfg = obter_config_storage_nuvem()
    if not (cfg["url"] and cfg["chave"]):
        return {"baixado": False, "motivo": "desabilitado"}

    destino = Path(caminho_local).resolve()
    objeto = _nome_objeto_remoto(destino, nome_remoto)
    url = _url_objeto(cfg, objeto)
    inicio = time.perf_counter()

    with _obter_lock_caminho(destino):
        if destino.exists() and destino.stat().st_size > 0 and not sobrescrever:
            return {"baixado": False, "motivo": "ja_existe_local", "caminho": str(destino)}

        resp = requests.get(
            url,
            headers=_headers_supabase(cfg["chave"]),
            stream=True,
            timeout=timeout,
        )

        # Supabase retorna 404 ou 400 (Object not found) quando o arquivo ainda não foi enviado
        if resp.status_code == 404 or (
            resp.status_code == 400 and "not_found" in resp.text.lower()
        ):
            return {"baixado": False, "motivo": "nao_encontrado", "objeto": objeto}

        if resp.status_code != 200:
            raise RuntimeError(
                f"Falha ao baixar '{objeto}' do Supabase Storage "
                f"(HTTP {resp.status_code}): {resp.text[:300]}"
            )

        destino.parent.mkdir(parents=True, exist_ok=True)
        fd_gz, tmp_gz_str = tempfile.mkstemp(dir=destino.parent, prefix=".dl_supa_", suffix=".gz")
        os.close(fd_gz)
        fd_out, tmp_out_str = tempfile.mkstemp(dir=destino.parent, prefix=".dl_supa_", suffix=".tmp")
        os.close(fd_out)
        tmp_gz = Path(tmp_gz_str)
        tmp_out = Path(tmp_out_str)

        try:
            with tmp_gz.open("wb") as f_gz:
                for chunk in resp.iter_content(chunk_size=CHUNK_BYTES):
                    if chunk:
                        f_gz.write(chunk)

            with gzip.open(tmp_gz, "rb") as f_in, tmp_out.open("wb") as f_out:
                shutil.copyfileobj(f_in, f_out, length=CHUNK_BYTES)

            # Remove eventual .wal órfão antes de substituir o .duckdb
            wal_destino = Path(f"{destino}.wal")
            if wal_destino.exists():
                wal_destino.unlink()

            os.replace(tmp_out, destino)
            tamanho_final = destino.stat().st_size
        except Exception:
            if tmp_out.exists():
                tmp_out.unlink()
            raise
        finally:
            if tmp_gz.exists():
                tmp_gz.unlink()

    return {
        "baixado": True,
        "objeto": objeto,
        "bucket": cfg["bucket"],
        "caminho": str(destino),
        "tamanho_mb": round(tamanho_final / (1024 * 1024), 2),
        "duracao_segundos": round(time.perf_counter() - inicio, 2),
    }


def garantir_arquivo_da_nuvem(
    caminho_local: Path | str,
    *,
    nome_remoto: str | None = None,
) -> dict[str, Any]:
    """Garante a presença do arquivo local, baixando do Supabase se estiver ausente."""
    destino = Path(caminho_local).resolve()
    if destino.exists() and destino.stat().st_size > 0:
        return {"baixado": False, "motivo": "ja_existe_local", "caminho": str(destino)}
    return baixar_arquivo_da_nuvem(destino, nome_remoto=nome_remoto, sobrescrever=False)


def _arquivos_padrao_projeto() -> list[Path]:
    from core.config import RAIZ_PROJETO
    raiz = RAIZ_PROJETO
    return [
        raiz / "producao_corte.duckdb",
        raiz / "producao_fte_recadastro.duckdb",
        raiz / "producao_cadastro.duckdb",
        raiz / "config.json",
        raiz / "config_fte.json",
        raiz / "config_cadastro.json",
    ]


def _main_cli() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Sincroniza bancos DuckDB e configs locais com o Supabase Storage."
    )
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument(
        "--push",
        action="store_true",
        help="Envia os bancos locais (.duckdb) e configs existentes para o Supabase Storage.",
    )
    grupo.add_argument(
        "--pull",
        action="store_true",
        help="Baixa os bancos e configs do Supabase Storage sobrescrevendo os arquivos locais.",
    )
    args = parser.parse_args()

    if not storage_nuvem_habilitado():
        raise SystemExit(
            "Configure SUPABASE_URL e SUPABASE_SERVICE_KEY no .env antes de executar."
        )

    for caminho in _arquivos_padrao_projeto():
        if args.push:
            if not caminho.exists():
                print(f"[IGNORADO] {caminho.name} (não existe localmente)")
                continue
            res = enviar_arquivo_para_nuvem(caminho)
            print(
                f"[ENVIADO] {res['objeto']} "
                f"({res['tamanho_original_mb']} MB -> {res['tamanho_comprimido_mb']} MB em {res['duracao_segundos']}s)"
            )
        else:
            res = baixar_arquivo_da_nuvem(caminho, sobrescrever=True)
            if res.get("baixado"):
                print(
                    f"[BAIXADO] {res['objeto']} -> {caminho.name} "
                    f"({res['tamanho_mb']} MB em {res['duracao_segundos']}s)"
                )
            else:
                print(f"[IGNORADO] {caminho.name} ({res.get('motivo')})")


if __name__ == "__main__":
    _main_cli()
