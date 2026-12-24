"""Login de ponta a ponta com um GitHub falso, sem rede.

O fluxo é o de verdade do GitHubProvider: registro do cliente, tela de
consentimento, volta do GitHub, troca do código pelo token do servidor e
chamada das ferramentas com esse token. Só a API do GitHub é falsa.
"""

import base64
import dataclasses
import hashlib
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

import fastmcp
import httpx2
import pytest
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import cimd
from fastmcp.server.auth.oauth_proxy import upstream
from fastmcp.utilities.tests import asgi_server
from starlette.responses import PlainTextResponse

from palacio_mcp import autenticacao
from palacio_mcp.autenticacao import NAO_PERMITIDO, LimiteDeLogin, provedor_github
from palacio_mcp.config import CALLBACK_CLAUDE, Login
from palacio_mcp.server import criar_servidor, opcoes_http

CALLBACK_GPT = "https://chatgpt.com/connector_platform_oauth_redirect"

# Gerado a cada execução: nenhum segredo, nem falso, fica escrito no código.
SEGREDO = "segredo-" + secrets.token_urlsafe(24)
LOGIN = Login(
    base_url="http://127.0.0.1",  # a origem do servidor em memória do asgi_server
    usuario_github="dono-teste",
    client_id="Ov23liTESTE",
    client_secret=SEGREDO,
)
USUARIOS = {
    "gho_dono": {"id": 101, "login": "dono-teste"},
    "gho_outro": {"id": 202, "login": "outro-usuario"},
    # Outra conta que pegou o nome depois de uma renomeação: mesmo login, outro ID.
    "gho_impostor": {"id": 999, "login": "Dono-Teste"},
}
CODIGOS = {"codigo-dono": "gho_dono", "codigo-outro": "gho_outro", "codigo-impostor": "gho_impostor"}
FERRAMENTAS = {"ler_indice", "ler_arquivo", "adicionar_ao_diario", "adicionar_relato", "adicionar_ao_estudo", "adicionar_ideia"}


class GitHubFalso:
    """Responde como github.com e api.github.com, e guarda cada pedido recebido."""

    def __init__(self):
        self.pedidos: list[httpx2.Request] = []

    def __call__(self, pedido: httpx2.Request) -> httpx2.Response:
        self.pedidos.append(pedido)
        if pedido.url.host == "github.com" and pedido.url.path == "/login/oauth/access_token":
            codigo = parse_qs(pedido.content.decode()).get("code", [""])[0]
            if codigo not in CODIGOS:
                return httpx2.Response(200, json={"error": "bad_verification_code"})
            return httpx2.Response(
                200, json={"access_token": CODIGOS[codigo], "token_type": "bearer", "scope": "read:user"}
            )
        if pedido.url.host == "api.github.com":
            token = pedido.headers.get("authorization", "").removeprefix("Bearer ")
            if token not in USUARIOS:
                return httpx2.Response(401, json={"message": "Bad credentials"})
            if pedido.url.path == "/user":
                return httpx2.Response(200, json=USUARIOS[token])
            if pedido.url.path == "/user/repos":
                return httpx2.Response(200, json=[], headers={"x-oauth-scopes": "read:user"})
        return httpx2.Response(404)


@pytest.fixture
async def github(monkeypatch):
    falso = GitHubFalso()
    transporte = httpx2.MockTransport(falso)

    class Httpx2ComGitHubFalso:
        """Troca só o AsyncClient do módulo que fala com o endpoint de token do GitHub."""

        def __getattr__(self, nome):
            return getattr(httpx2, nome)

        def AsyncClient(self, **kwargs):  # noqa: N802 (mesmo nome do httpx2)
            return httpx2.AsyncClient(transport=transporte, **kwargs)

    monkeypatch.setattr(upstream, "httpx2", Httpx2ComGitHubFalso())
    async with httpx2.AsyncClient(transport=transporte) as cliente_da_api:
        falso.cliente_da_api = cliente_da_api  # usado pelo verificador de token do GitHub
        yield falso


