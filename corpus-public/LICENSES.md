# Licences et attributions

Le corpus est à **licences mixtes** : chaque enregistrement reste sous la licence indiquée dans
`MANIFEST.json`. Le code du projet sous licence MIT ne relicencie pas les enregistrements. Les
extraits et transcodages conservent la licence de leur source, avec attribution et indication des
modifications. Aucun item NC ou ND n’est inclus.

## Version 0.1.1 — sources sans perte uniquement

Les 12 sources sont des FLAC, WAV ou ALAC. Les anciens Ogg et MP3 ont été remplacés avant toute
comparaison de codecs. `source_policy` dans le manifeste et `prepare.py` refusent toute future
source lossy ou tout codec hors de la liste autorisée.

## Vérification

- Métadonnées de licence relevées le **20 décembre 2026** et conservées dans `provenance/`.
- Pour chaque original : taille et SHA-256 calculés localement ; SHA-1 recoupé avec la métadonnée
  de la source. `prepare.py` refuse toute divergence.
- Les enregistrements historiques dont le statut « domaine public » dépendait du territoire ont été
  exclus du pilote. Cette vérification documentaire ne remplace pas une revue juridique pour les
  territoires de diffusion visés.

## Items

| ID | Œuvre et interprète | Licence | Attribution | Source |
|---|---|---|---|---|
| `pilot-001` | Canon in F minor — Aya Higuchi | [CC0-1.0](https://creativecommons.org/publicdomain/zero/1.0/) | Aya Higuchi / Musopen, The Complete Chopin Collection, CC0 1.0 | [Internet Archive / Musopen](https://archive.org/details/musopen-chopin) |
| `pilot-002` | L'Art de toucher le clavecin — David Joseph Stith | [CC0-1.0](https://creativecommons.org/publicdomain/zero/1.0/) | David Joseph Stith, L'Art de toucher le clavecin, CC0 1.0; harpsichord built by Gerald Self (2020) | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Fran%C3%A7ois_Couperin_%22L%27Art_de_toucher_le_Clavecin%22.wav) |
| `pilot-003` | Кармен (Carmen) — Kirill Fandeev | [CC-BY-SA-4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Music: Yana Shevchenko; arrangement: Kirill Fandeev, CC BY-SA 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:%22%D0%9A%D0%B0%D1%80%D0%BC%D0%B5%D0%BD%22._%D0%9C%D1%83%D0%B7%D1%8B%D0%BA%D0%B0_%D0%AF%D0%BD%D1%8B_%D0%A8%D0%B5%D0%B2%D1%87%D0%B5%D0%BD%D0%BA%D0%BE._%D0%90%D1%80%D0%B0%D0%BD%D0%B6%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B0_%D0%9A%D0%B8%D1%80%D0%B8%D0%BB%D0%BB%D0%B0_%D0%A4%D0%B0%D0%BD%D0%B4%D0%B5%D0%B5%D0%B2%D0%B0.flac) |
| `pilot-004` | King of Jungle — Human Style | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) | Human Style, King of Jungle, CC BY 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:King_of_Jungle.wav) |
| `pilot-005` | 003 angry mind — Bluepiano / Mike Huber | [CC-BY-SA-4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Bluepiano / Mike Huber, 003 angry mind, CC BY-SA 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:003_angry_mind_Bluepiano.flac) |
| `pilot-006` | zweiton — C418 | [CC-BY-3.0](https://creativecommons.org/licenses/by/3.0/) | C418, zweiton, from zweitonegoismus, CC BY 3.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:C418_-_zweitonegoismus_-_01_zweiton.flac) |
| `pilot-007` | FZ Side E - Trail — Rich "Disasterpeace" Vreeland | [CC-BY-SA-3.0](https://creativecommons.org/licenses/by-sa/3.0/) | Rich "Disasterpeace" Vreeland, FZ Side E - Trail, CC BY-SA 3.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:%22FZ_Side_E_-_Trail%22_by_Disasterpeace.wav) |
| `pilot-008` | Flight Hymn — Ross Bugden | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) | Ross Bugden, Flight Hymn, CC BY 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Flight_Hymn_by_Ross_Bugden.wav) |
| `pilot-009` | Barely Alive — everytrackanessay (Simplicissimus & Fern) | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) | everytrackanessay (Simplicissimus & Fern), Barely Alive, CC BY 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Everytrackanessay_-_Barely_Alive.wav) |
| `pilot-010` | Nhạc Thư Giản — Hoàng Đam Entertainment | [CC-BY-SA-4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Hoàng Đam Entertainment, Nhạc Thư Giản, CC BY-SA 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Nh%E1%BA%A1c_Th%C6%B0_Gi%E1%BA%A3n.wav) |
| `pilot-011` | TIEMPO — Miguel Angel Flores Herrada | [CC-BY-SA-4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Miguel Angel Flores Herrada, TIEMPO, CC BY-SA 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Miguel_Angel_Flores_Herrada_-_TIEMPO.wav) |
| `pilot-012` | Shadow (ft. Young Ghost & Young Hope) — Alfred.nono | [CC-BY-SA-4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Alfred.nono, Shadow (ft. Young Ghost & Young Hope), CC BY-SA 4.0 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Shadow_(FT._Young_Ghost_%26_Young_Hope).wav) |

## Modifications et notes particulières

Transformations communes : extrait central de 30 secondes, conversion en FLAC stéréo 44,1 kHz /
16 bits, rééchantillonnage soxr VHQ lorsque nécessaire, sans normalisation. Les positions exactes
sont dans `BUILD-MANIFEST.json`. Les futurs encodages MULE ou Opus sont également des modifications
à documenter.

- `pilot-001` : le nom d’Aya Higuchi provient du tag `artist` du fichier ALAC ; Aaron Dunn est
  l’auteur du téléversement de la collection sur Internet Archive.
- `pilot-002` : WAV sans perte de la performance complète de David Joseph Stith. La page source
  indique un traitement sox préalable (`treble -4`, `bass +11`) et une prise TASCAM DR-100MKIII.
- `pilot-008` : source WAV PCM 24 bits.
- `pilot-010` : WAV sans perte, œuvre propre de Hoangdamentertainment / Hoàng Đam Entertainment.
- `pilot-011` : source WAV en virgule flottante.

## Textes de licence

- CC0 1.0 : <https://creativecommons.org/publicdomain/zero/1.0/>
- CC BY 3.0 : <https://creativecommons.org/licenses/by/3.0/>
- CC BY 4.0 : <https://creativecommons.org/licenses/by/4.0/>
- CC BY-SA 3.0 : <https://creativecommons.org/licenses/by-sa/3.0/>
- CC BY-SA 4.0 : <https://creativecommons.org/licenses/by-sa/4.0/>

Pour CC BY et CC BY-SA, conserver le nom de l’auteur, le titre, la source et la licence, et signaler
les changements. Pour CC BY-SA, diffuser les adaptations sous la même licence. Pour CC0, les
attributions sont conservées par courtoisie et pour assurer la traçabilité.
