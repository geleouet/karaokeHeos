# Relais du karaoké : le serveur derrière `karaoke.egaetan.me`

Ce dossier est tout ce qui tourne sur le serveur. Ce fichier dit ce que fait le relais, comment il est
installé sur le serveur en service, et comment le remonter de zéro sur un autre.

## Ce qu'il fait

```
téléphones ── https / wss ──> nginx (443) ──> relay.py (127.0.0.1:9200) <── wss, ouvert par le PC ── appli du PC
```

Le relais ne connaît rien au karaoké : il fait passer les messages entre les téléphones des invités et le PC
de la maison, qui n'ouvre ainsi aucun port vers Internet. Il ne garde rien sur disque, tout est en mémoire.

| Chemin | Rôle |
|---|---|
| `/` | page d'accueil (`static/home.html`) |
| `/<CODE>` | page des téléphones (`static/remote.html`), `<CODE>` = les quatre lettres de la salle |
| `/ws/room/<CODE>` | WebSocket d'un téléphone |
| `/ws/host?room=<CODE>` | WebSocket du PC, avec l'en-tête `Authorization: Bearer <secret>` |
| `/tv/pc` | `{"pc": "192.168.x.y"}` : l'adresse du PC sur le réseau de la maison, pour l'appli d'une TV sortie par la même box ; `{"pc": null}` pour tout autre demandeur |
| `/tv/lier` | le code qu'affiche une TV éloignée, puis sa clé une fois ce code tapé sur un téléphone de la salle |
| `/e/<clé>/…` | ce qu'une TV reliée demande au PC (écran, vidéos, `/ws/tv`), et rien d'autre de lui |
| `/e/<clé>/billet`, `/m/<billet>/<fichier>` | le billet d'une TV reliée, puis une vidéo par ce billet, en HTTP simple |
| `/ws/pipe` | WebSocket ouvert par le PC pour répondre à une TV, avec le même secret que `/ws/host` |
| `/healthz` | `{"ok": true, "rooms": 1, "hosts": 1, "phones": 3}` |

Le protocole (qui envoie quoi) est décrit en tête de `relay.py`. Garde-fous, constantes en haut du même
fichier : 60 téléphones par salle, 16 Kio par message de téléphone et 1 Mio par message du PC, 20 messages
d'un coup puis 2 par seconde et par téléphone, ping toutes les 25 s, salle sans PC supprimée au bout de 6 h
(dans les 10 min si plus aucun téléphone n'y est).

Une TV éloignée reçoit les chansons par le serveur : environ 25 Mo chacune, qui montent du PC puis redescendent.
Le relais ne garde ni vidéo ni clé : c'est le PC qui lui donne, à chaque connexion, les empreintes des clés qu'il
accepte (`app/tunnel.py`). La clé est dans l'adresse des demandes, donc dans le journal d'accès de nginx.

Le lecteur vidéo d'une TV Samsung de 2016 refuse tout HTTPS, alors que le reste de la page y passe : nginx laisse donc
`/m/` en HTTP simple, sur le port 80, et renvoie tout le reste vers le HTTPS. Quelqu'un placé sur le trajet peut voir
la vidéo et son billet ; ce billet n'ouvre que les vidéos, et tombe quand on retire la TV.

Seul le PC peut ouvrir une salle : il lui faut le secret. Un téléphone n'a besoin que du code de la salle,
c'est l'invitation.

## Le serveur en service

Relevé le 21 décembre 2026.

| | |
|---|---|
| Système | Ubuntu 24.04 LTS, x86_64 ; un petit serveur suffit (le relais occupe 25 Mo de mémoire) |
| Python | 3.12.3 du système, `aiohttp` 3.9.1 par le paquet `python3-aiohttp` : pas d'environnement virtuel |
| Serveur web | nginx 1.24.0, qui porte le HTTPS et passe tout à `127.0.0.1:9200` |
| Certificat | Let's Encrypt, posé par certbot 2.9.0 (`python3-certbot-nginx`), renouvelé par `certbot.timer` |

| Sur le serveur | Dans ce dossier |
|---|---|
| `/opt/karaoke-relay/relay.py`, `/opt/karaoke-relay/static/*.html` (à root, lecture seule) | `relay.py`, `static/` |
| `/etc/systemd/system/karaoke-relay.service` | `karaoke-relay.service` |
| `/etc/karaoke-relay/relay.env` (dossier 700 à root : le secret) | modèle `relay.env.exemple` |
| deux blocs `server` dans la configuration de nginx | `nginx-karaoke.conf` |
| `/etc/letsencrypt/live/karaoke.egaetan.me/` | rien : certbot le recrée |

Les trois fichiers installés dans `/opt/karaoke-relay` étaient identiques à ceux de ce dossier à cette date
(mêmes empreintes SHA-256) : ce qui est versionné ici est ce qui tourne.

L'unité systemd enferme le service : utilisateur jetable (`DynamicUser`), système de fichiers en lecture
seule, 160 Mo et 30 % d'un cœur au plus, et **le réseau limité à la machine elle-même**
(`IPAddressAllow=localhost`). Le relais doit donc rester derrière un serveur web installé sur la même
machine ; l'ouvrir directement sur Internet demande de modifier l'unité.

## Le remonter sur un serveur neuf

Il faut un nom de domaine : un enregistrement A (le sous-domaine `karaoke` ici) vers l'adresse du serveur.
Puis, depuis une copie de ce dossier sur le serveur :

```bash
# 1. paquets
sudo apt update
sudo apt install python3-aiohttp nginx certbot python3-certbot-nginx

# 2. code
sudo install -d -m 755 /opt/karaoke-relay/static
sudo install -m 644 relay.py /opt/karaoke-relay/
sudo install -m 644 static/home.html static/remote.html /opt/karaoke-relay/static/

# 3. secret partagé avec le PC
python3 -c "import secrets; print(secrets.token_urlsafe(32))"    # à noter : il va aussi sur le PC
sudo install -d -m 700 /etc/karaoke-relay
sudo install -m 600 relay.env.exemple /etc/karaoke-relay/relay.env
sudo nano /etc/karaoke-relay/relay.env                            # y mettre le secret tiré à l'instant

# 4. service
sudo install -m 644 karaoke-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now karaoke-relay
curl http://127.0.0.1:9200/healthz       # {"ok": true, "rooms": 0, "hosts": 0, "phones": 0}
```

Dans nginx, ajouter ce bloc (dans `/etc/nginx/sites-available/karaoke`, lié depuis `sites-enabled`, ou dans le
bloc `http` de `nginx.conf` comme sur le serveur en service), avec le bon nom :

```nginx
server {
    listen 80;
    server_name karaoke.example.org;
    location / {
        proxy_pass http://127.0.0.1:9200;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_read_timeout 3600s;
    }
}
```

```bash
# 5. nginx, puis le HTTPS : certbot complète le bloc et ajoute la redirection depuis le port 80
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d karaoke.example.org
curl https://karaoke.example.org/healthz
```

Certbot renvoie tout le port 80 vers le HTTPS. Pour les TV éloignées, remplacer ensuite son second bloc par celui de
`nginx-karaoke.conf`, qui laisse passer `/m/`, puis recharger nginx.

Côté PC, deux choses désignent le relais :

- son adresse : la constante `RELAY` de `app/karaoke.py`, ou l'option `--relay hôte[:port]` (un relais sur
  `127.0.0.1` est joint sans chiffrement, pour les essais) ;
