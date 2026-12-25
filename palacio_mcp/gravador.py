"""Gravador do palácio: só acrescenta, e só em quatro lugares:
projetos/<nome>/diario.md, projetos/<nome>/relatos.md, estudo/<tema>/notas.md
e ideias/ideias.md. Pelo terminal, também cria arquivo do zero em projetos/ e estudo/.

O arquivo é aberto com O_APPEND, o mesmo modo do 'a' do Python. Com ele o
sistema operacional manda toda escrita para o fim do arquivo: nem um seek
para o início consegue sobrescrever entrada antiga.

Toda tentativa deixa uma linha no contador de uso, e sem essa linha nada é escrito.

Uso pelo terminal (/registrar), com o texto pela entrada padrão:
    python -m palacio_mcp.gravador <projeto>
    python -m palacio_mcp.gravador --novo projetos/<nome>/contexto.md
"""

import fcntl
import os
import re
import stat
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, get_args

from . import config, segredos
from .acervo import NOME_DE_PASTA, AcessoNegado, em_conversas
from .contador import Contador, FalhaNoContador

NOME_PROJETO = NOME_DE_PASTA
LIMITE_TEXTO = 8000
# Nota de estudo junta a explicação inteira de uma sessão; entrada de diário é mais curta.
LIMITE_ESTUDO = 12000
# Contexto e resumo contam o assunto inteiro, não uma sessão.
LIMITE_NOVO = 50000
Origem = Literal["terminal", "claude-web", "gpt", "codex-web"]
ORIGENS: tuple[str, ...] = get_args(Origem)


@dataclass(frozen=True)
class Destino:
    """Onde uma entrada pode cair: <sala>/<nome>/<arquivo>."""

    sala: str
    arquivo: str
    titulo: str  # primeira linha do arquivo novo: "# <titulo>: <nome>"
    rotulo: str  # como o nome aparece nas mensagens: projeto ou tema
    limite: int
    origens: tuple[str, ...] = ORIGENS  # quem pode gravar aqui
    aviso: str = ""  # vai no fim de todo cabeçalho de entrada, posto pelo gravador

    def relativo(self, nome: str) -> str:
        """O caminho no acervo, mesmo com nome inválido: o contador anota o que foi pedido."""
        return f"{self.sala}/{nome}/{self.arquivo}"


DIARIO = Destino("projetos", "diario.md", "Diário", "projeto", LIMITE_TEXTO)
ESTUDO = Destino("estudo", "notas.md", "Estudo", "tema", LIMITE_ESTUDO)
# Relato de conversa feito pelo agente do navegador. A cópia exata só existe no
# terminal, em conversas/; por isso só as portas web gravam aqui, e o aviso
# vem do código: o que o modelo escreve no texto é conselho, não garantia.
AVISO_RELATO = "relato do agente, não é transcrição"
RELATO = Destino(
    "projetos", "relatos.md", "Relatos", "projeto", LIMITE_TEXTO,
    origens=("claude-web", "gpt"), aviso=AVISO_RELATO,
)

# Arquivo criado do zero: sala, pasta e nome do arquivo. A pasta passa por validar_nome.
CAMINHO_NOVO = re.compile(r"(projetos|estudo)/([^/]+)/([a-z0-9][a-z0-9-]{0,63}\.md)")
JA_EXISTE = "esse arquivo já existe: a alteração é feita direto nele e não entra no contador"

# Sala de ideias: arquivo único, sem subpasta por nome.
IDEIAS = "ideias/ideias.md"
LIMITE_IDEIA = 2000
ESTADOS_IDEIA = frozenset({"aberta", "feita", "descartada"})


