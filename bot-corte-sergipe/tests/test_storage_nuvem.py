"""Testes unitários para persistência opcional de bancos DuckDB no Supabase Storage."""

from __future__ import annotations

import gzip
from pathlib import Path
from typing import Any

import duckdb
import pytest

import core.storage_nuvem as storage_nuvem


class _FakeResponse:
    def __init__(self, status_code: int, body: bytes = b"", text: str = "") -> None:
        self.status_code = status_code
        self._body = body
        self.text = text or body.decode("utf-8", errors="ignore")

    def iter_content(self, chunk_size: int = 1024) -> Any:
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]


def test_storage_desabilitado_opera_como_noop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    assert storage_nuvem.storage_nuvem_habilitado() is False

    arq = tmp_path / "teste.duckdb"
    assert storage_nuvem.enviar_arquivo_para_nuvem(arq)["motivo"] == "desabilitado"
    assert storage_nuvem.baixar_arquivo_da_nuvem(arq)["motivo"] == "desabilitado"


def test_roundtrip_upload_e_download_duckdb_comprimido(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "srv-secret-key")
    monkeypatch.setenv("SUPABASE_STORAGE_BUCKET", "bancos-teste")

    assert storage_nuvem.storage_nuvem_habilitado() is True

    # Cria banco DuckDB real pequeno
    origem = tmp_path / "origem" / "producao_corte.duckdb"
    origem.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(origem))
    con.execute("CREATE TABLE itens (id INT, nome VARCHAR)")
    con.execute("INSERT INTO itens VALUES (1, 'OS-100'), (2, 'OS-200')")
    con.close()

    nuvem_fake: dict[str, bytes] = {}

    def _fake_post(url: str, headers: dict[str, str], data: Any, timeout: int) -> _FakeResponse:
        assert url == "https://demo.supabase.co/storage/v1/object/bancos-teste/producao_corte.duckdb.gz"
        assert headers["Authorization"] == "Bearer srv-secret-key"
        assert headers["x-upsert"] == "true"
        nuvem_fake[url] = data.read()
        return _FakeResponse(200, text='{"Key":"bancos-teste/producao_corte.duckdb.gz"}')

    def _fake_get(url: str, headers: dict[str, str], stream: bool, timeout: int) -> _FakeResponse:
        assert stream is True
        if url not in nuvem_fake:
            return _FakeResponse(404, text='{"error":"not_found"}')
        return _FakeResponse(200, body=nuvem_fake[url])

    monkeypatch.setattr(storage_nuvem.requests, "post", _fake_post)
    monkeypatch.setattr(storage_nuvem.requests, "get", _fake_get)

    res_up = storage_nuvem.enviar_arquivo_para_nuvem(origem)
    assert res_up["enviado"] is True
    assert res_up["objeto"] == "producao_corte.duckdb.gz"
    # Confirma que o payload salvo na nuvem é um gzip válido
    conteudo_remoto = next(iter(nuvem_fake.values()))
    assert gzip.decompress(conteudo_remoto) == origem.read_bytes()

    # Restaura em outro diretório (simulando container novo do Streamlit Cloud)
    destino = tmp_path / "nuvem" / "producao_corte.duckdb"
    res_dl = storage_nuvem.garantir_arquivo_da_nuvem(destino)
    assert res_dl["baixado"] is True
    assert destino.exists()

    con2 = duckdb.connect(str(destino), read_only=True)
    linhas = con2.execute("SELECT id, nome FROM itens ORDER BY id").fetchall()
    con2.close()
    assert linhas == [(1, "OS-100"), (2, "OS-200")]

    # Chamada repetida de garantir_arquivo_da_nuvem não baixa de novo
    res_dl2 = storage_nuvem.garantir_arquivo_da_nuvem(destino)
    assert res_dl2["baixado"] is False
    assert res_dl2["motivo"] == "ja_existe_local"


def test_download_nao_encontrado_retorna_graciosamente(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "srv-secret-key")

    def _fake_get(url: str, headers: dict[str, str], stream: bool, timeout: int) -> _FakeResponse:
        return _FakeResponse(400, text='{"statusCode":"404","error":"not_found","message":"Object not found"}')

    monkeypatch.setattr(storage_nuvem.requests, "get", _fake_get)

    destino = tmp_path / "inexistente.duckdb"
    res = storage_nuvem.baixar_arquivo_da_nuvem(destino)
    assert res["baixado"] is False
    assert res["motivo"] == "nao_encontrado"
    assert not destino.exists()
