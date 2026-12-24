"""Testes sem internet. Rodar com:  python -m unittest"""
import base64
import gzip
import io
import json
import struct
import unittest
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

import maps2gpx as m
import servidor

# Links copiados do Google Maps em dezembro de 2026, só com lugares públicos
GRANDE_PRACA = "!1m1!1s0x47c3c47f4614f1f1:0xb03c355d8fe2cfb6!2m2!1d4.3524356!2d50.8467887"
ATOMIUM = "!1m5!1m1!1s0x47c3c3ac00000001:0x5293071d68a63709!2m2!1d4.3415547!2d50.8948787"
DIR = "https://www.google.com/maps/dir/Grote+Markt,+1000+Brussel/Atomium,+Atomiumplein+1,+1020+Brussel/@50.87,4.30,13z/data="
SIMPLES = f"{DIR}!3m1!4b1!4m14!4m13!1m5{GRANDE_PRACA}{ATOMIUM}!3e1?entry=ttu"
ALTERNATIVA = f"{DIR}!4m15!4m14!1m5{GRANDE_PRACA}{ATOMIUM}!3e1!5i1?entry=ttu"
ARRASTADA = f"{DIR}!4m19!4m18!1m10{GRANDE_PRACA}!3m4!1m2!1d4.3599554!2d50.8590108!3s0x1:0x2{ATOMIUM}!3e1?entry=ttu"
IFRAME = (
    '<iframe src="https://www.google.com/maps/embed?pb=!1m28!1m12!1m3!1d40285.7!2d4.306!3d50.87!2m3!1f0!2f0!3f0!3m2'
    "!1i1024!2i768!4f13.1!4m13!3e1!4m5!1s0x1%3A0x2!2sGrote%20Markt%2C%201000%20Brussel!3m2!1d50.8467887!2d4.3524356"
    '!4m5!1s0x3%3A0x4!2sAtomium%2C%201020%20Brussel!3m2!1d50.8948787!2d4.3415547!5e0!3m2!1snl!2sbe" width="600"></iframe>'
)


MASP = "MASP - Museu de Arte - Avenida Paulista - Bela Vista, São Paulo - SP, 01310-200"
SEM_COORDENADA = 2**31 - 1


def link_do_iphone(*lugares):
    """Mesmo formato do link que o aplicativo do iPhone gera: (nome, latitude, longitude, número do lugar)."""
    itens = [base64.urlsafe_b64encode(struct.pack("<BiBiBQBQ", 0x15, a, 0x1D, b, 0x29, c, 0x31, 1)).decode() for _, a, b, c in lugares]
    (saddr, *_), (daddr, *_) = lugares
    consulta = {"geocode": ";".join(itens), "daddr": daddr, "saddr": saddr, "dirflg": "w", "g_st": "i"}
    return "https://www.google.com/maps?" + urllib.parse.urlencode(consulta)


def ler(entrada):
    return m.interpretar(m.expandir_link(m.extrair_url(entrada)))


def codificar(pontos):
    """O inverso de _decodificar, pra montar respostas falsas do Valhalla."""
    saida, anterior = "", (0, 0)
    for ponto in pontos:
        atual = tuple(round(v * 1e6) for v in ponto)
        for a, b in zip(atual, anterior):
            v = (a - b) << 1
            v = ~v if a < b else v
            while v >= 0x20:
                saida += chr((0x20 | (v & 0x1F)) + 63)
                v >>= 5
            saida += chr(v + 63)
        anterior = atual
    return saida


def viagem(pontos, elevacao=None):
    return {"summary": {"time": 600}, "legs": [{"shape": codificar(pontos), "elevation": elevacao}]}


