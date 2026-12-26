# Rework des équipements — monde 2

Les 50 objets gardent leurs identifiants, leurs raretés et leurs emplacements.
Aucune migration d'inventaire ou nouvelle table. Deux objets par animal,
un seul mythique effectif par équipe, dix tours au maximum par combat.

Contre plusieurs ennemis, le poison, l'Ambre et la Mâchoire restent sur l'ennemi
touché ; un coup préparé non consommé sert sur l'ennemi suivant.

Les six orientations (Prédation, Venin, Bastion, Symbiose, Frénésie, Sacrifice)
sont des indications de construction, pas des classes ni des bonus de set.
Les combinaisons peuvent traverser les orientations.

## Déclenchements

- Dent de requin : un critique normal réussi du porteur prépare le prochain
  coup normal réussi d'un autre allié, +30 % de dégâts. Une seule préparation
  par équipe et par tour, une seule en attente. L'Obsidienne garde son bonus
  de critique ; la Dent garde +10 points de critique (15 avant), la Fulgurite perd les siens.
- Fulgurite : premier critique normal de l'équipe par tour, jusqu'à deux
  attaques gratuites d'autres alliés non invoqués. Les attaques gratuites ne
  relancent ni la Fulgurite ni la Dent ni les compteurs d'attaques normales.
- Dard : poison (jusqu'à cinq charges par porteur), persistant comme avant.
  L'Ambre bénéficie d'un ennemi déjà empoisonné (+3 % au lieu de +2 % par coup,
  plafond 20 %) ; Pierre à aiguiser ignore 20 % de défense, ou 35 % sous venin.
  Mâchoire : 6 % par coup, plafond 40 %. Souffle glaciaire : -15 % d'attaque
  aux ennemis et +25 % de dégâts du poison.
- Éclat de carapace : +15 % de défense, +25 % tant qu'un bouclier subsiste.
  Cuir épineux : renvoie 6 % des PV effectivement perdus et 15 % des dégâts
  absorbés par son bouclier. Corne : +30 % défense, +20 % PV et provocation.
- Résine : 8 % des PV max de l'allié le plus blessé par coup réussi.
  Peinture rupestre : si un porteur est debout, toute l'équipe a +5 %
  d'Attaque et chaque soin effectif prépare le prochain coup normal réussi de
  l'allié soigné, +20 % de dégâts, une fois
  par allié et par tour. Pas de bonus sur un soin à PV pleins.
- Duvet : +5 points d'esquive, +0,25 de jauge par tour après une esquive.
  Ammonite : chaque troisième attaque normale provoque une attaque à 70 %
  de puissance (gratuite, non récursive). Reflet de glace : une riposte par tour.
  Empreinte : +20 % d'attaque à l'arrière et +15 % de dégâts sur le prochain
  coup normal réussi si un autre allié effectue deux attaques normales dans
  un tour ; une préparation par porteur et par tour.
- Orbe : +50 % de dégâts, 5 % des PV max sacrifiés par coup réussi,
  minimum 1 PV. La Racine peut se déclencher après un sacrifice.
  Cœur de lave : +10 % d'attaque par tour et +15 % sous la moitié des PV.
  Œuf : renaissance à 50 % et +50 % au prochain coup normal réussi.
  Cri : +20 % d'attaque par KO définitif, plafond +60 % ; aucun bonus sur
  une renaissance. Sang-froid : un coup fatal évité par allié sur les
  cinq premiers tours.
- Pangée : niveau naturel du trait +1, niveau 1 pour un trait isolé,
  plafond 3 avant le multiplicateur du Crâne.
  Chaîne alimentaire : +15 % des dégâts des autres alliés (pas de ses propres
  coups ni de sa part du poison), plafond +150 % de l'attaque de base.
  Météorite : 10 % des PV perdus et dégâts absorbés, plus 5 % des PV sacrifiés.
  Dernier des géants : ×3 d'attaque comme point de départ prudent, retour
  aux PV max et immunité pendant trois tours après le KO définitif du dernier
  autre allié. Ne s'active pas en entrant seul.
- Les autres effets sont conservés. Une préparation non consommée peut
  passer au tour suivant mais ne se cumule pas. Les attaques gratuites
  peuvent encore appliquer poison, soin ou coût de PV ; elles ne génèrent
  pas de nouvelles attaques gratuites. Les invocations ne lancent pas de relais.

## Interface

`!camp` affiche les affinités possibles des objets effectivement utilisables
par l'équipe (en tenant compte du mythique actif). Les fiches proposent
jusqu'à trois combinaisons pertinentes, davantage sur demande. Une affinité
n'est pas un déclenchement garanti : position, statistiques et hasard comptent.

`!fight t` affiche les déclenchements et les dégâts bonus calculés.
Le bouton **Équipements** du résultat donne les effets mesurés (dégâts
directs/bonus, soins, boucliers, sacrifices, résurrections, etc.). Les
statistiques passives ne sont pas isolées ; des métriques de dégâts peuvent
se recouvrir et ne doivent pas être additionnées.

## Équilibrage

Les valeurs sont initiales. Lancer depuis la racine, sur un ordinateur ou
GitHub Actions, jamais sur le Pi :

    python -m scripts.balance_items --samples 300
    python -m scripts.balance_items --samples 1000 --rarity epic --csv balance.csv
    python -m scripts.balance_items --giant-grid --samples 300

Chaque cas utilise quatre animaux trois étoiles (cuirassé, colosse, agile,
prédateur) et un ennemi de même rareté. Les six builds sont comparés à la même
équipe sans équipement et à des équipements aléatoires de mêmes raretés
par emplacement (Carbonifère exclu pour conserver le nombre de places).
Le script parcourt les sept raretés. Il mesure dégâts, tours,
survivants, PV restaurés et dégâts absorbés. C'est un banc d'essai
synthétique, pas une preuve d'équilibre pour toutes les collections ou
progressions. Il n'utilise ni Discord ni une base de production.

La suite habituelle et les tests de synergies contrôlent les déclenchements,
limites, affinités, soins, dégâts et relecture. Le rapport est produit sans
rejouer le combat.
