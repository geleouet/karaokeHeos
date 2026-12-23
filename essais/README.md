# Essais de l'appli

Des bancs d'essai à rejouer après chaque changement : chacun charge le code de `app/`, le fait travailler sur
des données fabriquées sur place et dit ce qui tient et ce qui casse. Rien n'y dépend d'une soirée en cours :
ni l'appli en service, ni son cache, ni sa salle ne sont touchés.

## Lancer

Avec le Python de l'environnement de l'appli (celui qui a `numpy` et `aiohttp`), depuis la racine du dépôt :

```
python essais/tout.py                        les essais rapides : hors ligne, trois à quatre minutes en tout
python essais/tout.py niveau paroles         ceux-là seulement, quelle que soit leur classe
python essais/tout.py --sauf mots,tri        la classe, moins ceux-là
python essais/tout.py --classe navigateur    une autre classe (plusieurs : rapide,navigateur ; toutes : tout)
python essais/tout.py --liste                ce qui existe, avec la classe et le résumé de chaque essai
python essais/tout.py --bavard niveau        la sortie complète de l'essai, au fil de l'eau
python essais/tout.py calcul_reel -- --annulation    ce qui suit « -- » est passé à l'essai
```

Une ligne par essai : son nom, `ok`, `ÉCHEC` ou `sauté`, sa durée, et les vérifications manquées s'il y en a.
Code de sortie : 0 si tout passe, 1 sinon ; un essai sauté (outil absent, serveur non déclaré) n'est pas un
échec. Un essai se lance aussi seul : `python -I -X utf8 essais/essai_niveau.py` (0 : conforme, 1 : échec,
77 : sauté).

| Variable | Effet |
|---|---|
| `KARAOKE_APP` | le dossier de l'appli à essayer (aussi `--app`) ; par défaut `app/` du dépôt |
| `KARAOKE_ESSAI_JOURNAL=1` | le journal de l'appli s'affiche pendant l'essai |
| `KARAOKE_ESSAI_GARDER=1` | le dossier de travail reste après l'essai (aussi `--garder`) ; il reste toujours après un échec |
| `KARAOKE_CHROME` | où est Chrome, pour la classe `navigateur`, s'il n'est pas à sa place habituelle |
| `KARAOKE_CALCUL` | l'adresse du serveur de calcul, pour la classe `reseau`, à défaut de `voxtral.txt` |

## Classes

| Classe | Ce que c'est | Quand |
|---|---|---|
| `rapide` | hors ligne, calcul léger (ffmpeg sur quelques secondes de son), moins d'une minute par essai | à chaque changement : c'est la suite par défaut |
| `navigateur` | la page écran et la page des téléphones dans un Chrome sans fenêtre, muet et sans réseau | quand `tv.html`, `remote.html`, le relais ou ce que l'appli leur envoie a changé |
| `reseau` | un vrai service au-dehors : le serveur de calcul, ou les sites du lien collé (VK, Dzen, OK.ru) | sur demande ; pour `calcul_reel`, serveur allumé et libre |
| `materiel` | un vrai appareil de la maison (ampli, TV) | aucun essai de cette classe pour l'instant |
| `lourd` | Demucs ou le modèle d'alignement sur ce poste | aucun essai de cette classe pour l'instant ; `calcul_reel -- --local` lance Demucs sur 20 s de son |

## Ce que chaque essai vérifie

