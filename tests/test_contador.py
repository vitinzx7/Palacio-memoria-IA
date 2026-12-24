import json
import logging
import os
import re
import resource
import shlex
import stat
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime

import pytest

from palacio_mcp import config, segredos
from palacio_mcp.acervo import AcessoNegado
from palacio_mcp.contador import (
    CAMINHO_OMITIDO,
    JANELA_DO_FILTRO,
    LIMITE_CAMINHO,
    MARCA_DO_CORTE,
    Contador,
    FalhaNoContador,
)

# Montado em tempo de execução para o token falso não ficar escrito no código.
TOKEN_FALSO = "ghp_" + "A1b2C3d4" * 4 + "E5f6"


@pytest.fixture
def contador(tmp_path):
    return Contador(tmp_path / "dados")


def bruto(contador) -> bytes:
    return (contador.pasta / "uso.jsonl").read_bytes()


def registros(contador) -> list[dict]:
    dados = bruto(contador)
    assert dados.endswith(b"\n")
    return [json.loads(linha) for linha in dados[:-1].split(b"\n")]


def ler(contador, caminho="projetos/exemplo/diario.md", texto="ok"):
    with contador.operacao("claude-web", "ler", caminho) as op:
        op.aceitar(texto)


def test_linha_tem_os_campos_combinados(contador):
    ler(contador, "projetos/exemplo/contexto.md", "x" * 4886)
    [registro] = registros(contador)
    assert re.fullmatch(r"[0-9a-f]{12}", registro["id"])
    assert datetime.fromisoformat(registro["quando"]).tzinfo is not None
    assert list(registro) == ["id", "quando", "porta", "acao", "caminho", "caracteres", "resultado", "motivo"]
    assert {k: v for k, v in registro.items() if k not in ("id", "quando")} == {
        "porta": "claude-web", "acao": "ler", "caminho": "projetos/exemplo/contexto.md",
        "caracteres": 4886, "resultado": "aceito", "motivo": None,
    }


@pytest.mark.parametrize(("texto", "caracteres"), [("coração", 7), ("🧠", 1), ("a\nb\n", 4), ("", 0)])
def test_conta_caracteres_e_nao_bytes(contador, texto, caracteres):
    ler(contador, texto=texto)
    assert registros(contador)[0]["caracteres"] == caracteres


def test_texto_nunca_entra_no_registro(contador):
    ler(contador, texto="frase que só existe no arquivo lido")
    assert b"frase" not in bruto(contador)


def test_caminho_de_fora_nao_forja_linha_nem_mexe_no_terminal(contador):
    # Quebra de linha, OSC 52 (área de transferência), DEL, inversão de texto,
    # espaço de largura zero e o separador de linha do Unicode.
    caminho = 'x.md\n{"id": "forjado"}\r\x1b]52;c;eA==\x07\x7f\u202e\u200b\u2028.md'
    ler(contador, caminho)
    dados = bruto(contador)
    assert dados.count(b"\n") == 1
    assert all(32 <= byte < 127 for byte in dados[:-1])
    # Escapado, e não apagado: a auditoria vê exatamente o que foi pedido.
    assert registros(contador)[0]["caminho"] == caminho


def test_caminho_longo_e_cortado_com_marca(contador):
    ler(contador, "a/" * LIMITE_CAMINHO)
    ler(contador, "b" * LIMITE_CAMINHO)
    cortado, inteiro = (r["caminho"] for r in registros(contador))
    assert cortado == ("a/" * LIMITE_CAMINHO)[:LIMITE_CAMINHO] + MARCA_DO_CORTE
    assert inteiro == "b" * LIMITE_CAMINHO


@pytest.mark.parametrize(
    "caminho",
    [
        f"projetos/{TOKEN_FALSO}/diario.md",
        # O corte cairia dez caracteres depois do começo do token.
        "a" * (LIMITE_CAMINHO - 11) + "/" + TOKEN_FALSO + ".md",
        f"projetos/{TOKEN_FALSO[:14]}\u200b{TOKEN_FALSO[14:]}/diario.md",
        f"projetos/{TOKEN_FALSO[:14]}\n{TOKEN_FALSO[14:]}/diario.md",
    ],
    ids=["inteiro", "no-corte", "com-invisivel", "com-quebra-de-linha"],
)
def test_segredo_no_caminho_nao_aparece(contador, caminho):
    ler(contador, caminho)
    assert registros(contador)[0]["caminho"] == CAMINHO_OMITIDO
    assert TOKEN_FALSO[:10].encode() not in bruto(contador)


def test_caminho_gigante_nao_passa_inteiro_pelo_filtro(contador, monkeypatch):
    # O filtro é lento com texto longo: inteiro, este caminho pararia o servidor por horas.
    tamanhos = []
    monkeypatch.setattr(segredos, "encontrar", lambda texto: tamanhos.append(len(texto)) or [])
    ler(contador, "a" * 1_000_000)
    assert tamanhos and max(tamanhos) <= JANELA_DO_FILTRO