@asynccontextmanager
async def servidor(palacio, pasta_dados, github, usuario="dono-teste", login=LOGIN, id_permitido=None):
    provedor = provedor_github(login, pasta_dados, http_client=github.cliente_da_api)
    mcp = criar_servidor(palacio, provedor, usuario, id_permitido)
    async with asgi_server(mcp, **opcoes_http(login)) as rodando:
        yield rodando


def guardando_em(respostas: list[httpx2.Response]) -> dict:
    """event_hooks que guardam cada resposta do servidor na lista."""

    async def guardar(resposta: httpx2.Response) -> None:
        respostas.append(resposta)

    return {"response": [guardar]}


async def entrar(
    rodando,
    codigo_github: str,
    respostas: list[httpx2.Response],
    redirect: str = CALLBACK_CLAUDE,
    client_id: str | None = None,
) -> str:
    """Faz o login como um cliente MCP faria e devolve o token emitido pelo servidor.

    Com client_id (URL de um documento CIMD), pula o registro, como o claude.ai
    e o ChatGPT fazem."""
    async with rodando.http_client(event_hooks=guardando_em(respostas)) as http:
        if client_id is None:
            r = await http.post(
                "/register",
                json={
                    "redirect_uris": [redirect],
                    "client_name": "cliente de teste",
                    "token_endpoint_auth_method": "none",
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                },
            )
            assert r.status_code == 201, r.text
            client_id = r.json()["client_id"]

        verificador = secrets.token_urlsafe(48)
        desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
        r = await http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "code_challenge": desafio,
                "code_challenge_method": "S256",
                "state": "estado-do-cliente",
                "scope": "read:user",
                "resource": rodando.url,
            },
        )
        while r.status_code in (302, 303, 307) and r.headers["location"].startswith(("/", LOGIN.base_url)):
            r = await http.get(r.headers["location"])
        assert r.status_code == 200, r.text  # tela de consentimento
        campos = dict(re.findall(r'name="(txn_id|csrf_token)" value="([^"]+)"', r.text))

        r = await http.post("/consent", data={**campos, "action": "approve"})
        assert r.status_code in (302, 303), r.text
        ida_ao_github = httpx2.URL(r.headers["location"])
        assert ida_ao_github.host == "github.com"
        assert ida_ao_github.params["scope"] == "read:user"

        # O GitHub devolve o navegador para o callback do servidor com um código.
        r = await http.get(
            "/auth/callback", params={"code": codigo_github, "state": ida_ao_github.params["state"]}
        )
        assert r.status_code in (302, 303), r.text
        volta_ao_cliente = httpx2.URL(r.headers["location"])
        assert str(volta_ao_cliente).startswith(redirect)

        r = await http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": volta_ao_cliente.params["code"],
                "redirect_uri": redirect,
                "client_id": client_id,
                "code_verifier": verificador,
                "resource": rodando.url,
            },
        )
        assert r.status_code == 200, r.text
        return r.json()["access_token"]


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "teste", "version": "1"}},
}
CABECALHOS_MCP = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def test_sem_token_e_recusado(palacio, tmp_path, github):
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        async with rodando.http_client(headers=CABECALHOS_MCP) as http:
            sem_token = await http.post("/mcp", json=INITIALIZE)
            token_inventado = await http.post("/mcp", json=INITIALIZE, headers={"Authorization": "Bearer inventado"})
    for resposta in (sem_token, token_inventado):
        assert resposta.status_code == 401
        assert "resource_metadata=" in resposta.headers["www-authenticate"]


