"""Porta HTTP de leitura, com autenticação independente do MCP/OAuth."""

import logging
import math
import time
from collections import OrderedDict, deque
from pathlib import Path

from starlette.requests import Request
from starlette.responses import PlainTextResponse

from . import acervo
from .tokens import MAX_TOKENS, Cadastro, CadastroInvalido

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


class PortaCodex:
    def __init__(self, raiz: Path, cadastro: Cadastro, limites: Limites | None = None):
        self.raiz, self.cadastro = raiz, cadastro
        self.limites = limites or Limites()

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

        if request.url.path == "/codex/indice":
            caminhos = []
            for caminho in registro.caminhos:
                try:
                    acervo.ler_codex(self.raiz, caminho)
                except (acervo.AcessoNegado, OverflowError):
                    continue
                caminhos.append(caminho)
            texto = "# Arquivos autorizados\n" + "".join(f"- {c}\n" for c in sorted(caminhos))
            return resposta(texto)

        if set(request.query_params) != {"caminho"} or len(request.query_params.getlist("caminho")) != 1:
            return resposta("parâmetro inválido", 400)
        caminho = request.query_params["caminho"]
        try:
            acervo.partes_codex(caminho)
            if caminho not in registro.caminhos:
                raise acervo.AcessoNegado("fora do escopo")
        except acervo.AcessoNegado:
            return resposta("acesso negado", 403)
        try:
            texto = acervo.ler_codex(self.raiz, caminho)
        except OverflowError:
            return resposta("arquivo acima do limite", 413)
        except acervo.AcessoNegado:
            # Mesmo resultado para arquivo autorizado ausente, inválido ou com link.
            return resposta("arquivo indisponível", 404)
        return resposta(texto)


def registrar(mcp, raiz: Path, cadastro: Cadastro, limites: Limites | None = None) -> None:
    porta = PortaCodex(raiz, cadastro, limites)
    for rota in sorted(ROTAS_CODEX):
        # Lista vazia no Starlette recebe qualquer método. O handler retorna
        # 405 uniforme, incluindo métodos não padronizados, sem abrir arquivos.
        mcp.custom_route(rota, methods=[], include_in_schema=False)(porta.responder)
