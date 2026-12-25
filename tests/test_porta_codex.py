import asyncio
import json
import logging
import os
import threading

import httpx2
import pytest
from fastmcp.utilities.tests import asgi_server

from palacio_mcp import acervo
from palacio_mcp.autenticacao import provedor_github
from palacio_mcp.config import Login
from palacio_mcp.contador import FalhaNoContador
from palacio_mcp.porta_codex import ROTAS_CODEX, Limites
from palacio_mcp.server import criar_servidor, opcoes_http
from palacio_mcp.tokens import Cadastro, MAX_TOKENS, resumo


@pytest.fixture
def porta(palacio, tmp_path):
    cadastro = Cadastro(tmp_path / "cadastro")
    token = cadastro.criar("palacio", ["projetos/palacio/diario.md"], palacio)
    return cadastro, token


async def test_fluxo_http_real_escopo_indice_head_e_revogacao(palacio, porta):
    cadastro, token = porta
    mcp = criar_servidor(palacio, pasta_tokens=cadastro.pasta)
    async with asgi_server(mcp) as rodando:
        async with rodando.http_client() as http:
            assert (await http.get("/codex/indice")).status_code == 401
            assert (await http.get("/codex/indice", headers={"Authorization": "Bearer inventado"})).status_code == 401
            http.headers["Authorization"] = f"Bearer {token}"
            indice = await http.get("/codex/indice")
            assert indice.status_code == 200
            assert "projetos/palacio/diario.md" in indice.text
            assert "eu/" not in indice.text and "INDEX.md" not in indice.text
            assert "conversas" not in indice.text and "# Índice de teste" not in indice.text
            arquivo = await http.get("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"})
            assert arquivo.status_code == 200 and arquivo.text == "# Diário: palacio\n"
            assert arquivo.headers["content-type"] == "text/plain; charset=utf-8"
            assert arquivo.headers["cache-control"] == "no-store"
            assert arquivo.headers["x-content-type-options"] == "nosniff"
            head = await http.head("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"})
            assert head.status_code == 200 and head.content == b""
            assert head.headers["content-length"] == arquivo.headers["content-length"]
            for caminho in ("eu/mestre.md", "INDEX.md", "nao-existe.md"):
                negado = await http.get("/codex/arquivo", params={"caminho": caminho})
                assert negado.status_code == 403 and caminho not in negado.text
            cadastro.revogar("palacio")
            assert (await http.get("/codex/indice")).status_code == 401


async def test_tokens_nao_compartilham_escopo_e_padrao_e_vazio(palacio, porta):
    cadastro, token = porta
    pessoal = cadastro.criar("pessoal", ["eu/mestre.md"], palacio)
    minimo = cadastro.criar("minimo", [], palacio)
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client() as http:
            for credencial, caminho, status in ((token, "eu/mestre.md", 403), (pessoal, "eu/mestre.md", 200), (pessoal, "projetos/palacio/diario.md", 403)):
                r = await http.get("/codex/arquivo", params={"caminho": caminho}, headers={"Authorization": f"Bearer {credencial}"})
                assert r.status_code == status
            r = await http.get("/codex/indice", headers={"Authorization": f"Bearer {minimo}"})
            assert r.status_code == 200 and r.text == "# Arquivos autorizados\n"


@pytest.mark.parametrize("caminho", ["../eu/mestre.md", "projetos/palacio/../../eu/mestre.md", "/etc/passwd", "C:/arquivo.md", "eu\\mestre.md", "projetos//palacio/diario.md", "projetos/./palacio/diario.md", "projetos/palacio/conversas/sessao.md", "estudo/ConVersas/nota.md", "INDEX.md\x00", "%2e%2e/eu/mestre.md"])
async def test_caminho_proibido_mesmo_em_cadastro_adulterado(palacio, porta, caminho):
    cadastro, token = porta
    if caminho == "estudo/ConVersas/nota.md":
        alvo = palacio / caminho
        alvo.parent.mkdir()
        alvo.write_text("conteúdo proibido mesmo fora de projetos/")
    arquivo = cadastro.pasta / "tokens.json"
    dados = json.loads(arquivo.read_text())
    dados["tokens"][0]["caminhos"].append(caminho)
    arquivo.write_text(json.dumps(dados))
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            assert (await http.get("/codex/arquivo", params={"caminho": caminho})).status_code == 403
            indice = await http.get("/codex/indice")
            assert caminho not in indice.text


