// Banc d'essai sommaire de boot.js sous node : faux DOM, fausse vidéo, faux WebSocket.
// Usage : node essai-boot.js <chemin de boot.js>
var fs = require("fs"), vm = require("vm");
var reports = [], lastWs = null, store = {}, fails = 0;

function FakeEl(tag, id) { this.tag = tag; this.id = id || ""; this.className = ""; this.style = {}; this.children = []; this._h = {}; this.textContent = ""; this.dataset = {}; }
FakeEl.prototype.appendChild = function (c) { this.children.push(c); c.parentNode = this; return c; };
FakeEl.prototype.removeChild = function (c) { var i = this.children.indexOf(c); if (i >= 0) { this.children.splice(i, 1); } return c; };
Object.defineProperty(FakeEl.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
FakeEl.prototype.addEventListener = function (ev, f) { (this._h[ev] = this._h[ev] || []).push(f); };
FakeEl.prototype.fire = function (ev) { var self = this; (this._h[ev] || []).forEach(function (f) { f.call(self, {}); }); };
FakeEl.prototype.getElementsByTagName = function () { return []; };
FakeEl.prototype.removeAttribute = function (n) { delete this[n]; };
FakeEl.prototype.load = function () { this.currentTime = 0; sim.playing = false; };
FakeEl.prototype.play = function () { this.paused = false; };
FakeEl.prototype.pause = function () { this.paused = true; };
FakeEl.prototype.canPlayType = function () { return ""; };
FakeEl.prototype.focus = function () {};
// Fausse mise en page : 10 px par caractère, repli au-delà de 300 px, lignes de 42 px, chaque ligne décalée
// différemment vers la droite (comme un texte centré), pour éprouver la mesure des mots de layoutLine.
var WRAP = 300, LEFT0 = 100;
function textW(e) {
  if (e.tag === "#text") { return e.textContent.length * 10; }
  if (e.tag === "br") { return 0; }
  // la copie orange du balayage (s-fill) est posée par-dessus le texte : elle ne l'élargit pas
  return e.children.reduce(function (s, c) { return s + (c.className === "s-fill" ? 0 : textW(c)); }, 0);
}
function place(e) {
  var p = e.parentNode, x = 0, top = 0, i, c, w;
  if (!p) { return { left: 0, top: 0 }; }
  // lignes d'une feuille de paroles : des blocs de 50 px empilés
  if (/^s-line/.test(e.className)) { return { left: 0, top: p.children.indexOf(e) * 50 }; }
  for (i = 0; i < p.children.length; i++) {
    c = p.children[i];
    if (c.tag === "br") { x = 0; top += 42; continue; }
    w = textW(c);
    if (c.tag !== "#text" && x > 0 && x + w > WRAP) { x = 0; top += 42; }
    if (c === e) { return { left: LEFT0 + top + x, top: top }; }
    x += w;
  }
  return { left: 0, top: 0 };
}
Object.defineProperty(FakeEl.prototype, "offsetWidth", { get: function () { return textW(this); } });
Object.defineProperty(FakeEl.prototype, "offsetLeft", { get: function () { return place(this).left; } });
Object.defineProperty(FakeEl.prototype, "offsetTop", { get: function () { return place(this).top; } });
Object.defineProperty(FakeEl.prototype, "offsetHeight", { get: function () { return /^s-line/.test(this.className) ? 50 : (this.children.length ? 42 : 0); } });
Object.defineProperty(FakeEl.prototype, "clientHeight", { get: function () { return 300; } });
// Largeur d'une feuille de paroles, pour l'équilibrage des lignes trop longues (balance), qui la compare à la
// largeur du texte écrit sur une seule ligne (offsetWidth ci-dessus). La fausse mise en page ne tient pas compte
// de la largeur que balance donne ensuite au bloc : on vérifie seulement laquelle.
Object.defineProperty(FakeEl.prototype, "clientWidth", { get: function () { return WRAP; } });

var byId = {};
var doc = {
  getElementById: function (id) { return byId[id] || (byId[id] = new FakeEl("div", id)); },
  createElement: function (t) { return new FakeEl(t); },
  createTextNode: function (t) { var e = new FakeEl("#text"); e.textContent = t; return e; },
  createElementNS: function () { return new FakeEl("svg"); },
  getElementsByTagName: function () { return [new FakeEl("head")]; },
  body: new FakeEl("body"), documentElement: new FakeEl("html")
};
var video = doc.getElementById("video");
video.currentTime = 0; video.duration = NaN; video.paused = true; video.readyState = 4; video.networkState = 1; video.volume = 1;
video.buffered = { length: 0 };
var sim = { playing: false };
setInterval(function () { if (sim.playing && !video.paused) { video.currentTime += 0.05; } }, 50);

function Img() {}
Object.defineProperty(Img.prototype, "src", { set: function (u) { var m = /[?&]d=([^&]*)/.exec(u); if (m) { reports.push(JSON.parse(decodeURIComponent(m[1]))); } } });
function Xhr() {}
Xhr.prototype.open = function () {}; Xhr.prototype.send = function () {};
function Ws(url) { lastWs = this; this.url = url; this.readyState = 1; this.sent = []; }
Ws.prototype.send = function (s) { this.sent.push(JSON.parse(s)); };

var sb = {
  document: doc, SERVER: "http://pc", Image: Img, XMLHttpRequest: Xhr, WebSocket: Ws, navigator: {}, console: console,
  localStorage: { getItem: function (k) { return k in store ? store[k] : null; }, setItem: function (k, v) { store[k] = String(v); } },
  location: { reload: function () { reports.push({ ev: "RELOAD" }); } },
  setTimeout: setTimeout, clearTimeout: clearTimeout, clearInterval: clearInterval,
  // l'intermède (une seconde par pas) est accéléré 20 fois ; le reste garde son rythme
  setInterval: function (f, ms) { return setInterval(f, ms === 1000 ? 50 : ms); },
  requestAnimationFrame: function (f) { return setTimeout(f, 20); },
  // tailles de texte d'une feuille balayée : 30 px pour une ligne de paroles, 18 px pour sa phonétique
  getComputedStyle: function (e) { return { fontSize: e.className === "s-tr" ? "18px" : "30px" }; },
  performance: {}, history: {}
};
sb.window = sb;
vm.createContext(sb);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sb, { filename: "boot.js" });

