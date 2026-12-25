import fcntl
import os
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

from palacio_mcp import gravador
from palacio_mcp.acervo import AcessoNegado
from palacio_mcp.contador import CAMINHO_OMITIDO

AGORA = datetime(2026, 10, 23, 21, 0)
RAIZ_DO_PROJETO = Path(__file__).resolve().parent.parent
# Montado em tempo de execução para o token falso não ficar escrito no código.
TOKEN_FALSO = "ghp_" + "A1b2C3d4" * 4 + "E5f6"


def foto(pasta: Path) -> dict[str, bytes]:
    """Conteúdo de todo arquivo comum abaixo da pasta, sem seguir links."""
    arquivos = {}
    for atual, _, nomes in os.walk(pasta):
        for nome in nomes:
            caminho = Path(atual) / nome
            if caminho.is_file() and not caminho.is_symlink():
                arquivos[str(caminho.relative_to(pasta))] = caminho.read_bytes()
    return arquivos


def acrescentar(palacio, projeto, texto, origem="terminal"):
    return gravador.acrescentar(palacio, projeto, texto, origem, agora=AGORA)


def test_acrescimo_normal(palacio):
    cabecalho = acrescentar(palacio, "palacio", "- Mudei: x\n- Decidi: y")
    assert cabecalho == "## 2026-10-23 21:00 [terminal]"
    assert (palacio / "projetos/palacio/diario.md").read_text(encoding="utf-8") == (
        "# Diário: palacio\n\n## 2026-10-23 21:00 [terminal]\n- Mudei: x\n- Decidi: y\n"
    )


def test_cria_pasta_e_arquivo_do_projeto_novo(palacio):
    acrescentar(palacio, "novo-1", "- Mudei: comecei", origem="claude-web")
    assert (palacio / "projetos/novo-1/diario.md").read_text(encoding="utf-8") == (
        "# Diário: novo-1\n\n## 2026-10-23 21:00 [claude-web]\n- Mudei: comecei\n"
    )


def test_conteudo_anterior_fica_intacto_byte_a_byte(palacio):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    for numero in range(5):
        acrescentar(palacio, "palacio", f"- Mudei: passo {numero}")
        agora = diario.read_bytes()
        assert agora.startswith(antes)
        antes = agora
    assert diario.read_text(encoding="utf-8").count("## 2026-10-23 21:00 [terminal]") == 5


def test_diario_sem_quebra_de_linha_no_fim(palacio):
    diario = palacio / "projetos/palacio/diario.md"
    diario.write_bytes(b"# Di\xc3\xa1rio: palacio\n\n## velho\n- Mudei: a")
    antes = diario.read_bytes()
    acrescentar(palacio, "palacio", "- Mudei: b")
    assert diario.read_bytes() == antes + b"\n\n## 2026-10-23 21:00 [terminal]\n- Mudei: b\n"


@pytest.mark.parametrize(
    "projeto",
    ["../eu", "..", "eu/../x", "Palacio", "meu projeto", "a/b", "a\\b", "", "-x", "x\n", "ação", "a" * 65],
)
def test_recusa_nome_de_projeto_invalido(palacio, tmp_path, projeto):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match="nome de projeto inválido"):
        acrescentar(palacio, projeto, "- Mudei: x")
    assert foto(tmp_path) == antes


def links_para_lugares_proibidos(palacio: Path, tmp_path: Path) -> None:
    projetos = palacio / "projetos"
    (projetos / "link-eu").symlink_to(palacio / "eu", target_is_directory=True)
    (projetos / "link-padroes").symlink_to(palacio / "padroes", target_is_directory=True)
    (projetos / "link-conversas").symlink_to(projetos / "palacio/conversas", target_is_directory=True)
    (projetos / "link-fora").symlink_to(tmp_path / "fora", target_is_directory=True)
    (projetos / "disfarce").mkdir()
    (projetos / "disfarce/diario.md").symlink_to(palacio / "eu/mestre.md")
    (projetos / "duro").mkdir()
    os.link(palacio / "padroes/regras.md", projetos / "duro/diario.md")


@pytest.mark.parametrize(
    ("projeto", "motivo"),
    [
        ("link-eu", "eu/, padroes/ nem conversas/"),
        ("link-padroes", "eu/, padroes/ nem conversas/"),
        ("link-conversas", "eu/, padroes/ nem conversas/"),
        ("disfarce", "eu/, padroes/ nem conversas/"),
        ("link-fora", "fora do palácio"),
        ("duro", "sem link"),
    ],
)
def test_recusa_gravar_em_eu_padroes_conversas_ou_fora(palacio, tmp_path, projeto, motivo):
    links_para_lugares_proibidos(palacio, tmp_path)
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        acrescentar(palacio, projeto, "- Mudei: tentei gravar onde não pode")
    assert foto(tmp_path) == antes