def test_recusa_e_erro_inesperado_sao_anotados(contador):
    with pytest.raises(AcessoNegado):
        with contador.operacao("gpt", "ler", "../../etc/passwd"):
            raise AcessoNegado("só arquivos .md podem ser lidos")
    with pytest.raises(PermissionError):
        with contador.operacao("gpt", "ler", "eu/mestre.md"):
            raise PermissionError(13, "Permission denied", "/pasta/do/sistema/mestre.md")
    recusa, erro = registros(contador)
    assert (recusa["resultado"], recusa["caracteres"]) == ("recusado", 0)
    assert recusa["motivo"] == "só arquivos .md podem ser lidos"
    # Do erro inesperado fica só o tipo: a mensagem dele cita caminho do sistema.
    assert (erro["resultado"], erro["caracteres"], erro["motivo"]) == ("falhou", 0, "PermissionError")
    assert b"/pasta/do/sistema" not in bruto(contador)
    assert recusa["id"] != erro["id"]


@pytest.mark.parametrize("erro", [OSError("disco com defeito"), KeyboardInterrupt()], ids=["defeito", "ctrl-c"])
def test_falha_depois_de_aceita_vira_segunda_linha_com_o_mesmo_id(contador, erro):
    with pytest.raises(type(erro)):
        with contador.operacao("terminal", "gravar", "projetos/exemplo/diario.md") as op:
            op.aceitar("- Mudei: x")
            raise erro
    primeira, segunda = registros(contador)
    assert primeira["id"] == segunda["id"]
    assert (primeira["resultado"], primeira["caracteres"], primeira["motivo"]) == ("aceito", 10, None)
    assert (segunda["resultado"], segunda["caracteres"], segunda["motivo"]) == ("falhou", 0, type(erro).__name__)


def test_operacao_que_termina_sem_aceitar_e_erro(contador):
    with pytest.raises(RuntimeError, match="sem registro"):
        with contador.operacao("gpt", "ler", "INDEX.md"):
            pass


@contextmanager
def arquivos_de_ate(tamanho: int):
    """Imita o disco enchendo no meio: o sistema aceita a escrita até o limite e recusa o resto."""
    atual, maximo = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (tamanho, maximo))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (atual, maximo))


def test_disco_cheio_no_meio_da_linha_nao_deixa_pedaco(contador):
    ler(contador)
    antes = bruto(contador)
    with arquivos_de_ate(len(antes) + 40):
        with pytest.raises(FalhaNoContador):
            ler(contador)
    assert bruto(contador) == antes
    ler(contador)
    assert len(registros(contador)) == 2


@pytest.mark.parametrize(
    ("erro", "chega"),
    [(OSError(5, "Input/output error"), FalhaNoContador), (KeyboardInterrupt(), KeyboardInterrupt)],
    ids=["defeito", "ctrl-c"],
)
def test_linha_que_nao_chegou_ao_disco_e_desfeita(contador, monkeypatch, erro, chega):
    ler(contador)
    antes = bruto(contador)

    def interrompido(fd):
        raise erro

    monkeypatch.setattr(os, "fsync", interrompido)
    with pytest.raises(chega):
        ler(contador)
    assert bruto(contador) == antes


def test_sobra_de_queda_de_energia_nao_estraga_a_linha_seguinte(contador):
    ler(contador, "a.md")
    with open(contador.pasta / "uso.jsonl", "ab") as arquivo:
        arquivo.write(b'{"id": "meia li')
    ler(contador, "b.md")
    primeira, sobra, ultima = bruto(contador)[:-1].split(b"\n")
    assert json.loads(primeira)["caminho"] == "a.md"
    assert sobra == b'{"id": "meia li'
    assert json.loads(ultima)["caminho"] == "b.md"


def _anotar_em_pedacinhos(pasta, processo):
    # Sete bytes por vez, como um disco que aceita a escrita aos poucos. Sem a
    # tranca, o pedaço de um processo cairia no meio da linha do outro.
    escrever = os.write
    os.write = lambda fd, dados: escrever(fd, dados[:7])
    try:
        for numero in range(10):
            ler(Contador(pasta), f"projetos/p{processo}/{numero}.md")
    finally:
        os.write = escrever


def test_gravacoes_simultaneas_saem_inteiras(contador):
    with ProcessPoolExecutor(max_workers=4) as pool:
        futuros = [pool.submit(_anotar_em_pedacinhos, contador.pasta, p) for p in range(4)]
        for futuro in futuros:
            futuro.result(timeout=30)
    caminhos = {registro["caminho"] for registro in registros(contador)}
    assert caminhos == {f"projetos/p{p}/{n}.md" for p in range(4) for n in range(10)}


