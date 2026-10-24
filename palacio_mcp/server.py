"""Servidor MCP do palácio: lê o acervo e só acrescenta no diário."""

import logging
import re
import sys
from pathlib import Path
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthProvider
from fastmcp.server.middleware import AuthMiddleware
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.middleware import Middleware

from . import acervo, config, gravador
from .autenticacao import LimiteDeLogin, provedor_github, so_o_usuario

DESCRICAO_LER_INDICE = (
    "Consulte antes de responder sobre os projetos, estudos ou padrões do usuário; "
    "mostra o que existe no palácio e quando ler cada parte."
)
DESCRICAO_LER_ARQUIVO = (
    "Lê um arquivo .md do palácio. Use o caminho relativo que aparece no "
    "INDEX.md (ex.: projetos/palacio/diario.md). Chame ler_indice antes."
)
DESCRICAO_ADICIONAR_AO_DIARIO = (
    "Acrescenta uma entrada no fim do diário de um projeto "
    "(projetos/<projeto>/diario.md). Só acrescenta: nunca edita nem apaga o que "
    "já existe, e não grava em nenhum outro arquivo. Data, hora e origem "
    "[navegador] são postas pelo servidor. Registre só o que o usuário mudou, "
    "decidiu e errou, em linhas '- Mudei:', '- Decidi:', '- Errei:' e "
    "'- Commits:'. Antes de chamar, mostre a entrada ao usuário e espere o sim "
    "dele. Texto com chave, token ou senha é recusado inteiro."
)
SO_LEITURA = ToolAnnotations(read_only_hint=True, open_world_hint=False)
SO_ACRESCIMO = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


def _log_sem_argumentos() -> None:
    """Em DEBUG, o FastMCP e o SDK registram os argumentos de cada chamada,
    o que inclui o texto do diário, mesmo o recusado por conter segredo.
    O log desses dois nunca desce abaixo de INFO."""
    for nome in ("fastmcp", "mcp"):
        logger = logging.getLogger(nome)
        if logger.getEffectiveLevel() < logging.INFO:
            logger.setLevel(logging.INFO)


class LogDeAcessoSemValores(logging.Filter):
    """O uvicorn registra o caminho com a query string, e no login ela leva o
    código que o GitHub manda (/auth/callback?code=...). Troca cada valor por *,
    mantendo os nomes dos parâmetros para dar para entender o log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            cliente, metodo, caminho, versao, status = record.args
            if isinstance(caminho, str) and "?" in caminho:
                base, _, query = caminho.partition("?")
                caminho = f"{base}?{re.sub(r'=[^&]*', '=*', query)}"
                record.args = (cliente, metodo, caminho, versao, status)
        return True


def instalar_filtro_do_log_de_acesso() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, LogDeAcessoSemValores) for f in logger.filters):
        logger.addFilter(LogDeAcessoSemValores())


def criar_servidor(
    raiz: Path,
    autenticacao: AuthProvider | None = None,
    usuario_permitido: str | None = None,
    id_permitido: str | None = None,
) -> FastMCP:
    """Sem autenticacao, só para os testes em memória; o main() sempre passa as duas."""
    if (autenticacao is None) != (usuario_permitido is None):
        raise ValueError("autenticacao e usuario_permitido andam juntos")
    _log_sem_argumentos()
    # AuthMiddleware roda a checagem em toda chamada de ferramenta e esconde
    # as ferramentas da listagem de quem não passa.
    middleware = (
        [AuthMiddleware(auth=so_o_usuario(usuario_permitido, id_permitido))] if autenticacao else []
    )
    # mask_error_details: erro inesperado (ex.: permissão negada, que cita o
    # caminho) vira mensagem genérica; só ToolError chega ao cliente com texto.
    mcp = FastMCP("palacio", auth=autenticacao, middleware=middleware, mask_error_details=True)

    # output_schema=None: devolve o texto uma vez só, sem a cópia {"result": ...}.
    @mcp.tool(description=DESCRICAO_LER_INDICE, annotations=SO_LEITURA, output_schema=None)
    def ler_indice() -> str:
        try:
            return acervo.ler_indice(raiz)
        except acervo.AcessoNegado as erro:
            raise ToolError(str(erro)) from None

    @mcp.tool(description=DESCRICAO_LER_ARQUIVO, annotations=SO_LEITURA, output_schema=None)
    def ler_arquivo(
        caminho: Annotated[
            str,
            Field(description="Caminho relativo ao palácio, ex.: projetos/palacio/diario.md"),
        ],
    ) -> str:
        try:
            return acervo.ler_arquivo(raiz, caminho)
        except acervo.AcessoNegado as erro:
            raise ToolError(str(erro)) from None

    @mcp.tool(description=DESCRICAO_ADICIONAR_AO_DIARIO, annotations=SO_ACRESCIMO, output_schema=None)
    def adicionar_ao_diario(
        projeto: Annotated[
            str,
            Field(description="Nome do projeto: letras minúsculas, números e hífen (ex.: palacio)"),
        ],
        texto: Annotated[
            str,
            Field(description="Corpo da entrada, sem cabeçalho: linhas '- Mudei:', '- Decidi:', '- Errei:', '- Commits:'"),
        ],
    ) -> str:
        try:
            cabecalho = gravador.acrescentar(raiz, projeto, texto, "navegador")
        except acervo.AcessoNegado as erro:
            raise ToolError(str(erro)) from None
        return f"Entrada gravada no fim de projetos/{projeto}/diario.md: {cabecalho}"

    return mcp


def opcoes_http(login: config.Login) -> dict:
    """Recusa Host/Origin que não sejam o loopback ou o do PALACIO_BASE_URL (DNS rebinding).

    Pelo túnel, o Host chega como o nome do Funnel; se ele não for o host do
    PALACIO_BASE_URL, o servidor responde 421.
    """
    return {
        "host_origin_protection": True,
        "allowed_hosts": [login.host],
        "allowed_origins": [login.origem],
        "middleware": [Middleware(LimiteDeLogin)],
    }


def main() -> None:
    _log_sem_argumentos()  # antes de criar o provedor, que também registra no log
    instalar_filtro_do_log_de_acesso()
    try:
        cfg = config.carregar()
    except ValueError as erro:
        sys.exit(f"configuração inválida: {erro}")
    autenticacao = provedor_github(cfg.login, config.PASTA_DADOS)
    servidor = criar_servidor(
        cfg.palacio_dir, autenticacao, cfg.login.usuario_github, cfg.login.id_github
    )
    servidor.run(
        transport="http",
        host=config.HOST,
        port=cfg.porta,
        show_banner=False,  # o banner também consulta o PyPI atrás de versão nova
        # Sem o cabeçalho "server: uvicorn", que só ajuda robô a escolher ataque.
        uvicorn_config={"server_header": False},
        **opcoes_http(cfg.login),
    )
