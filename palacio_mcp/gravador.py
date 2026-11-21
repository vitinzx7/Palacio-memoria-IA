"""Gravador do palácio: só acrescenta, e só em três lugares:
projetos/<nome>/diario.md, projetos/<nome>/relatos.md e estudo/<tema>/notas.md.

O arquivo é aberto com O_APPEND, o mesmo modo do 'a' do Python. Com ele o
sistema operacional manda toda escrita para o fim do arquivo: nem um seek
para o início consegue sobrescrever entrada antiga.

Uso pelo terminal (/registrar), com o texto pela entrada padrão:
    python -m palacio_mcp.gravador <projeto>
"""

import os
import stat
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, get_args

from . import config, segredos
from .acervo import NOME_DE_PASTA, AcessoNegado, em_conversas

NOME_PROJETO = NOME_DE_PASTA
LIMITE_TEXTO = 4000
# Nota de estudo junta a explicação inteira de uma sessão; entrada de diário é curta.
LIMITE_ESTUDO = 12000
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


FLAGS_ACRESCIMO = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC


def validar_nome(nome: str, destino: Destino) -> None:
    if not isinstance(nome, str) or not NOME_DE_PASTA.fullmatch(nome):
        exemplo = "palacio" if destino.sala == "projetos" else "linux-logs"
        raise AcessoNegado(
            f"nome de {destino.rotulo} inválido: use só letras minúsculas, números e hífen,"
            f" começando por letra ou número (ex.: {exemplo})"
        )


def validar_projeto(projeto: str) -> None:
    validar_nome(projeto, DIARIO)


def validar_texto(texto: str, limite: int = LIMITE_TEXTO) -> str:
    """Devolve o texto pronto para gravar, ou levanta AcessoNegado."""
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
    if any(linha.lstrip().startswith("#") for linha in texto.splitlines()):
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


def abrir_para_acrescimo(caminho: Path) -> int:
    """Descritor do arquivo aberto só para acréscimo."""
    try:
        fd = os.open(caminho, FLAGS_ACRESCIMO, 0o644)
    except OSError:
        raise AcessoNegado(f"não foi possível abrir {caminho.name}") from None
    info = os.fstat(fd)
    # Link físico (st_nlink > 1) também levaria a escrita para outro arquivo.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise AcessoNegado(f"{caminho.name} precisa ser um arquivo comum, sem link")
    return fd


def _termina_com_quebra(caminho: Path, tamanho: int) -> bool:
    fd = os.open(caminho, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return os.pread(fd, 1, tamanho - 1) == b"\n"
    finally:
        os.close(fd)


def _escrever_tudo(fd: int, dados: bytes) -> None:
    while dados:
        dados = dados[os.write(fd, dados) :]


def _acrescentar(
    raiz: Path, destino: Destino, nome: str, texto: str, origem: Origem, agora: datetime | None
) -> tuple[str, bool]:
    """Acrescenta uma entrada no fim do arquivo. Devolve o cabeçalho gravado
    e se o arquivo era novo."""
    if origem not in destino.origens:
        raise ValueError(f"origem precisa ser uma de: {', '.join(destino.origens)}")
    texto = validar_texto(texto, destino.limite)

    # Confere antes de criar a pasta (para não criar nada fora do lugar) e de
    # novo depois.
    caminho = caminho_conferido(raiz, destino, nome)
    try:
        caminho.parent.mkdir(exist_ok=True)
    except OSError:
        raise AcessoNegado(f"não foi possível criar a pasta do {destino.rotulo}") from None
    caminho = caminho_conferido(raiz, destino, nome)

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




def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("uso: python -m palacio_mcp.gravador <projeto>  (texto pela entrada padrão)", file=sys.stderr)
        return 2
    projeto = argv[0]
    try:
        raiz = config.carregar_palacio_dir(config.ler_ambiente())
        cabecalho = acrescentar(raiz, projeto, sys.stdin.read(), "terminal")
    except (AcessoNegado, ValueError) as erro:
        print(f"recusado: {erro}", file=sys.stderr)
        return 1
    print(f"gravado no fim de projetos/{projeto}/diario.md: {cabecalho}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