def test_recusa_pasta_projetos_que_e_link(palacio, tmp_path):
    (palacio / "projetos").rename(tmp_path / "projetos-de-verdade")
    (palacio / "projetos").symlink_to(palacio / "eu", target_is_directory=True)
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado):
        acrescentar(palacio, "x", "- Mudei: x")
    assert foto(tmp_path) == antes
    assert not (palacio / "eu/x").exists()


def test_recusa_token_falso_sem_repetir_o_token(palacio, tmp_path):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado) as erro:
        acrescentar(palacio, "palacio", f"- Decidi: usar o token {TOKEN_FALSO}")
    mensagem = str(erro.value)
    assert "token do GitHub (linha 1)" in mensagem
    assert TOKEN_FALSO not in mensagem and "A1b2C3d4" not in mensagem
    assert foto(tmp_path) == antes


@pytest.mark.parametrize(
    ("texto", "motivo"),
    [
        ("", "texto vazio"),
        ("   \n  ", "texto vazio"),
        ("x" * (gravador.LIMITE_TEXTO + 1), "longo demais"),
        ("- Mudei: \x1b[31mvermelho", "caractere de controle"),
        ("- Mudei: g​hp_", "caractere de controle"),
        ("- Mudei: a\x00b", "caractere de controle"),
        ("- Mudei: x\n## 2020-01-01 00:00 [terminal]\n- Mudei: forjado", "linha começando com #"),
        ("- Mudei: x\n   # título", "linha começando com #"),
    ],
)
def test_recusa_texto_invalido(palacio, tmp_path, texto, motivo):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        acrescentar(palacio, "palacio", texto)
    assert foto(tmp_path) == antes


def test_modo_de_acrescimo_impede_sobrescrever(palacio):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()

    fd = gravador.abrir_para_acrescimo(diario)
    try:
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        assert flags & os.O_APPEND
        assert flags & os.O_ACCMODE == os.O_WRONLY  # nem leitura+escrita
        # Tenta sobrescrever o começo: volta para a posição 0 e escreve.
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, b"SOBRESCRITO")
    finally:
        os.close(fd)

    # O sistema operacional ignorou a posição e mandou a escrita para o fim.
    assert diario.read_bytes() == antes + b"SOBRESCRITO"


def test_sem_modo_de_acrescimo_a_mesma_tentativa_sobrescreve(tmp_path):
    # Controle do teste acima: com um open comum ('r+'), seek(0) + write
    # apaga o começo. É isso que o O_APPEND impede.
    arquivo = tmp_path / "comum.md"
    arquivo.write_bytes(b"entrada antiga\n")
    with open(arquivo, "r+b") as f:
        f.seek(0)
        f.write(b"SOBRESCRITO")
    assert arquivo.read_bytes() == b"SOBRESCRITOiga\n"


def gravar_pelo_terminal(palacio, dados, *argumentos, texto):
    """Roda o gravador do jeito que a skill /registrar roda, mas numa cópia do pacote:
    o .dados fica ao lado dele, e o do projeto guarda o registro de verdade."""
    copia = dados.parent
    shutil.copytree(RAIZ_DO_PROJETO / "palacio_mcp", copia / "palacio_mcp")
    return subprocess.run(
        [sys.executable, "-m", "palacio_mcp.gravador", *argumentos],
        input=texto,
        capture_output=True,
        text=True,
        cwd=copia,
        env={**os.environ, "PALACIO_DIR": str(palacio)},
    )


def test_linha_de_comando_grava_com_origem_terminal(palacio, dados, uso):
    resultado = gravar_pelo_terminal(palacio, dados, "palacio", texto="- Mudei: pela linha de comando\n")
    assert resultado.returncode == 0, resultado.stderr
    assert "gravado no fim de projetos/palacio/diario.md: ## " in resultado.stdout
    texto = (palacio / "projetos/palacio/diario.md").read_text(encoding="utf-8")
    assert texto.startswith("# Diário: palacio\n\n## ")
    assert texto.endswith(" [terminal]\n- Mudei: pela linha de comando\n")
    [linha] = uso()
    assert (linha["porta"], linha["acao"], linha["caminho"]) == ("terminal", "gravar", "projetos/palacio/diario.md")
    assert linha["caracteres"] == len("- Mudei: pela linha de comando")


