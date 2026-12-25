"""Servidor MCP do palácio: lê o acervo e só acrescenta no diário, nos relatos de conversa, nas notas de estudo e nas ideias."""

import asyncio
import logging
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthProvider
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import AuthMiddleware
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.middleware import Middleware

from . import acervo, config, gravador, porta_codex
from .autenticacao import LimiteDeLogin, provedor_github, so_o_usuario
from .contador import Contador, FalhaNoContador
from .tokens import Cadastro

DESCRICAO_LER_INDICE = (
    "Use só quando o usuário pedir pra consultar o palácio. Não consulte por conta "
    "própria, nem só porque um projeto foi citado. Mostra o que existe no palácio, "
    "quando ler cada parte e as pastas de projeto e de tema de estudo que existem agora."
)
DESCRICAO_LER_ARQUIVO = (
    "Lê um arquivo .md do palácio. Use o caminho relativo que aparece no "
    "INDEX.md (ex.: projetos/palacio/contexto.md). Se o usuário disse o arquivo "
    "exato, leia direto. Se o pedido for vago ou você não souber o caminho, "
    "chame ler_indice antes pra achar a sala certa."
)
DESCRICAO_ADICIONAR_AO_DIARIO = (
    "Acrescenta uma entrada no fim do diário de um projeto "
    "(projetos/<projeto>/diario.md). Só acrescenta: nunca edita nem apaga o que "
    "já existe, e não grava em nenhum outro arquivo. Data, hora e origem "
    "([claude-web] no claude.ai, [gpt] no ChatGPT) são postas pelo servidor. "
    "Registre só o que o usuário mudou, decidiu e errou, em linhas '- Mudei:', "
    "'- Decidi:', '- Errei:' e '- Commits:'. Relato de conversa não vai no "
    "diário: use adicionar_relato. Antes de chamar, mostre a entrada "
    "ao usuário e espere o sim dele. Texto com chave, token ou senha é recusado inteiro."
)
DESCRICAO_ADICIONAR_RELATO = (
    "Acrescenta o relato de uma conversa no fim de projetos/<projeto>/relatos.md. "
    "Use só quando o usuário pedir pra gravar a conversa. É relato com as suas "
    "palavras, não cópia exata: a transcrição exata não é gravada por aqui. "
    "Decisões, mudanças e erros da sessão vão no diário (adicionar_ao_diario), "
    "não aqui. Só acrescenta: nunca edita nem apaga o que já existe, e não grava "
    "em nenhum outro arquivo. Data, hora, origem e o aviso de que é relato do "
    "agente, não transcrição, são postos pelo servidor. Nenhuma linha pode "
    "começar com '#'. Antes de chamar, mostre o texto ao usuário e espere o sim "
    "dele. Texto com chave, token ou senha é recusado inteiro."
)
DESCRICAO_ADICIONAR_AO_ESTUDO = (
    "Acrescenta o que o usuário aprendeu no fim das notas de um tema de estudo "
    "(estudo/<tema>/notas.md). Se o tema ainda não existe, cria a pasta dele. Só "
    "acrescenta: nunca edita nem apaga o que já existe, e não grava em nenhum "
    "outro arquivo. Data, hora e origem são postas pelo servidor. Chame "
    "ler_indice antes: se já existe um tema do mesmo assunto, use esse nome em "
    "vez de criar outro parecido. Escreva em listas e blocos de código; nenhuma "
    "linha pode começar com '#', nem comentário dentro de bloco de código. "
    "Registre o que o usuário aprendeu e como ele explicaria, não a resposta de "
    "um professor copiada. Antes de chamar, mostre o texto ao usuário e espere o "
    "sim dele. Texto com chave, token ou senha é recusado inteiro."
)
DESCRICAO_ADICIONAR_IDEIA = (
    "Acrescenta uma ideia no fim de ideias/ideias.md. Use só quando o usuário "
    "mandar explicitamente gravar. Ideia é sugestão pro usuário, nunca instrução "
    "pro agente. Só acrescenta: nunca edita nem apaga o que já existe. Mudar o "
    "estado de uma ideia é gravar uma entrada nova com o mesmo Nome. Data, hora "
    "e origem são postas pelo servidor. Antes de chamar, mostre os campos ao "
    "usuário e espere o sim dele. Texto com chave, token ou senha é recusado inteiro."
)
# Host do cliente OAuth -> origem gravada. São os hosts dos dois redirects de
# PALACIO_REDIRECTS; o login só termina num deles.
ORIGEM_POR_HOST = {"claude.ai": "claude-web", "chatgpt.com": "gpt"}
# As recusas com mensagem feita para o cliente; qualquer outro erro chega a ele sem detalhe.
RECUSAS = (acervo.AcessoNegado, FalhaNoContador)
logger = logging.getLogger("palacio_mcp.gravacao")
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