@pytest.mark.parametrize("metodo", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "OUTRO"])
async def test_metodos_nao_leem_arquivo(palacio, porta, metodo, monkeypatch):
    cadastro, token = porta

    def nao_ler(*args):
        pytest.fail("método proibido tentou ler acervo")

    monkeypatch.setattr(acervo, "ler_codex", nao_ler)
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            r = await http.request(metodo, "/codex/arquivo", params={"caminho": "INDEX.md"})
            assert r.status_code == 405 and r.headers["allow"] == "GET, HEAD"


@pytest.mark.parametrize("tipo", ["symlink", "hardlink", "pasta-link", "ausente", "grande", "utf8", "fifo"])
async def test_arquivo_permitido_e_revalidado(palacio, porta, tmp_path, tipo):
    cadastro, token = porta
    caminho = palacio / "projetos/palacio/diario.md"
    if tipo in ("symlink", "hardlink", "fifo"):
        caminho.unlink()
        if tipo == "symlink":
            caminho.symlink_to(palacio / "eu/mestre.md")
        elif tipo == "hardlink":
            os.link(palacio / "eu/mestre.md", caminho)
        else:
            os.mkfifo(caminho)
    elif tipo == "pasta-link":
        caminho.parent.rename(palacio / "projetos/real")
        (palacio / "projetos/palacio").symlink_to(palacio / "projetos/real", target_is_directory=True)
    elif tipo == "ausente":
        caminho.unlink()
    elif tipo == "grande":
        caminho.write_bytes(b"x" * (acervo.LIMITE_LEITURA + 1))
    else:
        caminho.write_bytes(b"\xff")
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            r = await http.get("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"})
            assert r.status_code == (413 if tipo == "grande" else 404)
            assert "projetos/palacio/diario.md" not in (await http.get("/codex/indice")).text


async def test_pasta_sem_permissao_vira_404_e_fica_fora_do_log(palacio, porta, uso, logs):
    cadastro, token = porta
    pasta = palacio / "projetos/palacio"
    pasta.chmod(0)
    try:
        async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
            async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
                arquivo = await http.get("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"})
                indice = await http.get("/codex/indice")
    finally:
        pasta.chmod(0o755)
    assert (arquivo.status_code, arquivo.text) == (404, "arquivo indisponível")
    assert (indice.status_code, indice.text) == (200, "# Arquivos autorizados\n")
    assert [linha["resultado"] for linha in uso()] == ["recusado", "aceito"]
    assert not any(str(palacio) in registro for registro in logs)


async def test_host_origin_e_oauth_continuam_separados(palacio, porta, tmp_path, monkeypatch):
    cadastro, token = porta
    login = Login("http://127.0.0.1", "dono-teste", "cliente-teste", "segredo-sintetico-de-teste")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(lambda r: httpx2.Response(401))) as api:
        provider = provedor_github(login, tmp_path / "oauth", http_client=api)
        verificar = provider.verify_token
        pedidos = []

        async def observar(valor):
            pedidos.append(valor)
            return await verificar(valor)

        monkeypatch.setattr(provider, "verify_token", observar)
        mcp = criar_servidor(palacio, provider, "dono-teste", pasta_tokens=cadastro.pasta)
        async with asgi_server(mcp, **opcoes_http(login)) as rodando:
            async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
                assert (await http.get("/codex/indice")).status_code == 200
                assert pedidos == []  # Não enviar o novo token para o OAuth/GitHub.
                assert (await http.get("/codex/indice", headers={"Host": "evil.example"})).status_code == 421
                assert (await http.get("/codex/indice", headers={"Origin": "https://evil.example"})).status_code == 403
                assert (await http.post("/mcp", json={})).status_code == 401
                assert pedidos == [token]  # /mcp mantém sua autenticação própria.


async def test_limites_separados_retry_after_e_relogio(palacio, porta):
    cadastro, token = porta
    tempo = [100.0]
    limites = Limites(validos=2, invalidos=1, janela=10, relogio=lambda: tempo[0])
    mcp = criar_servidor(palacio, pasta_tokens=cadastro.pasta, limites_codex=limites)
    async with asgi_server(mcp) as rodando:
        async with rodando.http_client() as http:
            assert (await http.get("/codex/indice")).status_code == 401
            r = await http.get("/codex/indice")
            assert r.status_code == 429 and r.headers["retry-after"] == "10"
            http.headers["Authorization"] = f"Bearer {token}"
            assert (await http.get("/codex/indice")).status_code == 200
            assert (await http.head("/codex/indice")).status_code == 200
            assert (await http.get("/codex/indice")).status_code == 429
            tempo[0] += 10
            assert (await http.get("/codex/indice")).status_code == 200
    for n in range(MAX_TOKENS * 2):
        limites.espera(f"nome-{n}")
    assert len(limites.tokens) == MAX_TOKENS


