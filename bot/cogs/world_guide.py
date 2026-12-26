"""The short how-to-play of the worlds past the first: shown when a player
enters one for the first time (!world, bot/cogs/worlds.py), and again from
!camp's Guide button. Numbers come from the game's constants."""
import discord

from ..combat import BACK_DAMAGE, MAX_BACK
from ..config import PREFIX
from ..economy import BASE_RESERVE_SLOTS
from ..items import ITEMS_PER_ANIMAL


def guide_embed(world: int) -> discord.Embed | None:
    """The guide of a world, None if it has none."""
    if world != 2:
        return None
    places = f"{BASE_RESERVE_SLOTS} place{'s' if BASE_RESERVE_SLOTS > 1 else ''}"
    embed = discord.Embed(
        title="🦴 Bienvenue dans la Préhistoire !",
        description=(
            "Ici, tu repars de zéro : baies, boutique, réserve et totems sont propres à ce monde, "
            "et les commandes que tu connais y marchent pareil. Ton ancien monde t'attend, intact : "
            f"`{PREFIX}world 1`.\n\n"
            "La nouveauté : **tes animaux se battent !**"
        ),
        color=discord.Color.dark_green(),
    )
    embed.add_field(
        name="🎲 1. Sauve des animaux disparus",
        value=f"Avec `{PREFIX}rc`, comme avant. Chaque exemplaire a ses propres stats de combat : "
              "plus son aura est haute, plus il est fort.",
        inline=False,
    )
    embed.add_field(
        name="🐾 2. Forme ton équipe",
        value=f"Autant d'animaux que de places de totem ({places} au départ, plus dans `{PREFIX}shop`). "
              f"L'avant encaisse ; l'arrière ({MAX_BACK} au plus) frappe {round((BACK_DAMAGE - 1) * 100)} % plus fort "
              "tant que l'avant tient. Deux espèces différentes avec le même trait l'activent pour toute l'équipe.",
        inline=False,
    )
    embed.add_field(
        name="⚔️ 3. Attaque le boss du jour",
        value="Une attaque par jour, contre un boss commun à tout le serveur. Tu gagnes toujours des baies et un item, "
              "et si le boss tombe, tous les participants ont un bonus.",
        inline=False,
    )
    embed.add_field(
        name="🎒 4. Équipe tes items",
        value=f"Jusqu'à {ITEMS_PER_ANIMAL} par animal, pour revenir plus fort demain.",
        inline=False,
    )
    embed.add_field(
        name=f"🏕️ Commence ici : {PREFIX}camp",
        value="Rolls, équipe, items et raid : tout s'y fait avec des boutons. Tu y retrouveras aussi ce guide.",
        inline=False,
    )
    embed.set_footer(text="🤫 Ne gâche pas la surprise à ceux qui ne sont pas encore arrivés.")
    return embed
