# Protocole d’évaluation du corpus public

Ce protocole doit être suivi **avant** toute comparaison sur le split `test`. Le pilote sert à
valider la logistique ; il ne donne pas une puissance statistique suffisante pour conclure à une
préférence perceptuelle générale.

## 1. Séparation des données

| Split | Usage autorisé | Items |
|---|---|---|
| `train` | Entraînement des tables CDF et apprentissage de modèles | `pilot-001`, `pilot-006`, `pilot-010` |
| `dev` | Réglages de l’encodeur et choix des variantes | `pilot-003`, `pilot-007`, `pilot-009` |
| `test` | Une évaluation finale verrouillée | `pilot-002`, `pilot-004`, `pilot-005`, `pilot-008`, `pilot-011`, `pilot-012` |

Les artistes sont disjoints entre splits. Le sous-ensemble d’écoute est exactement constitué des
six items `test`, choisis pour leur diversité avant tout encodage comparatif :

- `pilot-002` : clavecin, source WAV CC0 ;
- `pilot-004` : pièce originale ;
- `pilot-005` : soul / Hammond ;
- `pilot-008` : musique épique, source PCM 24 bits ;
- `pilot-011` : musique audiovisuelle, source WAV flottante ;
- `pilot-012` : basses / 808.

Il est interdit de déplacer un item vers un autre split, de remplacer un extrait ou d’ajuster les
réglages après consultation des résultats `test`. Toute nouvelle variante demande un nouveau split
`test` gelé.

## 2. Mesures objectives

1. Geler le commit MULE, les paramètres et les versions des outils dans
   `results/environment.json` (modèle fourni).
2. Encoder chaque item avec MULE et les codecs de référence, en conservant les débits réels par
   item. Opus est la référence principale reproductible.
3. Comparer à **débit audio réel moyen égal sur chaque split**, avec interpolation documentée entre
   les deux réglages encadrant chaque débit cible. Un poids commun aux deux réglages est choisi pour
   atteindre le débit moyen cible, puis appliqué aux métriques de chaque item ; les débits et poids
   par item sont conservés. Ne pas comparer uniquement des réglages nominaux ni extrapoler.
4. Conserver les résultats de chaque item dans `results/raw.csv` (modèle fourni), y compris les
   échecs et les valeurs manquantes. Publier uniquement des moyennes serait insuffisant.
5. Publier les paramètres, les poids d’interpolation, les scripts d’analyse et les intervalles de
   confiance. Les artistes, pas seulement les morceaux, sont les groupes de résampling.
6. Vérifier que toutes les sources respectent la politique sans perte du manifeste. Documenter les
   traitements amont sans confondre conteneur sans perte et prise de son neutre.

Le pilote ne contient que six items `test` : les intervalles seront larges et servent surtout à
valider la chaîne de mesure.

## 3. Écoute ABX indépendante

### Pré-enregistrement

Avant le premier essai, figer :

- les hypothèses et le critère principal ;
- le nombre de participants et de trials, sans l’ajuster après les résultats ;
- les critères d’inclusion et d’exclusion des participants et des sessions ;
- le matériel, le niveau d’écoute et la procédure d’égalisation de loudness ;
- la méthode d’alignement gapless et de compensation du délai des codecs ;
- le plan d’analyse et le traitement des comparaisons multiples.

### Déroulement

- Comparaisons **original contre MULE**, **original contre Opus** et, si utile, **MULE contre Opus**,
  à débit réel documenté.
- Étiquettes anonymes et ordre des présentations randomisé par session et par item.
- Ni l’évaluateur ni l’administrateur de session ne doivent connaître l’identité du codec pendant
  le trial (double aveugle).
- Recruter des évaluateurs indépendants de l’auteur, en documentant séparément débutants et
  auditeurs entraînés. Ne pas confondre l’auto-évaluation de l’auteur avec un test indépendant.
- Conserver l’ordre réel des stimuli, les réponses et les temps de réponse dans
  `listening/trials.csv`, en utilisant uniquement des identifiants de participants pseudonymes.

### Publication

Publier le protocole, les critères d’exclusion, les données trial par trial anonymisées et le code
d’analyse. Les identités des codecs ne sont révélées qu’après le verrouillage des données. Un
résultat non significatif doit être publié comme tel ; un pilote de six extraits ne doit pas être
présenté comme une preuve de transparence.

## 4. Paquet de publication

Le paquet Zenodo ou équivalent doit contenir :

- les FLAC et leurs hashes ;
- `MANIFEST.json` et `BUILD-MANIFEST.json` ;
- `provenance/` et `LICENSES.md` ;
- ce protocole et les éventuels pré-enregistrements ;
- les résultats bruts, paramètres et versions logicielles ;
- les scripts de construction et d’analyse ;
- un contact pour corrections ou demandes de retrait.

Ajouter le DOI et le SHA-256 de l’archive dans le README du projet après publication.
