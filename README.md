<img src="icon.svg" width="96" align="right">

# Sentinelle 🛡️

Intégration Home Assistant qui surveille les tentatives de connexion à vos services publiés sur Internet, les localise et les affiche sur un planisphère, avec des alertes.

![Aperçu de la carte](apercu-carte.png)

Elle reprend la solution « maison » (YAML, script Python, capteur command_line, button-card), mais tout se règle désormais dans l'interface de Home Assistant.

## Ce que fait Sentinelle

- **Sources ajoutables à volonté**
  - **Home Assistant** : échecs de connexion et IP bannies, captés directement (aucune automatisation à écrire).
  - **Jellyfin** : lecture du journal serveur **par l'API** (URL + clé API administrateur). Pas de partage réseau, pas de modification du conteneur. Jellyfin n'inscrit pas les mauvais mots de passe dans son « journal d'activité », c'est pourquoi Sentinelle lit son fichier journal via `/System/Logs`.
  - **Bitwarden / Vaultwarden** : lecture du fichier journal. Classe les refus en mot de passe, double authentification ou jeton admin.
  - **Synology DSM (syslog)** : Sentinelle reçoit les journaux envoyés par le Centre des journaux de DSM (UDP). Échecs de connexion DSM, SSH, FTP, SMB… et blocages automatiques (« Host … was blocked »).
  - **Autre journal** : n'importe quel fichier et une expression régulière (Ubooquity, nginx, journal Jellyfin…).
  - **Service `sentinelle.record_attempt`** : pour injecter une tentative depuis une automatisation (DSM via syslog, etc.).
- **Classement** des adresses : réseau local, VPN, extérieur. Plages réglables. Les adresses locales et VPN ne sont ni localisées ni signalées.
- **Géolocalisation** gratuite et sans clé (ipwho.is), avec cache de 30 jours.
- **Alertes** vers une ou plusieurs entités de notification (Telegram, appli mobile…) ou un service `notify.xxx`. Une alerte par IP et par service toutes les N minutes. Les bannissements sont toujours signalés.
- **Historique persistant** (survit aux redémarrages), taille réglable.
- **Entités** : 5 compteurs (24 h, 7 j, pays, IP bannies, tentatives locales), dernière tentative, interrupteur des alertes, bouton « Vider l'historique ».
- **Événement `sentinelle_tentative`** pour vos propres automatisations.
- **Carte Lovelace `custom:sentinelle-card`** incluse et chargée automatiquement : planisphère avec arcs, compteurs, tableau, interrupteur d'alertes et corbeille.

## Installation

### Avec HACS
1. HACS › ⋮ › **Dépôts personnalisés** › ajoutez l'URL du dépôt, catégorie **Intégration**.
2. Installez **Sentinelle**, puis redémarrez Home Assistant.

### À la main
Copiez le dossier `custom_components/sentinelle` dans `/config/custom_components/`, puis redémarrez.

### Puis
**Paramètres › Appareils et services › Ajouter une intégration › Sentinelle.**
Indiquez vos plages locales et VPN et vos entités de notification. Le reste se fait avec le bouton **Configurer** de l'intégration :

| Menu | Usage |
|---|---|
| Réglages généraux | Plages réseau, notifications, délai entre alertes, taille de l'historique |
| Ajouter Jellyfin (API) | URL (ex. `http://192.168.0.10:8096`) et clé API |
| Ajouter Bitwarden / Vaultwarden | Chemin du journal (ex. `/share/logs_nas/vaultwarden/vaultwarden.log`) |
| Ajouter Synology DSM (syslog) | Port UDP (5514 par défaut) et adresse du NAS autorisée à envoyer |
| Ajouter un autre journal | Chemin + expression régulière avec un groupe `(?P<ip>…)` |
| Retirer des sources | Coche les sources à supprimer |

### La carte
Dans un tableau de bord : **Ajouter une carte › Sentinelle · Tentatives de connexion**. Ou en YAML :

