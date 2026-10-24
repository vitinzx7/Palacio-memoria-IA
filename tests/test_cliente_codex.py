import importlib.util
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

spec = importlib.util.spec_from_file_location("cliente_codex", Path(__file__).parents[1] / "scripts/palacio_codex.py")
cliente = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cliente)


@pytest.fixture
def ambiente(monkeypatch):
    monkeypatch.setenv("PALACIO_CODEX_URL", "https://palacio.example")
    # Placeholder de teste: o cliente não deve exigir o formato do segredo real.
    monkeypatch.setenv("PALACIO_CODEX_TOKEN", "placeholder-do-proxy")


def transporte(monkeypatch, dados=b"contexto", erro=None, tipo="text/plain"):
    pedidos = []

    class Resposta:
        status = 200
        headers = Message()
        headers["Content-Type"] = tipo

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, tamanho):
            return dados[:tamanho]

    class Opener:
        def open(self, pedido, timeout):
            pedidos.append((pedido, timeout))
            if erro:
                raise erro
            return Resposta()

    monkeypatch.setattr(cliente, "build_opener", lambda *args: Opener())
    return pedidos


def test_cliente_envia_bearer_sem_exigir_valor_real(ambiente, monkeypatch):
    pedidos = transporte(monkeypatch)
    assert cliente.consultar("arquivo", "projetos/palacio/contexto.md") == "contexto"
    pedido, timeout = pedidos[0]
    assert pedido.headers["Authorization"] == "Bearer placeholder-do-proxy"
    assert "caminho=projetos%2Fpalacio%2Fcontexto.md" in pedido.full_url
    assert timeout == 15


@pytest.mark.parametrize("url", ["http://palacio.example", "https://usuario:senha@palacio.example", "https://palacio.example/caminho", "https://palacio.example?x=1", "file:///etc/passwd", "https://palacio.example:ruim"])
def test_url_invalida_nao_envia_credencial(ambiente, monkeypatch, url):
    monkeypatch.setenv("PALACIO_CODEX_URL", url)
    pedidos = transporte(monkeypatch)
    with pytest.raises(cliente.FalhaDeConsulta):
        cliente.consultar("indice")
    assert pedidos == []


def test_nao_segue_redirect_e_nao_expoe_erro(ambiente, monkeypatch, capsys):
    assert cliente.SemRedirecionamento().redirect_request(None, None, 302, "", {}, "https://evil.example") is None
    transporte(monkeypatch, erro=HTTPError("https://evil.example/segredo", 302, "Bearer segredo-que-nao-pode-aparecer", {}, None))
    assert cliente.main(["indice"]) == 1
    saida = capsys.readouterr()
    assert saida.out == "" and saida.err == "memória não consultada: HTTP 302\n"


@pytest.mark.parametrize("tipo", ["grande", "utf8", "html", "rede"])
def test_resposta_invalida_recusada(ambiente, monkeypatch, tipo):
    transporte(monkeypatch, dados=b"x" * (cliente.LIMITE_RESPOSTA + 1) if tipo == "grande" else b"\xff" if tipo == "utf8" else b"texto", tipo="text/html" if tipo == "html" else "text/plain", erro=URLError("segredo") if tipo == "rede" else None)
    with pytest.raises(cliente.FalhaDeConsulta) as erro:
        cliente.consultar("indice")
    assert "segredo" not in str(erro.value)


def test_cli_neutraliza_controle(ambiente, monkeypatch, capsys):
    transporte(monkeypatch, dados="contexto\x1b]52;texto\x07\n".encode())
    assert cliente.main(["indice"]) == 0
    saida = capsys.readouterr().out
    assert "\x1b" not in saida and "\\u001b" in saida
