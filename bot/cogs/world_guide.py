"""The short how-to-play of the worlds past the first: shown when a player
enters one for the first time (!world, bot/cogs/worlds.py), and again from
!camp's Guide button. Numbers come from the game's constants."""
import discord

from ..bestiary import HABITATS
from ..combat import BACK_DAMAGE, MAX_BACK
from ..config import PREFIX
from ..economy import BASE_RESERVE_SLOTS
from ..items import ITEMS_PER_ANIMAL
from ..worlds import WORLD
from ..zones import FIGHTS_PER_ZONE, REPLAY_WINS, ZONES


def guide_embed(world: int) -> discord.Embed | None:
    """The guide of a world, None if it has none."""
    if world != 2:
        return None
    places = f"{BASE_RESERVE_SLOTS} place{'s' if BASE_RESERVE_SLOTS > 1 else ''}"
    embed = discord.Embed(
        title=f"{WORLD[2].emoji} Bienvenue dans {WORLD[2].name} !",
        description=(
            "Ici, tu repars de zéro : baies, boutique, réserve et totems sont propres à ce monde, "
            "et les commandes que tu connais y marchent pareil. Ton ancien monde t'attend, intact : "
            f"`{PREFIX}world 1`.\n\n"
            "Fini les vrais animaux : ici vivent **des créatures de légende, et elles se battent !**"
        ),
        color=discord.Color.dark_green(),
    )
    embed.add_field(
        name="🎲 1. Sauve des créatures",
        value=f"Avec `{PREFIX}rc`, comme avant : {len(HABITATS)} contrées à compléter, et chaque créature a une capacité "
              "unique. Chaque exemplaire a ses propres stats de combat : plus son aura est haute, plus il est fort.",
        inline=False,
    )
    embed.add_field(
        name="🐾 2. Forme ton équipe",
        value=f"Autant de créatures que de places de totem ({places} au départ, plus dans `{PREFIX}shop`). "
              f"L'avant encaisse ; l'arrière ({MAX_BACK} au plus) frappe {round((BACK_DAMAGE - 1) * 100)} % plus fort "
              "tant que l'avant tient.",
        inline=False,
    )
    embed.add_field(
        name="✨ Les capacités",
        value="Une capacité agit tant que sa créature est debout, et une seule fois par équipe si tu as la créature en double. "
              "Un ennemi **empoisonné** perd des PV à chaque tour jusqu'à la fin, un ennemi qui **brûle** pendant quelques "
              "tours. **Étourdi** ou **gelé**, il perd son prochain tour, puis y résiste deux tours. "
              "En face, seuls les **boss** utilisent la leur : lis-la avant de les affronter.",
        inline=False,
    )
    embed.add_field(
        name="⚔️ 3. Traverse les zones",
        value=f"{len(ZONES)} zones de {FIGHTS_PER_ZONE} combats, avec un boss au bout de chacune. Perdre ne coûte rien : "
              "change ton équipe et réessaie. Chaque combat gagné rapporte des baies et un item, "
              f"et tu peux en rejouer {REPLAY_WINS} par jour pour en avoir encore.",
        inline=False,
    )
    embed.add_field(
        name="🎒 4. Équipe tes items",
        value=f"Jusqu'à {ITEMS_PER_ANIMAL} par créature, pour passer le combat qui te bloque.",
        inline=False,
    )
    embed.add_field(
        name=f"🏕️ Commence ici : {PREFIX}camp",
        value="Rolls, équipe, items et combats : tout s'y fait avec des boutons. Tu y retrouveras aussi ce guide.",
        inline=False,
    )
    return embed