class LerLink(unittest.TestCase):
    def test_link_comum(self):
        pedido = ler(SIMPLES)
        self.assertEqual([p.nome for p in pedido.paradas], ["Grote Markt, 1000 Brussel", "Atomium, Atomiumplein 1, 1020 Brussel"])
        self.assertEqual(pedido.paradas[0].posicao, (50.8467887, 4.3524356))
        self.assertEqual((pedido.modo, pedido.alternativa), ("bike", 0))

    def test_rota_alternativa_escolhida(self):
        self.assertEqual(ler(ALTERNATIVA).alternativa, 1)

    def test_ponto_arrastado_fica_entre_as_paradas(self):
        paradas = ler(ARRASTADA).paradas
        self.assertEqual([p.passagem for p in paradas], [False, True, False])
        self.assertEqual(paradas[1].posicao, (50.8590108, 4.3599554))

    def test_iframe_traz_latitude_antes(self):
        pedido = ler(IFRAME)
        self.assertEqual([p.posicao for p in pedido.paradas], [(50.8467887, 4.3524356), (50.8948787, 4.3415547)])
        self.assertEqual((pedido.paradas[1].nome, pedido.modo), ("Atomium, 1020 Brussel", "bike"))

    def test_coordenada_no_caminho(self):
        link = f"https://www.google.com/maps/dir/50.8467,+4.3525/Atomium/@50.8,4.3,13z/am=t/data=!4m9!4m8!1m0{ATOMIUM}!3e2"
        pedido = ler(link)
        self.assertEqual(pedido.paradas[0].posicao, (50.8467, 4.3525))
        self.assertEqual((len(pedido.paradas), pedido.modo), (2, "pe"))

    def test_formato_oficial_e_antigo(self):
        pedido = ler("Vai por aqui: https://www.google.com/maps/dir/?api=1&origin=1.5,2.5&destination=B&waypoints=C|D&travelmode=walking.")
        self.assertEqual([p.nome for p in pedido.paradas], ["1.5,2.5", "C", "D", "B"])
        self.assertEqual(pedido.modo, "pe")
        pedido = ler("maps.google.com/maps?saddr=A&daddr=B+to:C&dirflg=b")
        self.assertEqual(([p.nome for p in pedido.paradas], pedido.modo), (["A", "B", "C"], "bike"))

    def test_numero_do_lugar_da_a_posicao_aproximada(self):
        for celula, lugar in {  # um de cada continente, pra passar por faces diferentes do cubo da S2
            0x94CE59CEB1EB771F: (-23.561414, -46.655882),  # MASP
            0x12A4A2DCD83DFB93: (41.403630, 2.174356),  # Sagrada Família
            0x47C3C47F4614F1F1: (50.846789, 4.352436),  # Grote Markt
            0x39747121D702FF6D: (27.175145, 78.042142),  # Taj Mahal
        }.items():
            self.assertLess(m.distancia(m._centro_s2(celula), lugar), 300, hex(celula))

    def test_link_do_iphone(self):
        pedido = ler(link_do_iphone(("Grote Markt", 50846789, 4352436, 0), (MASP, SEM_COORDENADA, SEM_COORDENADA, 0x94CE59CEB1EB771F)))
        grote_markt, masp = pedido.paradas
        self.assertEqual((grote_markt.posicao, grote_markt.perto, pedido.modo), ((50.846789, 4.352436), None, "pe"))
        self.assertEqual((masp.nome, masp.posicao), (MASP, (None, None)))
        self.assertLess(m.distancia(masp.perto, (-23.561414, -46.655882)), 100)

    def test_geocode_estragado_nao_atrapalha(self):
        for geocode in ("", ";", "abc;def", "Ff;Ff", "A;B", "A;B;C", "%C3%A9;%C3%A9"):
            pedido = ler(f"https://maps.google.com?saddr=1.5,2.5&daddr=B&geocode={geocode}")
            self.assertEqual([(p.nome, p.lat, p.perto) for p in pedido.paradas], [("1.5,2.5", 1.5, None), ("B", None, None)])

    def test_barra_e_apostrofo_no_endereco(self):
        pedido = ler("https://www.google.be/maps/dir/B%2Fkot,+Brugge/Place+de+l'Atomium/")
        self.assertEqual([p.nome for p in pedido.paradas], ["B/kot, Brugge", "Place de l'Atomium"])

    def test_link_sem_modo(self):
        self.assertIsNone(ler("https://www.google.com/maps/dir/1,2/3,4").modo)

    def test_links_que_nao_servem(self):
        for link, trecho in {
            "oi": "Não achei um link",
            "https://google.com.exemplo-falso.com/maps/dir/1,2/3,4": "Não achei um link",
            "https://www.google.com/maps/place/Atomium/@50.8,4.3,17z": "não é de uma rota",
            f"https://www.google.com/maps/dir//Atomium/data=!4m9!4m8!1m0{ATOMIUM}!3e0": "sem a partida",
            "https://www.google.com/maps/dir/Atomium//": "sem a partida",
            "https://www.google.com/maps/dir/99,2/3,4": "coordenada impossível",
        }.items():
            with self.subTest(link), self.assertRaisesRegex(m.ErroDeRota, trecho):
                ler(link)

    def test_dados_estragados_viram_mensagem(self):
        for dados in ("!4m2!4m1!1m3!2m2!1dabc!2dxyz", "!4mxx!3e1", "!4m9999!4m9998!1m0", "!4m2!4m1!3e1!5iz"):
            with self.subTest(dados), self.assertRaises(m.ErroDeRota), patch.object(m, "_geocodificar", return_value=None):
                m.converter(f"https://www.google.com/maps/dir/A/data={dados}")