| Essai | Classe | Vérifie | Durée |
|---|---|---|---|
| `import` | rapide | l'appli se charge sans rien toucher (cache vide, aucun réglage), ne sert à l'écran que les fichiers d'une chanson, tire son code de salle et trouve ses paquets | 2 s |
| `reglages` | rapide | `calcul.txt` se lit, se borne et arrive jusqu'à Demucs (faux modèle : aucun calcul) | 3 s |
| `tri` | rapide | l'ordre des résultats de recherche : rangs de Rutube, fusion avec YouTube, jumeaux, hors sujet, verdict de Gemini, ses pannes et son arrêt | 2 s |
| `paroles` | rapide | lecture des fiches, translittération, activité et reprises de la voix, calage ligne à ligne, choix d'une fiche parmi celles de LRCLIB | 1 s |
| `mots` | rapide | l'alignement mot à mot à partir d'une « écoute » fabriquée : lignes recalées, autre version, texte seul, texte étranger ; et l'affineur, qui passe la file puis le cache | 3 s |
| `niveau` | rapide | le niveau sonore commun : chanson remontée sans perdre le calage des fichiers entre eux, fichiers tenus par un lecteur, file et reprise après un arrêt, voix gardée pour l'alignement, mise à niveau refaite depuis les sauvegardes | 35 s |
| `preparation` | rapide | la préparation d'une chanson par les vrais `downloader` et `separator` : étapes et attentes annoncées, fichiers, niveau, paroles calées ; serveur de calcul qui refuse, Demucs qui échoue, calage douteux, chanson gardée avec sa voix | 20 s |
| `etat_ecran` | rapide | l'état envoyé aux écrans et aux téléphones (fichier de départ, niveaux de voix, lignes d'état), la file enregistrée puis reprise | 1 s |
| `ecrans` | rapide | un seul écran a la main quand l'appli de la TV et Chrome sont branchés tous les deux (faux écrans) : lui seul fait avancer la file, attente du retour de la TV, redémarrages de l'appli, lecture directe | 10 s |
| `serveur_calcul` | rapide | le retrait de la voix confié au serveur de calcul, contre un faux serveur : cas normal, son au-delà de la pleine échelle, serveur occupé, échecs (serveur laissé de côté), jeton, serveur éteint | 30 s |
| `ampli` | rapide | l'ampli HEOS vu par `heos.py`, contre un faux ampli : liaison, volume, morceau et position, liaison perdue puis reprise, ampli qui ne répond plus | 30 s |
| `telephones` | rapide | ce que les téléphones demandent à l'appli : liste des chansons prêtes, « pour qui ? », réglages de la chanson en cours transmis à l'écran, annonce « aucun écran ouvert », file reprise sans la TV ; le journal dans un fichier ; la priorité que l'appli se donne | 10 s |
| `relais` | rapide | la liaison de l'appli avec le relais quand elle tombe, derrière le vrai relais lancé sur ce poste, avec de faux téléphones : le relais qui redémarre (il a tout oublié), puis le PC qui perd le relais un moment pendant qu'un téléphone s'en va ; l'appli oublie les téléphones à la coupure, la note au journal (une fois, pas à chaque nouvel essai manqué), et ne compte ensuite que ceux qui sont là | 7 s |
| `adresse_pc` | rapide | l'appli d'une TV trouve le PC par le relais (`/tv/pc`), derrière le vrai relais lancé sur ce poste : l'adresse dite par le PC n'est donnée qu'à un appareil sorti par la même box, ce qui n'est pas une adresse de réseau privé est refusé, deux PC dans la maison, PC qui s'en va ou change de réseau, la vraie appli qui dit la sienne | 3 s |
| `tv_eloignee` | rapide | une TV servie par le relais, derrière le vrai relais lancé sur ce poste et la vraie liaison de l'appli, avec un faux serveur local de la TV : mise en relation par un code (mal tapé, inconnu, expiré, trop d'essais), écran, vidéo entière ou par tranches, à l'octet près, plusieurs lectures à la fois, lecteur qui s'en va, liaison de l'écran, tout ce qu'une TV n'a pas à demander, clé inventée, TV retirée, PC qui perd le relais | 4 s |
| `un_encodage` | rapide | les fichiers d'une chanson traitée écrits d'emblée au niveau sonore commun : niveau obtenu, calage à l'échantillon près, marque, replis, résultat au moins égal à celui du chemin d'avant | 45 s |
| `liste_preparation` | rapide | la liste de préparation (`/preparer`) : page réservée à ce poste, recherche d'une ligne et lecture d'une playlist, ordre des travaux (la soirée d'abord), égards pour YouTube, échecs et reprise, alignement mot à mot, redémarrage de l'appli | 15 s |
| `alignement_ailleurs` | rapide | l'écoute du modèle d'alignement confiée au serveur de calcul, contre un faux serveur : cas normal, serveur qui ne le propose pas, serveur occupé, réponses fausses, puis dans la passe mot à mot | 15 s |
| `transcription` | rapide | les paroles transcrites à l'oreille pour une chanson sans fiche, contre un faux serveur : ce qui part et ce qui revient, serveur qui ne le propose pas, occupé, réponses fausses, corrections de temps que le serveur déclare (`word_shift`, `onset`), découpage en lignes, ce qui est écarté, passe mot à mot, chaîne complète ; un calcul de fond annulé pour laisser la place, un serveur en retard ; puis le serveur pris à la préparation, et la demande refaite par l'appli tant que la chanson attend ou joue | 40 s |
| `controle` | rapide | le contrôle à l'oreille des fiches de paroles, à partir d'une « écoute » et d'une transcription fabriquées : fiche juste, fiche d'une autre chanson (écartée, ou gardée si le modèle d'alignement la suit), couplet affiché trop tard (déplacé, ou annoncé douteux si le modèle d'alignement le suit là où il est), couplet repris plus loin, chant que l'oreille date trop tôt, clip plus court que la version de la fiche, couplet absent de la fiche, passage inventé par la transcription, fin d'une autre version, final décalé, toute la suite décalée dans une chanson qui se répète, lignes d'un passage déplacé que l'oreille n'a pas entendues (posées sur les reprises de la voix), lignes que le modèle d'alignement suivait par hasard (elles ne retiennent pas un déplacement), transcription qui ne déclare aucune correction de ses temps, tout ce qui ne doit rien changer ; l'alignement mot à mot rejoué derrière le contrôle (fiche que l'alignement libre avait déplacée, texte sans temps) ; puis dans l'appli : une demande par chanson de la soirée, paroles corrigées envoyées à l'écran, serveur pris ou en retard ; enfin les fiches du cache, contrôlées quand rien ne presse : la soirée puis la liste de préparation d'abord, tout ce qui les fait attendre (y compris une chanson qui arrive pendant que l'appli interroge le serveur), le contrôle abandonné pour une chanson qui arrive, une chanson qui entre dans la file pendant son contrôle, serveur en retard, fiche remplacée, relectures du cache, enchaînement sans attendre la minute | 20 s |
| `lien` | rapide | un lien collé à la place d'une recherche (YouTube, Rutube, VK, Dzen, OK.ru), sites simulés : ce qui est reconnu comme un lien et l'adresse que l'appli en garde, la vidéo rendue et ses refus, un site qui refuse un instant puis donne la vidéo (redemandé après une pause : une fois pour la fiche, deux pour le téléchargement), la page qui ne fait qu'afficher la vidéo d'un autre site, le téléchargement par le seul extracteur du site, son flux HLS d'abord ; puis dans l'appli : la recherche d'un téléphone, une ligne de la liste de préparation (seule, ou « artiste - titre » suivi du lien), une vidéo qui se révèle trop longue au téléchargement, l'attente annoncée selon le site ; la page des téléphones reconnaît les mêmes liens que l'appli | 4 s |
| `page` | navigateur | `tv.html` dans un vrai Chrome branché sur le vrai serveur de l'appli : veille, reconnexion, rechargement, une longue file qui tient dans l'écran, une chanson (feuille de paroles, balayage mot à mot, décompte, phonétique, niveau de voix, fin), le mode écoute et son horloge, des paroles transcrites à l'oreille qui arrivent en cours de chanson | 1 min |
| `page_telephone` | navigateur | `remote.html` dans un vrai Chrome à la taille d'un téléphone, derrière le vrai relais lancé sur ce poste et la vraie liaison de l'appli : prénom demandé, lien collé qui part tout seul et une seule fois, vidéo affichée avec le nom de sa source puis ajoutée à la file, lien refusé avec sa raison, lien tapé à la main, recherche ordinaire et aide à la saisie, vidéo trop longue signalée ; la chanson en cours dans la barre du bas, ses réglages, « Passer » en deux appuis, les titres sans leurs mentions d'éditeur ; une TV éloignée reliée par son code, puis retirée | 13 s |
| `lien_reel` | reseau | le lien collé contre les vrais VK, Dzen et OK.ru, sans compte, sur les vidéos que yt-dlp garde pour ses propres essais de ces sites (aucune adresse dans le dépôt) ou sur des liens donnés en argument : la fiche de la vidéo lue par le chemin de l'appli ; avec `-- --telecharger`, jusqu'à deux vidéos par site téléchargées par `download_video` dans le cache de l'essai (flux HLS, format de la TV, son AAC, durée annoncée, fichiers annexes), puis le même lien collé de nouveau, rendu sans rien redemander au site. Un site qui refuse ce jour-là fait échouer l'essai | 30 s ; 2 à 3 min et une centaine de Mo avec `--telecharger` |
| `calcul_reel` | reseau | le vrai serveur de calcul : retrait de la voix d'un son, préparation d'une chanson entière (avec la transcription de sa voix, faute de fiche de paroles, si le serveur la propose), abandon (`--annulation`), même résultat que ce poste (`--local`, lourd) | selon le serveur |