- le secret : le même texte dans `host-token.txt`, à la racine du dépôt (fichier ignoré par git).

Pour un autre port que 9200 : `KARAOKE_PORT` dans `relay.env` et la ligne `proxy_pass`.

## Le mettre à jour

Copier ce dossier sur le serveur, remplacer les fichiers, redémarrer si `relay.py` a changé :

```bash
scp -r relay <utilisateur>@<serveur>:/tmp/karaoke-relay-upload      # depuis le PC

# puis sur le serveur
sudo install -m 644 /tmp/karaoke-relay-upload/relay.py /opt/karaoke-relay/
sudo install -m 644 /tmp/karaoke-relay-upload/static/*.html /opt/karaoke-relay/static/
sudo systemctl restart karaoke-relay                                # seulement si relay.py a changé
rm -r /tmp/karaoke-relay-upload
```

- Les fichiers de ce dossier gardent des fins de ligne Unix même sous Windows (`.gitattributes` à la racine) :
  ils peuvent partir tels quels du PC vers le serveur.
- Les pages de `static/` sont relues à chaque demande : une nouvelle `remote.html` est prise au prochain
  chargement de la page sur les téléphones, sans redémarrer le service.
- Redémarrer le service coupe toutes les connexions et oublie les salles. Le PC se reconnecte seul (nouvel
  essai après 1 s, puis de plus en plus espacé jusqu'à 30 s) et rouvre sa salle ; les téléphones la
  retrouvent ensuite. L'appli du PC oublie les téléphones qu'elle connaissait dès que sa liaison tombe, et
  ne compte que ceux qui reviennent : le `phones` de son `/healthz` (ceux qui ont dit leur prénom) ne
  dépasse pas celui du relais. À éviter au milieu d'une soirée.

## Le surveiller

```bash
systemctl status karaoke-relay
journalctl -u karaoke-relay -f               # salles, PC connecté ou déconnecté
curl -s http://127.0.0.1:9200/healthz        # sur le serveur
curl -s https://karaoke.egaetan.me/healthz   # de n'importe où
sudo certbot renew --dry-run                 # le renouvellement lui-même est fait par certbot.timer
```

Changer le secret : modifier `/etc/karaoke-relay/relay.env`, `sudo systemctl restart karaoke-relay`, mettre le
même texte dans `host-token.txt` sur le PC et relancer l'appli.

## Ce qui n'est pas dans le dépôt

- le secret (`relay.env` sur le serveur, `host-token.txt` sur le PC) ;
- l'adresse du serveur et son accès SSH ;
- la zone DNS du domaine.
