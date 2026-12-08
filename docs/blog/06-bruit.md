# Remplir de bruit, mais pas n'importe comment

*Un billet de la série « MULE, ou comment marche un codec audio moderne ». Premier jet.*

## Trois sortes de trous

Une bande sous le seuil de quantification n'a droit à aucun bit. Le décodeur ne reçoit que son énergie. Le MP3 laisse ce trou : le son devient terne, et les bandes qui s'allument puis s'éteignent font des *birdies*. MULE v2 et v3 mettaient à la place un bruit à la bonne énergie, comme AAC (le PNS) et Opus.

Ce bruit ne bouchait qu'un trou sur trois :
- **la bande entière sans bits**, remplie depuis la v2 ;
- **les zéros d'une bande codée** : un pas grossier arrondit à zéro la majorité des coefficients ;
- **le mouvement dans la trame** : une bande juste en énergie moyenne, mais immobile pendant 46 ms.

De la v3 à la v5, presque tout ce qui a changé dans le décodeur traite ces trous.

![Figure 1 : les trois sortes de trous dans une trame](fig/b6-fig1-trous.svg)

## Le bruit dans les zéros (v4)

Sur les castagnettes de l'EBU, les bandes de 10 à 17 kHz sont codées dans 60 à 80 % des trames. Près de 60 % de leurs coefficients valent zéro. Le décodeur v3 les rend en silence : des blancs sur le spectrogramme, entre les coups.

La v4 les remplit. L'encodeur mesure l'énergie de ce qu'il a arrondi à zéro, par canal et par trame. Il l'écrit sur 3 bits. Le décodeur met du bruit à ce niveau dans chaque zéro des bandes codées, à partir de 2,8 kHz. Coût : 0,26 kb/s. Sur les castagnettes à 128 kb/s, les cellules du spectrogramme à plus de 10 dB sous l'original passent de 19 % à 10 %, de 12 à 20 kHz.

![Figure 2 : castagnettes (EBU SQAM), 10 à 20 kHz, MULE à 128 kb/s : sans le bruit des zéros, comme en v3, des blancs apparaissent entre les coups ; avec, ils disparaissent](fig/b6-fig2-castagnettes.svg)

Au niveau mesuré, tous les juges reculent : Zimtohrli +4 %. La mesure était juste ; le principe était faux. Les zéros ont effacé un morceau de signal structuré. Un bruit de même énergie ne le remplace pas : il s'y ajoute, décorrélé. Le juge voit alors deux erreurs, le signal manquant et le bruit en trop. À −3 dB, le gain devient positif. À −6 dB, il est meilleur : c'est le réglage retenu.

Le bruit noie aussi les raies. L'extrait d'ABBA de l'EBU porte une raie continue à 15,7 kHz. Elle tombe dans une bande sans bits, que la v3 remplit d'un pavé de bruit large de 4 kHz. La **garde tonale** de l'encodeur code au plus petit pas toute bande sans bits qui contient une raie isolée. Les cellules à plus de 10 dB au-dessus de l'original passent de 11,9 % à 6,3 %, le niveau d'Opus. Seuls, la garde et le bruit des zéros rapportent peu. Ensemble : ODG +0,018 à 128 kb/s, et Zombie Zombie −12 % sur Zimtohrli.

## La pente et la garde d'enveloppe (v4)

Le spectre de la musique descend vers l'aigu. Un bruit plat dans une bande sans bits fait donc une marche d'escalier. Vorbis transmet une courbe d'enveloppe à chaque trame, son *floor*. MULE en fait une version gratuite : le bruit suit la droite, en dB, qui relie les niveaux des deux bandes voisines. Le décodeur connaît déjà ces niveaux. La pente est bornée à ±6 dB aux bords de la bande, et l'énergie totale reste exacte. Gain : Zimtohrli −1,4 %. La borne ne change rien au son. Elle garde l'arithmétique entière du décodeur dans son domaine quand le flux est abîmé.

Garbage était alors le pire extrait de MULE pour Zimtohrli. Ses cymbales remplissent les bandes aiguës, et MULE les codait à la bonne énergie moyenne. Le bruit restait stationnaire dans la trame, la cymbale perdait son attaque. La **garde d'enveloppe** de l'encodeur surveille les bandes hautes sans bits. Si leur énergie culmine 5 dB au-dessus de sa moyenne sur les huit blocs courts, il les code. Sur 30 extraits : Zimtohrli −1,4 %, aucune régression, Garbage −10 à −14 %.

