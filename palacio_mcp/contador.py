"""Contador de uso: anota cada leitura e gravação do acervo em .dados/uso.jsonl.

Quem lê ou grava abre uma operação e chama aceitar() antes de entregar o texto
ou de tocar no acervo. Se a linha não sair, a operação para ali. Se ela
seguisse mesmo assim, bastaria encher o disco para ler sem deixar rastro.

Cada linha é um JSON. Linhas com o mesmo id são a mesma operação, e vale a
última. O texto lido ou gravado nunca entra, só o tamanho dele.
"""

import fcntl
import json
import logging
import os
import secrets
import shlex
import stat
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from . import arquivos, config, segredos
from .acervo import AcessoNegado

ARQUIVO = "uso.jsonl"
Porta = Literal["claude-web", "gpt", "codex-web", "terminal", "desconhecida"]
Acao = Literal["ler", "gravar"]
LIMITE_CAMINHO = 1024
# O tempo do filtro de segredos cresce com o quadrado do tamanho: um caminho de
# 32 mil letras pararia o servidor por mais de 40 s. Por isso ele só vê este
# começo, com folga para reconhecer um segredo que atravesse o ponto do corte.
JANELA_DO_FILTRO = 2 * LIMITE_CAMINHO
CAMINHO_OMITIDO = "[caminho omitido: parece conter segredo]"
MARCA_DO_CORTE = "[cortado]"
# Leitura e escrita, e não só escrita, porque é preciso olhar o último byte.
FLAGS = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
logger = logging.getLogger("palacio_mcp.contador")


class FalhaNoContador(Exception):
    """A mensagem é o aviso para o cliente, então não cita caminho do sistema.
    O detalhe diz o que consertar e só vai para o log e para o terminal."""

    def __init__(self, detalhe: str):
        super().__init__(
            "o contador de uso falhou, então nada foi entregue nem gravado;"
            " o motivo está no log do servidor"
        )
        self.detalhe = detalhe


def _caminho_para_registro(caminho: str) -> str:
    """O filtro vem antes do corte: um segredo cortado ao meio não seria reconhecido."""
    comeco = caminho[:JANELA_DO_FILTRO]
    # Quebra de linha ou caractere invisível no meio também esconderia o segredo do filtro.
    visivel = "".join(c for c in comeco if unicodedata.category(c) not in ("Cc", "Cf"))
    if any(segredos.encontrar(texto) for texto in {comeco, visivel}):
        return CAMINHO_OMITIDO
    if len(caminho) > LIMITE_CAMINHO:
        return caminho[:LIMITE_CAMINHO] + MARCA_DO_CORTE
    return caminho


def _exigir_permissao(fd: int, modo: int, caminho: Path) -> None:
    info = os.fstat(fd)
    if stat.S_IMODE(info.st_mode) != modo or info.st_uid != os.geteuid():
        raise FalhaNoContador(
            f"{caminho} precisa ser do usuário que roda o servidor, com permissão {modo:o}."
            f" Conserto: chmod {modo:o} {shlex.quote(str(caminho))}"
        )


