"""Filtro de segredos por regex (o gitleaks não está instalado).

encontrar() devolve só o nome do tipo de segredo e a linha, nunca o trecho
encontrado, para que nenhuma mensagem ou log repita o segredo.
"""

import re

PADROES = [
    ("token do Palácio", re.compile(r"\bplc_[A-Za-z0-9_-]{43}")),
    ("token do GitHub", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}")),
    ("token do GitHub", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}")),
    ("chave de acesso da AWS", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b")),
    ("chave privada", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("token do Slack", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("chave da Stripe", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("chave de API do Google", re.compile(r"\bAIza[A-Za-z0-9_-]{35}")),
    ("chave de API sk-", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("token JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("token Bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("senha em URL", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s/@]+@")),
]

# senha=..., GITHUB_CLIENT_SECRET=..., token: ... e parecidos.
# A busca começa na palavra suspeita, sem casar o que vem antes, e o *+ não volta
# atrás para tentar de novo. Sem isso, um texto longo sem espaço prende o servidor.
ATRIBUICAO = re.compile(
    r"(?i)(?:pass(?:word|wd)|senha|secret|segredo|token|api[_-]?key|chave"
    r"|credential|credencial)[\w.-]*+\s*+[:=]\s*[\"']?(?P<valor>[^\s\"']+)"
)


def _valor_parece_segredo(valor: str) -> bool:
    # Corta falso positivo de texto comum ("token: nenhum"): exige tamanho e
    # mistura de letra com número, como senha e chave costumam ter.
    return (
        len(valor) >= 8
        and any(c.isdigit() for c in valor)
        and any(c.isalpha() for c in valor)
    )


def encontrar(texto: str) -> list[str]:
    """Lista "tipo (linha N)" para cada segredo encontrado."""
    achados = []
    for numero, linha in enumerate(texto.splitlines(), start=1):
        tipos = [nome for nome, padrao in PADROES if padrao.search(linha)]
        if any(_valor_parece_segredo(m["valor"]) for m in ATRIBUICAO.finditer(linha)):
            tipos.append("senha, token ou chave atribuída")
        achados += [f"{tipo} (linha {numero})" for tipo in dict.fromkeys(tipos)]
    return achados
