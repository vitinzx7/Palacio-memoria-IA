import io
import logging
import logging.config
import os
import subprocess
import sys
from pathlib import Path

import pytest
from uvicorn.config import LOGGING_CONFIG

from palacio_mcp.server import LogDeAcessoSemValores, SaidaSemControle, instalar_filtro_do_log_de_acesso

RAIZ_DO_PROJETO = Path(__file__).resolve().parent.parent

# O mesmo formato de chamada que o uvicorn usa para cada requisição.
FORMATO = '%s - "%s %s HTTP/%s" %d'


def registro(caminho: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, FORMATO, ("1.2.3.4:0", "GET", caminho, "1.1", 302), None
    )


@pytest.mark.parametrize(
    ("caminho", "esperado"),
    [
        ("/auth/callback?code=abc123&state=xyz", "/auth/callback?code=*&state=*"),
        ("/consent?txn_id=k9", "/consent?txn_id=*"),
        ("/authorize?flag&x=", "/authorize?flag&x=*"),
        ("/mcp", "/mcp"),
    ],
)
def test_troca_os_valores_da_query_por_asterisco(caminho, esperado):
    r = registro(caminho)
    assert LogDeAcessoSemValores().filter(r) is True  # filtra o conteúdo, nunca a linha
    assert r.getMessage() == f'1.2.3.4:0 - "GET {esperado} HTTP/1.1" 302'


@pytest.fixture
def loggers_do_uvicorn():
    nomes = ("uvicorn", "uvicorn.error", "uvicorn.access")
    antes = {n: (logging.getLogger(n).handlers[:], logging.getLogger(n).filters[:]) for n in nomes}
    yield
    for nome, (handlers, filtros) in antes.items():
        logger = logging.getLogger(nome)
        logger.handlers[:] = handlers
        logger.filters[:] = filtros


def test_filtro_sobrevive_a_configuracao_de_log_do_uvicorn(loggers_do_uvicorn, capsys):
    instalar_filtro_do_log_de_acesso()
    instalar_filtro_do_log_de_acesso()  # idempotente
    # O uvicorn aplica esta configuração ao subir, depois que o main() instalou o filtro.
    logging.config.dictConfig(LOGGING_CONFIG)
    logger = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, LogDeAcessoSemValores) for f in logger.filters) == 1

    logger.info(FORMATO, "1.2.3.4:0", "GET", "/auth/callback?code=codigo-do-github&state=s", "1.1", 302)
    saida = capsys.readouterr().out
    assert "/auth/callback?code=*&state=*" in saida
    assert "codigo-do-github" not in saida


def test_saida_troca_caractere_de_controle_pelo_codigo():
    destino = io.StringIO()
    saida = SaidaSemControle(destino)
    texto = "a\x1b[31mb\x07c\u202ed\te\rf\n"
    assert saida.write(texto) == len(texto)
    assert destino.getvalue() == "a\\u001b[31mb\\u0007c\\u202ed\te\\u000df\n"


def test_texto_de_fora_nao_forja_linha_nem_mexe_no_terminal():
    # Roda num processo à parte, com o log do FastMCP configurado como no
    # servidor, e o state que um robô mandaria num /auth/callback.
    codigo = (
        "from palacio_mcp.server import instalar_log_seguro\n"
        "instalar_log_seguro()\n"
        "from fastmcp.utilities.logging import get_logger\n"
        "estado = 'x\\nINFO: 6.6.6.6:0 - \"GET /mcp HTTP/1.1\" 200 OK\\x1b]52;c;ZWNobyBvaQ==\\x07'\n"
        "get_logger('fastmcp.teste').error('IdP callback with invalid transaction ID: %s', estado)\n"
    )
    resultado = subprocess.run(
        [sys.executable, "-c", codigo],
        capture_output=True,
        cwd=RAIZ_DO_PROJETO,
        env={**os.environ, "COLUMNS": "300"},
    )
    saida = resultado.stderr
    assert b"invalid transaction ID" in saida
    assert b"\x1b" not in saida and b"\x07" not in saida
    assert b"x\\n" in saida  # a quebra de linha virou texto
    assert not any(linha.lstrip().startswith(b"INFO: 6.6.6.6") for linha in saida.splitlines())


def test_main_liga_o_log_da_porta_codex():
    # Processo à parte, sem o caplog do pytest, que forçaria o nível INFO e
    # esconderia a falta de configuração. O main() para no config inválido.
    codigo = (
        "from palacio_mcp import config, server\n"
        "from palacio_mcp.porta_codex import logger\n"
        "def falha():\n"
        "    raise ValueError('teste')\n"
        "config.carregar = falha\n"
        "try:\n"
        "    server.main()\n"
        "except SystemExit:\n"
        "    pass\n"
        "logger.info('codex token=%s rota=%s status=%s', 'tk\\x1b]52;c;eA==\\x07', '/codex/indice', 200)\n"
    )
    resultado = subprocess.run([sys.executable, "-c", codigo], capture_output=True, cwd=RAIZ_DO_PROJETO)
    saida = resultado.stderr
    assert b"codex token=tk" in saida and b"rota=/codex/indice status=200" in saida
    assert b"\x1b" not in saida and b"\x07" not in saida