def test_linha_de_comando_recusa_token_sem_repetir(palacio, tmp_path, dados, uso):
    antes = foto(tmp_path)
    resultado = gravar_pelo_terminal(palacio, dados, "palacio", texto=f"- Decidi: {TOKEN_FALSO}\n")
    assert resultado.returncode == 1
    assert "recusado: texto recusado inteiro" in resultado.stderr
    assert TOKEN_FALSO not in resultado.stderr + resultado.stdout
    assert foto(tmp_path) == antes
    [linha] = uso()
    assert (linha["porta"], linha["resultado"], linha["caracteres"]) == ("terminal", "recusado", 0)
    assert "token do GitHub (linha 1)" in linha["motivo"]
    assert "A1b2C3d4" not in (dados / "uso.jsonl").read_text()


def test_linha_de_comando_diz_o_conserto_quando_o_contador_falha(palacio, tmp_path, dados):
    dados.mkdir()
    dados.chmod(0o755)
    antes = foto(tmp_path)
    resultado = gravar_pelo_terminal(palacio, dados, "palacio", texto="- Mudei: x\n")
    assert resultado.returncode == 1
    assert "recusado: o contador de uso falhou e nada foi gravado" in resultado.stderr
    assert f"chmod 700 {shlex.quote(str(dados))}" in resultado.stderr
    assert foto(tmp_path) == antes


def test_recusa_anota_o_destino_pedido_mesmo_com_nome_invalido(palacio, uso):
    for projeto in ("../eu", TOKEN_FALSO):
        with pytest.raises(AcessoNegado, match="nome de projeto inválido"):
            acrescentar(palacio, projeto, "- Mudei: x")
    invalido, segredo = uso()
    assert invalido["caminho"] == "projetos/../eu/diario.md"
    assert segredo["caminho"] == CAMINHO_OMITIDO
    for linha in (invalido, segredo):
        assert linha["resultado"] == "recusado" and "nome de projeto inválido" in linha["motivo"]


def test_escrita_que_falha_deixa_duas_linhas_com_o_mesmo_id(palacio, uso, monkeypatch):
    def disco_cheio(fd, dados):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(gravador, "_escrever_tudo", disco_cheio)
    for gravar in (lambda: acrescentar(palacio, "palacio", "- Mudei: x"), lambda: idear(palacio)):
        antes = len(uso())
        with pytest.raises(OSError, match="No space left"):
            gravar()
        aceita, falha = uso()[antes:]
        assert aceita["id"] == falha["id"]
        assert (aceita["resultado"], falha["resultado"], falha["motivo"]) == ("aceito", "falhou", "OSError")


@pytest.mark.parametrize(
    ("gravar", "arquivo"),
    [
        (lambda palacio: acrescentar(palacio, "palacio", "- Mudei: " + "x" * 1500), "projetos/palacio/diario.md"),
        (lambda palacio: acrescentar(palacio, "novo", "- Mudei: " + "x" * 1500), "projetos/novo/diario.md"),
        (lambda palacio: idear(palacio, ideia="x" * 1500), "ideias/ideias.md"),
    ],
    ids=["diario", "diario-novo", "ideia"],
)
def test_disco_cheio_no_meio_nao_deixa_meia_entrada(palacio, uso, arquivos_de_ate, gravar, arquivo):
    arquivo = palacio / arquivo
    antes = arquivo.read_bytes() if arquivo.exists() else b""
    # Cabem as linhas do contador e o começo da entrada, mas não a entrada toda.
    with arquivos_de_ate(1000), pytest.raises(OSError):
        gravar(palacio)
    assert arquivo.read_bytes() == antes
    assert [linha["resultado"] for linha in uso()] == ["aceito", "falhou"]
    gravar(palacio)
    depois = arquivo.read_text(encoding="utf-8")
    assert depois.startswith("# ") and depois.count("## 2026-10-23 21:00 [terminal]") == 1


def test_ctrl_c_no_meio_tambem_nao_deixa_meia_entrada(palacio, monkeypatch):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    escrever = os.write

    def interrompido(fd, dados):
        if b"## 2026-10-23" not in dados:  # as linhas do contador passam
            return escrever(fd, dados)
        escrever(fd, dados[:20])
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "write", interrompido)
    with pytest.raises(KeyboardInterrupt):
        acrescentar(palacio, "palacio", "- Mudei: x")
    assert diario.read_bytes() == antes


