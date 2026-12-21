// Essai ponctuel du 2026-12-21 (2e version), chargé par boot.js au démarrage de l'appli de la TV.
// À supprimer après l'essai.
// Au 1er essai, <video> et <audio> chargés ensemble : seul l'audio a joué, la vidéo est restée à zéro.
// Ici la vidéo démarre seule, et la voix n'est ajoutée qu'une fois la musique lancée :
//   1. vidéo (accompagnement) seule, à partir de 43 s ;
//   2. ajout de l'<audio> (voix seule), recalé sur la vidéo : la vidéo continue-t-elle ?
//   3. volume de la voix : forte, coupée, forte, faible, par tranches de 4 s ;
//   4. changement de fichier en pleine chanson (version avec la voix d'origine) : durée de la coupure.
// Chaque seconde, les deux horloges partent dans le journal du PC (lignes « essai voix 2 »).
(function () {
  var K = window.karaokeSonde, D = document;
  if (!K) { return; }

  var ID = "KAOmC5qT02w", START = 43, WAIT = 5, SLOT = 4;
  var VOL = [[1, "VOIX FORTE", "#7CFC8A"], [0, "VOIX COUPÉE", "#ff6b6b"], [1, "VOIX FORTE", "#7CFC8A"], [0.25, "VOIX FAIBLE", "#ffb347"]];
  var box, v, a, title, big, sub, timer = null;
  var step = "", stepAt = 0, sec = 0, lastTick = 0, lastV = -1, lastA = -1, vAlive = false, aAlive = false;
  var vPlayAt = 0, aPlayAt = 0, vSought = false, tAt43 = 0, seekA = 0, tSeekA = 0, volIdx = -1;
  var tSwitch = 0, switched = false, posSwitch = 0, vSought2 = false, target2 = 0;

  function now() { return new Date().getTime(); }
  function r2(x) { return Math.round((x || 0) * 100) / 100; }
  function rep(o) { o.ev = "essai voix 2"; K.report(o); }
  // où en serait la chanson si la vidéo n'avait jamais cessé d'avancer depuis 43 s
  function virt() { return START + 0.5 + (now() - tAt43) / 1000; }
  function ref() { return vAlive ? (v.currentTime || 0) : virt(); }

  function watch(el, name) {
    var evs = ["playing", "waiting", "ended", "error"], i;
    function on(ev) {
      el.addEventListener(ev, function () {
        var o = { quoi: name + " " + ev, t: r2(el.currentTime) };
        if (ev === "error") { o.code = el.error ? el.error.code : "?"; }
        if (ev === "playing") { if (el === v) { vPlayAt = now(); } else { aPlayAt = now(); } }
        rep(o);
      }, false);
    }
    for (i = 0; i < evs.length; i++) { on(evs[i]); }
  }
  function stop(el) {
    try { el.pause(); } catch (e) {}
    try { el.removeAttribute("src"); el.load(); } catch (e2) {}
  }
  function go(s, label, color) {
    step = s; stepAt = now();
    if (label) { big.textContent = label; big.style.color = color || "#fff"; }
    rep({ quoi: "étape " + s, video: r2(v.currentTime), voix: r2(a.currentTime) });
  }
  function finish(why) {
    clearInterval(timer);
    rep({ quoi: "fin", pourquoi: why });
    stop(v); stop(a);
    title.textContent = "Essai terminé"; big.textContent = ""; sub.textContent = "";
    setTimeout(function () { if (box.parentNode) { box.parentNode.removeChild(box); } }, 4000);
  }
  function seek(el, t, what) {
    try { el.currentTime = t; rep({ quoi: what, vers: r2(t) }); }
    catch (e) { rep({ quoi: what + " refusé", err: String(e && e.message) }); }
  }

  function loop() {
    var t = now(), e = (t - stepAt) / 1000, vc = v.currentTime || 0, ac = a.currentTime || 0, d, i;
    if (K.busy()) { finish("une chanson démarre"); return; }

    if (t - lastTick >= 1000) {
      lastTick = t; sec++;
      vAlive = vc > lastV + 0.3; aAlive = ac > lastA + 0.3; lastV = vc; lastA = ac;
      rep({ s: sec, etape: step, video: r2(vc), voix: r2(ac), vAvance: vAlive ? 1 : 0, aAvance: aAlive ? 1 : 0,
            ecart: aAlive ? r2(ref() - ac) : null, vol: a.volume, vrs: v.readyState, ars: a.readyState });
      sub.textContent = "musique : " + (vAlive ? "en marche" : "arrêtée") + "   ·   voix : " + (aAlive ? "en marche" : "arrêtée");
    }

    if (step === "video") {
      if (!vSought && vPlayAt > stepAt && vc > 0.2) { vSought = true; seek(v, START, "saut de la vidéo"); }
      if (vSought && vc >= START + 0.5) { tAt43 = t; rep({ quoi: "vidéo lancée", ms: t - stepAt }); go("seule", "MUSIQUE SEULE"); }
      else if (e > 15) { tAt43 = t; rep({ quoi: "vidéo pas à 43 s après 15 s", video: r2(vc) }); go("seule", "MUSIQUE SEULE"); }
    }
    else if (step === "seule") {
      if (e >= SLOT) {
        go("voix", "AJOUT DE LA VOIX…");
        a.src = K.server + "/media/" + ID + ".voice.m4a";
        try { a.load(); a.play(); } catch (err) { rep({ quoi: "audio.play refusé", err: String(err && err.message) }); }
      }
    }
    else if (step === "voix") {
      if (seekA === 0 && aPlayAt > stepAt && ac > 0.2) { seekA = 1; tSeekA = t; seek(a, ref(), "1er saut de la voix"); }
      else if (seekA === 1 && t - tSeekA > 2500) {
        // le saut coûte un temps mort : on mesure le retard qu'il laisse, et on vise d'autant plus loin
        d = ref() - ac;
        rep({ quoi: "écart après le 1er saut", ecart: r2(d) });
        if (Math.abs(d) > 0.12 && Math.abs(d) < 5) { seekA = 2; tSeekA = t; seek(a, ref() + d, "2e saut de la voix"); } else { seekA = 3; }
      }
      else if (seekA === 2 && t - tSeekA > 2500) { rep({ quoi: "écart après le 2e saut", ecart: r2(ref() - ac) }); seekA = 3; }
      if (seekA === 3) { go("volume"); }
      else if (e > 12) { rep({ quoi: "la voix n'est pas calée après 12 s", voix: r2(ac), sauts: seekA }); go("volume"); }
    }
    else if (step === "volume") {
      i = Math.floor(e / SLOT);
      if (i >= VOL.length) {
        go("bascule", "ARRÊT DE LA VOIX…");
        stop(a);
      } else if (i !== volIdx) {
        volIdx = i;
        try { a.volume = VOL[i][0]; } catch (err2) { rep({ quoi: "volume refusé", err: String(err2 && err2.message) }); }
        big.textContent = VOL[i][1]; big.style.color = VOL[i][2];
      }
    }
    else if (step === "bascule") {
      if (!switched && e >= 3) {
        // 3 s après l'arrêt de la voix : la vidéo avance-t-elle (encore, ou de nouveau) ? Puis changement de fichier.
        switched = true; tSwitch = t; posSwitch = ref();
        rep({ quoi: "avant le changement de fichier", vAvance: vAlive ? 1 : 0, video: r2(vc) });
        big.textContent = "CHANGEMENT DE FICHIER…"; big.style.color = "#fff";
        v.src = K.server + "/media/" + ID + ".mp4";
        try { v.load(); v.play(); } catch (err3) { rep({ quoi: "video.play refusé", err: String(err3 && err3.message) }); }
      }
      else if (switched && !vSought2 && vPlayAt > tSwitch && vc > 0.2 && vc < posSwitch - 5) {
        vSought2 = true; target2 = posSwitch + (t - tSwitch) / 1000;
        seek(v, target2, "saut après le changement de fichier");
      }
      else if (vSought2 && vc >= target2 + 0.5) {
        rep({ quoi: "changement de fichier fait", coupureMs: t - tSwitch - 500 });
        go("origine", "VERSION AVEC LA VOIX D'ORIGINE", "#7CFC8A");
      }
      else if (e > 20) { finish("le changement de fichier n'aboutit pas"); }
    }
    else if (step === "origine") {
      if (e >= SLOT) { finish("terminé"); }
    }
  }

  function prepare() {
    var n = WAIT, band;
    if (K.busy()) { K.report({ ev: "essai voix 2", quoi: "abandon", pourquoi: "une chanson est en cours" }); return; }
    K.lockReload();
    box = D.createElement("div");
    box.style.cssText = "position:absolute;left:0;top:0;width:960px;height:540px;background:#000;z-index:90";
    v = D.createElement("video");
    v.style.cssText = "position:absolute;left:0;top:0;width:960px;height:540px";
    a = D.createElement("audio");
    band = D.createElement("div");
    band.style.cssText = "position:absolute;left:0;top:0;width:960px;padding:14px 0 16px;text-align:center;background:rgba(0,0,0,.78)";
    title = D.createElement("div");
    title.style.cssText = "font-size:24px;line-height:32px;color:#fff";
    big = D.createElement("div");
    big.style.cssText = "font-size:64px;line-height:78px;font-weight:bold;color:#fff";
    sub = D.createElement("div");
    sub.style.cssText = "font-size:22px;line-height:30px;color:#c9c2d8";
    band.appendChild(title); band.appendChild(big); band.appendChild(sub);
    box.appendChild(v); box.appendChild(a); box.appendChild(band);
    K.app.appendChild(box);
    watch(v, "video"); watch(a, "voix");
    rep({ quoi: "préparation", attente: WAIT });

    title.textContent = "Essai du volume de la voix : écoute si la voix monte et baisse";
    big.textContent = "dans " + n + " s";
    timer = setInterval(function () {
      n--;
      if (n > 0) { big.textContent = "dans " + n + " s"; return; }
      clearInterval(timer);
      if (K.busy()) { rep({ quoi: "abandon", pourquoi: "une chanson démarre" }); box.parentNode.removeChild(box); return; }
      title.textContent = "Essai du volume de la voix";
      go("video", "DÉMARRAGE DE LA MUSIQUE…");
      v.src = K.server + "/media/" + ID + ".kara.mp4";
      try { v.load(); v.play(); } catch (e) { rep({ quoi: "video.play refusé", err: String(e && e.message) }); }
      lastTick = now();
      timer = setInterval(loop, 250);
    }, 1000);
  }

  // on laisse à l'appli le temps de se brancher sur le PC et de recevoir l'état de la file
  setTimeout(prepare, 4000);
}());
