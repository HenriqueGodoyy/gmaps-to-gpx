#!/usr/bin/env python3
"""
maps2gpx — transforma um link de rota do Google Maps em arquivo GPX (pro Garmin).

Como funciona:
  1. Lê o link. Paradas, coordenadas, pontos arrastados e modo já vêm escritos
     nele; o link curto (maps.app.goo.gl) só redireciona pro completo.
  2. Pede o traçado ao Valhalla, motor de rotas aberto que usa o OpenStreetMap,
     passando pelos mesmos pontos.
  3. Suaviza a elevação e escreve o GPX.

O traçado é RECALCULADO, então pode sair diferente do que o Google desenha. A
primeira versão lia o traçado pronto da resposta interna /maps/preview/directions,
mas em dezembro de 2026 o Google passou a cifrar essa resposta.

Uso:
  python maps2gpx.py "https://maps.app.goo.gl/XXXX"
  python maps2gpx.py "https://maps.app.goo.gl/XXXX" -o rota.gpx --rota 1
  python maps2gpx.py "https://maps.app.goo.gl/XXXX" --modo pe
  python maps2gpx.py '<iframe src="https://www.google.com/maps/embed?pb=...">'
  python servidor.py     # a mesma coisa, numa página no navegador
"""
from __future__ import annotations

import argparse
import base64
import bisect
import html
import http.client
import json
import math
import os
import re
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import takewhile
from pathlib import Path
from xml.sax.saxutils import escape

# Servidores públicos e gratuitos, mantidos por voluntários e com limite de uso.
# Regras do Nominatim: https://operations.osmfoundation.org/policies/nominatim/
# Pra abrir a página pra muita gente, aponte pra servidores seus (ver README).
VALHALLA = os.environ.get("MAPS2GPX_VALHALLA", "https://valhalla1.openstreetmap.de")
NOMINATIM = os.environ.get("MAPS2GPX_NOMINATIM", "https://nominatim.openstreetmap.org")
AGENTE = os.environ.get("MAPS2GPX_AGENTE", "route-gpx-tool/1.0")

TEMPO_LIMITE = 20  # segundos por pedido
FILA_MAXIMA = 10  # segundos esperando a vez antes de desistir
MAX_PONTOS = 10  # paradas por pedido no Valhalla público


class ErroDeRota(Exception):
    """Problema que dá pra explicar pra quem colou o link."""


class ServicoFora(ErroDeRota):
    """O problema não é o link: um servidor de fora falhou ou está ocupado."""


@dataclass(frozen=True)
class Modo:
    nome: str
    valhalla: str
    tipo_gpx: str
    limite_m: int  # maior distância em linha reta que o Valhalla público aceita por pedido
    opcoes: dict = field(default_factory=dict)


MODOS = {
    # Um pouco mais de ciclovia que o padrão: foi o que mais bateu com rotas de bike do Google.
    # Abaixo de 0.25 começa a trocar estrada boa por atalho com mais subida.
    "bike": Modo("bike", "bicycle", "cycling", 150_000, {"use_roads": 0.25, "use_hills": 0.5}),
    "pe": Modo("a pé", "pedestrian", "walking", 100_000),
    "carro": Modo("carro", "auto", "driving", 1_500_000),
}

# Os três jeitos do Google dizer o modo: !3e1 (link comum), travelmode= e dirflg=
MODOS_GOOGLE = {
    "0": "carro", "driving": "carro", "d": "carro", "two-wheeler": "carro",
    "1": "bike", "bicycling": "bike", "b": "bike",
    "2": "pe", "walking": "pe", "w": "pe",
    "3": "transporte", "transit": "transporte", "r": "transporte",
}


