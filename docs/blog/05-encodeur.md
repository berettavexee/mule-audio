# Derrière chaque format se cache un encodeur

*Un billet de la série « MULE, ou comment marche un codec audio moderne ». Premier jet.*

## Un format, deux encodeurs

FDK-AAC et l'encodeur d'Apple écrivent le même format AAC, lu par le même décodeur. À 128 kb/s, sur les mêmes 30 morceaux, Apple a 0,23 point d'ODG d'avance. Une norme comme celle de MPEG ne fixe que le décodeur : ce qu'il fait de chaque bit reçu. Le choix des bits reste libre.

![Figure 1 : FDK-AAC et l'AAC d'Apple sur les mêmes 30 morceaux à 128 kb/s : même format, même décodeur, Apple loin devant sur les deux juges](fig/b5e-fig1-aac.svg)

Dans MULE, le format impose la MDCT, l'écriture des nombres et le conteneur. L'encodeur décide de tout le reste :
- le passage en blocs courts et leur regroupement ;
- le masque, donc le bruit toléré dans chaque bande ;
- l'allocation des bits par bande ;
- le chemin dans le treillis de quantification ;
- la stéréo, gauche-droite ou milieu-côté, bande par bande ;
- le débit.

![Figure 2 : le trajet d'une trame dans l'encodeur ; en orange, les décisions libres de l'encodeur ; en bleu, ce que le format impose](fig/b5e-fig2-decisions.svg)

Le format v5 est figé depuis le 22 novembre. Quatre jours de travail sur l'encodeur seul ont ensuite baissé la distance Zimtohrli de 11 à 14 %, sur 299 morceaux.

## Réparer d'abord : trois défauts trouvés extrait par extrait

Une moyenne sur 30 extraits bouge d'un centième quand un seul extrait gagne 0,3. Les défauts se cachent dans les pires extraits, puis dans leurs pires passages. Trois défauts de l'encodeur sont sortis ainsi, avant le gel. Les chiffres viennent du jeu de 30 extraits de test.

**Le regroupement des blocs courts.** À une attaque, l'encodeur passe en huit blocs courts. Il regroupe ensuite les blocs semblables pour ne payer qu'une fois les informations de bord. Il comparait l'énergie totale de chaque bloc, à 6 dB près. Sur Lebanon Hanover, les graves dominent cette énergie de 46 dB. Un coup de charleston ne la déplace pas, et les blocs calmes rejoignaient celui de l'attaque. Le bruit de l'attaque s'étalait alors sur toute la trame. L'encodeur compare maintenant quatre régions de fréquence séparément. Lebanon Hanover passe de −0,55 à −0,23 d'ODG ; les autres extraits ne bougent pas.

**Le détecteur d'attaques.** Il compare chaque tranche de 2,9 ms à une mémoire de l'énergie récente. Cette mémoire perdait 3 dB par tranche. Une voix à 120 Hz produit une impulsion de la glotte toutes les 8 ms. Entre deux impulsions, la mémoire baissait assez pour que la suivante ressemble à une attaque. Une voix d'homme passait 23 % de ses trames en blocs courts, plus chers et moins bons sur un son tenu. La mémoire perd désormais 1 dB par tranche : Zimtohrli −3,2 % sur la voix, −7 % sur Kompromat.

![Figure 3 : une voix féminine (EBU SQAM) ; en haut, les trames passées en blocs courts par l'ancien détecteur ; en dessous, par le détecteur corrigé](fig/b5-fig2-detecteur.png)

**Le détecteur des aigus.** Le détecteur travaille au-dessus de 3 kHz. Il ne voit pas une cymbale frappée sous une guitare ou une voix forte. Un second passage, au-dessus de 8 kHz, attrape ces attaques. Zimtohrli −3,1 % à 128 kb/s, et les quatre juges vont dans le même sens.

## Viser un débit

L'encodeur ne connaissait qu'une cible de qualité, `-q`, en décibels sous le masque. Chaque morceau prenait le débit qu'il lui fallait : 70 kb/s pour un piano seul, 150 pour du metal. Deux encodeurs ne se comparent qu'à débit égal. `--bitrate` fonctionne comme chez `opusenc`, en deux étages :
- **une courbe**, mesurée sur 300 morceaux, donne la qualité qui produit en moyenne le débit demandé ;
- **un niveleur** corrige chaque morceau en cours de route, aux deux tiers de l'écart, dans une limite de 15 dB.

![Figure 4 : le débit de chaque morceau, en qualité constante et avec le niveleur ; la bande grise va de 115 à 141 kb/s](fig/b5e-fig3-debits.svg)

En qualité constante, 61 % des morceaux tombent à ±10 % de la moyenne. Avec le niveleur, 94 %. À débit moyen égal, la qualité ne change pas : Zimtohrli 2,76 avant et après, à 128 kb/s. Le niveleur ne gagne rien, mais toutes les mesures suivantes en dépendent.

## Emprunter à Opus

Opus contient un tableau, `band_allocation` : les bits que reçoit d'office chaque bande, à chaque niveau de débit. Il résume dix ans d'écoutes. Utilisé seul à la place des masques de MULE, il augmente la distance Zimtohrli de 60 %. Il correspond aux bandes et aux trames d'Opus, pas à celles de MULE.

Mélangé en décibels, à un quart de poids contre trois quarts pour les masques de MULE, il gagne partout. Sur 299 morceaux, Zimtohrli baisse de 4,3 à 6,2 % selon le débit. PEAQ basique gagne un centième. Tous les juges vont dans le même sens, à tous les débits.

![Figure 5 : où --bitrate 128 dépense ses bits sur ABBA (EBU SQAM), bande par bande : les masques de MULE seuls, la table d'Opus seule, le mélange, et le mélange avec la réallocation](fig/b5e-fig4-opus.svg)

Le meilleur réglage du modèle psychoacoustique consistait à l'écouter un peu moins.

## Demander au juge où mettre les bits

Le mélange marchait sans dire pourquoi. La méthode des pentes pose la question directement à Zimtohrli :
1. découper le spectre en sept régions ;
2. décaler les masques d'une région de ±3 dB ;
3. mesurer ce que le décalage coûte en débit et rapporte en distance.

Le rapport des deux est une pente : ce qu'un kb/s achète dans la région. À la répartition optimale, toutes les pentes sont égales, comme les multiplicateurs de Lagrange d'un problème d'allocation. Elles ne l'étaient pas :
- **sous 250 Hz**, un kb/s rapporte 3 à 4,7 fois la moyenne ;
- **de 250 Hz à 1 kHz**, il rapporte environ deux fois moins ;
- **de 1 à 13 kHz**, les bandes manquent un peu de bits ;
- **au-dessus de 13 kHz**, elles en ont trop, surtout à bas débit.

![Figure 6 : ce qu'un kb/s rapporte en distance Zimtohrli, région par région, à 96, 128 et 160 kb/s ; en tirets, la pente moyenne ; au-dessus du tiret, la région manque de bits](fig/b5e-fig5-pentes.svg)

La réallocation déplace les bits du bas-médium et de l'aigu vers les graves et le milieu. À 128 kb/s, les pentes prédisaient −7,9 % de distance. Sur des extraits jamais mesurés, le gain réel est de −7,7 %.

Sous 13 kHz, la réallocation donne −5 % à tous les débits, avec PEAQ stable. L'aigu divise les juges. Zimtohrli et le NMR approuvent la baisse de ses bits ; les deux PEAQ la sanctionnent. La règle du projet dit alors d'écouter. Six extraits difficiles à 96 kb/s, avec et sans la baisse de l'aigu, ont donné 46 bonnes réponses sur 96 en ABX. Le hasard en donne 48.

L'aigu n'est donc allégé qu'à bas débit, de moins en moins jusqu'à 128 kb/s. Cette loi retrouve ce que font les autres encodeurs : Apple coupe l'aigu d'autant plus bas que le débit baisse. La table d'Opus n'alloue rien aux bandes hautes à bas débit.

![Figure 7 : le décalage des masques de chaque région en fonction du débit visé ; négatif, la région reçoit plus de bits ; l'aigu est allégé jusqu'à 96 kb/s, puis rendu progressivement](fig/b5e-fig7-loi.svg)

## L'optimiseur aveugle contre la mesure qui explique

CMA-ES ajuste les réglages d'un encodeur en boîte noire, contre un juge. Avant le gel, il a déplacé des bits des bandes tonales des aigus vers les graves et les médiums. Zimtohrli a baissé de 12 à 13 %. PEAQ basique perdait deux centièmes, et l'ABX n'a rien entendu (44 bonnes réponses sur 96). Je l'ai retenu.

Après le gel, le même outil a cherché un réglage par débit. Il trouvait 1,2 à 2,4 % de gain sur ses extraits d'entraînement. Sur 300 morceaux, il ne restait rien de significatif, et PEAQ basique perdait 0,04. Aucun de ses neuf réglages ne savait déplacer des bits entre régions. Les pentes ont trouvé ce mouvement et prédit son gain sur d'autres morceaux.

La dernière étape reprend deux idées d'exhale, l'encodeur xHE-AAC libre de C. Helmrich :
- **un veto de hauteur** : une attaque dont le signal se répète une période plus tôt est une note tenue, pas une attaque ;
- **le gain de prédiction du TNS** comme indice temporel supplémentaire.

Sur 299 morceaux : Zimtohrli −0,7 % à chaque débit, les autres juges stables ou meilleurs. Les plus grands gains vont aux voix et au rap : Eminem −9 à −11 %, Les Rita Mitsouko −10 %.

| Étape (299 morceaux, débit moyen égal) | Zimtohrli à 96 kb/s | à 128 kb/s | à 160 kb/s |
|---|---|---|---|
| `-q`, au gel du format (22/11) | 6,16 | 2,76 | 1,40 |
| niveleur de débit (23/11) | 6,15 | 2,76 | 1,38 |
| mélange avec Opus (24/11) | 5,86 | 2,59 | 1,32 |
| réallocation par les pentes (25/11) | 5,31 | 2,47 | 1,25 |
| veto de hauteur et TNS (26/11) | **5,27** | **2,45** | **1,24** |
| *Opus 1.6.1, pour référence* | *5,82* | *3,22* | *2,14* |

![Figure 8 : la distance Zimtohrli de MULE à chaque étape de l'encodeur depuis le gel du format, à trois débits, 299 morceaux ; en tirets, Opus](fig/b5e-fig8-etapes.svg)

## Le plus gros gain, le plus long à obtenir

L'encodeur a rapporté plus que le format. Les étapes qui ont suivi le gel baissent la distance Zimtohrli de 11 à 14 %. Avant le gel, CMA-ES en avait déjà retiré 12 à 13 %. Chaque changement de format sur le bruit n'apportait que 1 à 3 %. Ces gains ont aussi demandé le plus de travail. Neuf campagnes sur 299 morceaux, jusqu'à 2 400 encodages chacune, ont jugé les réglages avec quatre juges. S'y ajoutent l'analyse des pires extraits et plusieurs écoutes ABX. Les cinq jours qui ont suivi le gel ont consommé plus de 10 000 encodages.

---

## Notes pour la relecture (à retirer avant publication)

- **Sources des chiffres** :
  - Apple contre FDK : `docs/RESULTS-HISTORY.md` (tableau des formats, 30 morceaux).
  - Regroupement : `eval/results/N-LOG.md`, 20/11/2026 (Lebanon Hanover −0,545 → −0,232, +0,31 pour +0,7 % de débit).
  - Détecteur, mémoire de 3 à 1 dB : `docs/V5.md` (voix −3,2 %, Kompromat −7 %, 23 % de trames courtes sur une voix d'homme).
  - Détecteur des aigus : `docs/V4.md` (−3,1 % à 128 kb/s, −3,3 % à 160).
  - Niveleur : `data/campaign/results.csv`, `-q −6` contre `mule-br_128`.
  - Mélange avec Opus : `report_mule-mule_br-mule_brC75-opus-aac.md` (Zimtohrli −4,7 / −6,2 / −4,3 %, PEAQ basique +0,012 / +0,015 / +0,008).
  - Table d'Opus seule « +60 % » : sonde `brA` sur `dev` (4,8 contre 3,0), à 121 contre 126 kb/s, donc pas exactement à débit égal.
  - Pentes : `eval/results/slopes_summary.json`, `B9-REPORT.md` §4. Graves 3,0 / 3,5 / 4,7 fois la pente uniforme, bas-médium 0,47 / 0,38 / 0,63 ; −7,9 % prédit, −7,7 % mesuré sur la moitié impaire de `dev`.
  - « −5 % sous 13 kHz » : `brS`, `B9-REPORT.md` §6 (−5,3 / −4,7 / −5,7 %).
  - ABX de l'aigu : kit `data/listen/hf96`, non publié.
  - CMA-ES avant le gel : `docs/V4.md`, campagne M6 (ABX 44/96, `data/listen/m6z1/`).
  - CMA-ES après le gel : `B9-REPORT.md` §1 et §3 (2,4 / 1,2 / 2,3 % sur la recherche ; à 128 kb/s sur 300 morceaux, Zimtohrli −0,004 non significatif, PEAQ basique −0,043).
  - Exhale : `B9-REPORT.md` §11 et §16.
- **Conclusion** : neuf rapports `data/campaign/report_*.md` ; 2 400 encodages pour `prPN` (`B9-REPORT.md` §16) ; « plus de 10 000 encodages » repris de l'ancien jet, à recompter.
- **À sourcer avant publication** : la coupure de l'aigu d'Apple selon le débit, et la table `band_allocation` d'Opus à zéro dans les bandes hautes à bas débit.
- **Figures** : `b5e-fig8-etapes` régénérée le 07/12 avec l'étape exhale (`tools/figs5_encodeur.py`). La figure « l'aigu divise les juges » (`b5e-fig6-aigu`) existe mais n'est plus dans le texte. L'ancien premier jet (3 200 mots) reste dans l'historique git.
