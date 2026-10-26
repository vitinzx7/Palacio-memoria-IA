import pytest
from fastmcp.exceptions import ToolError

from palacio_mcp.server import DESCRICAO_LER_INDICE


async def recusa(cliente, tmp_path, caminho: str) -> str:
    """Chama ler_arquivo esperando recusa e confere que o erro não vaza caminhos."""
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool("ler_arquivo", {"caminho": caminho})
    mensagem = str(erro.value)
    assert str(tmp_path) not in mensagem
    assert "/home" not in mensagem and "/tmp" not in mensagem
    return mensagem


async def test_expoe_duas_ferramentas_de_leitura_e_duas_de_acrescimo(cliente):
    ferramentas = {f.name: f for f in await cliente.list_tools()}
    assert set(ferramentas) == {"ler_indice", "ler_arquivo", "adicionar_ao_diario", "adicionar_ao_estudo"}
    assert ferramentas["ler_indice"].description == DESCRICAO_LER_INDICE
    assert ferramentas["ler_indice"].annotations.read_only_hint is True
    assert ferramentas["ler_arquivo"].annotations.read_only_hint is True
    for nome in ("adicionar_ao_diario", "adicionar_ao_estudo"):
        acrescimo = ferramentas[nome]
        assert acrescimo.annotations.read_only_hint is False
        assert acrescimo.annotations.destructive_hint is False
        assert "Só acrescenta" in acrescimo.description


def texto(resultado) -> str:
    """O texto do arquivo vem num único bloco, sem cópia estruturada."""
    assert resultado.structured_content is None
    [bloco] = resultado.content
    return bloco.text


async def test_ler_indice_devolve_o_index_e_as_pastas_que_existem(cliente, palacio):
    (palacio / "estudo/linux-logs").mkdir()
    (palacio / "estudo/Maiuscula").mkdir()  # nome que o gravador não aceitaria
    (palacio / "estudo/link-eu").symlink_to(palacio / "eu", target_is_directory=True)
    resultado = await cliente.call_tool("ler_indice")
    assert texto(resultado) == (
        "# Índice de teste\n\n## Pastas que existem agora (lista do servidor)\n\n"
        "- projetos/: palacio\n- estudo/: linux-logs\n"
    )


async def test_ler_indice_sem_pastas_de_estudo(cliente):
    assert texto(await cliente.call_tool("ler_indice")).endswith("- estudo/: (nenhuma)\n")


async def test_ler_arquivo_le_md_valido(cliente):
    resultado = await cliente.call_tool("ler_arquivo", {"caminho": "projetos/palacio/diario.md"})
    assert texto(resultado) == "# Diário: palacio\n"


@pytest.mark.parametrize(
    ("caminho", "motivo"),
    [
        ("../../.ssh/id_rsa", "só arquivos .md"),
        ("../.ssh/id_rsa", "só arquivos .md"),
        ("../../fora/segredo.md", "fora do palácio"),
        ("projetos/../../../fora/segredo.md", "fora do palácio"),
    ],
)
async def test_recusa_subir_pasta(cliente, tmp_path, caminho, motivo):
    assert motivo in await recusa(cliente, tmp_path, caminho)


@pytest.mark.parametrize("caminho", ["/etc/passwd", "/etc/x.md", "~/.ssh/id_rsa", "C:/x.md", "\\x.md"])
async def test_recusa_caminho_absoluto(cliente, tmp_path, caminho):
    assert "caminho relativo" in await recusa(cliente, tmp_path, caminho)


async def test_recusa_caminho_absoluto_mesmo_dentro_do_acervo(cliente, tmp_path, palacio):
    caminho = str(palacio / "projetos" / "palacio" / "diario.md")
    assert "caminho relativo" in await recusa(cliente, tmp_path, caminho)


@pytest.mark.parametrize("caminho", ["projetos/palacio/atalho.md", "projetos/fora-link/segredo.md"])
async def test_recusa_link_simbolico_para_fora(cliente, tmp_path, caminho):
    assert "fora do palácio" in await recusa(cliente, tmp_path, caminho)


@pytest.mark.parametrize("caminho", ["estudo/nota.txt", "estudo/disfarce.md", "projetos/palacio", "INDEX"])
async def test_recusa_arquivo_que_nao_e_md(cliente, tmp_path, caminho):
    assert "só arquivos .md" in await recusa(cliente, tmp_path, caminho)


