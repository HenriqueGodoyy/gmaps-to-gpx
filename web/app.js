"use strict";

const $ = (id) => document.getElementById(id);
const numero = (n, casas = 0) => n.toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas });
const quilometros = (m) => `${numero(m / 1000, m < 100000 ? 1 : 0)} km`;

function tempo(segundos) {
  const minutos = Math.max(1, Math.round(segundos / 60));
  const horas = Math.floor(minutos / 60);
  return horas ? `${horas} h ${String(minutos % 60).padStart(2, "0")}` : `${minutos} min`;
}

// O último pedido que deu certo, a resposta dele e qual das rotas está escolhida.
// "passagens" são os pontos que a pessoa pôs clicando no mapa.
let pedido = { link: "", modo: null, passagens: [] };
let aCaminho = pedido; // o mesmo, já com o que o servidor ainda não respondeu
let resultado = null;
let escolhida = 0;
let emCurso = null;

// ----------------------------------------------------------------- servidor

async function buscar(corpo, signal) {
  const resposta = await fetch("/api/rota", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(corpo),
    signal,
  }).catch(() => {
    throw new Error("Não consegui falar com o servidor. Veja se ele ainda está rodando.");
  });
  const dados = await resposta.json().catch(() => ({}));
  if (!dados.rotas) throw new Error(dados.erro || "Deu um erro aqui no servidor. Tente de novo.");
  return dados;
}

async function tracar(mudanca) {
  emCurso?.abort();
  const controle = emCurso = new AbortController();
  const novo = aCaminho = { ...aCaminho, ...mudanca };
  ocupar(true);
  $("recado").textContent = "";

  let dados;
  let falha;
  try {
    dados = await buscar(novo, controle.signal);
  } catch (erro) {
    falha = erro;
  }
  if (controle.signal.aborted) return; // veio um pedido mais novo
  ocupar(false);

  if (falha) {
    aCaminho = pedido;
    $("recado").textContent = falha.message;
    $("recado").scrollIntoView({ block: "nearest" });
  } else {
    resultado = dados;
    pedido = aCaminho = { ...novo, modo: dados.modo };
    escolhida = 0;
    montarOpcoes();
  }
  // Na falha também: volta os botões e o mapa pro que continua valendo
  if (resultado) mostrar(!falha && "link" in mudanca);
}

function ocupar(sim) {
  $("tracar").disabled = sim;
  $("tracar").textContent = sim ? "Traçando..." : "Traçar rota";
  $("resultado").setAttribute("aria-busy", sim);
}

// ------------------------------------------------------------------- painel

const temAltitude = (rota) => rota.pontos[0][2] !== null;

function mostrar(linkNovo) {
  const rota = resultado.rotas[escolhida];
  document.body.dataset.tela = "rota";
  document.title = `${resultado.nome} · maps2gpx`;
  $("resultado").hidden = false;

  $("nome").textContent = resultado.nome;
  for (const botao of $("modos").elements) botao.checked = botao.value === resultado.modo;
  [...$("opcoes").elements].forEach((botao, i) => { botao.checked = i === escolhida; });

  $("distancia").textContent = quilometros(rota.distancia);
  $("tempo").textContent = tempo(rota.duracao);
  $("subida").textContent = temAltitude(rota) ? `${numero(rota.subida)} m` : "sem dado";
  $("descida").textContent = temAltitude(rota) ? `${numero(rota.descida)} m` : "sem dado";
  $("perfil").hidden = !temAltitude(rota);
  if (temAltitude(rota)) desenharPerfil(rota.pontos);

  $("arquivo").textContent = resultado.arquivo;
  $("avisos").replaceChildren(...resultado.avisos.map((aviso) => {
    const item = document.createElement("li");
    item.textContent = aviso;
    return item;
  }));

  desenharMapa(linkNovo);
  if (linkNovo) {
    $("nome").focus({ preventScroll: true }); // também fecha o teclado do celular
    scrollTo(0, 0); // no celular o mapa fica no topo
  }
}

function montarOpcoes() {
  const { rotas } = resultado;
  $("opcoes").hidden = rotas.length < 2;
  $("opcoes").querySelectorAll("label").forEach((antiga) => antiga.remove());
  rotas.forEach((rota, i) => {
    const opcao = document.createElement("label");
    const botao = Object.assign(document.createElement("input"), { type: "radio", name: "rota" });
    const detalhe = document.createElement("span");
    detalhe.textContent = tempo(rota.duracao) + (temAltitude(rota) ? `, sobe ${numero(rota.subida)} m` : "");
    botao.addEventListener("change", () => escolher(i));
    opcao.append(botao, quilometros(rota.distancia), detalhe);
    $("opcoes").append(opcao);
  });
}

