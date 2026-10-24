"""Leitura do acervo com as travas de caminho.

As mensagens de AcessoNegado vão para o cliente, então nunca citam caminhos
do sistema.
"""

import posixpath
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import arquivos

LIMITE_LEITURA = 256 * 1024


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


def ler_indice(raiz: Path) -> str:
    return ler_arquivo(raiz, "INDEX.md")


def partes_codex(caminho: str) -> tuple[str, ...]:
    """Escopo exato, sem normalização que transforme entrada proibida em permitida."""
    if (
        not isinstance(caminho, str)
        or not caminho
        or len(caminho) > 1024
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
    resolver(raiz, caminho)
    try:
        with arquivos.arquivo(raiz, partes) as fd:
            return arquivos.ler_limitado(fd, LIMITE_LEITURA).decode("utf-8")
    except (OSError, UnicodeError):
        raise AcessoNegado("arquivo indisponível") from None
