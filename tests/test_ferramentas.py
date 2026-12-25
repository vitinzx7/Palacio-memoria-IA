import pytest
from fastmcp.exceptions import ToolError

from palacio_mcp.contador import FalhaNoContador
from palacio_mcp.server import (
    DESCRICAO_ADICIONAR_AO_DIARIO,
    DESCRICAO_ADICIONAR_IDEIA,
    DESCRICAO_ADICIONAR_RELATO,
    DESCRICAO_LER_INDICE,
)


async def recusa(cliente, tmp_path, caminho: str) -> str:
    """Chama ler_arquivo esperando recusa e confere que o erro não vaza caminhos."""
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool("ler_arquivo", {"caminho": caminho})
    mensagem = str(erro.value)
    assert str(tmp_path) not in mensagem
    assert "/home" not in mensagem and "/tmp" not in mensagem
    return mensagem


async def test_expoe_duas_ferramentas_de_leitura_e_quatro_de_acrescimo(cliente):
    ferramentas = {f.name: f for f in await cliente.list_tools()}
    assert set(ferramentas) == {
        "ler_indice", "ler_arquivo", "adicionar_ao_diario", "adicionar_relato", "adicionar_ao_estudo", "adicionar_ideia"
    }
    assert ferramentas["ler_indice"].description == DESCRICAO_LER_INDICE
    assert ferramentas["ler_indice"].annotations.read_only_hint is True
    assert ferramentas["ler_arquivo"].annotations.read_only_hint is True
    for nome in ("adicionar_ao_diario", "adicionar_relato", "adicionar_ao_estudo", "adicionar_ideia"):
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


async def test_caminho_longo_demais_e_recusado_antes_do_disco(logs, cliente, tmp_path, uso):
    caminho = "pasta-longa/" * 100 + "x.md"
    assert await recusa(cliente, tmp_path, caminho) == "caminho longo demais: o limite é 1024 caracteres"
    [linha] = uso()
    assert (linha["resultado"], linha["motivo"]) == ("recusado", "caminho longo demais: o limite é 1024 caracteres")
    assert not any("pasta-longa" in registro for registro in logs)


@pytest.mark.parametrize(
    ("caminho", "sem_permissao", "tipo"),
    [
        ("projetos/palacio/diario.md", "projetos/palacio/diario.md", "PermissionError"),
        ("projetos/palacio/diario.md", "projetos/palacio", "PermissionError"),
        ("n" * 300 + ".md", None, "OSError"),
    ],
    ids=["arquivo-fechado", "pasta-fechada", "nome-longo"],
)
async def test_erro_do_sistema_nao_leva_o_caminho_para_a_ia_nem_para_o_log(
    logs, cliente, tmp_path, palacio, uso, caminho, sem_permissao, tipo
):
    # A mensagem desses erros traz o caminho inteiro: fica só o tipo.
    alvo = palacio / (sem_permissao or "")
    modo = alvo.stat().st_mode
    if sem_permissao:
        alvo.chmod(0)
    try:
        mensagem = await recusa(cliente, tmp_path, caminho)
    finally:
        alvo.chmod(modo)
    assert mensagem == "não deu para ler o arquivo; o motivo está no log do servidor"
    assert f"leitura falhou: {tipo}" in logs
    assert not any(caminho in registro or str(palacio) in registro for registro in logs)
    [linha] = uso()
    assert (linha["resultado"], linha["motivo"], linha["caracteres"]) == ("falhou", tipo, 0)


LEITURAS = [("ler_indice", {}), ("ler_arquivo", {"caminho": "projetos/palacio/diario.md"})]


@pytest.mark.parametrize(("ferramenta", "argumentos"), LEITURAS, ids=["indice", "arquivo"])
async def test_leitura_anota_quanto_saiu_e_nunca_o_texto(cliente, palacio, dados, uso, ferramenta, argumentos):
    caminho = argumentos.get("caminho", "INDEX.md")
    (palacio / caminho).write_text("# Título\n\nfrase única do coração\n", encoding="utf-8")
    entregue = texto(await cliente.call_tool(ferramenta, argumentos))
    assert "frase única do coração" in entregue
    [linha] = uso()
    assert {campo: linha[campo] for campo in linha if campo not in ("id", "quando")} == {
        "porta": "claude-web", "acao": "ler", "caminho": caminho,
        "caracteres": len(entregue), "resultado": "aceito", "motivo": None,
    }
    assert "frase" not in (dados / "uso.jsonl").read_text()


