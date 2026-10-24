"""Login com GitHub (autenticação: quem é) e lista de permitidos (autorização: se pode)."""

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

from .config import Login

# Só ler o perfil. O padrão do FastMCP ("user") também deixaria editar o
# perfil do GitHub com o token guardado.
ESCOPOS = ["read:user"]
NAO_PERMITIDO = "acesso negado: este usuário do GitHub não está na lista de permitidos do palácio"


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


def provedor_github(
    login: Login, pasta_dados: Path, http_client: httpx2.AsyncClient | None = None
) -> GitHubProvider:
    """http_client só é passado nos testes, para trocar a API do GitHub por uma falsa."""
    return GitHubProvider(
        client_id=login.client_id,
        client_secret=login.client_secret,
        base_url=login.base_url,
        required_scopes=ESCOPOS,
        allowed_client_redirect_uris=list(login.redirects),
        client_storage=armazenamento(pasta_dados / "oauth", login.client_secret),
        http_client=http_client,
    )


def so_o_usuario(usuario: str) -> AuthCheck:
    """Checagem do AuthMiddleware: o login do GitHub tem que ser o usuário configurado."""
    permitido = usuario.casefold()  # nome do GitHub não diferencia maiúscula

    def usuario_permitido(ctx: AuthContext) -> bool:
        login = ctx.token.claims.get("login") if ctx.token else None
        if not isinstance(login, str) or login.casefold() != permitido:
            raise AuthorizationError(NAO_PERMITIDO)
        return True

    return usuario_permitido