class ExpandirLink(unittest.TestCase):
    def test_link_curto(self):
        with patch.object(m, "_redirecionamento", return_value=SIMPLES) as abrir:
            self.assertEqual(m.expandir_link("https://maps.app.goo.gl/abc"), SIMPLES)
            abrir.assert_called_once()

    def test_nunca_abre_endereco_que_nao_e_do_encurtador(self):
        with patch.object(m, "_redirecionamento") as abrir:
            m.expandir_link("https://www.google.com/maps/dir/1,2/3,4")
            abrir.assert_not_called()
        with patch.object(m, "_redirecionamento", return_value="http://192.168.0.1/admin"), self.assertRaises(m.ErroDeRota):
            m.expandir_link("https://maps.app.goo.gl/abc")

    def test_tela_de_cookies(self):
        link = "https://consent.google.com/m?continue=https://www.google.com/maps/dir/A%252FB/C%2BD/data%3D!4m2!4m1!3e1&gl=BE"
        self.assertEqual(m.expandir_link(link), "https://www.google.com/maps/dir/A%2FB/C+D/data=!4m2!4m1!3e1")


class Tracado(unittest.TestCase):
    RETA = [(50.0, 4.0), (50.0, 4.02)]  # uns 1430 m

    def test_decodifica_e_poe_pontos_na_reta(self):
        self.assertEqual(m._decodificar(codificar(self.RETA)), self.RETA)
        rota = m._montar_rota([viagem(self.RETA)])
        self.assertAlmostEqual(rota.distancia_m, m.distancia(*self.RETA), places=3)
        self.assertLessEqual(max(b - a for a, b in zip(rota.distancias, rota.distancias[1:])), m.ESPACO_MAXIMO)
        self.assertEqual((rota.pontos[0], rota.pontos[-1]), tuple(self.RETA))

    def test_emenda_pernas_sem_repetir_ponto(self):
        volta = self.RETA[::-1]
        rota = m._montar_rota([viagem(self.RETA), viagem(volta)])
        self.assertEqual(len(rota.pontos), len(set(zip(rota.distancias, rota.pontos))))
        self.assertAlmostEqual(rota.distancia_m, 2 * m.distancia(*self.RETA), places=3)
        self.assertEqual(rota.duracao_s, 1200)

    def test_ruido_nao_vira_subida_mas_morro_vira(self):
        ruido = m._montar_rota([viagem(self.RETA, [10 + 4 * (i % 2) for i in range(49)])])
        self.assertEqual((ruido.subida_m, ruido.descida_m), (0, 0))
        morro = m._montar_rota([viagem(self.RETA, [100 + 4 * min(i, 48 - i) for i in range(49)])])
        for metros in (morro.subida_m, morro.descida_m):  # 96 m de verdade; a conta perde um pouco no topo e nas pontas
            self.assertTrue(80 <= metros <= 96, metros)

    def test_sem_elevacao(self):
        for elevacao in (None, [], [10, None, 12]):
            self.assertIsNone(m._montar_rota([viagem(self.RETA, elevacao)]).elevacao)

    def test_partida_igual_ao_destino(self):
        with self.assertRaisesRegex(m.ErroDeRota, "mesmo lugar"):
            m._montar_rota([viagem([self.RETA[0]] * 2, [5, 5])])

    def test_divide_viagem_que_nao_cabe_num_pedido(self):
        muitas = [m.Parada(str(i), 50 + i / 1000, 4) for i in range(25)]
        blocos = m._blocos(muitas, 1e9)
        self.assertEqual([len(b) for b in blocos], [10, 10, 7])
        self.assertTrue(all(a[-1] is b[0] for a, b in zip(blocos, blocos[1:])))
        longe = [m.Parada(str(i), 50 + i, 4) for i in range(3)]  # 111 km entre uma e outra
        self.assertEqual([len(b) for b in m._blocos(longe, 150_000)], [2, 2])