def test_uma_gravacao_espera_a_outra_no_mesmo_arquivo(palacio):
    # Sem esperar, desfazer uma gravação que falhou levaria junto a entrada da outra.
    with ThreadPoolExecutor(1) as segunda, open(palacio / "projetos/palacio/diario.md", "rb") as primeira:
        fcntl.flock(primeira, fcntl.LOCK_EX)
        gravacao = segunda.submit(acrescentar, palacio, "palacio", "- Mudei: x")
        with pytest.raises(TimeoutError):
            gravacao.result(timeout=0.3)
        fcntl.flock(primeira, fcntl.LOCK_UN)
        assert gravacao.result(timeout=5) == "## 2026-10-23 21:00 [terminal]"


def test_recusa_que_so_aparece_ao_abrir_o_arquivo_fecha_a_linha_como_falha(palacio, uso):
    # O link físico só é visto com o arquivo aberto, e abrir já pode criar: por isso
    # a linha vem antes, e a recusa entra como a segunda.
    (palacio / "projetos/duro").mkdir()
    os.link(palacio / "padroes/regras.md", palacio / "projetos/duro/diario.md")
    with pytest.raises(AcessoNegado, match="sem link"):
        acrescentar(palacio, "duro", "- Mudei: x")
    aceita, falha = uso()
    assert aceita["id"] == falha["id"]
    assert (falha["resultado"], falha["caracteres"]) == ("falhou", 0)
    assert falha["motivo"] == "diario.md precisa ser um arquivo comum, sem link"


def estudar(palacio, tema, texto, origem="gpt"):
    return gravador.acrescentar_ao_estudo(palacio, tema, texto, origem, agora=AGORA)


def test_estudo_cria_tema_novo_e_depois_so_acrescenta(palacio):
    assert estudar(palacio, "linux-logs", "- journalctl -u ssh") == ("## 2026-10-23 21:00 [gpt]", True)
    assert estudar(palacio, "linux-logs", "- auth.log", "claude-web") == ("## 2026-10-23 21:00 [claude-web]", False)
    assert (palacio / "estudo/linux-logs/notas.md").read_text(encoding="utf-8") == (
        "# Estudo: linux-logs\n\n"
        "## 2026-10-23 21:00 [gpt]\n- journalctl -u ssh\n\n"
        "## 2026-10-23 21:00 [claude-web]\n- auth.log\n"
    )


def test_estudo_aceita_texto_maior_que_o_do_diario(palacio):
    longo = "- " + "x" * (gravador.LIMITE_TEXTO + 100)
    estudar(palacio, "linux-logs", longo)
    with pytest.raises(AcessoNegado, match="longo demais"):
        acrescentar(palacio, "palacio", longo)
    with pytest.raises(AcessoNegado, match="longo demais"):
        estudar(palacio, "linux-logs", "- " + "x" * gravador.LIMITE_ESTUDO)


@pytest.mark.parametrize(
    ("tema", "motivo"),
    [
        ("link-eu", "eu/, padroes/ nem conversas/"),
        ("link-padroes", "eu/, padroes/ nem conversas/"),
        ("link-conversas", "eu/, padroes/ nem conversas/"),
        ("disfarce", "eu/, padroes/ nem conversas/"),
        ("link-fora", "fora do palácio"),
        ("duro", "sem link"),
    ],
)
def test_estudo_recusa_gravar_em_eu_padroes_conversas_ou_fora(palacio, tmp_path, tema, motivo):
    estudo = palacio / "estudo"
    (estudo / "link-eu").symlink_to(palacio / "eu", target_is_directory=True)
    (estudo / "link-padroes").symlink_to(palacio / "padroes", target_is_directory=True)
    (estudo / "link-conversas").symlink_to(palacio / "projetos/palacio/conversas", target_is_directory=True)
    (estudo / "link-fora").symlink_to(tmp_path / "fora", target_is_directory=True)
    (estudo / "disfarce").mkdir()
    (estudo / "disfarce/notas.md").symlink_to(palacio / "eu/mestre.md")
    (estudo / "duro").mkdir()
    os.link(palacio / "padroes/regras.md", estudo / "duro/notas.md")
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        estudar(palacio, tema, "- tentei gravar onde não pode")
    assert foto(tmp_path) == antes


def test_estudo_recusa_pasta_estudo_que_e_link(palacio, tmp_path):
    (palacio / "estudo").rename(tmp_path / "estudo-de-verdade")
    (palacio / "estudo").symlink_to(palacio / "padroes", target_is_directory=True)
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado):
        estudar(palacio, "x", "- x")
    assert foto(tmp_path) == antes
    assert not (palacio / "padroes/x").exists()