@dataclass
class Parada:
    nome: str
    lat: float | None = None
    lng: float | None = None
    passagem: bool = False  # ponto arrastado no mapa: a rota passa, mas não para
    perto: tuple[float, float] | None = None  # posição aproximada, quando a exata não veio

    @property
    def posicao(self) -> tuple[float, float]:
        return self.lat, self.lng

    @property
    def nome_curto(self) -> str:
        """Sem o resto do endereço, que vem depois de vírgula ou de ' - '."""
        return re.split(r",|\s-\s", self.nome)[0].strip()


@dataclass
class Pedido:
    paradas: list[Parada]
    modo: str | None  # None = o link não diz
    alternativa: int = 0  # qual rota da lista estava escolhida no Google


@dataclass
class Rota:
    pontos: list[tuple[float, float]]
    distancias: list[float]  # metros desde a partida, ponto a ponto
    elevacao: list[float] | None
    duracao_s: float
    subida_m: float = 0.0
    descida_m: float = 0.0

    @property
    def distancia_m(self) -> float:
        return self.distancias[-1]


@dataclass
class Resultado:
    nome: str
    modo: str
    paradas: list[Parada]
    rotas: list[Rota]
    avisos: list[str] = field(default_factory=list)


# ----------------------------------------------------------------------------
# Entrada: do que foi colado até a URL completa
# ----------------------------------------------------------------------------
LINK_GOOGLE = re.compile(
    r"(?<![\w.-])(?:https?://)?((?:[\w-]+\.)*(?:goo\.gl|google\.(?:com?\.)?[a-z]{2,3})[/?][^\s\"<>]+)", re.I
)
LINKS_CURTOS = {"maps.app.goo.gl", "goo.gl"}


def extrair_url(entrada: str) -> str:
    """Acha o link do Google em URL pura, texto com link no meio ou HTML do <iframe>."""
    if "<" in entrada:
        entrada = html.unescape(entrada)
    m = LINK_GOOGLE.search(entrada)
    if not m:
        raise ErroDeRota("Não achei um link do Google Maps aí. Use o botão Compartilhar da rota e cole o link aqui.")
    return "https://" + m.group(1).rstrip(".,;:!?)")


def expandir_link(url: str) -> str:
    """
    Segue o redirecionamento do link curto até o completo. Só abre conexão com
    os endereços de LINKS_CURTOS, porque na página web o link vem de qualquer um.
    """
    for _ in range(5):
        partes = urllib.parse.urlsplit(url)
        if partes.hostname in LINKS_CURTOS:
            url = extrair_url(_redirecionamento(partes))
        elif partes.hostname.startswith("consent."):  # tela de cookies: o link de verdade vem em continue=
            url = extrair_url(urllib.parse.parse_qs(partes.query).get("continue", [""])[0])
        else:
            break
    return url


def _redirecionamento(partes: urllib.parse.SplitResult) -> str:
    conexao = http.client.HTTPSConnection(partes.hostname, timeout=TEMPO_LIMITE)
    try:
        caminho = urllib.parse.quote(partes.path, safe="/%") + (f"?{partes.query}" if partes.query else "")
        conexao.request("GET", caminho, headers={"User-Agent": AGENTE})
        destino = conexao.getresponse().getheader("Location")
    except (OSError, http.client.HTTPException) as e:
        raise ServicoFora("Não consegui abrir o link curto. Confira a internet e tente de novo.") from e
    finally:
        conexao.close()
    if not destino:
        raise ErroDeRota("Esse link curto não existe ou expirou. Copie de novo no Google Maps.")
    return destino


