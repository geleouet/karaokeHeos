# Écran sur une TV Samsung Tizen (2015 et après)

L'appli installée sur la TV n'est qu'une coquille (`appli/`) : elle charge l'écran depuis le PC. C'est le même
écran que celui de l'ancienne TV, `../tv-orsay/live/boot.js`, servi par le même `../tv-orsay/sync_server.py`
(port 80). Une modification de `boot.js` vaut donc pour les deux TV.

Essayé sur une TV de 2016 seulement (Tizen 2.4, WebKit 538).

## Première installation sur une TV

1. **TV en mode développeur** : écran Apps, taper `12345`, mettre « Developer mode » sur On avec l'adresse du PC,
   puis débrancher la TV 30 secondes. « Develop mode » s'affiche ensuite en haut de l'écran Apps.
2. **Certificat** : dans le Certificate Manager de Tizen Studio (avec la « Samsung Certificate Extension »), un
   profil Samsung / TV nommé `karaoke-tv`, avec l'identifiant (DUID) de la TV. Une autre TV demande d'ajouter le
   sien au certificat de distribution. Garder le même certificat d'auteur : sinon la TV refuse les mises à jour.
   Si le Certificate Manager ne s'ouvre pas : son `eclipse.ini` porte une option (`--add-modules`) que le Java 8
   livré avec lui ne connaît pas. Le lancer par
   `javaw -jar plugins\org.eclipse.equinox.launcher_<version>.jar`, avec le `jdk` de Tizen Studio.
3. **Pare-feu** : ouvrir le port 80 du PC à la TV, et à elle seule (PowerShell administrateur) :
   `New-NetFirewallRule -DisplayName 'KaraokeTizen' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 80 -RemoteAddress <TV> -Program <python.exe> -Profile Any`
4. `.\installer.ps1 -Tv <adresse de la TV>`

Ensuite, l'appli « Karaoke » se lance depuis la TV. Elle trouve le PC toute seule, même s'il a changé d'adresse : il dit la
sienne au relais (`karaoke.egaetan.me/tv/pc`), qui ne la donne qu'aux appareils de la même box. L'adresse inscrite à
l'installation sert de secours quand le relais ne répond pas. L'image et le son vont toujours du PC à la TV directement :
les deux doivent être sur le même réseau, et la règle de pare-feu porte sur l'adresse de la TV.

## TV éloignée du PC, ou pare-feu fermé

Quand la TV ne joint pas le PC directement, elle affiche un code à six chiffres. Sur la page des téléphones, tout en
bas, « Relier une TV » : taper ce code. La TV passe alors par le relais, sans pare-feu à ouvrir, et reste reliée. La
même page montre les TV reliées et permet d'en retirer. Le PC doit être allumé avec le karaoké lancé, et chaque chanson
monte vers Internet (environ 25 Mo). La liaison directe est toujours essayée d'abord.

## Télécommande

Comme sur l'ancienne TV : haut / bas = paroles plus tôt / plus tard, droite = chanson suivante, OK = pause,
rouge / vert / jaune = niveau de voix, bleu = affichage des paroles. Retour ferme l'appli.

## Ce que cette TV ne sait pas faire

Jouer une vidéo et un son séparé en même temps (mesuré : l'image se fige). Le niveau de voix se change donc en
changeant de vidéo, comme sur l'ancienne TV, avec une courte coupure.