def test_estudo_tem_as_mesmas_recusas_de_texto(palacio, tmp_path):
    antes = foto(tmp_path)
    for texto, motivo in [
        (f"- token {TOKEN_FALSO}", "token do GitHub"),
        ("- x\n## 2020-01-01 00:00 [terminal]\n- forjado", "linha começando com #"),
        ("```bash\n# comentário\n```", "linha começando com #"),
        ("- \x1b]52;c;eA==\x07", "caractere de controle"),
    ]:
        with pytest.raises(AcessoNegado, match=motivo):
            estudar(palacio, "linux-logs", texto)
    assert foto(tmp_path) == antes


def test_origem_desconhecida_e_recusada(palacio, tmp_path):
    antes = foto(tmp_path)
    with pytest.raises(ValueError, match="origem"):
        estudar(palacio, "linux-logs", "- x", origem="qualquer")
    assert foto(tmp_path) == antes


def relatar(palacio, projeto, texto, origem="claude-web"):
    return gravador.acrescentar_relato(palacio, projeto, texto, origem, agora=AGORA)


def test_relato_so_acrescenta_e_nao_toca_no_diario_nem_em_conversas(palacio, tmp_path):
    antes = foto(tmp_path)
    assert relatar(palacio, "palacio", "- O usuário pediu o bloco 3") == (
        f"## 2026-10-23 21:00 [claude-web] {gravador.AVISO_RELATO}", True
    )
    relatos = palacio / "projetos/palacio/relatos.md"
    primeiro = relatos.read_bytes()
    relatar(palacio, "palacio", "- Depois discutimos os nomes", "gpt")
    assert relatos.read_bytes().startswith(primeiro)
    assert relatos.read_text(encoding="utf-8") == (
        "# Relatos: palacio\n\n"
        "## 2026-10-23 21:00 [claude-web] relato do agente, não é transcrição\n"
        "- O usuário pediu o bloco 3\n\n"
        "## 2026-10-23 21:00 [gpt] relato do agente, não é transcrição\n"
        "- Depois discutimos os nomes\n"
    )
    # Fora o relatos.md novo, nenhum byte mudou: nem o diário, nem conversas/.
    depois = foto(tmp_path)
    novo = str(relatos.relative_to(tmp_path))
    assert set(depois) - set(antes) == {novo}
    assert {k: v for k, v in depois.items() if k != novo} == antes


@pytest.mark.parametrize("origem", ["claude-web", "gpt"])
def test_relato_leva_origem_e_aviso_mesmo_sem_o_texto_falar_disso(palacio, origem):
    cabecalho, _ = relatar(palacio, "palacio", "- Conversamos sobre nomes", origem)
    assert cabecalho == f"## 2026-10-23 21:00 [{origem}] relato do agente, não é transcrição"
    texto = (palacio / "projetos/palacio/relatos.md").read_text(encoding="utf-8")
    assert texto.endswith(f"\n{cabecalho}\n- Conversamos sobre nomes\n")


@pytest.mark.parametrize("origem", ["terminal", "codex-web", "qualquer"])
def test_relato_so_grava_pelas_portas_web(palacio, tmp_path, origem):
    antes = foto(tmp_path)
    with pytest.raises(ValueError, match="origem precisa ser uma de: claude-web, gpt"):
        relatar(palacio, "palacio", "- x", origem)
    assert foto(tmp_path) == antes


@pytest.mark.parametrize(
    ("texto", "motivo"),
    [
        (f"- O usuário colou {TOKEN_FALSO}", "token do GitHub"),
        ("- x\n## 2020-01-01 00:00 [terminal]\n- forjado", "linha começando com #"),
        ("- x\n# Relatos: outro", "linha começando com #"),
        ("- \x1b]52;c;eA==\x07", "caractere de controle"),
        ("- " + "x" * gravador.LIMITE_TEXTO, "longo demais"),
        ("  \n ", "texto vazio"),
    ],
)
def test_relato_tem_as_mesmas_recusas_de_texto_do_diario(palacio, tmp_path, texto, motivo):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        relatar(palacio, "palacio", texto)
    assert foto(tmp_path) == antes


@pytest.mark.parametrize("gravar", [acrescentar, relatar])
def test_diario_e_relato_aceitam_ate_8_mil_caracteres(palacio, gravar):
    cheio = "- " + "x" * 7998
    gravar(palacio, "palacio", cheio)
    with pytest.raises(AcessoNegado, match="o limite é 8000 caracteres"):
        gravar(palacio, "palacio", cheio + "x")