def validar_estado_ideia(estado: str) -> str:
    """Valida o estado da ideia."""
    if not isinstance(estado, str):
        raise AcessoNegado("estado precisa ser texto")
    estado = estado.strip()
    if estado in ESTADOS_IDEIA:
        return estado
    # "virou projeto <nome>" — o nome segue a mesma regex de pasta (só minúsculas, números e hífen).
    prefixo = "virou projeto "
    if estado.startswith(prefixo) and NOME_DE_PASTA.fullmatch(estado[len(prefixo):]):
        return estado
    raise AcessoNegado(
        "estado inválido: use aberta, feita, descartada ou 'virou projeto <nome>'"
    )

# 'a' do Python = O_WRONLY | O_CREAT | O_APPEND. O_NOFOLLOW soma a recusa de
# diario.md que seja link simbólico: open(..., "a") seguiria o link (até
# eu/mestre.md, por exemplo).
FLAGS_ACRESCIMO = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
# O_EXCL: se o arquivo já existe, o sistema recusa em vez de abrir. Criar nunca sobrescreve.
FLAGS_NOVO = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def validar_nome(nome: str, destino: Destino) -> None:
    if not isinstance(nome, str) or not NOME_DE_PASTA.fullmatch(nome):
        exemplo = "palacio" if destino.sala == "projetos" else "linux-logs"
        raise AcessoNegado(
            f"nome de {destino.rotulo} inválido: use só letras minúsculas, números e hífen,"
            f" começando por letra ou número (ex.: {exemplo})"
        )


def validar_projeto(projeto: str) -> None:
    validar_nome(projeto, DIARIO)


