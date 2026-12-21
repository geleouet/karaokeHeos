// Sonde ponctuelle : ce que coûte, sur le moteur de la TV, une feuille de paroles qui glisse en continu.
// À copier en live/sonde.js, appli TV à l'accueil ; à retirer ensuite. Aucun son, rien n'est joué.
// Constat de départ (sondes/ecoute-feuille.js, 2026-12-21) : 28 à 49 images par seconde quand seule la ligne
// du moment change, 9 à 12 quand la feuille glisse à chaque image. Cette sonde construit sa propre feuille
// (mêmes classes CSS que boot.js) par-dessus l'accueil et la fait aller et venir de 40 px à 30 px/s, 4 s par
// variante : fond (dégradé rond de l'écran d'écoute, fond uni, fond noir du karaoké avec le dégradé de la
// feuille) et façon de déplacer (top, translate, translate3d). Une ligne « sonde feuille » par variante dans
// le journal du PC : images par seconde, nombre de déplacements, place de la ligne du moment à la fin.
// S'arrête aussitôt si une chanson démarre. ES5 uniquement.
(function () {
  var K = window.karaokeSonde, D = document;
  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame;
  var RADIAL = "-webkit-radial-gradient(30% 20%, ellipse farthest-corner, #3b1d4f 0%, #14101f 60%)";
  var VARIANTS = [
    { nom: "écoute, dégradé rond, top", bg: RADIAL, lz: 1, move: "top" },
    { nom: "écoute, fond uni, top", bg: "#1b1230", lz: 1, move: "top" },
    { nom: "écoute, fond uni, translate", bg: "#1b1230", lz: 1, move: "t2d" },
    { nom: "écoute, fond uni, translate3d", bg: "#1b1230", lz: 1, move: "t3d" },
    { nom: "écoute, dégradé rond, translate3d", bg: RADIAL, lz: 1, move: "t3d" },
    { nom: "karaoké, fond noir, top", bg: "#000", lz: 0, move: "top" },
    { nom: "karaoké, fond noir, translate3d", bg: "#000", lz: 0, move: "t3d" },
    { nom: "écoute, fond uni, immobile", bg: "#1b1230", lz: 1, move: "none" }
  ];
  var TEXTS = ["Une ligne de paroles de longueur moyenne", "Эх, дороги, пыль да туман, холода, тревоги",
    "Une ligne plus longue, qui se replie sur deux lignes à l'écran de la télévision, comme dans une vraie chanson",
    "Ligne courte", "Encore une ligne de paroles pour remplir la feuille"];
  var CLS = ["s-line p2", "s-line p1", "s-line cur", "s-line f1", "s-line f2", "s-line f3"];
  var SEC = 4, CUR = 6;
  if (!K || !K.app || !raf) { return; }

  function rep(o) { o.ev = "sonde feuille"; K.report(o); }
  function div(cls, txt) {
    var e = D.createElement("div");
    if (cls) { e.className = cls; }
    if (txt) { e.appendChild(D.createTextNode(txt)); }
    return e;
  }
  function build(v, idx) {
    var root = div(), lab = div(null, "Essai d'affichage de la feuille de paroles, sans son : rien à faire (" + (idx + 1) + "/" + VARIANTS.length + ")");
    var box = div("sheet on"), inner = div("sheet-in"), rows = [], i, row, txt;
    root.style.cssText = "position:absolute;left:0;top:0;width:960px;height:540px;z-index:50;overflow:hidden;background:" + v.bg;
    lab.style.cssText = "position:absolute;left:38px;top:22px;width:880px;font-size:20px;line-height:26px;color:#a99fc2";
    if (v.lz) { box.style.cssText = "top:130px;bottom:auto;height:376px;background:none"; }
    for (i = 0; i < 30; i++) {
      row = div(i >= CUR - 2 && i < CUR + 4 ? CLS[i - CUR + 2] : "s-line");
      txt = div("s-text", TEXTS[i % TEXTS.length]);
      if (v.lz) { txt.style.cssText = "font-size:27px;line-height:33px"; }
      row.appendChild(txt);
      if (i % 3 === 0) { row.appendChild(div("s-tr", "une traduction en italique")); }
      inner.appendChild(row);
      rows.push(row);
    }
    box.appendChild(inner);
    root.appendChild(lab);
    root.appendChild(box);
    K.app.appendChild(root);
    return { root: root, box: box, inner: inner, rows: rows };
  }
  function place(move, inner, y) {
    if (move === "t2d") { inner.style.webkitTransform = "translate(0px," + y + "px)"; }
    else if (move === "t3d") { inner.style.webkitTransform = "translate3d(0px," + y + "px,0px)"; }
    else { inner.style.top = y + "px"; }
  }
  function run(idx) {
    var v, d, base, t0, frames = 0, moves = 0, lastY = null;
    if (idx >= VARIANTS.length) { rep({ quoi: "fin" }); return; }
    if (K.busy()) { rep({ quoi: "abandon : une chanson démarre" }); return; }
    v = VARIANTS[idx];
    d = build(v, idx);
    base = Math.round(d.box.clientHeight * 0.45 - (d.rows[CUR].offsetTop + d.rows[CUR].offsetHeight / 2));
    place(v.move === "none" ? "top" : v.move, d.inner, base);
    shown = d.root;
    t0 = new Date().getTime();
    function f() {
      var t = (new Date().getTime() - t0) / 1000, ph, y, r, b;
      try {
        if (t >= SEC || K.busy()) {
          r = d.rows[CUR].getBoundingClientRect();
          b = d.box.getBoundingClientRect();
          rep({ nom: v.nom, ips: Math.round(frames / Math.max(0.1, t)), deplacements: moves,
            curHaut: Math.round(r.top - b.top), curH: Math.round(r.height), cadre: Math.round(b.height), y: lastY, base: base });
          cleanup();
          run(idx + 1);
          return;
        }
        frames++;
        if (v.move !== "none") {
          ph = (t * 30) % 80;
          y = base - Math.round(ph < 40 ? ph : 80 - ph);
          if (y !== lastY) { lastY = y; moves++; place(v.move, d.inner, y); }
        }
        raf(f);
      } catch (e) { cleanup(); rep({ quoi: "erreur", nom: v.nom, msg: String(e && e.message) }); }
    }
    raf(f);
  }
  // la feuille d'essai recouvre l'écran : elle ne doit jamais y rester
  var shown = null;
  function cleanup() {
    if (shown && shown.parentNode) { shown.parentNode.removeChild(shown); }
    shown = null;
  }
  setTimeout(function () {
    rep({ quoi: "début", variantes: VARIANTS.length, secondes: SEC });
    try { run(0); } catch (e) { cleanup(); rep({ quoi: "erreur", msg: String(e && e.message) }); }
  }, 3000);
  setTimeout(cleanup, 50000);
})();