async def test_outro_usuario_autenticado_e_recusado_pela_lista_de_permitidos(palacio, tmp_path, github, uso):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        token = await entrar(rodando, "codigo-outro", [])
        async with rodando.client(auth=token) as cliente:
            assert await cliente.list_tools() == []  # nem enxerga as ferramentas
            chamadas = [
                ("ler_indice", {}),
                ("ler_arquivo", {"caminho": "projetos/palacio/diario.md"}),
                ("adicionar_ao_diario", {"projeto": "palacio", "texto": "- Mudei: invadi"}),
                ("adicionar_relato", {"projeto": "palacio", "texto": "- invadi"}),
                ("adicionar_ao_estudo", {"tema": "invasao", "texto": "- invadi"}),
                ("adicionar_ideia", {"nome": "invadi", "ideia": "x", "por_que": "y", "tamanho": "z", "liga_com": "w", "estado": "aberta"}),
            ]
            for nome, argumentos in chamadas:
                with pytest.raises(ToolError) as erro:
                    await cliente.call_tool(nome, argumentos)
                assert NAO_PERMITIDO in str(erro.value)
    assert diario.read_bytes() == antes
    assert not (palacio / "projetos/palacio/relatos.md").exists()
    assert not (palacio / "ideias/ideias.md").exists()
    # Fora do contador: senão, qualquer conta do GitHub encheria o disco e travaria as leituras do dono.
    assert uso() == []


async def test_meu_usuario_usa_as_tres_ferramentas(palacio, tmp_path, github):
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        token = await entrar(rodando, "codigo-dono", [])
        async with rodando.client(auth=token) as cliente:
            assert {f.name for f in await cliente.list_tools()} == FERRAMENTAS
            indice = await cliente.call_tool("ler_indice")
            arquivo = await cliente.call_tool("ler_arquivo", {"caminho": "projetos/palacio/diario.md"})
            gravado = await cliente.call_tool(
                "adicionar_ao_diario", {"projeto": "palacio", "texto": "- Mudei: pelo claude.ai, logado"}
            )
    assert indice.content[0].text.startswith("# Índice de teste\n")
    assert arquivo.content[0].text == "# Diário: palacio\n"
    assert "[claude-web]" in gravado.content[0].text
    assert (palacio / "projetos/palacio/diario.md").read_text(encoding="utf-8").endswith(
        " [claude-web]\n- Mudei: pelo claude.ai, logado\n"
    )


# Cópias dos documentos públicos dos dois clientes (baixados em 2026-10-26).
# O do ChatGPT usa private_key_jwt no /token; aqui vai "none", porque o teste é
# de quem é o cliente, não de como ele assina a troca do código.
DOCUMENTOS_CIMD = {
    "https://claude.ai/oauth/mcp-oauth-client-metadata": {
        "client_id": "https://claude.ai/oauth/mcp-oauth-client-metadata",
        "client_name": "Claude",
        "redirect_uris": [CALLBACK_CLAUDE],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    },
    "https://chatgpt.com/oauth/client.json": {
        "client_id": "https://chatgpt.com/oauth/client.json",
        "client_name": "ChatGPT",
        "redirect_uris": [CALLBACK_GPT],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    },
}


@pytest.fixture
def cimd_falso(monkeypatch):
    """Serve os documentos CIMD acima no lugar da rede."""

    async def buscar(self, url):
        return cimd.CIMDDocument(**DOCUMENTOS_CIMD[url])

    monkeypatch.setattr(cimd.CIMDFetcher, "fetch", buscar)