D'autres essais peuvent s'y ajouter : `python essais/tout.py --liste` donne la liste à jour.

## Ce que les essais ne touchent pas

- **Le code essayé** est celui de `KARAOKE_APP`, sinon `app/` du dépôt.
- **Les fichiers** : chaque essai a son dossier de travail, `essais/tmp/travail/<essai>-<heure>-<pid>/`, effacé
  s'il passe. Tous les chemins que l'appli calcule en se chargeant (cache, `calcul.txt`, `voxtral.txt`, jetons,
  file d'attente) sont détournés vers lui avant tout usage : le vrai cache n'est ni lu ni écrit.
- **Le réseau** est coupé : toute connexion vers autre chose que ce poste est refusée et comptée comme un
  échec. La classe `reseau` le rouvre : vers le seul serveur de calcul pour `calcul_reel`, en entier pour
  `lien_reel` (les vidéos viennent de serveurs dont le nom change d'une vidéo à l'autre).
- **La salle** est `ZZZZ`, le relais une adresse de ce poste où personne n'écoute, les serveurs d'essai
  prennent les ports 8790 à 8799.
- **Les chansons** sont fabriquées (notes tenues, mire animée) et les paroles inventées : aucun morceau, aucune
  parole dans le dépôt. Un essai qui veut un vrai morceau le prend en argument (`calcul_reel -- --clip`).

## Ce qui n'est pas couvert

- Ce qui s'entend : la qualité du retrait de la voix, du mélange, du niveau sonore à l'oreille.
- La vraie TV et son appli, le vrai ampli (seulement un faux, qui parle comme lui).
- YouTube, Rutube, VK, Dzen, OK.ru, Deezer, LRCLIB et Gemini eux-mêmes : leurs réponses sont simulées. Un
  changement de leur côté ne se voit pas ici — sauf, sur demande, pour le lien collé vers VK, Dzen et OK.ru
  (`lien_reel`).
- Demucs et le modèle d'alignement eux-mêmes : remplacés par des bouchons, sauf `calcul_reel -- --local`.
- Le relais en service et la page des téléphones au-delà de la recherche et de l'ajout : `page_telephone`
  ouvre la page derrière le relais lancé sur ce poste, pour ce chemin-là seulement ; `telephones` essaie ce que
  l'appli répond aux téléphones, derrière un faux relais ; `preparer.html` n'est ouverte dans aucun navigateur.
- Les vraies chansons : durées longues, paroles réelles, clips remontés.

## Écrire un essai

Un fichier `essai_<nom>.py` qui commence par les quatre lignes données en tête de `_commun.py`, porte une ligne
`CLASSE = "rapide"` et une documentation dont la première ligne dit ce qu'il vérifie ; il prend le code de
l'appli par `c.appli("karaoke")`, compte ses vérifications par `c.verifier(...)` et finit par `c.bilan()`.
`_commun.py` fournit le dossier de travail, les ports, les sons et les clips fabriqués ; `_navigateur.py`, le
Chrome sans fenêtre des essais de la classe `navigateur`.
