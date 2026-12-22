# Sonde `erd` : la représentation des énergies choisie par débit-distorsion (branche `probe-energy-rd`)

Encodeur seul, format v5 inchangé. Sonde du 22/12/2026, mesurée sur le corpus public (12 extraits,
`corpus-public/build/audio`) faute de corpus `dev` sur la machine de travail : **à valider sur `dev`**
(`eval/erd_probe.py`).

## L'idée

Le décodeur reconstruit une bande codée à partir de **q − a** seulement (`scale_of` : `E = q − a + 5`),
et le terme inter-trame `e = qlong − q + a − along` aussi. Les couples (q, a), (q+1, a+1) et (q−1, a−1)
décodent donc la même bande. La production envoie toujours q = l'énergie mesurée arrondie ; `erd`
choisit, après les allocations, un décalage δ ∈ {−1, 0, +1} par bande codée par un Viterbi sur les
bandes du groupe : bruit / masque + `rd_lambda` × bits (énergie avec la vraie prédiction et son
contexte, allocation au moins cher de ses deux modes, coefficients dont la classe de contexte a/3
change avec a). Interdit à côté d'une bande de bruit en pente des trames longues (`noise_band_sloped`
lit le q de ses voisines).

Deux fuites à colmater pour que δ ne change que la représentation :

1. l'hystérésis des allocations (`alloc_hyst`) compare désormais les allocations nominales (avant
   décalage) de la trame précédente (`state_t.anom`) : sinon elle maintenait un pas décalé de δ ;
2. le coût du symbole d'allocation dans `alloc_rd`. Les variantes de la sonde diffèrent ici :

| `erd` | Coût du symbole d'allocation dans `alloc_rd` |
|---|---|
| 0 | production (exacte au bit près, 212 tests) |
| 1 | le moins cher des trois représentations, contre l'allocation codée précédente |
| 2 | comme 1, δ limité à la même classe a/3 (diagnostic, moins bon) |
| 3 | contre l'allocation codée précédente (le candidat tel quel) |
| 4 | contre l'allocation nominale précédente |

Les décisions d'`alloc_rd` sont souvent presque à égalité : un autre état des modèles suffit à en faire
basculer, et la sortie ne peut pas rester identique à la production. Il faut juger au débit et à la
qualité.

## Débit, flux par flux (q −7,5, 12 extraits, `erd` 1)

Énergies −6,3 %, échappements −12 %, allocations ≈ 0, coefficients +0,3 %, bits bruts ≈ 0 : le gain
vient des énergies (5 % du débit). Total −0,2 à −0,8 % selon la variante.

## Un biais d'`erd` 1 : les graves plus grossiers

Écart moyen des pas (q − a, en crans de 1,5 dB) contre la production, 3 extraits :

| Variante | bandes 0–7, 96 kb/s / q −7,5 | bandes 8–13 | débit 96 / −7,5 |
|---|---|---|---|
| `erd` 1 | +0,10 / +0,18 (un tiers des bandes plus grossières) | −0,15 / −0,10 | −0,43 % / −1,08 % |
| `erd` 3 | +0,02 / +0,07 | −0,16 / −0,13 | −0,20 % / −0,52 % |
| `erd` 4 | −0,01 / +0,03 | −0,13 / −0,10 | −0,20 % / −0,40 % |

Le minimum sur δ d'`erd` 1 compte le symbole d'allocation sans le coût d'énergie qui l'accompagne :
trop optimiste dans les graves, où les allocations sont hautes. Une partie de son gain est un
transfert de bits des graves vers les médiums (un réglage déguisé). L'affinement des médiums
(≈ −0,1 cran dans toutes les variantes) n'est pas expliqué.

## Juges (12 extraits, + = mieux sauf Zimtohrli)

À q −7,5 (comparé à débit égal, `erd` 0 interpolé entre q −7, −7,5 et −8) :

| Variante | débit | ODG | ODG avancé | Zimtohrli (hors pilot-006) |
|---|---|---|---|---|
| `erd` 1 | −0,80 % | +0,008 (10/12) | +0,012 (12/12) | meilleur 11/11 |
| `erd` 3 | −0,27 % | +0,003 (8/12) | +0,007 (11/12) | −0,05, 9/11 |
| `erd` 4 | −0,22 % | +0,007 (10/12) | +0,006 (10/12) | −0,05, 10/11 |

À 96 kb/s, **ancien** `--bitrate` (`refcodecs` `mule-br_96` : sans mélange Opus ni réallocation ;
à refaire avec la production, `params.for_bitrate`) :

| Variante | débit | ODG | ODG avancé | Zimtohrli |
|---|---|---|---|---|
| `erd` 1 | −0,30 % | +0,003 (8/12) | +0,012 (11/12) | 10/12 meilleurs ; pilot-006 3,84 → 7,25 |
| `erd` 3 | −0,14 % | +0,002 (8/12) | +0,012 (10/12) | −0,11, 12/12 |
| `erd` 4 | −0,12 % | −0,004 (7/12) | +0,011 (11/12) | −0,02, 9/12 |

Vérification d'`eval/erd_probe.py` avec la **production** `--bitrate 96`, 4 extraits seulement
(pilot-001, 004, 006, 009) : `erd` 1 ODG +0,011 (4/4), ODG avancé +0,029 (4/4), NMR −0,20 dB,
Zimtohrli médian des fenêtres −0,28 (4/4) ; `erd` 3 ODG +0,020 (4/4), ODG avancé +0,028 (4/4),
NMR −0,14 dB, Zimtohrli médian −0,10 (3/4 ; pilot-006 moins bon, 1,57 contre ≈ 1,1). Quatre
extraits : une indication, pas un résultat.

## Zimtohrli instable sur pilot-006

Sans la sonde, la production à q −7,40 / −7,45 / −7,50 / −7,55 / −7,60 (76,6 à 78,2 kb/s) donne une
distance Zimtohrli de 2,21 / 2,25 / 1,37 / 4,50 / 6,94 sur pilot-006 (C418, « zweiton », canal droit),
pilot-001 1,22 / 1,22 / 1,22 / 1,20 / 1,18. Seconde par seconde, les valeurs restent stables : la
distance sur l'extrait entier est fragile sur cet extrait, et quelques fenêtres de 3 s sautent aussi.
`eval/erd_probe.py` donne donc aussi la **médiane** des fenêtres de 3 s (`zimt_win`), qui suit le débit.
À garder en tête pour tout réglage sur Zimtohrli avec le corpus public (pilot-006 est dans `train`).

## Coût

Encodage +29 % (3,55 → 4,58 s pour 30 s, `erd` 1) : trois `band_code` de plus par bande codée.

## Bilan provisoire et suite

- `erd` 3 est la variante la plus régulière ; `erd` 1 gagne plus mais en partie par le transfert des
  graves ; `erd` 4, la plus neutre en principe, est la moins bonne. Aucune n'atteint le seuil
  (+0,01 ODG) de façon sûre sur 12 extraits.
- À faire, sur la machine du corpus : `python eval/erd_probe.py --set dev --rates 96,128,160 --erd 3,1`
  (`data/erd/dev.json`, reprise possible), puis `--report`.
- Piste ouverte : la myopie temporelle. Un δ choisi à la trame t devient la prédiction de l'énergie
  de t+1 (poids α) ; si t+1 revient à la représentation nominale, elle paie un résidu ±δ que le Viterbi
  ne voit pas. Une pénalité estimée pourrait rendre une partie du gain des énergies.