@pytest.mark.parametrize(
    ("client_id", "redirect", "origem"),
    [
        ("https://claude.ai/oauth/mcp-oauth-client-metadata", CALLBACK_CLAUDE, "claude-web"),
        ("https://chatgpt.com/oauth/client.json", CALLBACK_GPT, "gpt"),
        (None, CALLBACK_CLAUDE, "claude-web"),  # registro dinâmico (DCR)
        (None, CALLBACK_GPT, "gpt"),
    ],
)
async def test_origem_gravada_vem_do_cliente_oauth(palacio, tmp_path, github, cimd_falso, uso, client_id, redirect, origem):
    login = dataclasses.replace(LOGIN, redirects=(CALLBACK_CLAUDE, CALLBACK_GPT))
    async with servidor(palacio, tmp_path / "dados", github, login=login) as rodando:
        token = await entrar(rodando, "codigo-dono", [], redirect=redirect, client_id=client_id)
        async with rodando.client(auth=token) as cliente:
            estudo = await cliente.call_tool("adicionar_ao_estudo", {"tema": "linux-logs", "texto": "- journalctl -u"})
            diario = await cliente.call_tool("adicionar_ao_diario", {"projeto": "palacio", "texto": "- Mudei: x"})
            relato = await cliente.call_tool("adicionar_relato", {"projeto": "palacio", "texto": "- Conversamos"})
            ideia = await cliente.call_tool(
                "adicionar_ideia",
                {"nome": "busca", "ideia": "x", "por_que": "y", "tamanho": "z", "liga_com": "w", "estado": "aberta"},
            )
    assert "(tema novo: pasta criada)" in estudo.content[0].text
    for resultado in (estudo, diario, ideia):
        assert resultado.content[0].text.endswith(f" [{origem}]")
    assert relato.content[0].text.endswith(f" [{origem}] relato do agente, não é transcrição")
    notas = (palacio / "estudo/linux-logs/notas.md").read_text(encoding="utf-8")
    assert notas.startswith("# Estudo: linux-logs\n\n## ") and notas.endswith(f" [{origem}]\n- journalctl -u\n")
    relatos = (palacio / "projetos/palacio/relatos.md").read_text(encoding="utf-8")
    assert relatos.endswith(f" [{origem}] relato do agente, não é transcrição\n- Conversamos\n")
    assert [(linha["porta"], linha["acao"], linha["caminho"], linha["resultado"]) for linha in uso()] == [
        (origem, "gravar", "estudo/linux-logs/notas.md", "aceito"),
        (origem, "gravar", "projetos/palacio/diario.md", "aceito"),
        (origem, "gravar", "projetos/palacio/relatos.md", "aceito"),
        (origem, "gravar", "ideias/ideias.md", "aceito"),
    ]


OUTRO_CLIENTE = "https://outro-cliente.example/callback"


@pytest.mark.parametrize(
    ("client_id", "redirect", "porta"),
    [
        ("https://claude.ai/oauth/mcp-oauth-client-metadata", CALLBACK_CLAUDE, "claude-web"),
        ("https://chatgpt.com/oauth/client.json", CALLBACK_GPT, "gpt"),
        (None, CALLBACK_CLAUDE, "claude-web"),  # registro dinâmico (DCR)
        (None, CALLBACK_GPT, "gpt"),
        (None, OUTRO_CLIENTE, "desconhecida"),  # não grava, mas lê
    ],
)
async def test_leitura_e_anotada_com_a_porta_de_quem_pediu(palacio, tmp_path, github, cimd_falso, uso, client_id, redirect, porta):
    login = dataclasses.replace(LOGIN, redirects=(CALLBACK_CLAUDE, CALLBACK_GPT, OUTRO_CLIENTE))
    async with servidor(palacio, tmp_path / "dados", github, login=login) as rodando:
        token = await entrar(rodando, "codigo-dono", [], redirect=redirect, client_id=client_id)
        async with rodando.client(auth=token) as cliente:
            indice = await cliente.call_tool("ler_indice")
            arquivo = await cliente.call_tool("ler_arquivo", {"caminho": "projetos/palacio/diario.md"})
    assert indice.content[0].text.startswith("# Índice de teste\n")
    assert arquivo.content[0].text == "# Diário: palacio\n"
    assert [(linha["porta"], linha["caminho"], linha["resultado"]) for linha in uso()] == [
        (porta, "INDEX.md", "aceito"),
        (porta, "projetos/palacio/diario.md", "aceito"),
    ]


