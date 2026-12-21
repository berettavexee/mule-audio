# Résultats objectifs

## Campagne 0.1.1 réalisée le 20 décembre 2026

- 48/48 mesures `dev` de préflight et 96/96 mesures `test` verrouillé, toutes réussies ;
- commit MULE `6c1d70dd36dbf63f6942f5eefecb35e50ff3faca`, gel activé avant l’ouverture de `test` ;
- 16 configurations MULE/Opus par item, cibles 96/128/160 kb/s toutes encadrées ;
- `report.md` et `matched.csv` (54 lignes interpolées) régénérés après revalidation des hashes ;
- PEAQ, ViSQOL et Zimtohrli absents : seules les mesures SNR/NMR internes sont disponibles.

Le split `train` n’a pas été encodé. Les six items `test` et les métriques internes ne permettent
aucune conclusion perceptuelle générale ; aucun essai ABX n’a été réalisé. Les comparaisons et
intervalles du rapport sont exploratoires.

## Reproductibilité

Les mesures sont produites localement par `corpus-public/run_campaign.py`. Le préflight utilise
uniquement `dev` ; `train` n’est pas encodé et `test` ne peut être ouvert qu’après écriture de
`environment.json` avec `frozen_before_test=true`. Les hashes du code, des binaries MULE, du corpus,
de la configuration et des paramètres résolus sont alors vérifiés avant chaque reprise.

Depuis la racine du dépôt :

```sh
.venv/bin/python corpus-public/run_campaign.py preflight -j 4
.venv/bin/python corpus-public/run_campaign.py all -j 4
.venv/bin/python corpus-public/run_campaign.py report
```

`preflight` peut être exécuté seul pour valider la logistique sans ouvrir `test`. `all` reprend un
préflight existant, gèle la configuration, mesure les six extraits `test`, puis écrit `report.md`
et `matched.csv`. Les comparaisons interpolent chaque codec entre les deux réglages qui encadrent
le débit moyen cible de chaque split ; un poids commun est appliqué aux items, et les poids comme
les débits par item sont conservés. Il ne s’agit pas d’égaliser le débit de chaque item entre codecs.

Chaque CSV est accompagné de `<nom>.provenance.json` : hashes du runner, du corpus, du Makefile,
de la configuration, des paramètres, des binaires MULE, des exécutables et bibliothèques Opus et
du code des métriques. Une reprise avec une provenance différente est refusée. Les binaires sont
revérifiés après la campagne. Un rapport n’est produit que si toutes les lignes attendues sont
présentes et réussies ; les mesures partielles ne donnent lieu à aucune inférence.

## Opus local

La campagne attend `opusenc` et `opusdec` dans `third_party/opus-tools/root/`. Sur Debian/Ubuntu,
les paquets peuvent être extraits sans `sudo` ni installation système :

```sh
mkdir -p third_party/opus-tools/packages third_party/opus-tools/root
cd third_party/opus-tools/packages
apt-get download opus-tools libopusenc0 libopusfile0
for package in ./*.deb; do dpkg-deb -x "$package" ../root; done
```

## Fichiers et limites

- `preflight.csv` : mesures des trois extraits `dev` ;
- `raw.csv` : mesures des six extraits `test`, une ligne par item et configuration ;
- `environment.json`, `campaign-config.json`, `mule-params.json` : gel reproductible ;
- `report.md`, `matched.csv` : synthèse et valeurs interpolées par item.

Les colonnes `status` et `error` conservent les échecs ; les mesures indisponibles restent vides.
Lors d’une reprise, une ligne `error` est conservée comme `superseded` et la mesure est relancée.
Le débit déjà mesuré est conservé même si une métrique échoue ensuite. Ne jamais écraser les
résultats du split `test` après les avoir consultés. PEAQ, ViSQOL et
Zimtohrli ne sont pas installés dans l’environnement actuel : leurs champs sont donc vides et le
rapport ne présente que les métriques réellement mesurées. Ces mesures objectives ne remplacent pas
un essai ABX indépendant.