def test_cria_pasta_700_e_arquivo_600(contador):
    # umask 0 não tira permissão nenhuma: o que aparecer aqui veio do código.
    anterior = os.umask(0)
    try:
        ler(contador)
    finally:
        os.umask(anterior)
    assert stat.S_IMODE(contador.pasta.stat().st_mode) == 0o700
    assert stat.S_IMODE((contador.pasta / "uso.jsonl").stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("alvo", "modo", "certo"),
    [("", 0o755, 0o700), ("", 0o750, 0o700), ("uso.jsonl", 0o644, 0o600)],
    ids=["pasta-755", "pasta-750", "arquivo-644"],
)
def test_permissao_aberta_demais_e_recusada_e_diz_o_conserto(contador, alvo, modo, certo):
    ler(contador)
    caminho = contador.pasta / alvo
    caminho.chmod(modo)
    with pytest.raises(FalhaNoContador) as falha:
        ler(contador)
    assert f"chmod {certo:o} {shlex.quote(str(caminho))}" in falha.value.detalhe
    assert str(contador.pasta) not in str(falha.value)  # este vai para a IA
    assert stat.S_IMODE(caminho.stat().st_mode) == modo  # avisa, não corrige sozinho
    assert len(registros(contador)) == 1


@pytest.mark.parametrize("tipo", ["symlink", "hardlink", "fifo", "pasta-link"])
def test_link_ou_arquivo_especial_no_lugar_do_registro_e_recusado(contador, tmp_path, tipo):
    fora = tmp_path / "fora"
    fora.mkdir(mode=0o700)
    alvo = fora / "uso.jsonl"
    alvo.write_text("de outro dono\n")
    alvo.chmod(0o600)
    if tipo == "pasta-link":
        contador.pasta.symlink_to(fora, target_is_directory=True)
    else:
        contador.pasta.mkdir(mode=0o700)
        registro = contador.pasta / "uso.jsonl"
        if tipo == "symlink":
            registro.symlink_to(alvo)
        elif tipo == "hardlink":
            os.link(alvo, registro)
        else:
            os.mkfifo(registro, 0o600)
    with pytest.raises(FalhaNoContador):
        ler(contador)
    assert alvo.read_text() == "de outro dono\n"


def test_sem_registro_a_operacao_para_e_o_log_diz_por_que(contador, caplog):
    contador.pasta.mkdir()
    contador.pasta.chmod(0o755)
    entregue = False
    with caplog.at_level(logging.ERROR, logger="palacio_mcp.contador"):
        with pytest.raises(FalhaNoContador):
            with contador.operacao("gpt", "ler", "INDEX.md") as op:
                op.aceitar("texto")
                entregue = True
    assert not entregue
    assert "chmod 700" in caplog.text
    assert "INDEX.md" not in caplog.text


def test_sem_espaco_para_a_segunda_linha_o_erro_original_continua(contador, caplog):
    with pytest.raises(ValueError, match="erro da escrita"):
        with contador.operacao("terminal", "gravar", "projetos/exemplo/diario.md") as op:
            op.aceitar("- Mudei: x")
            contador.pasta.chmod(0o755)
            raise ValueError("erro da escrita")
    [registro] = registros(contador)
    # A linha ficou como aceito; o log é o único lugar que diz que ela não vale.
    assert registro["resultado"] == "aceito"
    assert f"id={registro['id']} resultado=falhou" in caplog.text


def test_conferir_abre_sem_escrever(contador):
    contador.conferir()
    assert bruto(contador) == b""
    contador.pasta.chmod(0o755)
    with pytest.raises(FalhaNoContador):
        contador.conferir()


def test_servidor_nao_sobe_se_o_contador_nao_abre(dados, palacio):
    # Processo à parte, porque o main() troca o log e a saída do processo inteiro.
    codigo = (
        "import sys\n"
        "from pathlib import Path\n"
        "from fastmcp import FastMCP\n"
        "from palacio_mcp import config, server\n"
        "dados, acervo = map(Path, sys.argv[1:])\n"
        "login = config.Login('http://127.0.0.1', 'dono-teste', 'cliente-teste', 'segredo-apenas-do-teste-local')\n"
        "config.PASTA_DADOS = dados\n"
        "config.carregar = lambda: config.Config(acervo, 8765, login)\n"
        "FastMCP.run = lambda *args, **kwargs: print('subiu')\n"
        "server.main()\n"
        "dados.chmod(0o755)\n"
        "server.main()\n"
    )
    resultado = subprocess.run(
        [sys.executable, "-c", codigo, str(dados), str(palacio)],
        capture_output=True, encoding="utf-8", cwd=config.PROJETO,
    )
    assert resultado.stdout == "subiu\n"  # só da primeira vez, com a pasta em 700
    assert resultado.returncode == 1
    assert f"Conserto: chmod 700 {shlex.quote(str(dados))}" in resultado.stderr
    assert (dados / "uso.jsonl").read_bytes() == b""


def test_pasta_padrao_e_a_dados_do_projeto(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASTA_DADOS", tmp_path / "padrao")
    assert Contador().pasta == tmp_path / "padrao"
