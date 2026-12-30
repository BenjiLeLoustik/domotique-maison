# Domotique maison

Pilotage de la maison (TaHoma et Shelly) avec des boutons ou à la voix, en local sous Docker.

## Démarrer

```bash
g up
```

Puis ouvrir https://domotique-maison.wsl/ dans Chrome ou Edge. Après une modification du code : `g rebuild`.

## Comptes

Ils s'ajoutent dans l'onglet **Comptes**.

| Connexion | Ce qu'il faut |
| --- | --- |
| TaHoma, compte Somfy | e-mail et mot de passe Somfy |
| TaHoma, direct sur la box | adresse IP, code PIN, jeton du mode développeur |
| Shelly Cloud Control | e-mail et mot de passe, saisis sur la page officielle de Shelly |
| Shelly, clé cloud | serveur et « Authorization cloud key » |
| Shelly, direct | adresse IP du boîtier |

Les identifiants sont enregistrés **en clair** dans `data/config.json`, lisible par vous seul et exclu de Git.
Ne partagez pas ce fichier.

## Voix

- « Ouvre les volets du salon », « mets la baie vitrée à 50 % », « éteins tout »
- « Ferme les volets et allume la cuisine », « stop »
- « Lance le scénario bonne nuit », « quelle est la température de la chambre »

Les portails, garages et serrures demandent toujours une confirmation et ne sont jamais inclus dans « ouvre tout ».

Écoute permanente : le son est analysé par ce serveur (modèle Vosk français, `app/ear.py`) et n'est ni enregistré ni transmis. Sinon, le bouton micro utilise le navigateur : Chrome et Edge envoient en général le son à Google ou Microsoft.
L'interprétation de la phrase est faite ici.

## Connexion et données

Chacun crée son compte sur le site : il obtient sa propre maison, séparée des autres (comptes TaHoma et Shelly, programmes, météo).
Le propriétaire peut inviter d'autres personnes (Paramètres → Compte) : elles pilotent sa maison, sans gérer les connexions ni les invités.
Une personne = une maison. La limitation par adresse IP ne vise que les nouveaux appareils de la maison concernée.

Mot de passe oublié : l'administrateur du serveur obtient un lien pour en choisir un autre (ne crée aucun compte) :

```bash
docker exec -it domotique-maison-app-1 python -m app.secours
```

Un appareil reste connecté 90 jours après sa dernière utilisation. Après 5 échecs, une adresse attend 15 minutes.
La connexion exige HTTPS.

Tout est dans `data/maison.db` (SQLite), chiffré avec `cle/maison.cle`. Sans cette clé, la base est illisible :
sauvegarder les deux, séparément. Le chiffrement protège une copie de la base, pas un serveur entièrement piraté.

## Mettre sur un VPS

`compose.vps.yml` lance l'application sur `127.0.0.1:8010` ; le serveur web du VPS doit servir le domaine en HTTPS vers ce port
et transmettre `X-Forwarded-For`. Copier le projet avec `data/` et `cle/`, puis `docker compose -f compose.vps.yml up -d --build`.
Arrêter ensuite l'application locale, sinon les programmes automatiques partiraient deux fois.
`LOCAL_DEVICES` doit y rester désactivé, sinon un inconnu pourrait viser le réseau interne du serveur. Seules les connexions cloud (TaHoma et Shelly) marchent depuis un VPS, pas les adresses locales.

## Tests

```bash
docker build --target test -t domotique-test . && docker run --rm domotique-test
```

## Compteurs et historique

La page Énergie affiche un compteur par mesure Shelly. Un clic ouvre sa vue : mesures du moment et historique par jour, mois ou année.
Avec « Shelly Cloud Control », l'historique est celui de l'application Shelly (`/v2/statistics/power-consumption/em-1p`), lu à la demande puis gardé dans `data/energie.json`. Les autres connexions n'ont que les mesures relevées par l'application ou gardées par l'appareil.
Le rythme du temps réel est celui des envois du Shelly au cloud.

## Tempo

