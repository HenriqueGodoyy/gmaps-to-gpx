#!/usr/bin/env python3
"""
maps2gpx — transforma um link de rota do Google Maps em arquivo GPX (pro Garmin).

Como funciona:
  1. Abre o link num Chromium headless (Playwright) — aceita link curto
     (maps.app.goo.gl), link /maps/dir/... ou o <iframe> de "incorporar mapa".
  2. Escuta a resposta interna /maps/preview/directions que o Google Maps
     carrega pra desenhar a rota.
  3. Decodifica o traçado (lat/lng em delta * 1e7) e escreve o GPX.

Uso:
  python maps2gpx.py "https://maps.app.goo.gl/XXXX"
  python maps2gpx.py "https://maps.app.goo.gl/XXXX" -o rota.gpx --rota 1
  python maps2gpx.py '<iframe src="https://www.google.com/maps/embed?pb=...">'
"""
from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
import urllib.parse
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path
from xml.sax.saxutils import escape

MODOS_EMBED = {"0": "carro", "1": "bike", "2": "a pé", "3": "transporte"}
TIPO_GPX = {"0": "driving", "1": "cycling", "2": "walking", "3": "transit"}


# ----------------------------------------------------------------------------
# Entrada: normaliza o que o usuário colou
# ----------------------------------------------------------------------------
def extrair_url(entrada: str) -> str:
    """Aceita URL pura ou o HTML do <iframe> e devolve a URL."""
    entrada = entrada.strip()
    m = re.search(r'src="([^"]+)"', entrada)
    if m:
        entrada = html.unescape(m.group(1))
    if not entrada.startswith("http"):
        entrada = "https://" + entrada
    return entrada


def embed_para_dir(url: str) -> str:
    """
    Converte URL de embed (google.com/maps/embed?pb=...) em URL /maps/dir/,
    que é a que carrega a rota completa. No pb do embed cada ponto vem como
    !3m2!1d<lat>!2d<lng> e o modo como !3e<n>.
    """
    pb = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("pb", [""])[0])
    pontos = re.findall(r"!3m2!1d(-?\d+\.\d+)!2d(-?\d+\.\d+)", pb)
    if len(pontos) < 2:
        raise ValueError("Não achei origem/destino no link de embed.")
    modo = (re.search(r"!3e(\d)", pb) or [None, "0"])[1]
    caminho = "/".join(f"{lat},{lng}" for lat, lng in pontos)
    return f"https://www.google.com/maps/dir/{caminho}/data=!4m2!4m1!3e{modo}"


def modo_da_url(url: str) -> str:
    m = re.search(r"!3e(\d)", urllib.parse.unquote(url))
    return m.group(1) if m else "0"


# ----------------------------------------------------------------------------
# Parsing da resposta do Google
# ----------------------------------------------------------------------------
@dataclass
class Rota:
    pontos: list[tuple[float, float]]
    elevacao: list[float] | None

    @property
    def distancia_m(self) -> float:
        d = 0.0
        for (la1, lo1), (la2, lo2) in zip(self.pontos, self.pontos[1:]):
            p1, p2 = math.radians(la1), math.radians(la2)
            h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lo2 - lo1) / 2) ** 2
            d += 2 * 6371000 * math.asin(math.sqrt(h))
        return d


def _eh_lista_int(x) -> bool:
    return isinstance(x, list) and len(x) >= 2 and all(isinstance(v, int) for v in x)


def extrair_rotas(texto: str) -> list[Rota]:
    """
    Procura no JSON blocos [lats_delta, lngs_delta, ?, ?, elev_delta] — listas de
    inteiros do mesmo tamanho, onde o 1º valor é a coordenada absoluta * 1e7 e
    os seguintes são deltas. Cada bloco desses é uma rota (principal + alternativas).
    """
    if texto.startswith(")]}'"):
        texto = texto[4:]
    dados = json.loads(texto)
    rotas: list[Rota] = []
    vistos: set[int] = set()

    def walk(x):
        if not isinstance(x, list):
            return
        if (
            len(x) >= 2 and _eh_lista_int(x[0]) and _eh_lista_int(x[1])
            and len(x[0]) == len(x[1]) and len(x[0]) >= 5
            and abs(x[0][0]) <= 90e7 and abs(x[1][0]) <= 180e7
            and abs(x[0][0]) > 1e5  # coordenada absoluta, não delta
            and id(x) not in vistos
        ):
            vistos.add(id(x))
            lats = [v / 1e7 for v in accumulate(x[0])]
            lngs = [v / 1e7 for v in accumulate(x[1])]
            elev = None
            if len(x) > 4 and _eh_lista_int(x[4]) and len(x[4]) == len(x[0]):
                elev = [v / 100 for v in accumulate(x[4])]  # vem em centímetros
            rotas.append(Rota(list(zip(lats, lngs)), elev))
            return
        for e in x:
            walk(e)

    walk(dados)
    return rotas