@pytest.mark.parametrize("projeto", ["../eu", "..", "Palacio", "a/b", "palacio/conversas", "", "ação"])
def test_relato_recusa_nome_de_projeto_invalido(palacio, tmp_path, projeto):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match="nome de projeto inválido"):
        relatar(palacio, projeto, "- x")
    assert foto(tmp_path) == antes


@pytest.mark.parametrize(
    ("projeto", "motivo"),
    [
        ("link-eu", "eu/, padroes/ nem conversas/"),
        ("link-padroes", "eu/, padroes/ nem conversas/"),
        ("link-conversas", "eu/, padroes/ nem conversas/"),
        ("disfarce", "eu/, padroes/ nem conversas/"),
        ("link-fora", "fora do palácio"),
        ("duro", "sem link"),
    ],
)
def test_relato_recusa_gravar_em_eu_padroes_conversas_ou_fora(palacio, tmp_path, projeto, motivo):
    projetos = palacio / "projetos"
    (projetos / "link-eu").symlink_to(palacio / "eu", target_is_directory=True)
    (projetos / "link-padroes").symlink_to(palacio / "padroes", target_is_directory=True)
    (projetos / "link-conversas").symlink_to(projetos / "palacio/conversas", target_is_directory=True)
    (projetos / "link-fora").symlink_to(tmp_path / "fora", target_is_directory=True)
    (projetos / "disfarce").mkdir()
    (projetos / "disfarce/relatos.md").symlink_to(palacio / "eu/mestre.md")
    (projetos / "duro").mkdir()
    os.link(palacio / "padroes/regras.md", projetos / "duro/relatos.md")
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        relatar(palacio, projeto, "- tentei gravar onde não pode")
    assert foto(tmp_path) == antes


def test_diario_continua_sem_aviso_de_relato(palacio):
    # O aviso é do relato; o diário e o estudo continuam com o cabeçalho de antes.
    assert acrescentar(palacio, "palacio", "- Mudei: x", "gpt") == "## 2026-10-23 21:00 [gpt]"
    assert estudar(palacio, "linux-logs", "- y") == ("## 2026-10-23 21:00 [gpt]", True)
    assert gravador.AVISO_RELATO not in (palacio / "projetos/palacio/diario.md").read_text(encoding="utf-8")


def idear(
    palacio,
    nome="monitor",
    ideia="Acompanhar cotacoes",
    por_que="Investimentos",
    tamanho="medio",
    liga_com="nenhum",
    estado="aberta",
    origem="terminal",
):
    return gravador.acrescentar_ideia(
        palacio, nome, ideia, por_que, tamanho, liga_com, estado, origem, agora=AGORA
    )


def test_ideia_cria_arquivo_e_so_acrescenta(palacio, tmp_path):
    antes = foto(tmp_path)
    cabecalho, novo = idear(palacio, estado="aberta")
    assert novo is True
    assert cabecalho == "## 2026-10-23 21:00 [terminal]"
    ideias_path = palacio / "ideias/ideias.md"
    assert ideias_path.exists()
    primeiro = ideias_path.read_bytes()

    cabecalho2, novo2 = idear(palacio, estado="feita", origem="claude-web")
    assert novo2 is False
    assert cabecalho2 == "## 2026-10-23 21:00 [claude-web]"
    assert ideias_path.read_bytes().startswith(primeiro)
    texto = ideias_path.read_text(encoding="utf-8")
    assert texto == (
        "# Ideias\n\n"
        "## 2026-10-23 21:00 [terminal]\n"
        "- Nome: monitor\n"
        "- Ideia: Acompanhar cotacoes\n"
        "- Por que: Investimentos\n"
        "- Tamanho: medio\n"
        "- Liga com: nenhum\n"
        "- Estado: aberta\n\n"
        "## 2026-10-23 21:00 [claude-web]\n"
        "- Nome: monitor\n"
        "- Ideia: Acompanhar cotacoes\n"
        "- Por que: Investimentos\n"
        "- Tamanho: medio\n"
        "- Liga com: nenhum\n"
        "- Estado: feita\n"
    )
    # Nenhum outro arquivo foi alterado
    depois = foto(tmp_path)
    novo_rel = str(ideias_path.relative_to(tmp_path))
    assert set(depois) - set(antes) == {novo_rel}


