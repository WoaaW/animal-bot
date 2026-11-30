// Patch notes shown in the "Nouveautés" tab, newest first. Player-facing,
// so in French. Each item may use **gras** and `code`; nothing else is
// interpreted (app.js escapes the rest).
const PATCH_NOTES = [
  {
    date: "2026-11-30",
    title: "Les dinosaures 🦖",
    items: [
      "Nouvelle rareté au-dessus des mythiques : les **dinosaures**, qui apparaissent dans les rolls à partir du **niveau 10 de chance**.",
      "Trois familles de trois dinosaures : 🦖 **Théropodes**, 🦕 **Sauropodes** et 🛡️ **Cuirassés**. Chaque famille donne des bonus selon le nombre de ses espèces que tu possèdes. Tout est expliqué dans `/dinos`.",
      "Théropodes : +5 rolls par heure, puis `/hunt` pour chasser un animal, puis un 6ᵉ animal gratuit sur chaque `/rc 5`.",
      "Sauropodes : +15 % de revenu des totems, puis une place de totem en plus, puis le troupeau : toute ta réserve rapporte un peu.",
      "Cuirassés : les doublons sauvés rapportent des baies, puis `/refresh` recharge tes rolls une fois par jour, puis les **fouilles** au `/shop` pour réveiller un dinosaure.",
      "Et quand les neuf sont réunis… un dixième dinosaure peut apparaître. 👑",
      "Nouvelle commande `/doubles` : tes espèces en plusieurs exemplaires, pour savoir quoi échanger.",
      "Un échange annonce maintenant les bonus de dinosaures gagnés ou perdus. Si tu perds une place de totem alors que toutes tes places sont prises, le totem qui rapporte le moins est retiré.",
    ],
  },
  {
    date: "2026-11-30",
    title: "Roll multiple gratuit",
    items: [
      "`/rc 5` est **gratuit pour tout le monde** : il fait jusqu'à 5 rolls d'un coup.",
      "Les animaux apparaissent les uns après les autres, chacun avec sa photo et son bouton pour le sauver.",
      "Ceux qui avaient acheté le roll multiple au shop ont été remboursés de leurs 50 000 baies.",
    ],
  },
  {
    date: "2026-11-25",
    title: "Tes exemplaires dans /info",
    items: ["`/info` montre combien d'exemplaires de l'espèce tu possèdes, avec leur aura et ce qu'ils rapportent en totem."],
  },
  {
    date: "2026-11-24",
    title: "Trouver ce qui te manque",
    items: [
      "Nouvelle commande `/missing` : les animaux qui te manquent dans une rareté, une collection ou un milestone, avec ceux qui les ont pour échanger.",
      "`/collections` et `/animals` acceptent aussi un milestone, et `/animals` liste maintenant tous les joueurs qui ont chaque animal.",
      "Nouvel onglet **Milestones** dans `/profile`.",
    ],
  },
  {
    date: "2026-11-20",
    title: "Le site s'enrichit",
    items: [
      "La réserve d'un joueur s'affiche aussi en **fiches**, avec les espèces manquantes en grisé ou seulement les doublons.",
      "Recherche par nom ou par `@collection` / `@milestone` dans la réserve et la page Animaux.",
      "Le bot répond quand on le mentionne sur Discord.",
    ],
  },
  {
    date: "2026-11-18",
    title: "Sauvetages plus fiables",
    items: ["Le bouton Sauver répond plus vite, même quand le réseau est lent."],
  },
  {
    date: "2026-11-17",
    title: "Échanges à plusieurs animaux",
    items: ["`/trade` permet d'échanger jusqu'à **3 animaux de chaque côté**, ou d'en offrir sans rien demander."],
  },
  {
    date: "2026-11-16",
    title: "Totems mythiques",
    items: ["Un totem mythique rapporte maintenant **60 baies/h** de base (au lieu de 36)."],
  },
  {
    date: "2026-11-15",
    title: "Ouverture du site",
    items: ["Classement, réserves, idées d'échanges et liste des animaux, avec connexion par Discord."],
  },
];