L'écran Énergie montre aujourd'hui et les sept jours suivants du forfait Tempo d'EDF. Couleurs officielles : RTE, avec api-couleur-tempo.fr en secours. Prévisions : [calendrier-tempo.fr](https://www.calendrier-tempo.fr) (CC BY 4.0), indicatives. Les compteurs prennent la couleur du jour en cours, et leur aiguille sur la première veille. Une bannière prévient la veille d'un jour rouge officiel. Réglage par écran : Paramètres, Écran.

## Tablette et veille

Trois écrans : Maison (TaHoma), Énergie (un tachymètre par mesure Shelly non masquée dans Appareils) et Météo (Open-Meteo : jour, 24 heures, semaine). On passe de l'un à l'autre en glissant le doigt. En bas à droite : la liste des appareils et les paramètres (connexions, voix, écran). Le bouton à deux moitiés inverse noir et blanc.
Après 5 minutes sans toucher l'écran, sans commande vocale et sans appareil TaHoma qui change, un écran noir n'affiche plus que les tachymètres. Durée : `IDLE`, graduation maximale : `SCALE`, dans `app/static/app.js`.

## Photos de la veille

Les photos viennent d'un dossier **Google Drive**, en lecture seule. Google Photos ne permet plus aux applications de lire les albums. Les images passent par le serveur sans y être enregistrées ; l'écran en garde une vingtaine en mémoire.

À faire une fois par serveur, sur https://console.cloud.google.com :

1. Créer un projet, puis activer **Google Drive API** (API et services, Bibliothèque).
2. Dans **Google Auth Platform**, créer l'application : type **Externe**, nom et e-mail au choix.
   Dans **Branding** : page d'accueil `https://ma-maison.neophp.fr/connexion`, confidentialité `https://ma-maison.neophp.fr/confidentialite`, domaine autorisé `neophp.fr`, pas de logo.
3. Dans **Audience**, cliquer sur **Publier l'application**. Sans cela, Google coupe la connexion tous les 7 jours.
4. Dans **Clients**, créer un client **Application Web** avec ces URI de redirection : `https://ma-maison.neophp.fr/api/google/retour` (VPS) et `http://localhost:8010/api/google/retour` (PC).
5. Enregistrer l'ID et le code secret, chiffrés dans la base :
   - PC : `docker compose exec app python -m app.google_cle`
   - VPS : `sudo docker compose -f compose.vps.yml exec app python -m app.google_cle`

Ensuite : Paramètres, Connexions, Google Drive, **Connecter**. Google prévient que l'application n'est pas validée, ce qui est normal pour une application personnelle : Paramètres avancés, puis Accéder. Une application non validée est limitée à 100 personnes.

Sur le PC, Google refuse les adresses en `.wsl` : ouvrir http://localhost:8010 pour cette étape seulement.

Une photo horizontale remplit l'écran, à une petite marge près. Les photos verticales sont réunies côte à côte, autant que la largeur le permet ; une verticale restée seule est recadrée en horizontal. Pendant ce défilement, les photos sont assombries (40 % par défaut, réglable), le micro est coupé et l'application n'interroge le serveur qu'une fois par minute. Un navigateur ne peut pas baisser le rétroéclairage de la tablette.

## Mot-clé vocal

Paramètres > Voix : activer l'écoute permanente et choisir le mot-clé (« Ok Maison » par défaut). Le réglage est propre à chaque écran.
Le navigateur ne transmet au serveur que les moments où quelqu'un parle (`app/static/micro.js`). Le son arrive par morceaux et il est analysé au fil de l'eau. Le serveur retire le bruit de fond, guette le mot-clé, puis transcrit l'ordre avec les noms des appareils de la maison.

## Programmes

Bouton Programmes de l'écran Maison : nom, action par appareil, et au besoin une heure et des jours. Ils sont dans `data/config.json` et l'application les lance elle-même : l'ordinateur doit être allumé à l'heure prévue (rattrapage de 5 minutes au plus). Portails et serrures en sont exclus.
Un programme remplace le scénario TaHoma du même nom.

## Températures

Extérieur : Open-Meteo, pour la commune choisie dans Paramètres, relue toutes les 15 minutes. Intérieur : première sonde TaHoma ou Shelly trouvée ; une sonde dont le nom contient « extérieur », « jardin », « terrasse »… remplace la météo.