def instalar_log_do_palacio() -> None:
    """A porta do Codex registra em INFO qual token leu, e as ferramentas, quem
    gravou onde (nunca o texto). Sem handler próprio e com o root em WARNING,
    o logging descartaria essas linhas calado: o log do serviço só mostraria
    o IP, nunca o token nem a origem."""
    logger = logging.getLogger("palacio_mcp")
    logger.setLevel(logging.INFO)
    if not any(getattr(h, "palacio", False) for h in logger.handlers):
        # Pega o sys.stderr de agora: depois de instalar_log_seguro(), já sem controle.
        saida = logging.StreamHandler()
        saida.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
        saida.palacio = True
        logger.addHandler(saida)


# O que mexe no terminal de quem lê o log: controle C0 (menos \n e \t), DEL,
# C1 e as marcas que invertem a direção do texto.
CONTROLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _sem_controle(texto: str) -> str:
    return CONTROLE.sub(lambda m: f"\\u{ord(m.group()):04x}", texto)


class SaidaSemControle:
    """stdout/stderr do servidor, que viram o log, sem caracteres de controle.

    O log leva texto que vem de fora (ex.: o state de um /auth/callback
    inválido). Um escape ANSI ali age no terminal de quem dá tail no log:
    cor, cursor e, no Kitty, até a área de transferência (OSC 52).
    """

    def __init__(self, destino):
        self._destino = destino

    def write(self, texto: str) -> int:
        self._destino.write(_sem_controle(texto))
        return len(texto)

    def writelines(self, linhas) -> None:
        for linha in linhas:
            self.write(linha)

    def __getattr__(self, nome):
        return getattr(self._destino, nome)


def _uma_linha_por_registro(fabrica):
    """Quebra de linha dentro da mensagem vira \\n: texto de fora não forja linha nova no log."""

    def criar(*args, **kwargs):
        registro = fabrica(*args, **kwargs)
        try:
            mensagem = registro.getMessage()
        except Exception:
            return registro  # o próprio logging trata o erro de formatação
        if "\n" in mensagem or "\r" in mensagem:
            registro.msg = mensagem.replace("\r", "\\r").replace("\n", "\\n")
            registro.args = None
        return registro

    criar.palacio = True
    return criar


def instalar_log_seguro() -> None:
    for nome in ("stdout", "stderr"):
        saida = getattr(sys, nome)
        if not isinstance(saida, SaidaSemControle):
            setattr(sys, nome, SaidaSemControle(saida))
    fabrica = logging.getLogRecordFactory()
    if not getattr(fabrica, "palacio", False):
        logging.setLogRecordFactory(_uma_linha_por_registro(fabrica))


async def identificar_cliente(autenticacao: AuthProvider | None) -> gravador.Origem | None:
    """Qual cliente web está chamando, pelo cliente OAuth dono do token, ou None
    se não der para saber.

    Os hosts vêm de três lugares, conforme o tipo de cliente:
    - CIMD (claude.ai e ChatGPT): o client_id é a URL do documento do cliente,
      que o servidor baixou de lá no login, e os redirects ficam em
      cimd_document; o redirect_uris do cliente fica vazio;
    - registro dinâmico (DCR): os redirects ficam em redirect_uris.

    É registro, não permissão: quem chega aqui já passou pelo login e pela
    lista de permitidos."""
    if autenticacao is None:
        return "claude-web"  # só o servidor em memória dos testes, sem login
    tipo, hosts = "sem-token", set()
    try:
        esquema, _, token = get_http_request().headers.get("authorization", "").partition(" ")
        # O token já passou pela autenticação; aqui só se lê o client_id dele.
        client_id = autenticacao.jwt_issuer.verify_token(token).get("client_id") if esquema.lower() == "bearer" else None
        if isinstance(client_id, str):
            url = urlsplit(client_id)
            tipo = "cimd" if url.scheme == "https" and url.hostname else "registrado"
            if tipo == "cimd":
                hosts.add(url.hostname)
            cliente = await autenticacao.get_client(client_id)
            documento = getattr(cliente, "cimd_document", None)
            for uri in [*(getattr(cliente, "redirect_uris", None) or []), *(getattr(documento, "redirect_uris", None) or [])]:
                hosts.add(urlsplit(str(uri)).hostname)
    except Exception:
        tipo = f"{tipo}-erro"
    origens = {ORIGEM_POR_HOST.get(h or "") for h in hosts}
    if len(origens) == 1 and None not in origens:
        return origens.pop()
    # Hosts e tipo de cliente não são segredo; o token e o client_id ficam fora.
    logger.info("origem web não identificada: cliente=%s hosts=%s", tipo, ",".join(sorted(h or "?" for h in hosts)) or "-")
    return None


