// Sonde ponctuelle : ce que coûte, sur le moteur de la TV, le balayage de couleur de la ligne du moment
// dans une feuille de paroles, et si la copie orange du texte tombe bien sur le texte blanc.
// À copier en live/sonde.js, appli TV à l'accueil ; à retirer ensuite. Aucun son, rien n'est joué.
// La sonde construit sa propre feuille (mêmes classes CSS que boot.js : sheet, sheet-in, s-line, s-seg,
// s-fill, l-seg) par-dessus l'accueil, sur fond noir comme pendant une chanson, 4 s par variante :
//   1. calque (translate3d) immobile, balayage par copie orange (s-fill) : le cas d'une chanson du karaoké ;
//   2. le même pendant que la feuille glisse (changement de ligne) ;
//   3. calque immobile, balayage par dégradé découpé par le texte (l-seg) ;
//   4. hors calque (top), dégradé découpé : l'affichage du mode écoute au 2026-12-21.
// Une ligne « sonde balayage » par variante dans le journal du PC : images par seconde, et pour la copie
// orange sa place par rapport au texte (écarts à gauche et en haut, largeur obtenue et attendue).
// S'arrête aussitôt si une chanson démarre. ES5 uniquement.
(function () {
  var K = window.karaokeSonde, D = document;
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame;
  var VARIANTS = [
    { nom: "calque immobile, copie orange", layer: 1, fill: 1, glide: 0 },
    { nom: "calque qui glisse, copie orange", layer: 1, fill: 1, glide: 1 },
    { nom: "calque immobile, dégradé découpé", layer: 1, fill: 0, glide: 0 },
    { nom: "hors calque, dégradé découpé", layer: 0, fill: 0, glide: 0 }
  ];
  var ROWS = [
    ["s-line p2", "Une ligne déjà chantée, presque effacée", null],
    ["s-line p1", "La ligne précédente", "sa traduction en italique"],
    ["s-line cur", null, "Ekh, dorogui, pyl da touman"],
    ["s-line f1", "La ligne suivante, à venir", null],
    ["s-line f2", "Encore une ligne à venir", "avec sa traduction"],
    ["s-line f3", "Et une dernière, tout en bas", null]
  ];
  var CUR = ["Эх, дороги, пыль да туман, холода, тревоги", "да степной бурьян, знать не можешь"];
  var SEC = 4, shown = null;
  if (!K || !K.app || !raf) { return; }

  function rep(o) { o.ev = "sonde balayage"; K.report(o); }
  function node(tag, cls, txt) {
    var e = D.createElement(tag);
    if (cls) { e.className = cls; }
    if (txt) { e.appendChild(D.createTextNode(txt)); }
    return e;
  }
  function cleanup() {
    if (shown && shown.parentNode) { shown.parentNode.removeChild(shown); }
    shown = null;
  }
  function build(v, idx) {
    var root = node("div"), lab = node("div", null, "Essai d'affichage des paroles, sans son : rien à faire (" + (idx + 1) + "/" + VARIANTS.length + ")");
    var box = node("div", "sheet on sweep win"), inner = node("div", "sheet-in"), segs = [], i, j, row, txt, seg, fill;
    root.style.cssText = "position:absolute;left:0;top:0;width:960px;height:540px;z-index:50;overflow:hidden;background:#000";
    lab.style.cssText = "position:absolute;left:38px;top:22px;width:880px;font-size:20px;line-height:26px;color:#a99fc2";
    for (i = 0; i < ROWS.length; i++) {
      row = node("div", ROWS[i][0]);
      txt = node("div", "s-text", ROWS[i][1]);
      if (!ROWS[i][1]) {
        for (j = 0; j < CUR.length; j++) {
          if (j) { txt.appendChild(D.createElement("br")); }
          seg = node("span", v.fill ? "s-seg" : "l-seg", CUR[j]);
          fill = null;
          if (v.fill) { fill = node("span", "s-fill", CUR[j]); seg.appendChild(fill); }
          txt.appendChild(seg);
          segs.push({ el: seg, fill: fill });
        }
      }
      row.appendChild(txt);
      if (ROWS[i][2]) { row.appendChild(node("div", "s-tr", ROWS[i][2])); }
      inner.appendChild(row);
    }
    box.appendChild(inner);
    root.appendChild(lab);
    root.appendChild(box);
    K.app.appendChild(root);
    return { root: root, box: box, inner: inner, segs: segs };
  }
  function place(v, inner, y) {
    if (v.layer) { inner.style.webkitTransform = "translate3d(0px," + y + "px,0px)"; }
    else { inner.style.top = y + "px"; }
  }
  // p de 0 à 1 le long des deux lignes affichées, comme paintSweep de boot.js
  function sweep(d, p) {
    var total = 0, acc = 0, x, i, q, w;
    for (i = 0; i < d.segs.length; i++) { total += d.segs[i].w; }
    x = p * total;
    for (i = 0; i < d.segs.length; i++) {
      w = d.segs[i].w;
      q = (Math.max(0, Math.min(1, (x - acc) / w)) * 100).toFixed(1);
      acc += w;
      if (q !== d.segs[i].last) {
        d.segs[i].last = q;
        if (d.segs[i].fill) { d.segs[i].fill.style.width = q + "%"; }
        else { d.segs[i].el.style.backgroundImage = "-webkit-linear-gradient(left, #ffb347 " + q + "%, #ffffff " + q + "%)"; }
      }
    }
  }
  function geometry(d) {
    var out = [], i, a, b;
    for (i = 0; i < d.segs.length; i++) {
      a = d.segs[i].el.getBoundingClientRect();
      if (d.segs[i].fill) {
        b = d.segs[i].fill.getBoundingClientRect();
        out.push({ texte: Math.round(a.width), h: Math.round(a.height), gauche: Math.round(b.left - a.left), haut: Math.round(b.top - a.top),
          largeur: Math.round(b.width), attendue: Math.round(a.width * parseFloat(d.segs[i].last) / 100), hFill: Math.round(b.height),
          copie: d.segs[i].fill.scrollWidth });
      } else {
        out.push({ texte: Math.round(a.width), h: Math.round(a.height), pc: d.segs[i].last,
          clip: window.getComputedStyle(d.segs[i].el, null).webkitBackgroundClip });
      }
    }
    return out;
  }
  function run(idx) {
    var v, d, i, t0, frames = 0, lastY = null, base = 40, geo = null;
    if (idx >= VARIANTS.length) { rep({ quoi: "fin" }); return; }
    if (K.busy()) { rep({ quoi: "abandon : une chanson démarre" }); return; }
    // les paroles du morceau que l'ampli joue sont à l'écran : on ne les recouvre pas pour un essai
    if (K.listening && K.listening()) { rep({ quoi: "abandon : mode écoute à l'écran" }); return; }
    v = VARIANTS[idx];
    d = build(v, idx);
    shown = d.root;
    for (i = 0; i < d.segs.length; i++) { d.segs[i].w = d.segs[i].el.offsetWidth || 1; d.segs[i].last = ""; }
    place(v, d.inner, base);
    t0 = new Date().getTime();
    function f() {
      var t = (new Date().getTime() - t0) / 1000, ph, y;
      try {
        if (t >= SEC || K.busy() || (K.listening && K.listening())) {
          rep({ nom: v.nom, ips: Math.round(frames / Math.max(0.1, t)), segs: geo || geometry(d),
            hautFeuille: d.inner.offsetHeight, cadre: d.box.clientHeight });
          cleanup();
          run(idx + 1);
          return;
        }
        frames++;
        sweep(d, t / SEC);
        if (v.glide) {
          ph = (t * 30) % 80;
          y = base - Math.round(ph < 40 ? ph : 80 - ph);
          if (y !== lastY) { lastY = y; place(v, d.inner, y); }
        }
        if (!geo && t >= SEC * 0.6) { geo = geometry(d); }  // mesure en plein balayage (60 %)
        raf(f);
      } catch (e) { cleanup(); rep({ quoi: "erreur", nom: v.nom, msg: String(e && e.message) }); }
    }
    raf(f);
  }
  setTimeout(function () {
    rep({ quoi: "début", variantes: VARIANTS.length, secondes: SEC });
    try { run(0); } catch (e) { cleanup(); rep({ quoi: "erreur", msg: String(e && e.message) }); }
  }, 3000);
  setTimeout(cleanup, 40000);
})();