async def test_cliente_sem_origem_conhecida_nao_grava(palacio, tmp_path, github, logs, uso):
    login = dataclasses.replace(LOGIN, redirects=(CALLBACK_CLAUDE, OUTRO_CLIENTE))
    antes = (palacio / "projetos/palacio/diario.md").read_bytes()
    async with servidor(palacio, tmp_path / "dados", github, login=login) as rodando:
        token = await entrar(rodando, "codigo-dono", [], redirect=OUTRO_CLIENTE)
        async with rodando.client(auth=token) as cliente:
            for nome, argumentos in [
                ("adicionar_ao_estudo", {"tema": "linux-logs", "texto": "- x"}),
                ("adicionar_ao_diario", {"projeto": "palacio", "texto": "- Mudei: x"}),
                ("adicionar_relato", {"projeto": "palacio", "texto": "- x"}),
                ("adicionar_ideia", {"nome": "invasao", "ideia": "x", "por_que": "y", "tamanho": "z", "liga_com": "w", "estado": "aberta"}),
            ]:
                with pytest.raises(ToolError, match="nada foi gravado"):
                    await cliente.call_tool(nome, argumentos)
    assert not (palacio / "estudo/linux-logs").exists()
    assert not (palacio / "projetos/palacio/relatos.md").exists()
    assert not (palacio / "ideias/ideias.md").exists()
    assert (palacio / "projetos/palacio/diario.md").read_bytes() == antes
    assert any("origem web não identificada: cliente=registrado hosts=outro-cliente.example" in r for r in logs)
    linhas = uso()
    assert [linha["caminho"] for linha in linhas] == [
        "estudo/linux-logs/notas.md", "projetos/palacio/diario.md", "projetos/palacio/relatos.md", "ideias/ideias.md"
    ]
    for linha in linhas:
        assert (linha["porta"], linha["acao"], linha["resultado"], linha["caracteres"]) == ("desconhecida", "gravar", "recusado", 0)
        assert "nada foi gravado" in linha["motivo"]


async def test_validacao_a_recusa_do_outro_vem_da_lista_e_de_mais_nada(palacio, tmp_path, github):
    # 1. O token do outro passa pela autenticação: a chamada chega ao MCP
    #    (HTTP 200, não 401) e o GitHub falso foi consultado para esse token.
    async with servidor(palacio, tmp_path / "dados-1", github) as rodando:
        token = await entrar(rodando, "codigo-outro", [])
        async with rodando.http_client(headers={**CABECALHOS_MCP, "Authorization": f"Bearer {token}"}) as http:
            assert (await http.post("/mcp", json=INITIALIZE)).status_code == 200
    consultas_do_outro = [
        p for p in github.pedidos
        if p.url.host == "api.github.com" and p.headers["authorization"] == "Bearer gho_outro"
    ]
    assert consultas_do_outro

    # 2. Controle: mesmo fluxo e mesmo usuário, mudando SÓ a lista de
    #    permitidos para "outro-usuario". Aí ele usa as ferramentas.
    async with servidor(palacio, tmp_path / "dados-2", github, usuario="outro-usuario") as rodando:
        token = await entrar(rodando, "codigo-outro", [])
        async with rodando.client(auth=token) as cliente:
            assert {f.name for f in await cliente.list_tools()} == FERRAMENTAS
            assert (await cliente.call_tool("ler_indice")).content[0].text.startswith("# Índice de teste\n")

    # 3. A mensagem da recusa (teste acima) é a da lista, NAO_PERMITIDO, que
    #    só a checagem so_o_usuario produz.
    assert "lista de permitidos" in NAO_PERMITIDO


