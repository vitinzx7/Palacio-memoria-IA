"""Porta HTTP de leitura, com autenticação independente do MCP/OAuth."""

import asyncio
import logging
import math
import time
from collections import OrderedDict, deque
from pathlib import Path

from starlette.requests import Request
from starlette.responses import PlainTextResponse

from . import acervo
from .contador import Contador, FalhaNoContador
from .tokens import MAX_TOKENS, Cadastro, CadastroInvalido, Registro

ROTAS_CODEX = frozenset({"/codex/indice", "/codex/arquivo"})
logger = logging.getLogger("palacio_mcp.codex")


class Limites:
    """Janela móvel em memória, por processo; cardinalidade e filas limitadas."""

    def __init__(self, validos=240, invalidos=120, janela=3600.0, relogio=time.monotonic):
        self.validos, self.invalidos = validos, invalidos
        self.janela, self.relogio = janela, relogio
        self.anonimos: deque[float] = deque()
        self.tokens: OrderedDict[str, deque[float]] = OrderedDict()

    def espera(self, nome: str | None) -> int:
        agora = self.relogio()
        if nome is None:
            pedidos, maximo = self.anonimos, self.invalidos
        else:
            if nome not in self.tokens:
                if len(self.tokens) >= MAX_TOKENS:
                    self.tokens.popitem(last=False)
                self.tokens[nome] = deque()
            pedidos, maximo = self.tokens[nome], self.validos
            self.tokens.move_to_end(nome)
        while pedidos and agora - pedidos[0] >= self.janela:
            pedidos.popleft()
        if len(pedidos) >= maximo:
            return max(1, math.ceil(self.janela - (agora - pedidos[0])))
        pedidos.append(agora)
        return 0


class Recusa(acervo.AcessoNegado):
    """A mensagem é o motivo e só vai para o contador. O Codex recebe a resposta curta."""

    def __init__(self, motivo: str, resposta: str, status: int):
        super().__init__(motivo)
        self.resposta, self.status = resposta, status


class PortaCodex:
    def __init__(self, raiz: Path, cadastro: Cadastro, limites: Limites | None = None):
        self.raiz, self.cadastro = raiz, cadastro
        self.limites = limites or Limites()
        self.contador = Contador()

    def _indice(self, registro: Registro) -> str:
        caminhos = []
        for caminho in registro.caminhos:
            try:
                acervo.ler_codex(self.raiz, caminho)
            except (acervo.AcessoNegado, OverflowError):
                continue
            caminhos.append(caminho)
        return "# Arquivos autorizados\n" + "".join(f"- {c}\n" for c in sorted(caminhos))

    def _arquivo(self, registro: Registro, caminho: str) -> str:
        try:
            acervo.partes_codex(caminho)
            if caminho not in registro.caminhos:
                raise acervo.AcessoNegado("fora do escopo")
        except acervo.AcessoNegado as erro:
            raise Recusa(str(erro), "acesso negado", 403) from None
        try:
            return acervo.ler_codex(self.raiz, caminho)
        except OverflowError as erro:
            raise Recusa(str(erro), "arquivo acima do limite", 413) from None
        except acervo.AcessoNegado as erro:
            # Mesmo resultado para arquivo autorizado ausente, inválido ou com link.
            raise Recusa(str(erro), "arquivo indisponível", 404) from None

    def _ler(self, request: Request, registro: Registro) -> str:
        """O texto só sai daqui depois que a linha do contador foi gravada."""
        rota, parametros = request.url.path, request.query_params
        pedidos = parametros.getlist("caminho") if set(parametros) == {"caminho"} else []
        um_arquivo = rota == "/codex/arquivo" and len(pedidos) == 1
        # Índice e pedido malformado não têm arquivo, então o contador anota a rota.
        with self.contador.operacao("codex-web", "ler", pedidos[0] if um_arquivo else rota) as op:
            if rota == "/codex/indice":
                texto = self._indice(registro)
            elif um_arquivo:
                texto = self._arquivo(registro, pedidos[0])
            else:
                raise Recusa("parâmetro inválido", "parâmetro inválido", 400)
            op.aceitar("" if request.method == "HEAD" else texto)  # HEAD não entrega o texto
        return texto

    async def responder(self, request: Request):
        nome = None

        def resposta(texto: str, status=200, headers=None):
            r = PlainTextResponse(texto, status_code=status, headers={
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **(headers or {}),
            })
            if request.method == "HEAD":
                r.body = b""
            # Não passar caminho, query, cabeçalhos ou dados de registro ao logger.
            logger.info("codex token=%s rota=%s status=%s", nome or "nao-autenticado", request.url.path, status)
            return r

        if request.method not in ("GET", "HEAD"):
            return resposta("método não permitido", 405, {"Allow": "GET, HEAD"})
        cabecalhos = request.headers.getlist("authorization")
        token = ""
        if len(cabecalhos) == 1 and len(cabecalhos[0]) <= 256:
            esquema, separador, valor = cabecalhos[0].partition(" ")
            if separador and esquema.lower() == "bearer":
                token = valor
        try:
            registro = self.cadastro.autenticar(token)
        except CadastroInvalido:
            return resposta("acesso de leitura indisponível", 503)
        if registro is not None:
            nome = registro.nome
        espera = self.limites.espera(nome)
        if espera:
            return resposta("limite de consultas atingido", 429, {"Retry-After": str(espera)})
        if registro is None:
            return resposta("autenticação necessária", 401, {"WWW-Authenticate": 'Bearer realm="palacio-codex"'})

        # Só daqui em diante há linha no contador. Contar pedido sem token, ou além do
        # limite, deixaria um estranho ou um token vazado encher o disco e travar o palácio.
        try:
            # Em outra thread, para o disco não parar os outros pedidos.
            return resposta(await asyncio.to_thread(self._ler, request, registro))
        except Recusa as recusa:
            return resposta(recusa.resposta, recusa.status)
        except FalhaNoContador as falha:
            return resposta(str(falha), 503)


def registrar(mcp, raiz: Path, cadastro: Cadastro, limites: Limites | None = None) -> None:
    porta = PortaCodex(raiz, cadastro, limites)
    for rota in sorted(ROTAS_CODEX):
        # Lista vazia no Starlette recebe qualquer método. O handler retorna
        # 405 uniforme, incluindo métodos não padronizados, sem abrir arquivos.
        mcp.custom_route(rota, methods=[], include_in_schema=False)(porta.responder)
