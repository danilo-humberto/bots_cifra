r"""CLI para construir e atualizar o banco DuckDB de 3 tabelas (fechamento, equipes, servicos_valores).

Exemplos de uso:
  1. Reconstruir o banco completo (derruba o antigo e aplica migrations/001_schema_inicial.sql):
     .\.venv\Scripts\python.exe scripts\importar_banco.py --fechamento base_fechamento.xlsx --equipes Valores__Igua.xlsx

  2. Adicionar ou atualizar apenas um ciclo novo (mantendo histórico, equipes e preços):
     .\.venv\Scripts\python.exe scripts\importar_banco.py --adicionar-ciclo ciclo_11.xlsx

  3. Atualizar apenas a tabela de equipes (aba 'Códigos TOA'):
     .\.venv\Scripts\python.exe scripts\importar_banco.py --atualizar-equipes Valores__Igua.xlsx
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_RAIZ = str(Path(__file__).resolve().parent.parent)
if _RAIZ not in sys.path:
    sys.path.insert(0, _RAIZ)

from dominio.corte.banco import (
    BANCO_PADRAO_PATH,
    adicionar_ou_atualizar_ciclo_fechamento,
    aplicar_migrations_banco,
    atualizar_equipes_banco,
    reconstruir_banco_completo,
)


def _fmt_int(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _fmt_brl(valor: float) -> str:
    texto = f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Constrói ou atualiza o banco DuckDB de 3 tabelas do Bot Corte Sergipe."
    )
    parser.add_argument(
        "--fechamento",
        help="Caminho da planilha de fechamento (ex.: base_fechamento.xlsx) para reconstrução completa.",
    )
    parser.add_argument(
        "--equipes",
        help="Caminho da planilha de equipes (ex.: Valores__Igua.xlsx, aba 'Códigos TOA').",
    )
    parser.add_argument(
        "--aba-equipes",
        default="Códigos TOA",
        help="Nome da aba de equipes no arquivo de equipes (padrão: 'Códigos TOA').",
    )
    parser.add_argument(
        "--abas-fechamento",
        nargs="+",
        help="Lista opcional de abas do fechamento (se omitido, detecta abas numéricas como 07, 8, 9, 10).",
    )
    parser.add_argument(
        "--adicionar-ciclo",
        help="Adiciona ou substitui apenas os ciclos presentes neste arquivo mantendo o restante do banco.",
    )
    parser.add_argument(
        "--atualizar-equipes",
        help="Atualiza apenas a tabela `equipes` a partir deste arquivo.",
    )
    parser.add_argument(
        "--migrar",
        action="store_true",
        help="Aplica todas as migrations pendentes (`migrations/*.sql`) no banco existente sem apagar dados.",
    )
    parser.add_argument(
        "--saida",
        default=str(BANCO_PADRAO_PATH),
        help=f"Caminho do arquivo .duckdb (padrão: {BANCO_PADRAO_PATH.name}).",
    )
    args = parser.parse_args(argv)
    destino = Path(args.saida).expanduser()

    try:
        if args.adicionar_ciclo:
            arq = Path(args.adicionar_ciclo.strip().strip('"').strip("'")).expanduser()
            print(f"[Incremental] Carregando ciclo(s) de '{arq}' em '{destino}'...")
            info = adicionar_ou_atualizar_ciclo_fechamento(
                arq,
                caminho_banco=destino,
                abas=args.abas_fechamento,
            )
            print("Carga incremental concluída!")
            print(f"  - Ciclos carregados: {info['ciclos_carregados']}")
            print(f"  - Linhas inseridas : {_fmt_int(info['linhas_inseridas'])}")
            print(f"  - Tempo            : {info['duracao_segundos']}s")
            return 0

        if args.atualizar_equipes:
            arq = Path(args.atualizar_equipes.strip().strip('"').strip("'")).expanduser()
            print(f"[Equipes] Atualizando tabela `equipes` via '{arq}' (aba '{args.aba_equipes}')...")
            info = atualizar_equipes_banco(
                arq,
                caminho_banco=destino,
                aba=args.aba_equipes,
            )
            print("Tabela `equipes` atualizada!")
            print(f"  - Equipes válidas  : {_fmt_int(info['total_equipes'])}")
            print(f"  - Sem código (ign.): {_fmt_int(info['stats']['ignoradas_sem_codigo'])}")
            print(f"  - Tempo            : {info['duracao_segundos']}s")
            return 0

        if args.migrar:
            print(f"[Migrations] Verificando migrations pendentes em '{destino}'...")
            aplicadas = aplicar_migrations_banco(destino)
            if aplicadas:
                print(f"Migrations aplicadas com sucesso: {', '.join(aplicadas)}")
            else:
                print("Nenhuma migration pendente — banco já está atualizado.")
            return 0

        if not args.fechamento:
            parser.error(
                "Informe --fechamento (reconstrução completa), --adicionar-ciclo, --atualizar-equipes ou --migrar."
            )

        arq_fech = Path(args.fechamento.strip().strip('"').strip("'")).expanduser()
        arq_eq = (
            Path(args.equipes.strip().strip('"').strip("'")).expanduser()
            if args.equipes
            else None
        )
        print(f"[1/3] Lendo fechamento de '{arq_fech}'...")
        if arq_eq:
            print(f"[2/3] Lendo equipes de '{arq_eq}' (aba '{args.aba_equipes}')...")
        print(f"[3/3] Aplicando migrations (001 + 002) e construindo '{destino}'...")

        info = reconstruir_banco_completo(
            arq_fech,
            fonte_equipes=arq_eq,
            caminho_banco=destino,
            abas_fechamento=args.abas_fechamento,
            aba_equipes=args.aba_equipes,
        )
        resumo = info["resumo"]
        print("\nBanco DuckDB (3 tabelas) construído com sucesso!")
        print(f"  - Arquivo          : {info['caminho_banco']} ({info['tamanho_banco_mb']} MB)")
        print(f"  - Tempo total      : {info['duracao_segundos']}s")
        print(f"  - Abas fechamento  : {info['abas_fechamento']}")
        print(f"  - Linhas fechamento: {_fmt_int(info['total_linhas_fechamento'])}")
        print(
            f"  - Tabela equipes   : {_fmt_int(info['total_equipes_cadastradas'])} cadastradas "
            f"({info['stats_equipes']['ignoradas_sem_codigo']} sem código ignoradas)"
        )
        print(f"  - Tabela servicos  : {_fmt_int(info['total_servicos_valores'])} serviços únicos")
        print(f"  - Ciclos no banco  : {resumo['ciclos']}")
        print(f"  - Casamento equipes: {resumo['taxa_casamento_equipes_pct']}% das linhas")
        print(f"  - Valor total base : {_fmt_brl(resumo['valor_total_base'])}")
        return 0
    except Exception as exc:
        print(f"Erro na importação: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
