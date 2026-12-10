"""Servidor-ponte PostgreSQL (somente leitura) para expor o DuckDB na rede local.

Permite que colegas na mesma rede conectem ao ``producao_corte.duckdb`` usando
o DBeaver (driver **PostgreSQL**), com usuário e senha, sem precisar compartilhar
pastas do Windows nem expor o arquivo ``.env``.

Uso básico:
    .\\.venv\\Scripts\\python.exe scripts\\servir_banco_rede.py

Com credenciais personalizadas (ou via variáveis no .env):
    .\\.venv\\Scripts\\python.exe scripts\\servir_banco_rede.py --user analista --password sua_senha --port 5433
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import socket
import sys
from pathlib import Path
from typing import Optional

import duckdb
import pyarrow as pa
from buenavista import bv_dialects, postgres, rewrite
from buenavista.backends.duckdb import (
    DuckDBConnection,
    DuckDBQueryResult,
    DuckDBSession,
    RecordBatchIterator,
    to_bvtype,
)
from buenavista.core import BVType
from dotenv import load_dotenv

_RAIZ = Path(__file__).resolve().parent.parent
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

BANCO_PADRAO = _RAIZ / "producao_corte.duckdb"


def to_bvtype_compat(t: pa.DataType) -> BVType:
    """Mapeia tipos PyArrow do DuckDB 2.x (incluindo null/string_view) para BVType."""
    if pa.types.is_null(t):
        # Colunas de catálogo (pg_catalog.*) no DuckDB 2.x podem ter tipo Arrow `null`.
        # Retornar TEXT (OID 25) evita erro no driver JDBC do DBeaver; os valores seguem NULL.
        return BVType.TEXT
    if hasattr(pa.types, "is_string_view") and pa.types.is_string_view(t):
        return BVType.TEXT
    if hasattr(pa.types, "is_binary_view") and pa.types.is_binary_view(t):
        return BVType.BYTES
    if pa.types.is_uint64(t) or pa.types.is_uint32(t):
        return BVType.BIGINT
    try:
        return to_bvtype(t)
    except Exception:
        return BVType.TEXT


class DuckDB2QueryResult(DuckDBQueryResult):
    """QueryResult compatível com tipos Arrow do DuckDB 2.x."""

    def __init__(
        self, rbr: Optional[pa.RecordBatchReader] = None, status: Optional[str] = None
    ):
        super().__init__(rbr=None, status=status)
        if rbr is not None:
            self.rbr = rbr
            self.rbi = RecordBatchIterator(self.rbr)
            self.bvtypes = [to_bvtype_compat(s.type) for s in rbr.schema]


_REG_CAST_RE = re.compile(
    r"CAST\s*\(\s*([^()]+?)\s+AS\s+(?:PG_CATALOG\.)?REG(?:CLASS|TYPE|PROC|PROCEDURE|OPER|OPERATOR|CONFIG)\s*\)",
    re.IGNORECASE,
)
_REG_COLON_RE = re.compile(
    r"::(?:pg_catalog\.)?reg(?:class|type|proc|procedure|oper|operator|config)\b",
    re.IGNORECASE,
)
_PG_GET_USERBYID_RE = re.compile(
    r"(?:pg_catalog\.)?pg_get_userbyid\s*\(([^()]*)\)",
    re.IGNORECASE,
)
_PG_GET_EXPR_3ARGS_RE = re.compile(
    r"((?:pg_catalog\.)?pg_get_expr\s*\(\s*[^,()]+,\s*[^,()]+?)\s*,\s*(?:true|false)\s*\)",
    re.IGNORECASE,
)
_PG_SETTINGS_RESET_VAL_RE = re.compile(
    r"\bSELECT\s+reset_val\s+FROM\s+(?:pg_catalog\.)?pg_settings\b",
    re.IGNORECASE,
)


def limpar_dialeto_pg_para_duckdb(sql: str) -> str:
    """Remove casts/funções específicas de catálogo do PostgreSQL que não existem no DuckDB."""
    sql = _REG_COLON_RE.sub("", sql)
    sql = _REG_CAST_RE.sub(r"\1", sql)
    sql = _PG_GET_USERBYID_RE.sub(r"CAST(\1 AS VARCHAR)", sql)
    sql = _PG_GET_EXPR_3ARGS_RE.sub(r"\1)", sql)
    sql = _PG_SETTINGS_RESET_VAL_RE.sub(
        "SELECT setting AS reset_val FROM pg_settings", sql
    )
    return sql


class DuckDBPostgresRewriter(rewrite.Rewriter):
    """Reescrita mínima para compatibilidade com DBeaver / driver JDBC PostgreSQL."""

    def rewrite(self, sql: str) -> str:
        if sql.strip().lower() == "select pg_catalog.version()":
            return "SELECT 'PostgreSQL 14.0 (DuckDB proxy)' as version"
        sql_limpo = limpar_dialeto_pg_para_duckdb(sql)
        reescrito = super().rewrite(sql_limpo)
        return limpar_dialeto_pg_para_duckdb(reescrito)


class DuckDB2Session(DuckDBSession):
    """Extensão do DuckDBSession compatível com DuckDB 2.x e introspecção do DBeaver."""

    def rewrite_sql(self, sql: str) -> str:
        return limpar_dialeto_pg_para_duckdb(super().rewrite_sql(sql))

    def execute_sql(self, sql: str, params=None) -> DuckDB2QueryResult:
        import sqlglot

        status = ""
        try:
            lsql = sqlglot.parse_one(sql).sql(comments=False)
        except Exception:
            lsql = sql

        lsql = lsql.lower()
        if self.in_txn:
            if "commit" in lsql:
                self.in_txn = False
                status = "COMMIT"
            elif "rollback" in lsql:
                self.in_txn = False
                status = "ROLLBACK"
            elif "begin" in lsql or "start transaction" in lsql:
                return DuckDB2QueryResult(status="BEGIN")
        elif "begin" in lsql or "start transaction" in lsql:
            lsql = "begin"
            self.in_txn = True
            status = "BEGIN"

        sql_reescrito = self.rewrite_sql(sql)
        if not sql_reescrito or not sql_reescrito.strip():
            return DuckDB2QueryResult(status="SET")

        if params:
            self._cursor.execute(sql_reescrito, params)
        else:
            self._cursor.execute(sql_reescrito)

        if status:
            return DuckDB2QueryResult(status=status)

        rb = None
        if self._cursor.description:
            if "load " in lsql:
                self.refresh_config()
                status = "LOAD"
            elif not ("insert " in lsql or "update " in lsql or "delete " in lsql):
                # Drena o resultado para Arrow em memória imediatamente para evitar
                # `Resource In Use Error: connection has an open result` no DuckDB 2.x.
                if hasattr(self._cursor, "to_arrow_table"):
                    rb = self._cursor.to_arrow_table().to_reader()
                else:
                    rb = self._cursor.fetch_record_batch()
        return DuckDB2QueryResult(rb, status)


class DuckDB2Connection(DuckDBConnection):
    """Conexão Buena Vista para DuckDB 2.x com sessões somente leitura."""

    def new_session(self) -> DuckDB2Session:
        cursor = self.db.cursor()
        cursor.execute("SET search_path='main'")
        return DuckDB2Session(cursor)


def descobrir_ip_local() -> str:
    """Descobre o IPv4 principal desta máquina na rede local."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def criar_servidor(
    caminho_banco: Path,
    host: str,
    port: int,
    usuario: str,
    senha: str,
) -> tuple[postgres.BuenaVistaServer, duckdb.DuckDBPyConnection]:
    """Abre o DuckDB em modo somente leitura blindado e instancia o servidor PostgreSQL."""
    if not caminho_banco.exists():
        raise FileNotFoundError(f"Banco DuckDB não encontrado em: {caminho_banco}")

    # BuenaVistaServer.verify_request exige BUENAVISTA_HOST definido para aceitar
    # conexões vindas de outros IPs além de 127.0.0.1.
    os.environ["BUENAVISTA_HOST"] = host

    db = duckdb.connect(
        str(caminho_banco),
        read_only=True,
        config={"enable_external_access": False},
    )
    rewriter = DuckDBPostgresRewriter(bv_dialects.BVPostgres(), bv_dialects.BVDuckDB())
    server = postgres.BuenaVistaServer(
        (host, port),
        DuckDB2Connection(db),
        rewriter=rewriter,
        auth={usuario: senha},
    )
    return server, db


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Expõe o banco DuckDB na rede local via protocolo PostgreSQL (somente leitura)."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=BANCO_PADRAO,
        help=f"Caminho do arquivo .duckdb (padrão: {BANCO_PADRAO.name}).",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("DB_PROXY_HOST", "0.0.0.0"),
        help="Endereço de escuta (padrão: 0.0.0.0 para aceitar conexões na rede local).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("DB_PROXY_PORT", "5433")),
        help="Porta TCP do servidor PostgreSQL (padrão: 5433).",
    )
    parser.add_argument(
        "--user",
        default=os.getenv("DB_PROXY_USER", "analista"),
        help="Usuário para conexão no DBeaver (padrão: analista).",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("DB_PROXY_PASS", ""),
        help="Senha para conexão no DBeaver (se omitida, gera uma senha aleatória na hora).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    senha = args.password.strip() if args.password else secrets.token_urlsafe(12)
    ip_rede = descobrir_ip_local() if args.host == "0.0.0.0" else args.host

    try:
        server, db = criar_servidor(
            caminho_banco=args.db,
            host=args.host,
            port=args.port,
            usuario=args.user,
            senha=senha,
        )
    except Exception as exc:
        print(f"Erro ao iniciar servidor DuckDB->PostgreSQL: {exc}", file=sys.stderr)
        return 1

    _, porta_ativa = server.server_address
    print("=" * 68)
    print("  Servidor DuckDB (somente leitura) ativo para DBeaver na rede!")
    print("=" * 68)
    print(f"  Banco     : {args.db}")
    print("  Driver    : PostgreSQL")
    print(f"  Host / IP : {ip_rede}")
    print(f"  Porta     : {porta_ativa}")
    print(f"  Database  : {args.db.stem}")
    print(f"  Usuário   : {args.user}")
    print(f"  Senha     : {senha}")
    print(f"  URI JDBC  : jdbc:postgresql://{ip_rede}:{porta_ativa}/{args.db.stem}")
    print("=" * 68)
    print("  Pressione Ctrl+C para encerrar o servidor.")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando servidor...")
    finally:
        server.server_close()
        db.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