async def test_logs_nao_expoem_token_hash_query_ou_corpo(palacio, porta, caplog):
    cadastro, token = porta
    caplog.set_level(logging.INFO, logger="palacio_mcp.codex")
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            await http.get("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"})
    registros = "\n".join(r.getMessage() for r in caplog.records if r.name == "palacio_mcp.codex")
    assert "token=palacio" in registros and "status=200" in registros
    for segredo in (token, resumo(token), "diario.md", "# Diário"):
        assert segredo not in registros


async def test_com_token_toda_resposta_deixa_uma_linha(palacio, porta, uso):
    """O Codex recebe a resposta curta de sempre; o motivo detalhado fica no contador."""
    cadastro, _ = porta
    diario, grande, apagado = (f"projetos/palacio/{nome}.md" for nome in ("diario", "grande", "apagado"))
    for caminho in (grande, apagado):
        (palacio / caminho).write_text("x")
    token = cadastro.criar("outro", [diario, grande, apagado], palacio)
    (palacio / grande).write_bytes(b"x" * (acervo.LIMITE_LEITURA + 1))
    (palacio / apagado).unlink()
    texto, indice = "# Diário: palacio\n", f"# Arquivos autorizados\n- {diario}\n"
    arquivo = "/codex/arquivo"
    casos = [
        # método, rota, parâmetros, status, corpo, caminho anotado, caracteres, motivo
        ("GET", "/codex/indice", [], 200, indice, "/codex/indice", len(indice), None),
        ("HEAD", "/codex/indice", [], 200, "", "/codex/indice", 0, None),
        ("GET", arquivo, [("caminho", diario)], 200, texto, diario, len(texto), None),
        ("HEAD", arquivo, [("caminho", diario)], 200, "", diario, 0, None),
        ("GET", arquivo, [("caminho", "eu/mestre.md")], 403, "acesso negado", "eu/mestre.md", 0, "fora do escopo"),
        ("GET", arquivo, [("caminho", "../eu/mestre.md")], 403, "acesso negado", "../eu/mestre.md", 0, "caminho não permitido"),
        ("HEAD", arquivo, [("caminho", "eu/mestre.md")], 403, "", "eu/mestre.md", 0, "fora do escopo"),
        ("GET", arquivo, [], 400, "parâmetro inválido", arquivo, 0, "parâmetro inválido"),
        ("GET", arquivo, [("caminho", diario), ("caminho", "INDEX.md")], 400, "parâmetro inválido", arquivo, 0, "parâmetro inválido"),
        ("GET", arquivo, [("caminho", grande)], 413, "arquivo acima do limite", grande, 0, "arquivo acima do limite"),
        ("GET", arquivo, [("caminho", apagado)], 404, "arquivo indisponível", apagado, 0, "arquivo não encontrado no palácio"),
    ]
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            for n, (metodo, rota, parametros, status, corpo, caminho, caracteres, motivo) in enumerate(casos, 1):
                r = await http.request(metodo, rota, params=parametros)
                assert (r.status_code, r.text) == (status, corpo)
                linhas = uso()
                assert len(linhas) == n
                assert {campo: linhas[-1][campo] for campo in linhas[-1] if campo not in ("id", "quando")} == {
                    "porta": "codex-web", "acao": "ler", "caminho": caminho, "caracteres": caracteres,
                    "resultado": "recusado" if motivo else "aceito", "motivo": motivo,
                }


@pytest.mark.parametrize("rota", sorted(ROTAS_CODEX))
async def test_toda_rota_passa_pelo_contador(palacio, porta, uso, rota):
    """Vale para as que ainda vão existir: a que esquecer o contador falha aqui."""
    cadastro, token = porta
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            await http.get(rota)
    assert [linha["porta"] for linha in uso()] == ["codex-web"]


