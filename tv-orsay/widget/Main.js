// Coquille installée sur la TV (Orsay 2014, moteur ES5 : ni let/const, ni fonctions fléchées).
// Elle ne contient rien d'autre que l'amorce : tout le reste est chargé depuis le PC
// (live/boot.js), ce qui permet de faire évoluer l'écran sans resynchroniser la TV.
// __SERVER__ est remplacé par sync_server.py au moment où il fabrique le zip.
var SERVER = "__SERVER__";
var widgetAPI = null;
var tvKey = null;
var Main = {};

Main.say = function (t) {
  document.getElementById("boot").innerHTML = t;
};

Main.onLoad = function () {
  try {
    widgetAPI = new Common.API.Widget();
    tvKey = new Common.API.TVKeyValue();
    widgetAPI.sendReadyEvent(); // sans cet appel, Smart Hub ferme l'appli au bout de quelques secondes
  } catch (e) {}
  document.getElementById("anchor").focus();

  var loaded = false;
  var s = document.createElement("script");
  s.onload = function () { loaded = true; };
  s.onerror = function () {
    Main.say("PC injoignable (" + SERVER + ").<br/>Lance le serveur sur le PC puis relance l'appli.");
  };
  s.src = SERVER + "/tv/boot.js?t=" + new Date().getTime();
  document.getElementsByTagName("head")[0].appendChild(s);
  setTimeout(function () {
    if (!loaded) { Main.say("Pas de réponse de " + SERVER + "…"); }
  }, 8000);
};

// Les touches de la télécommande arrivent sur l'ancre ; boot.js peut définir window.onTvKey.
// RETURN et EXIT gardent leur comportement par défaut (retour à Smart Hub / à la TV).
Main.keyDown = function () {
  var code = window.event ? window.event.keyCode : 0;
  if (window.onTvKey) { window.onTvKey(code, tvKey); }
};
