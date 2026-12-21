// Sonde ponctuelle du 2026-12-21 : que sait faire tourner le moteur JavaScript de la TV, et à quelle vitesse ?
// Silencieuse (rien n'est joué), quelques secondes. Le même fichier tourne sous node sur le PC pour comparer :
//   node -e "console.log(JSON.stringify(require(process.argv[1])()))" sonde.js
var karaokeBench = function () {
  function now() { return new Date().getTime(); }
  var r = {}, t, i, x, a, seed, s, o, n;

  // calcul flottant
  t = now(); x = 0;
  for (i = 0; i < 1000000; i++) { x += Math.sqrt(i) * Math.sin(i); }
  r.calcul = now() - t;

  // tri de 50 000 nombres (suite pseudo-aléatoire fixe)
  a = []; seed = 12345;
  for (i = 0; i < 50000; i++) { seed = (seed * 1103515245 + 12345) % 2147483648; a.push(seed); }
  t = now();
  a.sort(function (p, q) { return p - q; });
  r.tri = now() - t;

  // texte : JSON de 5 000 objets, aller et retour, 5 fois
  a = [];
  for (i = 0; i < 5000; i++) { a.push({ id: i, name: "chanson " + i, tags: ["a", "b", String(i % 7)], t: i * 1.5 }); }
  t = now(); n = 0;
  for (i = 0; i < 5; i++) { s = JSON.stringify(a); n += JSON.parse(s).length; }
  r.json = now() - t;
  r.jsonKo = Math.round(s.length / 1024);

  // création de 200 000 petits objets
  t = now(); a = []; x = 0;
  for (i = 0; i < 200000; i++) { a.push({ a: i, b: i + 1 }); }
  for (i = 0; i < a.length; i++) { x += a[i].b; }
  r.objets = now() - t;

  // chaînes : découpe et recollage
  o = "";
  for (i = 0; i < 2000; i++) { o += "mot" + i + " "; }
  t = now();
  for (i = 0; i < 200; i++) { s = o.split(" ").reverse().join(" ").toUpperCase().replace(/MOT1/g, "x"); }
  r.chaines = now() - t;
  return r;
};

if (typeof module !== "undefined") { module.exports = karaokeBench; }