async def test_segredo_nao_aparece_em_log_resposta_nem_erro(palacio, tmp_path, github, logs):
    respostas: list[httpx2.Response] = []
    erros: list[str] = []
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        async with rodando.http_client(event_hooks=guardando_em(respostas)) as http:
            for caminho in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource/mcp"):
                assert (await http.get(caminho)).status_code == 200
            await http.post("/mcp", json=INITIALIZE, headers=CABECALHOS_MCP)  # 401
            await http.get("/auth/callback", params={"code": "codigo-errado", "state": "inventado"})
        for codigo in ("codigo-dono", "codigo-outro"):
            token = await entrar(rodando, codigo, respostas)
            async with rodando.client(auth=token) as cliente:
                try:
                    await cliente.call_tool("ler_indice")
                except ToolError as erro:
                    erros.append(str(erro))

    for resposta in respostas:
        await resposta.aread()
        assert SEGREDO not in resposta.text
        assert all(SEGREDO not in valor for valor in resposta.headers.values())
    assert erros and all(SEGREDO not in erro for erro in erros)
    assert logs and not [registro for registro in logs if SEGREDO in registro]

    # Controle: o segredo existe e sai do servidor, mas só para o endpoint de
    # token do GitHub, no cabeçalho de autenticação, que é o lugar dele.
    def leva_o_segredo(pedido):
        cabecalho = pedido.headers.get("authorization", "")
        decodificado = base64.b64decode(cabecalho[6:]).decode() if cabecalho.startswith("Basic ") else ""
        return SEGREDO in decodificado or SEGREDO in pedido.content.decode() or SEGREDO in str(pedido.url)

    destinos = {(p.url.host, p.url.path) for p in github.pedidos if leva_o_segredo(p)}
    assert destinos == {("github.com", "/login/oauth/access_token")}


async def test_recusa_cliente_que_pede_outro_endereco_de_volta(palacio, tmp_path, github):
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        async with rodando.http_client() as http:
            r = await http.post(
                "/register",
                json={"redirect_uris": ["https://evil.example/callback"], "token_endpoint_auth_method": "none"},
            )
    assert r.status_code == 400


async def test_tokens_ficam_cifrados_na_pasta_do_projeto(palacio, tmp_path, github):
    pasta_padrao_do_fastmcp = fastmcp.settings.home / "oauth-proxy"
    existia = pasta_padrao_do_fastmcp.exists()
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        await entrar(rodando, "codigo-dono", [])
    arquivos = [p for p in (tmp_path / "dados" / "oauth").rglob("*") if p.is_file()]
    assert arquivos
    assert all(b"gho_dono" not in p.read_bytes() for p in arquivos)  # token do GitHub cifrado
    assert pasta_padrao_do_fastmcp.exists() == existia


FUNNEL = Login(
    base_url="https://meu-pc.tail1234.ts.net",
    usuario_github="dono-teste",
    client_id="Ov23liTESTE",
    client_secret=SEGREDO,
)


@pytest.mark.parametrize(
    ("cabecalhos", "esperado"),
    [
        ({"Host": "meu-pc.tail1234.ts.net"}, 401),  # passa a trava de Host, para no login
        ({"Host": "meu-pc.tail1234.ts.net", "Origin": "https://meu-pc.tail1234.ts.net"}, 401),
        ({"Host": "outro.tail1234.ts.net"}, 421),
        ({"Host": "evil.example"}, 421),
        ({"Host": "meu-pc.tail1234.ts.net", "Origin": "https://evil.example"}, 403),
    ],
)
async def test_host_do_funnel_entra_e_qualquer_outro_nao(palacio, tmp_path, github, cabecalhos, esperado):
    async with servidor(palacio, tmp_path / "dados", github, login=FUNNEL) as rodando:
        async with rodando.http_client(headers=CABECALHOS_MCP) as http:
            r = await http.post("/mcp", json=INITIALIZE, headers=cabecalhos)
    assert r.status_code == esperado