def validar_texto(texto: str, limite: int = LIMITE_TEXTO, titulos: bool = False) -> str:
    """Devolve o texto pronto para gravar, ou levanta AcessoNegado. Com titulos,
    aceita linha começando com #: arquivo novo não tem cabeçalho de entrada para forjar."""
    texto = texto.replace("\r\n", "\n").strip()
    if not texto:
        raise AcessoNegado("texto vazio")
    if len(texto) > limite:
        raise AcessoNegado(f"texto longo demais: o limite é {limite} caracteres")
    # Caractere de controle (ex.: escape ANSI) ou invisível (ex.: espaço de
    # largura zero, que também serviria para quebrar um token e fugir do filtro).
    if any(c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf") for c in texto):
        raise AcessoNegado("texto com caractere de controle ou invisível")
    # O cabeçalho "## data [origem]" é do gravador; o texto não pode forjar um.
    if not titulos and any(linha.lstrip().startswith("#") for linha in texto.splitlines()):
        raise AcessoNegado("linha começando com #: o cabeçalho da entrada é posto pelo gravador")
    achados = segredos.encontrar(texto)
    if achados:
        raise AcessoNegado(
            "texto recusado inteiro, parece conter segredo: "
            + ", ".join(achados)
            + ". Tire o segredo e tente de novo."
        )
    return texto


def caminho_conferido(raiz: Path, destino: Destino, nome: str) -> Path:
    """Caminho de <sala>/<nome>/<arquivo>, conferido pelo caminho real."""
    validar_nome(nome, destino)
    try:
        raiz_real = raiz.resolve(strict=True)
        esperado = raiz_real / destino.sala / nome / destino.arquivo
        real = esperado.resolve()
    except (OSError, RuntimeError):
        raise AcessoNegado("caminho inválido") from None

    if not real.is_relative_to(raiz_real):
        raise AcessoNegado("caminho fora do palácio")
    partes = real.relative_to(raiz_real).parts
    if partes[:1] in (("eu",), ("padroes",)) or em_conversas(partes):
        raise AcessoNegado("nada é gravado em eu/, padroes/ nem conversas/")
    if real != esperado:
        raise AcessoNegado(
            f"precisa ser um arquivo comum em {destino.sala}/<{destino.rotulo}>/{destino.arquivo},"
            " sem link simbólico"
        )
    return esperado


def caminho_do_diario(raiz: Path, projeto: str) -> Path:
    return caminho_conferido(raiz, DIARIO, projeto)


def _criar_pasta(raiz: Path, destino: Destino, nome: str, caminho: Path) -> Path:
    """Cria a pasta se faltar e confere o caminho de novo, porque ela pode ter mudado."""
    try:
        caminho.parent.mkdir(exist_ok=True)
    except OSError:
        raise AcessoNegado(f"não foi possível criar a pasta do {destino.rotulo}") from None
    return caminho_conferido(raiz, destino, nome)


def abrir_para_acrescimo(caminho: Path) -> int:
    """Descritor do arquivo aberto só para acréscimo, já trancado."""
    try:
        fd = os.open(caminho, FLAGS_ACRESCIMO, 0o644)
    except OSError:
        raise AcessoNegado(f"não foi possível abrir {caminho.name}") from None
    try:
        info = os.fstat(fd)
        # Link físico (st_nlink > 1) também levaria a escrita para outro arquivo.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise AcessoNegado(f"{caminho.name} precisa ser um arquivo comum, sem link")
        # O servidor e o gravador do terminal são processos diferentes. Sem um esperar
        # o outro, desfazer uma gravação que falhou apagaria a entrada do vizinho.
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _termina_com_quebra(caminho: Path, tamanho: int) -> bool:
    fd = os.open(caminho, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return os.pread(fd, 1, tamanho - 1) == b"\n"
    finally:
        os.close(fd)


def _escrever_tudo(fd: int, dados: bytes) -> None:
    """Se parar no meio, o arquivo volta ao tamanho de antes: some só o pedaço desta gravação."""
    tamanho = os.fstat(fd).st_size
    try:
        while dados:
            dados = dados[os.write(fd, dados) :]
    except BaseException:  # também o Ctrl+C de quem grava pelo terminal
        os.ftruncate(fd, tamanho)
        raise


def _acrescentar(
    raiz: Path, destino: Destino, nome: str, texto: str, origem: Origem, agora: datetime | None
) -> tuple[str, bool]:
    """Acrescenta uma entrada no fim do arquivo. Devolve o cabeçalho gravado
    e se o arquivo era novo."""
    if origem not in destino.origens:
        raise ValueError(f"origem precisa ser uma de: {', '.join(destino.origens)}")
    with Contador().operacao(origem, "gravar", destino.relativo(nome)) as op:
        texto = validar_texto(texto, destino.limite)

        # Confere antes de criar a pasta (para não criar nada fora do lugar) e de
        # novo depois.
        caminho = caminho_conferido(raiz, destino, nome)
        op.aceitar(texto)  # sem a linha no contador, o acervo não muda
        caminho = _criar_pasta(raiz, destino, nome, caminho)

        cabecalho = f"## {(agora or datetime.now()):%Y-%m-%d %H:%M} [{origem}]"
        if destino.aviso:
            cabecalho += f" {destino.aviso}"
        fd = abrir_para_acrescimo(caminho)
        try:
            tamanho = os.fstat(fd).st_size
            if tamanho == 0:
                prefixo = f"# {destino.titulo}: {nome}\n\n"
            elif _termina_com_quebra(caminho, tamanho):
                prefixo = "\n"
            else:
                prefixo = "\n\n"
            _escrever_tudo(fd, f"{prefixo}{cabecalho}\n{texto}\n".encode("utf-8"))
        finally:
            os.close(fd)
        return cabecalho, tamanho == 0


def acrescentar(
    raiz: Path, projeto: str, texto: str, origem: Origem, agora: datetime | None = None
) -> str:
    """Acrescenta uma entrada no fim do diário e devolve o cabeçalho gravado."""
    return _acrescentar(raiz, DIARIO, projeto, texto, origem, agora)[0]


def acrescentar_ao_estudo(
    raiz: Path, tema: str, texto: str, origem: Origem, agora: datetime | None = None
) -> tuple[str, bool]:
    """Acrescenta no fim de estudo/<tema>/notas.md, criando a pasta se o tema
    for novo. Devolve o cabeçalho gravado e se o tema era novo."""
    return _acrescentar(raiz, ESTUDO, tema, texto, origem, agora)


def acrescentar_relato(
    raiz: Path, projeto: str, texto: str, origem: Origem, agora: datetime | None = None
) -> tuple[str, bool]:
    """Acrescenta um relato de conversa no fim de projetos/<projeto>/relatos.md.
    Só claude-web e gpt gravam aqui. Devolve o cabeçalho gravado e se o
    arquivo era novo."""
    return _acrescentar(raiz, RELATO, projeto, texto, origem, agora)


def _destino_novo(caminho: str) -> tuple[Destino, str]:
    """Separa projetos/<nome>/<arquivo>.md no destino e no nome da pasta."""
    partes = CAMINHO_NOVO.fullmatch(caminho)
    if partes is None:
        raise AcessoNegado(
            "arquivo novo só em projetos/<nome>/<arquivo>.md ou estudo/<tema>/<arquivo>.md,"
            " com o nome do arquivo em letras minúsculas, números e hífen"
        )
    sala, nome, arquivo = partes.groups()
    if (sala, arquivo) in {(d.sala, d.arquivo) for d in (DIARIO, RELATO, ESTUDO)}:
        raise AcessoNegado(f"{arquivo} é feito de entradas com data e origem, não é criado por aqui")
    rotulo = DIARIO.rotulo if sala == DIARIO.sala else ESTUDO.rotulo
    return Destino(sala, arquivo, "", rotulo, LIMITE_NOVO, origens=("terminal",)), nome


def criar(raiz: Path, caminho: str, texto: str) -> int:
    """Cria um arquivo do zero e devolve quantos caracteres ele tem. Só o terminal
    chama: nenhuma ferramenta da web cria arquivo com nome escolhido por ela."""
    with Contador().operacao("terminal", "gravar", caminho) as op:
        destino, nome = _destino_novo(caminho)
        texto = validar_texto(texto, destino.limite, titulos=True)
        alvo = caminho_conferido(raiz, destino, nome)
        if alvo.exists():
            raise AcessoNegado(JA_EXISTE)
        op.aceitar(texto)  # sem a linha no contador, o acervo não muda
        alvo = _criar_pasta(raiz, destino, nome, alvo)
        try:
            fd = os.open(alvo, FLAGS_NOVO, 0o644)
        except FileExistsError:  # outro programa criou depois da conferência
            raise AcessoNegado(JA_EXISTE) from None
        except OSError:
            raise AcessoNegado(f"não foi possível criar {destino.arquivo}") from None
        try:
            _escrever_tudo(fd, f"{texto}\n".encode("utf-8"))
        except BaseException:
            # Sobraria um arquivo vazio, e a próxima tentativa diria que ele já existe.
            os.unlink(alvo)
            raise
        finally:
            os.close(fd)
        return len(texto)


def _validar_campo_ideia(valor: str, campo: str) -> str:
    """Valida um campo individual da ideia: não-vazio e sem quebra de linha."""
    if not isinstance(valor, str):
        raise AcessoNegado(f"campo '{campo}' precisa ser texto")
    valor = valor.strip()
    if not valor:
        raise AcessoNegado(f"campo '{campo}' não pode ser vazio")
    if "\n" in valor or "\r" in valor:
        raise AcessoNegado(f"campo '{campo}' não pode ter quebra de linha")
    return valor


def acrescentar_ideia(
    raiz: Path,
    nome: str,
    ideia: str,
    por_que: str,
    tamanho: str,
    liga_com: str,
    estado: str,
    origem: Origem,
    agora: datetime | None = None,
) -> tuple[str, bool]:
    """Acrescenta uma ideia em ideias/ideias.md (caminho fixo, sem subpasta).
    Devolve o cabeçalho gravado e se o arquivo era novo."""
    if origem not in ORIGENS:
        raise ValueError(f"origem precisa ser uma de: {', '.join(ORIGENS)}")

    with Contador().operacao(origem, "gravar", IDEIAS) as op:
        # Valida cada campo individualmente.
        nome = _validar_campo_ideia(nome, "Nome")
        ideia = _validar_campo_ideia(ideia, "Ideia")
        por_que = _validar_campo_ideia(por_que, "Por que")
        tamanho = _validar_campo_ideia(tamanho, "Tamanho")
        liga_com = _validar_campo_ideia(liga_com, "Liga com")
        estado = validar_estado_ideia(estado)

        # Monta o texto e passa pelo validador (segredos, controle, limite).
        texto = (
            f"- Nome: {nome}\n"
            f"- Ideia: {ideia}\n"
            f"- Por que: {por_que}\n"
            f"- Tamanho: {tamanho}\n"
            f"- Liga com: {liga_com}\n"
            f"- Estado: {estado}"
        )
        texto = validar_texto(texto, LIMITE_IDEIA)

        # Caminho fixo: ideias/ideias.md — sem o nível <nome> do meio.
        try:
            raiz_real = raiz.resolve(strict=True)
            esperado = raiz_real / "ideias" / "ideias.md"
            real = esperado.resolve()
        except (OSError, RuntimeError):
            raise AcessoNegado("caminho inválido") from None

        if not real.is_relative_to(raiz_real):
            raise AcessoNegado("caminho fora do palácio")
        if real != esperado:
            raise AcessoNegado(
                "ideias/ideias.md precisa ser um arquivo comum, sem link simbólico"
            )

        op.aceitar(texto)  # sem a linha no contador, o acervo não muda

        # Cria a pasta ideias/ se não existir, e re-verifica.
        try:
            esperado.parent.mkdir(exist_ok=True)
        except OSError:
            raise AcessoNegado("não foi possível criar a pasta ideias/") from None
        try:
            real = esperado.resolve()
        except (OSError, RuntimeError):
            raise AcessoNegado("caminho inválido") from None
        if not real.is_relative_to(raiz_real) or real != esperado:
            raise AcessoNegado("caminho fora do palácio")

        cabecalho = f"## {(agora or datetime.now()):%Y-%m-%d %H:%M} [{origem}]"
        fd = abrir_para_acrescimo(esperado)
        try:
            tam_arquivo = os.fstat(fd).st_size
            if tam_arquivo == 0:
                prefixo = "# Ideias\n\n"
            elif _termina_com_quebra(esperado, tam_arquivo):
                prefixo = "\n"
            else:
                prefixo = "\n\n"
            _escrever_tudo(fd, f"{prefixo}{cabecalho}\n{texto}\n".encode("utf-8"))
        finally:
            os.close(fd)
        return cabecalho, tam_arquivo == 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    novo = argv[:1] == ["--novo"]
    if len(argv) != (2 if novo else 1):
        print(
            "uso, com o texto pela entrada padrão:\n"
            "  python -m palacio_mcp.gravador <projeto>         acrescenta no diário\n"
            "  python -m palacio_mcp.gravador --novo <caminho>  cria um arquivo do zero",
            file=sys.stderr,
        )
        return 2
    alvo = argv[-1]
    try:
        raiz = config.carregar_palacio_dir(config.ler_ambiente())
        if novo:
            feito = f"criado {alvo}: {criar(raiz, alvo, sys.stdin.read())} caracteres"
        else:
            cabecalho = acrescentar(raiz, alvo, sys.stdin.read(), "terminal")
            feito = f"gravado no fim de projetos/{alvo}/diario.md: {cabecalho}"
    except (AcessoNegado, ValueError) as erro:
        print(f"recusado: {erro}", file=sys.stderr)
        return 1
    except FalhaNoContador as falha:
        print(f"recusado: o contador de uso falhou e nada foi gravado. {falha.detalhe}", file=sys.stderr)
        return 1
    print(feito)
    return 0


if __name__ == "__main__":
    sys.exit(main())
