from pathlib import Path

import pytest

from palacio_mcp import config

SEGREDO = "segredo-de-teste-" + "9f8e7d6c5b4a"
LOGIN = {
    "PALACIO_BASE_URL": "https://meu-pc.tail1234.ts.net",
    "PALACIO_GITHUB_USER": "dono-teste",
    "PALACIO_GITHUB_CLIENT_ID": "Ov23liTESTE",
    "PALACIO_GITHUB_CLIENT_SECRET": SEGREDO,
}


def test_padroes():
    cfg = config.carregar(LOGIN)
    assert cfg.palacio_dir == Path.home() / "palacio"
    assert cfg.porta == 8765
    assert cfg.login.redirects == ("https://claude.ai/api/mcp/auth_callback",)


def test_le_variaveis_de_ambiente():
    cfg = config.carregar({**LOGIN, "PALACIO_DIR": "/srv/acervo", "PALACIO_PORT": "9001"})
    assert cfg.palacio_dir == Path("/srv/acervo")
    assert cfg.porta == 9001


def test_host_e_so_loopback():
    assert config.HOST == "127.0.0.1"


def test_host_e_origem_do_funnel_saem_do_base_url():
    login = config.carregar_login({**LOGIN, "PALACIO_BASE_URL": "https://meu-pc.tail1234.ts.net/"})
    assert login.base_url == "https://meu-pc.tail1234.ts.net"
    assert login.host == "meu-pc.tail1234.ts.net"
    assert login.origem == "https://meu-pc.tail1234.ts.net"


def test_segredo_nao_aparece_no_repr():
    cfg = config.carregar(LOGIN)
    assert SEGREDO not in repr(cfg) and SEGREDO not in str(cfg.login)


def test_le_o_env_do_projeto_com_o_ambiente_por_cima(tmp_path, monkeypatch):
    arquivo = tmp_path / ".env"
    arquivo.write_text("PALACIO_PORT=9100\nPALACIO_GITHUB_USER=do-arquivo\n")
    monkeypatch.setattr(config, "ARQUIVO_ENV", arquivo)
    monkeypatch.setenv("PALACIO_GITHUB_USER", "do-ambiente")
    env = config.ler_ambiente()
    assert env["PALACIO_PORT"] == "9100"
    assert env["PALACIO_GITHUB_USER"] == "do-ambiente"


def test_falta_de_login_e_erro_e_nao_mostra_valores():
    with pytest.raises(ValueError) as erro:
        config.carregar({"PALACIO_GITHUB_CLIENT_SECRET": SEGREDO})
    assert "PALACIO_BASE_URL" in str(erro.value)
    assert SEGREDO not in str(erro.value)


def test_gravador_do_terminal_nao_precisa_de_login():
    assert config.carregar_palacio_dir({"PALACIO_DIR": "/srv/acervo"}) == Path("/srv/acervo")


@pytest.mark.parametrize(
    "env",
    [
        {**LOGIN, "PALACIO_DIR": "palacio"},
        {**LOGIN, "PALACIO_PORT": "abc"},
        {**LOGIN, "PALACIO_PORT": "80"},
        {**LOGIN, "PALACIO_PORT": "70000"},
        {**LOGIN, "PALACIO_BASE_URL": "http://meu-pc.tail1234.ts.net"},
        {**LOGIN, "PALACIO_BASE_URL": "https://meu-pc.tail1234.ts.net/mcp"},
        {**LOGIN, "PALACIO_BASE_URL": "meu-pc.tail1234.ts.net"},
        {**LOGIN, "PALACIO_GITHUB_USER": "-dono"},
        {**LOGIN, "PALACIO_GITHUB_USER": "dono zx"},
        {**LOGIN, "PALACIO_GITHUB_USER": "a" * 40},
    ],
)
def test_recusa_configuracao_invalida(env):
    with pytest.raises(ValueError):
        config.carregar(env)


def test_id_do_github_e_opcional():
    assert config.carregar_login(LOGIN).id_github is None
    assert config.carregar_login({**LOGIN, "PALACIO_GITHUB_USER_ID": "123456789"}).id_github == "123456789"


@pytest.mark.parametrize("valor", ["abc", "0", "-1", "12 34", "1" * 21])
def test_recusa_id_do_github_invalido(valor):
    with pytest.raises(ValueError):
        config.carregar_login({**LOGIN, "PALACIO_GITHUB_USER_ID": valor})


def test_http_so_vale_no_loopback():
    login = config.carregar_login({**LOGIN, "PALACIO_BASE_URL": "http://127.0.0.1:8765"})
    assert login.host == "127.0.0.1"