function escolher(i) {
  escolhida = i;
  mostrar(false);
}

function baixar() {
  const arquivo = new Blob([resultado.rotas[escolhida].gpx], { type: "application/gpx+xml" });
  const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(arquivo), download: resultado.arquivo });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

// --------------------------------------------------------------------- mapa

// O Leaflet vem de fora e só é preciso depois da primeira rota. Se não carregar,
// a página segue funcionando sem o mapa.
const leaflet = new Promise((pronto, falhou) => {
  const base = "https://unpkg.com/leaflet@1.9.4/dist/leaflet";
  const estilo = Object.assign(document.createElement("link"), {
    rel: "stylesheet", href: `${base}.css`, crossOrigin: "", integrity: "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=",
  });
  const programa = Object.assign(document.createElement("script"), {
    src: `${base}.js`, crossOrigin: "", integrity: "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=",
    onload: pronto, onerror: falhou,
  });
  // Antes do nosso CSS, pra ele poder mudar o que precisar
  document.head.prepend(estilo);
  document.head.append(programa);
});
leaflet.catch(() => {
  document.body.classList.add("sem-mapa");
  $("orientacao").textContent = "O mapa não carregou, mas dá pra baixar o GPX normalmente.";
});

let mapa = null;
let camadas = null;
let cursor = null;

function criarMapa() {
  mapa = L.map("mapa");
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '© <a href="https://www.openstreetmap.org/copyright">colaboradores do OpenStreetMap</a> · '
      + '<a href="https://www.openstreetmap.org/fixthemap">Corrigir o mapa</a>',
  }).addTo(mapa);
  camadas = L.layerGroup().addTo(mapa);
  mapa.on("click", ({ latlng }) => {
    const ponto = [latlng.lat, latlng.lng];
    porPino(ponto); // aparece na hora; se o caminho falhar, some junto com o erro
    tracar({ passagens: [...aCaminho.passagens, ponto] });
  });
}

async function desenharMapa(enquadrar) {
  try {
    await leaflet;
  } catch {
    return;
  }
  const primeiraVez = !mapa;
  if (primeiraVez) criarMapa();
  mapa.invalidateSize();
  $("orientacao").textContent = pedido.passagens.length
    ? "Arraste o ponto pra ajustar ou clique nele pra tirar."
    : "O caminho é recalculado e pode diferir do Google. Se diferir, clique no mapa onde a rota deve passar.";

  const linhas = resultado.rotas.map((rota) => rota.pontos.map(([lat, lng]) => [lat, lng]));
  if (enquadrar || primeiraVez) {
    const topo = $("orientacao").offsetHeight + 30; // a orientação fica por cima do mapa
    mapa.fitBounds(L.latLngBounds(linhas[escolhida]), { paddingTopLeft: [36, topo], paddingBottomRight: [36, 36], animate: false });
  }

  camadas.clearLayers();
  linhas.forEach((linha, i) => {
    if (i === escolhida) return;
    L.polyline(linha, { className: "outra", bubblingMouseEvents: false }).on("click", () => escolher(i)).addTo(camadas);
  });
  L.polyline(linhas[escolhida], { className: "contorno", interactive: false }).addTo(camadas);
  L.polyline(linhas[escolhida], { className: "traco", interactive: false }).addTo(camadas);

  const ultima = resultado.paradas.length - 1;
  resultado.paradas.forEach((parada, i) => {
    const tipo = parada.passagem ? "passagem" : i === ultima ? "fim" : "";
    const ponto = L.circleMarker([parada.lat, parada.lng], {
      className: `parada ${tipo}`, radius: parada.passagem ? 5 : 8, bubblingMouseEvents: false,
    });
    if (!parada.passagem) {
      const nome = document.createElement("span"); // o nome vem do link: nunca como HTML
      nome.textContent = parada.nome;
      ponto.bindTooltip(nome);
    }
    ponto.addTo(camadas);
  });
  pedido.passagens.forEach(porPino);
}

