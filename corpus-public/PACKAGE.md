# Archive du pilote public

L’archive candidate `mule-public-pilot-0.1.1.tar.gz` contient les 12 FLAC, les manifestes, les
preuves de licence, le constructeur, le protocole et les modèles de résultats. Elle ne contient ni
résultats de codecs ni essais d’écoute.

Après extraction, depuis le répertoire `mule-public-pilot-0.1.1/` :

```sh
python prepare.py verify --with-audio --build-dir .
```

Cette commande fonctionne hors ligne avec les dépendances Python du projet. Pour reconstruire les
extraits depuis les sources épinglées :

```sh
python prepare.py build
python prepare.py verify --with-audio
```

La seconde forme utilise les répertoires `cache/` et `build/` créés dans le répertoire extrait.
L’archive n’a pas encore de DOI et ne doit pas être publiée avant la revue des licences et l’ajout
d’un contact indiqué dans `README.md`.
