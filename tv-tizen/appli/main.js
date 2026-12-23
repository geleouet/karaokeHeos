// Coquille pour les TV Samsung sous Tizen (essayée sur une TV de 2016, Tizen 2.4, WebKit 538 : ES5 seulement).
// Comme celle de l'ancienne TV (../../tv-orsay/widget/Main.js), elle ne contient que l'amorce : l'écran lui-même
// est tv-orsay/live/boot.js, chargé depuis le PC, commun aux deux TV. Elle lui fournit ce qu'il attend :
// SERVER, l'élément #boot, et les touches de la télécommande par window.onTvKey(code, codes).
//
// Où est le PC : son adresse change avec le réseau. La coquille essaie ensemble la dernière qui a marché, celle
// inscrite à l'installation (__SERVER__, remplacé par installer.ps1) et celle que donne le relais, à qui le PC
// la dit (relay/relay.py, /tv/pc : réponse réservée aux appareils sortis par la même box). La première qui
// répond est retenue.
// Si aucune ne répond (PC dans une autre maison, pare-feu fermé), tout passe par le relais (/e/<clé>/…), à condition
// que la TV soit reliée : elle affiche un code, on le tape sur la page des téléphones, « Relier une TV », et elle
// reçoit sa clé, gardée ensuite. La liaison directe reste toujours essayée d'abord.
var BUILT = "__SERVER__";
var RELAY = "https://karaoke.egaetan.me";
var SERVER = "";

// Noms des touches attendus par boot.js -> codes de Tizen
var KEYS = {
  KEY_LEFT: 37, KEY_UP: 38, KEY_RIGHT: 39, KEY_DOWN: 40, KEY_ENTER: 13,
  KEY_RED: 403, KEY_GREEN: 404, KEY_YELLOW: 405, KEY_BLUE: 406,
  KEY_PLAY: 415, KEY_PAUSE: 19, KEY_STOP: 413, KEY_FF: 417, KEY_RW: 412,
  KEY_RETURN: 10009, KEY_EXIT: 10182
};
var PLAY_PAUSE = 10252;  // une seule touche lecture/pause sur certaines télécommandes