@pytest.mark.parametrize(
    "caminho",
    [
        "projetos/palacio/conversas/sessao.md",
        "projetos/palacio/./conversas/sessao.md",
        "projetos/outro/../palacio/conversas/sessao.md",
        "projetos/palacio/Conversas/sessao.md",
        "projetos/palacio/conversas/nao-existe.md",
        "projetos/palacio/atalho-conversa.md",
    ],
)
async def test_recusa_qualquer_coisa_em_conversas(cliente, tmp_path, caminho):
    assert "conversas/" in await recusa(cliente, tmp_path, caminho)


@pytest.mark.parametrize("caminho", ["", "   ", "INDEX.md\x00.txt"])
async def test_recusa_caminho_vazio_ou_com_byte_nulo(cliente, tmp_path, caminho):
    await recusa(cliente, tmp_path, caminho)


async def test_arquivo_inexistente(cliente, tmp_path):
    assert "não encontrado" in await recusa(cliente, tmp_path, "projetos/palacio/nao-existe.md")


async def test_erro_inesperado_nao_vaza_detalhe(cliente, tmp_path, palacio):
    # Sem permissão de leitura, o Python levanta PermissionError com o caminho
    # na mensagem; o servidor precisa trocar isso por uma mensagem genérica.
    diario = palacio / "projetos" / "palacio" / "diario.md"
    diario.chmod(0)
    try:
        mensagem = await recusa(cliente, tmp_path, "projetos/palacio/diario.md")
    finally:
        diario.chmod(0o644)
    assert "Permission" not in mensagem and "diario.md" not in mensagem


async def test_adicionar_ao_diario_grava_com_origem_claude_web(cliente, palacio):
    resultado = await cliente.call_tool(
        "adicionar_ao_diario", {"projeto": "palacio", "texto": "- Mudei: pelo claude.ai"}
    )
    assert texto(resultado).startswith("Entrada gravada no fim de projetos/palacio/diario.md: ## ")
    diario = (palacio / "projetos/palacio/diario.md").read_text(encoding="utf-8")
    assert diario.startswith("# Diário: palacio\n\n## ")
    assert diario.endswith(" [claude-web]\n- Mudei: pelo claude.ai\n")


async def test_adicionar_ao_estudo_cria_o_tema_e_depois_so_acrescenta(cliente, palacio):
    primeira = await cliente.call_tool("adicionar_ao_estudo", {"tema": "linux-logs", "texto": "- journalctl -p err"})
    segunda = await cliente.call_tool("adicionar_ao_estudo", {"tema": "linux-logs", "texto": "- auth.log"})
    assert texto(primeira).startswith("Entrada gravada no fim de estudo/linux-logs/notas.md (tema novo: pasta criada): ## ")
    assert texto(segunda).startswith("Entrada gravada no fim de estudo/linux-logs/notas.md: ## ")
    notas = (palacio / "estudo/linux-logs/notas.md").read_text(encoding="utf-8")
    assert notas.startswith("# Estudo: linux-logs\n\n## ")
    assert notas.count(" [claude-web]\n") == 2
    assert notas.endswith(" [claude-web]\n- auth.log\n")


@pytest.mark.parametrize("tema", ["../eu", "../padroes", "../projetos/palacio", "linux/logs", "Linux-Logs", ""])
async def test_adicionar_ao_estudo_recusa_tema_invalido(cliente, palacio, tmp_path, tema):
    antes = sorted(p.name for p in (palacio / "estudo").iterdir())
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool("adicionar_ao_estudo", {"tema": tema, "texto": "- x"})
    assert "nome de tema inválido" in str(erro.value)
    assert str(tmp_path) not in str(erro.value)
    assert sorted(p.name for p in (palacio / "estudo").iterdir()) == antes


@pytest.mark.parametrize("projeto", ["../eu", "../padroes", "palacio/conversas", "Palacio"])
async def test_adicionar_ao_diario_recusa_projeto_invalido(cliente, tmp_path, projeto):
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool("adicionar_ao_diario", {"projeto": projeto, "texto": "- Mudei: x"})
    assert "nome de projeto inválido" in str(erro.value)
    assert str(tmp_path) not in str(erro.value)


async def test_token_falso_recusado_sem_aparecer_no_erro_nem_no_log(logs, palacio, cliente):
    # logs vem antes de cliente: o DEBUG é pedido antes de o servidor subir.
    token = "ghp_" + "A1b2C3d4" * 4 + "E5f6"
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool(
            "adicionar_ao_diario", {"projeto": "palacio", "texto": f"- Decidi: guardar {token}"}
        )
    assert "token do GitHub" in str(erro.value)
    assert token not in str(erro.value)
    assert logs, "o coletor não recebeu nenhum registro; o teste de log não estaria testando nada"
    assert not [registro for registro in logs if token in registro]
    assert diario.read_bytes() == antes