async def test_sem_o_nome_do_funnel_na_lista_o_tunel_recebe_421(palacio, tmp_path, github):
    # Servidor configurado com PALACIO_BASE_URL local: o Host do túnel não está na lista.
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        async with rodando.http_client(headers=CABECALHOS_MCP) as http:
            r = await http.post("/mcp", json=INITIALIZE, headers={"Host": "meu-pc.tail1234.ts.net"})
    assert r.status_code == 421


class Relogio:
    def __init__(self):
        self.agora = 0.0

    def __call__(self):
        return self.agora


async def test_limite_de_login_responde_429_e_libera_depois_da_janela():
    async def app(scope, receive, send):
        await PlainTextResponse("ok")(scope, receive, send)

    relogio = Relogio()
    limite = LimiteDeLogin(app, maximo=3, janela=60, relogio=relogio)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=limite), base_url="http://t") as http:
        for rota in ("/register", "/authorize", "/consent"):
            assert (await http.post(rota)).status_code == 200
        bloqueado = await http.get("/auth/callback")
        assert bloqueado.status_code == 429
        assert bloqueado.headers["retry-after"] == "61"
        assert (await http.post("/mcp")).status_code == 200  # fora das rotas de login
        relogio.agora = 60
        assert (await http.post("/token")).status_code == 200


async def test_servidor_real_aplica_o_limite_so_nas_rotas_de_login(palacio, tmp_path, github, monkeypatch):
    monkeypatch.setattr(autenticacao, "LOGINS_POR_HORA", 2)
    corpo = {"redirect_uris": [CALLBACK_CLAUDE], "token_endpoint_auth_method": "none"}
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        async with rodando.http_client(headers=CABECALHOS_MCP) as http:
            status = [(await http.post("/register", json=corpo)).status_code for _ in range(3)]
            mcp = await http.post("/mcp", json=INITIALIZE)
    assert status == [201, 201, 429]
    assert mcp.status_code == 401


async def test_verificacao_no_github_fica_em_cache_entre_as_chamadas(palacio, tmp_path, github):
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        token = await entrar(rodando, "codigo-dono", [])
        consultas_antes = len(github.pedidos)
        async with rodando.client(auth=token) as cliente:  # initialize + listagem
            await cliente.list_tools()
            for _ in range(5):
                await cliente.call_tool("ler_indice")
    na_api = [p for p in github.pedidos[consultas_antes:] if p.url.host == "api.github.com"]
    # Sem cache seriam 2 chamadas (/user e /user/repos) por requisição ao /mcp.
    assert len(na_api) <= 2


async def test_com_o_id_configurado_o_mesmo_nome_de_outra_conta_nao_entra(palacio, tmp_path, github):
    async with servidor(palacio, tmp_path / "dados", github, id_permitido="101") as rodando:
        impostor = await entrar(rodando, "codigo-impostor", [])
        async with rodando.client(auth=impostor) as cliente:
            assert await cliente.list_tools() == []
            with pytest.raises(ToolError) as erro:
                await cliente.call_tool("ler_indice")
            assert NAO_PERMITIDO in str(erro.value)
        dono = await entrar(rodando, "codigo-dono", [])
        async with rodando.client(auth=dono) as cliente:
            assert {f.name for f in await cliente.list_tools()} == FERRAMENTAS


async def test_controle_sem_o_id_so_o_nome_e_conferido(palacio, tmp_path, github):
    # Mostra o buraco que o ID fecha: sem ele, a outra conta com o mesmo nome entra.
    async with servidor(palacio, tmp_path / "dados", github) as rodando:
        impostor = await entrar(rodando, "codigo-impostor", [])
        async with rodando.client(auth=impostor) as cliente:
            assert {f.name for f in await cliente.list_tools()} == FERRAMENTAS


def test_pastas_de_dados_so_do_dono(tmp_path, github):
    provedor_github(LOGIN, tmp_path / "dados", http_client=github.cliente_da_api)
    for pasta in (tmp_path / "dados", tmp_path / "dados" / "oauth"):
        assert pasta.stat().st_mode & 0o777 == 0o700
