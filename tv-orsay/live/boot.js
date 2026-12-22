// Écran karaoké de la TV Samsung (Orsay 2014), chargé par la coquille à chaque lancement.
// C'est le pendant de app/static/tv.html, récrit pour ce moteur :
//   - ES5 uniquement (WebKit 537.42) : ni let/const, ni fonctions fléchées, ni Promise, ni variables CSS ;
//   - fenêtre fixe de 960x540, donc mise en page en pixels ;
//   - pas de pictogrammes dans la police de la TV.
// SERVER vient de la coquille (widget/Main.js). Le PC relaie /ws/tv et /qr.svg vers karaoke.py
// et sert lui-même /media/ (sync_server.py). Seul le H.264 + AAC est lisible ici : un fichier
// AV1 ne déclenche aucune erreur, il reste à 0 s, d'où le chien de garde.
//
// Protocole : reçoit {t:"state"}, {t:"toast"}, {t:"lyrics", qid, lyrics} (paroles affinées en cours de
// chanson) et {t:"listen", id, pos, playing, duration} (mode écoute : où en est le morceau que l'ampli joue) ;
// envoie {t:"ended"|"error"|"skip", qid}. La liaison s'ouvre sur /ws/tv?ctl=1 : l'écran sait appliquer les
// réglages faits depuis les téléphones, {t:"ctl", do:"pause"|"voice"|"lyrics", dir, qid, by} (voir onCtl).
// Télécommande : haut/bas = paroles plus tôt/plus tard, droite = chanson suivante, OK = pause,
// touches de couleur = niveau de voix (rouge sans voix, vert voix moyenne, jaune voix d'origine), bleu =
// affichage des paroles (feuille ou deux lignes).
// Paroles d'une chanson : en feuille « façon Deezer » (plusieurs lignes, celle du moment agrandie et balayée,
// mot à mot quand les temps existent ; sans balayage si lyrics.loose, temps à l'estime), ou sur deux lignes
// (l'affichage d'origine, gardé comme repli, touche bleue). Mode écoute (state.listen, quand le karaoké se
// tait) : la même feuille pour le morceau que l'ampli joue.
// Graphisme : celui de l'écran du PC (tv.html, « qui chante affiché en haut, paroles plus lisibles, tour annoncé
// sur l'image du clip »), porté le 2026-12-22 avec ce que ce moteur sait faire. Ce qui diffère : la police reste
// celle de la TV ; l'image du clip est floutée par le PC (sync_server.py, /affiche/) et non par un filtre ; les
// lettres de la feuille ont une ombre nette au lieu d'une ombre douce, et le voile sous elles reste plus sombre.
(function () {
  var D = document;
  var INTERLUDE_SEC = 6;
  var WATCHDOG_MS = 12000;

  function $(id) { return D.getElementById(id); }
  function el(tag, cls, txt) {
    var e = D.createElement(tag);
    if (cls) { e.className = cls; }
    if (txt !== undefined && txt !== null) { e.appendChild(D.createTextNode(txt)); }
    return e;
  }
  function clear(n) { while (n.firstChild) { n.removeChild(n.firstChild); } }
  function toggle(n, cls, on) {
    var list = n.className ? n.className.split(/\s+/) : [], out = [], i;
    for (i = 0; i < list.length; i++) { if (list[i] && list[i] !== cls) { out.push(list[i]); } }
    if (on) { out.push(cls); }
    n.className = out.join(" ");
  }
  // Retire les pictogrammes (ex. le symbole « suivant » des toasts), absents de la police de la TV
  // et écrit en toutes lettres les flèches haut et bas (« ↑ / ↓ pour les recaler ») : ce sont les touches de
  // la télécommande, et rien ne garantit que la police de la TV ait ces deux signes.
  function clean(t) {
    return String(t || "").replace(/\u2191/g, "haut").replace(/\u2193/g, "bas")
      .replace(/[\u2300-\u23ff\u2600-\u27bf\ud800-\udfff\ufe0f]/g, "").replace(/^\s+/, "");
  }

  // ---------- journal côté PC et rechargement à chaud ----------
  // Compte rendu au PC : une image dont l'adresse porte le message. Les seize dernières restent référencées :
  // sans cela, rien ne retient l'image tant que sa requête n'est pas partie. Le 2026-12-21, un « ws ouvert »
  // n'est jamais arrivé au journal alors que la liaison marchait (cause non établie ; ceci écarte la plus simple).
  var reportImgs = [], reportN = 0;
  function report(o) {
    var img;
    try {
      img = new Image();
      reportImgs[reportN++ % 16] = img;
      img.src = SERVER + "/report?d=" + encodeURIComponent(JSON.stringify(o)) + "&t=" + new Date().getTime();
    } catch (e) {}
  }
  window.onerror = function (msg, url, line) { report({ ev: "erreur JS", msg: String(msg), line: line }); };

  // Rechargement à chaud quand live/ change sur le PC, mais jamais au milieu d'une chanson :
  // elle repartirait du début. On attend alors le retour à l'accueil.
  // Et jamais non plus une fois qu'une vidéo a été jouée : le 2026-12-20, un rechargement après cinq chansons
  // et vingt minutes a fait quitter l'appli sur la TV. Le nouveau code attend alors le prochain lancement.
  var version = null, reloadPending = false, playedCount = 0, reloadSkipped = false;
  function maybeReload() {
    if (!reloadPending || currentQid !== null) { return; }
    if (playedCount === 0) { location.reload(); return; }
    if (!reloadSkipped) { reloadSkipped = true; report({ ev: "rechargement remis au prochain lancement", chansons: playedCount }); }
  }
  setInterval(function () {
    var x = new XMLHttpRequest();
    x.onreadystatechange = function () {
      if (x.readyState !== 4 || x.status !== 200) { return; }
      if (version === null) { version = x.responseText; }
      else if (version !== x.responseText) { reloadPending = true; maybeReload(); }
    };
    x.open("GET", SERVER + "/tv/version?t=" + new Date().getTime(), true);
    x.send(null);
  }, 2000);

  // ---------- page ----------
  // Couleurs de l'écran du PC : le rose (#ff4f8b) pour les personnes (qui chante, qui a ajouté), l'ambre (AMBER)
  // pour ce qui se chante à l'instant et pour le code de la salle ; texte #fbf7ff, texte discret #b9aed4.
  // Les fonds en lueurs sont écrits deux fois, d'abord sous la forme que ce moteur affiche depuis le début, puis
  // sous la forme fidèle à l'écran du PC (plusieurs lueurs, tailles en pixels) : il garde la dernière qu'il comprend.
  var AMBER = "#ffbe55";
  // Ombre douce des textes qui ne bougent pas (qui chante, écran « C'est au tour de ») : dessinée une seule fois.
  var SHADOW = "0 1px 4px rgba(0,0,0,.93),0 0 1px #000";
  var CSS = [
    "#app{position:absolute;left:0;top:0;width:960px;height:540px;overflow:hidden;color:#fbf7ff;font-family:sans-serif}",
    ".screen{position:absolute;left:0;top:0;width:960px;height:540px;display:none;overflow:hidden}",
    ".screen.on{display:block}",

    "#idle{background:#100c1a;background:-webkit-radial-gradient(30% 20%, ellipse farthest-corner, #3b1d4f 0%, #100c1a 60%);" +
      "background:-webkit-radial-gradient(24% 16%, 378px 324px, #45215c 0%, rgba(69,33,92,0) 72%), -webkit-radial-gradient(88% 96%, 432px 297px, #4a1736 0%, rgba(74,23,54,0) 70%), #100c1a}",
    "#idle .left{position:absolute;left:56px;top:30px;width:480px}",
    "#idle h1{font-size:64px;line-height:70px;margin:0 0 6px}",
    "#idle .how{font-size:21px;line-height:28px;color:#b9aed4;margin:0 0 14px}",
    "#idle .qr{background:#fff;padding:12px;border-radius:14px;width:236px;height:236px}",
    "#idle .qr img{display:block;width:236px;height:236px}",
    "#idle .url{font-size:22px;line-height:40px;font-weight:bold;color:#b9aed4;margin:10px 0 0}",
    "#idle .url b{color:" + AMBER + ";font-size:33px;letter-spacing:3px}",
    "#idle .right{position:absolute;left:570px;top:70px;width:340px}",
    "h2{font-size:18px;line-height:24px;color:#b9aed4;margin:0 0 10px;font-weight:bold}",
    "ol.queue{list-style:none;margin:0;padding:0}",
    "ol.queue li{display:-webkit-flex;-webkit-align-items:baseline;font-size:22px;line-height:30px;padding:7px 0;border-bottom:1px solid rgba(255,255,255,.11)}",
    "ol.queue .n{color:" + AMBER + ";font-weight:bold;width:28px;-webkit-flex:none}",
    "ol.queue .who{color:#ff4f8b;font-weight:bold;-webkit-flex:none;margin-right:10px}",
    "ol.queue .title{-webkit-flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
    "ol.queue .st{font-size:15px;color:#b9aed4;-webkit-flex:none;margin-left:10px}",
    ".empty{font-size:22px;line-height:30px;color:#b9aed4}",

    // « C'est au tour de » : en fond, l'image du clip qui arrive (ilBg, voir setPoster) ; sans elle, une lueur.
    // Le texte est centré dans la hauteur par une cellule de tableau, la suite de la file est au bas de l'écran.
    "#interlude{text-align:center;background:#100c1a;background:-webkit-radial-gradient(50% 50%, ellipse farthest-corner, #5a1f3f 0%, #100c1a 70%);" +
      "background:-webkit-radial-gradient(50% 42%, 486px 378px, #5a1f3f 0%, rgba(90,31,63,0) 72%), #100c1a}",
    "#ilBg{position:absolute;left:0;top:0;width:960px;height:540px;display:none}",
    ".il-box{position:absolute;left:0;top:0;width:960px;height:540px}",
    ".il-in{display:table-cell;vertical-align:middle;width:960px;height:540px}",
    "#interlude .lead{font-size:24px;line-height:32px;color:#b9aed4;text-shadow:" + SHADOW + "}",
    // la marge intérieure laisse à l'ombre du prénom la place de s'étaler sans être coupée par le cadre
    "#interlude .who{font-size:92px;line-height:102px;font-weight:bold;color:#ff4f8b;padding:8px 60px 16px;margin:-8px 0 -16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-shadow:0 3px 16px rgba(0,0,0,.67)}",
    "#interlude .title{font-size:28px;line-height:36px;margin-top:6px;padding:0 80px;text-shadow:" + SHADOW + "}",
    "#interlude .tag{display:inline-block;margin-top:16px;font-size:15px;line-height:22px;padding:3px 14px;border-radius:99px;background:rgba(255,255,255,.12);color:#ffd3e3}",
    "#interlude .count{font-size:22px;line-height:30px;margin-top:24px;color:" + AMBER + ";text-shadow:" + SHADOW + "}",
    // rappel des touches de couleur (niveaux de voix), seulement quand la chanson les propose
    "#interlude .keys{font-size:15px;line-height:24px;margin-top:18px;color:#b9aed4;display:none;text-shadow:" + SHADOW + "}",
    "#interlude .keys.on{display:block}",
    ".kb{display:inline-block;width:22px;height:14px;border-radius:4px;margin:0 6px 0 16px;vertical-align:middle}",
    ".kb.k0{background:#e0362c}", ".kb.k1{background:#2fae4e}", ".kb.k2{background:#f0c419}", ".kb.k3{background:#2f6fe0}",
    ".il-next{position:absolute;left:58px;bottom:26px;width:844px;font-size:16px;line-height:22px;color:#b9aed4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-shadow:" + SHADOW + "}",

    "#play{background:#000}",
    "#video{position:absolute;left:0;top:0;width:960px;height:540px;background:#000}",
    ".corner{position:absolute;right:12px;top:12px;padding:6px 10px 6px 6px;background:rgba(0,0,0,.6);border-radius:10px;font-size:14px;line-height:18px;color:#fff}",
    ".corner img{float:left;width:52px;height:52px;background:#fff;border-radius:5px;padding:2px;margin-right:8px}",
    ".corner .txt{float:left;padding-top:8px}",
    ".corner b{color:" + AMBER + ";font-size:17px;letter-spacing:1px}",
    // Qui chante, et quoi : en haut à gauche pendant toute la chanson, pour qui entre dans la pièce. Dessous, la
    // ligne d'état de l'appli (« Ensuite : … », voir updateNextUp) : au bas de l'écran, elle passait sur les paroles.
    ".bill{position:absolute;left:0;top:0;width:928px;height:106px;padding:12px 16px;background:-webkit-linear-gradient(top, rgba(0,0,0,.73) 0%, rgba(0,0,0,.4) 45%, rgba(0,0,0,0) 100%)}",
    ".bill div{max-width:660px;padding:0 6px;margin-left:-6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-shadow:" + SHADOW + "}",
    ".bill-who{font-size:26px;line-height:32px;font-weight:bold;color:#ff4f8b}",
    ".bill-title{font-size:17px;line-height:23px;margin-top:1px}",
    ".nextup{font-size:14px;line-height:20px;margin-top:5px;color:#b9aed4;opacity:0;-webkit-transition:opacity .6s}",
    ".nextup.show{opacity:1}",

    "#lyrics{position:absolute;left:0;bottom:0;width:880px;padding:56px 40px 38px;text-align:center;display:none;background:-webkit-linear-gradient(bottom, rgba(0,0,0,.9) 0%, rgba(0,0,0,.7) 55%, rgba(0,0,0,0) 100%)}",
    "#lyrics.on{display:block}",
    ".l-dots{height:14px;margin-bottom:4px}",
    ".l-dots span{display:inline-block;width:12px;height:12px;border-radius:6px;background:" + AMBER + ";margin:0 5px;visibility:hidden}",
    ".l-cur{font-size:36px;line-height:42px;font-weight:bold;min-height:42px;color:#fff}",
    // une boîte par ligne affichée (voir layoutLine) : elle épouse son texte et porte son propre dégradé
    ".l-seg{display:inline-block;-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-image:-webkit-linear-gradient(left, " + AMBER + " 0%, #ffffff 0%)}",
    ".l-cur-tr{font-size:20px;line-height:26px;min-height:26px;color:#ffd3e3;font-style:italic;margin-top:2px}",
    ".l-next{font-size:22px;line-height:28px;min-height:28px;font-weight:bold;color:rgba(255,255,255,.55);margin-top:12px}",
    ".l-next-tr{font-size:15px;line-height:20px;min-height:20px;color:rgba(255,255,255,.36);font-style:italic}",

    // Feuille de paroles (voir fillSheet). Seules les lignes proches de celle du moment sont peintes, et la
    // couleur porte la transparence : sur ce moteur, opacity coûterait un calque par ligne à chaque image.
    // Le voile noir sous les paroles est le fond de la feuille elle-même (pas de masque ici, donc pas besoin
    // d'un élément à part comme sur l'écran du PC). Il est plus léger qu'avant, le clip se voit mieux, mais
    // reste plus sombre que sur le PC : les lettres n'ont ici qu'une ombre nette pour se détacher.
    ".sheet{position:absolute;left:0;bottom:0;width:960px;height:313px;display:none;overflow:hidden;text-align:center;background:-webkit-linear-gradient(bottom, rgba(0,0,0,.9) 0%, rgba(0,0,0,.72) 50%, rgba(0,0,0,0) 100%)}",
    ".sheet.on{display:block}",
    ".sheet-in{position:absolute;left:77px;top:0;width:806px}",
    // Ombre des lettres : nette (sans flou), ce qui revient à écrire le texte deux fois. L'ombre douce de l'écran
    // du PC serait recalculée à chaque pas du balayage. Seulement par-dessus le clip : la feuille du mode écoute
    // est sur un fond uni, et son balayage (dégradé découpé par le texte) laisserait voir l'ombre dans les lettres.
    // L'ombre s'estompe avec sa ligne : sous une ligne presque effacée, une ombre pleine s'y lirait en noir.
    "#sheet .s-line.cur{text-shadow:0 1px 0 rgba(0,0,0,.9)}",
    "#sheet .s-line.n1{text-shadow:0 1px 0 rgba(0,0,0,.7)}",
    "#sheet .s-line.f1{text-shadow:0 1px 0 rgba(0,0,0,.5)}",
    "#sheet .s-line.f2,#sheet .s-line.p1{text-shadow:0 1px 0 rgba(0,0,0,.3)}",
    ".s-line{padding:6px 0;visibility:hidden;color:rgba(255,255,255,.5)}",
    ".s-line.p2{visibility:visible;color:rgba(255,255,255,.14)}",
    ".s-line.p1{visibility:visible;color:rgba(255,255,255,.3)}",
    ".s-line.n1{visibility:visible;color:rgba(255,255,255,.8)}",
    ".s-line.f1{visibility:visible;color:rgba(255,255,255,.55)}",
    ".s-line.f2{visibility:visible;color:rgba(255,255,255,.4)}",
    ".s-line.f3{visibility:visible;color:rgba(255,255,255,.2)}",
    ".s-line.cur{visibility:visible;color:#fff}",
    // feuille « fenêtrée » (celle que le processeur graphique déplace) : les lignes lointaines sortent de la
    // mise en page, pour que son calque reste petit quelle que soit la longueur de la chanson (voir tickSheet)
    ".sheet.win .s-line{display:none}",
    ".sheet.win .s-line.p2,.sheet.win .s-line.p1,.sheet.win .s-line.n1,.sheet.win .s-line.cur,.sheet.win .s-line.f1,.sheet.win .s-line.f2,.sheet.win .s-line.f3{display:block}",
    // Tailles de l'écran du PC, en hauteur : 5 % de l'écran, 5,6 % pour une feuille balayée, et la ligne du
    // moment encore 14 % plus grande (CUR_GROW). Les marges automatiques centrent un bloc rétréci par balance().
    ".s-text{font-size:27px;line-height:32px;font-weight:bold;margin:0 auto}",
    ".s-tr{font-size:16px;line-height:20px;margin:1px auto 0}",
    ".s-line.cur .s-tr{color:#ffd3e3}",

    // Mode écoute : le morceau que l'ampli joue, quand le karaoké se tait
    "#listen{background:#100c1a;background:-webkit-radial-gradient(30% 20%, ellipse farthest-corner, #3b1d4f 0%, #100c1a 60%);" +
      "background:-webkit-radial-gradient(24% 16%, 378px 324px, #45215c 0%, rgba(69,33,92,0) 72%), #100c1a}",
    ".lz-head{position:absolute;left:38px;top:22px;width:700px;height:86px}",
    ".lz-head img{position:absolute;left:0;top:0;width:86px;height:86px;border-radius:9px;background:rgba(255,255,255,.08)}",
    ".lz-txt{position:absolute;left:104px;top:2px;width:596px}",
    ".lz-head.nocover img{display:none}",
    ".lz-head.nocover .lz-txt{left:0;width:700px}",
    ".lz-tag{font-size:14px;line-height:18px;color:#b9aed4}",
    ".lz-title{font-size:29px;line-height:34px;font-weight:bold;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    ".lz-artist{font-size:18px;line-height:24px;color:#ffd3e3;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    "#lzSheet{top:130px;bottom:auto;height:376px;background:none}",
    // feuille balayée (mode écoute, et chansons du karaoké) : texte plus grand, ligne du moment agrandie par la
    // taille du texte et non par une transformation, qui la rendrait floue
    "#lzSheet .s-text,.sheet.sweep .s-text{font-size:30px;line-height:36px}",
    "#lzSheet .s-tr,.sheet.sweep .s-tr{font-size:18px;line-height:22px}",
    "#lzSheet.sweep .s-line.cur .s-text,.sheet.sweep .s-line.cur .s-text{font-size:34px;line-height:40px}",
    // Balayage dans une feuille confiée au processeur graphique : le texte en blanc et, par-dessus, le même
    // texte en orange, découvert de gauche à droite (s-fill, largeur en %). Si cela s'affichait mal, la ligne
    // resterait lisible en blanc ; avec le dégradé découpé par le texte (l-seg), elle disparaîtrait.
    ".s-seg{display:inline-block;position:relative;white-space:nowrap}",
    ".s-fill{position:absolute;left:0;top:0;width:0;height:100%;overflow:hidden;white-space:nowrap;text-align:left;color:" + AMBER + "}",
    // décompte de l'intro, en tête de feuille
    ".s-dots{height:30px}",
    ".s-dots span{display:inline-block;width:12px;height:12px;border-radius:6px;background:" + AMBER + ";margin:8px 5px 0;visibility:hidden}",
    "#lzNone{position:absolute;left:0;top:292px;width:960px;text-align:center;font-size:18px;line-height:24px;color:#b9aed4}",

    // Barre d'avancement de ce qui joue, tout en bas
    "#prog{position:absolute;left:0;bottom:0;width:960px;height:4px;background:rgba(255,255,255,.14);display:none}",
    "#prog.on{display:block}",
    "#progIn{width:0;height:4px;background:" + AMBER + "}",

    "#waiting{position:absolute;left:0;bottom:28px;width:960px;text-align:center;font-size:18px;line-height:24px;color:" + AMBER + ";display:none}",
    "#waiting.on{display:block}",
    // ligne d'état de l'appli quand rien ne se chante (accueil, mode écoute) ; pendant une chanson elle est sous
    // le nom de qui chante, et au bas de l'écran « C'est au tour de » (voir onState et updateNextUp)
    "#line{position:absolute;left:40px;bottom:8px;width:880px;text-align:center;display:none}",
    "#line.on{display:block}",
    "#line span{display:inline-block;max-width:850px;padding:2px 14px;border-radius:99px;background:rgba(0,0,0,.55);font-size:16px;line-height:22px;color:" + AMBER + ";white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    "#toast{position:absolute;left:180px;top:22px;width:600px;text-align:center;opacity:0;-webkit-transition:opacity .3s}",
    "#toast span{display:inline-block;background:rgba(0,0,0,.8);padding:8px 20px;border-radius:99px;font-size:18px;line-height:24px}",
    "#toast.show{opacity:1}",
    // Ce qui ne va pas (relais perdu…) : en haut à droite, sous le QR code quand l'écran en a un dans ce coin
    // (voir show) ; le coin gauche est pris par qui chante.
    "#status{position:absolute;right:12px;top:12px;max-width:384px;font-size:14px;line-height:20px;padding:5px 10px;border-radius:6px;background:rgba(74,31,43,.93);color:#ffd0d0;display:none}",
    "#status.on{display:block}"
  ].join("\n");

  var HTML =
    '<div class="screen on" id="idle">' +
      '<div class="left"><h1>Karaoké</h1>' +
        '<p class="how">Scanne le QR code avec ton téléphone, cherche ta chanson et ajoute-la à la file.</p>' +
        '<div class="qr"><img id="qrBig" alt=""/></div>' +
        '<p class="url"><span id="host"></span>/<b id="codeBig"></b></p></div>' +
      '<div class="right"><h2>File d\'attente</h2><ol class="queue" id="idleQueue"></ol>' +
        '<div class="empty" id="idleEmpty">Personne pour l\'instant. Lance-toi !</div></div>' +
    '</div>' +
    '<div class="screen" id="interlude"><img id="ilBg" alt=""/>' +
      '<div class="il-box"><div class="il-in"><div class="lead">C\'est au tour de</div><div class="who" id="ilWho"></div>' +
        '<div class="title" id="ilTitle"></div><div><span class="tag" id="ilTag"></span></div>' +
        '<div class="count" id="ilCount"></div><div class="keys" id="ilKeys"></div></div></div>' +
      '<div class="il-next" id="ilNext"></div></div>' +
    '<div class="screen" id="play"><video id="video"></video>' +
      '<div class="bill"><div class="bill-who" id="billWho"></div><div class="bill-title" id="billTitle"></div>' +
        '<div class="nextup" id="nextup"></div></div>' +
      '<div class="corner"><img id="qrSmall" alt=""/><div class="txt">Rejoins<br/><b id="codeSmall"></b></div></div>' +
      '<div id="lyrics"><div class="l-dots" id="lDots"><span></span><span></span><span></span><span></span></div>' +
        '<div class="l-cur" id="lCur"></div><div class="l-cur-tr" id="lCurTr"></div>' +
        '<div class="l-next" id="lNext"></div><div class="l-next-tr" id="lNextTr"></div></div>' +
      '<div class="sheet" id="sheet"><div class="sheet-in" id="sheetIn"></div></div></div>' +
    '<div class="screen" id="listen"><div class="lz-head nocover" id="lzHead"><img id="lzCover" alt=""/>' +
        '<div class="lz-txt"><div class="lz-tag">L\'ampli joue</div><div class="lz-title" id="lzTitle"></div>' +
        '<div class="lz-artist" id="lzArtist"></div></div></div>' +
      '<div class="corner"><img id="qrListen" alt=""/><div class="txt">Rejoins<br/><b id="codeListen"></b></div></div>' +
      '<div class="sheet" id="lzSheet"><div class="sheet-in" id="lzSheetIn"></div></div><div id="lzNone"></div></div>' +
    '<div id="prog"><div id="progIn"></div></div>' +
    '<div id="waiting"></div><div id="line"><span id="lineText"></span></div>' +
    '<div id="status"></div><div id="toast"><span id="toastText"></span></div>';

  var style = D.createElement("style");
  style.type = "text/css";
  style.appendChild(D.createTextNode(CSS));
  D.getElementsByTagName("head")[0].appendChild(style);
  var app = D.createElement("div");
  app.id = "app";
  app.innerHTML = HTML;
  D.body.appendChild(app);
  $("boot").style.display = "none";

  var video = $("video");
  var ws = null, state = null, currentQid = null, interludeTimer = null, watchdog = null;
  var hasSrc = false, demo = false, wsUp = false;
  var curNow = null;    // la chanson en cours (intermède ou lecture), telle que karaoke.py l'a envoyée
  var hasLine = false;  // karaoke.py fournit-il la ligne d'état (state.line) ?

  // Le QR code vient de karaoke.py : s'il est arrêté, on cache l'image plutôt que d'afficher une icône cassée
  function loadQr() {
    var ids = ["qrBig", "qrSmall", "qrListen"], i, img;
    for (i = 0; i < ids.length; i++) {
      img = $(ids[i]);
      img.onerror = function () { this.style.visibility = "hidden"; };
      img.onload = function () { this.style.visibility = "visible"; };
      img.src = SERVER + "/qr.svg?t=" + new Date().getTime();
    }
  }

  function show(id) {
    var ids = ["idle", "interlude", "play", "listen"], i;
    for (i = 0; i < ids.length; i++) { toggle($(ids[i]), "on", ids[i] === id); }
    // le message d'état passe sous le QR code des écrans qui en ont un dans le coin (lecture, mode écoute)
    $("status").style.top = id === "play" || id === "listen" ? "84px" : "12px";
  }
  var toastTimer = null;
  var pauseNote = "";  // chanson mise en pause : ce bandeau reste à l'écran jusqu'à la reprise (voir togglePause)
  function toastEnd() {
    toastTimer = null;
    if (pauseNote) { $("toastText").textContent = pauseNote; return; }  // un autre bandeau est passé : on le rend
    toggle($("toast"), "show", false);
  }
  function toast(t) {
    $("toastText").textContent = clean(t);
    toggle($("toast"), "show", true);
    clearTimeout(toastTimer);
    // 5 s : à distance de canapé, « Untel a ajouté … » doit rester lisible plus longtemps que sur un PC
    toastTimer = setTimeout(toastEnd, 5000);
  }
  function setPauseNote(t) {
    var had = !!pauseNote;
    pauseNote = t ? clean(t) : "";
    if (pauseNote) {
      clearTimeout(toastTimer);
      toastTimer = null;
      $("toastText").textContent = pauseNote;
      toggle($("toast"), "show", true);
    } else if (had && !toastTimer) { toggle($("toast"), "show", false); }
  }
  function setStatus(t) {
    $("status").textContent = t;
    toggle($("status"), "on", !!t);
  }
  function wsSend(m) { if (ws && ws.readyState === 1) { ws.send(JSON.stringify(m)); } }
  var endedQid = null;  // dernière chanson jouée jusqu'au bout (voir connect)
  var standby = "";     // écran en veille : qui a la main à sa place (voir onState)

  // ---------- liaison avec l'appli du PC ----------
  function connect() {
    var sock;
    // ctl=1 : cet écran sait appliquer les réglages des téléphones (un karaoke.py plus ancien ignore le paramètre)
    try { sock = new WebSocket(SERVER.replace(/^http/, "ws") + "/ws/tv?ctl=1"); }
    catch (e) { setTimeout(connect, 5000); return; }
    ws = sock;
    sock.onopen = function () {
      wsUp = true;
      demo = false;
      setStatus("");
      loadQr();
      report({ ev: "ws ouvert" });
      // La chanson s'est terminée pendant que la liaison était coupée (appli du PC rechargée, wifi) : son
      // « ended » s'est perdu, et karaoke.py la croit toujours en cours. On le lui redit ; s'il est déjà passé
      // à autre chose, il ignore un numéro qui n'est plus celui de la chanson en cours.
      if (endedQid !== null && endedQid === currentQid) {
        report({ ev: "fin redite", qid: endedQid });
        wsSend({ t: "ended", qid: endedQid });
      }
    };
    sock.onmessage = function (ev) {
      var m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.t === "state") { onState(m); }
      else if (m.t === "toast") { toast(m.text); }
      else if (m.t === "lyrics") { newLyrics(m.qid, m.lyrics); }
      else if (m.t === "listen") { onListen(m); }
      else if (m.t === "ctl") { onCtl(m); }
    };
    sock.onclose = function () {
      if (wsUp) { report({ ev: "ws fermé" }); }
      wsUp = false;
      if (ws === sock) { ws = null; }
      if (!demo) { setStatus("Appli karaoké arrêtée sur le PC ? Reconnexion…"); tryDemo(); }
      setTimeout(connect, 5000);
    };
  }

  // Mise au point sans karaoke.py : si live/demo-state.json existe sur le PC, on joue cet état.
  function tryDemo() {
    if (demo || state) { return; }
    var x = new XMLHttpRequest();
    x.onreadystatechange = function () {
      var s;
      if (x.readyState !== 4 || x.status !== 200 || demo || state) { return; }
      try { s = JSON.parse(x.responseText); } catch (e) { return; }
      demo = true;
      setStatus("Démonstration : l'appli karaoké du PC est arrêtée");
      report({ ev: "démo" });
      onState(s);
    };
    x.open("GET", SERVER + "/tv/demo-state.json?t=" + new Date().getTime(), true);
    x.send(null);
  }

  // ---------- état ----------
  function renderQueue(ol, empty, items) {
    var i, it, li;
    clear(ol);
    for (i = 0; i < items.length && i < 8; i++) {
      it = items[i];
      li = el("li");
      li.appendChild(el("span", "n", String(i + 1)));
      li.appendChild(el("span", "who", it.by || "?"));
      li.appendChild(el("span", "title", it.title || ""));
      if (it.status === "preparing") { li.appendChild(el("span", "st", (it.step || "préparation") + "…")); }
      if (it.status === "error") { li.appendChild(el("span", "st", "indisponible")); }
      ol.appendChild(li);
    }
    if (empty) { empty.style.display = items.length ? "none" : "block"; }
  }

  // ---------- suivi de lecture, pour le journal du PC ----------
  // Constat du 2026-12-20 sur de vraies chansons (3 min, 44 Mo) : au milieu du morceau l'image se fige et
  // video.currentTime s'arrête, alors que le son continue jusqu'au bout ; les paroles prennent donc du retard.
  // La TV avait pourtant tout le fichier depuis la première minute. On surveille donc l'horloge toutes les 2 s :
  // si elle n'avance plus hors pause, on saute là où la chanson devrait en être. Une ligne « suivi » toutes les
  // 10 s garde la trace des plages en mémoire (buffered) et des images décodées, pour comprendre la cause.
  var TICK_MS = 2000, REPORT_EVERY = 5;
  var trackTimer = null, ticks = 0, lastFrames = null, lastT = 0, okT = 0, okWall = 0, stalledTicks = 0, lastFix = 0;

  function ranges() {
    var b, i, out = [];
    try {
      b = video.buffered;
      for (i = 0; i < b.length; i++) { out.push(Math.round(b.start(i)) + "-" + Math.round(b.end(i))); }
    } catch (e) {}
    return out.join(" ");
  }
  function track() {
    var now = new Date().getTime(), t = video.currentTime || 0, frames, expected;
    // pendant un changement de niveau de voix, l'horloge repasse par zéro : ce n'est pas un gel
    if (!hasSrc || video.paused || sw) { okWall = 0; return; }
    ticks++;
    frames = typeof video.webkitDecodedFrameCount === "number" ? video.webkitDecodedFrameCount : null;
    if (t - lastT > 0.5) {
      stalledTicks = 0;   // l'horloge avance : dernier repère sain
      okT = t;
      okWall = now;
    } else if (okWall && t > 3) {
      stalledTicks++;
    }
    if (stalledTicks >= 2 && now - lastFix > 15000) {
      expected = okT + (now - okWall) / 1000;
      lastFix = now;
      stalledTicks = 0;
      report({ ev: "horloge figée", t: Math.round(t), saut: Math.round(expected), plages: ranges(),
        rs: video.readyState, ns: video.networkState, images: frames });
      if (video.duration && expected < video.duration - 2) {
        try { video.currentTime = expected; } catch (e) {}
      }
    } else if (ticks % REPORT_EVERY === 0) {
      // ips : images par seconde de l'affichage des paroles (ligne balayée ou feuille), sur les 10 dernières secondes
      report({ ev: "suivi", t: Math.round(t), plages: ranges(), rs: video.readyState, ns: video.networkState,
        images: frames, nouvelles: frames !== null && lastFrames !== null ? frames - lastFrames : null,
        ips: Math.round((rafCount - rafMark) / (REPORT_EVERY * TICK_MS / 1000)) });
      rafMark = rafCount;
      lastFrames = frames;
    }
    lastT = t;
  }
  function startTracking() {
    clearInterval(trackTimer);
    ticks = 0;
    lastFrames = null;
    lastT = 0;
    okT = 0;
    okWall = 0;
    stalledTicks = 0;
    lastFix = 0;
    rafMark = rafCount;
    trackTimer = setInterval(track, TICK_MS);
  }

  function stopVideo() {
    clearTimeout(watchdog);
    clearInterval(trackTimer);
    clearInterval(swTimer);
    sw = null;
    hasSrc = false;
    setPauseNote("");
    try { video.pause(); } catch (e) {}
    video.removeAttribute("src");
    video.load();
  }

  function onState(s) {
    var m, head, w, qid, playable, l;
    state = s;
    // Depuis le 2026-12-21, karaoke.py ne fait jouer qu'un écran, celui « qui a la main » ; l'appli de la TV
    // passe avant l'écran Chrome. Un écran en veille reçoit state.standby (qui a la main) et un état sans
    // chanson ni morceau de l'ampli : il reste à l'accueil. Ici, cela n'arrive que si une autre appli de TV,
    // branchée après celle-ci, a pris la main. Une trace dans le journal à chaque changement.
    if (String(s.standby || "") !== standby) { standby = String(s.standby || ""); report({ ev: "veille", qui: standby }); }
    m = /^https?:\/\/([^\/]+)/.exec(s.url || "");
    $("host").textContent = m ? m[1] : "";
    $("codeBig").textContent = s.room || "";
    $("codeSmall").textContent = s.room || "";
    $("codeListen").textContent = s.room || "";
    renderQueue($("idleQueue"), $("idleEmpty"), s.queue || []);
    if (!demo) {
      if (!s.relay) { setStatus("Relais injoignable : les téléphones ne peuvent pas ajouter de chansons pour l'instant."); }
      else if ($("status").textContent.indexOf("Relais") === 0) { setStatus(""); }
    }

    // Ligne d'état de l'appli. karaoke.py la rédige lui-même (« En préparation : … prête dans ~3 min »,
    // « Ensuite : … ») et la renvoie à chaque changement d'étape. Au bas de l'écran quand rien ne se chante
    // (accueil, mode écoute) ; pour une chanson, elle est au bas de l'écran « C'est au tour de » puis sous le
    // nom de qui chante (updateNextUp) : au bas de l'écran, elle passerait sur les paroles.
    // Sans ce champ (ancien karaoke.py, démonstration), on garde l'attente et le « Ensuite » tiré de la file.
    head = s.queue && s.queue[0];
    w = $("waiting");
    hasLine = typeof s.line === "string";
    if (hasLine) {
      $("lineText").textContent = clean(s.line);
      toggle($("line"), "on", !!s.line && !(s.now && s.now.src));
      toggle(w, "on", false);
    } else {
      toggle($("line"), "on", false);
      if (!s.now && head && head.status === "preparing") {
        w.textContent = "« " + head.title + " » pour " + head.by + " : " + (head.step || "préparation") + "…";
        toggle(w, "on", true);
      } else { toggle(w, "on", false); }
    }

    updateNextUp();

    // Une chanson sans « src » (lecture directe YouTube, champ « embed ») est destinée à l'écran Chrome :
    // la TV ne sait pas la lire. On reste à l'accueil, sans rien signaler à karaoke.py, sinon la TV
    // ferait passer une chanson qu'un autre écran est en train de jouer.
    playable = s.now && s.now.src ? s.now : null;
    qid = playable ? playable.qid : null;
    if (qid === currentQid) {
      // Même chanson : seules ses paroles ont pu changer (alignement mot à mot terminé en cours de route).
      // Le message « lyrics » les a normalement déjà apportées ; ceci rattrape une reconnexion entre-temps.
      l = playable && playable.lyrics;
      if (l && l.rev && curNow && (!curNow.lyrics || curNow.lyrics.rev !== l.rev)) { newLyrics(qid, l); }
      // Toujours rien au karaoké : l'ampli a pu se mettre à jouer, changer de morceau ou se taire.
      if (qid === null) { idleOrListen(s); }
      return;
    }
    // Chanson interrompue avant sa fin (passée depuis un téléphone ou la télécommande) : sans cette ligne,
    // le journal du PC ne montre qu'une lecture qui s'arrête sans explication.
    if (currentQid !== null && hasSrc) { report({ ev: "arrêt", qid: currentQid, t: Math.round(video.currentTime || 0) }); }
    currentQid = qid;
    curNow = playable;
    clearInterval(interludeTimer);
    stopVideo();
    if (!playable) { idleOrListen(s); maybeReload(); return; }
    dropListen();  // le karaoké passe devant le mode écoute
    startInterlude(playable);
  }

  // Rien au karaoké : les paroles du morceau que l'ampli joue (mode écoute, state.listen), sinon l'accueil.
  // state.listen n'existe que si state.now est vide. Une erreur dans l'écran d'écoute ramène à l'accueil.
  function idleOrListen(s) {
    if (!s.now && s.listen) {
      try { setListen(s.listen); return; }
      catch (e) { report({ ev: "écoute : erreur", msg: String(e && e.message) }); }
    }
    dropListen();
    show("idle");
  }

  function startInterlude(now) {
    var n = INTERLUDE_SEC, tag = "", found = !!(now.lyrics && now.lyrics.found);
    var loose = found && !!now.lyrics.loose;  // texte seul, que rien n'a pu poser sur la voix : il défile à l'estime
    // heard : aucune fiche de paroles, karaoke.py les a transcrites depuis la voix (partial : il en manque).
    // Elles peuvent aussi n'arriver qu'en cours de chanson, par un message « lyrics » (voir newLyrics).
    var heard = found && !!now.lyrics.heard;
    show("interlude");
    $("ilWho").textContent = now.by || "";
    $("ilTitle").textContent = now.title || "";
    setPoster(now);
    if (now.mode === "kara") {
      tag = !found ? "Voix retirée · paroles introuvables"
        : loose ? "Voix retirée · paroles sans repères de temps"
        : heard ? "Voix retirée · paroles transcrites à l'oreille" + (now.lyrics.partial ? ", incomplètes" : "")
        : "Voix retirée · paroles et phonétique à l'écran";
    } else if (loose) {
      tag = "Voix d'origine · paroles sans repères de temps";
    }
    $("ilTag").textContent = tag;
    $("ilTag").style.display = tag ? "inline-block" : "none";
    renderKeys(voicesOf(now), found);
    $("ilCount").textContent = "Ça commence dans " + n + "…";
    interludeTimer = setInterval(function () {
      n--;
      if (n > 0) { $("ilCount").textContent = "Ça commence dans " + n + "…"; return; }
      clearInterval(interludeTimer);
      play(now);
    }, 1000);
  }

  // Fond de l'écran « C'est au tour de » : l'image du clip qui arrive, floue et assombrie, pour que chaque
  // chanson s'annonce avec ses propres couleurs. Ce moteur n'a pas de filtre de flou : c'est le serveur du PC
  // (sync_server.py, /affiche/) qui prépare l'image, aux dimensions de l'écran, à partir de celle que karaoke.py
  // tire du clip (now.poster). Elle n'apparaît qu'une fois chargée ; sans elle (chanson sans image, serveur du
  // PC plus ancien), le fond en lueur reste. Une trace par chanson dans le journal : personne ne voit la TV du PC.
  function setPoster(now) {
    var img = $("ilBg"), m = /\/([A-Za-z0-9_-]{11})\.jpg$/.exec(String(now.poster || "")), qid = now.qid;
    img.style.display = "none";
    img.onload = function () { if (qid === currentQid) { img.style.display = "block"; report({ ev: "affiche", ok: 1 }); } };
    img.onerror = function () { if (qid === currentQid) { report({ ev: "affiche", ok: 0 }); } };
    img.removeAttribute("src");
    if (m) { img.src = SERVER + "/affiche/" + m[1] + ".jpg"; }
  }

  function failed(qid, why) {
    if (qid !== currentQid) { return; }
    report({ ev: "lecture impossible", why: why, src: curSrc });
    toast("Lecture impossible sur la TV, chanson suivante.");
    if (demo) { endDemo(); } else { wsSend({ t: "error", qid: qid }); }
  }

  // ---------- niveaux de voix (touches de couleur) ----------
  // Pour une chanson traitée, karaoke.py fournit la même vidéo avec plusieurs niveaux de voix : now.voices,
  // du plus faible au plus fort, [{pct, src}], dont now.src (le niveau de départ). La TV ne joue qu'un lecteur
  // à la fois (mesuré : un <audio> arrête le <video>), donc pas de mélange : on change de fichier et on reprend
  // au même endroit, au prix d'environ 3 s de coupure. Un saut n'a d'effet qu'une fois la lecture repartie.
  // Depuis le 2026-12-21, now.src est le niveau moyen (<id>.v35.mp4, « le mode bouton vert par défaut ») : la
  // chanson démarre donc sur voices[1]. Le décalage des paroles est rangé sous le nom de la version karaoké
  // (voir setupLyrics) : il ne dépend ni du niveau de départ ni du niveau choisi.
  var voices = null, voiceIdx = -1, curSrc = null, swTimer = null, quietUntil = 0;
  var sw = null;  // changement en cours : { to, from, pos, at, started, sought, retry, fallback }

  function voicesOf(now) {
    var v = now && now.voices, i, start = -1;
    if (!v || !v.length || v.length < 2) { return null; }
    for (i = 0; i < v.length; i++) {
      if (!v[i] || typeof v[i].src !== "string") { return null; }
      if (v[i].src === now.src) { start = i; }
    }
    return start < 0 ? null : { list: v, start: start };
  }
  function voiceLabel(list, i) {
    var p = list[i].pct;
    if (p >= 100) { return "voix d'origine"; }
    if (p <= 15) { return "sans voix"; }
    return list.length === 3 ? "voix moyenne" : "voix à " + p + " %";
  }
  // rappel sur l'écran « C'est au tour de » : une pastille de la couleur de la touche devant chaque niveau
  // hasLyrics : la touche bleue change l'affichage des paroles (feuille ou deux lignes, voir toggleDisplay)
  function renderKeys(vv, hasLyrics) {
    var box = $("ilKeys"), i, kb;
    clear(box);
    toggle(box, "on", !!vv || !!hasLyrics);
    if (!vv && !hasLyrics) { return; }
    box.appendChild(D.createTextNode("Télécommande :"));
    for (i = 0; vv && i < vv.list.length && i < 3; i++) {
      kb = D.createElement("span");
      kb.className = "kb k" + i;
      box.appendChild(kb);
      box.appendChild(D.createTextNode(voiceLabel(vv.list, i)));
    }
    if (hasLyrics) {
      kb = D.createElement("span");
      kb.className = "kb k3";
      box.appendChild(kb);
      box.appendChild(D.createTextNode("affichage des paroles"));
    }
  }
  // who : « (Prénom) » quand le geste vient d'un téléphone (voir onCtl), sinon rien
  function switchVoice(i, pos, fallback, who) {
    clearTimeout(watchdog);
    // on reprend une seconde plus tôt : le chanteur retrouve la phrase en cours
    sw = { to: i, from: voiceIdx, pos: Math.max(0, pos - 1), at: new Date().getTime(), started: false, sought: 0, retry: false, fallback: fallback };
    voiceIdx = i;
    curSrc = voices[i].src;
    report({ ev: "voix", niveau: voices[i].pct, t: Math.round(pos), secours: fallback ? 1 : 0 });
    setPauseNote("");  // le nouveau fichier repart en lecture, même si la chanson était en pause
    toast(fallback ? "Niveau indisponible, retour à : " + voiceLabel(voices, i) : "Voix : " + voiceLabel(voices, i) + "…" + (who || ""));
    video.src = SERVER + curSrc;
    video.load();
    video.play();
    clearInterval(swTimer);
    swTimer = setInterval(swStep, 200);
  }
  function swDone() {
    var s = sw, t = video.currentTime || 0;
    clearInterval(swTimer);
    sw = null;
    quietUntil = new Date().getTime() + 3000;
    lastT = t; okT = t; okWall = 0; stalledTicks = 0;  // la garde « horloge figée » repart d'un repère sain
    lyrIdx = -2;                                       // réaffiche la ligne de paroles en cours
    report({ ev: "voix changée", niveau: voices[voiceIdx].pct, coupureMs: new Date().getTime() - s.at, t: Math.round(t) });
  }
  function swFail(why) {
    var s = sw;
    clearInterval(swTimer);
    sw = null;
    report({ ev: "voix : échec", why: why, niveau: voices[s.to].pct });
    // un niveau illisible ne doit pas coûter la chanson : on revient une fois au niveau précédent
    if (!s.fallback && s.from >= 0 && s.from !== s.to) { switchVoice(s.from, s.pos + 1, true); }
    else { failed(currentQid, "changement de voix : " + why); }
  }
  function swStep() {
    var now = new Date().getTime(), t = video.currentTime || 0, s = sw;
    if (!s || !hasSrc) { clearInterval(swTimer); sw = null; return; }
    if (!s.sought) {
      // le nouveau fichier est reparti du début : c'est seulement maintenant qu'un saut prend
      if (s.started && t > 0.2) {
        if (s.pos < 1.5) { swDone(); return; }
        try { video.currentTime = s.pos; } catch (e) {}
        s.sought = now;
      }
    } else if (t >= s.pos + 0.3 && t < s.pos + 30) {
      swDone();
      return;
    } else if (!s.retry && now - s.sought > 4000 && t < s.pos - 2) {
      s.retry = true;
      try { video.currentTime = s.pos; } catch (e2) {}
      s.sought = now;
    }
    if (now - s.at > 12000) { swFail("pas de reprise en 12 s"); }
  }
  function setVoice(i, who) {
    var pos;
    if (!hasSrc || sw) { return; }  // rien ne joue, ou un changement est déjà en cours
    if (!voices) { toast("Pas de réglage de la voix pour cette chanson"); return; }
    if (i >= voices.length) { return; }
    if (i === voiceIdx) { toast("Voix : " + voiceLabel(voices, i) + (who || "")); return; }
    pos = video.currentTime || 0;
    if (video.duration && pos > video.duration - 10) { toast("Trop près de la fin pour changer la voix"); return; }
    switchVoice(i, pos, false, who);
  }

  // Pause ou reprise, de la télécommande (who vide) ou d'un téléphone. Le bandeau « Pause » reste à l'écran
  // tant que la chanson est arrêtée : sans lui, une image figée ne dit pas pourquoi.
  function togglePause(who) {
    if (!hasSrc || sw) { return; }
    if (video.paused) {
      quietUntil = new Date().getTime() + 3000;  // pas de 2e ligne « lecture » au redémarrage
      video.play();
      setPauseNote("");
      report({ ev: "reprise", t: Math.round(video.currentTime || 0) });
      if (who) { toast("Reprise" + who); }
    } else {
      video.pause();
      report({ ev: "pause", t: Math.round(video.currentTime || 0) });
      setPauseNote("Pause" + (who || ""));
    }
  }

  // ---------- réglages depuis les téléphones ----------
  // karaoke.py relaie à l'écran qui a la main, pendant une chanson, les gestes faits sur les téléphones :
  // {t:"ctl", do:"pause"|"voice"|"lyrics", dir, qid, by}. Le bandeau dit qui a fait le geste.
  // - pause : bascule pause / reprise ;
  // - voice : dir 1 = niveau de voix au-dessus, -1 = au-dessous, parmi ceux de la chanson ;
  // - lyrics : dir 1 = paroles plus tard, -1 = plus tôt, par crans de 0,25 s comme haut / bas.
  // Ici, changer la voix change de fichier (4 à 5 s de coupure) : le niveau visé est annoncé tout de suite, mais
  // le changement ne part qu'après 0,8 s sans autre appui, pour que deux appuis ne coûtent qu'une coupure.
  var CTL_VOICE_MS = 800;
  var ctlVoiceTimer = null, ctlVoiceTo = -1, ctlVoiceQid = null, ctlVoiceWho = "", ctlIgnored = null;
  function ctlVoiceGo() {
    ctlVoiceTimer = null;
    if (ctlVoiceQid !== currentQid || !hasSrc || !voices) { return; }
    if (sw) { ctlVoiceTimer = setTimeout(ctlVoiceGo, 500); return; }  // un changement est en cours : celui-ci suivra
    if (ctlVoiceTo !== voiceIdx) { setVoice(ctlVoiceTo, ctlVoiceWho); }
  }
  function ctlVoice(dir, who) {
    var pending = ctlVoiceTimer !== null && ctlVoiceQid === currentQid, to;
    if (!voices) { toast("Pas de réglage de la voix pour cette chanson"); return; }
    to = Math.max(0, Math.min(voices.length - 1, (pending ? ctlVoiceTo : voiceIdx) + dir));
    clearTimeout(ctlVoiceTimer);
    ctlVoiceTo = to;
    ctlVoiceQid = currentQid;
    ctlVoiceWho = who;
    toast("Voix : " + voiceLabel(voices, to) + who);
    ctlVoiceTimer = setTimeout(ctlVoiceGo, CTL_VOICE_MS);
  }
  function onCtl(m) {
    var what = String(m["do"] || ""), dir = m.dir > 0 ? 1 : (m.dir < 0 ? -1 : 0);
    var who = m.by ? " (" + String(m.by).substring(0, 24) + ")" : "";
    // geste parti pour une autre chanson, ou alors que rien ne joue encore (écran « C'est au tour de ») : sans effet
    if (currentQid === null || m.qid !== currentQid || !hasSrc) {
      if (ctlIgnored !== m.qid) { ctlIgnored = m.qid; report({ ev: "réglage ignoré", quoi: what, qid: m.qid }); }
      return;
    }
    report({ ev: "réglage", quoi: what, dir: dir });
    if (what === "pause") { togglePause(who); }
    else if (what === "voice" && dir) { ctlVoice(dir, who); }
    else if (what === "lyrics" && dir) { shiftLyrics(0.25 * dir, who); }
  }

  function play(now) {
    var qid = now.qid, vv = voicesOf(now);
    voices = vv ? vv.list : null;
    voiceIdx = vv ? vv.start : -1;   // chaque chanson repart de son niveau de départ
    curSrc = now.src;
    show("play");
    $("billWho").textContent = now.by || "";
    $("billTitle").textContent = now.title || "";
    setupLyrics(now);
    hasSrc = true;
    video.src = SERVER + now.src;
    video.load();
    video.play();
    playedCount++;
    startTracking();
    clearTimeout(watchdog);
    watchdog = setTimeout(function () {
      // pauseNote : une pause demandée dans la première demi-seconde n'est pas une vidéo illisible
      if (qid === currentQid && hasSrc && !pauseNote && !(video.currentTime > 0.5)) { failed(qid, "aucune image en " + (WATCHDOG_MS / 1000) + " s"); }
    }, WATCHDOG_MS);
  }

  function endDemo() {
    currentQid = null;
    clearInterval(interludeTimer);
    stopVideo();
    state.now = null;
    show("idle");
    maybeReload();
  }

  // ---------- paroles ----------
  var lines = null, lyrKey = null, lyrAdj = 0, lyrIdx = -2, lastSweep = "", lastDots = -1, lyrLoose = false;
  var dots = $("lDots").getElementsByTagName("span");

  function setupLyrics(now, live) {
    var ids = ["lCur", "lCurTr", "lNext", "lNextTr"], i, nw = 0;
    lines = now.lyrics && now.lyrics.found && now.lyrics.lines && now.lyrics.lines.length ? now.lyrics.lines : null;
    // Le décalage réglé à la main vaut pour une version des paroles : lyrics.rev change quand karaoke.py
    // recale les temps, et l'ancien réglage ne doit pas s'appliquer par-dessus les nouveaux.
    // La clé porte le nom de la version karaoké, quel que soit le niveau de voix de départ (now.src vaut
    // <id>.v35.mp4 depuis que le niveau moyen est celui par défaut).
    lyrKey = "lyr-adj:" + String(now.src).replace(/\.v\d{1,3}\.mp4$/, ".kara.mp4") + (now.lyrics && now.lyrics.rev ? ":" + now.lyrics.rev : "");
    lyrAdj = 0;
    try { lyrAdj = parseFloat(localStorage.getItem(lyrKey) || "0") || 0; } catch (e) {}
    // Temps à l'estime (lyrics.loose) : jamais de balayage, on ne sait pas au juste où en est le chant.
    lyrLoose = !!(lines && now.lyrics.loose);
    for (i = 0; i < ids.length; i++) { $(ids[i]).textContent = ""; }
    segs = []; segTotal = 0; stops = null; lastSweep = ""; wrapReported = false; wordReported = false; wordRefused = false;
    setDots(0);
    setSweep(0);
    applyDisplay();
    // une ligne par chanson dans le journal du PC : combien de lignes, dont combien avec des temps mot à mot
    if (lines) {
      for (i = 0; i < lines.length; i++) { if (lines[i].w) { nw++; } }
      report({ ev: live ? "paroles recalées" : "paroles", lignes: lines.length, motAMot: nw, estime: lyrLoose ? 1 : 0,
        feuille: twoLines ? 0 : 1, rev: now.lyrics.rev || "" });
    }
  }

  // Deux affichages des paroles d'une chanson. La feuille (« façon Deezer », demandée partout par l'utilisateur
  // le 2026-12-21) : plusieurs lignes, celle du moment agrandie et balayée, mot à mot quand les temps existent.
  // Et les deux lignes d'origine (ligne en cours balayée + ligne suivante), gardées comme repli : la touche
  // bleue passe de l'un à l'autre, même en pleine chanson, et le choix est retenu. La feuille par-dessus la
  // vidéo n'a pas pu être regardée avant d'être mise en service ; si elle s'affichait mal, le bleu rend la main.
  var twoLines = false;
  try { twoLines = localStorage.getItem("paroles-affichage") === "lignes"; } catch (e3) {}
  function applyDisplay() {
    lyrIdx = -2;
    toggle($("lyrics"), "on", !!lines && twoLines);
    fillSheet(kSheet, twoLines ? null : lines, lyrLoose, !lyrLoose);
  }
  function toggleDisplay() {
    twoLines = !twoLines;
    try { localStorage.setItem("paroles-affichage", twoLines ? "lignes" : "feuille"); } catch (e) {}
    report({ ev: "affichage", feuille: twoLines ? 0 : 1 });
    toast(twoLines ? "Paroles : sur deux lignes" : "Paroles : en feuille");
    if (hasSrc && curNow) { applyDisplay(); }
  }

  // Paroles affinées pendant la chanson : karaoke.py aligne les paroles mot à mot après coup (un quart à la
  // moitié de la durée du morceau) et les envoie dès qu'elles sont prêtes, par un message « lyrics », puis dans
  // chaque « state ». Le décalage réglé à la main repart de zéro : il valait pour les anciens temps (la clé
  // change avec lyrics.rev). Pendant l'intermède, rien à réafficher : play() prendra les nouvelles paroles.
  function newLyrics(qid, l) {
    if (qid === null || qid !== currentQid || !curNow || !l) { return; }
    curNow.lyrics = l;
    if (hasSrc) { setupLyrics(curNow, true); }
  }

  // Ligne en cours : une boîte par ligne AFFICHÉE. Posé sur le bloc entier (880 px), le dégradé du balayage
  // colorait en même temps les deux lignes d'un texte replié, et une ligne courte, centrée, commençait à se
  // colorer en retard pour finir en avance. On mesure donc où le texte se replie (un span par mot, regroupés
  // par hauteur), puis on reconstruit une boîte par ligne, qui épouse son texte et porte son propre dégradé.
  // Rend la liste des boîtes avec leur largeur ; si la mesure échoue, il n'y a qu'une boîte, comme avant.
  // La même mesure donne, pour le balayage mot à mot, le bord gauche de chaque mot le long de la « bande »
  // (les lignes affichées mises bout à bout) : out.stops, en pixels, et out.lens, le nombre de lettres.
  // overlay : au lieu du dégradé découpé par le texte (l-seg), chaque boîte porte une copie orange de son texte,
  // découverte de gauche à droite (s-seg et s-fill, voir le CSS) ; c'est le balayage des feuilles.
  var segs = [], segTotal = 0, wrapReported = false;
  function layoutLine(box, text, overlay) {
    var words = String(text || "").replace(/^\s+|\s+$/g, "").split(/\s+/), spans = [], rows = [], out = [], i, sp, top, seg;
    var wordRow = [], wordX = [], starts = [], acc = 0, x, fill;
    out.stops = null;
    out.lens = null;
    clear(box);
    if (!words[0]) { return out; }
    for (i = 0; i < words.length; i++) {
      if (i) { box.appendChild(document.createTextNode(" ")); }
      sp = document.createElement("span");
      sp.appendChild(document.createTextNode(words[i]));
      box.appendChild(sp);
      spans.push(sp);
    }
    for (i = 0; i < spans.length; i++) {
      top = spans[i].offsetTop;
      if (!rows.length || Math.abs(top - rows[rows.length - 1].top) > 8) { rows.push({ top: top, left: spans[i].offsetLeft, words: [] }); }
      rows[rows.length - 1].words.push(words[i]);
      wordRow.push(rows.length - 1);
      wordX.push(spans[i].offsetLeft - rows[rows.length - 1].left);
    }
    clear(box);
    for (i = 0; i < rows.length; i++) {
      if (i) { box.appendChild(document.createElement("br")); }
      seg = document.createElement("span");
      seg.className = overlay ? "s-seg" : "l-seg";
      seg.appendChild(document.createTextNode(rows[i].words.join(" ")));
      fill = null;
      if (overlay) {
        fill = document.createElement("span");
        fill.className = "s-fill";
        fill.appendChild(document.createTextNode(rows[i].words.join(" ")));
        seg.appendChild(fill);
      }
      box.appendChild(seg);
      out.push({ el: seg, fill: fill, w: 0, last: "" });
    }
    for (i = 0; i < out.length; i++) { out[i].w = out[i].el.offsetWidth || 1; starts.push(acc); acc += out[i].w; }
    out.stops = [];
    out.lens = [];
    for (i = 0; i < words.length; i++) {
      x = wordX[i];
      if (!(x >= 0)) { out.stops = null; out.lens = null; break; }  // mesure inutilisable : balayage régulier
      out.stops.push(starts[wordRow[i]] + Math.min(x, out[wordRow[i]].w));
      out.lens.push(words[i].length);
    }
    return out;
  }

  // Balayage mot à mot. Quand karaoke.py a aligné la ligne sur la voix (cur.w : le début de chaque mot, en
  // secondes, un nombre par mot du texte), la couleur atteint le bord gauche de chaque mot à son instant, au
  // lieu d'avancer à vitesse constante. Un mot suivi d'un silence ne met pas ce silence à se colorer : au plus
  // 0,1 s par lettre (0,35 s au moins). Même règle que l'écran du PC (tv.html, wordStops et sweepAt).
  // Rend les étapes [instant, part de la bande colorée], ou null : balayage régulier, comme avant.
  // sg : les boîtes de la ligne (layoutLine), total : leur largeur cumulée.
  var stops = null, wordReported = false, wordRefused = false;
  function wordStops(cur, sg, total) {
    var w = cur && cur.w, xs = sg.stops, lens = sg.lens, out = [], n, k, t0, t1, cap, last, ok;
    if (!w || !w.length) { return null; }
    n = w.length;
    ok = !!xs && xs.length === n && total > 0 && typeof cur.end === "number";
    for (k = 0; ok && k < n; k++) { ok = typeof w[k] === "number" && (!k || w[k] >= w[k - 1]); }
    if (!ok) {
      // une fois par chanson : des temps de mots qui ne collent pas au texte affiché (pas le même nombre de mots ?)
      if (!wordRefused) { wordRefused = true; report({ ev: "mot à mot refusé", temps: n, mots: xs ? xs.length : -1, texte: String(cur.text).slice(0, 60) }); }
      return null;
    }
    for (k = 0; k < n; k++) {
      last = k + 1 === n;
      t0 = w[k];
      t1 = last ? cur.end : w[k + 1];
      out.push([t0, xs[k] / total]);
      cap = Math.max(0.35, 0.1 * lens[k]);
      if (t1 - t0 > cap) { out.push([t0 + cap, last ? 1 : xs[k + 1] / total]); }
    }
    out.push([Math.max(cur.end, out[out.length - 1][0]), 1]);
    return out;
  }
  function sweepAt(st, t) {
    var k = -1, a, b;
    while (k + 1 < st.length && st[k + 1][0] <= t) { k++; }
    if (k < 0) { return 0; }
    if (k + 1 === st.length) { return st[k][1]; }
    a = st[k];
    b = st[k + 1];
    return a[1] + (b[1] - a[1]) * (t - a[0]) / Math.max(0.001, b[0] - a[0]);
  }

  function setLine(cur, next) {
    var i, w = [];
    segs = layoutLine($("lCur"), cur ? cur.text : "");
    segTotal = 0;
    for (i = 0; i < segs.length; i++) { segTotal += segs[i].w; w.push(segs[i].w); }
    lastSweep = "";
    stops = wordStops(cur, segs, segTotal);
    // une fois par chanson : trace des repères de la première ligne balayée mot à mot
    if (stops && !wordReported) { wordReported = true; report({ ev: "balayage mot à mot", mots: cur.w.length, reperes: segs.stops, largeurs: w }); }
    // une fois par chanson : trace, dans le journal du PC, d'une ligne repliée et de ses largeurs
    if (segs.length > 1 && !wrapReported) { wrapReported = true; report({ ev: "ligne repliée", lignes: segs.length, largeurs: w }); }
    $("lCurTr").textContent = cur && cur.tr ? cur.tr : "";
    $("lNext").textContent = next ? next.text : "";
    $("lNextTr").textContent = next && next.tr ? next.tr : "";
  }
  function setDots(n) {
    var i;
    if (n === lastDots) { return; }
    lastDots = n;
    for (i = 0; i < dots.length; i++) { dots[i].style.visibility = i < n ? "visible" : "hidden"; }
  }
  // Balayage de couleur de la ligne en cours : dégradé à bord net, découpé par le texte. Il avance au prorata
  // des largeurs de texte : la 1re ligne affichée se colore en entier avant que la 2e ne commence.
  function paintSweep(list, total, p) {
    var x = p * total, acc = 0, i, q;
    for (i = 0; i < list.length; i++) {
      q = (Math.max(0, Math.min(1, (x - acc) / list[i].w)) * 100).toFixed(1);
      acc += list[i].w;
      if (q !== list[i].last) {
        list[i].last = q;
        if (list[i].fill) { list[i].fill.style.width = q + "%"; }
        else { list[i].el.style.backgroundImage = "-webkit-linear-gradient(left, " + AMBER + " " + q + "%, #ffffff " + q + "%)"; }
      }
    }
  }
  function setSweep(p) {
    var s = (p * 100).toFixed(1);
    if (s === lastSweep) { return; }
    lastSweep = s;
    paintSweep(segs, segTotal, p);
  }

  // ---------- feuille de paroles ----------
  // Plusieurs lignes à la fois, celle du moment mise en avant, et la feuille glisse pour la garder à hauteur
  // d'œil. Deux usages, comme sur l'écran du PC (tv.html, fillSheet et tickSheet). Des paroles dont les temps
  // sont à l'estime (lyrics.loose : texte seul, que rien n'a pu poser sur la voix) : la feuille glisse en
  // continu, sans balayage de couleur, puisqu'on ne sait pas au juste où en est le chant. Et les paroles du
  // morceau que l'ampli joue (mode écoute) : ligne du moment agrandie et balayée, aux temps de la fiche.
  // Adapté à ce moteur, 20 à 50 fois plus lent qu'un PC : ni masque ni fondu, seules les lignes voisines de
  // celle du moment sont peintes (les autres sont cachées), et la feuille ne bouge que d'un pixel entier.
  // Déplacer la feuille, mesuré sur la TV le 2026-12-21 (sondes/feuille-vitesse.js) : par « top » ou par
  // translate(), 5 à 10 images par seconde ; par translate3d(), 61 à 63, autant qu'une feuille immobile (le
  // processeur graphique déplace un calque déjà dessiné). D'où deux régimes :
  // - feuille « en calque » (sh.layer) : déplacée par translate3d, et « fenêtrée » (classe win : les lignes
  //   lointaines sortent de la mise en page, sh.off compense) pour que le calque reste petit quelle que soit
  //   la longueur de la chanson. C'est la feuille à l'estime, qui glisse à chaque image, et la feuille des
  //   chansons du karaoké (sh.gpu), dont la ligne du moment est balayée par une copie orange du texte
  //   (layoutLine, overlay) : son déplacement ne coûte rien pendant que la vidéo joue ;
  // - feuille balayée du mode écoute : déplacée par « top », ligne du moment balayée par le dégradé découpé
  //   par le texte. C'est l'affichage que l'utilisateur a vu et retenu le 2026-12-21 ; il est laissé tel quel
  //   tant que la feuille en calque n'a pas été regardée avec un balayage.
  var FOCUS = 0.45;  // hauteur de la ligne du moment dans le cadre
  function makeSheet(box, inner, gpu) {
    return { box: box, inner: inner, gpu: !!gpu, layer: false, rows: [], texts: [], trs: [], mid: [], top: [], off: 0, lines: null,
             loose: false, idx: -2, y: null, lastY: null, measured: false, h: 0, segs: null, segTotal: 0, stops: null,
             cur: -1, dots: null, dotSpans: [], dotN: -2, geo: false };
  }
  // Une fois par chanson, en plein balayage : où tombe la copie orange par rapport à son texte (écarts à
  // gauche et en haut, largeurs) et à quelle hauteur d'écran est la ligne du moment. Personne ne regarde la
  // TV depuis le PC : c'est la seule trace, dans le journal, que le balayage de la feuille est à sa place.
  function reportFill(sh) {
    var s = sh.segs[0], a, b;
    sh.geo = true;
    try {
      if (!s || !s.fill || !s.el.getBoundingClientRect) { return; }
      a = s.el.getBoundingClientRect();
      b = s.fill.getBoundingClientRect();
      report({ ev: "feuille : balayage", pc: s.last, texte: Math.round(a.width), copie: Math.round(b.width),
        gauche: Math.round(b.left - a.left), haut: Math.round(b.top - a.top), h: Math.round(a.height),
        hCopie: Math.round(b.height), y: Math.round(a.top), lignes: sh.segs.length });
    } catch (e) {}
  }
  // Une ligne trop longue pour la feuille se replie en parts à peu près égales, au lieu d'une ligne pleine
  // suivie d'un mot seul (c'est le « text-wrap: balance » de l'écran du PC, que ce moteur n'a pas). On mesure
  // la largeur du texte écrit sur une seule ligne, et on donne au bloc cette largeur divisée par le nombre de
  // lignes qu'il lui faut, plus la place du mot le plus long : assez pour que rien ne déborde sur une ligne de
  // plus. La largeur est en em, et comptée pour la taille de la ligne du moment (grow) : une ligne garde ainsi
  // le même repli quand elle grossit, et les hauteurs mesurées une fois pour toutes (tickSheet) restent justes.
  // Une ligne qui tient tout juste à sa taille ordinaire, mais plus à celle du moment, est donc repliée d'avance.
  // Les écritures et les lectures sont groupées : le moteur ne refait la mise en page que deux à quatre fois,
  // quelle que soit la longueur de la chanson. Si la mesure ne donne rien, les lignes se replient comme avant.
  var CUR_GROW = 34 / 30;  // ligne du moment d'une feuille balayée : voir les tailles de .s-text dans le CSS
  // largeur, en em, d'un bloc dont le texte doit tenir en n lignes sans jamais en demander une de plus
  function balancedWidth(it, n) {
    return (Math.min(it.c / it.grow, (it.w + (n - 1) * it.word) / n * 1.04 + 8) / it.fs).toFixed(2) + "em";
  }
  function balance(sh) {
    var items = [], todo = [], again = [], grow = sh.loose ? 1 : CUR_GROW, i, k, it, e, w, c, words, longest;
    if (!window.getComputedStyle) { return; }
    for (i = 0; i < sh.lines.length; i++) {
      items.push({ el: sh.texts[i], text: String(sh.lines[i].text || ""), grow: grow });
      if (sh.trs[i]) { items.push({ el: sh.trs[i], text: String(sh.lines[i].tr || ""), grow: 1 }); }
    }
    // le temps de la mesure, chaque bloc épouse son texte écrit sur une seule ligne, quitte à dépasser de la feuille
    for (i = 0; i < items.length; i++) { e = items[i].el; e.style.whiteSpace = "nowrap"; e.style.display = "inline-block"; }
    c = sh.inner.clientWidth;
    for (i = 0; i < items.length; i++) {
      it = items[i];
      e = it.el;
      w = e.offsetWidth;
      if (!(c > 0) || !(w * it.grow > c + 1)) { continue; }  // tient sur une ligne, ou feuille pas encore à l'écran
      it.w = w;
      it.c = c;
      it.h = e.offsetHeight;
      it.fs = parseFloat(window.getComputedStyle(e, null).fontSize);
      if (it.fs > 0) { todo.push(it); }
    }
    for (i = 0; i < items.length; i++) { e = items[i].el; e.style.whiteSpace = ""; e.style.display = ""; }
    for (i = 0; i < todo.length; i++) {
      it = todo[i];
      words = it.text.split(/\s+/);
      longest = 1;
      for (k = 0; k < words.length; k++) { longest = Math.max(longest, words[k].length); }
      // place du mot le plus long et d'une espace, d'après la largeur moyenne d'une lettre
      it.word = (longest + 1) * it.w / Math.max(1, it.text.length);
      it.n = Math.ceil(it.w * it.grow / it.c);  // le nombre de lignes qu'il faut au texte
      e = it.el;
      e.style.width = balancedWidth(it, it.n);
    }
    // Un texte qui remplit presque ses lignes n'a pas pu avoir la largeur qui garantit le repli (elle dépasse la
    // feuille) : s'il a pris une ligne de plus, autant la lui donner pour de bon, en parts égales. Trois lignes
    // égales valent mieux que deux lignes pleines et un mot seul.
    for (i = 0; i < todo.length; i++) {
      it = todo[i];
      if (it.h > 0 && it.el.offsetHeight > it.n * it.h + 2) { again.push(it); }
    }
    for (i = 0; i < again.length; i++) {
      it = again[i];
      it.n++;
      e = it.el;
      e.style.width = balancedWidth(it, it.n);
    }
    // un mot bien plus large que prévu a pu coûter encore une ligne : ce bloc reprend alors toute la largeur
    for (i = 0; i < again.length; i++) {
      it = again[i];
      if (it.el.offsetHeight > it.n * it.h + 2) { it.el.style.width = ""; }
    }
    if (todo.length) { report({ ev: "feuille : lignes équilibrées", n: todo.length, sur: items.length, enPlus: again.length }); }
  }
  // withDots : un décompte de l'intro en tête de feuille (chansons du karaoké calées)
  function fillSheet(sh, lns, loose, withDots) {
    var i, row, txt, tr, sp;
    sh.lines = lns && lns.length ? lns : null;
    sh.loose = !!loose;
    sh.layer = sh.loose || sh.gpu;
    sh.idx = -2; sh.y = null; sh.lastY = null; sh.measured = false; sh.off = 0;
    sh.rows = []; sh.texts = []; sh.trs = []; sh.segs = null; sh.stops = null; sh.cur = -1;
    sh.dots = null; sh.dotSpans = []; sh.dotN = -2; sh.geo = false;
    clear(sh.inner);
    sh.inner.style.top = "0px";
    sh.inner.style.webkitTransform = "";
    toggle(sh.box, "win", false);
    toggle(sh.box, "on", !!sh.lines);
    toggle(sh.box, "sweep", !!sh.lines && !sh.loose);
    if (!sh.lines) { return; }
    if (withDots) {
      sh.dots = el("div", "s-dots");
      for (i = 0; i < 4; i++) { sp = el("span"); sh.dots.appendChild(sp); sh.dotSpans.push(sp); }
      sh.inner.appendChild(sh.dots);
    }
    for (i = 0; i < sh.lines.length; i++) {
      row = el("div", "s-line");
      txt = el("div", "s-text", sh.lines[i].text || "");
      row.appendChild(txt);
      tr = sh.lines[i].tr ? el("div", "s-tr", sh.lines[i].tr) : null;
      if (tr) { row.appendChild(tr); }
      sh.inner.appendChild(row);
      sh.rows.push(row);
      sh.texts.push(txt);
      sh.trs.push(tr);
    }
    // l'équilibrage est un confort : une erreur ne doit pas coûter la feuille, les lignes se replient comme avant
    try { balance(sh); }
    catch (e) {
      report({ ev: "feuille : erreur", msg: "équilibrage : " + String(e && e.message) });
      for (i = 0; i < sh.texts.length; i++) {
        sh.texts[i].style.cssText = "";
        if (sh.trs[i]) { sh.trs[i].style.cssText = ""; }
      }
    }
  }
  // d : rang de la ligne par rapport à celle du moment. Avec des temps à l'estime, les deux voisines sont
  // presque aussi claires qu'elle : le chant est peut-être déjà sur l'une d'elles.
  function rowClass(d, loose) {
    return "s-line" + (d === 0 ? " cur" : loose && (d === 1 || d === -1) ? " n1" : d === -1 ? " p1" : d === -2 ? " p2"
      : d === 1 ? " f1" : d === 2 ? " f2" : d === 3 ? " f3" : "");
  }
  function tickSheet(sh, t, dt) {
    var L = sh.lines, i = -1, k, a, b, cls, target, y, n, left, w, p;
    if (!L) { return; }
    if (!sh.measured) {  // le milieu de chaque ligne, mesuré une fois la feuille à l'écran
      if (!sh.rows[0].offsetHeight) { return; }
      sh.mid = [];
      sh.top = [];
      for (k = 0; k < sh.rows.length; k++) {
        sh.top.push(sh.rows[k].offsetTop);
        sh.mid.push(sh.rows[k].offsetTop + sh.rows[k].offsetHeight / 2);
      }
      sh.h = sh.box.clientHeight || sh.box.offsetHeight || 300;
      sh.measured = true;
      n = sh.rows.length - 1;
      report({ ev: "feuille", lignes: L.length, hauteur: Math.round(sh.rows[n].offsetTop + sh.rows[n].offsetHeight),
        cadre: sh.h, estime: sh.loose ? 1 : 0 });
      // tout est mesuré : la feuille en calque ne garde dans sa mise en page que les lignes proches
      if (sh.layer) { toggle(sh.box, "win", true); }
    }
    while (i + 1 < L.length && L[i + 1].t <= t + 0.15) { i++; }
    if (i !== sh.idx) {
      a = Math.max(0, Math.min(i, sh.idx) - 3);
      b = Math.min(L.length - 1, Math.max(i, sh.idx) + 4);
      for (k = a; k <= b; k++) {
        cls = rowClass(k - i, sh.loose);
        if (sh.rows[k].className !== cls) { sh.rows[k].className = cls; }
      }
      sh.idx = i;
      // Feuille fenêtrée : la première ligne encore dans la mise en page est celle de rang -2 (classe p2).
      // Pendant l'intro rien n'est sorti : le décompte, s'il y en a un, précède la première ligne.
      if (sh.layer) { sh.off = i < 0 ? 0 : sh.top[Math.max(0, i - 2)]; }
      if (!sh.loose) {
        // la ligne qui n'est plus celle du moment retrouve son texte simple ; la nouvelle est découpée en
        // lignes affichées (layoutLine), chacune avec son balayage de couleur
        if (sh.cur >= 0) { clear(sh.texts[sh.cur]); sh.texts[sh.cur].appendChild(D.createTextNode(L[sh.cur].text || "")); }
        sh.cur = i;
        sh.segs = null;
        sh.stops = null;
        if (i >= 0) {
          sh.segs = layoutLine(sh.texts[i], L[i].text, sh.gpu);
          sh.segTotal = 0;
          w = [];
          for (k = 0; k < sh.segs.length; k++) { sh.segTotal += sh.segs[k].w; w.push(sh.segs[k].w); }
          // mot à mot : mêmes étapes que pour la ligne à suivre (wordStops) ; sans temps de mots, balayage régulier
          sh.stops = wordStops(L[i], sh.segs, sh.segTotal);
          if (sh.stops && !wordReported) {
            wordReported = true;
            report({ ev: "balayage mot à mot", mots: L[i].w.length, reperes: sh.segs.stops, largeurs: w });
          }
        }
      }
    }
    // décompte de l'intro : un point par seconde pendant les 4 dernières ; le bloc sort de la mise en page
    // à la première ligne (sh.off en tient compte)
    if (sh.dots) {
      n = -1;
      if (i < 0) { left = L[0].t - t; n = left <= 4 && left > 0 ? Math.ceil(left) : 0; }
      if (n !== sh.dotN) {
        sh.dotN = n;
        sh.dots.style.display = n < 0 ? "none" : "block";
        for (k = 0; k < sh.dotSpans.length; k++) { sh.dotSpans[k].style.visibility = k < n ? "visible" : "hidden"; }
      }
    }
    target = sh.mid[Math.max(0, i)];
    if (sh.loose && i >= 0 && i + 1 < L.length) {  // entre deux lignes, au prorata du temps
      target += (sh.mid[i + 1] - sh.mid[i]) * Math.max(0, Math.min(1, (t - L[i].t) / Math.max(0.5, L[i + 1].t - L[i].t)));
    }
    sh.y = sh.y === null ? target : sh.y + (target - sh.y) * Math.min(1, dt * 5);
    y = Math.round(sh.h * FOCUS - (sh.y - sh.off));
    if (y !== sh.lastY) {
      sh.lastY = y;
      if (sh.layer) { sh.inner.style.webkitTransform = "translate3d(0px," + y + "px,0px)"; }
      else { sh.inner.style.top = y + "px"; }
    }
    if (sh.segs && i >= 0) {
      p = Math.max(0, Math.min(1, sh.stops ? sweepAt(sh.stops, t) : (t - L[i].t) / Math.max(0.3, L[i].end - L[i].t)));
      paintSweep(sh.segs, sh.segTotal, p);
      if (sh.gpu && !sh.geo && p > 0.3 && p < 0.95) { reportFill(sh); }
    }
  }
  var kSheet = makeSheet($("sheet"), $("sheetIn"), true);        // pendant une chanson du karaoké, en calque
  var lzSheet = makeSheet($("lzSheet"), $("lzSheetIn"), false);  // en mode écoute
  // Une erreur dans la feuille se répéterait à chaque image : on la signale une fois et on éteint la feuille.
  // Pour une chanson du karaoké, les deux lignes reprennent alors la main (sans balayage si lyrLoose).
  function safeSheet(sh, t, dt) {
    try { tickSheet(sh, t, dt); }
    catch (e) {
      report({ ev: "feuille : erreur", msg: String(e && e.message) });
      sh.lines = null;
      toggle(sh.box, "on", false);
      if (sh === kSheet) { toggle($("lyrics"), "on", !!lines); }
    }
  }

  // ---------- mode écoute : les paroles du morceau que l'ampli joue ----------
  // Quand le karaoké ne joue rien et que l'ampli de la maison joue un morceau de lui-même, karaoke.py envoie
  // state.listen : titre, artiste, pochette, durée, paroles (null tant qu'il les cherche, found = false s'il
  // n'y en a pas) et la position à l'instant de l'envoi. L'écran prolonge cette position avec sa propre
  // horloge ; karaoke.py la corrige par un message « listen » dès qu'il la connaît mieux, à une pause, à une
  // reprise, à un saut. Haut / bas décalent les paroles, une fois pour toutes (le retard de l'ampli à dire où
  // il en est). Tant que l'ampli n'a pas dit où il en est (pos à null), la feuille reste en haut, immobile.
  var listen = null, lzBase = 0, lzAt = 0, lzKnown = false, lzShown = null, lzAdj = 0, lzPerf = null;
  try { lzAdj = parseFloat(localStorage.getItem("lyr-adj:ecoute") || "0") || 0; } catch (e0) {}
  function lzClock() {
    return listen && listen.playing && lzKnown ? lzBase + (new Date().getTime() - lzAt) / 1000 : lzBase;
  }
  // cur : où en était l'horloge juste avant (elle sert de repère quand la position n'est pas donnée)
  function lzSet(pos, playing, cur) {
    listen.playing = !!playing;
    if (typeof pos === "number") { lzKnown = true; lzBase = pos; } else { lzBase = cur; }
    lzAt = new Date().getTime();
  }
  function dropListen() {
    if (!listen) { return; }
    listen = null;
    lzShown = null;
    clearTimeout(lzPerf);
    fillSheet(lzSheet, null);
    report({ ev: "écoute : fin" });
  }
  function setListen(l) {
    var fresh = !listen || listen.id !== l.id, cur = fresh ? 0 : lzClock(), id = l.id, parts = [], ly, shown, img, mark;
    if (fresh) { lzKnown = false; lzBase = 0; }
    listen = l;
    lzSet(l.pos, l.playing, cur);
    if (fresh) {
      lzShown = null;
      $("lzTitle").textContent = l.title || "";
      if (l.artist) { parts.push(l.artist); }
      if (l.album) { parts.push(l.album); }
      $("lzArtist").textContent = parts.join(" · ");
      // La pochette vient d'un serveur extérieur, en https : rien ne dit que cette TV sache la charger.
      // Elle n'apparaît donc qu'une fois chargée ; sinon le titre prend toute la largeur.
      img = $("lzCover");
      toggle($("lzHead"), "nocover", true);
      img.onload = function () {
        if (listen && listen.id === id) { toggle($("lzHead"), "nocover", false); report({ ev: "pochette", ok: 1 }); }
      };
      img.onerror = function () { if (listen && listen.id === id) { report({ ev: "pochette", ok: 0 }); } };
      img.removeAttribute("src");
      if (l.cover) { img.src = l.cover; }
      // une mesure par morceau, 20 s après son début : le nombre d'images par seconde de l'écran d'écoute
      mark = rafCount;
      clearTimeout(lzPerf);
      lzPerf = setTimeout(function () {
        if (listen && listen.id === id) {
          report({ ev: "écoute : suivi", ips: Math.round((rafCount - mark) / 20), pos: Math.round(lzClock()), posConnue: lzKnown ? 1 : 0 });
        }
      }, 20000);
    }
    show("listen");
    ly = l.lyrics && l.lyrics.found && l.lyrics.lines && l.lyrics.lines.length ? l.lyrics : null;
    shown = ly ? (ly.rev || "") + ":" + ly.lines.length + ":" + (ly.loose ? 1 : 0) : l.lyrics ? "aucune" : "recherche";
    if (shown !== lzShown) {
      lzShown = shown;
      fillSheet(lzSheet, ly ? ly.lines : null, ly && ly.loose);
      $("lzNone").textContent = ly || !l.lyrics ? "" : "Pas de paroles pour ce morceau";
      report({ ev: "écoute", paroles: shown, pos: typeof l.pos === "number" ? Math.round(l.pos) : null, dur: l.duration || null,
        joue: l.playing ? 1 : 0 });
    }
  }
  function onListen(m) {
    if (!listen || m.id !== listen.id) { return; }
    if (m.duration) { listen.duration = m.duration; }
    lzSet(m.pos, m.playing, lzClock());
  }

  // ---------- barre d'avancement ----------
  // Position / durée de ce qui joue : l'horloge de la vidéo, ou celle du mode écoute. Cachée à l'accueil et
  // pendant l'intermède. Elle n'est redessinée que lorsqu'elle gagne un pixel.
  var progBox = $("prog"), progIn = $("progIn"), progOn = false, progPx = -1;
  function tickProgress() {
    var cur = 0, total = 0, on, px;
    if (listen) { cur = lzClock(); total = listen.duration || 0; }
    else if (hasSrc) {
      if (sw) { return; }  // changement de niveau de voix : l'horloge repasse par zéro, la barre attend
      cur = video.currentTime || 0;
      total = video.duration || 0;
    }
    on = total > 0;
    if (on !== progOn) { progOn = on; toggle(progBox, "on", on); }
    if (!on) { return; }
    px = Math.round(960 * Math.max(0, Math.min(1, cur / total)));
    if (px !== progPx) { progPx = px; progIn.style.width = px + "px"; }
  }

  var raf = window.requestAnimationFrame || window.webkitRequestAnimationFrame;
  var lastFrame = 0, rafCount = 0, rafMark = 0, frameErrAt = 0;
  // Une erreur ici se répéterait à chaque image : elle part dans le journal du PC au plus une fois par minute.
  function tick() {
    raf(tick);
    rafCount++;
    try { frame(); }
    catch (e) {
      if (new Date().getTime() - frameErrAt > 60000) {
        frameErrAt = new Date().getTime();
        report({ ev: "erreur JS", msg: "affichage : " + String(e && e.message) });
      }
    }
  }
  function frame() {
    var wall = new Date().getTime(), dt = Math.min(0.25, (wall - lastFrame) / 1000), t, i, left, cur;
    lastFrame = wall;
    tickProgress();
    if (listen) { safeSheet(lzSheet, lzClock() - lzAdj, dt); return; }
    // pendant un changement de niveau de voix, l'horloge repasse par zéro : on garde la ligne affichée
    if (!lines || !hasSrc || sw) { return; }
    t = (video.currentTime || 0) - lyrAdj;
    if (kSheet.lines) { safeSheet(kSheet, t, dt); return; }
    // dernière ligne commencée (avec 0,15 s d'avance pour laisser l'œil la lire)
    i = lyrIdx >= 0 && lyrIdx < lines.length && lines[lyrIdx].t <= t + 0.15 ? lyrIdx : -1;
    while (i + 1 < lines.length && lines[i + 1].t <= t + 0.15) { i++; }
    if (i >= 0 && lines[i].t > t + 0.15) { i = -1; }
    if (i !== lyrIdx) {
      lyrIdx = i;
      if (i < 0) { setLine(null, lines[0]); } else { setLine(lines[i], lines[i + 1]); }
    }
    if (i < 0) {
      // intro : décompte en points pendant les 4 dernières secondes
      left = lines[0].t - t;
      setDots(left <= 4 && left > 0 ? Math.ceil(left) : 0);
      setSweep(0);
      return;
    }
    setDots(0);
    cur = lines[i];
    // lyrLoose : des temps à l'estime ne se balaient pas (cas de la feuille éteinte après une erreur)
    setSweep(lyrLoose ? 0 : Math.max(0, Math.min(1, stops ? sweepAt(stops, t) : (t - cur.t) / Math.max(0.3, cur.end - cur.t))));
  }
  raf(tick);

  function shiftLyrics(d, who) {
    function said(adj) {
      toast((adj === 0 ? "Paroles : calage d'origine"
        : "Paroles " + (adj > 0 ? "retardées" : "avancées") + " de " + Math.abs(adj).toFixed(2).replace(".", ",") + " s") + (who || ""));
    }
    if (listen) {  // mode écoute : un seul décalage, gardé d'un morceau à l'autre
      if (!lzSheet.lines) { return; }
      lzAdj = Math.round((lzAdj + d) * 100) / 100;
      try { localStorage.setItem("lyr-adj:ecoute", String(lzAdj)); } catch (e1) {}
      said(lzAdj);
      return;
    }
    if (!lines || !hasSrc) { return; }
    lyrAdj = Math.round((lyrAdj + d) * 100) / 100;
    try { localStorage.setItem(lyrKey, String(lyrAdj)); } catch (e) {}
    lyrIdx = -2;
    said(lyrAdj);
  }

  // Sous le nom de qui chante, pendant la chanson : la ligne d'état de l'appli (« Ensuite : … », « En
  // préparation : … »). Visible au début et à la fin de la chanson, et 8 s chaque fois que son texte change
  // (une chanson ajoutée, une étape de préparation). La même ligne est au bas de l'écran « C'est au tour de »,
  // où elle annonce la suite. Sans ligne d'état (ancien karaoke.py, démonstration) : la tête de la file.
  var nuText = "", nuUntil = 0;
  function showNextUp() {
    var cur = video.currentTime || 0, left = video.duration - cur;
    toggle($("nextup"), "show", !!nuText && hasSrc && (cur < 12 || left < 25 || new Date().getTime() < nuUntil));
  }
  function updateNextUp() {
    var next = state && state.queue && state.queue[0];
    var t = hasLine ? clean(state.line) : next ? "Ensuite : " + (next.by || "?") + " — " + (next.title || "") : "";
    if (t !== nuText) { nuText = t; nuUntil = new Date().getTime() + 8000; }
    $("nextup").textContent = t;
    $("ilNext").textContent = t;
    showNextUp();
  }

  // ---------- vidéo ----------
  video.addEventListener("timeupdate", function () {
    if (sw) { return; }  // changement de niveau de voix : l'horloge repasse par zéro
    showNextUp();
  }, false);
  video.addEventListener("playing", function () {
    // changement de niveau de voix : swStep prend la suite, et rend compte par « voix changée »
    if (sw) { sw.started = true; return; }
    if (new Date().getTime() < quietUntil) { return; }
    report({ ev: "lecture", src: curSrc, w: video.videoWidth, h: video.videoHeight, dur: Math.round(video.duration || 0) });
  }, false);
  video.addEventListener("waiting", function () {
    // coupure en cours de chanson (Wi-Fi trop lent ?) : on la note dans le journal du PC
    if (hasSrc && !sw && video.currentTime > 1 && new Date().getTime() >= quietUntil) { report({ ev: "attente de données", t: Math.round(video.currentTime) }); }
  }, false);
  video.addEventListener("ended", function () {
    if (!hasSrc) { return; }
    report({ ev: "fin", qid: currentQid });
    endedQid = currentQid;
    if (demo) { endDemo(); } else { wsSend({ t: "ended", qid: currentQid }); }
    hasSrc = false;  // la chanson est finie : plus de suivi, et pas de ligne « arrêt » au changement d'état
  }, false);
  video.addEventListener("error", function () {
    var why = "erreur vidéo " + (video.error ? video.error.code : "?");
    if (!hasSrc) { return; }
    if (sw) { swFail(why); } else { failed(currentQid, why); }
  }, false);

  // ---------- télécommande ----------
  // Chaque appui part dans le journal du PC (« touche ») : c'est la seule façon de savoir, sans voir la TV,
  // quelles touches arrivent jusqu'à l'appli. Les touches de couleur choisissent le niveau de voix, dans
  // l'ordre de la télécommande : rouge = le plus faible, puis vert, jaune. Le bleu change l'affichage des paroles.
  var KEY_NAMES = ["UP", "DOWN", "LEFT", "RIGHT", "ENTER", "PLAY", "PAUSE", "STOP", "FF", "RW", "RED", "GREEN",
                   "YELLOW", "BLUE", "RETURN", "EXIT", "INFO", "TOOLS", "CH_UP", "CH_DOWN", "0", "1", "2", "3",
                   "4", "5", "6", "7", "8", "9"];
  function keyName(code, k) {
    var i;
    if (!k) { return "?"; }
    for (i = 0; i < KEY_NAMES.length; i++) { if (k["KEY_" + KEY_NAMES[i]] === code) { return KEY_NAMES[i]; } }
    return "?";
  }
  window.onTvKey = function (code, k) {
    report({ ev: "touche", code: code, nom: keyName(code, k) });
    if (!k) { return; }
    if (code === k.KEY_UP) { shiftLyrics(-0.25); }
    else if (code === k.KEY_DOWN) { shiftLyrics(0.25); }
    else if (code === k.KEY_RIGHT || code === k.KEY_FF) {
      if (currentQid !== null) { if (demo) { endDemo(); } else { wsSend({ t: "skip", qid: currentQid }); } }
    }
    else if (code === k.KEY_ENTER || code === k.KEY_PLAY || code === k.KEY_PAUSE) {
      togglePause("");
    }
    else if (code === k.KEY_RED) { setVoice(0); }
    else if (code === k.KEY_GREEN) { setVoice(1); }
    else if (code === k.KEY_YELLOW) { setVoice(2); }
    else if (code === k.KEY_BLUE) { toggleDisplay(); }
  };

  report({ ev: "boot écran karaoké" });

  // Deux mesures du moteur de la TV au démarrage, sans rien afficher ni jouer, pour le journal du PC :
  // - « essai repli » : la découpe d'une longue ligne (layoutLine) trouve-t-elle bien deux lignes ?
  // - « sonde audio » : ce que la TV annonce pour un futur réglage du volume de la voix.
  (function () {
    var box = document.createElement("div"), a = document.createElement("audio"), o = { ev: "sonde audio" }, r, w = [], i, v0;
    try {
      box.className = "l-cur";
      box.style.cssText = "position:absolute;left:-3000px;top:0;width:880px;visibility:hidden";
      $("app").appendChild(box);
      r = layoutLine(box, "Эх, дороги, пыль да туман, холода, тревоги да степной бурьян, знать не можешь доли своей");
      for (i = 0; i < r.length; i++) { w.push(r[i].w); }
      report({ ev: "essai repli", lignes: r.length, largeurs: w, mots: r.stops });
      $("app").removeChild(box);
    } catch (e) { report({ ev: "essai repli", erreur: String(e && e.message) }); }
    try {
      o.audioCtx = typeof (window.AudioContext || window.webkitAudioContext);
      o.audio = typeof a.play + " " + (a.canPlayType ? a.canPlayType('audio/mp4; codecs="mp4a.40.2"') + "/" + a.canPlayType("audio/mpeg") : "?");
      o.audioTracks = typeof video.audioTracks;
      v0 = video.volume; video.volume = 0.5; o.volume = v0 + " -> " + video.volume; video.volume = v0;
    } catch (e2) { o.erreur = String(e2 && e2.message); }
    report(o);
  }());

  // Sonde ponctuelle du moteur de la TV : si live/sonde.js existe sur le PC, il est exécuté une fois au
  // démarrage, avec de quoi rendre compte. Absent en temps normal (la TV reçoit alors un 404, sans effet).
  // lockReload : une sonde qui joue un média interdit ensuite le rechargement à chaud, comme une chanson.
  window.karaokeSonde = {
    server: SERVER, report: report, app: $("app"),
    busy: function () { return currentQid !== null; },
    listening: function () { return !!listen; },
    lockReload: function () { playedCount++; },
    // Essai de l'écran d'écoute sans l'ampli : affiche un faux morceau (ou revient à l'accueil avec null),
    // seulement quand le karaoké ne joue rien et sans jamais prendre la place d'un vrai morceau de l'ampli.
    listen: function (l) {
      var s = {}, k;
      if (!state || currentQid !== null || (listen && String(listen.id).indexOf("sonde") !== 0)) { return false; }
      for (k in state) { if (state.hasOwnProperty(k)) { s[k] = state[k]; } }
      s.now = null;
      s.listen = l;
      onState(s);
      return true;
    }
  };
  (function () {
    var s = D.createElement("script");
    s.src = SERVER + "/tv/sonde.js?t=" + new Date().getTime();
    D.getElementsByTagName("head")[0].appendChild(s);
  }());

  connect();
})();
