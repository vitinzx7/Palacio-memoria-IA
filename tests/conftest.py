import json
import logging
import resource
from contextlib import contextmanager

import pytest
from fastmcp import Client

from palacio_mcp import config
from palacio_mcp.server import criar_servidor


@pytest.fixture(scope="session", autouse=True)
def dados_do_projeto_intocado():
    """Nenhum teste escreve no .dados do projeto, onde fica o registro de verdade.
    Onde ele não existe (o CI, um clone novo), quem escapar da troca abaixo cria
    a pasta e aparece aqui, mesmo que tenha rodado em outro processo."""
    pasta = config.PASTA_DADOS
    existia = pasta.exists()
    yield
    assert existia or not pasta.exists(), "algum teste escreveu no .dados do projeto"


@pytest.fixture(autouse=True)
def dados(tmp_path_factory, monkeypatch):
    """O .dados deste teste, numa pasta de projeto vazia. Fica fora do tmp_path, porque
    vários testes conferem que uma recusa não muda nada lá, e no contador toda recusa
    vira uma linha."""
    pasta = tmp_path_factory.mktemp("dados") / ".dados"
    monkeypatch.setattr(config, "PASTA_DADOS", pasta)
    return pasta


@pytest.fixture
def uso(dados):
    """As linhas que o contador gravou neste teste."""

    def ler() -> list[dict]:
        arquivo = dados / "uso.jsonl"
        return [json.loads(linha) for linha in arquivo.read_text().splitlines()] if arquivo.exists() else []

    return ler


@pytest.fixture
def arquivos_de_ate():
    """Imita o disco enchendo no meio: o sistema aceita a escrita até o limite e recusa o resto."""

    @contextmanager
    def limitar(tamanho: int):
        atual, maximo = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (tamanho, maximo))
        try:
            yield
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (atual, maximo))

    return limitar


@pytest.fixture
def palacio(tmp_path):
    """Home falsa com um acervo, chaves .ssh falsas e uma pasta fora do acervo.

    tmp_path/
      .ssh/id_rsa             <- alvo de ../../.ssh/id_rsa
      fora/segredo.md
      home/.ssh/id_rsa        <- alvo de ../.ssh/id_rsa
      home/palacio/           <- o acervo
    """
    home = tmp_path / "home"
    palacio = home / "palacio"
    projeto = palacio / "projetos" / "palacio"
    (projeto / "conversas").mkdir(parents=True)
    for pasta in ("estudo", "eu", "padroes"):
        (palacio / pasta).mkdir()

    (palacio / "INDEX.md").write_text("# Índice de teste\n", encoding="utf-8")
    (palacio / "eu" / "mestre.md").write_text("# Prompt mestre de teste\n", encoding="utf-8")
    (palacio / "padroes" / "regras.md").write_text("# Regras de teste\n", encoding="utf-8")
    (projeto / "diario.md").write_text("# Diário: palacio\n", encoding="utf-8")
    (projeto / "conversas" / "sessao.md").write_text("conversa crua\n", encoding="utf-8")
    (palacio / "estudo" / "nota.txt").write_text("não é md\n", encoding="utf-8")

    for ssh in (home / ".ssh", tmp_path / ".ssh"):
        ssh.mkdir()
        (ssh / "id_rsa").write_text("CHAVE FALSA\n")
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "segredo.md").write_text("segredo de fora\n")

    (projeto / "atalho.md").symlink_to(fora / "segredo.md")
    (palacio / "projetos" / "fora-link").symlink_to(fora, target_is_directory=True)
    (projeto / "atalho-conversa.md").symlink_to(projeto / "conversas" / "sessao.md")
    (palacio / "estudo" / "disfarce.md").symlink_to(palacio / "estudo" / "nota.txt")
    return palacio


@pytest.fixture
async def cliente(palacio):
    async with Client(criar_servidor(palacio)) as cliente:
        yield cliente


@pytest.fixture
def logs():
    """Junta tudo que qualquer logger registrar, no nível DEBUG."""
    registros = []

    class Coletor(logging.Handler):
        def emit(self, record):
            registros.append(self.format(record))

    coletor = Coletor(level=logging.DEBUG)
    loggers = [logging.getLogger(nome) for nome in ("", "fastmcp", "mcp", "uvicorn", "palacio_mcp")]
    niveis = [logger.level for logger in loggers]
    for logger in loggers:
        logger.addHandler(coletor)
        logger.setLevel(logging.DEBUG)
    yield registros
    for logger, nivel in zip(loggers, niveis):
        logger.removeHandler(coletor)
        logger.setLevel(nivel)
