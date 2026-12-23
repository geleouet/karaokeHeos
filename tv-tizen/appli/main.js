// Coquille pour les TV Samsung sous Tizen (essayée sur une TV de 2016, Tizen 2.4, WebKit 538 : ES5 seulement).
// Comme celle de l'ancienne TV (../../tv-orsay/widget/Main.js), elle ne contient que l'amorce : l'écran lui-même
// est tv-orsay/live/boot.js, chargé depuis le PC, commun aux deux TV. Elle lui fournit ce qu'il attend :
// SERVER, l'élément #boot, et les touches de la télécommande par window.onTvKey(code, codes).
//
// Où est le PC : son adresse change avec le réseau. La coquille essaie ensemble la dernière qui a marché, celle
// inscrite à l'installation (__SERVER__, remplacé par installer.ps1) et celle que donne le relais, à qui le PC
// la dit (relay/relay.py, /tv/pc : réponse réservée aux appareils sortis par la même box). La première qui
// répond est retenue.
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
  var RETRY_MS = 5000, WATCH_MS = 15000;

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
      x.open("GET", url + "?t=" + new Date().getTime(), true);
      x.send(null);
    } catch (e5) { end(null); }
  }

  // done(adresse du PC), ou done("") si aucune ne répond
  function find(done) {
    var tried = {}, waiting = 0, over = false, last = "";
    function end(server) {
      if (over) { return; }
      over = true;
      if (server) { try { localStorage.setItem("pc", server); } catch (e6) {} }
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
      var pc = null;
      try { pc = JSON.parse(t).pc; } catch (e7) {}
      if (pc) { attempt("http://" + pc); }
      settle();
    });
    try { last = localStorage.getItem("pc"); } catch (e8) {}
    attempt(last);
    attempt(BUILT);
  }

  // Le PC peut démarrer après la TV : on cherche jusqu'à ce qu'il réponde, et boot.js n'est demandé qu'ensuite
  // (un <script> abandonné peut encore arriver plus tard, et l'écran serait lancé deux fois).
  function start() {
    find(function (server) {
      var s;
      if (!server) {
        say("PC introuvable. Lance le karaoké sur le PC, relié à la même box que la TV : cet écran se connectera tout seul.");
        setTimeout(start, RETRY_MS);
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
