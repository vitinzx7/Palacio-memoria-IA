"""Login com GitHub (autenticação: quem é) e lista de permitidos (autorização: se pode)."""

import time
from collections import deque
from pathlib import Path

import httpx2
from cryptography.fernet import Fernet
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.auth import AuthCheck, AuthContext
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.providers.github import GitHubProvider
from key_value.aio.stores.filetree import (
    FileTreeStore,
    FileTreeV1CollectionSanitizationStrategy,
    FileTreeV1KeySanitizationStrategy,
)
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from starlette.responses import PlainTextResponse
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import Login
from .porta_codex import ROTAS_CODEX

# Só ler o perfil. O padrão do FastMCP ("user") também deixaria editar o
# perfil do GitHub com o token guardado.
ESCOPOS = ["read:user"]
NAO_PERMITIDO = "acesso negado: este usuário do GitHub não está na lista de permitidos do palácio"
# Rotas do login que respondem sem token e gravam em .dados. Um login completo
# usa 5 requisições; 60 por hora dá folga para uns 12 logins.
ROTAS_DE_LOGIN = frozenset({"/register", "/authorize", "/consent", "/auth/callback", "/token"})
LOGINS_POR_HORA = 60
CACHE_DO_GITHUB = 300  # segundos que a verificação do token no GitHub fica guardada


class LimiteDeLogin:
    """Middleware ASGI: limita as rotas de login, somadas, a LOGINS_POR_HORA.

    Sem limite, um robô enche o disco: o registro de cliente (DCR, que o
    FastMCP deixa sempre ligado) nunca vence, e o que vence só sai do disco
    quando alguém relê a chave. O /mcp fica de fora: quem já entrou não é
    afetado. O limite é global, e não por IP, porque o que ele protege é o
    disco; o custo é que um robô insistente pode adiar um login novo seu.
    """

    def __init__(
        self, app: ASGIApp, maximo: int | None = None, janela: float = 3600.0, relogio=time.monotonic
    ):
        self.app = app
        self.maximo = LOGINS_POR_HORA if maximo is None else maximo
        self.janela = janela
        self.relogio = relogio
        self.pedidos: deque[float] = deque()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] in ROTAS_DE_LOGIN:
            agora = self.relogio()
            while self.pedidos and agora - self.pedidos[0] >= self.janela:
                self.pedidos.popleft()
            if len(self.pedidos) >= self.maximo:
                espera = int(self.janela - (agora - self.pedidos[0])) + 1
                resposta = PlainTextResponse(
                    "muitas tentativas de login; tente mais tarde",
                    status_code=429,
                    headers={"Retry-After": str(espera)},
                )
                await resposta(scope, receive, send)
                return
            self.pedidos.append(agora)
        await self.app(scope, receive, send)


def armazenamento(pasta: Path, segredo: str) -> FernetEncryptionWrapper:
    """O mesmo cofre de arquivos cifrados que o FastMCP cria sozinho, mas na pasta indicada."""
    pasta.mkdir(mode=0o700, parents=True, exist_ok=True)
    arquivos = FileTreeStore(
        data_directory=pasta,
        key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(pasta),
        collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(pasta),
    )
    chave = derive_jwt_key(high_entropy_material=segredo, salt="palacio-armazenamento")
    return FernetEncryptionWrapper(
        key_value=arquivos, fernet=Fernet(key=chave), raise_on_decryption_error=False
    )


class OAuthForaDaPortaCodex:
    """Evita entregar Bearers da porta de leitura ao verificador do GitHub.

    O HostOriginGuard do FastMCP continua externo a esses middlewares. Somente
    as duas rotas exatas têm sua própria autenticação; /mcp nunca é pulado.
    """

    def __init__(self, app, tipo, argumentos, opcoes):
        self.app = app
        self.oauth = tipo(app, *argumentos, **opcoes)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] in ROTAS_CODEX:
            await self.app(scope, receive, send)
        else:
            await self.oauth(scope, receive, send)


class GitHubComPortaDeLeitura(GitHubProvider):
    def get_middleware(self) -> list:
        return [
            Middleware(OAuthForaDaPortaCodex, tipo=m.cls, argumentos=m.args, opcoes=m.kwargs)
            for m in super().get_middleware()
        ]


def provedor_github(
    login: Login, pasta_dados: Path, http_client: httpx2.AsyncClient | None = None
) -> GitHubProvider:
    """Nos testes, http_client troca a API do GitHub por uma falsa. No servidor,
    um cliente só é reaproveitado em todas as verificações (conexão já aberta)."""
    # 700 também na pasta de dados, e não só na oauth/ de dentro: o mkdir com
    # parents=True criaria esta com a permissão padrão (775).
    pasta_dados.mkdir(mode=0o700, parents=True, exist_ok=True)
    return GitHubComPortaDeLeitura(
        client_id=login.client_id,
        client_secret=login.client_secret,
        base_url=login.base_url,
        required_scopes=ESCOPOS,
        allowed_client_redirect_uris=list(login.redirects),
        client_storage=armazenamento(pasta_dados / "oauth", login.client_secret),
        # Cada requisição ao /mcp conferia o token no GitHub: duas chamadas
        # seguidas, uns 0,25 s cada. O cache guarda o resultado; o custo é que
        # um token revogado no GitHub leva até esse tempo para parar de valer.
        cache_ttl_seconds=CACHE_DO_GITHUB,
        http_client=http_client or httpx2.AsyncClient(timeout=10),
    )


def so_o_usuario(usuario: str, id_github: str | None = None) -> AuthCheck:
    """Checagem do AuthMiddleware: o login do GitHub tem que ser o usuário
    configurado e, se houver, o ID numérico (claim "sub") também."""
    permitido = usuario.casefold()  # nome do GitHub não diferencia maiúscula

    def usuario_permitido(ctx: AuthContext) -> bool:
        claims = ctx.token.claims if ctx.token else {}
        login = claims.get("login")
        if not isinstance(login, str) or login.casefold() != permitido:
            raise AuthorizationError(NAO_PERMITIDO)
        if id_github is not None and str(claims.get("sub")) != id_github:
            raise AuthorizationError(NAO_PERMITIDO)
        return True

    return usuario_permitido