function porPino(ponto) {
  const pino = L.marker(ponto, {
    icon: L.divIcon({ className: "pino", iconSize: [20, 20] }),
    draggable: true,
    title: "Arraste pra ajustar, clique pra tirar",
  }).addTo(camadas);
  pino.on("click", () => tracar({ passagens: aCaminho.passagens.filter((outro) => outro !== ponto) }));
  pino.on("dragend", () => {
    const antigo = ponto;
    const { lat, lng } = pino.getLatLng();
    ponto = [lat, lng];
    tracar({ passagens: aCaminho.passagens.map((outro) => (outro === antigo ? ponto : outro)) });
  });
}

function marcarNoMapa(ponto) {
  cursor?.remove();
  cursor = null;
  if (mapa && ponto) cursor = L.circleMarker(ponto, { className: "cursor", radius: 7, interactive: false }).addTo(mapa);
}

// --------------------------------------------------------------- altimetria

const MARGEM = { topo: 8, direita: 8, base: 20, esquerda: 40 };
const FAIXA_MINIMA = 50; // metros: sem isso, um calombo de 5 m parece uma montanha
let perfil = null;

function svg(tipo, atributos, texto) {
  const no = document.createElementNS("http://www.w3.org/2000/svg", tipo);
  for (const [nome, valor] of Object.entries(atributos)) no.setAttribute(nome, valor);
  if (texto !== undefined) no.textContent = texto;
  return no;
}

// Passo redondo (1, 2 ou 5 vezes uma potência de 10) que divide a faixa em até n partes
function passoRedondo(faixa, n) {
  const bruto = faixa / n;
  const potencia = 10 ** Math.floor(Math.log10(bruto));
  return potencia * [1, 2, 5, 10].find((m) => m * potencia >= bruto);
}

function desenharPerfil(pontos) {
  const caixa = $("grafico");
  const largura = caixa.clientWidth;
  const altura = caixa.clientHeight;
  const total = pontos.at(-1)[3];
  let menor = Infinity;
  let maior = -Infinity;
  for (const [, , e] of pontos) {
    menor = Math.min(menor, e);
    maior = Math.max(maior, e);
  }

  const passoY = passoRedondo(Math.max(maior - menor, FAIXA_MINIMA), 3);
  const base = Math.floor(menor / passoY) * passoY;
  const topo = Math.max(Math.ceil(maior / passoY) * passoY, base + FAIXA_MINIMA);
  const x = (d) => MARGEM.esquerda + (d / total) * (largura - MARGEM.esquerda - MARGEM.direita);
  const y = (e) => altura - MARGEM.base - ((e - base) / (topo - base)) * (altura - MARGEM.topo - MARGEM.base);

  const desenho = svg("svg", { "aria-hidden": "true" });
  for (let e = base; e <= topo; e += passoY) {
    desenho.append(
      svg("line", { class: "grade", x1: x(0), x2: x(total), y1: y(e), y2: y(e) }),
      svg("text", { x: x(0) - 6, y: y(e) + 4, "text-anchor": "end" }, `${numero(e)} m`),
    );
  }
  const passoX = passoRedondo(total / 1000, 4);
  for (let km = 0; km * 1000 <= total; km += passoX) {
    const noFim = x(km * 1000) > largura - 24;
    desenho.append(svg("text", { x: x(km * 1000), y: altura - 4, "text-anchor": noFim ? "end" : "middle" },
      `${numero(km, passoX < 1 ? 1 : 0)} km`));
  }

  // Um ponto por pixel já é mais do que a tela mostra
  const pulo = Math.max(1, Math.floor(pontos.length / largura));
  const visiveis = pontos.filter((_, i) => i % pulo === 0 || i === pontos.length - 1);
  const linha = visiveis.map(([, , e, d], i) => `${i ? "L" : "M"}${x(d).toFixed(1)} ${y(e).toFixed(1)}`).join("");
  desenho.append(
    svg("path", { class: "area", d: `${linha}L${x(total)} ${y(base)}L${x(0)} ${y(base)}Z` }),
    svg("path", { class: "linha", d: linha }),
  );

  caixa.replaceChildren(desenho);
  caixa.setAttribute("aria-valuemax", total);
  $("extremos").textContent = `de ${numero(menor)} a ${numero(maior)} m`;
  perfil = { pontos, total, x, y, largura, desenho, i: 0 };
  descrever(0);
}