![Figure 3 : à gauche, une bande sans bits entre deux bandes codées : le bruit plat de la v3 fait une marche, le bruit en pente de la v4 suit les voisines à énergie égale ; à droite, un coup de cymbale dans une trame longue : le bloc de l'attaque dépasse de 5 dB la moyenne des huit blocs courts, la garde d'enveloppe code la bande](fig/b6-fig3-pente-enveloppe.svg)

## Fausse piste : retirer de l'énergie

Sur Belenos, MULE remplit les creux entre les harmoniques de la cornemuse 3 dB au-dessus de l'original. L'AAC d'Apple reste à 1 dB. J'ai essayé de vider ces creux :
- un poids asymétrique dans la quantification ;
- une zone morte qui force les petits coefficients à zéro.

Les quatre juges ont rejeté chaque variante, d'autant plus fort qu'elle retirait d'énergie. À l'oreille, aucune différence : les creux restent 45 dB sous les harmoniques voisines, donc masqués. Les coupures dans l'aigu, les zéros forcés et le seuil d'audition relevé ont subi le même sort. Les juges préfèrent une erreur modérée partout à un trou propre.

Lors d'un test de la v4, un échantillon a buté sur une raie à 15,6 kHz qui clignotait dans un enregistrement de Beethoven. Elle se trouve 12 à 15 dB sous le seuil d'audition du modèle psychoacoustique de MULE pour cette bande. Selon la trame, l'encodeur la code ou la laisse au bruit. Son niveau saute encore de plus de 6 dB à 17 % des pas, contre 0,2 % dans l'original. J'ai essayé l'hystérésis, le suivi des raies dans le temps et un seuil plus bas. Aucune de ces corrections n'a convaincu les juges. Puis j'ai calculé la fréquence exacte : 15 625 Hz, le balayage ligne d'un téléviseur cathodique. La raie d'ABBA est sans doute sa cousine NTSC (15 734 Hz). Ce sont donc des artefacts d'enregistrement qui plombent les scores sur ces deux échantillons.

![Figure 4 : Beethoven, concerto pour piano n° 4, de 13,4 à 17,2 kHz ; en haut, l'original porte une raie continue à 15 625 Hz, MULE à 128 kb/s la rend en pointillés ; en bas, le niveau de la raie pas à pas : stable dans l'original, il saute de plus de 6 dB à 17 % des pas chez MULE](fig/b6-fig4-television.svg)

## Le repliement dans les trames courtes (v5)

Au premier billet, j'écrivais : « Pas de pliage. » La v5 fait du repliement : il n'y a que les idiots qui ne changent pas d'avis.

Le repliement (*folding*, chez Opus) remplit une bande vide avec la structure fine décodée plus bas, remise à l'énergie de la bande. Sur une percussion, cette copie garde les reliefs temporels qu'un bruit stationnaire n'a pas. Décidé trame par trame, il aidait la guitare et les castagnettes (−5 %). Il ruinait le tonal : Liszt au piano +12,5 %, glockenspiel +10 %, orchestre +9,7 %. Entre les partiels d'un piano, les bandes aiguës paraissent plates, et le repliement y recopiait des raies. Aucun critère sur les raies sources ne séparait les deux familles.

Le gain venait presque uniquement des trames courtes, celles des attaques. Le détecteur d'attaques de l'encodeur les désigne déjà en choisissant entre blocs courts et longs. Le format v5 replie donc toutes les bandes sans bits des trames courtes dès 2,8 kHz. Un peu de bruit s'y mélange. Ce repliement n'ajoute ni critère ni bit. Le tonal ne replie plus que 0 à 2 % de ses trames, contre 93 % avant. Les percussifs replient 6 à 18 % des leurs.

Résultats :
- 30 extraits de test : Zimtohrli −1,1 % à 128 kb/s, −2,0 % à 160 kb/s ;
- 66 extraits de développement : −0,8 %, une seule régression (ABBA, +2,5 %) ;
- Garbage : −15 %.