```yaml
type: custom:sentinelle-card
title: Sécurité · Tentatives de connexion
max_rows: 12          # lignes du tableau
show_local: true      # montrer le réseau local dans le tableau
recent_hours: 24      # point orange si plus récent que ça
zoom: world           # cadrage de départ : world, auto, europe, france, home
zoom_controls: true   # boutons +, − et ⟲ sur le planisphère
colors:               # facultatif : couleur par service
  Ubooquity: "#f9c74f"
```

**Zoom** : boutons +, − et ⟲, double-clic pour zoomer sur un point, glisser pour se déplacer, Ctrl + molette sur ordinateur et pincement sur mobile. Le cadrage `auto` englobe la maison et toutes les tentatives extérieures.

## Prérequis qui restent manuels

Une intégration ne peut pas modifier ces réglages à votre place.

1. **Home Assistant derrière un reverse proxy** (`configuration.yaml`), sinon toutes les tentatives semblent venir du proxy :
   ```yaml
   http:
     use_x_forwarded_for: true
     trusted_proxies:
       - 192.168.0.170   # adresse du NAS / reverse proxy
     ip_ban_enabled: true
     login_attempts_threshold: 10
   ```
2. **Jellyfin** : Tableau de bord › Réseau › **Proxys connus** : ajoutez l'adresse du reverse proxy. Créez une clé dans Tableau de bord › **Clés API**.
3. **Vaultwarden** (seulement si vous le surveillez) : le conteneur doit écrire un fichier journal (`LOG_FILE=/logs/vaultwarden.log`, `LOG_LEVEL=warn`) dans un dossier que HA peut lire. Le plus simple : un dossier partagé dédié, en lecture seule pour un utilisateur dédié, monté dans HA via **Paramètres › Système › Stockage › Ajouter un stockage réseau** (usage « Partage »). Il apparaît alors sous `/share/<nom>`.

### Synology DSM
1. Dans Sentinelle : **Configurer › Ajouter Synology DSM (syslog)**, port `5514`, expéditeur autorisé = adresse du NAS.
2. Dans DSM : **Centre des journaux › Envoi des journaux**
   - cocher « Envoyer les journaux à un serveur syslog »
   - serveur = adresse locale de Home Assistant, port `5514`, protocole **UDP**, format **BSD (RFC 3164)**
   - dans **Types de journaux**, cocher au moins **Connexion**.
3. Faire un essai de mauvais mot de passe sur DSM : la ligne « DSM » apparaît aussitôt.

Les IP bloquées par le **blocage automatique** de DSM apparaissent comme « Bannie ». Vider l'historique ne les débloque pas dans DSM.

## Migrer depuis la solution maison

Une fois Sentinelle en place et vérifiée, vous pouvez retirer :
- `rest_command.securite_geoloc_ip`, les automatisations `securite_geoloc_tentatives` et `securite_journaux_nas_tentatives` ;
- les scripts `securite_enregistrer_tentative` et `securite_reinitialiser_historique` ;
- les capteurs `sensor.securite_tentatives_connexion` et `sensor.securite_journaux_nas`, le script `/config/securite/securite_journaux.py` ;
- `input_boolean.alerte_telegram_intrusions` (remplacé par `switch.sentinelle_alertes`) ;
- la carte button-card et `www/securite/planisphere.svg`.

Pour Jellyfin, la source API remplace le partage `logs-ha/jellyfin` : le volume ajouté au conteneur n'est plus utile. Gardez la déclaration des proxys connus.

L'historique de l'ancienne solution n'est pas repris.

## Limites

- Seul Home Assistant **bannit** les adresses. Jellyfin et Vaultwarden sont seulement **surveillés**.
- La géolocalisation donne le pays du serveur d'origine (souvent un VPN ou un hébergeur).
- ipwho.is est gratuit mais limité (environ 10 000 requêtes par mois). Le cache de 30 jours suffit largement pour un usage domestique.
- Pour lever un bannissement de HA : retirez l'adresse de `ip_bans.yaml`, puis redémarrez HA.

## Tester

Outils de développement › Actions :
```yaml
action: sentinelle.record_attempt
data:
  ip: 8.8.8.8
  service: Test
```
Puis videz l'historique avec le bouton de la carte.