// Primeiro ponto a partir de d metros da partida
function pontoEm(d) {
  const { pontos } = perfil;
  let a = 0;
  let b = pontos.length - 1;
  while (a < b) {
    const meio = (a + b) >> 1;
    if (pontos[meio][3] < d) a = meio + 1;
    else b = meio;
  }
  return a;
}

function inclinacao(i) {
  const { pontos } = perfil;
  const a = pontos[pontoEm(pontos[i][3] - 60)];
  const b = pontos[pontoEm(pontos[i][3] + 60)];
  return b[3] > a[3] ? Math.round((100 * (b[2] - a[2])) / (b[3] - a[3])) : 0;
}

function descrever(i) {
  const [, , e, d] = perfil.pontos[i];
  const rampa = inclinacao(i);
  const texto = `km ${numero(d / 1000, 1)}, ${rampa > 0 ? "+" : ""}${rampa}%`;
  $("grafico").setAttribute("aria-valuenow", d);
  $("grafico").setAttribute("aria-valuetext", `${numero(e)} metros de altitude, ${texto}`);
  return texto;
}

function apontar(i) {
  apagarMira();
  perfil.i = i;
  const [lat, lng, e, d] = perfil.pontos[i];
  const { x, y, largura, desenho } = perfil;
  const mira = svg("g", { id: "mira" });
  mira.append(
    svg("line", { class: "mira", x1: x(d), x2: x(d), y1: MARGEM.topo, y2: $("grafico").clientHeight - MARGEM.base }),
    svg("circle", { class: "alvo", cx: x(d), cy: y(e), r: 5 }),
  );
  desenho.append(mira);

  const dica = document.createElement("div");
  dica.className = "dica";
  dica.id = "dica";
  const valor = document.createElement("b");
  valor.textContent = `${numero(e)} m`;
  dica.append(valor, ` ${descrever(i)}`);
  $("grafico").append(dica);
  const meia = dica.offsetWidth / 2;
  dica.style.left = `${Math.min(Math.max(x(d), meia), largura - meia)}px`;
  marcarNoMapa([lat, lng]);
}

function apagarMira() {
  $("mira")?.remove();
  $("dica")?.remove();
  marcarNoMapa(null);
}

// ------------------------------------------------------------------ eventos

$("formulario").addEventListener("submit", (evento) => {
  evento.preventDefault();
  const link = $("link").value.trim();
  if (link) tracar({ link, modo: null, passagens: [] });
  else $("recado").textContent = "Cole o link da rota primeiro.";
});

// Colou um link do Google: já traça, sem precisar do botão
$("link").addEventListener("paste", () => setTimeout(() => {
  if (/goo\.gl|google\./i.test($("link").value)) $("formulario").requestSubmit();
}));
$("link").addEventListener("focus", () => $("link").select());

$("modos").addEventListener("change", (evento) => tracar({ modo: evento.target.value }));
$("baixar").addEventListener("click", baixar);

function seguirPonteiro(evento) {
  const area = perfil.largura - MARGEM.esquerda - MARGEM.direita;
  const posicao = evento.clientX - $("grafico").getBoundingClientRect().left - MARGEM.esquerda;
  apontar(pontoEm(Math.min(Math.max(posicao / area, 0), 1) * perfil.total));
}
$("grafico").addEventListener("pointerdown", seguirPonteiro); // no celular, tocar sem arrastar
$("grafico").addEventListener("pointermove", seguirPonteiro);
$("grafico").addEventListener("pointerleave", (evento) => {
  if (evento.pointerType === "mouse") apagarMira(); // no toque fica à vista até tocar em outro lugar
});
$("grafico").addEventListener("blur", apagarMira);
$("grafico").addEventListener("keydown", (evento) => {
  const passo = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1, PageUp: 10, PageDown: -10 }[evento.key];
  const atual = perfil.pontos[perfil.i][3];
  let destino = null;
  if (passo) destino = atual + (passo * perfil.total) / 100;
  if (evento.key === "Home") destino = 0;
  if (evento.key === "End") destino = perfil.total;
  if (destino === null) return;
  evento.preventDefault();
  apontar(pontoEm(Math.min(Math.max(destino, 0), perfil.total)));
});

new ResizeObserver(() => {
  if (perfil && $("grafico").clientWidth && $("grafico").clientWidth !== perfil.largura) desenharPerfil(perfil.pontos);
}).observe($("grafico"));
