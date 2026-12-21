# Corpus public MULE — pilote 0.1.1

Ce répertoire contient un **pilote technique de 12 extraits de 30 secondes**, pas encore une étude
perceptuelle indépendante. Les sources sont uniquement sous **CC0, CC BY ou CC BY-SA**. Le split
train/dev/test et les six extraits destinés à l’écoute ont été figés avant toute comparaison de
codecs.

La version 0.1.1 remplace les anciens Ogg et MP3 par des WAV vérifiés, avant toute comparaison de
codecs. Les splits et les identifiants du sous-ensemble d’écoute sont inchangés.

## État actuel

- 12 enregistrements d’artistes distincts : 3 `train`, 3 `dev`, 6 `test` ;
- 6 extraits `test` prédéclarés pour une future écoute ABX ;
- FLAC stéréo 44,1 kHz, 16 bits, exactement 1 323 000 frames par extrait ;
- 12 sources dans un conteneur sans perte (FLAC, WAV ou ALAC) ;
- **aucune source lossy** : le validateur refuse tout Ogg, MP3 ou autre format interdit ;
- SHA-256 calculés pour chaque original, SHA-1 recoupés avec les métadonnées des sources ;
- réponses API de licence conservées dans `provenance/` ;
- campagne objective MULE/Opus locale terminée : 48 mesures `dev` de préflight et 96 mesures `test`
  verrouillé, sans échec, à 96/128/160 kb/s interpolés ; détails dans `results/report.md` ;
- **aucun test d’écoute ABX réalisé** et aucune conclusion perceptuelle générale tirée de ce pilote.

Ce pilote sert à valider la chaîne de provenance et de construction. Sa taille ne permet pas de
tirer des conclusions perceptuelles généralisables.

## Contenu

| Fichier | Rôle |
|---|---|
| `MANIFEST.json` | Sources, licences, attributions, hashes, splits et extraits — source de vérité |
| `BUILD-MANIFEST.json` | Hashes et formats des FLAC produits, liés au hash du manifeste source |
| `prepare.py` | Téléchargement vérifié, décodage, découpage et validation hors ligne |
| `provenance/` | Réponses brutes des API Internet Archive et Wikimedia Commons |
| `LICENSES.md` | Attributions et obligations par enregistrement |
| `PROTOCOL.md` | Protocole objectif et ABX à suivre avant publication des résultats |
| `results/` | Modèles pour les mesures brutes et l’environnement logiciel |
| `listening/` | Modèle de journal d’essais ABX anonymisés |

Les répertoires `cache/` et `build/` sont ignorés par Git. Les fichiers audio générés sont destinés
à une archive séparée, par exemple Zenodo, plutôt qu’à alourdir le dépôt de code.

## Construire et vérifier

Depuis la racine du dépôt :

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python corpus-public/prepare.py build
.venv/bin/python corpus-public/prepare.py verify --with-audio
```

`build` télécharge les originaux dans `corpus-public/cache/`, vérifie leur taille, leur SHA-256 et
leur SHA-1, puis produit les FLAC dans `corpus-public/build/audio/`. FFmpeg est trouvé via
`FFMPEG`, sur le `PATH`, ou via le paquet Python `imageio-ffmpeg`.

La vérification sans `--with-audio` ne nécessite ni réseau ni fichiers audio :

```sh
.venv/bin/python corpus-public/prepare.py verify
.venv/bin/python -m pytest -q tests/test_public_corpus.py
```

Toute modification de `MANIFEST.json` invalide le `BUILD-MANIFEST.json` actuel et impose une
nouvelle construction. Après le gel du test, modifier le manifeste pour améliorer les résultats
serait une violation du protocole.

## Transformations

Le constructeur décode la première piste audio avec FFmpeg, duplique le mono en stéréo, refuse les
fichiers de plus de deux canaux sans règle de downmix explicite, rééchantillonne avec **soxr VHQ**
et coupe le milieu de l’enregistrement. Il n’applique **ni normalisation ni dither** et refuse un
extrait dont le pic dépasse la pleine échelle. Les positions de coupe et les pics sont consignés
dans `BUILD-MANIFEST.json`.

Toutes les sources sont dans un conteneur sans perte. Cela ne supprime ni le bruit propre à une
prise de son ni les traitements déjà appliqués par leurs auteurs ; ces informations restent
documentées dans le manifeste.

## Avant publication

1. Faire relire les licences et les attributions, notamment pour les territoires visés.
2. Ajouter un contact pour les demandes de retrait et conserver les preuves de licence.
3. Publier les FLAC, les deux manifestes, `provenance/`, les licences et le protocole sur Zenodo
   avec un DOI, puis enregistrer le hash de l’archive.
4. Publier ensuite les résultats bruts et l’environnement logiciel, jamais seulement les moyennes.
5. Pour l’ABX, pré-enregistrer le protocole et obtenir des évaluateurs indépendants avant de
   dévoiler les identités des codecs.

Voir `PROTOCOL.md` pour les règles détaillées et `LICENSES.md` pour les attributions.
