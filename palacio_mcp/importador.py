"""Importação local e confirmada da nota deixada no repo pelo Codex."""

import argparse
import sys
from pathlib import Path

from . import arquivos, config, gravador
from .acervo import AcessoNegado
from .contador import FalhaNoContador


def ler_nota(repo: Path) -> str:
    try:
        with arquivos.arquivo(repo, (".palacio", "entrada.md")) as fd:
            texto = arquivos.ler_limitado(fd, gravador.LIMITE_TEXTO * 4).decode("utf-8")
    except (OSError, UnicodeError, OverflowError):
        raise AcessoNegado("nota indisponível ou acima do limite") from None
    return gravador.validar_texto(texto)


def importar(repo: Path, raiz: Path, projeto: str) -> bool:
    gravador.validar_projeto(projeto)
    texto = ler_nota(repo)
    # A validação de segredo e controle ocorre antes de qualquer prévia.
    if not sys.stdin.isatty():
        raise AcessoNegado("confirmação exige terminal interativo")
    print(f"Projeto de destino: {projeto}\n\n{texto}\n")
    try:
        confirmado = input("Acrescentar esta nota ao diário? Digite sim: ").strip().casefold() == "sim"
    except EOFError:
        confirmado = False
    if not confirmado:
        print("cancelado; nada foi gravado")
        return False
    # Usa a mesma cópia validada e exibida, sem reler um repo que pode ter mudado.
    gravador.acrescentar(raiz, projeto, texto, "codex-web")
    print("nota acrescentada ao diário com origem [codex-web]")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Importar nota do Codex após validação e confirmação")
    parser.add_argument("repo", type=Path)
    parser.add_argument("--projeto", required=True)
    args = parser.parse_args(argv)
    try:
        raiz = config.carregar_palacio_dir(config.ler_ambiente())
        importar(args.repo, raiz, args.projeto)
    except (AcessoNegado, ValueError) as erro:
        print(f"recusado: {erro}", file=sys.stderr)
        return 1
    except FalhaNoContador as falha:
        print(f"recusado: o contador de uso falhou e nada foi gravado. {falha.detalhe}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
