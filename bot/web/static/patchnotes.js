// Patch notes shown in the "Nouveautés" tab, newest first. Player-facing,
// so in French. Each item may use **gras** and `code`; nothing else is
// interpreted (app.js escapes the rest).
const PATCH_NOTES = [
  {
    date: "2026-12-24",
    title: "Chasse aux fossiles 🎯",
    items: [
      "`/hunt` marche maintenant aussi pour le **réveil d'un dinosaure** avec les fragments : si ta proie est un des dinosaures qui peuvent sortir, elle a **10 fois plus de chances** que chacun des autres, re-roll compris.",
    ],
  },
  {
    date: "2026-12-22",
    title: "Réveil d'un dinosaure 🦴",
    items: [
      "Quand tu réveilles un dinosaure avec tes **fragments de fossile**, sa **fiche** s'affiche maintenant comme pour un roll : photo, description, aura et revenu de totem, collections, copies que tu as déjà, et `new` si c'est ton premier. Il est déjà sauvé, donc pas de bouton.",
    ],
  },
  {
    date: "2026-12-18",
    title: "Troupeau renforcé 🦕",
    items: [
      "Le **troupeau** des 3 Sauropodes double : chaque animal de ta réserve qui n'est pas totem rapporte maintenant **2 %** de son revenu de totem (au lieu de 1 %), bonus de collections et de milestones compris.",
    ],
  },
  {
    date: "2026-12-16",
    title: "Wishlist ⭐",
    items: [
      "Un animal de ta **wishlist** que tu sauves en est maintenant **retiré automatiquement**.",
      "Tu chasses une meilleure aura ? Dans `/settings`, le réglage **🧹 Wish sauvé** permet de le garder dans ta wishlist. Les réglages tiennent maintenant sur deux pages (◀️ ▶️).",
      "🦴 **Réveil d'un dinosaure** avec les fragments : le **🔶 Boost de wishlist** et le **🔴 Re-roll** du `/shop` marchent maintenant aussi. Avec les 3 Cuirassés, le boost ne joue que si un dinosaure du groupe choisi est dans ta wishlist.",
      "Le réveil ne donne plus en priorité un dinosaure que tu n'as pas : c'est le **🔴 Re-roll** qui évite maintenant les doublons.",
    ],
  },
  {
    date: "2026-12-15",
    title: "Re-roll plus généreux 🔴",
    items: [
      "Le **🔴 Re-roll** rapporte maintenant les baies de **chaque animal** de la chaîne : un re-roll A → B → C paie trois fois les baies de la rareté.",
    ],
  },
  {
    date: "2026-12-11",
    title: "Dinosaures : échanges et Cuirassés 🛡️",
    items: [
      "Un dinosaure reçu par **échange** (ou en cadeau) donne ses bonus **24 h après** l'échange. Celui qui le donne perd ses bonus tout de suite. `/dinos` montre quand il se réveille.",
      "Un dinosaure tiré en roll ou réveillé par les fossiles donne toujours ses bonus immédiatement.",
      "🛡️ **Cuirassés 1/3** renforcé : sauver un animal que tu as déjà rapporte une part de **ton revenu de totem par heure**, selon sa rareté : **5 %** (commun), **10 %** (peu commun), **15 %** (rare), **25 %** (épique), **50 %** (légendaire), **150 %** (mythique), **500 %** (dinosaure).",
      "🛡️ **Cuirassés 2/3** renforcé : `/refresh` recharge maintenant tes rolls, **tes claims** et **tes rolls spéciaux**.",
    ],
  },
  {
    date: "2026-12-08",
    title: "Nouveautés du shop 🛒",
    items: [
      "Toutes les améliorations du `/shop` sont maintenant visibles dès le début, et les prix s'affichent avec des espaces (`2 500 000`).",
      "L'amélioration **Aura** s'arrête maintenant au **niveau 20**. Dès le **niveau 10**, tes rolls peuvent sortir avec une aura **6 étoiles** 🌟🌟🌟🌟🌟🌟, qui rapporte ×8 en totem : un peu plus de chances à chaque niveau, jusqu'à **4 %** au niveau 20.",
      "Nouvelle amélioration **🔶 Boost de wishlist** (200 000, 500 000 puis 1 000 000) : à chaque roll, **10 %**, **20 %** puis **30 %** de chances de tomber sur un animal de ta wishlist de la rareté tirée. Les wishes de collection ne comptent pas.",
      "Nouvelle amélioration **🔴 Re-roll** (500 000, 1 000 000 puis 2 500 000) : quand tu tires un animal que tu as déjà, **20 %**, **30 %** puis **35 %** de chances d'en tirer un autre de la même rareté à la place. Ça peut s'enchaîner plusieurs fois ! Un animal de ta wishlist n'est jamais re-rollé.",
      "Nouvelle amélioration **🟤 Fragments de fossile** (300 000, 800 000 puis 2 000 000) : dès la chance 10, chaque roll a **0,2 %**, **0,4 %** puis **0,6 %** de chances de déterrer un fragment. Avec 10 fragments, tu réveilles un dinosaure depuis le `/shop`, même sans les Cuirassés !",
      "**Pitié des dinosaures** pour tout le monde : dès la chance 10, après **5 500 rolls** sans dinosaure, le suivant est garanti. Les rolls faits depuis la sortie des dinosaures comptent déjà ! Où tu en es : `/balance` ou `/dinos`.",
      "Nouveau classement dans `/top` (et colonne sur le site) : les **baies récoltées en tout** depuis le début du jeu.",
      "Un petit `new` devant le nom d'un animal roll indique que tu ne l'as pas encore dans ta réserve.",
      "Avec `/rc 5` en fiches, seule la première fiche répond à ta commande : moins de lignes inutiles dans le salon.",
    ],
  },
  {
    date: "2026-12-03",
    title: "Tes réglages ⚙️",
    items: [
      "Nouvelle commande `/settings` pour régler le bot à ta façon, sur chaque serveur.",
      "Wishes et collection souhaitée : être **mentionné**, recevoir un **message privé** avec le lien du roll, ou ne pas être prévenu du tout. Les deux se règlent séparément.",
      "Rolls par défaut : choisis combien de rolls fait `/rc` sans nombre (de 1 à 5). `/rc 2` reste possible à tout moment.",
      "Affichage des multi-rolls : fiches courtes (comme maintenant), fiches complètes avec la description, ou le **tableau** avec un bouton par animal.",
      "Cadeaux reçus : te demander (comme avant), les **accepter automatiquement**, ou les refuser.",
    ],
  },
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
