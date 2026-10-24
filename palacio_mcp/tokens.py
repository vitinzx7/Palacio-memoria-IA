"""Cadastro local de tokens de leitura. Nunca armazena o token em claro."""

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import acervo, arquivos, config

NOME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
FORMATO_TOKEN = re.compile(r"plc_[A-Za-z0-9_-]{43}")
HASH = re.compile(r"[a-f0-9]{64}")
MAX_TOKENS = 128
MAX_CAMINHOS = 256
LIMITE_CADASTRO = 1024 * 1024


class CadastroInvalido(Exception):
    """Mensagem intencionalmente genérica; não inclui dados do cadastro."""


@dataclass(frozen=True)
class Registro:
    nome: str
    hash: str = field(repr=False)
    caminhos: tuple[str, ...]
    criado_em: str


def resumo(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _validar(dados: object) -> list[Registro]:
    if not isinstance(dados, dict) or dados.get("versao") != 1:
        raise ValueError
    entradas = dados.get("tokens")
    if not isinstance(entradas, list) or len(entradas) > MAX_TOKENS:
        raise ValueError
    registros = []
    nomes, hashes = set(), set()
    for entrada in entradas:
        if not isinstance(entrada, dict) or set(entrada) != {"nome", "hash", "caminhos", "criado_em"}:
            raise ValueError
        nome, digest, caminhos, data = (entrada[k] for k in ("nome", "hash", "caminhos", "criado_em"))
        if not isinstance(nome, str) or not NOME.fullmatch(nome) or nome in nomes:
            raise ValueError
        if not isinstance(digest, str) or not HASH.fullmatch(digest) or digest in hashes:
            raise ValueError
        if not isinstance(caminhos, list) or len(caminhos) > MAX_CAMINHOS:
            raise ValueError
        if any(not isinstance(c, str) or len(c) > 1024 for c in caminhos):
            raise ValueError
        # Caminhos adulterados não concedem acesso: a porta revalida cada um.
        if len(set(caminhos)) != len(caminhos):
            raise ValueError
        if not isinstance(data, str):
            raise ValueError
        instante = datetime.fromisoformat(data)
        if instante.tzinfo is None or instante.isoformat() != data:
            raise ValueError
        nomes.add(nome)
        hashes.add(digest)
        registros.append(Registro(nome, digest, tuple(caminhos), data))
    return registros


class Cadastro:
    def __init__(self, pasta: Path):
        self.pasta = Path(pasta)

    @contextmanager
    def _pasta(self, criar: bool = False):
        if criar:
            with arquivos.diretorio(self.pasta.parent) as pai:
                try:
                    os.mkdir(self.pasta.name, 0o700, dir_fd=pai)
                except FileExistsError:
                    pass
        with arquivos.diretorio(self.pasta) as fd:
            info = os.fstat(fd)
            if stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
                raise OSError("permissões de diretório inseguras")
            yield fd

    @staticmethod
    def _ler(pasta_fd: int) -> list[Registro]:
        try:
            fd = os.open("tokens.json", arquivos.FLAGS_LEITURA, dir_fd=pasta_fd)
        except FileNotFoundError:
            return []
        try:
            arquivos.conferir_regular(fd, 0o600)
            dados = arquivos.ler_limitado(fd, LIMITE_CADASTRO)
            return _validar(json.loads(dados))
        finally:
            os.close(fd)

    def listar(self) -> list[Registro]:
        try:
            with self._pasta() as fd:
                return self._ler(fd)
        except FileNotFoundError:
            # Só uma pasta realmente ausente é cadastro vazio; um symlink ou
            # JSON ilegível não entra nesse caso.
            return []
        except (OSError, ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
            raise CadastroInvalido("cadastro de tokens indisponível") from None

    @contextmanager
    def _escrita(self):
        try:
            with self._pasta(criar=True) as pasta_fd:
                fd = os.open(
                    "tokens.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                    0o600, dir_fd=pasta_fd,
                )
                try:
                    arquivos.conferir_regular(fd, 0o600)
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    registros = self._ler(pasta_fd)
                    yield registros
                    self._salvar(pasta_fd, registros)
                finally:
                    os.close(fd)
        except (OSError, ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
            raise CadastroInvalido("cadastro de tokens indisponível") from None

    @staticmethod
    def _salvar(pasta_fd: int, registros: list[Registro]) -> None:
        dados = json.dumps({"versao": 1, "tokens": [asdict(r) for r in registros]}, ensure_ascii=True) + "\n"
        if len(dados.encode("utf-8")) > LIMITE_CADASTRO:
            raise CadastroInvalido("limite de tamanho do cadastro atingido")
        nome = ".tokens-" + secrets.token_hex(12)
        fd = os.open(nome, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=pasta_fd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as arquivo:
                arquivo.write(dados)
                arquivo.flush()
                os.fsync(arquivo.fileno())
            os.replace(nome, "tokens.json", src_dir_fd=pasta_fd, dst_dir_fd=pasta_fd)
            os.fsync(pasta_fd)
        finally:
            try:
                os.unlink(nome, dir_fd=pasta_fd)
            except FileNotFoundError:
                pass

    def criar(self, nome: str, caminhos: list[str], raiz: Path) -> str:
        if not NOME.fullmatch(nome) or len(caminhos) > MAX_CAMINHOS:
            raise CadastroInvalido("nome ou escopo inválido")
        caminhos = sorted(set(caminhos))
        for caminho in caminhos:
            try:
                acervo.ler_codex(raiz, caminho)
            except (acervo.AcessoNegado, OverflowError):
                raise CadastroInvalido("escopo inválido ou arquivo indisponível") from None
        with self._escrita() as registros:
            if len(registros) >= MAX_TOKENS or any(r.nome == nome for r in registros):
                raise CadastroInvalido("nome já cadastrado ou limite de tokens atingido")
            token = "plc_" + secrets.token_urlsafe(32)
            registros.append(Registro(nome, resumo(token), tuple(caminhos), datetime.now(timezone.utc).isoformat()))
        return token

    def revogar(self, nome: str) -> None:
        if not NOME.fullmatch(nome):
            raise CadastroInvalido("nome inválido")
        with self._escrita() as registros:
            if not any(r.nome == nome for r in registros):
                raise CadastroInvalido("nome não cadastrado")
            registros[:] = [r for r in registros if r.nome != nome]

    def autenticar(self, token: str) -> Registro | None:
        if len(token) > 128 or not FORMATO_TOKEN.fullmatch(token):
            return None
        digest = resumo(token)
        encontrado = None
        for registro in self.listar():
            if hmac.compare_digest(registro.hash, digest):
                encontrado = registro
        return encontrado


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tokens de leitura do Palácio")
    comandos = parser.add_subparsers(dest="comando", required=True)
    criar = comandos.add_parser("criar")
    criar.add_argument("nome")
    criar.add_argument("--permitir", action="append", default=[], metavar="ARQUIVO")
    comandos.add_parser("listar")
    comandos.add_parser("revogar").add_argument("nome")
    args = parser.parse_args(argv)
    cadastro = Cadastro(config.PASTA_DADOS)
    try:
        if args.comando == "criar":
            raiz = config.carregar_palacio_dir(config.ler_ambiente())
            print(cadastro.criar(args.nome, args.permitir, raiz))
        elif args.comando == "listar":
            for r in cadastro.listar():
                # Mesmo cadastro adulterado não injeta caracteres de controle na tela.
                escopo = json.dumps(r.caminhos, ensure_ascii=True)
                print(f"{r.nome}\t{r.criado_em}\t{escopo}")
        else:
            cadastro.revogar(args.nome)
            print("token revogado")
    except (CadastroInvalido, ValueError) as erro:
        print(f"recusado: {erro}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
