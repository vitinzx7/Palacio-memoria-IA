import json
import os
import stat
from concurrent.futures import ProcessPoolExecutor

import pytest

from palacio_mcp import acervo, config, tokens
from palacio_mcp.tokens import Cadastro, CadastroInvalido


@pytest.fixture
def cadastro(tmp_path):
    return Cadastro(tmp_path / "dados-codex")


def test_guarda_so_hash_permissoes_e_revoga(cadastro, palacio):
    token = cadastro.criar("palacio", ["INDEX.md"], palacio)
    assert tokens.FORMATO_TOKEN.fullmatch(token)
    dados = (cadastro.pasta / "tokens.json").read_text()
    assert token not in dados
    assert tokens.resumo(token) in dados
    assert stat.S_IMODE(cadastro.pasta.stat().st_mode) == 0o700
    assert stat.S_IMODE((cadastro.pasta / "tokens.json").stat().st_mode) == 0o600
    r = cadastro.autenticar(token)
    assert r.nome == "palacio" and r.caminhos == ("INDEX.md",)
    assert tokens.resumo(token) not in repr(r)
    cadastro.revogar("palacio")
    assert cadastro.autenticar(token) is None


def test_padrao_nao_libera_arquivos_e_nao_sobrescreve_nome(cadastro, palacio):
    token = cadastro.criar("minimo", [], palacio)
    assert cadastro.autenticar(token).caminhos == ()
    antes = (cadastro.pasta / "tokens.json").read_bytes()
    with pytest.raises(CadastroInvalido):
        cadastro.criar("minimo", ["INDEX.md"], palacio)
    assert (cadastro.pasta / "tokens.json").read_bytes() == antes


@pytest.mark.parametrize("caminho", ["../INDEX.md", "eu/../INDEX.md", "/etc/passwd", "eu/", "**/*.md", "projetos/palacio/conversas/sessao.md", "estudo/nota.txt", "INDEX.md\n"])
def test_escopo_invalido_nao_cria_cadastro(cadastro, palacio, caminho):
    with pytest.raises(CadastroInvalido):
        cadastro.criar("teste", [caminho], palacio)
    assert not cadastro.pasta.exists()


@pytest.mark.parametrize("alvo", ["arquivo", "pasta", "lock"])
def test_permissoes_inseguras_nao_sao_corrigidas_silenciosamente(cadastro, palacio, alvo):
    token = cadastro.criar("teste", [], palacio)
    caminho = {"arquivo": cadastro.pasta / "tokens.json", "pasta": cadastro.pasta, "lock": cadastro.pasta / "tokens.lock"}[alvo]
    caminho.chmod(0o644 if alvo != "pasta" else 0o755)
    with pytest.raises(CadastroInvalido):
        if alvo == "lock":
            cadastro.revogar("teste")
        else:
            cadastro.autenticar(token)
    assert stat.S_IMODE(caminho.stat().st_mode) == (0o644 if alvo != "pasta" else 0o755)


@pytest.mark.parametrize("tipo", ["symlink", "hardlink", "json", "formato", "fifo"])
def test_cadastro_adulterado_falha_fechado(cadastro, palacio, tmp_path, tipo):
    token = cadastro.criar("teste", [], palacio)
    caminho = cadastro.pasta / "tokens.json"
    antes = caminho.read_bytes()
    if tipo in ("symlink", "hardlink", "fifo"):
        caminho.unlink()
        fora = tmp_path / "fora.json"
        fora.write_bytes(antes)
        fora.chmod(0o600)
        if tipo == "symlink":
            caminho.symlink_to(fora)
        elif tipo == "hardlink":
            os.link(fora, caminho)
        else:
            os.mkfifo(caminho, 0o600)
    else:
        caminho.write_text("{quebrado" if tipo == "json" else json.dumps({"versao": 1, "tokens": [{}]}))
    with pytest.raises(CadastroInvalido, match="indisponível"):
        cadastro.autenticar(token)
    with pytest.raises(CadastroInvalido):
        cadastro.criar("novo", [], palacio)


def _criar_concorrente(pasta, raiz, numero):
    Cadastro(pasta).criar(f"teste-{numero}", [], raiz)


def test_atualizacao_concorrente_nao_perde_registros(cadastro, palacio):
    with ProcessPoolExecutor(max_workers=4) as pool:
        futuros = [pool.submit(_criar_concorrente, cadastro.pasta, palacio, n) for n in range(12)]
        for futuro in futuros:
            futuro.result(timeout=20)
    assert {r.nome for r in cadastro.listar()} == {f"teste-{n}" for n in range(12)}


def test_cli_nao_exige_oauth_e_listagem_nao_exibe_hash(cadastro, palacio, monkeypatch, capsys):
    monkeypatch.setattr(config, "PASTA_DADOS", cadastro.pasta)
    monkeypatch.setenv("PALACIO_DIR", str(palacio))
    assert tokens.main(["criar", "cli", "--permitir", "INDEX.md"]) == 0
    token = capsys.readouterr().out.strip()
    assert tokens.FORMATO_TOKEN.fullmatch(token)
    assert tokens.main(["listar"]) == 0
    saida = capsys.readouterr().out
    assert "cli" in saida and "INDEX.md" in saida
    assert token not in saida and tokens.resumo(token) not in saida
    assert tokens.main(["revogar", "cli"]) == 0
    assert cadastro.autenticar(token) is None


def test_comparacao_usa_compare_digest(cadastro, palacio, monkeypatch):
    token = cadastro.criar("teste", [], palacio)
    comparar = tokens.hmac.compare_digest
    chamadas = []

    def observar(a, b):
        chamadas.append(True)
        return comparar(a, b)

    monkeypatch.setattr(tokens.hmac, "compare_digest", observar)
    assert cadastro.autenticar(token) is not None
    assert chamadas == [True]


def test_leitura_resiste_a_troca_por_symlink_apos_resolver(palacio, tmp_path, monkeypatch):
    resolver = acervo.resolver
    fora = tmp_path / "fora.md"
    fora.write_text("fora do escopo")

    def trocar(raiz, caminho):
        resultado = resolver(raiz, caminho)
        resultado.unlink()
        resultado.symlink_to(fora)
        return resultado

    monkeypatch.setattr(acervo, "resolver", trocar)
    with pytest.raises(acervo.AcessoNegado):
        acervo.ler_codex(palacio, "INDEX.md")


def test_data_adulterada_nao_injeta_controle_na_listagem(cadastro, palacio):
    cadastro.criar("teste", [], palacio)
    caminho = cadastro.pasta / "tokens.json"
    dados = json.loads(caminho.read_text())
    # fromisoformat aceita um separador arbitrário; exigir sua forma canônica.
    dados["tokens"][0]["criado_em"] = "2026-10-24\n00:00:00+00:00"
    caminho.write_text(json.dumps(dados))
    with pytest.raises(CadastroInvalido):
        cadastro.listar()
