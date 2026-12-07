"""Servidor-ponte PostgreSQL (somente leitura) para expor o DuckDB na rede local.

Permite que colegas na mesma rede conectem ao ``producao_corte.duckdb`` usando
o DBeaver (driver **PostgreSQL**), com usuário e senha, sem precisar compartilhar
pastas do Windows nem expor o arquivo ``.env``.

Uso básico:
    .\\.venv\\Scripts\\python.exe servir_banco_rede.py

Com credenciais personalizadas (ou via variáveis no .env):
    .\\.venv\\Scripts\\python.exe servir_banco_rede.py --user analista --password sua_senha --port 5433
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import sys
from pathlib import Path
from typing import Optional

import duckdb
from buenavista import bv_dialects, postgres, rewrite
from buenavista.backends.duckdb import DuckDBConnection, DuckDBQueryResult, DuckDBSession
from dotenv import load_dotenv

BANCO_PADRAO = Path(__file__).resolve().parent / "producao_corte.duckdb"


class DuckDBPostgresRewriter(rewrite.Rewriter):
    """Reescrita mínima para compatibilidade com DBeaver / driver JDBC PostgreSQL."""

    def rewrite(self, sql: str) -> str:
        if sql.strip().lower() == "select pg_catalog.version()":
            return "SELECT 'PostgreSQL 14.0 (DuckDB proxy)' as version"
        return super().rewrite(sql)


class DuckDB2Session(DuckDBSession):
    """Extensão do DuckDBSession compatível com DuckDB 2.x (usa to_arrow_reader)."""

    def execute_sql(self, sql: str, params=None) -> DuckDBQueryResult:
        # No DuckDB 2.x, fetch_record_batch() foi substituído por to_arrow_reader().
        # Para preservar toda a lógica de transação e reescrita do Buena Vista,
        # interceptamos apenas a leitura do resultado quando necessário.
        if hasattr(self._cursor, "fetch_record_batch"):
            return super().execute_sql(sql, params)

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
                return DuckDBQueryResult(status="BEGIN")
        elif "begin" in lsql or "start transaction" in lsql:
            lsql = "begin"
            self.in_txn = True
            status = "BEGIN"

        sql_reescrito = self.rewrite_sql(sql)
        if not sql_reescrito or not sql_reescrito.strip():
            return DuckDBQueryResult(status="SET")

        if params:
            self._cursor.execute(sql_reescrito, params)
        else:
            self._cursor.execute(sql_reescrito)

        if status:
            return DuckDBQueryResult(status=status)

        rb = None
        if self._cursor.description:
            if "load " in lsql:
                self.refresh_config()
                status = "LOAD"
            elif not ("insert " in lsql or "update " in lsql or "delete " in lsql):
                rb = self._cursor.to_arrow_reader()
        return DuckDBQueryResult(rb, status)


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
