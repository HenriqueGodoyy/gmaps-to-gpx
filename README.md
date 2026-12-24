# maps2gpx

Cola o link de uma rota do Google Maps, confere no mapa e baixa o **GPX** com altimetria, pra usar no Garmin (ou Strava, Komoot etc).

Não precisa instalar nada além do Python 3.10 ou mais novo.

## Página no navegador

```bash
python servidor.py
```

Abre `http://localhost:8000` sozinho. Aí é colar o link e clicar em **Baixar GPX**. Na mesma tela dá pra:

- trocar entre bike, a pé e carro
- escolher entre os caminhos possíveis, comparando distância, tempo e subida
- ver a altimetria e em que ponto do mapa fica cada trecho
- **corrigir o caminho**: clica no mapa onde a rota deve passar, arrasta o ponto pra ajustar, clica nele pra tirar

Pra usar no celular, na mesma rede Wi-Fi, roda com `--host 0.0.0.0` e abre o endereço que aparece no terminal. O Windows pode pedir pra liberar o Python no firewall. Use só em rede de confiança.

## Terminal

```bash
# link curto (botão "Compartilhar" do Google Maps)
python maps2gpx.py "https://maps.app.goo.gl/..."

# escolher o nome do arquivo
python maps2gpx.py "https://maps.app.goo.gl/..." -o treino.gpx

# usar outro dos caminhos possíveis
python maps2gpx.py "https://maps.app.goo.gl/..." --rota 1

# ignorar o modo do link (bike, pe ou carro)
python maps2gpx.py "https://maps.app.goo.gl/..." --modo pe

# também aceita o <iframe> de "Incorporar um mapa" (use aspas simples)
python maps2gpx.py '<iframe src="https://www.google.com/maps/embed?pb=..."></iframe>'

# sem argumento, ele pede o link
python maps2gpx.py
```

## O caminho pode ser diferente do Google

A primeira versão lia o traçado pronto da resposta interna `/maps/preview/directions`. Em dezembro de 2026 essa resposta passou a vir cifrada, e este projeto não tenta quebrar a cifra. Agora o script lê do link as paradas, os pontos arrastados e o modo, e **recalcula** a rota com dados do OpenStreetMap.

Em 7 rotas públicas comparadas com o que o Google mostra na tela:

| Rota | Google | maps2gpx |
|---|---|---|
| La Roche – Houffalize, bike | 24,8 km, sobe 286 m | 24,8 km, sobe 287 m |
| Mirante em Belo Horizonte, a pé | 4,9 km, sobe 293 m | 4,9 km, sobe 280 m |
| Bruxelas com ponto arrastado, bike | 7,0 km, sobe 44 m | 7,1 km, sobe 50 m |
| Grote Markt – Atomium, bike | 6,7 km, sobe 43 m | 7,0 km, sobe 42 m |
| Sintra – Cabo da Roca, bike | 21,1 km, sobe 318 m | 21,9 km, sobe 295 m |
| Gent – Bruxelas, bike | 65,7 km | **55,5 km**, outro caminho |
| MASP – Ibirapuera, a pé | 2,9 km | **3,9 km**, o Google para no portão do parque |

Mesmo com a distância igual, as ruas podem mudar. **Confira sempre no mapa antes de sair.** Se não bater:

- no computador, arraste a rota no Google Maps antes de copiar o link: os pontos arrastados vão junto
- ou clique no mapa da página, no lugar por onde a rota deve passar

## Mandar pro Garmin

- **Garmin Connect (web):** *Treino e Planejamento → Percursos → Importar* → *Enviar para o dispositivo*
- **Cabo USB:** copiar o `.gpx` pra pasta `GARMIN/NewFiles` do relógio

## Como funciona

1. **Lê o link.** O curto só redireciona pro completo, e o completo já traz paradas, coordenadas, pontos arrastados e modo. O do aplicativo do iPhone tem outro formato e às vezes vem sem coordenada; aí o número de identificação do lugar diz a região, e o nome é procurado ali perto.
2. **Traça a rota** no [Valhalla](https://github.com/valhalla/valhalla), passando pelos mesmos pontos.
3. **Limpa a elevação.** O modelo de terreno enxerga prédio, árvore e ponte, então o script usa a média de 150 m e ignora variação menor que 8 m.
4. **Gera o GPX**, com um ponto a cada 50 m no máximo.

| Arquivo | O que é |
|---|---|
| `maps2gpx.py` | leitura do link, traçado, elevação, GPX e o uso no terminal |
| `servidor.py` | a página e a API `/api/rota` |
| `web/` | HTML, CSS e JavaScript da página |
| `test_maps2gpx.py` | testes sem internet: `python -m unittest` |

## Limitações

- O link precisa ser de **rotas**, com partida e destino. "Seu local" não vai no link: escreva o endereço.
- Entre duas paradas, no máximo 150 km de bike, 100 km a pé e 1.500 km de carro, em linha reta.
- Ônibus, metrô e trem não viram GPX. A página traça de carro e avisa.
- O link guarda o número da rota alternativa que você escolheu, não o caminho dela.
- O `<iframe>` do Google perde os pontos arrastados. Prefira o link.

## Serviços de terceiros

O link é lido no seu computador (o curto precisa ser aberto no Google) e não fica registrado em lugar nenhum. O resto do trabalho é de servidores gratuitos, mantidos por voluntários e com regras de uso:

- **Nominatim** recebe o nome do lugar, só quando o link vem sem coordenada. Leia a **[política de uso do Nominatim](https://operations.osmfoundation.org/policies/nominatim/)** antes de publicar ou adaptar este projeto: no máximo 1 pedido por segundo, somando todo mundo que usa a sua página, e nada de autocompletar.
- **Valhalla da FOSSGIS** recebe as coordenadas das paradas e devolve o traçado com a elevação. O limite é de [1 pedido por segundo por usuário](https://github.com/valhalla/valhalla/discussions/3373).
- **OpenStreetMap** manda pro navegador o pedaço do mapa que está na tela. A [política de uso](https://operations.osmfoundation.org/policies/tiles/) pede o crédito sempre visível.

O script já segura os pedidos em 1 por segundo e guarda as respostas repetidas.

### Colocar na internet

`servidor.py` tem um `app` WSGI comum:

```bash
gunicorn --workers 1 --threads 8 servidor:app
```

Use um processo só, porque o limite de pedidos é contado dentro dele. Pra você e uns amigos, os servidores públicos dão conta. Pra abrir pra muita gente, suba os seus e aponte com estas variáveis:

| Variável | Pra quê |
|---|---|
| `MAPS2GPX_VALHALLA` | endereço do seu Valhalla |
| `MAPS2GPX_NOMINATIM` | endereço do seu Nominatim |
| `MAPS2GPX_AGENTE` | nome do seu serviço e um contato, como as políticas pedem |

## Ideias pra evoluir

- Raio-X da rota: quanto tem de asfalto e de terra, onde estão as subidas e qual caminho cansa menos
- Aviso de curva em português no Garmin (`.tcx` ou `.fit` com pontos de percurso)
- Receber a rota direto do menu Compartilhar do celular (precisa da página publicada com HTTPS)
- Modo "idêntico ao Google" pela Routes API oficial, com a chave de quem usa
