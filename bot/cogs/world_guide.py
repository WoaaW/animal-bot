"""The short how-to-play of the worlds past the first: shown when a player
enters one for the first time (!world, bot/cogs/worlds.py), and again from
!camp's Guide button. Numbers come from the game's constants."""
import discord

from ..adventures import DURATIONS, HOME_BONUS
from ..bestiary import HABITATS
from ..combat import BACK_DAMAGE, MAX_BACK
from ..config import PREFIX
from ..economy import BASE_RESERVE_SLOTS, MILESTONE_POINTS_BONUS, currency
from ..items import ITEMS_PER_ANIMAL
from ..stats import MAX_RANK, PROFILE
from ..teams import TANKS
from ..worlds import WORLD
from ..zones import DAILY_TRIES, FIGHTS_PER_ZONE, REPLAY_WINS, ZONES


def guide_embed(world: int) -> discord.Embed | None:
    """The guide of a world, None if it has none."""
    if world != 2:
        return None
    places = f"{BASE_RESERVE_SLOTS} place{'s' if BASE_RESERVE_SLOTS > 1 else ''}"
    tanks = " et tes ".join(f"{PROFILE[key].emoji} {PROFILE[key].label}s" for key in sorted(TANKS))
    embed = discord.Embed(
        title=f"{WORLD[2].emoji} Bienvenue dans {WORLD[2].name} !",
        description=(
            f"Ici, tu repars de zéro : la monnaie, ce sont les **{currency(2)}**, et la boutique et la réserve sont propres à ce monde. "
            "Tes commandes y marchent pareil. Ton ancien monde t'attend : "
            f"`{PREFIX}world 1`.\n\n"
            "Fini les vrais animaux : ici vivent **des créatures de légende, et elles se battent !**"
        ),
        color=discord.Color.dark_green(),
    )
    embed.add_field(
        name="🎲 1. Sauve des créatures",
        value=f"Avec `{PREFIX}rc`. Chaque créature a ses stats de combat, résumées par sa puissance 💪 : "
              "plus elle est rare et plus son aura est haute, plus elle est forte.",
        inline=False,
    )
    embed.add_field(
        name="📖 2. Complète les contrées",
        value=f"Les {len(HABITATS)} contrées (`{PREFIX}milestones`) : toutes leurs créatures sauvées, "
              f"+{MILESTONE_POINTS_BONUS} % de {currency(2)} chacune.",
        inline=False,
    )
    embed.add_field(
        name="🐾 3. Forme ton équipe",
        value=f"Autant de créatures que de places ({places} au départ, plus dans `{PREFIX}shop`). "
              f"L'avant encaisse : mets-y tes {tanks}. L'arrière ({MAX_BACK} au plus) frappe "
              f"{round((BACK_DAMAGE - 1) * 100)} % plus fort tant que l'avant tient. Les ennemis aussi.",
        inline=False,
    )
    embed.add_field(
        name="✨ 4. Joue avec les capacités",
        value="Chaque créature a la sienne, active tant qu'elle est debout. Deux mêmes créatures ne "
              "s'additionnent pas.\n"
              "**Poison** : des PV perdus à chaque tour, jusqu'à la fin. **Brûlure** : pareil, quelques tours. "
              "**Étourdi** ou **gelé** : l'ennemi perd son prochain tour, puis y résiste deux tours. "
              "**Marqué** : toute l'équipe le vise.",
        inline=False,
    )
    embed.add_field(
        name="🎖️ 5. Monte leurs rangs",
        value=f"Sacrifie tes doublons pour rendre le meilleur plus fort, jusqu'au rang {MAX_RANK} (`{PREFIX}rank`) : ses stats, "
              "sa capacité et le butin d'aventure montent.",
        inline=False,
    )
    embed.add_field(
        name="⚔️ 6. Traverse les zones",
        value=f"{len(ZONES)} zones de {FIGHTS_PER_ZONE} combats, un boss au bout de chacune : "
              f"lis sa capacité. Tu as {DAILY_TRIES} essais par jour sur ton prochain combat. "
              f"Gagner rapporte des runes et un item, et {REPLAY_WINS} combats par jour se rejouent.",
        inline=False,
    )
    embed.add_field(
        name="🎒 7. Équipe tes items",
        value=f"Jusqu'à {ITEMS_PER_ANIMAL} par créature, et un seul item mythique actif par équipe. "
              f"Tous les items : `{PREFIX}items all`.",
        inline=False,
    )
    embed.add_field(
        name="🧭 8. Pars en aventure",
        value=f"Envoie un groupe {', '.join(map(str, list(DURATIONS)[:-1]))} ou {list(DURATIONS)[-1]} h dans une contrée "
              f"(`{PREFIX}adventure`) : il rapporte des {currency(2)}, {HOME_BONUS} % de plus pour une créature chez elle. "
              "Si ton équipe part, elle ne combat plus jusqu'au retour.",
        inline=False,
    )
    embed.add_field(
        name=f"🏕️ Commence ici : {PREFIX}camp",
        value="Rolls, équipe, items, combats et aventures : tout s'y fait avec des boutons.",
        inline=False,
    )
    return embed
