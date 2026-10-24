"""Gravador do diário: só acrescenta, e só em projetos/<nome>/diario.md.

O arquivo é aberto com O_APPEND, o mesmo modo do 'a' do Python. Com ele o
sistema operacional manda toda escrita para o fim do arquivo: nem um seek
para o início consegue sobrescrever entrada antiga.

Uso pelo terminal (/registrar), com o texto pela entrada padrão:
    python -m palacio_mcp.gravador <projeto>
"""

import os
import re
import stat
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Literal

from . import config, segredos
from .acervo import AcessoNegado, em_conversas

NOME_PROJETO = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
LIMITE_TEXTO = 4000
Origem = Literal["navegador", "terminal", "codex"]

# 'a' do Python = O_WRONLY | O_CREAT | O_APPEND. O_NOFOLLOW soma a recusa de
# diario.md que seja link simbólico: open(..., "a") seguiria o link (até
# eu/mestre.md, por exemplo).
FLAGS_ACRESCIMO = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC


def validar_projeto(projeto: str) -> None:
    if not isinstance(projeto, str) or not NOME_PROJETO.fullmatch(projeto):
        raise AcessoNegado(
            "nome de projeto inválido: use só letras minúsculas, números e hífen,"
            " começando por letra ou número (ex.: palacio)"
        )


def validar_texto(texto: str) -> str:
    """Devolve o texto pronto para gravar, ou levanta AcessoNegado."""
    texto = texto.replace("\r\n", "\n").strip()
    if not texto:
        raise AcessoNegado("texto vazio")
    if len(texto) > LIMITE_TEXTO:
        raise AcessoNegado(f"texto longo demais: o limite é {LIMITE_TEXTO} caracteres")
    # Caractere de controle (ex.: escape ANSI) ou invisível (ex.: espaço de
    # largura zero, que também serviria para quebrar um token e fugir do filtro).
    if any(c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf") for c in texto):
        raise AcessoNegado("texto com caractere de controle ou invisível")
    # O cabeçalho "## data [origem]" é do gravador; o texto não pode forjar um.
    if any(linha.lstrip().startswith("#") for linha in texto.splitlines()):
        raise AcessoNegado("linha começando com #: o cabeçalho da entrada é posto pelo gravador")
    achados = segredos.encontrar(texto)
    if achados:
        raise AcessoNegado(
            "texto recusado inteiro, parece conter segredo: "
            + ", ".join(achados)
            + ". Tire o segredo e tente de novo."
        )
    return texto


def caminho_do_diario(raiz: Path, projeto: str) -> Path:
    """Caminho de projetos/<projeto>/diario.md, conferido pelo caminho real."""
    validar_projeto(projeto)
    try:
        raiz_real = raiz.resolve(strict=True)
        esperado = raiz_real / "projetos" / projeto / "diario.md"
        real = esperado.resolve()
    except (OSError, RuntimeError):
        raise AcessoNegado("caminho inválido") from None

    if not real.is_relative_to(raiz_real):
        raise AcessoNegado("caminho fora do palácio")
    partes = real.relative_to(raiz_real).parts
    if partes[:1] in (("eu",), ("padroes",)) or em_conversas(partes):
        raise AcessoNegado("o diário nunca é gravado em eu/, padroes/ nem conversas/")
    if real != esperado:
        raise AcessoNegado(
            "o diário precisa ser um arquivo comum em projetos/<nome>/diario.md, sem link simbólico"
        )
    return esperado


def abrir_para_acrescimo(caminho: Path) -> int:
    """Descritor do diário aberto só para acréscimo."""
    try:
        fd = os.open(caminho, FLAGS_ACRESCIMO, 0o644)
    except OSError:
        raise AcessoNegado("não foi possível abrir o diário") from None
    info = os.fstat(fd)
    # Link físico (st_nlink > 1) também levaria a escrita para outro arquivo.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise AcessoNegado("o diário precisa ser um arquivo comum, sem link")
    return fd


def _termina_com_quebra(caminho: Path, tamanho: int) -> bool:
    fd = os.open(caminho, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return os.pread(fd, 1, tamanho - 1) == b"\n"
    finally:
        os.close(fd)


def _escrever_tudo(fd: int, dados: bytes) -> None:
    while dados:
        dados = dados[os.write(fd, dados) :]


def acrescentar(
    raiz: Path, projeto: str, texto: str, origem: Origem, agora: datetime | None = None
) -> str:
    """Acrescenta uma entrada no fim do diário e devolve o cabeçalho gravado."""
    if origem not in ("navegador", "terminal", "codex"):
        raise ValueError("origem precisa ser navegador, terminal ou codex")
    texto = validar_texto(texto)

    # Confere antes de criar a pasta (para não criar nada fora do lugar) e de
    # novo depois.
    caminho = caminho_do_diario(raiz, projeto)
    try:
        caminho.parent.mkdir(exist_ok=True)
    except OSError:
        raise AcessoNegado("não foi possível criar a pasta do projeto") from None
    caminho = caminho_do_diario(raiz, projeto)

    cabecalho = f"## {(agora or datetime.now()):%Y-%m-%d %H:%M} [{origem}]"
    fd = abrir_para_acrescimo(caminho)
    try:
        tamanho = os.fstat(fd).st_size
        if tamanho == 0:
            prefixo = f"# Diário: {projeto}\n\n"
        elif _termina_com_quebra(caminho, tamanho):
            prefixo = "\n"
        else:
            prefixo = "\n\n"
        _escrever_tudo(fd, f"{prefixo}{cabecalho}\n{texto}\n".encode("utf-8"))
    finally:
        os.close(fd)
    return cabecalho


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("uso: python -m palacio_mcp.gravador <projeto>  (texto pela entrada padrão)", file=sys.stderr)
        return 2
    projeto = argv[0]
    try:
        raiz = config.carregar_palacio_dir(config.ler_ambiente())
        cabecalho = acrescentar(raiz, projeto, sys.stdin.read(), "terminal")
    except (AcessoNegado, ValueError) as erro:
        print(f"recusado: {erro}", file=sys.stderr)
        return 1
    print(f"gravado no fim de projetos/{projeto}/diario.md: {cabecalho}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
