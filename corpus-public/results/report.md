# Campagne objective du pilote public MULE 0.1.1

Mesures MULE/Opus à débit réel interpolé (96, 128 et 160 kb/s), sur les extraits dev de préflight et test verrouillé. Dans chaque split, le poids commun aux deux réglages encadrants est choisi pour que le débit moyen atteigne exactement la cible. Le split train n'a pas été encodé. Ce ne sont pas des résultats d'écoute ABX. Le NMR interne est une métrique de régression non validée ; PEAQ, ViSQOL et Zimtohrli n'étaient pas installés.

Les intervalles sont des bootstrap à 10 000 répliques sur les artistes (un extrait par artiste ici), avec graine 2026. Les comparaisons sont exploratoires : trois extraits dev et six extraits test ne permettent aucune conclusion perceptuelle générale.

## Split `dev`

48 lignes brutes, 3/3 extraits complets, 0 échecs.

### Moyennes à débit interpolé

| kb/s | Codec | Réglages (poids haut) | SNR (dB) | NMR (dB) | NMR max (dB) | ADF |
|---|---|---|---|---|---|---|
| 96 | mule | mule_-2.5 / mule_-4 (0.2026) | 20.791 | 1.442 | 10.241 | 0.99697 |
| 96 | opus | opusnd_80 / opusnd_88 (0.1535) | 18.202 | 2.342 | 10.677 | 0.98181 |
| 128 | mule | mule_-6 / mule_-7.5 (0.2693) | 24.024 | -1.977 | 6.832 | 0.94676 |
| 128 | opus | opusnd_96 / opusnd_128 (0.4365) | 20.145 | -0.60654 | 7.3851 | 0.92879 |
| 160 | mule | mule_-9 / mule_-11 (0.3391) | 26.741 | -5.1852 | 3.6162 | 0.68126 |
| 160 | opus | opusnd_128 / opusnd_160 (0.3335) | 21.76 | -2.8807 | 4.842 | 0.82483 |

### MULE moins Opus, orienté positivement quand MULE est meilleur

| kb/s | Métrique | n | Différence moyenne [IC 95 %] | p Holm | MULE meilleur |
|---|---|---|---|---|---|
| 96 | SNR (dB) | 3 | +2.5883 [+1.244, +4.0585] | 1 | 100.0 % |
| 96 | NMR (dB) | 3 | +0.90005 [-0.77978, +1.9324] | 1 | 66.7 % |
| 96 | NMR max (dB) | 3 | +0.43543 [-2.0245, +1.7288] | 1 | 66.7 % |
| 96 | ADF | 3 | -0.015161 [-0.040349, -0.0017203] | 1 | 0.0 % |
| 128 | SNR (dB) | 3 | +3.8784 [+2.8011, +5.2524] | 1 | 100.0 % |
| 128 | NMR (dB) | 3 | +1.3704 [-0.51205, +2.7762] | 1 | 66.7 % |
| 128 | NMR max (dB) | 3 | +0.55312 [-1.77, +2.2214] | 1 | 66.7 % |
| 128 | ADF | 3 | -0.017968 [-0.062273, +0.014904] | 1 | 33.3 % |
| 160 | SNR (dB) | 3 | +4.9819 [+4.4219, +6.0258] | 1 | 100.0 % |
| 160 | NMR (dB) | 3 | +2.3044 [+0.18769, +3.9335] | 1 | 100.0 % |
| 160 | NMR max (dB) | 3 | +1.2258 [-1.1699, +3.1191] | 1 | 66.7 % |
| 160 | ADF | 3 | +0.14357 [-0.081219, +0.36225] | 1 | 66.7 % |

## Split `test`

96 lignes brutes, 6/6 extraits complets, 0 échecs.

### Moyennes à débit interpolé

| kb/s | Codec | Réglages (poids haut) | SNR (dB) | NMR (dB) | NMR max (dB) | ADF |
|---|---|---|---|---|---|---|
| 96 | mule | mule_-2.5 / mule_-4 (0.2142) | 20.549 | 1.4989 | 10.4 | 0.99589 |
| 96 | opus | opusnd_80 / opusnd_88 (0.6301) | 18.296 | 2.6467 | 10.645 | 0.97145 |
| 128 | mule | mule_-6 / mule_-7.5 (0.3519) | 23.913 | -2.1391 | 6.8084 | 0.9139 |
| 128 | opus | opusnd_96 / opusnd_128 (0.5589) | 20.098 | -0.028489 | 7.7443 | 0.90981 |
| 160 | mule | mule_-9 / mule_-11 (0.4573) | 26.811 | -5.5129 | 3.4374 | 0.67905 |
| 160 | opus | opusnd_128 / opusnd_160 (0.4675) | 21.63 | -2.1786 | 5.4256 | 0.81224 |

### MULE moins Opus, orienté positivement quand MULE est meilleur

| kb/s | Métrique | n | Différence moyenne [IC 95 %] | p Holm | MULE meilleur |
|---|---|---|---|---|---|
| 96 | SNR (dB) | 6 | +2.2525 [+1.8763, +2.574] | 0.375 | 100.0 % |
| 96 | NMR (dB) | 6 | +1.1478 [+0.21306, +1.8947] | 0.562 | 83.3 % |
| 96 | NMR max (dB) | 6 | +0.24535 [-0.92542, +1.3743] | 1 | 66.7 % |
| 96 | ADF | 6 | -0.024435 [-0.052584, -0.0037724] | 0.438 | 16.7 % |
| 128 | SNR (dB) | 6 | +3.8151 [+3.018, +4.5388] | 0.375 | 100.0 % |
| 128 | NMR (dB) | 6 | +2.1106 [+1.1141, +2.9993] | 0.375 | 100.0 % |
| 128 | NMR max (dB) | 6 | +0.93584 [-0.44779, +2.1254] | 1 | 66.7 % |
| 128 | ADF | 6 | -0.0040907 [-0.076148, +0.067967] | 1 | 33.3 % |
| 160 | SNR (dB) | 6 | +5.1815 [+3.4671, +6.7251] | 0.375 | 100.0 % |
| 160 | NMR (dB) | 6 | +3.3344 [+2.3156, +4.2224] | 0.375 | 100.0 % |
| 160 | NMR max (dB) | 6 | +1.9882 [+0.52819, +3.1774] | 0.562 | 83.3 % |
| 160 | ADF | 6 | +0.13318 [-0.0076446, +0.28135] | 1 | 66.7 % |

