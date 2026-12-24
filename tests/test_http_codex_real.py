"""Servidor Uvicorn real em loopback, usando só cadastro/acervo temporários."""

import multiprocessing
import socket
import time
from pathlib import Path

import httpx2

from palacio_mcp.autenticacao import provedor_github
from palacio_mcp.config import Login
from palacio_mcp.server import criar_servidor, opcoes_http
from palacio_mcp.tokens import Cadastro


def _servir(sock, raiz, pasta_tokens, pasta_oauth):
    import uvicorn

    login = Login("http://127.0.0.1", "dono-teste", "cliente-teste", "segredo-apenas-do-teste-local")
    provider = provedor_github(login, pasta_oauth)
    mcp = criar_servidor(raiz, provider, "dono-teste", pasta_tokens=pasta_tokens)
    app = mcp.http_app(**opcoes_http(login))
    servidor = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    servidor.run(sockets=[sock])


def test_servidor_tcp_e_cliente_portatil(palacio, tmp_path, monkeypatch, uso):
    # Importa o cliente independente, como ele seria copiado para outro repo.
    import importlib.util

    spec = importlib.util.spec_from_file_location("cliente_tcp", Path(__file__).parents[1] / "scripts/palacio_codex.py")
    cliente = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cliente)
    cadastro = Cadastro(tmp_path / "tokens")
    token = cadastro.criar("smoke", ["INDEX.md"], palacio)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    endereco = f"http://127.0.0.1:{sock.getsockname()[1]}"
    processo = multiprocessing.get_context("fork").Process(target=_servir, args=(sock, palacio, cadastro.pasta, tmp_path / "oauth"))
    processo.start()
    try:
        with httpx2.Client(timeout=0.5) as http:
            limite = time.monotonic() + 10
            while True:
                try:
                    r = http.get(endereco + "/codex/indice")
                    break
                except httpx2.TransportError:
                    assert processo.is_alive(), "servidor encerrou durante inicialização"
                    if time.monotonic() >= limite:
                        raise AssertionError("servidor não ficou pronto")
                    time.sleep(0.05)
            assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]
            monkeypatch.setenv("PALACIO_CODEX_URL", endereco)
            monkeypatch.setenv("PALACIO_CODEX_TOKEN", token)
            assert "INDEX.md" in cliente.consultar("indice")
            assert cliente.consultar("arquivo", "INDEX.md") == "# Índice de teste\n"
            import pytest

            with pytest.raises(cliente.FalhaDeConsulta, match="HTTP 403"):
                cliente.consultar("arquivo", "eu/mestre.md")
            # Revalidação no processo que já está rodando, sem restart.
            cadastro.revogar("smoke")
            with pytest.raises(cliente.FalhaDeConsulta, match="HTTP 401"):
                cliente.consultar("indice")
        # O servidor é outro processo; os dois 401 ficaram fora.
        assert [(linha["porta"], linha["caminho"], linha["resultado"]) for linha in uso()] == [
            ("codex-web", "/codex/indice", "aceito"),
            ("codex-web", "INDEX.md", "aceito"),
            ("codex-web", "eu/mestre.md", "recusado"),
        ]
    finally:
        processo.terminate()
        processo.join(timeout=10)
        if processo.is_alive():
            processo.kill()
            processo.join(timeout=5)
        sock.close()
