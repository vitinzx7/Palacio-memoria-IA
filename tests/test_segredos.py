import time

import pytest

from palacio_mcp import segredos

# Montados em tempo de execução para nenhum segredo falso ficar inteiro no código.
EXEMPLOS = [
    ("token do GitHub", "ghp_" + "x1Y2" * 9),
    ("token do GitHub", "github_pat_" + "11ABCDEFG0" * 4),
    ("chave de acesso da AWS", "AKIA" + "IOSFODNN7EXAMPLE"),
    ("chave privada", "-----BEGIN OPENSSH " + "PRIVATE KEY-----"),
    ("token do Slack", "xoxb-" + "1234567890-abcdef"),
    ("chave da Stripe", "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"),
    ("chave de API do Google", "AIza" + "SyD" + "x" * 32),
    ("chave de API sk-", "sk-ant-" + "api03-" + "a1" * 12),
    ("token JWT", "eyJhbGciOiJIUzI1" + ".eyJzdWIiOiIxMjM0" + ".SflKxwRJSMeKKF2QT4f"),
    ("token Bearer", "Authorization: Bearer " + "abc123def456ghi789jkl0"),
    ("senha em URL", "postgres://dono:" + "hunter2@localhost/db"),
    ("senha, token ou chave atribuída", "GITHUB_CLIENT_SECRET=" + "9f8e7d6c5b4a3210"),
    ("senha, token ou chave atribuída", "SECRET_KEY_BASE=" + "9f8e7d6c5b4a3210"),
    ("senha, token ou chave atribuída", "senha: " + "Trocar123"),
    ("senha, token ou chave atribuída", 'password = "' + 'p4ssw0rd!"'),
]


@pytest.mark.parametrize(("tipo", "texto"), EXEMPLOS)
def test_detecta_segredo_conhecido(tipo, texto):
    achados = segredos.encontrar(f"- Mudei: algo\n- Decidi: {texto}")
    assert f"{tipo} (linha 2)" in achados
    assert all(texto not in achado for achado in achados)


@pytest.mark.parametrize(
    "texto",
    [
        "- Mudei: criei o gravador em modo de acréscimo\n- Decidi: o token fica no .env\n- Errei: nada\n- Commits: nenhum",
        "- Decidi: token: nenhum; senha: no cofre; chave: usar o .env",
        "- Commits: a1b2c3d ajusta o filtro de segredos",
        "- Mudei: porta 8765, host 127.0.0.1, url http://127.0.0.1:8765/mcp",
        "- Errei: confundi o passo 2 com o passo 3",
    ],
)
def test_texto_comum_de_diario_passa(texto):
    assert segredos.encontrar(texto) == []


@pytest.mark.parametrize(
    "texto",
    ["a" * 12_000, "a.b-" * 3_000, "senha" + "a" * 11_995, "token" * 400],
    ids=["sem-espaco", "com-pontuacao", "depois-da-palavra", "palavra-repetida"],
)
def test_texto_feito_para_travar_passa_rapido(texto):
    # 12 mil caracteres é o maior texto que uma gravação aceita. A palavra repetida
    # vai menor para o teste reprovar em segundos, e não ficar preso, se o filtro piorar.
    inicio = time.process_time()  # tempo de CPU: máquina ocupada não reprova o teste
    assert segredos.encontrar(texto) == []
    assert time.process_time() - inicio < 1