(function () {
  var RETRY_MS = 3000, WATCH_MS = 15000;
  var pair = null;   // code affiché : { code, wait }
  var media = "";    // par le relais : adresse des vidéos, en HTTP simple

  // Le lecteur vidéo de cette TV refuse tout HTTPS (« erreur 4 », sans même joindre le site), alors que le reste de
  // la page y passe très bien. boot.js donne au lecteur SERVER + "/media/…" puis appelle load() : c'est là que
  // l'adresse est échangée. Le billet qu'elle contient n'ouvre que les vidéos, pas l'écran.
  (function () {
    var proto = window.HTMLMediaElement.prototype, load = proto.load;
    proto.load = function () {
      var src = this.getAttribute("src") || "", head = SERVER + "/media/";
      if (media && src.indexOf(head) === 0) { this.src = media + src.substring(head.length); }
      return load.call(this);
    };
  }());

  // Tizen ne donne à l'appli que les flèches, OK et Retour : les autres touches se demandent une à une.
  var wanted = ["ColorF0Red", "ColorF1Green", "ColorF2Yellow", "ColorF3Blue", "MediaPlay", "MediaPause",
                "MediaPlayPause", "MediaStop", "MediaFastForward", "MediaRewind"], i;
  for (i = 0; i < wanted.length; i++) {
    try { tizen.tvinputdevice.registerKey(wanted[i]); } catch (e) {}
  }
  // L'économiseur d'écran de la TV couvrirait l'accueil et le QR code entre deux chansons.
  try { webapis.appcommon.setScreenSaver(webapis.appcommon.AppCommonScreenSaverState.SCREEN_SAVER_OFF); } catch (e2) {}

  document.addEventListener("keydown", function (e) {
    var code = e.keyCode === PLAY_PAUSE ? KEYS.KEY_PLAY : e.keyCode;
    if (code === KEYS.KEY_RETURN) {
      try { tizen.application.getCurrentApplication().exit(); } catch (e3) {}
      return;
    }
    if (window.onTvKey) { window.onTvKey(code, KEYS); }
  }, false);

  function say(t) { document.getElementById("boot").textContent = t; }
  function recall(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } }
  function keep(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function parse(t) { try { return JSON.parse(t) || {}; } catch (e) { return {}; } }

  function sayCode() {
    var box = document.getElementById("boot"), c = document.createElement("div");
    say("PC introuvable sur ce réseau. S'il est ici, lance le karaoké dessus : cet écran se connectera tout seul. " +
        "S'il est ailleurs, ouvre la page du karaoké sur ton téléphone, touche « Relier une TV » tout en bas, et tape ce code :");
    c.className = "code";
    c.textContent = pair.code.substring(0, 3) + " " + pair.code.substring(3);
    box.appendChild(c);
  }

  // done(texte), ou done(null) si rien n'est venu en 4 s
  function get(url, done) {
    var x = new XMLHttpRequest(), over = false, timer;
    function end(v) {
      if (over) { return; }
      over = true;
      clearTimeout(timer);
      done(v);
    }
    x.onload = function () { end(x.status === 200 ? x.responseText : null); };
    x.onerror = function () { end(null); };
    timer = setTimeout(function () { end(null); try { x.abort(); } catch (e4) {} }, 4000);
    try {
      x.open("GET", url + (url.indexOf("?") < 0 ? "?t=" : "&t=") + new Date().getTime(), true);
      x.send(null);
    } catch (e5) { end(null); }
  }

  // done(adresse où joindre le PC), ou done("") : directement, sinon par le relais
  function find(done) {
    findDirect(function (server) {
      var key = recall("cle"), far = RELAY + "/e/" + key;
      if (server || !key) { done(server); return; }
      get(far + "/billet", function (t) {
        var ticket = parse(t).media;
        if (!ticket) { done(""); return; }
        media = RELAY.replace(/^https/, "http") + "/m/" + ticket + "/";
        get(far + "/ping", function (p) { done(p === "pong" ? far : ""); });
      });
    });
  }
  function findDirect(done) {
    var tried = {}, waiting = 0, over = false;
    function end(server) {
      if (over) { return; }
      over = true;
      if (server) { keep("pc", server); }
      done(server);
    }
    function settle() { waiting--; if (!waiting) { end(""); } }
    function attempt(server) {
      if (!/^http:\/\/[\w.:\-]+$/.test(server || "") || tried[server]) { return; }
      tried[server] = true;
      waiting++;
      get(server + "/ping", function (t) { if (t === "pong") { end(server); } settle(); });
    }
    waiting++;
    get(RELAY + "/tv/pc", function (t) {
      var pc = parse(t).pc;
      if (pc) { attempt("http://" + pc); }
      settle();
    });
    attempt(recall("pc"));
    attempt(BUILT);
  }

  // Un tour de la mise en relation : demander un code, puis la clé qui lui répond. next(vrai) si la clé est là.
  function askKey(next) {
    get(RELAY + "/tv/lier" + (pair ? "?wait=" + encodeURIComponent(pair.wait) : ""), function (t) {
      var a = parse(t);
      if (a.key) { keep("cle", a.key); pair = null; next(true); return; }
      if (a.code) { pair = a; sayCode(); }
      else if (t === null) {   // code expiré, ou pas d'accès à Internet : on repart de zéro au prochain tour
        pair = null;
        say("PC introuvable. Lance le karaoké sur le PC, relié à la même box que la TV : cet écran se connectera tout seul.");
      }
      next(false);
    });
  }

  // Le PC peut démarrer après la TV : on cherche jusqu'à ce qu'il réponde, et boot.js n'est demandé qu'ensuite
  // (un <script> abandonné peut encore arriver plus tard, et l'écran serait lancé deux fois).
  function start() {
    find(function (server) {
      var s;
      if (!server) {
        askKey(function (linked) { setTimeout(start, linked ? 0 : RETRY_MS); });
        return;
      }
      SERVER = server;
      s = document.createElement("script");
      s.onload = function () { setTimeout(watch, WATCH_MS); };
      s.onerror = function () {
        s.parentNode.removeChild(s);
        say("L'écran n'a pas pu être chargé depuis le PC, nouvel essai…");
        setTimeout(start, RETRY_MS);
      };
      s.src = SERVER + "/tv/boot.js?t=" + new Date().getTime();
      document.getElementsByTagName("head")[0].appendChild(s);
    });
  }

  // Le PC a changé d'adresse pendant que l'appli est ouverte : boot.js relit SERVER à chaque nouvel essai de
  // liaison, il suffit donc de le mettre à jour.
  function watch() {
    get(SERVER + "/ping", function (t) {
      if (t === "pong") { setTimeout(watch, WATCH_MS); return; }
      find(function (server) {
        if (server) { SERVER = server; }
        setTimeout(watch, WATCH_MS);
      });
    });
  }

  start();
}());
