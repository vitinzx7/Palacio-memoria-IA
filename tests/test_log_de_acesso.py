import logging
import logging.config

import pytest
from uvicorn.config import LOGGING_CONFIG

from palacio_mcp.server import LogDeAcessoSemValores, instalar_filtro_do_log_de_acesso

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