# ----------------------------------------------------------------------------
# Leitura do link completo
# ----------------------------------------------------------------------------
COORDENADA = re.compile(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*")


def _arvore(texto: str) -> list[tuple[int, str, object]]:
    """
    Lê o formato '!4m2!4m1!3e1' do Google. Cada item é !<campo><tipo><valor>; no
    tipo 'm' o valor diz quantos dos itens seguintes ficam dentro dele. Devolve
    (campo, tipo, valor), com a lista de filhos no lugar do valor quando é 'm'.
    """
    itens = re.findall(r"!(\d+)([a-z])([^!]*)", texto)

    def ler(inicio: int, fim: int) -> list:
        filhos, i = [], inicio
        while i < fim:
            campo, tipo, valor = itens[i]
            i += 1
            if tipo == "m":
                dentro = min(i + int(valor or 0), fim)
                filhos.append((int(campo), tipo, ler(i, dentro)))
                i = dentro
            else:
                filhos.append((int(campo), tipo, valor))
        return filhos

    return ler(0, len(itens))


def _campo(no, *caminho: int):
    """Desce na árvore pelos números de campo; None se faltar algum."""
    for numero in caminho:
        if not isinstance(no, list):
            return None
        no = next((valor for campo, _, valor in no if campo == numero), None)
    return no


def _parada(nome: str, lat=None, lng=None, passagem: bool = False) -> Parada:
    nome = nome.strip()
    if lat is None or lng is None:
        m = COORDENADA.fullmatch(nome)
        lat, lng = m.groups() if m else (None, None)
    if lat is None:
        return Parada(nome)
    lat, lng = float(lat), float(lng)
    if not (abs(lat) <= 90 and abs(lng) <= 180):
        raise ErroDeRota(f"O link tem uma coordenada impossível: {lat}, {lng}.")
    return Parada(nome or f"{lat:.5f}, {lng:.5f}", lat, lng, passagem)


S2_IJ = ((0, 1, 3, 2), (0, 2, 3, 1), (3, 2, 0, 1), (3, 1, 0, 2))


def _centro_s2(celula: int) -> tuple[float, float]:
    """
    Posição de uma célula S2 (s2geometry.io), a grade do globo que o Google usa pra
    numerar os lugares: a primeira metade de 0x47c3...:0xb03c... é uma. Em 45 lugares
    públicos, metade ficou a menos de 60 m da posição certa, mas alguns a mais de 5 km.
    """
    face = celula >> 61
    giro, i, j = face & 1, 0, 0
    for desloca in range(59, 0, -2):
        trecho = celula >> desloca & 3
        ij = S2_IJ[giro][trecho]
        i, j = i << 1 | ij >> 1, j << 1 | ij & 1
        giro ^= (1, 0, 0, 3)[trecho]
    s, t = (i + 0.5) / 2**30, (j + 0.5) / 2**30
    u, v = ((4 * k * k - 1) / 3 if k >= 0.5 else (1 - 4 * (1 - k) ** 2) / 3 for k in (s, t))
    x, y, z = ((1, u, v), (-u, 1, v), (-u, -v, 1), (-1, -v, -u), (v, -1, -u), (v, u, -1))[face]
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


def _ler_geocode(parada: Parada, item: str) -> None:
    """
    O link do aplicativo do iPhone traz geocode= com um item em base64 por parada:
    0x15 latitude 0x1d longitude (inteiros * 1e6) 0x29 número do lugar. Quando o
    aplicativo não preenche a coordenada, no lugar dela vem o maior inteiro.
    """
    try:
        dados = base64.urlsafe_b64decode(item + "=" * (-len(item) % 4))
    except ValueError:  # estragado: segue só com o nome
        return
    if parada.lat is not None or len(dados) < 10 or (dados[0], dados[5]) != (0x15, 0x1D):
        return
    lat, lng = struct.unpack_from("<xixi", dados)
    if abs(lat) <= 90e6 and abs(lng) <= 180e6:
        parada.lat, parada.lng = lat / 1e6, lng / 1e6
    elif len(dados) >= 19 and dados[10] == 0x29 and 0 < dados[18] < 0xC0:  # só existem 6 faces
        parada.perto = _centro_s2(*struct.unpack_from("<Q", dados, 11))


def interpretar(url: str) -> Pedido:
    """Tira paradas, modo e rota escolhida de uma URL completa do Google Maps."""
    partes = urllib.parse.urlsplit(url)
    consulta = {k: v[0] for k, v in urllib.parse.parse_qs(partes.query).items()}
    paradas: list[Parada] = []
    modo = alternativa = None

    if "pb" in consulta:  # <iframe>: aqui a latitude vem antes da longitude
        rota = _campo(_arvore(consulta["pb"]), 1, 4) or []
        modo = _campo(rota, 3)
        paradas = [
            _parada(_campo(v, 2) or "", _campo(v, 3, 1), _campo(v, 3, 2))
            for campo, tipo, v in rota if campo == 4 and tipo == "m"
        ]
    elif "destination" in consulta or "daddr" in consulta:  # ?api=1&origin=... e o antigo ?saddr=...
        destinos = re.split(r"\s+to:", consulta.get("destination") or consulta["daddr"])
        meio = [p for p in consulta.get("waypoints", "").split("|") if p]
        origem = consulta.get("origin") or consulta.get("saddr") or ""
        paradas = [_parada(nome) for nome in (origem, *meio, *destinos)]
        itens = consulta.get("geocode", "").split(";")
        if len(itens) == len(paradas):
            for parada, item in zip(paradas, itens):
                _ler_geocode(parada, item)
        modo = consulta.get("travelmode") or consulta.get("mode") or consulta.get("dirflg")
    elif "/maps/dir/" in partes.path:
        pedacos = partes.path.split("/maps/dir/", 1)[1].split("/")
        nomes = list(takewhile(lambda p: not p.startswith(("@", "data=", "am=")), pedacos))
        if len(nomes) == len(pedacos) and nomes[-1] == "":  # barra sobrando no fim
            nomes.pop()
        dados = next((p[5:] for p in pedacos if p.startswith("data=")), "")
        rota = _campo(_arvore(urllib.parse.unquote(dados)), 4, 4) or []
        modo, alternativa = _campo(rota, 3), _campo(rota, 5)
        detalhes = [v for campo, tipo, v in rota if campo == 1 and tipo == "m"]
        if len(detalhes) != len(nomes):
            detalhes = [[]] * len(nomes)
        for nome, detalhe in zip(nomes, detalhes):  # aqui é o contrário: longitude antes
            paradas.append(_parada(urllib.parse.unquote_plus(nome), _campo(detalhe, 2, 2), _campo(detalhe, 2, 1)))
            for campo, tipo, v in detalhe:
                if campo == 3 and tipo == "m" and _campo(v, 1, 2):
                    paradas.append(_parada("", _campo(v, 1, 2), _campo(v, 1, 1), passagem=True))

    if len(paradas) < 2:
        raise ErroDeRota("Esse link não é de uma rota. No Google Maps, abra Rotas com partida e destino e copie o link de lá.")
    if any(not p.nome for p in paradas):
        raise ErroDeRota(
            "O link veio sem a partida ou sem o destino (\"Seu local\" não vai junto). "
            "Escreva o endereço no Google Maps e copie o link de novo."
        )
    return Pedido(paradas, MODOS_GOOGLE.get(modo), int(alternativa or 0))


# ----------------------------------------------------------------------------
# Servidores abertos: Nominatim (nome -> coordenada) e Valhalla (traçado)
# ----------------------------------------------------------------------------
_trava = threading.Lock()
_proxima_vez: dict[str, float] = {}


def _esperar_vez(servidor: str) -> None:
    """No máximo um pedido por segundo pra cada servidor, como pedem as regras de uso."""
    with _trava:
        agora = time.monotonic()
        vez = max(agora, _proxima_vez.get(servidor, 0.0))
        if vez - agora > FILA_MAXIMA:
            raise ServicoFora("Muita gente usando agora. Tente de novo em alguns segundos.")
        _proxima_vez[servidor] = vez + 1.0
    time.sleep(vez - agora)


def _buscar_json(url: str, corpo: str | None = None):
    _esperar_vez(urllib.parse.urlsplit(url).netloc)
    pedido = urllib.request.Request(
        url, data=corpo.encode() if corpo else None,
        headers={"User-Agent": AGENTE, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(pedido, timeout=TEMPO_LIMITE) as resposta:
        return json.load(resposta)


@lru_cache(maxsize=256)
def _geocodificar(texto: str, perto: tuple[float, float] | None = None) -> tuple[float, float, str] | None:
    """Procura um lugar pelo nome. Com `perto`, só vale o que estiver a uns 5 km dali."""
    consulta = {"format": "jsonv2", "accept-language": "pt-BR,pt"}
    if perto:
        lat, lng = perto
        consulta |= {"viewbox": f"{lng - 0.05},{lat - 0.05},{lng + 0.05},{lat + 0.05}", "bounded": 1}

    # O Google escreve "Lugar - Rua - Bairro, Cidade - UF, CEP", e o Nominatim não acha
    # nada se não reconhecer um dos pedaços. Aí tenta só o lugar com a cidade.
    tentativas = [texto]
    pedacos = [p for p in re.split(r"\s*,\s*|\s+-\s+", texto) if re.search(r"[^\d-]", p)]
    if len(pedacos) > 3:
        tentativas.append(", ".join([pedacos[0], *pedacos[-2:]]))
    for tentativa in tentativas:
        try:
            achados = _buscar_json(f"{NOMINATIM}/search?{urllib.parse.urlencode({'q': tentativa, **consulta})}")
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise ServicoFora("O servidor que acha endereços não respondeu. Tente de novo em instantes.") from e
        lugares = [(float(a["lat"]), float(a["lon"]), a["display_name"]) for a in achados]
        if lugares:
            return min(lugares, key=lambda a: distancia(a[:2], perto)) if perto else lugares[0]
    return None


ERROS_VALHALLA = {
    154: "Tem um trecho longo demais pro servidor de rotas (máximo de 150 km de bike, 100 km a pé e 1500 km de carro). "
         "Coloque uma parada no meio do caminho e copie o link de novo.",
    171: "Não tem rua nem caminho perto de um dos pontos desse link.",
    442: "Não existe caminho entre esses pontos nesse modo. Tente outro modo.",
}


@lru_cache(maxsize=64)
def _valhalla(corpo: str) -> dict:
    try:
        return _buscar_json(f"{VALHALLA}/route", corpo)
    except urllib.error.HTTPError as e:
        try:
            with e:
                codigo = json.load(e).get("error_code")
        except (ValueError, AttributeError):
            codigo = None
        if codigo in ERROS_VALHALLA:
            raise ErroDeRota(ERROS_VALHALLA[codigo]) from e
        raise ServicoFora(f"O servidor de rotas recusou o pedido (erro {codigo or e.code}). Tente de novo em instantes.") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ServicoFora("O servidor de rotas não respondeu. Tente de novo em instantes.") from e


# ----------------------------------------------------------------------------
# Traçado e elevação
# ----------------------------------------------------------------------------
PASSO_ELEVACAO = 30  # metros entre as amostras que o Valhalla devolve
ESPACO_MAXIMO = 50  # metros entre pontos do GPX
JANELA = 150  # metros da média móvel da elevação
LIMIAR = 8  # metros: variação menor que isso é ruído do modelo de terreno


def distancia(a: tuple[float, float], b: tuple[float, float]) -> float:
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def _acumular(pontos: list[tuple[float, float]]) -> list[float]:
    total = [0.0]
    for a, b in zip(pontos, pontos[1:]):
        total.append(total[-1] + distancia(a, b))
    return total


def _decodificar(forma: str) -> list[tuple[float, float]]:
    """Traçado do Valhalla: lat/lng em delta * 1e6, no formato 'encoded polyline'."""
    pontos, posicao, i = [], [0, 0], 0
    while i < len(forma):
        for eixo in (0, 1):
            valor = desloca = 0
            while True:
                b = ord(forma[i]) - 63
                i += 1
                valor |= (b & 0x1F) << desloca
                desloca += 5
                if b < 0x20:
                    break
            posicao[eixo] += ~(valor >> 1) if valor & 1 else valor >> 1
        pontos.append((posicao[0] / 1e6, posicao[1] / 1e6))
    return pontos


def _adensar(pontos: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Põe pontos no meio das retas longas; sem eles, um morro no meio da reta some do perfil."""
    saida = pontos[:1]
    for a, b in zip(pontos, pontos[1:]):
        n = math.ceil(distancia(a, b) / ESPACO_MAXIMO)  # 0 quando o ponto é repetido
        saida += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(1, n)]
        if n:
            saida.append(b)
    return saida


def _interpolar(serie: list[float], posicao: float) -> float:
    i = min(int(posicao), len(serie) - 1)
    j = min(i + 1, len(serie) - 1)
    return serie[i] + (serie[j] - serie[i]) * (posicao - i)


def _suavizar(distancias: list[float], elevacao: list[float]) -> list[float]:
    """
    Média da elevação numa janela em volta de cada ponto. O modelo de terreno vem
    de radar e enxerga prédio, árvore e ponte; sem isso uma cidade plana vira serra.
    """
    area = [0.0]  # integral da elevação: a média de qualquer janela vira uma subtração
    for i in range(1, len(distancias)):
        area.append(area[-1] + (distancias[i] - distancias[i - 1]) * (elevacao[i] + elevacao[i - 1]) / 2)

    def area_ate(d: float) -> float:
        i = max(1, min(bisect.bisect_left(distancias, d), len(distancias) - 1))
        largura = d - distancias[i - 1]
        inclinacao = (elevacao[i] - elevacao[i - 1]) / (distancias[i] - distancias[i - 1])
        return area[i - 1] + largura * (elevacao[i - 1] + inclinacao * largura / 2)

    suave = []
    for d in distancias:
        a, b = max(0.0, d - JANELA / 2), min(distancias[-1], d + JANELA / 2)
        suave.append((area_ate(b) - area_ate(a)) / (b - a))
    return suave


def _subida_e_descida(elevacao: list[float]) -> tuple[float, float]:
    """
    Só soma quando a altura se afasta LIMIAR metros da última referência. Perde uns
    metros em cada virada, mas medir de vale a topo soma o ruído inteiro: numa estrada
    em que o Google mostra 286 m de subida, esta conta deu 287 e a outra, 400.
    """
    subida = descida = 0.0
    referencia = elevacao[0]
    for e in elevacao:
        if e - referencia >= LIMIAR:
            subida += e - referencia
            referencia = e
        elif referencia - e >= LIMIAR:
            descida += referencia - e
            referencia = e
    return subida, descida


def _montar_rota(viagens: list[dict]) -> Rota:
    """Emenda as pernas de uma ou mais respostas do Valhalla num traçado só."""
    pontos: list[tuple[float, float]] = []
    elevacao: list[float] = []
    tem_elevacao = True
    for perna in (perna for viagem in viagens for perna in viagem["legs"]):
        novos = _adensar(_decodificar(perna["shape"]))
        amostras = perna.get("elevation") or [None]
        tem_elevacao = tem_elevacao and None not in amostras
        if tem_elevacao:
            alturas = [_interpolar(amostras, d / PASSO_ELEVACAO) for d in _acumular(novos)]
        else:
            alturas = [0.0] * len(novos)
        repetido = 1 if pontos and pontos[-1] == novos[0] else 0
        pontos += novos[repetido:]
        elevacao += alturas[repetido:]

    if len(pontos) < 2:
        raise ErroDeRota("A partida e o destino são o mesmo lugar, então não tem rota pra traçar.")
    rota = Rota(pontos, _acumular(pontos), None, sum(v["summary"]["time"] for v in viagens))
    if tem_elevacao:
        rota.elevacao = _suavizar(rota.distancias, elevacao)
        rota.subida_m, rota.descida_m = _subida_e_descida(rota.elevacao)
    return rota


def _blocos(paradas: list[Parada], limite_m: float) -> list[list[Parada]]:
    """Divide a viagem em pedidos que cabem nos limites do servidor. O fim de um é o começo do outro."""
    blocos, total = [[paradas[0]]], 0.0
    for anterior, parada in zip(paradas, paradas[1:]):
        trecho = distancia(anterior.posicao, parada.posicao)
        if len(blocos[-1]) > 1 and (len(blocos[-1]) == MAX_PONTOS or total + trecho > limite_m):
            blocos.append([anterior])
            total = 0.0
        blocos[-1].append(parada)
        total += trecho
    return blocos


def _encaixar(paradas: list[Parada], ponto: Parada) -> None:
    """Põe um ponto de passagem entre as duas paradas em que ele desvia menos do caminho."""
    def desvio(i: int) -> float:
        a, b = paradas[i - 1].posicao, paradas[i].posicao
        return distancia(a, ponto.posicao) + distancia(ponto.posicao, b) - distancia(a, b)

    paradas.insert(min(range(1, len(paradas)), key=desvio), ponto)


def tracar(paradas: list[Parada], modo: Modo) -> list[Rota]:
    """Devolve a rota principal e, quando são só dois pontos, até duas alternativas."""
    respostas = []
    for bloco in _blocos(paradas, modo.limite_m):
        meio = range(1, len(bloco) - 1)
        respostas.append(_valhalla(json.dumps({
            "locations": [
                {"lat": p.lat, "lon": p.lng, "type": "via" if p.passagem and i in meio else "break"}
                for i, p in enumerate(bloco)
            ],
            "costing": modo.valhalla,
            "costing_options": {modo.valhalla: modo.opcoes},
            "directions_type": "none",
            "elevation_interval": PASSO_ELEVACAO,
            "alternates": 2 if len(paradas) == 2 else 0,
        })))
    rotas = [_montar_rota([r["trip"] for r in respostas])]
    if len(respostas) == 1:
        rotas += [_montar_rota([a["trip"]]) for a in respostas[0].get("alternates", [])]
    return rotas


# ----------------------------------------------------------------------------
# Tudo junto: é isto que o terminal e a página chamam
# ----------------------------------------------------------------------------
def converter(entrada: str, modo: str | None = None, passagens: list[tuple[float, float]] = ()) -> Resultado:
    """`modo` ignora o do link; `passagens` são pontos a mais por onde a rota tem que passar."""
    url = expandir_link(extrair_url(entrada))
    try:
        pedido = interpretar(url)
    except (ValueError, RecursionError) as e:
        raise ErroDeRota("Não consegui entender esse link. Copie de novo pelo botão Compartilhar do Google Maps.") from e
    avisos = []

    escolhido = modo or pedido.modo
    if escolhido not in MODOS:
        motivo = "O link não diz o modo" if escolhido is None else "Rota de ônibus, metrô ou trem não vira GPX"
        avisos.append(f"{motivo}, então usei carro. Troque se for de bike ou a pé.")
        escolhido = "carro"

    for parada in pedido.paradas:
        if parada.lat is None:
            achado = _geocodificar(parada.nome, parada.perto)
            if achado:
                parada.lat, parada.lng, endereco = achado
                endereco = ", ".join(endereco.split(", ")[:3])
                avisos.append(f"Localizei \"{parada.nome_curto}\" pelo nome: {endereco}. Confira no mapa.")
            elif parada.perto:
                parada.lat, parada.lng = parada.perto
                avisos.append(f"A posição de \"{parada.nome_curto}\" é aproximada. Confira no mapa.")
            else:
                raise ErroDeRota(
                    f"Não achei \"{parada.nome}\" no mapa. No Google Maps, escolha o endereço completo "
                    "na lista de sugestões e copie o link de novo."
                )

    for lat, lng in passagens:
        _encaixar(pedido.paradas, _parada("", lat, lng, passagem=True))

    rotas = tracar(pedido.paradas, MODOS[escolhido])
    if pedido.alternativa:
        avisos.append(
            f"No Google você tinha escolhido a {pedido.alternativa + 1}ª rota da lista. O link guarda só o número, "
            "não o caminho, então confira no mapa se é esta mesma."
        )
    if rotas[0].elevacao is None:
        avisos.append("Não tem dado de elevação pra essa região, então o GPX vai sem altitude.")
    return Resultado(nome_da_rota(pedido.paradas), escolhido, pedido.paradas, rotas, avisos)


# ----------------------------------------------------------------------------
# GPX
# ----------------------------------------------------------------------------
def nome_da_rota(paradas: list[Parada]) -> str:
    """'Origem - Destino', sem o resto do endereço. Coordenada solta não vira nome."""
    a, b = ("" if COORDENADA.fullmatch(p.nome) else p.nome_curto for p in (paradas[0], paradas[-1]))
    if a and b:
        return f"{a} - {b}"
    return f"Até {b}" if b else f"Saindo de {a}" if a else "Rota Google Maps"


def nome_arquivo(nome: str) -> str:
    base = re.sub(r"[^\w\- ]+", "", nome, flags=re.UNICODE).strip().replace(" ", "")
    return (base[:80] or "rota") + ".gpx"


def gerar_gpx(rota: Rota, nome: str, tipo: str) -> str:
    linhas = []
    for i, (lat, lng) in enumerate(rota.pontos):
        ele = f"<ele>{rota.elevacao[i]:.1f}</ele>" if rota.elevacao else ""
        linhas.append(f'      <trkpt lat="{lat:.6f}" lon="{lng:.6f}">{ele}</trkpt>')
    # Caractere de controle não pode existir em XML, nem escapado
    nome = escape(re.sub(r"[\x00-\x1f]", " ", nome))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="maps2gpx" xmlns="http://www.topografix.com/GPX/1/1">
  <metadata>
    <name>{nome}</name>
    <copyright author="OpenStreetMap contributors"><license>https://www.openstreetmap.org/copyright</license></copyright>
  </metadata>
  <trk>
    <name>{nome}</name>
    <type>{tipo}</type>
    <trkseg>
{chr(10).join(linhas)}
    </trkseg>
  </trk>
</gpx>
"""


# ----------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Link de rota do Google Maps -> GPX")
    ap.add_argument("link", nargs="?", help="link do Google Maps (curto, /dir/ ou iframe de embed)")
    ap.add_argument("-o", "--saida", help="arquivo .gpx de saída")
    ap.add_argument("-r", "--rota", type=int, default=0, help="qual rota usar quando existem várias (0 = principal)")
    ap.add_argument("-m", "--modo", choices=MODOS, help="ignora o modo do link e usa este")
    args = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")  # nome de lugar pode ter letra que o terminal não mostra

    link = args.link or input("Cola o link da rota do Google Maps: ")
    try:
        resultado = converter(link, args.modo)
    except ErroDeRota as e:
        sys.exit(str(e))

    rotas = resultado.rotas
    for i, r in enumerate(rotas):
        marca = "  <- escolhida" if i == args.rota else ""
        print(f"  rota {i}: {r.distancia_m / 1000:.1f} km, subida {r.subida_m:.0f} m, {len(r.pontos)} pontos{marca}")
    if not 0 <= args.rota < len(rotas):
        sys.exit(f"Só existem {len(rotas)} rota(s).")
    for aviso in resultado.avisos:
        print(f"  ! {aviso}")

    modo = MODOS[resultado.modo]
    saida = Path(args.saida or nome_arquivo(resultado.nome))
    saida.write_text(gerar_gpx(rotas[args.rota], resultado.nome, modo.tipo_gpx), encoding="utf-8")
    print(f"Pronto: {saida.resolve()}  ({modo.nome})")
    print("Traçado recalculado no OpenStreetMap: confira no mapa antes de sair.")


if __name__ == "__main__":
    main()