class Converter(unittest.TestCase):
    def converter(self, *args, **kwargs):
        resposta = {"trip": viagem(Tracado.RETA, [10] * 49), "alternates": [{"trip": viagem(Tracado.RETA)}]}
        m._valhalla.cache_clear()
        with patch.object(m, "_buscar_json", return_value=resposta) as self.busca:
            return m.converter(*args, **kwargs)

    def enviado(self):
        return json.loads(self.busca.call_args.args[1])

    def test_link_comum(self):
        resultado = self.converter(SIMPLES)
        self.assertEqual((resultado.nome, resultado.modo, len(resultado.rotas)), ("Grote Markt - Atomium", "bike", 2))
        self.assertEqual(resultado.avisos, [])
        self.assertEqual(self.enviado()["costing"], "bicycle")

    def test_ponto_arrastado_e_clicado_viram_passagem(self):
        self.converter(ARRASTADA, passagens=[(50.89, 4.342)])
        self.assertEqual([x["type"] for x in self.enviado()["locations"]], ["break", "via", "via", "break"])
        self.assertEqual(self.enviado()["locations"][2]["lat"], 50.89)

    def test_avisos(self):
        self.assertIn("2ª rota", self.converter(ALTERNATIVA).avisos[0])
        self.assertIn("não diz o modo", self.converter("https://www.google.com/maps/dir/1,2/3,4").avisos[0])

    def test_lugar_sem_coordenada(self):
        def lugar(lat, lng):
            return {"lat": str(lat), "lon": str(lng), "display_name": f"achado em {lat}"}

        def responder(achados):
            """Finge o Nominatim: `achados` é a resposta de cada busca, na ordem."""
            respostas = iter(achados)
            m._geocodificar.cache_clear()
            m._valhalla.cache_clear()
            return patch.object(m, "_buscar_json", side_effect=lambda url, corpo=None: (
                {"trip": viagem(Tracado.RETA)} if corpo else next(respostas)))

        iphone = link_do_iphone(("50.8,4.3", 0, 0, 0), (MASP, SEM_COORDENADA, SEM_COORDENADA, 0x94CE59CEB1EB771F))
        with responder([[], [lugar(-23.60, -46.70), lugar(-23.5615, -46.6560)]]) as busca:
            resultado = m.converter(iphone)
            self.assertEqual(resultado.paradas[1].posicao, (-23.5615, -46.6560))  # o mais perto, não o primeiro
            self.assertIn("achado em -23.5615", resultado.avisos[0])
            buscas = [urllib.parse.parse_qs(urllib.parse.urlsplit(c.args[0]).query) for c in busca.call_args_list[:2]]
            self.assertEqual([b["q"][0] for b in buscas], [MASP, "MASP, São Paulo, SP"])
            self.assertTrue(all(b["bounded"] == ["1"] for b in buscas))
        with responder([[], []]):
            self.assertIn("aproximada", m.converter(iphone).avisos[0])
        with responder([[lugar(1, 2), lugar(3, 4)]]):  # sem o número do lugar, vale a ordem do Nominatim
            self.assertEqual(m.converter("https://www.google.com/maps/dir/1,2/Atomium").paradas[1].posicao, (1, 2))
        with responder([[]]), self.assertRaisesRegex(m.ErroDeRota, "Não achei \"Xyz\""):
            m.converter("https://www.google.com/maps/dir/1,2/Xyz")

    def test_transporte_publico_vira_carro_com_aviso(self):
        onibus = SIMPLES.replace("!3e1", "!3e3")
        resultado = self.converter(onibus)
        self.assertEqual(resultado.modo, "carro")
        self.assertIn("não vira GPX", resultado.avisos[0])
        resultado = self.converter(onibus, "pe")
        self.assertEqual((resultado.modo, resultado.avisos), ("pe", []))

    def test_erros_do_servidor_de_rotas(self):
        def resposta(codigo_http, corpo):
            return urllib.error.HTTPError("u", codigo_http, "x", {}, io.BytesIO(corpo))
        for erro, classe, trecho in (
            (resposta(400, b'{"error_code":442}'), m.ErroDeRota, "Não existe caminho"),
            (resposta(429, b"<html>"), m.ServicoFora, "429"),
            (TimeoutError(), m.ServicoFora, "não respondeu"),
        ):
            m._valhalla.cache_clear()
            with self.subTest(trecho), patch.object(m, "_buscar_json", side_effect=erro), self.assertRaisesRegex(classe, trecho):
                m.converter(SIMPLES)


