"""Abertura por descritores no Linux: sem symlinks, arquivos especiais ou hard links."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path

FLAGS_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FLAGS_LEITURA = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


@contextmanager
def diretorio(caminho: Path):
    """Fixa cada componente do diretório, sem seguir links, inclusive na raiz."""
    caminho = Path(os.path.abspath(caminho))
    fd = os.open("/", FLAGS_DIR)
    try:
        for parte in caminho.parts[1:]:
            novo = os.open(parte, FLAGS_DIR, dir_fd=fd)
            os.close(fd)
            fd = novo
        yield fd
    finally:
        os.close(fd)


def conferir_regular(fd: int, modo: int | None = None) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("arquivo precisa ser comum, sem links")
    if modo is not None and (stat.S_IMODE(info.st_mode) != modo or info.st_uid != os.geteuid()):
        raise OSError("permissões de arquivo inseguras")
    return info


@contextmanager
def arquivo(raiz: Path, partes: tuple[str, ...]):
    if not partes or any(p in ("", ".", "..") or "/" in p or "\\" in p for p in partes):
        raise OSError("caminho inválido")
    with diretorio(raiz) as raiz_fd:
        pasta_fd = os.dup(raiz_fd)
        fd = None
        try:
            for parte in partes[:-1]:
                novo = os.open(parte, FLAGS_DIR, dir_fd=pasta_fd)
                os.close(pasta_fd)
                pasta_fd = novo
            fd = os.open(partes[-1], FLAGS_LEITURA, dir_fd=pasta_fd)
            conferir_regular(fd)
            yield fd
        finally:
            if fd is not None:
                os.close(fd)
            os.close(pasta_fd)


def ler_limitado(fd: int, limite: int) -> bytes:
    if conferir_regular(fd).st_size > limite:
        raise OverflowError("arquivo acima do limite")
    dados = bytearray()
    while len(dados) <= limite:
        bloco = os.read(fd, min(65536, limite + 1 - len(dados)))
        if not bloco:
            break
        dados.extend(bloco)
    if len(dados) > limite:
        raise OverflowError("arquivo acima do limite")
    conferir_regular(fd)
    return bytes(dados)