if (typeof window !== "undefined" && window.karaokeSonde) {
  (function () {
    var K = window.karaokeSonde, D = document;

    function has() {
      var names = ["Promise", "Map", "Set", "WeakMap", "Symbol", "Proxy", "ArrayBuffer", "Uint8Array", "Float32Array",
                   "Worker", "WebAssembly", "fetch", "MutationObserver", "WebKitMutationObserver", "indexedDB",
                   "openDatabase", "sessionStorage", "FileReader", "Blob", "FormData", "URL", "webkitURL",
                   "Intl", "TextEncoder", "crypto", "performance", "matchMedia", "postMessage", "EventSource",
                   "Notification", "SpeechSynthesisUtterance", "webkitSpeechRecognition", "Audio", "DOMParser"];
      var yes = [], no = [], i;
      for (i = 0; i < names.length; i++) { (typeof window[names[i]] !== "undefined" ? yes : no).push(names[i]); }
      return { oui: yes.join(" "), non: no.join(" ") };
    }
    function es5() {
      var o = [];
      o.push("bind:" + (typeof Function.prototype.bind));
      o.push("keys:" + (typeof Object.keys));
      o.push("defineProperty:" + (typeof Object.defineProperty));
      o.push("forEach:" + (typeof Array.prototype.forEach));
      o.push("isArray:" + (typeof Array.isArray));
      o.push("trim:" + (typeof String.prototype.trim));
      o.push("JSON:" + (typeof JSON));
      o.push("classList:" + (typeof D.documentElement.classList));
      o.push("querySelector:" + (typeof D.querySelector));
      o.push("dataset:" + (typeof D.documentElement.dataset));
      o.push("pushState:" + (typeof (window.history && window.history.pushState)));
      o.push("perfNow:" + (typeof (window.performance && window.performance.now)));
      return o.join(" ");
    }
    function graphics() {
      var c = D.createElement("canvas"), st = D.documentElement.style, o = {}, gl = null, names = ["webgl", "experimental-webgl"], i;
      try { o.canvas2d = c.getContext && c.getContext("2d") ? 1 : 0; } catch (e) { o.canvas2d = "erreur"; }
      for (i = 0; i < names.length && !gl; i++) { try { gl = c.getContext(names[i]); } catch (e2) { gl = null; } }
      o.webgl = gl ? 1 : 0;
      try { o.svg = D.createElementNS && D.createElementNS("http://www.w3.org/2000/svg", "svg").createSVGRect ? 1 : 0; } catch (e3) { o.svg = "erreur"; }
      o.transform = "webkitTransform" in st ? 1 : 0;
      o.transform3d = "webkitPerspective" in st ? 1 : 0;
      o.transition = "webkitTransition" in st ? 1 : 0;
      o.animation = "webkitAnimation" in st ? 1 : 0;
      o.filter = "webkitFilter" in st ? 1 : 0;
      o.columns = "webkitColumnCount" in st ? 1 : 0;
      o.boxShadow = "boxShadow" in st ? 1 : 0;
      o.fontFace = typeof window.CSSFontFaceRule !== "undefined" ? 1 : 0;
      return o;
    }
    function dom() {
      var box = D.createElement("div"), t = new Date().getTime(), i, d, h;
      box.style.cssText = "position:absolute;left:-3000px;top:0;width:800px;visibility:hidden";
      K.app.appendChild(box);
      for (i = 0; i < 1500; i++) { d = D.createElement("div"); d.appendChild(D.createTextNode("ligne " + i)); box.appendChild(d); }
      h = box.offsetHeight;
      K.app.removeChild(box);
      return { ms: new Date().getTime() - t, hauteur: h };
    }

    setTimeout(function () {
      var o, m;
      if (K.busy()) { K.report({ ev: "sonde moteur", quoi: "abandon : une chanson est en cours" }); return; }
      try { o = has(); K.report({ ev: "sonde moteur", quoi: "présent", liste: o.oui }); K.report({ ev: "sonde moteur", quoi: "absent", liste: o.non }); }
      catch (e) { K.report({ ev: "sonde moteur", quoi: "erreur liste", err: String(e && e.message) }); }
      try { K.report({ ev: "sonde moteur", quoi: "langage", liste: es5() }); } catch (e1) {}
      try { o = graphics(); o.ev = "sonde moteur"; o.quoi = "graphisme"; K.report(o); } catch (e2) { K.report({ ev: "sonde moteur", quoi: "erreur graphisme", err: String(e2 && e2.message) }); }
      try {
        m = window.performance && window.performance.memory;
        K.report({ ev: "sonde moteur", quoi: "machine", coeurs: navigator.hardwareConcurrency || "?", plateforme: navigator.platform,
                   tasMaxMo: m ? Math.round(m.jsHeapSizeLimit / 1048576) : "?", tasUtiliseMo: m ? Math.round(m.usedJSHeapSize / 1048576) : "?",
                   dpr: window.devicePixelRatio || "?" });
      } catch (e3) {}
      // les mesures de vitesse bloquent l'écran quelques secondes : on les lance après les listes
      setTimeout(function () {
        var r;
        try { r = karaokeBench(); r.ev = "sonde moteur"; r.quoi = "vitesse (ms)"; K.report(r); }
        catch (e4) { K.report({ ev: "sonde moteur", quoi: "erreur vitesse", err: String(e4 && e4.message) }); }
        try { r = dom(); r.ev = "sonde moteur"; r.quoi = "dom 1500 lignes"; K.report(r); } catch (e5) {}
        K.report({ ev: "sonde moteur", quoi: "fin" });
      }, 500);
    }, 3000);
  }());
}
