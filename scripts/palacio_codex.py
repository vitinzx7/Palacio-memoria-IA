#!/usr/bin/env python3
"""Cliente independente: copie este arquivo para o repo que consultará o Palácio."""

import argparse
import os
import ssl
import sys
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

LIMITE_RESPOSTA = 256 * 1024


class FalhaDeConsulta(Exception):
    pass


class SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def consultar(operacao: str, caminho: str | None = None) -> str:
    base = os.environ.get("PALACIO_CODEX_URL", "").rstrip("/")
    token = os.environ.get("PALACIO_CODEX_TOKEN", "")
    if not base or not token:
        raise FalhaDeConsulta("memória não consultada: falta configurar URL ou token")
    try:
        url = urlsplit(base)
        if (
            not url.hostname or url.username is not None or url.password is not None
            or url.path or url.query or url.fragment
            or url.scheme not in ("https", "http")
            or (url.scheme == "http" and url.hostname not in ("127.0.0.1", "localhost", "::1"))
            or not token.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in token)
            or len(token) > 1024 or url.port == 0
        ):
            raise ValueError
    except ValueError:
        raise FalhaDeConsulta("memória não consultada: configuração inválida") from None
    if operacao == "indice" and caminho is None:
        destino = base + "/codex/indice"
    elif operacao == "arquivo" and caminho:
        destino = base + "/codex/arquivo?" + urlencode({"caminho": caminho})
    else:
        raise FalhaDeConsulta("consulta inválida")
    try:
        # ProxyHandler e contexto SSL preservam proxy/CA do ambiente. O token
        # pode ser um placeholder substituído pelo proxy; não validar seu formato.
        opener = build_opener(ProxyHandler(), HTTPSHandler(context=ssl.create_default_context()), SemRedirecionamento())
        pedido = Request(destino, headers={"Authorization": "Bearer " + token, "Accept": "text/plain"})
        with opener.open(pedido, timeout=15) as resposta:
            if resposta.status != 200 or resposta.headers.get_content_type() != "text/plain":
                raise FalhaDeConsulta("memória não consultada: resposta inesperada")
            dados = resposta.read(LIMITE_RESPOSTA + 1)
            if len(dados) > LIMITE_RESPOSTA:
                raise FalhaDeConsulta("memória não consultada: resposta acima do limite")
            return dados.decode("utf-8")
    except HTTPError as erro:
        status = erro.code
        erro.close()
        raise FalhaDeConsulta(f"memória não consultada: HTTP {status}") from None
    except (URLError, OSError, UnicodeError, ValueError):
        raise FalhaDeConsulta("memória não consultada: conexão ou resposta inválida") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Consulta de leitura ao Palácio")
    comandos = parser.add_subparsers(dest="operacao", required=True)
    comandos.add_parser("indice")
    comandos.add_parser("arquivo").add_argument("caminho")
    args = parser.parse_args(argv)
    try:
        texto = consultar(args.operacao, getattr(args, "caminho", None))
    except FalhaDeConsulta as erro:
        print(str(erro), file=sys.stderr)
        return 1
    # A CLI não deixa sequências do arquivo agirem no terminal (ANSI/OSC/etc.).
    seguro = "".join(
        f"\\u{ord(c):04x}" if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf") else c
        for c in texto
    )
    sys.stdout.write(seguro)
    return 0


if __name__ == "__main__":
    sys.exit(main())
