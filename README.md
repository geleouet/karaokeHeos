# karaokeHeos

Karaoké de salon : les invités ajoutent des chansons depuis leur téléphone, un PC les prépare (vidéo, retrait
de la voix, paroles calées sur le chant) et les joue sur un écran : Chrome en plein écran sur une sortie HDMI,
ou une appli installée sur une TV Samsung de 2014, par le wifi.

Projet personnel, écrit pour une maison et un salon précis. Rien n'est empaqueté : ce fichier dit comment c'est
fait et comment le lancer, pas comment l'installer en un clic.

## Comment ça marche

```
téléphones ── HTTPS / WebSocket ──> relais (relay/, sur un serveur joignable d'Internet)
                                       ^
                                       │ WebSocket sortant, ouvert par le PC
                                       │
                              appli du PC (app/karaoke.py)
                               │                       │
                 écran Chrome (app/static/tv.html)   appli de la TV Samsung (tv-orsay/)
                 sur une sortie HDMI du PC           par le wifi, sans câble
```

- **Téléphone** : la page du relais (`/<CODE>`, quatre lettres affichées en QR code sur l'écran) sert à chercher
  une chanson ou à la prendre parmi celles qui sont déjà prêtes, à l'ajouter à la file pour soi ou pour
  quelqu'un d'autre, à régler la chanson en cours (pause, niveau de la voix, décalage des paroles, passer) et
  le volume de l'ampli.
- **Relais** : il ne connaît rien au karaoké, il fait passer les messages entre les téléphones et le PC. Le PC
  n'ouvre aucun port vers Internet.
- **Appli du PC** : elle tient la file d'attente, prépare les chansons et dit à l'écran quoi jouer.
- **Écran** : un seul écran « a la main » quand plusieurs sont ouverts ; l'appli de la TV passe avant Chrome.

## Ce que fait l'appli du PC

- Recherche sur YouTube et Rutube, téléchargement par yt-dlp dans `cache/`, tri des résultats par un modèle
  Gemini quand une clé est fournie (sinon par règles).
- Un lien collé dans la recherche donne la vidéo de ce lien, seule : YouTube, Rutube, et trois sites où l'appli
  ne sait pas chercher, VK, Dzen et OK.ru. L'appli ne garde du lien que le site et l'identifiant de la vidéo,
  et refait l'adresse elle-même : un téléphone ne lui fait jamais ouvrir une adresse quelconque. yt-dlp n'a
  droit qu'à l'extracteur du site ; une page de VK ou d'OK.ru qui ne fait qu'afficher une vidéo de YouTube ou
  de Rutube donne cette vidéo-là, prise à son site.
- Une vidéo déjà en karaoké passe telle quelle. Pour un clip original : retrait de la voix (Demucs), paroles
  cherchées sur LRCLIB, calées sur la voix ligne à ligne puis mot à mot (modèle MMS_FA), translittération du
  russe à la française.
- Chanson sans fiche de paroles : si un serveur de calcul est déclaré et qu'il sait transcrire, les paroles
  sont celles qu'il entend dans la voix isolée, annoncées à l'écran comme « transcrites à l'oreille ». S'il
  est pris au moment de la préparation, la chanson est prête sans paroles et l'appli redemande une fois par
  minute tant qu'elle attend son tour ou qu'elle joue (`transcription = 0` dans `calcul.txt` pour s'en passer).
- Chanson qui a une fiche de paroles : le même serveur transcrit aussi sa voix, en tâche de fond, une fois la
  chanson prête et affinée mot à mot, pour contrôler que la fiche est celle de la version jouée. Une fiche
  confirmée ne change pas (un calage annoncé douteux à tort ne l'est plus). Sinon : un passage entendu à plus
  de 3 s de l'instant où il s'affiche est recalé d'un bloc — le plus souvent toute la suite de la fiche, quand
  le clip a un pont, un couplet ou un refrain de plus ou de moins — et les lignes que le clip ne chante pas
  sont retirées ; un passage chanté que la fiche n'a pas est ajouté ; un passage d'une autre version est
  remplacé par ce qui s'entend ; la fiche d'une autre chanson est écartée au profit de la transcription (elle
  reste à côté, dans `{id}.lyrics.fiche.json`). Rien n'est ajouté ni remplacé sur la foi de la transcription
  seule (elle invente parfois des mots sur un solo) : le modèle d'alignement doit entendre lui aussi ces
  lignes ; et un passage n'est déplacé que s'il n'y perd pas plus de lignes qu'il n'en suit par hasard (une
  ligne, ou une sur cinq du passage). Quand les deux témoins se contredisent, rien n'est touché et l'écran
  annonce des paroles peut-être décalées. Le verdict est
  gardé dans le champ `ear` des paroles ; la chanson qui joue reçoit ses paroles corrigées avec un mot à
  l'écran (`verification = 0` dans `calcul.txt` pour s'en passer). Les chansons du cache qui ne sont pas dans
  la file — soirées passées, liste de préparation — sont contrôlées de la même façon quand rien ne presse, une
  à la fois, pour l'être déjà le jour où on les chante : la soirée passe toujours avant, et un contrôle en
  cours est abandonné dès qu'une chanson arrive.
- Trois niveaux de voix par chanson (voix retirée, voix à 35 %, voix d'origine) ; sur l'écran Chrome, réglage
  continu pendant la chanson, aux touches `+` et `-` du clavier.
- Aide à la saisie « artiste — titre » par l'annuaire public de Deezer.
- Ampli HEOS : volume depuis les téléphones (plafonné), et « mode écoute » : quand le karaoké ne joue rien,
  l'écran affiche les paroles du morceau que l'ampli joue.
- La file est enregistrée : un redémarrage ne la perd pas.
- Toutes les chansons sont ramenées au même niveau sonore (`niveau` dans `calcul.txt`).
- Préparation à l'avance : la page `http://127.0.0.1:8765/preparer`, ouverte sur le PC, prend une liste de
  chansons (« artiste - titre », le lien d'une vidéo, les deux à la suite pour avoir cette vidéo et ses paroles
  cherchées à ces noms, ou l'adresse d'une playlist publique de Deezer), propose une vidéo pour chacune, puis
  les télécharge et les traite quand aucune chanson de la soirée n'attend. Le jour venu, elles démarrent sans
  attente.
- Journal : un fichier par jour dans `journal/` (30 jours gardés), et `plantage.log` pour un arrêt brutal.

## Dossiers

| Dossier | Contenu |
|---|---|
| `app/` | appli du PC : `karaoke.py` (file, écrans, relais, liste de préparation), `sources.py` (recherche et téléchargement), `processing.py` (voix, paroles, calage, niveau sonore), `heos.py` (ampli), `deezer.py` (aide à la saisie, lecture d'une playlist), `recaler.py` (rejouer le calage sur le cache), `static/tv.html` (écran Chrome), `static/preparer.html` (préparation à l'avance), `start.ps1` et `kiosque.ps1` (lancement sur l'écran du PC) |
| `relay/` | relais des téléphones : `relay.py`, pages `static/`, unité systemd `karaoke-relay.service`, blocs nginx `nginx-karaoke.conf`, modèle `relay.env.exemple`, et `README.md` : le serveur en service, comment le remonter |
| `tv-orsay/` | écran pour TV Samsung « Orsay » (2014) : `widget/` (coquille installée sur la TV), `live/boot.js` (l'écran, rechargé à chaque lancement), `sync_server.py` (serveur du port 80), `start-tv.ps1` et `ecran.ps1` (lancement, choix de l'écran), `sondes/` (mesures du moteur de la TV), `essais/` (banc d'essai sous node, et `apercu.html` : l'écran de la TV regardé sur le PC) |
| `src/`, `pom.xml` | première version de 2024, en Java : paroles du morceau joué par l'ampli HEOS. Gardée telle quelle, sans lien avec le reste. |

Les protocoles sont décrits en tête de `relay/relay.py`, de `app/karaoke.py` et de `tv-orsay/live/boot.js`.

## Ce qu'il faut

- Windows et PowerShell pour les scripts de lancement ; Python 3.13 (version utilisée).
- Paquets Python de l'appli, dans `app\.venv` : `aiohttp`, `segno`, `numpy`, `yt-dlp`, `torch`, `demucs`,
  `torchaudio`. Versions en service et commande d'installation : `app/requirements.txt`.
- `ffmpeg` et `ffprobe` dans le PATH ; Node.js (moteur JavaScript de yt-dlp) ; Chrome pour l'écran du PC.
- Pour le mot à mot : le modèle MMS_FA de Meta dans `models/mms_fa.pt` (1,2 Go, adresse dans
  `app/processing.py`). Sa licence est CC-BY-NC : usage non commercial.
- Pour le relais : un serveur avec Python et `aiohttp`, derrière un serveur web qui fait le HTTPS. Le serveur
  en service et la façon de le remonter sont décrits dans `relay/README.md`.

## Lancer

Relais, une fois pour toutes sur le serveur : `relay.py` avec la variable `KARAOKE_HOST_TOKEN` (secret partagé
avec le PC), par exemple avec l'unité systemd fournie ; le pas à pas est dans `relay/README.md`. L'adresse du
relais est la constante `RELAY` de `app/karaoke.py`, ou l'option `--relay`.

Sur le PC, le même secret dans `host-token.txt` à la racine, puis :

```powershell
.\tv-orsay\start-tv.ps1              # écran = appli de la TV Samsung
.\tv-orsay\start-tv.ps1 -Ecran pc    # écran = Chrome en plein écran sur la sortie HDMI
.\tv-orsay\start-tv.ps1 -Ecran aucun # sans écran
.\tv-orsay\ecran.ps1 tv              # changer d'écran en cours de soirée (tv ou pc) ; sans argument : l'état
```

`app\start.ps1` lance l'appli avec l'écran Chrome seulement, sans rien pour la TV.

### Appli de la TV Samsung (plateforme Orsay, 2014)

Installation, une fois : sur la TV, se connecter au compte `develop`, donner l'adresse du PC dans « IP Setting »,
puis « Start User App Sync » pendant que `sync_server.py` tourne sur le port 80 du PC. L'appli installée n'est
qu'une coquille : elle charge `live/boot.js` depuis le PC à chaque lancement, l'écran évolue donc sans
réinstallation. L'adresse du PC est inscrite dans la coquille par `sync_server.py` au moment de l'installation :
si elle change, il faut refaire la synchronisation.

Le moteur de cette TV est un vieux WebKit (537.42) : `boot.js` est en ES5 strict. La TV ne lit que du H.264 ;
l'appli du PC ramène les vidéos en 1280×720.

Télécommande : haut / bas décalent les paroles, droite passe à la chanson suivante, OK met en pause ; rouge,
vert et jaune choisissent le niveau de voix (sans voix, moyenne, d'origine) ; bleu alterne entre la feuille de
paroles et l'affichage sur deux lignes.

## Fichiers propres à chaque poste, hors du dépôt

| Fichier (à la racine) | Rôle |
|---|---|
| `host-token.txt` | secret partagé avec le relais |
| `yt-cookies.txt` | session YouTube de l'appli, quand YouTube refuse les téléchargements anonymes |
| `voxtral.txt`, `voxtral-token.txt` | serveur de calcul distant, s'il y en a un : retrait de la voix, écoute pour le mot à mot, transcription des chansons sans fiche de paroles, contrôle à l'oreille des fiches (contrat en tête de `_remote_job`, dans `app/processing.py`) |
| `ampli-max.txt`, `sans-ampli.txt` | plafond de volume de l'ampli ; ne pas toucher à l'ampli du tout |
| `sans-tri-llm.txt` | couper le tri des résultats par Gemini |

La clé Gemini se donne par la variable d'environnement `KARAOKE_GEMINI_KEY` (ou `GEMINI_API_KEY`).
`calcul.txt`, versionné, règle le calcul (fils d'exécution, recouvrement, niveau sonore, priorité,
transcription des chansons sans fiche de paroles, contrôle à l'oreille des fiches).
`cache/` (chansons, file d'attente, liste de préparation), `models/`, `sauvegardes/` et `journal/` ne sont pas
versionnés.

## Limites connues

- La TV ne joue pas la « lecture directe » YouTube (le secours quand le téléchargement est refusé) : ces
  chansons ne passent que sur l'écran Chrome.
- Sur la TV, changer le niveau de voix change de fichier vidéo : 4 à 5 secondes de coupure.
- YouTube bloque par périodes les téléchargements ; Rutube est la source qui n'en dépend pas.
- Le calage mot à mot suit bien une voix seule ou du rap, mal les chœurs et les refrains à plusieurs voix.
- Les paroles transcrites à l'oreille sont approximatives : mesuré sur trois chansons aux paroles connues,
  93 % des mots retrouvés pour une chanson russe posée, 88 % pour une chanson anglaise, 71 % pour un morceau
  français au débit très rapide, et 3 à 12 % des mots affichés sont faux. Sans serveur de calcul, pas de
  transcription : la chanson passe sans paroles.
- Le contrôle à l'oreille des fiches ne vaut que ce que la transcription entend : un refrain en chœur ou un
  couplet très rapide qu'elle n'entend pas reste tel que la fiche le donne. Un écart de moins de 3 s est
  laissé au calage ordinaire (l'oreille ne date pas assez finement), et dans une chanson qui se répète à
  l'identique, un décalage égal à sa période passe inaperçu. Mesuré le 22/12/2026 sur les 44 chansons du
  cache qui ont une fiche, avec les temps que le serveur rend ce jour-là : 40 fiches laissées telles quelles
  (dont 5 que le calage donnait à tort pour douteuses), 2 recalées d'un bloc (37 lignes de 15 s ; 39 lignes
  de 82 s, et 20 lignes que le clip ne chante pas retirées), 2 complétées (20 et 3 lignes). Les mêmes
  fiches décalées exprès de 8 s à partir d'un couplet : écart retrouvé dans 32 chansons sur 34 quand la suite
  s'affiche trop tard, 15 sur 18 quand elle s'affiche trop tôt, et 96 à 98 % des lignes recalées à 0,3 s de
  leur place. 1 224 fiches d'une autre chanson essayées sur ces voix : 1 220 écartées sur le texte, 3
  annoncées douteuses, 1 remplacée par ce qui s'entend. Le contrôle du cache passe quand rien ne presse :
  une chanson ajoutée à la file sitôt téléchargée peut encore être contrôlée pendant qu'elle joue.
- Lien collé : la durée d'une vidéo de YouTube n'est connue qu'au téléchargement (une vidéo de plus de 12 min
  est refusée à ce moment-là, avec la raison). VK, Dzen et OK.ru sont lus par yt-dlp sans compte : une vidéo
  réservée aux inscrits est refusée. Essayé le 22/12/2026 contre les trois sites par le chemin de l'appli
  (`essais/essai_lien_reel.py`), sur six de leurs vidéos publiques : la fiche vient en 1 à 18 s selon le
  moment, la vidéo est prête à jouer 9 à 34 s après la demande. VK bride chaque connexion à ~2 Mbit/s : l'appli
  prend son flux HLS par 8 morceaux à la fois (22 s pour 1 min de vidéo en 720p, 34 s pour 2 min 34 ; son
  fichier d'un seul tenant demandait 175 s pour la seconde), soit une cinquantaine de secondes pour une chanson
  de 4 min, par extrapolation. OK.ru refuse par moments une demande qu'il accepte l'instant d'après : l'appli
  la refait, une fois pour la fiche et deux pour le téléchargement, ce qui retarde d'autant le refus d'une
  vidéo vraiment retirée. Trois sites sur un seul jour : rien ne dit qu'ils répondront de même demain.