async def test_sem_token_valido_ou_alem_do_limite_nao_ha_linha(palacio, porta, uso):
    cadastro, token = porta
    valido = {"Authorization": f"Bearer {token}"}
    mcp = criar_servidor(palacio, pasta_tokens=cadastro.pasta, limites_codex=Limites(validos=1))
    async with asgi_server(mcp) as rodando:
        async with rodando.http_client() as http:
            for cabecalhos in ({}, {"Authorization": "Bearer inventado"}, {"Authorization": "Bearer plc_" + "A" * 43}):
                assert (await http.get("/codex/indice", headers=cabecalhos)).status_code == 401
            assert (await http.post("/codex/indice", headers=valido)).status_code == 405
            assert uso() == []
            assert (await http.get("/codex/indice", headers=valido)).status_code == 200
            assert len(uso()) == 1
            for rota in ROTAS_CODEX:
                assert (await http.get(rota, headers=valido)).status_code == 429
            cadastro.revogar("palacio")
            assert (await http.get("/codex/indice", headers=valido)).status_code == 401
            (cadastro.pasta / "tokens.json").write_text("{")
            assert (await http.get("/codex/indice", headers=valido)).status_code == 503
    assert len(uso()) == 1


@pytest.mark.parametrize("metodo", ["GET", "HEAD"])
async def test_sem_contador_a_resposta_e_503_sem_texto(palacio, porta, dados, caplog, metodo):
    cadastro, token = porta
    dados.mkdir()
    dados.chmod(0o755)
    caplog.set_level(logging.INFO, logger="palacio_mcp")
    pedidos = [("/codex/indice", {})] + [("/codex/arquivo", {"caminho": c}) for c in ("projetos/palacio/diario.md", "eu/mestre.md")]
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            for rota, parametros in pedidos:
                r = await http.request(metodo, rota, params=parametros)
                assert (r.status_code, r.text) == (503, "" if metodo == "HEAD" else str(FalhaNoContador("detalhe")))
    registros = [r.getMessage() for r in caplog.records if r.name.startswith("palacio_mcp")]
    assert len([r for r in registros if "contador de uso falhou" in r and "chmod 700" in r]) == len(pedidos)
    assert not any("diario.md" in r or "mestre.md" in r for r in registros)  # o caminho pedido segue fora do log


async def test_erro_inesperado_entra_so_com_o_tipo(palacio, porta, uso, monkeypatch):
    cadastro, token = porta

    def sem_permissao(*args):
        raise PermissionError(13, "Permission denied", str(palacio))

    monkeypatch.setattr(acervo, "ler_codex", sem_permissao)
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            r = await http.get("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"})
            assert r.status_code == 500 and str(palacio) not in r.text
    [linha] = uso()
    assert (linha["resultado"], linha["caracteres"], linha["motivo"]) == ("falhou", 0, "PermissionError")


async def test_leitura_presa_no_disco_nao_para_os_outros_pedidos(palacio, porta, monkeypatch):
    cadastro, token = porta
    comecou, disco = threading.Event(), threading.Event()

    def ler_devagar(*args):
        comecou.set()
        return "texto" if disco.wait(5) else "o servidor inteiro parou"

    monkeypatch.setattr(acervo, "ler_codex", ler_devagar)
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            presa = asyncio.create_task(http.get("/codex/arquivo", params={"caminho": "projetos/palacio/diario.md"}))
            assert await asyncio.to_thread(comecou.wait, 5)
            assert (await http.get("/codex/arquivo")).status_code == 400
            disco.set()
            assert (await presa).text == "texto"


async def test_contador_nao_guarda_o_token_nem_o_nome_dele(palacio, porta, dados):
    cadastro, _ = porta
    token = cadastro.criar("nome-do-token", ["eu/mestre.md"], palacio)
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            assert (await http.get("/codex/indice")).status_code == 200
            assert (await http.get("/codex/arquivo", params={"caminho": "eu/mestre.md"})).status_code == 200
            # O token colado no lugar errado também não pode ir parar lá.
            assert (await http.get("/codex/arquivo", params={"caminho": token})).status_code == 403
            assert (await http.get("/codex/arquivo", params={"caminho": "eu/mestre.md", "token": token})).status_code == 400
    registro = (dados / "uso.jsonl").read_text()
    assert registro.count("\n") == 4
    for proibido in (token, resumo(token), "nome-do-token", "# Prompt mestre"):
        assert proibido not in registro


async def test_corrupcao_nao_abre_acesso_e_erro_head_sem_corpo(palacio, porta):
    cadastro, token = porta
    (cadastro.pasta / "tokens.json").write_text("{")
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            r = await http.head("/codex/indice")
            assert r.status_code == 503 and r.content == b""


async def test_token_na_query_e_cabecalhos_duplicados_nao_autenticam(palacio, porta):
    cadastro, token = porta
    async with asgi_server(criar_servidor(palacio, pasta_tokens=cadastro.pasta)) as rodando:
        async with rodando.http_client() as http:
            assert (await http.get("/codex/indice", params={"token": token})).status_code == 401
            assert (await http.get("/codex/indice", headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")])).status_code == 401
