// Sonde ponctuelle : l'écran d'écoute et la feuille de paroles sur le vrai moteur de la TV, sans l'ampli.
// À copier en live/sonde.js, appli TV à l'accueil ; à retirer ensuite. Affiche un faux morceau pendant 24 s
// (rien n'est joué, aucun son), d'abord avec le balayage de la ligne du moment, puis en feuille « à l'estime »
// qui glisse en continu. Toutes les 3 s, une ligne « sonde écoute » part dans le journal du PC : images par
// seconde, position de la feuille, ligne du moment (place dans le cadre, taille, dégradés), barre d'avancement.
// Ne fait rien si une chanson joue, ni si l'ampli joue un vrai morceau. ES5 uniquement.
(function () {
  var K = window.karaokeSonde, D = document;
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame;
  var frames = 0, mark = 0, markAt = 0, tries = 0, steps = 0, n = 0, phase = "", timer = null;
  var TEXTS = [
    ["Ceci est un essai de l'écran d'écoute", null],
    ["La ligne du moment est plus grande et se colore", null],
    ["Une ligne très longue, pour voir comment le texte se replie sur deux lignes à l'écran de la télévision", "Une traduction en italique, sous la ligne"],
    ["Les lignes voisines restent visibles", null],
    ["Эх, дороги, пыль да туман, холода, тревоги да степной бурьян", "Ekh, dorogui, pyl da touman"],
    ["La feuille glisse à chaque ligne", null],
    ["Et la barre du bas avance avec le morceau", null],
    ["Encore une ligne très longue, la deuxième, qui doit elle aussi se replier sans rien casser autour d'elle", null],
    ["Septième ligne courte", "avec sa traduction"],
    ["Huitième ligne", null],
    ["Neuvième ligne, un peu plus longue que la précédente", null],
    ["Dixième ligne", null],
    ["Onzième ligne", null],
    ["Dernière ligne de l'essai", null]
  ];
  if (!K || !K.listen || !raf) { return; }

  function $(id) { return D.getElementById(id); }
  function isOn(id) { return /(^| )on( |$)/.test($(id).className) ? 1 : 0; }
  function rep(o) { o.ev = "sonde écoute"; K.report(o); }
  function count() { frames++; raf(count); }
  // count lignes, une toutes les 2 s à partir de 2 s (les textes sont repris en boucle)
  function lines(count) {
    var out = [], i, l, x;
    for (i = 0; i < count; i++) {
      x = TEXTS[i % TEXTS.length];
      l = { t: 2 + i * 2, end: 3.8 + i * 2, text: x[0] };
      if (x[1]) { l.tr = x[1]; }
      out.push(l);
    }
    return out;
  }
  // La feuille à l'estime est essayée sur une longue chanson (70 lignes) prise en son milieu (80 s) : c'est
  // là que la fenêtre de lignes et le calque déplacé par le processeur graphique sont mis à l'épreuve.
  function track(id, loose) {
    var ly = { found: true, rev: id, lines: lines(loose ? 70 : TEXTS.length) };
    if (loose) { ly.loose = true; }
    return { id: id, title: "Essai de l'écran d'écoute", artist: "Sonde de 24 secondes, sans son : rien à faire", album: "",
             cover: null, duration: loose ? 150 : 40, pos: loose ? 80 : 0, playing: true, lyrics: ly };
  }
  function snap() {
    var now = new Date().getTime(), inner = $("lzSheetIn"), box = $("lzSheet"), rows = inner.childNodes;
    var o = { phase: phase, n: ++n }, cur = -1, vis = 0, i, r, b, segs, pc = [];
    o.ips = Math.round((frames - mark) * 1000 / Math.max(1, now - markAt));
    mark = frames;
    markAt = now;
    o.ecran = isOn("listen");
    o.feuille = box.className;
    o.top = inner.style.top;
    o.tr = inner.style.webkitTransform;
    o.hautFeuille = inner.offsetHeight;
    for (i = 0; i < rows.length; i++) {
      if (/ cur/.test(rows[i].className)) { cur = i; }
      if (rows[i].className !== "s-line") { vis++; }
    }
    o.lignes = rows.length;
    o.visibles = vis;
    o.cur = cur;
    if (cur >= 0) {
      r = rows[cur].getBoundingClientRect();
      b = box.getBoundingClientRect();
      o.curHaut = Math.round(r.top - b.top);
      o.curH = Math.round(r.height);
      o.cadre = Math.round(b.height);
      o.curVis = window.getComputedStyle(rows[cur], null).visibility;
      o.taille = window.getComputedStyle(rows[cur].firstChild, null).fontSize;
      segs = rows[cur].firstChild.getElementsByTagName("span");
      for (i = 0; i < segs.length; i++) {
        pc.push(((/([0-9.]+)%/.exec(segs[i].style.backgroundImage || "") || [0, "?"])[1]) + "/" + segs[i].offsetWidth);
      }
      o.segs = pc;
      if (segs.length) { o.clip = window.getComputedStyle(segs[0], null).webkitBackgroundClip; }
    }
    if (rows.length) { o.loinVis = window.getComputedStyle(rows[rows.length - 1], null).visibility; }
    o.barre = $("prog").className + " " + $("progIn").style.width;
    rep(o);
  }
  function step() {
    steps++;
    try { snap(); } catch (e) { rep({ quoi: "erreur de mesure", msg: String(e && e.message) }); }
    if (steps === 4) { phase = "estime"; K.listen(track("sonde-2", true)); }
    if (steps === 8) {
      clearInterval(timer);
      K.listen(null);
      rep({ quoi: "fin", accueil: isOn("idle"), ecoute: isOn("listen") });
    }
  }
  function start() {
    if (K.busy()) { rep({ quoi: "abandon : une chanson joue" }); return; }
    if (!K.listen(track("sonde-1", false))) {
      if (++tries < 15) { setTimeout(start, 1000); }
      else { rep({ quoi: "abandon : pas d'état reçu, ou l'ampli joue un vrai morceau" }); }
      return;
    }
    phase = "balayage";
    rep({ quoi: "début", essais: tries });
    mark = frames;
    markAt = new Date().getTime();
    timer = setInterval(step, 3000);
  }
  raf(count);
  setTimeout(start, 3000);
})();