# ----------------------------------------------------------------------------
# Navegador
# ----------------------------------------------------------------------------
BOTOES_RECUSAR = re.compile(
    r"^(Reject all|Rejeitar tudo|Recusar tudo|Alles afwijzen|Tout refuser|Alle ablehnen|Rechazar todo)$", re.I
)


def baixar_resposta(url: str, mostrar: bool = False, timeout_s: int = 45) -> tuple[str, str]:
    """Abre a URL e devolve (texto da resposta de directions, url final)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("Falta o Playwright. Rode:  pip install playwright  &&  playwright install chromium")

    capturadas: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not mostrar)
        page = browser.new_context(locale="pt-BR").new_page()

        def on_response(resp):
            if "/maps/preview/directions" in resp.url:
                try:
                    capturadas.append(resp.text())
                except Exception:
                    pass

        page.on("response", on_response)
        page.goto(url, wait_until="domcontentloaded")

        # Tela de cookies do Google (comum na Europa): recusa os não essenciais.
        if "consent.google" in page.url:
            page.get_by_role("button", name=BOTOES_RECUSAR).first.click()
            page.wait_for_url(re.compile(r"google\.[^/]+/maps"), timeout=timeout_s * 1000)

        for _ in range(timeout_s * 2):
            if capturadas:
                break
            page.wait_for_timeout(500)
        url_final = page.url
        browser.close()

    if not capturadas:
        raise RuntimeError("O Google Maps não carregou nenhuma rota. Confere se o link é de rotas (com origem e destino).")
    return capturadas[-1], url_final


# ----------------------------------------------------------------------------
# GPX
# ----------------------------------------------------------------------------
def nome_da_url(url: str) -> str:
    m = re.search(r"/maps/dir/([^/@]+)/([^/@]+)", url)
    if not m:
        return "Rota Google Maps"
    a, b = (urllib.parse.unquote_plus(s).split(",")[0] for s in m.groups())
    return f"{a} - {b}"


def escrever_gpx(rota: Rota, nome: str, tipo: str, destino: Path) -> None:
    linhas = []
    for i, (lat, lng) in enumerate(rota.pontos):
        ele = f"<ele>{rota.elevacao[i]:.1f}</ele>" if rota.elevacao else ""
        linhas.append(f'      <trkpt lat="{lat:.7f}" lon="{lng:.7f}">{ele}</trkpt>')
    nome = escape(nome)
    destino.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="maps2gpx" xmlns="http://www.topografix.com/GPX/1/1">
  <metadata><name>{nome}</name></metadata>
  <trk>
    <name>{nome}</name>
    <type>{tipo}</type>
    <trkseg>
{chr(10).join(linhas)}
    </trkseg>
  </trk>
</gpx>
""",
        encoding="utf-8",
    )


def nome_arquivo(nome: str) -> str:
    base = re.sub(r"[^\w\- ]+", "", nome, flags=re.UNICODE).strip().replace(" ", "")
    return (base or "rota") + ".gpx"


# ----------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Link de rota do Google Maps -> GPX")
    ap.add_argument("link", nargs="?", help="link do Google Maps (curto, /dir/ ou iframe de embed)")
    ap.add_argument("-o", "--saida", help="arquivo .gpx de saída")
    ap.add_argument("-r", "--rota", type=int, default=0, help="qual rota usar quando o Google sugere várias (0 = principal)")
    ap.add_argument("--mostrar", action="store_true", help="abre o navegador visível (debug)")
    args = ap.parse_args()

    link = args.link or input("Cola o link da rota do Google Maps: ")
    url = extrair_url(link)
    if "/maps/embed" in url:
        url = embed_para_dir(url)

    print("Abrindo o Google Maps...")
    texto, url_final = baixar_resposta(url, mostrar=args.mostrar)
    rotas = extrair_rotas(texto)
    if not rotas:
        sys.exit("Não consegui achar o traçado na resposta do Google (o formato pode ter mudado).")

    for i, r in enumerate(rotas):
        print(f"  rota {i}: {r.distancia_m / 1000:.1f} km, {len(r.pontos)} pontos" + ("  <- escolhida" if i == args.rota else ""))
    if args.rota >= len(rotas):
        sys.exit(f"Só existem {len(rotas)} rota(s).")

    modo = modo_da_url(url_final)
    nome = nome_da_url(url_final)
    saida = Path(args.saida or nome_arquivo(nome))
    escrever_gpx(rotas[args.rota], nome, TIPO_GPX.get(modo, "cycling"), saida)
    print(f"Pronto: {saida.resolve()}  ({MODOS_EMBED.get(modo, '?')})")


if __name__ == "__main__":
    main()