@pytest.mark.parametrize(
    "estado",
    ["aberta", "feita", "descartada", "virou projeto cotacoes", "virou projeto novo-1"],
)
def test_ideia_aceita_estados_validos(palacio, estado):
    cabecalho, _ = idear(palacio, estado=estado)
    assert f"- Estado: {estado}\n" in (palacio / "ideias/ideias.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "estado",
    ["invalido", "virou projeto", "virou projeto Maiuscula", "virou projeto 123_456", "fechada"],
)
def test_ideia_recusa_estado_invalido(palacio, tmp_path, estado):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match="estado inválido"):
        idear(palacio, estado=estado)
    assert foto(tmp_path) == antes


@pytest.mark.parametrize(
    ("campo", "valor", "motivo"),
    [
        ("nome", "", "não pode ser vazio"),
        ("ideia", "   ", "não pode ser vazio"),
        ("por_que", "linha 1\nlinha 2", "não pode ter quebra de linha"),
        ("tamanho", "tam\r\nquebrado", "não pode ter quebra de linha"),
        ("ideia", f"chave: {TOKEN_FALSO}", "token do GitHub"),
        ("ideia", "- " + "x" * gravador.LIMITE_IDEIA, "longo demais"),
    ],
)
def test_ideia_recusa_campos_invalidos_ou_segredo(palacio, tmp_path, campo, valor, motivo):
    antes = foto(tmp_path)
    kwargs = {
        "nome": "monitor",
        "ideia": "seguir cotacao",
        "por_que": "investir",
        "tamanho": "pequeno",
        "liga_com": "nenhum",
        "estado": "aberta",
    }
    kwargs[campo] = valor
    with pytest.raises(AcessoNegado, match=motivo):
        gravador.acrescentar_ideia(palacio, **kwargs, origem="terminal")
    assert foto(tmp_path) == antes


def test_ideia_recusa_link_simbolico(palacio, tmp_path):
    (palacio / "ideias").mkdir()
    (palacio / "ideias/ideias.md").symlink_to(palacio / "eu/mestre.md")
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match="sem link simbólico"):
        idear(palacio)
    assert foto(tmp_path) == antes


CONTEXTO = "# Contexto: leitor\n\n## Decisões\n\n- usar SQLite"


@pytest.mark.parametrize("caminho", ["projetos/leitor/contexto.md", "projetos/palacio/contexto-2.md", "estudo/redes/resumo.md"])
def test_arquivo_do_zero_e_criado_e_conta(palacio, uso, caminho):
    assert gravador.criar(palacio, caminho, CONTEXTO + "\n") == len(CONTEXTO)
    assert (palacio / caminho).read_text(encoding="utf-8") == CONTEXTO + "\n"
    [linha] = uso()
    assert (linha["porta"], linha["acao"], linha["caminho"]) == ("terminal", "gravar", caminho)
    assert (linha["resultado"], linha["caracteres"]) == ("aceito", len(CONTEXTO))


def test_arquivo_que_ja_existe_nao_e_tocado_nem_conta(palacio, tmp_path, uso):
    gravador.criar(palacio, "projetos/leitor/contexto.md", CONTEXTO)
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match="já existe"):
        gravador.criar(palacio, "projetos/leitor/contexto.md", "# Outro")
    assert foto(tmp_path) == antes
    assert [(linha["resultado"], linha["caracteres"]) for linha in uso()] == [("aceito", len(CONTEXTO)), ("recusado", 0)]


def test_arquivo_criado_por_outro_no_meio_nao_e_sobrescrito(palacio, tmp_path, uso, monkeypatch):
    (palacio / "projetos/palacio/contexto.md").write_text("de outro programa\n", encoding="utf-8")
    antes = foto(tmp_path)
    # Como se o arquivo tivesse aparecido logo depois da conferência.
    monkeypatch.setattr(Path, "exists", lambda self: False)
    with pytest.raises(AcessoNegado, match="já existe"):
        gravador.criar(palacio, "projetos/palacio/contexto.md", CONTEXTO)
    monkeypatch.undo()
    assert foto(tmp_path) == antes


