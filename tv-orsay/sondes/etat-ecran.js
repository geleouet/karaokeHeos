// Sonde ponctuelle : dans quel état est l'écran de la TV quelques secondes après son démarrage ?
// À copier en live/sonde.js (l'appli à l'accueil se recharge alors toute seule et l'exécute) ; à retirer ensuite.
// Elle ne joue rien et n'affiche rien : elle lit la page et l'écrit dans le journal du PC (« sonde état »),
// 3 s puis 9 s après le chargement. À lire avec les lignes « ws ouvert » du journal : sans elle, et avec un
// statut « Reconnexion… », la liaison avec l'appli du PC ne s'est pas faite. ES5 uniquement.
(function () {
  var K = window.karaokeSonde, D = document;
  if (!K) { return; }
  function el(id) { return D.getElementById(id); }
  function txt(id) { var e = el(id); return e ? String(e.textContent || "").slice(0, 60) : null; }
  function snap(quand) {
    var on = [], all = D.getElementsByTagName("div"), i, q = el("qrBig"), o;
    try {
      for (i = 0; i < all.length; i++) {
        if (/(^| )screen( |$)/.test(all[i].className) && /(^| )on( |$)/.test(all[i].className)) { on.push(all[i].id); }
      }
      o = { ev: "sonde état", quand: quand, ecrans: on, statut: txt("status"), statutClasse: el("status") ? el("status").className : null,
            hote: txt("host"), code: txt("codeBig"), file: el("idleQueue") ? el("idleQueue").children.length : null,
            qr: q ? String(q.style.visibility) + ":" + q.naturalWidth : null, joue: K.busy() ? 1 : 0,
            ecoute: K.listening ? (K.listening() ? 1 : 0) : null };
      K.report(o);
    } catch (e) { K.report({ ev: "sonde état", quand: quand, erreur: String(e && e.message) }); }
  }
  setTimeout(function () { snap(3); }, 3000);
  setTimeout(function () { snap(9); }, 9000);
})();