async def test_indice_conta_o_texto_entregue_e_nao_o_tamanho_do_arquivo(cliente, palacio, uso):
    entregue = texto(await cliente.call_tool("ler_indice"))
    # O servidor acrescenta a lista de pastas, e ela também ocupa contexto.
    assert uso()[0]["caracteres"] == len(entregue) > len((palacio / "INDEX.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("caminho", "motivo"),
    [
        ("../../etc/passwd", "só arquivos .md podem ser lidos"),
        ("../../fora/segredo.md", "caminho fora do palácio"),
        ("projetos/palacio/conversas/sessao.md", "conversas/ não é lida por esta porta"),
    ],
)
async def test_leitura_recusada_e_anotada_com_o_motivo(cliente, tmp_path, uso, caminho, motivo):
    await recusa(cliente, tmp_path, caminho)
    [linha] = uso()
    assert (linha["caminho"], linha["resultado"], linha["motivo"], linha["caracteres"]) == (caminho, "recusado", motivo, 0)


@pytest.mark.parametrize(("ferramenta", "argumentos"), LEITURAS, ids=["indice", "arquivo"])
async def test_sem_contador_nada_e_entregue(logs, cliente, dados, ferramenta, argumentos):
    dados.mkdir()
    dados.chmod(0o755)
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool(ferramenta, argumentos)
    # O aviso e mais nada: nem o texto lido, nem a pasta do sistema, que só vai para o log.
    assert str(erro.value) == str(FalhaNoContador("detalhe"))
    assert [registro for registro in logs if f"{dados} precisa ser" in registro and "chmod 700" in registro]


# Cada uma num lugar que ainda não existe: gravar criaria também a pasta.
GRAVACOES = [
    ("adicionar_ao_diario", {"projeto": "novo", "texto": "- Decidi: coração"}, "projetos/novo/diario.md"),
    ("adicionar_relato", {"projeto": "novo", "texto": "- Falamos de ação"}, "projetos/novo/relatos.md"),
    ("adicionar_ao_estudo", {"tema": "novo", "texto": "- permissão"}, "estudo/novo/notas.md"),
    (
        "adicionar_ideia",
        {"nome": "novo", "ideia": "ação", "por_que": "y", "tamanho": "z", "liga_com": "w", "estado": "aberta"},
        "ideias/ideias.md",
    ),
]


@pytest.mark.parametrize(("ferramenta", "argumentos", "caminho"), GRAVACOES, ids=[g[0] for g in GRAVACOES])
async def test_gravacao_anota_o_destino_e_o_tamanho_da_entrada(cliente, palacio, uso, ferramenta, argumentos, caminho):
    await cliente.call_tool(ferramenta, argumentos)
    # Título, linha em branco, cabeçalho e, daí em diante, a entrada, que é o que conta.
    entrada = (palacio / caminho).read_text(encoding="utf-8").split("\n", 3)[3].removesuffix("\n")
    [linha] = uso()
    assert {campo: linha[campo] for campo in linha if campo not in ("id", "quando")} == {
        "porta": "claude-web", "acao": "gravar", "caminho": caminho,
        "caracteres": len(entrada), "resultado": "aceito", "motivo": None,
    }


@pytest.mark.parametrize(("ferramenta", "argumentos", "caminho"), GRAVACOES, ids=[g[0] for g in GRAVACOES])
async def test_sem_contador_nada_e_gravado(cliente, palacio, dados, ferramenta, argumentos, caminho):
    dados.mkdir()
    dados.chmod(0o755)
    antes = sorted(palacio.rglob("*"))
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool(ferramenta, argumentos)
    assert str(erro.value) == str(FalhaNoContador("detalhe"))
    assert sorted(palacio.rglob("*")) == antes  # nem o arquivo, nem a pasta dele


# Um valor qualquer de cada tipo: a guarda abaixo só precisa que a ferramenta rode.
QUALQUER = {"string": "x", "integer": 1, "number": 1, "boolean": True}


async def test_toda_ferramenta_passa_pelo_contador(cliente, uso):
    """Vale para as que ainda vão existir: a que esquecer o contador falha aqui."""
    for ferramenta in await cliente.list_tools():
        esquema = ferramenta.input_schema
        argumentos = {nome: QUALQUER[esquema["properties"][nome]["type"]] for nome in esquema.get("required", [])}
        antes = len(uso())
        try:
            await cliente.call_tool(ferramenta.name, argumentos)
        except ToolError:
            pass  # recusada também precisa deixar linha
        acao = "ler" if ferramenta.annotations.read_only_hint else "gravar"
        assert [linha["acao"] for linha in uso()[antes:]] == [acao], f"{ferramenta.name} não passou pelo contador"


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


def test_descricoes_separam_relato_de_diario():
    # O diário manda o relato para a ferramenta nova, e o relato manda decisão,
    # mudança e erro para o diário: é aqui que a mistura acaba.
    assert "Relato de conversa não vai no diário: use adicionar_relato" in DESCRICAO_ADICIONAR_AO_DIARIO
    assert "Use só quando o usuário pedir pra gravar a conversa" in DESCRICAO_ADICIONAR_RELATO
    assert "não cópia exata" in DESCRICAO_ADICIONAR_RELATO
    assert "vão no diário (adicionar_ao_diario), não aqui" in DESCRICAO_ADICIONAR_RELATO
    assert "espere o sim dele" in DESCRICAO_ADICIONAR_RELATO


async def test_adicionar_relato_grava_com_aviso_e_nao_toca_no_diario(cliente, palacio):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    primeira = await cliente.call_tool("adicionar_relato", {"projeto": "palacio", "texto": "- Falamos do bloco 3"})
    segunda = await cliente.call_tool("adicionar_relato", {"projeto": "palacio", "texto": "- E dos nomes"})
    aviso = " [claude-web] relato do agente, não é transcrição"
    assert texto(primeira).startswith("Relato gravado no fim de projetos/palacio/relatos.md (arquivo novo): ## ")
    assert texto(primeira).endswith(aviso)
    assert texto(segunda).startswith("Relato gravado no fim de projetos/palacio/relatos.md: ## ")
    relatos = (palacio / "projetos/palacio/relatos.md").read_text(encoding="utf-8")
    assert relatos.startswith("# Relatos: palacio\n\n## ")
    assert relatos.count(aviso + "\n") == 2
    assert relatos.endswith(aviso + "\n- E dos nomes\n")
    assert diario.read_bytes() == antes
    assert sorted(p.name for p in (palacio / "projetos/palacio/conversas").iterdir()) == ["sessao.md"]


async def test_ler_arquivo_le_os_relatos(cliente, palacio):
    await cliente.call_tool("adicionar_relato", {"projeto": "palacio", "texto": "- x"})
    lido = texto(await cliente.call_tool("ler_arquivo", {"caminho": "projetos/palacio/relatos.md"}))
    assert lido == (palacio / "projetos/palacio/relatos.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("projeto", "texto_relato", "motivo"),
    [
        ("palacio", "- O usuário colou ghp_" + "A1b2C3d4" * 4 + "E5f6", "token do GitHub"),
        ("palacio", "- x\n## 2020-01-01 00:00 [terminal]", "linha começando com #"),
        ("../eu", "- x", "nome de projeto inválido"),
        ("palacio/conversas", "- x", "nome de projeto inválido"),
        ("Palacio", "- x", "nome de projeto inválido"),
    ],
)
async def test_adicionar_relato_recusa_sem_gravar_nada(cliente, palacio, tmp_path, projeto, texto_relato, motivo):
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool("adicionar_relato", {"projeto": projeto, "texto": texto_relato})
    assert motivo in str(erro.value)
    assert str(tmp_path) not in str(erro.value) and "A1b2C3d4" not in str(erro.value)
    assert not list(palacio.rglob("relatos.md"))


async def test_adicionar_ideia_grava_e_nao_toca_no_diario(cliente, palacio):
    diario = palacio / "projetos/palacio/diario.md"
    antes = diario.read_bytes()
    primeira = await cliente.call_tool(
        "adicionar_ideia",
        {
            "nome": "monitor-de-cotacoes",
            "ideia": "Acompanhar acoes e dolar",
            "por_que": "Investimentos",
            "tamanho": "medio",
            "liga_com": "nenhum",
            "estado": "aberta",
        },
    )
    segunda = await cliente.call_tool(
        "adicionar_ideia",
        {
            "nome": "monitor-de-cotacoes",
            "ideia": "Acompanhar acoes e dolar",
            "por_que": "Investimentos",
            "tamanho": "medio",
            "liga_com": "nenhum",
            "estado": "feita",
        },
    )
    assert texto(primeira).startswith("Ideia gravada no fim de ideias/ideias.md (arquivo novo): ## ")
    assert texto(segunda).startswith("Ideia gravada no fim de ideias/ideias.md: ## ")
    conteudo = (palacio / "ideias/ideias.md").read_text(encoding="utf-8")
    assert conteudo.startswith("# Ideias\n\n## ")
    assert "- Estado: aberta\n" in conteudo
    assert "- Estado: feita\n" in conteudo
    assert diario.read_bytes() == antes


async def test_ler_arquivo_le_as_ideias(cliente, palacio):
    await cliente.call_tool(
        "adicionar_ideia",
        {
            "nome": "teste",
            "ideia": "ideia teste",
            "por_que": "testar",
            "tamanho": "pequeno",
            "liga_com": "nenhum",
            "estado": "aberta",
        },
    )
    lido = texto(await cliente.call_tool("ler_arquivo", {"caminho": "ideias/ideias.md"}))
    assert lido == (palacio / "ideias/ideias.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("campo", "valor", "motivo"),
    [
        ("estado", "invalido", "estado inválido"),
        ("ideia", "O usuário colou ghp_" + "A1b2C3d4" * 4 + "E5f6", "token do GitHub"),
        ("nome", "", "não pode ser vazio"),
        ("por_que", "linha 1\nlinha 2", "não pode ter quebra de linha"),
    ],
)
async def test_adicionar_ideia_recusa_sem_gravar_nada(cliente, palacio, tmp_path, campo, valor, motivo):
    args = {
        "nome": "monitor",
        "ideia": "seguir cotacao",
        "por_que": "investir",
        "tamanho": "pequeno",
        "liga_com": "nenhum",
        "estado": "aberta",
    }
    args[campo] = valor
    with pytest.raises(ToolError) as erro:
        await cliente.call_tool("adicionar_ideia", args)
    assert motivo in str(erro.value)
    assert not (palacio / "ideias/ideias.md").exists()