@pytest.mark.parametrize(
    ("caminho", "motivo"),
    [
        ("eu/novo.md", "arquivo novo só em"),
        ("padroes/novo.md", "arquivo novo só em"),
        ("ideias/ideias.md", "arquivo novo só em"),
        ("INDEX.md", "arquivo novo só em"),
        ("projetos/solto.md", "arquivo novo só em"),
        ("projetos/palacio/conversas/x.md", "arquivo novo só em"),
        ("projetos/palacio/../../eu/x.md", "arquivo novo só em"),
        ("/projetos/palacio/x.md", "arquivo novo só em"),
        ("projetos/palacio/x.txt", "arquivo novo só em"),
        ("projetos/palacio/.x.md", "arquivo novo só em"),
        ("projetos/palacio/x.md\n", "arquivo novo só em"),
        ("projetos/../x.md", "nome de projeto inválido"),
        ("projetos/Palacio/x.md", "nome de projeto inválido"),
        ("estudo/a b/x.md", "nome de tema inválido"),
        ("projetos/novo/diario.md", "entradas com data e origem"),
        ("projetos/novo/relatos.md", "entradas com data e origem"),
        ("estudo/novo/notas.md", "entradas com data e origem"),
    ],
)
def test_arquivo_do_zero_so_nasce_em_projeto_ou_tema(palacio, tmp_path, uso, caminho, motivo):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        gravador.criar(palacio, caminho, CONTEXTO)
    assert foto(tmp_path) == antes
    assert [linha["resultado"] for linha in uso()] == ["recusado"]


@pytest.mark.parametrize("projeto", ["link-eu", "link-padroes", "link-conversas", "link-fora"])
def test_arquivo_do_zero_nao_segue_link(palacio, tmp_path, projeto):
    links_para_lugares_proibidos(palacio, tmp_path)
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado):
        gravador.criar(palacio, f"projetos/{projeto}/contexto.md", CONTEXTO)
    assert foto(tmp_path) == antes


@pytest.mark.parametrize(
    ("texto", "motivo"),
    [
        (f"# Contexto\n\n{TOKEN_FALSO}", "parece conter segredo"),
        ("# Contexto\u200b", "invisível"),
        (" \n", "vazio"),
        ("x" * 50001, "o limite é 50000 caracteres"),
    ],
)
def test_arquivo_do_zero_passa_pelo_mesmo_filtro(palacio, tmp_path, texto, motivo):
    antes = foto(tmp_path)
    with pytest.raises(AcessoNegado, match=motivo):
        gravador.criar(palacio, "projetos/leitor/contexto.md", texto)
    assert foto(tmp_path) == antes
    assert not (palacio / "projetos/leitor").exists()


def test_disco_cheio_nao_deixa_arquivo_do_zero_pela_metade(palacio, uso, arquivos_de_ate):
    with arquivos_de_ate(1000), pytest.raises(OSError):
        gravador.criar(palacio, "projetos/leitor/contexto.md", "x" * 1500)
    assert not (palacio / "projetos/leitor/contexto.md").exists()
    assert [linha["resultado"] for linha in uso()] == ["aceito", "falhou"]
    assert gravador.criar(palacio, "projetos/leitor/contexto.md", "x" * 1500) == 1500


def test_linha_de_comando_cria_arquivo_do_zero(palacio, dados, uso):
    resultado = gravar_pelo_terminal(palacio, dados, "--novo", "projetos/leitor/contexto.md", texto=CONTEXTO)
    assert resultado.returncode == 0, resultado.stderr
    assert resultado.stdout == f"criado projetos/leitor/contexto.md: {len(CONTEXTO)} caracteres\n"
    assert (palacio / "projetos/leitor/contexto.md").read_text(encoding="utf-8") == CONTEXTO + "\n"
    assert [linha["caminho"] for linha in uso()] == ["projetos/leitor/contexto.md"]


def test_linha_de_comando_sem_o_caminho_do_arquivo_novo_mostra_o_uso(palacio, tmp_path, dados, uso):
    antes = foto(tmp_path)
    resultado = gravar_pelo_terminal(palacio, dados, "--novo", texto=CONTEXTO)
    assert resultado.returncode == 2 and "--novo <caminho>" in resultado.stderr
    assert foto(tmp_path) == antes and uso() == []


def test_servico_libera_escrita_em_toda_sala_do_gravador():
    servico = (RAIZ_DO_PROJETO / "deploy/palacio-mcp.service").read_text(encoding="utf-8")
    (linha,) = [l for l in servico.splitlines() if l.startswith("ReadWritePaths=")]
    liberados = shlex.split(linha.removeprefix("ReadWritePaths="))
    palacio = "/home/usuario/palacio"
    salas = [d.sala for d in (gravador.DIARIO, gravador.RELATO, gravador.ESTUDO)] + ["ideias"]
    for sala in salas:
        assert f"{palacio}/{sala}" in liberados
    # Nem eu/ e padroes/, nem o palácio inteiro (que levaria os dois junto).
    for proibido in (palacio, f"{palacio}/eu", f"{palacio}/padroes"):
        assert proibido not in liberados
