"""Configuração do servidor: .env do projeto, com as variáveis de ambiente por cima."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

# Fixo de propósito, sem variável: o servidor nunca escuta fora do loopback.
HOST = "127.0.0.1"
PORTA_PADRAO = 8765
PALACIO_DIR_PADRAO = "~/palacio"
CALLBACK_CLAUDE = "https://claude.ai/api/mcp/auth_callback"

PROJETO = Path(__file__).resolve().parent.parent
ARQUIVO_ENV = PROJETO / ".env"
# Registros de cliente e tokens do OAuth, cifrados. Fica no projeto (e no
# .gitignore) em vez de ~/.local/share, onde o FastMCP guardaria sozinho.
PASTA_DADOS = PROJETO / ".dados"

# Regra de nome do GitHub: letras, números e hífen simples, até 39 caracteres.
USUARIO_GITHUB = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")
ID_GITHUB = re.compile(r"[1-9][0-9]{0,19}")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
VARIAVEIS_DE_LOGIN = (
    "PALACIO_BASE_URL",
    "PALACIO_GITHUB_USER",
    "PALACIO_GITHUB_CLIENT_ID",
    "PALACIO_GITHUB_CLIENT_SECRET",
)


@dataclass(frozen=True)
class Login:
    base_url: str
    usuario_github: str
    client_id: str
    client_secret: str = field(repr=False)  # nunca aparece num print ou traceback
    redirects: tuple[str, ...] = (CALLBACK_CLAUDE,)
    # O nome do GitHub pode ser reaproveitado por outra pessoa depois de uma
    # renomeação; o ID numérico nunca muda. Opcional: sem ele, vale só o nome.
    id_github: str | None = None

    @property
    def host(self) -> str:
        """Nome que o túnel manda no cabeçalho Host (ex.: pop-os.<tailnet>.ts.net)."""
        return urlsplit(self.base_url).hostname

    @property
    def origem(self) -> str:
        partes = urlsplit(self.base_url)
        return f"{partes.scheme}://{partes.netloc}"


@dataclass(frozen=True)
class Config:
    palacio_dir: Path
    porta: int
    login: Login


def ler_ambiente() -> dict[str, str]:
    arquivo = {nome: valor for nome, valor in dotenv_values(ARQUIVO_ENV).items() if valor is not None}
    return {**arquivo, **os.environ}


def carregar_login(env: Mapping[str, str]) -> Login:
    faltando = [nome for nome in VARIAVEIS_DE_LOGIN if not env.get(nome)]
    if faltando:
        raise ValueError("faltam no .env: " + ", ".join(faltando))

    base_url = env["PALACIO_BASE_URL"].rstrip("/")
    partes = urlsplit(base_url)
    if not partes.hostname or partes.path or partes.query or partes.fragment or partes.username:
        raise ValueError(
            "PALACIO_BASE_URL precisa ser só esquema e host, como https://pop-os.<tailnet>.ts.net"
        )
    if partes.scheme != "https" and not (partes.scheme == "http" and partes.hostname in LOOPBACK):
        raise ValueError("PALACIO_BASE_URL precisa ser https (http só vale em 127.0.0.1 ou localhost)")

    if not USUARIO_GITHUB.fullmatch(env["PALACIO_GITHUB_USER"]):
        raise ValueError("PALACIO_GITHUB_USER não é um nome de usuário do GitHub válido")

    id_github = env.get("PALACIO_GITHUB_USER_ID") or None
    if id_github is not None and not ID_GITHUB.fullmatch(id_github):
        raise ValueError("PALACIO_GITHUB_USER_ID precisa ser o número do usuário no GitHub")

    redirects = tuple(
        uri.strip() for uri in env.get("PALACIO_REDIRECTS", CALLBACK_CLAUDE).split(",") if uri.strip()
    )
    return Login(
        base_url=base_url,
        usuario_github=env["PALACIO_GITHUB_USER"],
        client_id=env["PALACIO_GITHUB_CLIENT_ID"],
        client_secret=env["PALACIO_GITHUB_CLIENT_SECRET"],
        redirects=redirects,
        id_github=id_github,
    )


def carregar_palacio_dir(env: Mapping[str, str]) -> Path:
    """Só o acervo: é tudo de que o gravador do terminal precisa (sem login)."""
    palacio_dir = Path(env.get("PALACIO_DIR") or PALACIO_DIR_PADRAO).expanduser()
    if not palacio_dir.is_absolute():
        raise ValueError("PALACIO_DIR precisa ser um caminho absoluto (ou começar com ~)")
    return palacio_dir


def carregar(env: Mapping[str, str] | None = None) -> Config:
    """Configuração completa do servidor; falta de login é erro, nunca servidor aberto."""
    env = ler_ambiente() if env is None else env
    palacio_dir = carregar_palacio_dir(env)

    try:
        porta = int(env.get("PALACIO_PORT") or PORTA_PADRAO)
    except ValueError:
        raise ValueError("PALACIO_PORT precisa ser um número") from None
    if not 1024 <= porta <= 65535:
        raise ValueError("PALACIO_PORT precisa estar entre 1024 e 65535")

    return Config(palacio_dir=palacio_dir, porta=porta, login=carregar_login(env))
