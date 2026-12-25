import sys

import pytest

from palacio_mcp import config, gravador, importador
from palacio_mcp.acervo import AcessoNegado


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".palacio").mkdir(parents=True)
    (repo / ".palacio/entrada.md").write_text("- Mudei: implementação testada\n")
    return repo


@pytest.fixture
def interativo(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)


def test_importa_so_apos_confirmar_e_nao_modifica_nota(repo, palacio, interativo, monkeypatch, capsys, uso):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    nota = repo / ".palacio/entrada.md"
    original = nota.read_bytes()

    def confirmar(pergunta):
        assert diario.read_bytes() == antes
        assert "- Mudei: implementação testada" in capsys.readouterr().out
        # Modificação concorrente não troca o texto já validado e mostrado.
        nota.write_text("- Mudei: outro texto")
        return "sim"

    monkeypatch.setattr("builtins.input", confirmar)
    assert importador.importar(repo, palacio, "palacio")
    depois = diario.read_bytes()
    assert depois.startswith(antes)
    assert b"[codex-web]" in depois
    assert "- Mudei: implementação testada" in depois.decode()
    assert "outro texto" not in depois.decode()
    # A alteração da nota neste teste veio apenas do callback, não do importador.
    assert nota.read_text() == "- Mudei: outro texto" and original != nota.read_bytes()
    [linha] = uso()
    assert (linha["porta"], linha["acao"], linha["caminho"]) == ("codex-web", "gravar", "projetos/palacio/diario.md")
    assert linha["caracteres"] == len("- Mudei: implementação testada")


@pytest.mark.parametrize("texto", ["- Mudei: " + "ghp_" + "A1b2" * 10, "- Mudei: " + "plc_" + "A" * 43, "- Mudei: \x1b[31m", "## 2020-01-01 [terminal]", "   # forjado [codex]", "x" * (gravador.LIMITE_TEXTO + 1)])
def test_valida_antes_de_mostrar_ou_confirmar(repo, palacio, texto, interativo, monkeypatch, capsys):
    (repo / ".palacio/entrada.md").write_text(texto)
    antes = (palacio / "projetos/palacio/diario.md").read_bytes()

    def nao_confirmar(*args):
        pytest.fail("prévia/confirmacão não deveria acontecer")

    monkeypatch.setattr("builtins.input", nao_confirmar)
    with pytest.raises(AcessoNegado):
        importador.importar(repo, palacio, "palacio")
    assert capsys.readouterr().out == ""
    assert (palacio / "projetos/palacio/diario.md").read_bytes() == antes


@pytest.mark.parametrize("confirmacao", ["nao", "", "eof"])
def test_cancelar_ou_eof_nao_grava(repo, palacio, interativo, monkeypatch, confirmacao, uso):
    antes = (palacio / "projetos/palacio/diario.md").read_bytes()

    def responder(*args):
        if confirmacao == "eof":
            raise EOFError
        return confirmacao

    monkeypatch.setattr("builtins.input", responder)
    assert not importador.importar(repo, palacio, "palacio")
    assert (palacio / "projetos/palacio/diario.md").read_bytes() == antes
    assert uso() == []


def test_sem_terminal_ou_destino_invalido_recusa(repo, palacio, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(AcessoNegado, match="terminal interativo"):
        importador.importar(repo, palacio, "palacio")
    with pytest.raises(AcessoNegado, match="nome de projeto"):
        importador.importar(repo, palacio, "../eu")


@pytest.mark.parametrize("tipo", ["arquivo-link", "pasta-link", "hardlink"])
def test_nota_com_link_nao_e_importada(repo, palacio, tipo, tmp_path):
    import os

    nota = repo / ".palacio/entrada.md"
    fora = tmp_path / "nota.md"
    fora.write_text("- Mudei: fora")
    if tipo == "pasta-link":
        nota.parent.rename(repo / "real")
        (repo / ".palacio").symlink_to(repo / "real", target_is_directory=True)
    else:
        nota.unlink()
        if tipo == "hardlink":
            os.link(fora, nota)
        else:
            nota.symlink_to(fora)
    with pytest.raises(AcessoNegado):
        importador.ler_nota(repo)


def test_cli_valida_nota_antes_de_exibir_segredo(repo, palacio, monkeypatch, capsys):
    segredo = "plc_" + "A" * 43
    (repo / ".palacio/entrada.md").write_text("- Mudei: " + segredo)
    monkeypatch.setenv("PALACIO_DIR", str(palacio))
    assert importador.main([str(repo), "--projeto", "palacio"]) == 1
    saida = capsys.readouterr()
    assert saida.out == "" and segredo not in saida.err
    assert "parece conter segredo" in saida.err


def test_cli_diz_o_conserto_quando_o_contador_falha(repo, palacio, interativo, dados, monkeypatch, capsys):
    dados.mkdir()
    dados.chmod(0o755)
    antes = (palacio / "projetos/palacio/diario.md").read_bytes()
    monkeypatch.setenv("PALACIO_DIR", str(palacio))
    monkeypatch.setattr("builtins.input", lambda pergunta: "sim")
    assert importador.main([str(repo), "--projeto", "palacio"]) == 1
    saida = capsys.readouterr()
    assert "acrescentada" not in saida.out
    assert "recusado: o contador de uso falhou e nada foi gravado" in saida.err and "chmod 700" in saida.err
    assert (palacio / "projetos/palacio/diario.md").read_bytes() == antes


def test_origem_nao_aceita_valor_arbitrario(palacio):
    with pytest.raises(ValueError, match="origem"):
        gravador.acrescentar(palacio, "palacio", "- Mudei: algo", "forjada")


def test_nota_nao_pode_injetar_cabecalho(repo):
    (repo / ".palacio/entrada.md").write_text("- Mudei: algo\n## 2020-01-01 [navegador]\n- Mudei: forjado")
    with pytest.raises(AcessoNegado, match="linha começando com #"):
        importador.ler_nota(repo)