var K = { KEY_UP: 29460, KEY_DOWN: 29461, KEY_LEFT: 4, KEY_RIGHT: 5, KEY_ENTER: 29443, KEY_RED: 108, KEY_GREEN: 20, KEY_YELLOW: 21, KEY_BLUE: 22, KEY_PLAY: 71, KEY_PAUSE: 74, KEY_FF: 72 };
var ID = "AAAAAAAAAAA";
function stateWith(now) { return { t: "state", room: "TEST", url: "https://exemple/TEST", relay: true, queue: [], line: "", now: now }; }
function song(qid, withVoices) {
  var n = { qid: qid, title: "Titre", by: "Essai", mode: "kara", src: "/media/" + ID + ".kara.mp4",
            lyrics: { found: true, rev: qid === 1 ? "ab12cd34" : undefined, lines: [{ t: 1, end: 5, text: "un deux trois" }, { t: 48, end: 53, text: "ligne en cours", tr: "trad" }, { t: 60, end: 64, text: "suivante" }] } };
  if (withVoices) { n.voices = [{ pct: 12, src: "/media/" + ID + ".kara.mp4" }, { pct: 35, src: "/media/" + ID + ".v35.mp4" }, { pct: 100, src: "/media/" + ID + ".mp4" }]; }
  return n;
}
function check(what, ok, detail) { if (!ok) { fails++; } console.log((ok ? "OK   " : "ÉCHEC ") + what + (detail !== undefined ? "  [" + detail + "]" : "")); }
function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
function has(ev, f) { return reports.filter(function (r) { return r.ev === ev && (!f || f(r)); }).length; }
function key(name) { sb.window.onTvKey(K["KEY_" + name], K); }
function toastText() { return byId.toastText ? byId.toastText.textContent : ""; }
// la TV : après un changement de fichier, « playing » puis l'horloge repart de zéro
function tvStarts() { video.fire("playing"); sim.playing = true; }

