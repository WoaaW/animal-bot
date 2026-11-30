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
];