class Gpx(unittest.TestCase):
    NS = {"g": "http://www.topografix.com/GPX/1/1"}

    def test_gpx_valido_com_nome_estranho(self):
        rota = m._montar_rota([viagem(Tracado.RETA, [10] * 49)])
        raiz = ET.fromstring(m.gerar_gpx(rota, 'A <b> & "c"\x00', "cycling").encode())
        self.assertEqual(raiz.find("g:trk/g:name", self.NS).text.strip(), 'A <b> & "c"')
        pontos = raiz.findall(".//g:trkpt", self.NS)
        self.assertEqual(len(pontos), len(rota.pontos))
        self.assertEqual((pontos[0].get("lat"), pontos[0].find("g:ele", self.NS).text), ("50.000000", "10.0"))

    def test_sem_elevacao_nao_inventa_altitude(self):
        self.assertNotIn("<ele>", m.gerar_gpx(m._montar_rota([viagem(Tracado.RETA)]), "x", "cycling"))

    def test_nomes(self):
        def nome(*nomes):
            return m.nome_da_rota([m.Parada(n) for n in nomes])
        self.assertEqual(nome("Casa, Rua 1", "Parque, SP"), "Casa - Parque")
        self.assertEqual(nome(MASP, "Saint-Gilles, Bruxelles"), "MASP - Saint-Gilles")
        self.assertEqual(nome("1.5, 2.5", "Parque, SP"), "Até Parque")
        self.assertEqual(nome("1.5,2.5", "3,4"), "Rota Google Maps")
        self.assertEqual(m.nome_arquivo("B/kot - Eede"), "Bkot-Eede.gpx")
        self.assertEqual(m.nome_arquivo("???"), "rota.gpx")


class Servidor(unittest.TestCase):
    def chamar(self, metodo, caminho, corpo=b"", **extra):
        ambiente = {"REQUEST_METHOD": metodo, "PATH_INFO": caminho, "wsgi.input": io.BytesIO(corpo), "CONTENT_LENGTH": str(len(corpo)), **extra}
        setup_testing_defaults(ambiente)
        saida = {}
        partes = servidor.app(ambiente, lambda situacao, cabecalhos: saida.update(situacao=situacao, **dict(cabecalhos)))
        return int(saida["situacao"].split()[0]), saida, b"".join(partes)

    def rota(self, corpo):
        codigo, _, resposta = self.chamar("POST", "/api/rota", json.dumps(corpo).encode())
        return codigo, json.loads(resposta)

    def test_pagina_e_arquivos(self):
        for caminho in servidor.ARQUIVOS:
            self.assertEqual(self.chamar("GET", caminho)[0], 200, caminho)
        _, cabecalhos, corpo = self.chamar("GET", "/", HTTP_ACCEPT_ENCODING="gzip")
        self.assertEqual(cabecalhos["Content-Length"], str(len(corpo)))
        self.assertIn(b"maps2gpx", gzip.decompress(corpo))

    def test_nao_entrega_outros_arquivos(self):
        for caminho in ("/maps2gpx.py", "/../maps2gpx.py", "/web/index.html", "/api/rota"):
            self.assertEqual(self.chamar("GET", caminho)[0], 404, caminho)

    def test_rota(self):
        resposta = {"trip": viagem(Tracado.RETA, [10] * 49)}
        m._valhalla.cache_clear()
        with patch.object(m, "_buscar_json", return_value=resposta):
            codigo, dados = self.rota({"link": SIMPLES, "modo": None, "passagens": []})
        self.assertEqual((codigo, dados["arquivo"], dados["modo"]), (200, "GroteMarkt-Atomium.gpx", "bike"))
        self.assertEqual(dados["rotas"][0]["pontos"][0], [50.0, 4.0, 10.0, 0])
        ET.fromstring(dados["rotas"][0]["gpx"].encode())

    def test_erros_viram_mensagem(self):
        self.assertEqual(self.rota({"link": "oi"})[0], 422)
        with patch.object(m, "converter", side_effect=m.ServicoFora("fora")):
            self.assertEqual(self.rota({"link": SIMPLES}), (502, {"erro": "fora"}))
        for ruim in ([], {}, {"link": 1}, {"link": "x", "modo": "foguete"}, {"link": "x", "passagens": [[1]]}, {"link": "x", "passagens": [[1, 2]] * 21}):
            self.assertEqual(self.rota(ruim)[0], 400, ruim)
        for ruim in (b"{", b"[" * 15_000, b'{"link":"x","passagens":[[1' + b"0" * 400 + b",1]]}"):
            self.assertEqual(self.chamar("POST", "/api/rota", ruim)[0], 400, ruim[:20])
        self.assertEqual(self.chamar("POST", "/api/rota", b"{}", CONTENT_LENGTH="abc")[0], 400)
        self.assertEqual(self.chamar("POST", "/api/rota", b"x" * 30_000)[0], 413)


if __name__ == "__main__":
    unittest.main()
