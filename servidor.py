#!/usr/bin/env python3
"""
Página do maps2gpx: cola o link do Google Maps, confere no mapa e baixa o GPX.

  python servidor.py                  abre http://localhost:8000 no navegador
  python servidor.py --porta 9000
  python servidor.py --host 0.0.0.0   deixa o celular na mesma rede acessar

`app` é WSGI puro. Pra hospedar, qualquer servidor desse tipo serve, por exemplo
`gunicorn servidor:app` (veja antes a parte de limites de uso no README).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import socket
import socketserver
import sys
import webbrowser
from pathlib import Path
from wsgiref.simple_server import WSGIServer, make_server

import maps2gpx

PASTA = Path(__file__).resolve().parent / "web"
# Lista fechada: nenhum outro arquivo do computador sai por aqui
ARQUIVOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/estilo.css": ("estilo.css", "text/css; charset=utf-8"),
    "/relevo.svg": ("relevo.svg", "image/svg+xml"),
}
MAX_CORPO = 20_000  # bytes; um link com muitas paradas não passa de uns 3 mil
MAX_PASSAGENS = 20

SEGURANCA = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Content-Security-Policy", "; ".join([
        "default-src 'self'",
        "script-src 'self' https://unpkg.com",
        "style-src 'self' https://unpkg.com",
        "img-src 'self' data: https://tile.openstreetmap.org https://unpkg.com",
    ])),
]


# ----------------------------------------------------------------------------
# API
# ----------------------------------------------------------------------------
def _ler_pedido(corpo: bytes) -> tuple[str, str | None, list[tuple[float, float]]]:
    """Valida o JSON que chegou."""
    pedido = json.loads(corpo)
    if not isinstance(pedido, dict) or not isinstance(pedido.get("link"), str):
        raise ValueError("faltou o link")
    modo = pedido.get("modo")
    if modo is not None and modo not in maps2gpx.MODOS:
        raise ValueError("modo desconhecido")
    passagens = [(float(lat), float(lng)) for lat, lng in pedido.get("passagens") or []]
    if len(passagens) > MAX_PASSAGENS:
        raise ValueError("pontos demais")
    return pedido["link"], modo, passagens


def _para_json(resultado: maps2gpx.Resultado) -> dict:
    modo = maps2gpx.MODOS[resultado.modo]
    return {
        "nome": resultado.nome,
        "arquivo": maps2gpx.nome_arquivo(resultado.nome),
        "modo": resultado.modo,
        "avisos": resultado.avisos,
        "paradas": [{"nome": p.nome, "lat": p.lat, "lng": p.lng, "passagem": p.passagem} for p in resultado.paradas],
        "rotas": [
            {
                "distancia": round(r.distancia_m),
                "subida": round(r.subida_m),
                "descida": round(r.descida_m),
                "duracao": round(r.duracao_s),
                # [lat, lng, altitude ou null, metros desde a partida]
                "pontos": [
                    [round(lat, 6), round(lng, 6), round(r.elevacao[i], 1) if r.elevacao else None, round(r.distancias[i])]
                    for i, (lat, lng) in enumerate(r.pontos)
                ],
                "gpx": maps2gpx.gerar_gpx(r, resultado.nome, modo.tipo_gpx),
            }
            for r in resultado.rotas
        ],
    }


def _api_rota(environ) -> tuple[str, dict]:
    try:
        tamanho = max(0, int(environ.get("CONTENT_LENGTH") or 0))
        if tamanho > MAX_CORPO:
            return "413 Content Too Large", {"erro": "Esse texto é grande demais pra ser um link."}
        link, modo, passagens = _ler_pedido(environ["wsgi.input"].read(tamanho))
    except (ValueError, TypeError, OverflowError, RecursionError):
        return "400 Bad Request", {"erro": "Pedido em formato inválido."}
    try:
        return "200 OK", _para_json(maps2gpx.converter(link, modo, passagens))
    except maps2gpx.ServicoFora as e:
        return "502 Bad Gateway", {"erro": str(e)}
    except maps2gpx.ErroDeRota as e:
        return "422 Unprocessable Content", {"erro": str(e)}


def app(environ, start_response):
    metodo, caminho = environ["REQUEST_METHOD"], environ.get("PATH_INFO") or "/"
    if caminho == "/api/rota" and metodo == "POST":
        situacao, dados = _api_rota(environ)
        corpo, tipo = json.dumps(dados, ensure_ascii=False).encode(), "application/json; charset=utf-8"
    elif caminho in ARQUIVOS and metodo in ("GET", "HEAD"):
        nome, tipo = ARQUIVOS[caminho]
        situacao, corpo = "200 OK", (PASTA / nome).read_bytes()
    else:
        situacao, corpo, tipo = "404 Not Found", "Página não encontrada.".encode(), "text/plain; charset=utf-8"

    cabecalhos = [("Content-Type", tipo), ("Cache-Control", "no-cache"), ("Vary", "Accept-Encoding"), *SEGURANCA]
    if len(corpo) > 1000 and "gzip" in environ.get("HTTP_ACCEPT_ENCODING", ""):
        corpo = gzip.compress(corpo, 6)
        cabecalhos.append(("Content-Encoding", "gzip"))
    cabecalhos.append(("Content-Length", str(len(corpo))))
    start_response(situacao, cabecalhos)
    return [b"" if metodo == "HEAD" else corpo]


# ----------------------------------------------------------------------------
# Rodar no próprio computador
# ----------------------------------------------------------------------------
class Servidor(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # no Windows, ligado deixaria dois servidores na mesma porta


def _ip_na_rede() -> str:
    """Conectar um socket UDP não manda nada: só faz o sistema escolher a placa de rede."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return socket.gethostname()


def main() -> None:
    ap = argparse.ArgumentParser(description="Página do maps2gpx")
    ap.add_argument("--porta", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 libera pra outros aparelhos da rede")
    ap.add_argument("--sem-abrir", action="store_true", help="não abre o navegador sozinho")
    args = ap.parse_args()

    try:
        servidor = make_server(args.host, args.porta, app, server_class=Servidor)
    except OSError:
        sys.exit(f"A porta {args.porta} já está em uso. Tente: python servidor.py --porta {args.porta + 1}")

    endereco = f"http://localhost:{args.porta}"
    print(f"maps2gpx rodando em {endereco}  (Ctrl+C pra fechar)", flush=True)
    if args.host == "0.0.0.0":
        print(f"No celular, na mesma rede: http://{_ip_na_rede()}:{args.porta}", flush=True)
    if not args.sem_abrir:
        webbrowser.open(endereco)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