La v5 code aussi le niveau du bruit des zéros avec un modèle adaptatif : 1,4 bit au lieu de 3.

## Gains, coûts, contre-épreuve

| Ingrédient | Version | Où | Débit | Gain (30 extraits, même débit) |
|---|---|---|---|---|
| Bruit dans les bandes sans bits | v2 | format | 0 | point de départ |
| Bruit dans les zéros + garde tonale | v4 | format + encodeur | +0,26 kb/s | ODG +0,018 à 128 kb/s |
| Bruit en pente | v4 | format | 0 | Zimtohrli −1,4 % |
| Garde d'enveloppe | v4 | encodeur | ±0,2 kb/s | Zimtohrli −1,4 % |
| Repliement dans les trames courtes | v5 | format | 0 | Zimtohrli −1,1 à −2,0 % |
| Niveau du bruit des zéros modélisé | v5 | format | −0,12 % | — |

Sur le Cortex-M3, le décodeur v4 exécute 3 à 7 % d'instructions de plus que la v3. Ce surcoût vient d'un tirage aléatoire par zéro et d'une puissance de 2 par raie de pente. Le repliement ajoute 0,1 à 1,3 %.

Fin novembre, le plus mauvais extrait de MULE était l'Ode pour la reine Marie de Purcell. Du bruit semble y « baver » dans un creux du spectre. J'ai coupé le bruit des zéros : la distance Zimtohrli de l'extrait a augmenté de 16 %. Le coupable était le modèle psychoacoustique de l'encodeur. Il jugeait masquée une bande que Zimtohrli juge audible.

## Impressionnant à l'œil, discret à l'oreille

Sur un spectrogramme, le remplissage de bruit est impressionnant. Pour peux qu'on ai choisie une échelle linéaire (Bark est plus representative), on a de gros blancs qui disparaissent. C'est très plaisant à l'œil, mais la distance Zimtohrli ne gagne que quelques pour cent en moyenne : −1,9 à −3,2 % pour la v4, −1,1 à −2,0 % pour le repliement en V5. Les gros gains se concentrent sur quelques extraits très mauvais, comme Garbage (−15 %) mais la médiane ne bouge pas. À l'écoute, je n'ai entendu ni la garde tonale ni la pente. La plupart de ces trous étaient déjà masqués pour l'oreille.

---

## Notes pour la relecture (à retirer avant publication)

- **Sources** : `docs/V4.md`, `docs/V5.md`, `eval/results/N-LOG.md` (v4 du 20 au 22/11 ; repliement, lignes « Garde-fou tonal » et « `fsnb` validé »), `eval/results/NOTCH-LOG.md` (Purcell, 28/11).
- **Chiffres** :
  - castagnettes : chiffres de la figure 2 (production v5 à 128 kb/s, avec et sans `nf_off_db` −99, sur tout l'extrait). Le journal donnait 12,6 → 7,8 % (v3 contre candidat v4, q −7) et 12,1 % pour Opus à 131,5 kb/s ;
  - Purcell sans le bruit des zéros : Zimtohrli 4,745 → 5,494 ;
  - gain de la v4 avec tous ses ingrédients de format : ODG +0,022 et Zimtohrli −3,2 % vers 121 kb/s contre la v3 (`V4.md`).
- **Figures** (`tools/figs6.py`) :
  - `b6-fig1-trous` : schéma des trois sortes de trous ;
  - `b6-fig2-castagnettes` : spectrogrammes de 10 à 20 kHz, sans et avec le bruit des zéros ;
  - en option : la raie d'ABBA, une attaque remplie de bruit puis repliée.
  - `b6-fig3-pente-enveloppe` : faite (schéma, `tools/figs6.py`).
  - `b6-fig4-television` : faite (`tools/figs6.py`, extrait `b_ludwig_van_beethoven59`, production `--bitrate 128` ; spectrogrammes et statistiques seulement, aucun son publié). Seuil : rapport médian des raies suivies de −12 à −15 dB (`N-LOG.md`, « Encodeur qui suit les raies », étape 0).
  - Figure existante réutilisable : `enc-fig3-v4.svg`.
- **Écoute** : `data/listen/foldshort/` contient Garbage et Eminem, donc rien de publiable. Un exemple en SQAM (castagnettes) reste à faire.
