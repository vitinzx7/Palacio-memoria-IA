"""Leitura do acervo com as travas de caminho.

As mensagens de AcessoNegado vão para o cliente, então nunca citam caminhos
do sistema.
"""

import os
import posixpath
import re
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import arquivos

LIMITE_LEITURA = 256 * 1024
LIMITE_CAMINHO = 1024
# Nome de pasta de projeto ou de tema de estudo.
NOME_DE_PASTA = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SALAS_COM_PASTAS = ("projetos", "estudo")


class AcessoNegado(Exception):
    """Recusa com mensagem segura para devolver ao cliente."""


def em_conversas(partes: tuple[str, ...]) -> bool:
    """projetos/<nome>/conversas/ e tudo abaixo dela."""
    partes = tuple(p.casefold() for p in partes)
    return len(partes) >= 3 and partes[0] == "projetos" and partes[2] == "conversas"


def resolver(raiz: Path, caminho: str) -> Path:
    """Devolve o caminho real de um .md do acervo ou levanta AcessoNegado."""
    if not caminho or not caminho.strip() or "\x00" in caminho:
        raise AcessoNegado("caminho vazio ou inválido")
    if len(caminho) > LIMITE_CAMINHO:
        raise AcessoNegado(f"caminho longo demais: o limite é {LIMITE_CAMINHO} caracteres")
    if caminho.startswith(("/", "\\", "~")) or PureWindowsPath(caminho).drive:
        raise AcessoNegado(
            "use um caminho relativo ao palácio, como projetos/palacio/diario.md"
        )
    if PurePosixPath(caminho).suffix.casefold() != ".md":
        raise AcessoNegado("só arquivos .md podem ser lidos")
    # Checa o caminho pedido e, mais abaixo, o caminho real: um link
    # simbólico não pode levar para dentro de conversas/, nem sair dela.
    if em_conversas(PurePosixPath(posixpath.normpath(caminho)).parts):
        raise AcessoNegado("conversas/ não é lida por esta porta")

    try:
        raiz_real = raiz.resolve(strict=True)
        alvo = (raiz_real / caminho).resolve()
    except (OSError, RuntimeError):
        raise AcessoNegado("caminho inválido") from None

    if not alvo.is_relative_to(raiz_real):
        raise AcessoNegado("caminho fora do palácio")
    if em_conversas(alvo.relative_to(raiz_real).parts):
        raise AcessoNegado("conversas/ não é lida por esta porta")
    if alvo.suffix.casefold() != ".md":
        raise AcessoNegado("só arquivos .md podem ser lidos")
    if not alvo.is_file():
        raise AcessoNegado("arquivo não encontrado no palácio")
    return alvo


def ler_arquivo(raiz: Path, caminho: str) -> str:
    return resolver(raiz, caminho).read_text(encoding="utf-8")


def pastas(raiz: Path, sala: str) -> list[str]:
    """Pastas de verdade em <sala>/, sem seguir link e só com nome válido."""
    lugar = raiz / sala
    if lugar.is_symlink() or not lugar.is_dir():
        return []
    try:
        with os.scandir(lugar) as entradas:
            return sorted(
                e.name for e in entradas if e.is_dir(follow_symlinks=False) and NOME_DE_PASTA.fullmatch(e.name)
            )
    except OSError:
        return []


def ler_indice(raiz: Path) -> str:
    """O INDEX.md e, no fim, as pastas que existem agora, para o cliente
    usar o nome de um tema que já existe em vez de criar outro parecido."""
    indice = ler_arquivo(raiz, "INDEX.md")
    linhas = [
        f"- {sala}/: {', '.join(pastas(raiz, sala)) or '(nenhuma)'}" for sala in SALAS_COM_PASTAS
    ]
    return indice.rstrip("\n") + "\n\n## Pastas que existem agora (lista do servidor)\n\n" + "\n".join(linhas) + "\n"


def partes_codex(caminho: str) -> tuple[str, ...]:
    """Escopo exato, sem normalização que transforme entrada proibida em permitida."""
    if (
        not isinstance(caminho, str)
        or not caminho
        or len(caminho) > LIMITE_CAMINHO
        or caminho.startswith(("/", "~"))
        or "\\" in caminho
        or "%" in caminho
        or PureWindowsPath(caminho).drive
        or any(unicodedata.category(c) in ("Cc", "Cf") for c in caminho)
    ):
        raise AcessoNegado("caminho não permitido")
    partes = tuple(caminho.split("/"))
    if (
        any(p in ("", ".", "..") or p.casefold() == "conversas" for p in partes)
        or PurePosixPath(caminho).suffix.casefold() != ".md"
    ):
        raise AcessoNegado("caminho não permitido")
    return partes


def ler_codex(raiz: Path, caminho: str) -> str:
    partes = partes_codex(caminho)
    # Reaproveita as guardas do acervo. A abertura seguinte não segue links e
    # confere o descritor real, inclusive se algo mudou depois de resolver().
    try:
        resolver(raiz, caminho)
        with arquivos.arquivo(raiz, partes) as fd:
            return arquivos.ler_limitado(fd, LIMITE_LEITURA).decode("utf-8")
    except (OSError, UnicodeError):
        raise AcessoNegado("arquivo indisponível") from None