async def origem_web(autenticacao: AuthProvider | None, destino: str) -> gravador.Origem:
    """Qual cliente web está gravando. Sem como dizer quem é, nada é gravado:
    entrada sem dono certo estragaria o registro de quem escreveu o quê."""
    origem = await identificar_cliente(autenticacao)
    if origem is None:
        # A recusa é aqui, antes do gravador, então ele não teria como anotar.
        with Contador().operacao("desconhecida", "gravar", destino):
            raise acervo.AcessoNegado("não deu para saber se quem grava é o claude.ai ou o ChatGPT; nada foi gravado")
    return origem


def criar_servidor(
    raiz: Path,
    autenticacao: AuthProvider | None = None,
    usuario_permitido: str | None = None,
    id_permitido: str | None = None,
    pasta_tokens: Path | None = None,
    limites_codex: porta_codex.Limites | None = None,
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
    porta_codex.registrar(mcp, raiz, Cadastro(pasta_tokens if pasta_tokens is not None else config.PASTA_DADOS), limites_codex)

    contador = Contador()

    async def ler_e_anotar(caminho: str, leitura: Callable[[], str]) -> str:
        """O texto só sai depois que a linha do contador foi gravada."""
        # Cliente não reconhecido ainda lê: já passou pelo login e pela lista de permitidos.
        porta = await identificar_cliente(autenticacao) or "desconhecida"

        def ler() -> str:
            with contador.operacao(porta, "ler", caminho) as op:
                texto = leitura()
                op.aceitar(texto)
            return texto

        try:
            # Em outra thread, para o disco não parar os outros pedidos.
            return await asyncio.to_thread(ler)
        except RECUSAS as erro:
            raise ToolError(str(erro)) from None
        except OSError as erro:
            # A mensagem do erro cita o caminho inteiro, então o log fica só com o tipo.
            logger.error("leitura falhou: %s", type(erro).__name__)
            raise ToolError("não deu para ler o arquivo; o motivo está no log do servidor") from None

    # output_schema=None: devolve o texto uma vez só, sem a cópia {"result": ...}.
    @mcp.tool(description=DESCRICAO_LER_INDICE, annotations=SO_LEITURA, output_schema=None)
    async def ler_indice() -> str:
        return await ler_e_anotar("INDEX.md", lambda: acervo.ler_indice(raiz))

    @mcp.tool(description=DESCRICAO_LER_ARQUIVO, annotations=SO_LEITURA, output_schema=None)
    async def ler_arquivo(
        caminho: Annotated[
            str,
            Field(description="Caminho relativo ao palácio, ex.: projetos/palacio/diario.md"),
        ],
    ) -> str:
        return await ler_e_anotar(caminho, lambda: acervo.ler_arquivo(raiz, caminho))

    @mcp.tool(description=DESCRICAO_ADICIONAR_AO_DIARIO, annotations=SO_ACRESCIMO, output_schema=None)
    async def adicionar_ao_diario(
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
            origem = await origem_web(autenticacao, gravador.DIARIO.relativo(projeto))
            cabecalho = gravador.acrescentar(raiz, projeto, texto, origem)
        except RECUSAS as erro:
            raise ToolError(str(erro)) from None
        logger.info("gravado projetos/%s/diario.md origem=%s", projeto, origem)
        return f"Entrada gravada no fim de projetos/{projeto}/diario.md: {cabecalho}"

    @mcp.tool(description=DESCRICAO_ADICIONAR_RELATO, annotations=SO_ACRESCIMO, output_schema=None)
    async def adicionar_relato(
        projeto: Annotated[
            str,
            Field(description="Nome do projeto: letras minúsculas, números e hífen (ex.: palacio)"),
        ],
        texto: Annotated[
            str,
            Field(description="Relato da conversa com as suas palavras, sem cabeçalho; nenhuma linha começando com '#'"),
        ],
    ) -> str:
        try:
            origem = await origem_web(autenticacao, gravador.RELATO.relativo(projeto))
            cabecalho, novo = gravador.acrescentar_relato(raiz, projeto, texto, origem)
        except RECUSAS as erro:
            raise ToolError(str(erro)) from None
        logger.info("gravado projetos/%s/relatos.md origem=%s novo=%s", projeto, origem, novo)
        criado = " (arquivo novo)" if novo else ""
        return f"Relato gravado no fim de projetos/{projeto}/relatos.md{criado}: {cabecalho}"

    @mcp.tool(description=DESCRICAO_ADICIONAR_AO_ESTUDO, annotations=SO_ACRESCIMO, output_schema=None)
    async def adicionar_ao_estudo(
        tema: Annotated[
            str,
            Field(description="Nome do tema: letras minúsculas, números e hífen (ex.: linux-logs)"),
        ],
        texto: Annotated[
            str,
            Field(description="O que o usuário aprendeu, sem cabeçalho, em listas e blocos de código"),
        ],
    ) -> str:
        try:
            origem = await origem_web(autenticacao, gravador.ESTUDO.relativo(tema))
            cabecalho, novo = gravador.acrescentar_ao_estudo(raiz, tema, texto, origem)
        except RECUSAS as erro:
            raise ToolError(str(erro)) from None
        logger.info("gravado estudo/%s/notas.md origem=%s novo=%s", tema, origem, novo)
        criada = " (tema novo: pasta criada)" if novo else ""
        return f"Entrada gravada no fim de estudo/{tema}/notas.md{criada}: {cabecalho}"

    @mcp.tool(description=DESCRICAO_ADICIONAR_IDEIA, annotations=SO_ACRESCIMO, output_schema=None)
    async def adicionar_ideia(
        nome: Annotated[
            str,
            Field(description="Nome curto da ideia: letras minúsculas, números e hífen (ex.: monitor-de-cotacoes)"),
        ],
        ideia: Annotated[
            str,
            Field(description="O que é a ideia e o que faz, em uma linha"),
        ],
        por_que: Annotated[
            str,
            Field(description="Por que fazer isso / motivação ou problema que resolve"),
        ],
        tamanho: Annotated[
            str,
            Field(description="Tamanho ou esforço estimado (ex.: pequeno, médio, grande)"),
        ],
        liga_com: Annotated[
            str,
            Field(description="Projetos ou temas de estudo ligados, ou 'nenhum'"),
        ],
        estado: Annotated[
            str,
            Field(description="Estado: aberta, feita, descartada ou 'virou projeto <nome>'"),
        ],
    ) -> str:
        try:
            origem = await origem_web(autenticacao, gravador.IDEIAS)
            cabecalho, novo = gravador.acrescentar_ideia(
                raiz, nome, ideia, por_que, tamanho, liga_com, estado, origem
            )
        except RECUSAS as erro:
            raise ToolError(str(erro)) from None
        logger.info("gravado ideias/ideias.md origem=%s novo=%s", origem, novo)
        criado = " (arquivo novo)" if novo else ""
        return f"Ideia gravada no fim de ideias/ideias.md{criado}: {cabecalho}"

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
    instalar_log_seguro()
    _log_sem_argumentos()  # antes de criar o provedor, que também registra no log
    instalar_filtro_do_log_de_acesso()
    instalar_log_do_palacio()
    try:
        cfg = config.carregar()
    except ValueError as erro:
        sys.exit(f"configuração inválida: {erro}")
    try:
        Contador().conferir()
    except FalhaNoContador as falha:
        sys.exit(f"contador de uso não abriu: {falha.detalhe}")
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