(async function () {
  lastWs.onopen();
  lastWs.onmessage({ data: JSON.stringify(stateWith(song(1, true))) });
  await wait(600);
  check("après l'intermède, la vidéo de départ est chargée", video.src === "http://pc/media/" + ID + ".kara.mp4", video.src);
  check("rappel des touches affiché (1 texte + 4 pastilles + 4 libellés)", byId.ilKeys.children.length === 9 && /on/.test(byId.ilKeys.className), byId.ilKeys.children.length + " " + byId.ilKeys.className);
  check("libellés", byId.ilKeys.children[2].textContent + "|" + byId.ilKeys.children[4].textContent + "|" + byId.ilKeys.children[6].textContent + "|" + byId.ilKeys.children[8].textContent === "sans voix|voix moyenne|voix d'origine|affichage des paroles");
  video.duration = 200; tvStarts(); video.currentTime = 50;
  await wait(400);
  check("« lecture » signalée une fois", has("lecture") === 1);

  key("GREEN");
  check("vert : fichier à 35 % chargé", video.src === "http://pc/media/" + ID + ".v35.mp4", video.src);
  check("vert : bandeau", toastText() === "Voix : voix moyenne…", toastText());
  await wait(300); tvStarts();
  await wait(1200);
  check("vert : reprise une seconde avant (49 s)", video.currentTime > 49.2 && video.currentTime < 51, video.currentTime.toFixed(2));
  check("vert : « voix changée » à 35 %", has("voix changée", function (r) { return r.niveau === 35; }) === 1, JSON.stringify(reports.filter(function (r) { return /voix/.test(r.ev); })));
  check("pas de 2e « lecture » pendant le changement", has("lecture") === 1);

  key("GREEN");
  check("vert encore : rien ne change, bandeau du niveau", toastText() === "Voix : voix moyenne" && has("voix") === 1, toastText());
  key("UP");
  check("décalage des paroles rangé sous la vidéo de départ et la version des paroles", store["lyr-adj:/media/" + ID + ".kara.mp4:ab12cd34"] === "-0.25", JSON.stringify(store));
  lastWs.onmessage({ data: JSON.stringify({ t: "toast", text: "Paroles peut-être décalées : \u2191 / \u2193 pour les recaler" }) });
  check("flèches du bandeau écrites en toutes lettres", toastText() === "Paroles peut-être décalées : haut / bas pour les recaler", toastText());

  key("YELLOW");
  check("jaune : fichier d'origine chargé", video.src === "http://pc/media/" + ID + ".mp4", video.src);
  key("RED");
  check("touche ignorée pendant un changement", video.src === "http://pc/media/" + ID + ".mp4");
  video.error = { code: 4 }; video.fire("error");
  check("erreur sur le niveau : retour au niveau précédent (35 %)", video.src === "http://pc/media/" + ID + ".v35.mp4", video.src);
  check("erreur sur le niveau : la chanson n'est pas abandonnée", lastWs.sent.length === 0, JSON.stringify(lastWs.sent));
  await wait(300); tvStarts();
  await wait(1200);
  check("retour : « voix changée » à 35 % une 2e fois", has("voix changée", function (r) { return r.niveau === 35; }) === 2);

  key("RED");
  await wait(300); tvStarts();
  await wait(1200);
  check("rouge : sans voix", video.src === "http://pc/media/" + ID + ".kara.mp4" && has("voix changée", function (r) { return r.niveau === 12; }) === 1, video.src);

  // la garde « horloge figée » a 2 s de pas : on laisse passer trois pas de lecture normale
  await wait(6500);
  check("aucune « horloge figée », aucune erreur JS, aucune « lecture impossible »", has("horloge figée") + has("erreur JS") + has("lecture impossible") === 0);

  video.currentTime = 195; key("GREEN");
  check("trop près de la fin : refusé", toastText() === "Trop près de la fin pour changer la voix" && video.src === "http://pc/media/" + ID + ".kara.mp4", toastText());

  video.fire("ended");
  check("fin de chanson signalée à l'appli", lastWs.sent.length === 1 && lastWs.sent[0].t === "ended" && lastWs.sent[0].qid === 1, JSON.stringify(lastWs.sent));

  lastWs.onmessage({ data: JSON.stringify(stateWith(song(2, false))) });
  await wait(600);
  check("chanson sans niveaux : seule la touche bleue est rappelée", /on/.test(byId.ilKeys.className) && byId.ilKeys.children.length === 3 && byId.ilKeys.children[1].className === "kb k3", byId.ilKeys.children.length + " " + byId.ilKeys.className);
  video.duration = 200; tvStarts(); video.currentTime = 30;
  key("RED");
  check("chanson sans niveaux : touche de couleur sans effet", toastText() === "Pas de réglage de la voix pour cette chanson" && video.src === "http://pc/media/" + ID + ".kara.mp4", toastText());
  check("touches consignées dans le journal", has("touche") === 8, has("touche"));
  check("aucune erreur JS", has("erreur JS") === 0);

  // ---------- paroles mot à mot ----------
  // les chansons s'affichent en feuille : la ligne du moment est celle de classe « cur », son balayage est
  // la largeur de la copie orange (s-fill) de chacune de ses lignes affichées
  function segStyles() {
    var r = rowEls("sheetIn").filter(function (x) { return / cur/.test(x.className); })[0];
    return r ? sweepOf(r.children[0]) : "pas de ligne du moment";
  }
  function dotsShown() { var d = byId.sheetIn.children[0]; return d && d.className === "s-dots" ? d.style.display + ":" + d.children.filter(function (s) { return s.style.visibility === "visible"; }).length : "pas de décompte"; }
  async function at(t) { sim.playing = false; video.currentTime = t; await wait(120); }
  var refined = { found: true, rev: "ff00aa11", lines: [
    { t: 10, end: 18, text: "un deux trois quatre cinq six sept huit", w: [10, 11, 12, 13, 14, 15, 16, 17] },
    { t: 40, end: 44, text: "mots mal comptés", w: [40, 41] },
    { t: 60, end: 64, text: "sans temps de mots" }] };
  check("essai de repli au démarrage : repères des mots mesurés", has("essai repli", function (r) { return r.mots && r.mots.length === 15; }) === 1, JSON.stringify(reports.filter(function (r) { return r.ev === "essai repli"; })));
  check("chaque chanson annonce ses paroles", has("paroles", function (r) { return r.lignes === 3 && r.motAMot === 0; }) === 2, JSON.stringify(reports.filter(function (r) { return r.ev === "paroles"; })));
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 99, lyrics: refined }) });
  check("« lyrics » d'une autre chanson : ignoré", has("paroles recalées") === 0);
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 2, lyrics: refined }) });
  check("« lyrics » de la chanson en cours : paroles remplacées", has("paroles recalées", function (r) { return r.lignes === 3 && r.motAMot === 2 && r.rev === "ff00aa11"; }) === 1, JSON.stringify(reports.filter(function (r) { return /paroles/.test(r.ev); })));
  check("chanson calée : en feuille balayée, les deux lignes d'origine éteintes", on("sheet") && /sweep/.test(byId.sheet.className) && !on("lyrics"), byId.sheet.className + " / " + byId.lyrics.className);
  await at(7.5);
  check("intro : trois points de décompte à 2,5 s de la première ligne", dotsShown() === "block:3", dotsShown());
  check("intro : la première ligne attend à hauteur d'œil, sous le décompte (60 px)", rowsOf("sheetIn") === "f1 f2 f3" && byId.sheetIn.style.webkitTransform === "translate3d(0px,60px,0px)", rowsOf("sheetIn") + " " + byId.sheetIn.style.webkitTransform);
  await at(15.2);
  check("première ligne : le décompte sort de la feuille sans la faire sauter (110 px)", dotsShown() === "none:0" && rowsOf("sheetIn") === "cur f1 f2" && byId.sheetIn.style.webkitTransform === "translate3d(0px,110px,0px)", dotsShown() + " " + rowsOf("sheetIn") + " " + byId.sheetIn.style.webkitTransform);
  check("mot à mot : repères des mots sur deux lignes affichées", has("balayage mot à mot", function (r) { return JSON.stringify(r.reperes) === "[0,30,80,140,210,260,290,340]" && JSON.stringify(r.largeurs) === "[290,90]"; }) === 1, JSON.stringify(reports.filter(function (r) { return r.ev === "balayage mot à mot"; })));
  check("mot à mot : à 15,2 s la couleur est dans « six » (95,6 % de la 1re ligne)", segStyles() === "95.6|0.0", segStyles());
  await at(15.7);
  check("mot à mot : un mot suivi d'un silence est fini avant le mot suivant (plafond)", segStyles() === "100.0|0.0", segStyles());
  await at(16.2);
  check("mot à mot : à 16,2 s la couleur est dans « sept », 2e ligne (27,8 %)", segStyles() === "100.0|27.8", segStyles());
  await at(18.5);
  check("mot à mot : ligne entièrement colorée après sa fin", segStyles() === "100.0|100.0", segStyles());
  await at(41);
  check("temps de mots qui ne collent pas au texte : signalé une fois, balayage régulier (25 %)", has("mot à mot refusé", function (r) { return r.temps === 2 && r.mots === 3; }) === 1 && segStyles() === "25.0", segStyles());
  await at(62);
  check("ligne sans temps de mots : balayage régulier (50 %)", segStyles() === "50.0" && has("mot à mot refusé") === 1, segStyles());
  key("BLUE");
  await wait(120);
  check("touche bleue : retour aux deux lignes, en pleine chanson, choix retenu", on("lyrics") && !on("sheet") && toastText() === "Paroles : sur deux lignes" && store["paroles-affichage"] === "lignes", toastText() + " " + store["paroles-affichage"]);
  check("deux lignes : la ligne en cours est balayée comme avant (50 %)", sweepOf(byId.lCur) === "50.0", sweepOf(byId.lCur));
  key("BLUE");
  await wait(120);
  check("touche bleue encore : retour à la feuille", on("sheet") && !on("lyrics") && toastText() === "Paroles : en feuille" && store["paroles-affichage"] === "feuille" && segStyles() === "50.0", toastText() + " " + segStyles());
  key("UP");
  check("décalage des paroles rangé sous la nouvelle version", store["lyr-adj:/media/" + ID + ".kara.mp4:ff00aa11"] === "-0.25", JSON.stringify(store));
  var n2 = song(2, false);
  n2.lyrics = refined;
  lastWs.onmessage({ data: JSON.stringify(stateWith(n2)) });
  check("« state » avec les mêmes paroles : rien ne bouge", has("paroles recalées") === 1);
  n2.lyrics = { found: true, rev: "bb22", lines: refined.lines };
  lastWs.onmessage({ data: JSON.stringify(stateWith(n2)) });
  check("« state » avec une autre version des paroles : prise en compte", has("paroles recalées", function (r) { return r.rev === "bb22"; }) === 1);
  sim.playing = true;

  // paroles affinées pendant l'intermède : la lecture démarre avec les nouvelles
  lastWs.onmessage({ data: JSON.stringify(stateWith(song(3, false))) });
  await wait(100);
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 3, lyrics: { found: true, rev: "cc33", lines: refined.lines } }) });
  check("« lyrics » pendant l'intermède : rien à l'écran pour l'instant", has("paroles recalées") === 2);
  await wait(600);
  check("après l'intermède, la chanson joue avec les paroles affinées", has("paroles", function (r) { return r.rev === "cc33" && r.motAMot === 2; }) === 1, JSON.stringify(reports.filter(function (r) { return r.ev === "paroles"; })));
  check("aucune erreur JS, aucune « horloge figée »", has("erreur JS") + has("horloge figée") === 0);

  // ---------- paroles à l'estime (loose) : la feuille, sans balayage ----------
  function on(id) { return /(^| )on( |$)/.test(byId[id] ? byId[id].className : ""); }
  function rowEls(id) { return byId[id].children.filter(function (r) { return /^s-line/.test(r.className); }); }
  function rowsOf(id) { return rowEls(id).map(function (r) { return r.className.replace(/^s-line ?/, "") || "-"; }).join(" "); }
  // balayage d'une ligne : part colorée de chacune de ses lignes affichées (copie orange, ou dégradé)
  function sweepOf(box) {
    return box.children.filter(function (c) { return c.tag === "span"; }).map(function (c) {
      var f = c.children.filter(function (x) { return x.className === "s-fill"; })[0];
      return f ? String(f.style.width || "").replace("%", "") : (/#ffbe55 ([0-9.]+)%/.exec(c.style.backgroundImage || "") || [])[1];
    }).join("|");
  }
  var looseLy = { found: true, loose: true, untimed: true, rev: "dd44", lines: [
    { t: 10, end: 14, text: "première ligne" }, { t: 20, end: 24, text: "deuxième ligne", tr: "trad" }, { t: 30, end: 34, text: "troisième ligne" },
    { t: 40, end: 44, text: "quatrième ligne" }, { t: 50, end: 54, text: "cinquième ligne" }, { t: 60, end: 64, text: "sixième ligne" }] };
  var n4 = song(4, false);
  n4.lyrics = looseLy;
  lastWs.onmessage({ data: JSON.stringify(stateWith(n4)) });
  check("paroles à l'estime : annoncées sur l'écran « C'est au tour de »", byId.ilTag.textContent === "Voix retirée · paroles sans repères de temps", byId.ilTag.textContent);
  await wait(60);
  check("pas de barre d'avancement pendant l'intermède", !on("prog"));
  await wait(540);
  video.duration = 200; tvStarts();
  sim.playing = false; video.currentTime = 25;
  await wait(1500);
  check("à l'estime : la feuille remplace la ligne à suivre", on("sheet") && !/sweep/.test(byId.sheet.className) && !on("lyrics"), byId.sheet.className + " / " + byId.lyrics.className);
  check("à l'estime : ligne du moment, voisines presque aussi claires, lointaines cachées", rowsOf("sheetIn") === "n1 cur n1 f2 f3 -", rowsOf("sheetIn"));
  check("à l'estime : aucun balayage de couleur", byId.sheetIn.children[1].children[0].children.length === 1 && byId.sheetIn.children[1].children[0].children[0].tag === "#text");
  check("à l'estime : la feuille glisse entre deux lignes au prorata du temps (à mi-chemin : 35 px), par translate3d", byId.sheetIn.style.webkitTransform === "translate3d(0px,35px,0px)" && / win/.test(byId.sheet.className), byId.sheetIn.style.webkitTransform + " " + byId.sheet.className);
  check("barre d'avancement : 25 s sur 200 (120 px)", on("prog") && byId.progIn.style.width === "120px", byId.progIn.style.width);
  check("feuille mesurée et signalée", has("feuille", function (r) { return r.lignes === 6 && r.hauteur === 300 && r.cadre === 300 && r.estime === 1; }) === 1, JSON.stringify(reports.filter(function (r) { return r.ev === "feuille"; })));
  video.currentTime = 45;
  await wait(1500);
  check("à l'estime, plus loin : fenêtre de lignes décalée (la 1re sort de la mise en page)", rowsOf("sheetIn") === "- p2 n1 cur n1 f2", rowsOf("sheetIn"));
  check("à l'estime, plus loin : le déplacement compense les lignes sorties (-15 px)", byId.sheetIn.style.webkitTransform === "translate3d(0px,-15px,0px)", byId.sheetIn.style.webkitTransform);
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 4, lyrics: refined }) });
  check("texte posé sur la voix en cours de chanson : la feuille devient balayée", on("sheet") && /sweep/.test(byId.sheet.className) && !on("lyrics") && rowEls("sheetIn").length === 3 && has("paroles recalées", function (r) { return r.estime === 0 && r.motAMot === 2; }) === 3, byId.sheet.className + " " + rowEls("sheetIn").length);
  check("la feuille refaite n'est ni fenêtrée ni déplacée avant d'être mesurée", !/ win/.test(byId.sheet.className) && byId.sheetIn.style.webkitTransform === "" && byId.sheetIn.style.top === "0px", byId.sheet.className + " " + byId.sheetIn.style.webkitTransform);
  sim.playing = true;

  // ---------- mode écoute : le morceau que l'ampli joue ----------
  function listenState(l) { var s = stateWith(null); s.listen = l; return s; }
  function track(over) { var l = { id: "m1", title: "Morceau", artist: "Artiste", album: "Album", cover: null, duration: 200, pos: null, playing: true, lyrics: null }, k; for (k in over) { l[k] = over[k]; } return l; }
  var lzLy = { found: true, rev: "ee55", lines: [
    { t: 10, end: 14, text: "un deux trois quatre cinq six sept huit" }, { t: 20, end: 24, text: "deuxième" }, { t: 30, end: 34, text: "troisième" },
    { t: 40, end: 44, text: "quatrième" }, { t: 50, end: 54, text: "cinquième" }] };
  video.fire("ended");
  lastWs.onmessage({ data: JSON.stringify(listenState(track({}))) });
  check("écoute : l'écran du morceau remplace l'accueil", on("listen") && !on("idle") && !on("play"));
  check("écoute : titre et artiste", byId.lzTitle.textContent === "Morceau" && byId.lzArtist.textContent === "Artiste · Album", byId.lzTitle.textContent + " / " + byId.lzArtist.textContent);
  check("écoute : paroles en cours de recherche, rien d'affiché", !on("lzSheet") && byId.lzNone.textContent === "");
  await wait(60);
  check("écoute : position inconnue, la barre reste à zéro", on("prog") && byId.progIn.style.width === "0px", byId.progIn.style.width);
  lastWs.onmessage({ data: JSON.stringify(listenState(track({ lyrics: { found: false } }))) });
  check("écoute : pas de paroles pour ce morceau", byId.lzNone.textContent === "Pas de paroles pour ce morceau" && !on("lzSheet"));
  lastWs.onmessage({ data: JSON.stringify(listenState(track({ pos: 12, playing: false, lyrics: lzLy }))) });
  await wait(200);
  check("écoute : feuille avec balayage", on("lzSheet") && /sweep/.test(byId.lzSheet.className) && byId.lzNone.textContent === "", byId.lzSheet.className);
  check("écoute : ligne du moment, précédentes et suivantes estompées", rowsOf("lzSheetIn") === "cur f1 f2 f3 -", rowsOf("lzSheetIn"));
  check("écoute : ligne du moment balayée à vitesse constante, sur ses deux lignes affichées", sweepOf(byId.lzSheetIn.children[0].children[0]) === "65.5|0.0", sweepOf(byId.lzSheetIn.children[0].children[0]));
  check("écoute : ligne du moment à hauteur d'œil (110 px)", byId.lzSheetIn.style.top === "110px", byId.lzSheetIn.style.top);
  check("écoute : barre d'avancement à 12 s sur 200 (58 px)", byId.progIn.style.width === "58px", byId.progIn.style.width);
  lastWs.onmessage({ data: JSON.stringify({ t: "listen", id: "m1", pos: 22, playing: false, duration: 200 }) });
  await wait(1500);
  check("message « listen » : saut à 22 s, la 2e ligne devient celle du moment", rowsOf("lzSheetIn") === "p1 cur f1 f2 f3", rowsOf("lzSheetIn"));
  check("l'ancienne ligne du moment retrouve son texte simple", byId.lzSheetIn.children[0].children[0].children.length === 1 && byId.lzSheetIn.children[0].children[0].children[0].textContent === "un deux trois quatre cinq six sept huit");
  check("la feuille a glissé (60 px) et la nouvelle ligne est balayée (50 %)", byId.lzSheetIn.style.top === "60px" && sweepOf(byId.lzSheetIn.children[1].children[0]) === "50.0", byId.lzSheetIn.style.top + " " + sweepOf(byId.lzSheetIn.children[1].children[0]));
  lastWs.onmessage({ data: JSON.stringify({ t: "listen", id: "autre", pos: 45, playing: false }) });
  await wait(100);
  check("message « listen » d'un autre morceau : ignoré", rowsOf("lzSheetIn") === "p1 cur f1 f2 f3", rowsOf("lzSheetIn"));
  lastWs.onmessage({ data: JSON.stringify({ t: "listen", id: "m1", pos: 29.5, playing: true }) });
  await wait(900);
  check("lecture reprise : l'horloge de l'écran prolonge la position (3e ligne)", rowsOf("lzSheetIn") === "p2 p1 cur f1 f2", rowsOf("lzSheetIn"));
  lastWs.onmessage({ data: JSON.stringify({ t: "listen", id: "m1", pos: null, playing: false }) });
  await wait(700);
  // 30,4 s sur 200 = 146 px ; si l'horloge avait continué pendant les 0,7 s d'attente, la barre serait à 149 px
  check("pause sans position donnée : l'horloge s'arrête où elle en était", parseInt(byId.progIn.style.width, 10) >= 145 && parseInt(byId.progIn.style.width, 10) <= 147, byId.progIn.style.width);
  key("UP");
  check("écoute : haut / bas règlent un décalage unique", store["lyr-adj:ecoute"] === "-0.25" && toastText() === "Paroles avancées de 0,25 s", JSON.stringify(store["lyr-adj:ecoute"]) + " " + toastText());
  lastWs.onmessage({ data: JSON.stringify(listenState(track({ id: "m2", title: "Suivant", album: "", lyrics: { found: true, loose: true, lines: lzLy.lines } }))) });
  await wait(100);
  check("morceau suivant : titre changé, feuille à l'estime sans balayage, immobile en haut", byId.lzTitle.textContent === "Suivant" && byId.lzArtist.textContent === "Artiste" && on("lzSheet") && !/sweep/.test(byId.lzSheet.className) && rowsOf("lzSheetIn") === "n1 f2 f3 - -", byId.lzSheet.className + " " + rowsOf("lzSheetIn"));
  lastWs.onmessage({ data: JSON.stringify(stateWith(song(5, false))) });
  check("une chanson du karaoké passe devant le mode écoute", !on("listen") && on("interlude") && has("écoute : fin") === 1);
  lastWs.onmessage({ data: JSON.stringify(stateWith(null)) });
  await wait(60);
  check("plus rien ne joue : retour à l'accueil, sans barre", on("idle") && !on("listen") && !on("interlude") && !on("prog"));
  check("sonde : faux morceau affiché à l'accueil", sb.window.karaokeSonde.listen(track({ id: "sonde-1" })) === true && on("listen"));
  check("sonde : retour à l'accueil", sb.window.karaokeSonde.listen(null) === true && on("idle") && !on("listen"));
  lastWs.onmessage({ data: JSON.stringify(listenState(track({ id: "m3" }))) });
  check("sonde : ne prend pas la place d'un vrai morceau", sb.window.karaokeSonde.listen(track({ id: "sonde-2" })) === false && byId.lzTitle.textContent === "Morceau");
  // ---------- niveau moyen par défaut (now.src = <id>.v35.mp4) ----------
  var n6 = song(6, true);
  n6.src = "/media/" + ID + ".v35.mp4";
  lastWs.onmessage({ data: JSON.stringify(stateWith(n6)) });
  await wait(600);
  check("niveau moyen par défaut : la chanson démarre sur le fichier à 35 %", video.src === "http://pc/media/" + ID + ".v35.mp4" && !on("listen"), video.src);
  video.duration = 200; tvStarts(); video.currentTime = 30;
  key("GREEN");
  check("vert sur une chanson déjà au niveau moyen : rien à changer", toastText() === "Voix : voix moyenne" && has("voix") === 4 && video.src === "http://pc/media/" + ID + ".v35.mp4", toastText() + " " + has("voix"));
  key("UP");
  check("décalage des paroles rangé sous le nom karaoké, quel que soit le niveau de départ", store["lyr-adj:/media/" + ID + ".kara.mp4"] === "-0.25", JSON.stringify(store));

  // ---------- fin de chanson pendant une coupure de la liaison ----------
  var oldWs = lastWs;
  oldWs.readyState = 3;
  oldWs.onclose();
  video.fire("ended");
  check("liaison coupée : la fin de chanson ne part pas", oldWs.sent.filter(function (m) { return m.t === "ended" && m.qid === 6; }).length === 0, JSON.stringify(oldWs.sent));
  await wait(5300);
  check("la TV se reconnecte après 5 s", lastWs !== oldWs);
  lastWs.onopen();
  check("à la reconnexion, la fin de chanson est redite", lastWs.sent.length === 1 && lastWs.sent[0].t === "ended" && lastWs.sent[0].qid === 6 && has("fin redite") === 1, JSON.stringify(lastWs.sent));
  lastWs.onmessage({ data: JSON.stringify(stateWith(null)) });
  await wait(300);
  oldWs = lastWs;
  oldWs.readyState = 3;
  oldWs.onclose();
  await wait(5300);
  lastWs.onopen();
  check("une fois la suite reçue, plus rien n'est redit aux reconnexions suivantes", lastWs !== oldWs && lastWs.sent.length === 0 && has("fin redite") === 1, JSON.stringify(lastWs.sent));

  // ---------- écran en veille (un autre écran a la main) ----------
  var sb1 = stateWith(null);
  sb1.standby = "tv";
  sb1.listen = null;
  lastWs.onmessage({ data: JSON.stringify(sb1) });
  await wait(300);
  check("en veille : accueil, rien ne joue, une trace dans le journal", !on("listen") && !video.src && has("veille", function (r) { return r.qui === "tv"; }) === 1, video.src + " " + has("veille"));
  lastWs.onmessage({ data: JSON.stringify(sb1) });
  lastWs.onmessage({ data: JSON.stringify(stateWith(null)) });
  await wait(300);
  check("fin de la veille tracée une fois, pas de trace répétée", has("veille") === 2 && has("veille", function (r) { return r.qui === ""; }) === 1, String(has("veille")));

  // ---------- réglages depuis les téléphones (message « ctl ») ----------
  function ctl(what, dir, qid, by) { lastWs.onmessage({ data: JSON.stringify({ t: "ctl", "do": what, dir: dir, qid: qid, by: by }) }); }
  function toastOn() { return /(^| )show( |$)/.test(byId.toast.className); }
  function voix(pct) { return has("voix", function (r) { return r.niveau === pct; }); }
  var SRC = "http://pc/media/" + ID, ADJ = "lyr-adj:/media/" + ID + ".kara.mp4";
  check("la liaison annonce que l'écran sait appliquer les réglages (ctl=1)", /\/ws\/tv\?ctl=1$/.test(lastWs.url), lastWs.url);
  var n7 = song(7, true);
  n7.src = "/media/" + ID + ".v35.mp4";
  lastWs.onmessage({ data: JSON.stringify(stateWith(n7)) });
  await wait(100);
  ctl("pause", 0, 7, "Léa");
  ctl("pause", 0, 7, "Léa");
  check("réglage pendant l'écran « C'est au tour de » : sans effet, tracé une seule fois", has("réglage ignoré") === 1 && has("pause") === 0 && on("interlude"), String(has("réglage ignoré")));
  await wait(500);
  video.duration = 200; tvStarts(); video.currentTime = 30;
  await wait(200);
  var lectures = has("lecture");
  ctl("pause", 0, 6, "Léa");
  check("réglage pour une autre chanson : sans effet", video.paused === false && has("pause") === 0);
  ctl("pause", 0, 7, "Léa");
  check("pause depuis un téléphone : vidéo arrêtée, bandeau avec le prénom", video.paused === true && toastText() === "Pause (Léa)" && toastOn() && has("pause") === 1, toastText());
  lastWs.onmessage({ data: JSON.stringify({ t: "toast", text: "Tom a ajouté une chanson" }) });
  check("en pause : un autre bandeau passe devant", toastText() === "Tom a ajouté une chanson" && toastOn(), toastText());
  await wait(5200);
  check("en pause : le bandeau « Pause » revient et reste", toastText() === "Pause (Léa)" && toastOn() && video.paused === true, toastText() + " / " + byId.toast.className);
  ctl("pause", 0, 7, "Tom");
  video.fire("playing");
  check("reprise depuis un autre téléphone : lecture, bandeau, pas de 2e « lecture » au journal", video.paused === false && toastText() === "Reprise (Tom)" && has("reprise") === 1 && has("lecture") === lectures, toastText() + " " + has("lecture"));
  key("ENTER");
  check("pause à la télécommande : bandeau « Pause » sans prénom", video.paused === true && toastText() === "Pause" && toastOn(), toastText());
  key("ENTER");
  check("reprise à la télécommande : le bandeau s'efface", video.paused === false && !toastOn() && has("pause") === 2 && has("reprise") === 2, byId.toast.className);

  ctl("lyrics", 1, 7, "Léa");
  check("paroles plus tard depuis un téléphone : un cran de 0,25 s, prénom au bandeau", toastText() === "Paroles : calage d'origine (Léa)" && store[ADJ] === "0", toastText() + " " + store[ADJ]);
  ctl("lyrics", 1, 7, "Léa");
  check("encore un cran : paroles retardées de 0,25 s", toastText() === "Paroles retardées de 0,25 s (Léa)" && store[ADJ] === "0.25", toastText() + " " + store[ADJ]);
  ctl("lyrics", -1, 7, "Tom");
  check("paroles plus tôt : retour au calage d'origine", toastText() === "Paroles : calage d'origine (Tom)" && store[ADJ] === "0", toastText() + " " + store[ADJ]);

  var v12 = voix(12), v35 = voix(35), v100 = voix(100), nVoix;
  ctl("voice", 1, 7, "Léa");
  check("voix + depuis un téléphone : niveau annoncé tout de suite, fichier pas encore changé", toastText() === "Voix : voix d'origine (Léa)" && video.src === SRC + ".v35.mp4", toastText() + " " + video.src);
  await wait(950);
  check("0,8 s sans autre appui : le fichier d'origine est chargé", video.src === SRC + ".mp4" && toastText() === "Voix : voix d'origine… (Léa)" && voix(100) === v100 + 1, toastText() + " " + video.src);
  await wait(300); tvStarts();
  await wait(1200);
  nVoix = has("voix");
  ctl("voice", 1, 7, "Léa");
  await wait(950);
  check("déjà au niveau le plus haut : bandeau du niveau, aucun changement", toastText() === "Voix : voix d'origine (Léa)" && has("voix") === nVoix && video.src === SRC + ".mp4", toastText() + " " + has("voix"));
  ctl("voice", -1, 7, "Tom");
  ctl("voice", -1, 7, "Tom");
  check("deux appuis rapprochés : le niveau visé est deux crans plus bas", toastText() === "Voix : sans voix (Tom)" && video.src === SRC + ".mp4", toastText());
  await wait(950);
  check("deux appuis rapprochés : un seul changement de fichier, sans passer par le niveau moyen", video.src === SRC + ".kara.mp4" && voix(35) === v35 && voix(12) === v12 + 1, video.src + " " + voix(35) + " " + voix(12));
  ctl("voice", 1, 7, "Léa");
  await wait(950);
  check("appui pendant un changement de fichier : il attend la fin du changement en cours", video.src === SRC + ".kara.mp4" && voix(35) === v35, video.src);
  tvStarts();
  await wait(1900);
  check("le changement en cours fini, l'appui en attente s'applique", video.src === SRC + ".v35.mp4" && voix(35) === v35 + 1 && has("voix changée", function (r) { return r.niveau === 12; }) >= 1, video.src + " " + voix(35));
  await wait(300); tvStarts();
  await wait(1200);

  ctl("pause", 0, 7, "Léa");
  check("pause avant un changement de chanson", video.paused === true && toastText() === "Pause (Léa)" && toastOn(), toastText());
  lastWs.onmessage({ data: JSON.stringify(stateWith(song(8, false))) });
  check("chanson suivante : le bandeau « Pause » de la précédente s'efface", !toastOn() && on("interlude"), byId.toast.className);
  await wait(600);
  ctl("voice", 1, 8, "Léa");
  check("chanson sans niveaux : le réglage de la voix le dit", toastText() === "Pas de réglage de la voix pour cette chanson", toastText());
  ctl("pause", 0, 8, "Léa");
  await wait(12300);
  check("pause dès le début : le chien de garde ne prend pas la pause pour une vidéo illisible", has("lecture impossible") === 0 && lastWs.sent.filter(function (m) { return m.t === "error"; }).length === 0 && toastText() === "Pause (Léa)", JSON.stringify(lastWs.sent));
  ctl("pause", 0, 8, "Léa");
  check("reprise après la pause du début", video.paused === false && toastText() === "Reprise (Léa)", toastText());

  // ---------- paroles transcrites à l'oreille ----------
  // Depuis le 2026-12-22, une chanson peut démarrer sans paroles et les recevoir en cours de route (message
  // « lyrics », champs heard / partial) : la feuille doit se monter en pleine chanson.
  var n9 = song(9, false);
  n9.lyrics = { found: false, lines: [], offset: 0 };
  lastWs.onmessage({ data: JSON.stringify(stateWith(n9)) });
  check("chanson sans paroles : annoncée telle quelle sur l'écran « C'est au tour de »", byId.ilTag.textContent === "Voix retirée · paroles introuvables", byId.ilTag.textContent);
  await wait(600);
  video.duration = 200; tvStarts();
  await at(7.5);
  check("chanson sans paroles : ni feuille ni lignes", !on("sheet") && !on("lyrics"), byId.sheet.className + " / " + byId.lyrics.className);
  var oreille = has("paroles recalées");
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 9, lyrics: { found: true, heard: true, partial: true, rev: "0e11", heard_w: [[10, 11]], lines: refined.lines } }) });
  await wait(200);
  check("paroles arrivées en cours de chanson : la feuille se monte, balayée", on("sheet") && /sweep/.test(byId.sheet.className) && !on("lyrics") && rowEls("sheetIn").length === 3 && has("paroles recalées") === oreille + 1 && has("paroles recalées", function (r) { return r.rev === "0e11" && r.motAMot === 2; }) === 1, byId.sheet.className + " " + rowEls("sheetIn").length);
  check("arrivées pendant l'intro : le décompte de la première ligne est là", dotsShown() === "block:3" && rowsOf("sheetIn") === "f1 f2 f3", dotsShown() + " " + rowsOf("sheetIn"));
  await at(15.2);
  check("la feuille suit la chanson : ligne du moment, mot à mot (95,6 %)", rowsOf("sheetIn") === "cur f1 f2" && segStyles() === "95.6|0.0", rowsOf("sheetIn") + " " + segStyles());
  lastWs.onmessage({ data: JSON.stringify({ t: "toast", text: "Paroles transcrites à l'oreille : il en manque, et elles peuvent se tromper" }) });
  check("avertissement de l'appli affiché tel quel", toastText() === "Paroles transcrites à l'oreille : il en manque, et elles peuvent se tromper", toastText());
  sim.playing = true;
  var n10 = song(10, false);
  n10.lyrics = { found: false, heard: false, lines: [], offset: 0 };
  lastWs.onmessage({ data: JSON.stringify(stateWith(n10)) });
  check("écouté, rien à en tirer (heard faux) : comme une chanson sans paroles", byId.ilTag.textContent === "Voix retirée · paroles introuvables", byId.ilTag.textContent);
  var n11 = song(11, false);
  n11.lyrics = { found: true, heard: true, rev: "0e12", lines: refined.lines };
  lastWs.onmessage({ data: JSON.stringify(stateWith(n11)) });
  check("écran « C'est au tour de » : paroles transcrites à l'oreille annoncées", byId.ilTag.textContent === "Voix retirée · paroles transcrites à l'oreille", byId.ilTag.textContent);
  n11 = song(12, false);
  n11.lyrics = { found: true, heard: true, partial: true, rev: "0e13", lines: refined.lines };
  lastWs.onmessage({ data: JSON.stringify(stateWith(n11)) });
  check("écran « C'est au tour de » : … et dites incomplètes quand il en manque", byId.ilTag.textContent === "Voix retirée · paroles transcrites à l'oreille, incomplètes", byId.ilTag.textContent);

  // ---------- fiche de paroles contrôlée à l'oreille : le nombre de lignes change en cours de chanson ----------
  // Le message « lyrics » peut ajouter des lignes (h: 1, hw), en retirer, ou remplacer toute la fiche ; champ
  // « ear » en plus. La feuille refaite doit être celle qu'on aurait eue avec ces paroles depuis le début.
  function sheetNow() { return rowsOf("sheetIn") + " | " + byId.sheetIn.style.webkitTransform + " | " + segStyles(); }
  var plus = { found: true, rev: "0e20", ear: { said: 1, added: 2 }, lines: [
    { t: 10, end: 18, text: "un deux trois quatre cinq six sept huit", w: [10, 11, 12, 13, 14, 15, 16, 17] },
    { t: 25, end: 29, text: "ajoutée à l'oreille", h: 1, hw: [25, 26, 27], w: [25, 26, 27] },
    { t: 40, end: 44, text: "ligne du milieu" },
    { t: 50, end: 54, text: "encore ajoutée", h: 1 },
    { t: 60, end: 64, text: "sans temps de mots" }] };
  var n13 = song(13, false), vu;
  n13.lyrics = refined;
  lastWs.onmessage({ data: JSON.stringify(stateWith(n13)) });
  await wait(600);
  video.duration = 200; tvStarts();
  await at(41);
  check("avant le contrôle : trois lignes, la 2e est celle du moment", rowsOf("sheetIn") === "p1 cur f1", rowsOf("sheetIn"));
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 13, lyrics: plus }) });
  await wait(200);
  vu = sheetNow();
  check("lignes ajoutées en cours de chanson : cinq lignes, la 3e est celle du moment, balayée (25 %)", rowEls("sheetIn").length === 5 && rowsOf("sheetIn") === "p2 p1 cur f1 f2" && segStyles() === "25.0", vu);
  await at(62);
  check("plus loin : la 5e ligne est celle du moment", /cur$/.test(rowsOf("sheetIn")) && segStyles() === "50.0", sheetNow());
  lastWs.onmessage({ data: JSON.stringify({ t: "lyrics", qid: 13, lyrics: { found: true, heard: true, rev: "0e21", ear: { said: 0, instead: 1 }, lines: [plus.lines[0], plus.lines[4]] } }) });
  await wait(200);
  check("fiche remplacée par moins de lignes que la place où l'on en était : deux lignes, la 2e au moment", rowEls("sheetIn").length === 2 && rowsOf("sheetIn") === "p1 cur" && segStyles() === "50.0", sheetNow());
  sim.playing = true;
  var n14 = song(14, false);
  n14.lyrics = plus;
  lastWs.onmessage({ data: JSON.stringify(stateWith(n14)) });
  await wait(600);
  video.duration = 200; tvStarts();
  await at(41);
  await wait(1500);  // une feuille déjà à l'écran glisse vers sa place ; une feuille refaite s'y pose d'emblée
  check("la feuille refaite en cours de chanson est celle d'une chanson partie avec ces paroles", sheetNow() === vu, sheetNow() + "  //  " + vu);
  sim.playing = true;
  lastWs.onmessage({ data: JSON.stringify(stateWith(null)) });
  await wait(100);

  // ---------- graphisme de l'écran du PC, porté sur la TV le 2026-12-22 ----------
  // Qui chante en haut à gauche pendant la chanson, la ligne d'état de l'appli dessous ; l'image du clip,
  // floutée par le serveur du PC, derrière « C'est au tour de » ; les lignes trop longues repliées en parts égales.
  function shown(id) { return /(^| )show( |$)/.test(byId[id].className); }
  function send(s) { lastWs.onmessage({ data: JSON.stringify(s) }); }
  var ilBg = byId.ilBg, s0 = stateWith(null), n15 = song(15, false), s15 = stateWith(n15), vieux, bal;
  s0.line = "En préparation : Autre titre (Tom)";
  send(s0);
  check("accueil : la ligne d'état au bas de l'écran, le message d'état en haut à droite", on("line") && byId.lineText.textContent === s0.line && byId.status.style.top === "12px", byId.line.className + " " + byId.status.style.top);
  n15.by = "Léa"; n15.title = "Titre de la chanson"; n15.poster = "/media/" + ID + ".jpg";
  n15.lyrics = { found: true, rev: "9a01", lines: [
    { t: 10, end: 18, text: "un deux trois quatre cinq six sept huit" }, { t: 20, end: 24, text: "courte" },
    { t: 30, end: 34, text: "ligne", tr: "une traduction bien plus longue que la ligne" }, { t: 40, end: 44, text: "aaaa bbbb cccc dddd eeee ffff" }] };
  s15.line = "Ensuite : Tom — Autre titre";
  s15.queue = [{ qid: 16, by: "Tom", title: "Autre titre", status: "ready" }];
  send(s15);
  check("« C'est au tour de » : l'image floutée du clip est demandée au serveur du PC, cachée tant qu'elle n'est pas arrivée", ilBg.src === "http://pc/affiche/" + ID + ".jpg" && ilBg.style.display === "none", ilBg.src + " " + ilBg.style.display);
  ilBg.onload();
  check("image arrivée : affichée, une trace au journal", ilBg.style.display === "block" && has("affiche", function (r) { return r.ok === 1; }) === 1, ilBg.style.display);
  check("la ligne d'état est au bas de l'écran « C'est au tour de », plus tout en bas de l'écran", byId.ilNext.textContent === s15.line && !on("line"), byId.ilNext.textContent + " / " + byId.line.className);
  await wait(600);
  video.duration = 200; tvStarts(); video.currentTime = 5; video.fire("timeupdate");
  check("pendant la chanson : qui chante et le titre, en haut à gauche", byId.billWho.textContent === "Léa" && byId.billTitle.textContent === "Titre de la chanson", byId.billWho.textContent + " / " + byId.billTitle.textContent);
  check("début de chanson : la ligne d'état est sous le nom, pas au bas de l'écran", byId.nextup.textContent === s15.line && shown("nextup") && !on("line"), byId.nextup.className);
  check("message d'état : sous le QR code pendant la chanson", byId.status.style.top === "84px", byId.status.style.top);
  bal = rowEls("sheetIn").map(function (r) { return r.children.map(function (c) { return c.style.width || "-"; }).join("/"); }).join(" ");
  check("lignes trop longues : largeur réduite pour un repli en parts égales, comptée pour la taille de la ligne du moment ; lignes courtes intactes", bal === "8.24em - -/16.33em 6.16em", bal);
  check("après la mesure, les lignes redeviennent des blocs qui se replient", rowEls("sheetIn").every(function (r) { return r.children.every(function (c) { return !c.style.whiteSpace && !c.style.display; }); }));
  check("équilibrage tracé au journal", has("feuille : lignes équilibrées", function (r) { return r.n === 3 && r.sur === 5; }) === 1, JSON.stringify(reports.filter(function (r) { return r.ev === "feuille : lignes équilibrées"; }).slice(-2)));
  video.currentTime = 60; video.fire("timeupdate");
  check("milieu de chanson, ligne d'état reçue il y a moins de 8 s : encore visible", shown("nextup"), byId.nextup.className);
  await wait(8300);
  video.currentTime = 60; video.fire("timeupdate");
  check("milieu de chanson, 8 s après : la ligne d'état s'efface", !shown("nextup"), byId.nextup.className);
  video.currentTime = 180; video.fire("timeupdate");
  check("25 dernières secondes : elle revient annoncer la suite", shown("nextup"), byId.nextup.className);
  video.currentTime = 60; video.fire("timeupdate");
  check("retour au milieu de la chanson : effacée", !shown("nextup"), byId.nextup.className);
  s15.line = "En préparation : Autre titre (Tom), prête dans ~2 min";
  send(s15);
  check("la ligne d'état change en cours de chanson : elle se montre aussitôt", shown("nextup") && byId.nextup.textContent === s15.line, byId.nextup.textContent);
  vieux = ilBg.onload;
  var n16 = song(16, false), s16 = stateWith(n16);
  delete s16.line;
  s16.queue = [{ qid: 17, by: "Tom", title: "Autre titre", status: "ready" }];
  send(s16);
  check("chanson sans image : rien n'est demandé, le fond de couleur reste", !ilBg.src && ilBg.style.display === "none", ilBg.src + " " + ilBg.style.display);
  vieux();
  check("image de la chanson d'avant arrivée en retard : ignorée", ilBg.style.display === "none", ilBg.style.display);
  check("appli sans ligne d'état : la tête de la file annonce la suite", byId.ilNext.textContent === "Ensuite : Tom — Autre titre", byId.ilNext.textContent);
  var n17 = song(17, false);
  n17.poster = "/media/" + ID + ".jpg";
  send(stateWith(n17));
  ilBg.onerror();
  check("image introuvable (serveur du PC plus ancien) : le fond de couleur reste, une trace au journal", ilBg.style.display === "none" && has("affiche", function (r) { return r.ok === 0; }) === 1, ilBg.style.display);
  send(stateWith(null));
  await wait(100);

  check("aucune erreur JS, aucune erreur de feuille ni d'écoute",has("erreur JS") + has("feuille : erreur") + has("écoute : erreur") + has("horloge figée") === 0, JSON.stringify(reports.filter(function (r) { return /erreur/.test(r.ev); })));

  console.log(fails ? fails + " ÉCHEC(S)" : "TOUT EST BON");
  process.exit(fails ? 1 : 0);
}()).catch(function (e) { console.log("EXCEPTION " + (e && e.stack)); process.exit(2); });