class Contador:
    """Cuida do arquivo: abrir com segurança, trancar e escrever a linha inteira ou nada."""

    def __init__(self, pasta: Path | None = None):
        self.pasta = Path(config.PASTA_DADOS if pasta is None else pasta)

    def conferir(self) -> None:
        """Abre o registro sem escrever, para o servidor descobrir o problema antes de subir."""
        with self._aberto():
            pass

    @contextmanager
    def operacao(self, porta: Porta, acao: Acao, caminho: str) -> Iterator["Operacao"]:
        """Anota como termina o que acontece dentro do with, inclusive a recusa e o erro."""
        op = Operacao(self, porta, acao, caminho)
        try:
            yield op
        except FalhaNoContador:
            raise
        except BaseException as erro:  # também o Ctrl+C de quem grava pelo terminal
            op.encerrar(erro)
            raise
        if not op.aceita:
            raise RuntimeError("operação terminou sem registro")

    def escrever(self, registro: dict) -> None:
        # Só ASCII: quebra de linha, escape de terminal e caractere invisível que
        # venham no caminho saem escapados, e ninguém forja outra linha.
        linha = (json.dumps(registro, ensure_ascii=True) + "\n").encode("ascii")
        with self._aberto() as fd:
            tamanho = os.fstat(fd).st_size
            # Uma queda de energia pode deixar a última linha pela metade. Colada
            # nela, a linha nova também ficaria ilegível.
            if tamanho and os.pread(fd, 1, tamanho - 1) != b"\n":
                linha = b"\n" + linha
            try:
                while linha:
                    linha = linha[os.write(fd, linha) :]
                # Sem isto, a linha ainda estaria só na memória quando o texto saísse.
                os.fsync(fd)
            except BaseException:
                os.ftruncate(fd, tamanho)
                raise

    @contextmanager
    def _aberto(self) -> Iterator[int]:
        """O registro, já trancado. Cria a pasta e o arquivo se faltarem, mas não
        corrige a permissão dos que já existem."""
        try:
            with arquivos.diretorio(self.pasta.parent) as pai:
                try:
                    os.mkdir(self.pasta.name, 0o700, dir_fd=pai)
                except FileExistsError:
                    pass
            with arquivos.diretorio(self.pasta) as pasta_fd:
                _exigir_permissao(pasta_fd, 0o700, self.pasta)
                fd = os.open(ARQUIVO, FLAGS, 0o600, dir_fd=pasta_fd)
                try:
                    arquivos.conferir_regular(fd)
                    _exigir_permissao(fd, 0o600, self.pasta / ARQUIVO)
                    # O servidor e o gravador do terminal são processos diferentes
                    # e escrevem no mesmo arquivo: um espera o outro.
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    yield fd
                finally:
                    os.close(fd)
        except OSError as erro:
            raise FalhaNoContador(
                f"não deu para usar {self.pasta / ARQUIVO}: {erro.strerror or erro}"
            ) from None


class Operacao:
    """Cuida do que a linha diz. Todas as linhas de uma operação levam o mesmo id."""

    def __init__(self, contador: Contador, porta: Porta, acao: Acao, caminho: str):
        self._contador = contador
        self._porta, self._acao = porta, acao
        self._caminho = _caminho_para_registro(caminho)
        # 12 caracteres, porque um id repetido esconderia uma operação antiga.
        self._id = secrets.token_hex(6)
        self.aceita = False

    def aceitar(self, texto: str) -> None:
        """Chame antes de entregar o texto ou de tocar no acervo."""
        self._anotar("aceito", len(texto), None)
        self.aceita = True

    def encerrar(self, erro: BaseException) -> None:
        negado = isinstance(erro, AcessoNegado)
        # Só a mensagem do AcessoNegado é segura; a dos outros erros pode citar caminho ou texto.
        motivo = str(erro) if negado else type(erro).__name__
        if not self.aceita:
            self._anotar("recusado" if negado else "falhou", 0, motivo)
            return
        try:
            self._anotar("falhou", 0, motivo)
        except FalhaNoContador:
            pass  # o log já recebeu o aviso, e quem chamou precisa ver o erro original

    def _anotar(self, resultado: str, caracteres: int, motivo: str | None) -> None:
        try:
            self._contador.escrever({
                "id": self._id,
                "quando": datetime.now().astimezone().isoformat(timespec="seconds"),
                "porta": self._porta,
                "acao": self._acao,
                "caminho": self._caminho,
                "caracteres": caracteres,
                "resultado": resultado,
                "motivo": motivo,
            })
        except FalhaNoContador as falha:
            logger.error("contador de uso falhou ao anotar id=%s resultado=%s: %s", self._id, resultado, falha.detalhe)
            raise
