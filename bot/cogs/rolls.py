import asyncio
import random
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import timezone

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, func, select

from .. import bestiary, dinosaurs, milestones, worlds
from ..adventures import hourly_income, is_away
from ..species_collections import Collection, collections_of, completed, progress, rescued_species
from ..db import SessionLocal
from ..economy import (
    APPEAL,
    BASE_MAX_APPEAL,
    MILESTONE_POINTS_BONUS,
    RARITY_POINTS,
    FOSSIL_ROLL_CHANCE,
    REROLL_CHANCE,
    WISH_BOOST_CHANCE,
    RESERVE_BASE_INCOME,
    ReserveStatus,
    add_fossils,
    add_points,
    bank_reserve,
    consume_claim,
    consume_roll,
    consume_special_roll,
    currency,
    currency_in,
    get_reserve_status,
    get_status,
    milestone_points,
    roll_appeal,
    seconds_until_reset,
    seconds_until_special_reset,
)
from ..models import Animal, CollectionWish, Rescue, Roll, Wish
from ..settings import get_settings, settings_of
from ..ranks import RankPlan, progress_text, rank_plans
from ..stats import (
    STATS, ability_level, format_stats, format_value, has_stats, power, power_emoji, power_value, profile_of, rank_of, stat_value,
)
from .detail_view import DetailView
from .portal import announce_rescue

# Base weight of each tier, in % of the full table. A roll picks the tier
# first, then an animal uniformly within it, so the odds don't depend on how
# many animals a tier holds. rarity_odds() turns these into a player's odds.
# "mythic" is the hidden tier above legendary, reserved for extinct species.
# "dinosaur" is above it (bot/dinosaurs.py), rollable at luck 10 only, where
# luck's multiplier (×4) and the other tiers' growth make 0.0065 come out at
# about 0.02 % per roll.
RARITY_ODDS = {"common": 60, "uncommon": 25, "rare": 10, "epic": 4, "legendary": 0.7, "mythic": 0.1, "dinosaur": 0.0065}
RARITY_COLOR = {
    "common": discord.Color.light_grey(),
    "uncommon": discord.Color.green(),
    "rare": discord.Color.blue(),
    "epic": discord.Color.purple(),
    "legendary": discord.Color.gold(),
    "mythic": discord.Color.dark_red(),
    "dinosaur": discord.Color(0xD97706),  # dark amber, like fossil resin
}
# Shop, profile, rankings, collections, milestones, wishlist: turquoise blue,
# a color no rarity uses (gold would read as legendary).
MENU_COLOR = discord.Color(0x00BCD4)
# What players see; the English keys are only identifiers.
RARITY_LABEL = {
    "common": "commun",
    "uncommon": "peu commun",
    "rare": "rare",
    "epic": "épique",
    "legendary": "légendaire",
    "mythic": "mythique",
    "dinosaur": "dinosaure",
}
assert RARITY_LABEL.keys() == RARITY_ODDS.keys(), "every rarity needs a label"
ZODIAC_COLOR = discord.Color(0x7C5CFF)  # world 2's signs: night violet
BOSS_COLOR = discord.Color.dark_orange()
assert RARITY_POINTS.keys() == RARITY_ODDS.keys(), "every rarity needs a point value"
assert RESERVE_BASE_INCOME.keys() == RARITY_ODDS.keys(), "every rarity needs a reserve income"
# Shop luck level needed to roll each tier: everything but the hidden mythic
# and dinosaur tiers is rollable from the start.
RARITY_UNLOCK_LEVEL = {"common": 0, "uncommon": 0, "rare": 0, "epic": 0, "legendary": 0, "mythic": 5, "dinosaur": 10}
# Each luck level adds LUCK_STEP × rank to a tier's weight multiplier, so the
# rarer the tier, the faster it grows: at level 10, legendary is ×3 and
# mythic ×3.5, while common never moves (its share shrinks as others grow).
LUCK_STEP = 0.05
assert RARITY_UNLOCK_LEVEL.keys() == RARITY_ODDS.keys()
# Rarity follows the IUCN Red List: the more threatened in the wild, the
# rarer the roll; extinct species get the hidden "mythic" tier. DD (data
# deficient) has no rarity, so those animals need an explicit "rarity" in
# animals.json.
IUCN_RARITY = {
    "LC": "common",
    "NT": "uncommon",
    "VU": "rare",
    "EN": "epic",
    "CR": "legendary",
    "EW": "legendary",
    "EX": "mythic",
}
IUCN_LABEL = {
    "LC": "Préoccupation mineure",
    "NT": "Quasi menacée",
    "VU": "Vulnérable",
    "EN": "En danger",
    "CR": "En danger critique",
    "EW": "Éteinte à l'état sauvage",
    "EX": "Éteinte",
    "DD": "Données insuffisantes",
}


# A roll's buttons stay up ROLL_TIMEOUT_SECONDS. For the first
# ROLL_PROTECTION_SECONDS, only the roller can rescue; then anyone can.
ROLL_TIMEOUT_SECONDS = 120
ROLL_PROTECTION_SECONDS = 60
assert ROLL_PROTECTION_SECONDS < ROLL_TIMEOUT_SECONDS, "others must get a chance to rescue"
# Rolls at most in one /rescue <n>: one button each, on one row.
MAX_MULTI_ROLLS = 5

EMBED_DESCRIPTION_LIMIT = 4096
# Split after . ! ? when the next sentence starts with a capital or a quote,
# so "env. 250" or "J.-C. en" don't count as sentence ends.
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Ý«])")


def rarity_odds(luck_level: int) -> dict[str, float]:
    """A player's chance (in %) of rolling each tier they've unlocked."""
    weights = {
        tier: base * (1 + LUCK_STEP * rank * luck_level)
        for rank, (tier, base) in enumerate(RARITY_ODDS.items())
        if luck_level >= RARITY_UNLOCK_LEVEL[tier]
    }
    total = sum(weights.values())
    return {tier: w / total * 100 for tier, w in weights.items()}


# The special roll (/rescue <groupe>): never below this tier, and each tier
# from it up weighs this many times its usual (luck included) weight.
SPECIAL_MIN_RARITY = "rare"
SPECIAL_BOOST = {"rare": 1, "epic": 2, "legendary": 5, "mythic": 5, "dinosaur": 5}


def special_odds(luck_level: int) -> dict[str, float]:
    """The special roll's chance (in %) of each tier: the player's luck odds
    from SPECIAL_MIN_RARITY up, boosted by SPECIAL_BOOST. Locked tiers stay
    locked. Tiers missing from the milestone are skipped by _weighted_pick."""
    tiers = list(RARITY_ODDS)
    floor = tiers.index(SPECIAL_MIN_RARITY)
    weights = {
        tier: odds * SPECIAL_BOOST[tier]
        for tier, odds in rarity_odds(luck_level).items()
        if tiers.index(tier) >= floor
    }
    total = sum(weights.values())
    return {tier: w / total * 100 for tier, w in weights.items()}


# The zones' bosses (bot/zones.py), which belong to no milestone.
ARENA_BADGE = "⚔️"


def animal_badge(animal: Animal) -> str | None:
    """The badge shown before an animal's name: its milestone's, or its
    dinosaur group's (dinosaurs belong to no milestone)."""
    if animal.boss:
        return ARENA_BADGE
    milestone = milestones.milestone_of(animal)
    return milestone.badge if milestone else dinosaurs.badge_of(animal)


def _weighted_pick(animals: list[Animal], odds: dict[str, float], hunted_id: int | None = None) -> Animal:
    """A tier by `odds`, then an animal within it, uniformly except the hunted
    one (Théropodes 2/3, /hunt), which weighs HUNT_WEIGHT."""
    # Tiers that are locked (absent from odds) or hold no animal are left
    # out, so their share spreads over the others.
    by_rarity: dict[str, list[Animal]] = {}
    for animal in animals:
        if animal.rarity in odds:
            by_rarity.setdefault(animal.rarity, []).append(animal)
    tiers = list(by_rarity)
    weights = [odds[r] for r in tiers]
    tier = random.choices(tiers, weights=weights, k=1)[0]
    candidates = by_rarity[tier]
    if hunted_id is None:
        return random.choice(candidates)
    hunt_weights = [dinosaurs.HUNT_WEIGHT if a.id == hunted_id else 1 for a in candidates]
    return random.choices(candidates, weights=hunt_weights, k=1)[0]


def _first_sentences(text: str, count: int = 2) -> str:
    first_paragraph = text.split("\n", 1)[0]
    return " ".join(SENTENCE_END.split(first_paragraph)[:count])


def format_wait(seconds: int) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d}" if minutes else f"{hours} h"


def rarity_label(rarity: str, world: int = 1) -> str:
    """RARITY_LABEL, but world 2's highest tier is the zodiac."""
    return dinosaurs.WORDS[world].label if rarity == dinosaurs.DINO_TIER and world in dinosaurs.WORDS else RARITY_LABEL[rarity]


def label_of(animal: Animal) -> str:
    # A boss's rarity only sets its strength (bot/zones.py): it's never rolled.
    return "boss" if animal.boss else rarity_label(animal.rarity, animal.world)


def color_of(animal: Animal) -> discord.Color:
    if animal.boss:
        return BOSS_COLOR
    zodiac = animal.rarity == dinosaurs.DINO_TIER and animal.world == bestiary.WORLD
    return ZODIAC_COLOR if zodiac else RARITY_COLOR[animal.rarity]


def rarity_initials(animal: Animal) -> str:
    # "peu commun" → "PC", "épique" → "E" (accents dropped).
    return "".join(word[0] for word in _fold(label_of(animal)).split()).upper()


def species_of(animal: Animal) -> str:
    """What tells an animal's kind: its scientific name, or where a creature
    of world 2 comes from and its family."""
    return bestiary.origin(animal) if animal.world == bestiary.WORLD else animal.scientific_name


def credit_of(animal: Animal) -> str | None:
    """The source to credit under a card, which its title links to:
    Wikipedia's text is CC BY-SA. World 2's sprites are free of rights."""
    return "Source : Wikipédia" if animal.wiki_url else None


def format_number(value: int) -> str:
    """1234567 → "1 234 567": groups of three with narrow no-break spaces,
    the French way, which Discord never wraps."""
    return f"{value:,}".replace(",", "\u202f")


def format_rate(rate: float) -> str:
    # Points per hour: "45", "1 250", or "6,2" when a collection bonus adds a fraction.
    if rate == int(rate):
        return format_number(int(rate))
    return f"{rate:,.1f}".replace(",", "\u202f").replace(".", ",")


def format_reserve_bonus(status: ReserveStatus) -> str:
    # " (dont +9 % de collections, +25 % de milestones)", or nothing without bonus.
    parts = []
    if status.bonus:
        parts.append(f"+{status.bonus} % de collections")
    if status.milestones:
        parts.append(f"+{status.milestones} % de milestones")
    return f" (dont {', '.join(parts)})" if parts else ""


# Discord can't color embed text: the 6-star aura (shop's last appeal level)
# is drawn with this golden emoji instead (⭐ already marks wishes).
SIX_STAR = "🌟"
# Before a rolled animal's badge and name when the roller doesn't own it yet.
NEW_MARK = "`new`"


def format_appeal(appeal: int) -> str:
    if appeal > BASE_MAX_APPEAL:
        return SIX_STAR * appeal
    return "★" * appeal + "☆" * (BASE_MAX_APPEAL - appeal)


def _fold(text: str) -> str:
    # Case- and accent-insensitive key, so "herisson" matches "Hérisson".
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def animal_header(animal: Animal) -> str:
    header = f"*{species_of(animal)}* — **{label_of(animal)}**"
    if not animal.boss:
        header += f" · {RARITY_POINTS[animal.rarity]} {currency(animal.world)}"
    if animal.iucn_status:
        header += f"\nStatut UICN : {IUCN_LABEL[animal.iucn_status]} ({animal.iucn_status})"
    return header


def animal_embed(animal: Animal, *, full: bool) -> discord.Embed:
    header = animal_header(animal)
    text = animal.description if full else _first_sentences(animal.description)
    description = f"{header}\n\n{text}" if text else header
    if len(description) > EMBED_DESCRIPTION_LIMIT:
        description = description[: EMBED_DESCRIPTION_LIMIT - 1] + "…"

    embed = discord.Embed(
        title=animal.name,
        url=animal.wiki_url,
        description=description,
        color=color_of(animal),
    )
    if animal.image_url:
        embed.set_image(url=animal.image_url)
    if credit := credit_of(animal):
        embed.set_footer(text=credit)
    return embed


def add_collections_field(embed: discord.Embed, animal: Animal, species: list[Animal] | None) -> None:
    """The collection groups `animal` counts for, with the progress of the
    player owning `species` in each (✓ once complete). No progress shown
    when `species` is None (no player to measure, e.g. outside a guild)."""
    lines = []
    for collection in collections_of(animal.world):
        if not collection.includes(animal):
            continue
        if species is None:
            lines.append(collection.label)
            continue
        count = progress(species, collection)
        done = " ✓" if count >= collection.target else ""
        lines.append(f"{collection.label} · {count}/{collection.target}{done}")
    if lines:
        embed.add_field(name="Collections", value="\n".join(lines), inline=False)


def add_copies_field(embed: discord.Embed, animal: Animal, copies: list[tuple[int, bool]]) -> None:
    """The player's copies of `animal`, as (appeal, is a totem, or away on an
    adventure past world 1), grouped by appeal, best first: one line per
    appeal at most, so it can't overflow."""
    if not copies:
        embed.add_field(name="Dans ta réserve", value="Tu n'en as aucun.", inline=False)
        return
    lines = []
    for appeal in sorted({a for a, _ in copies}, reverse=True):
        count = sum(1 for a, _ in copies if a == appeal)
        totems = sum(1 for a, totem in copies if a == appeal and totem)
        line = f"{format_appeal(appeal)}" + (f" ×{count}" if count > 1 else "")
        line += f" · {hourly_income(animal, appeal)} {currency(animal.world)}/h en {'totem' if animal.world == 1 else 'aventure'}"
        if totems and animal.world != 1:
            line += " · 🧭 en route"
        elif totems:
            line += f" · 🔺 {'totem' if totems == 1 else f'{totems} totems'}"
        lines.append(line)
    embed.add_field(name=f"Dans ta réserve (×{len(copies)})", value="\n".join(lines), inline=False)


# Copies listed with their stats in /info, best first.
MAX_STAT_COPIES = 10


def add_stats_field(embed: discord.Embed, animal: Animal, rescues: list[Rescue]) -> None:
    """Combat stats (bot/stats.py), in the worlds that have them: the
    animal's profile, its ability and the range each stat can take (worst aura to best),
    then the player's copies, strongest first, with their power."""
    profile = profile_of(animal)
    lowest, highest = min(APPEAL), max(APPEAL)
    ranges = " · ".join(
        f"{s.emoji} {format_value(s, stat_value(animal, lowest, s.key))}-"
        f"{format_value(s, stat_value(animal, highest, s.key))}"
        for s in STATS
    )
    # The power's icon only here: a custom emoji on every copy's line would
    # overflow the field.
    legend = " · ".join([f"{power_emoji()} **Puissance**", *(f"{s.emoji} {s.label}" for s in STATS)])
    lines = [f"Profil : {profile.emoji} **{profile.label}**"]
    if ability := bestiary.ability_of(animal):
        lines.append(bestiary.ability_text(ability))
    if animal.boss:
        lines.append(f"{ARENA_BADGE} Boss d'une zone : ne se roll pas.")
    lines += [legend, f"Selon l'aura : {ranges}"]
    # Same aura and rank, same stats: one line for all of them.
    alike: dict[tuple[int, int], list[Rescue]] = {}
    for r in sorted(rescues, key=lambda r: power(r, animal), reverse=True):
        alike.setdefault((r.appeal, rank_of(r, animal)), []).append(r)
    copies = [
        format_appeal(appeal) + (f" ×{len(same)}" if len(same) > 1 else "") + (f" · rang {rank}" if rank > 1 else "")
        + f" · **{power(same[0], animal)}** · {format_stats(same[0], animal)}"
        for (appeal, rank), same in alike.items()
    ]
    shown = copies[:MAX_STAT_COPIES]
    while True:  # whole lines only, never an emoji cut in half
        more = [f"… et {len(copies) - len(shown)} autres"] if len(shown) < len(copies) else []
        text = "\n".join(lines + shown + more)
        if len(text) <= 1024 or not shown:
            break
        shown.pop()
    embed.add_field(name="Stats de combat", value=text, inline=False)


async def _collection_wishers(session, guild_id: int, animal: Animal) -> dict[int, list[str]]:
    """Players who wished for a collection `animal` counts for and don't own
    it yet, with those collections' labels (in display order). Lives here
    rather than in wishes.py, which imports from this module."""
    labels = [c.label for c in collections_of(animal.world) if c.includes(animal)]
    if not labels:
        return {}
    rows = (
        await session.execute(
            select(CollectionWish.user_id, CollectionWish.collection).where(
                CollectionWish.guild_id == guild_id, CollectionWish.collection.in_(labels)
            )
        )
    ).all()
    owners = set(
        (
            await session.execute(
                select(Rescue.user_id).where(Rescue.guild_id == guild_id, Rescue.animal_id == animal.id)
            )
        ).scalars()
    )
    wishers: dict[int, list[str]] = {}
    for user_id, label in sorted(rows, key=lambda r: labels.index(r[1])):
        if user_id not in owners:
            wishers.setdefault(user_id, []).append(label)
    return wishers


def new_dino_perks(before: list[Animal], animal: Animal) -> str:
    """Lines announcing what a new dinosaur unlocks, to add to a rescue's
    message; empty for anything else, or a dinosaur already active. `before`:
    the player's active dinosaurs (dinosaurs.active_dinos), since a fresh copy
    of one still waking up after a trade gives its perks at once."""
    if any(a.id == animal.id for a in before):
        return ""
    if dinosaurs.is_trex(animal):
        return f"\n{dinosaurs.TREX_BADGE} **Le roi des dinosaures est à toi !**"
    if animal.scientific_name in dinosaurs.SIGN_BADGES:
        return _new_sign(before, animal)
    group = dinosaurs.group_of(animal)
    if group is None:
        return ""
    count = dinosaurs.dino_bonus([*before, animal]).count(group)
    text = f"\n{group.badge} **{group.label} {count}/{len(group.species)}** : {group.perks[count - 1]} !"
    if dinosaurs.dino_bonus([*before, animal]).all_nine and not dinosaurs.dino_bonus(before).all_nine:
        text += f"\n{dinosaurs.TREX_BADGE} Les neuf dinosaures sont réunis… le **Tyrannosaure** peut maintenant apparaître dans tes rolls !"
    return text


def _new_sign(before: list[Animal], animal: Animal) -> str:
    """new_dino_perks for world 2's zodiac: how many of the twelve signs the
    player has (no perks yet), and the thirteenth."""
    last = dinosaurs.SIGN_BADGES[dinosaurs.OPHIUCHUS]
    if animal.scientific_name == dinosaurs.OPHIUCHUS:
        return f"\n{last} **Le treizième signe est à toi !**"
    bonus = dinosaurs.dino_bonus([*before, animal])
    text = f"\n{dinosaurs.badge_of(animal)} **Zodiaque {bonus.zodiac}/{len(dinosaurs.ZODIAC)}** !"
    if bonus.all_signs:
        text += f"\n{last} Les douze signes sont réunis… un **treizième** peut maintenant apparaître dans tes rolls !"
    return text


async def rescue_animal(session, guild_id: int, scope: int, user: discord.abc.User, animal: Animal, appeal: int,
                        how: str = "") -> tuple[str, int | None] | None:
    """Rescue `animal` with one of the user's claims, whether it was rolled or
    met on an adventure (`how` then says so). Returns the public announcement
    and the world it unlocks, if any, or None without a claim. Commits,
    along with what the caller changed in this session."""
    if await consume_claim(session, scope, user.id) is None:
        return None
    # This rescue may complete a collection, which raises reserve
    # income: bank what was earned at the old rate first.
    await bank_reserve(session, scope, user.id)
    before = await rescued_species(session, scope, user.id)
    active_before = await dinosaurs.active_dinos(session, scope, user.id)
    pool = (
        await session.execute(select(Animal).where(worlds.animals_of(await worlds.world_of(session, scope))))
    ).scalars().all()
    rescue = Rescue(
        guild_id=scope,
        user_id=user.id,
        animal_id=animal.id,
        appeal=appeal,
    )
    session.add(rescue)
    # Cuirassés 1/3: a species already owned pays a share of the
    # player's hourly totem income, by its rarity (read before the
    # flush below can add the copy to the herd).
    duplicate_reward = 0
    dinos_before = dinosaurs.dino_bonus(active_before)
    if dinos_before.duplicate_reward and any(a.id == animal.id for a in before):
        with session.no_autoflush:
            rate = (await get_reserve_status(session, scope, user.id)).rate
        duplicate_reward = round(rate * dinosaurs.DUPLICATE_PCT[animal.rarity] / 100)
        if duplicate_reward:
            await add_points(session, scope, user.id, duplicate_reward)
    # A wished animal leaves the wishlist once rescued, unless the
    # player's /settings keep it (to hunt a better aura).
    unwished = False
    if (await get_settings(session, guild_id, user.id))["wish_autoremove"] == "on":
        result = await session.execute(
            delete(Wish).where(
                Wish.guild_id == scope,
                Wish.user_id == user.id,
                Wish.animal_id == animal.id,
            )
        )
        unwished = result.rowcount > 0
    new_world = await worlds.record_key_acquisition(session, scope, user.id, animal.scientific_name)
    await session.commit()
    rank_plan = await roller_rank(session, scope, user.id, animal)
    # A duplicate adds no species, so it can't complete anything.
    if any(a.id == animal.id for a in before):
        unlocked = []
        reached = []
    else:
        done_before = completed(before)
        unlocked = [a for a in completed([*before, animal]) if a not in done_before]
        reached_before = milestones.completed(before, pool)
        reached = [m for m in milestones.completed([*before, animal], pool) if m not in reached_before]

    # Public announcement. The mention shows the name without pinging.
    message = (
        f"{user.mention} a sauvé **{animal.name}** · "
        f"{rarity_initials(animal)} ({format_appeal(appeal)}){how} !"
    )
    if has_stats(animal.world):
        message += f"\n{power_emoji()} **{power(rescue, animal)}** · {format_stats(rescue, animal)}"
    if rank_plan and (rank_plan.have or rank_plan.rank > 1):
        message += f"\n{progress_text(rank_plan)}"
    for collection in unlocked:
        message += f"\nCollection complétée : **{collection.label}** (+{collection.bonus} % de revenu des totems)"
    for milestone in reached:
        message += (
            f"\nMilestone complété : {milestone.badge} **{milestone.label}** "
            f"(+{MILESTONE_POINTS_BONUS} % de {currency(animal.world)}) !"
        )
    if duplicate_reward:
        message += (
            f"\n🛡️ Doublon : +{format_number(duplicate_reward)} {currency(animal.world)} "
            f"({dinosaurs.DUPLICATE_PCT[animal.rarity]} % de ton revenu de totem par heure)"
        )
    message += new_dino_perks(active_before, animal)
    if unwished:
        message += "\n⭐ Retiré de ta wishlist."
    return message, new_world


class RescueView(discord.ui.View):
    """Buttons under a roll. Any animal can be rescued, even one already in
    someone's reserve (or the clicker's own), but only once per roll, and
    only by the roller during the first ROLL_PROTECTION_SECONDS."""

    def __init__(self, animal: Animal, guild_id: int, appeal: int, roller_id: int, *, protected: bool = True):
        super().__init__(timeout=ROLL_TIMEOUT_SECONDS)
        self.animal = animal
        self.guild_id = guild_id
        self.appeal = appeal
        self.roller_id = roller_id
        # Until then, only the roller can rescue. A card opened from a
        # multi-roll table by someone else comes after the table's own window.
        self.protected_until = int(time.time()) + (ROLL_PROTECTION_SECONDS if protected else 0)
        self.message: discord.Message | None = None
        self.rescued = False

    @discord.ui.button(label="Sauver", style=discord.ButtonStyle.primary)
    async def rescue(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Rolled in another world than the clicker's (bot/worlds.py): out of
        # their reach. Kept vague, worlds are a secret.
        if interaction.guild is not None and await worlds.scope(interaction.guild.id, interaction.user.id) != self.guild_id:
            await interaction.response.send_message(f"{worlds.capital(worlds.KINDS[self.animal.world].this)} t'échappe… 🌀", ephemeral=True)
            return
        if interaction.user.id != self.roller_id and time.time() < self.protected_until:
            kind = worlds.KINDS[self.animal.world]
            await interaction.response.send_message(
                f"{worlds.capital(kind.this)} est réservé{kind.e} à <@{self.roller_id}> pour l'instant. "
                f"Tu pourras {kind.it} sauver <t:{self.protected_until}:R>.",
                ephemeral=True,
            )
            return
        # Flag set before any await: the event loop runs one callback at a
        # time, so only the first click gets past this check.
        if self.rescued:
            await interaction.response.send_message(
                f"Quelqu'un est déjà en train de sauver {worlds.KINDS[self.animal.world].this} ({self.animal.name}) !", ephemeral=True
            )
            return
        self.rescued = True
        # Acknowledge before the database work: Discord drops the click after
        # 3 s, and on the Pi's network the round trip alone can eat most of it.
        try:
            await interaction.response.defer()
        except discord.NotFound:
            # Too late already: nothing was rescued, the next click may try.
            self.rescued = False
            return
        async with SessionLocal() as session:
            saved = await rescue_animal(
                session, interaction.guild.id, self.guild_id, interaction.user, self.animal, self.appeal)
            if saved is None:
                # Nothing was rescued: let someone else (with a claim) try.
                self.rescued = False
                status = await get_status(session, self.guild_id, interaction.user.id)
                await interaction.followup.send(
                    f"Tu n'as pas de claim disponible ! Le prochain arrive dans {format_wait(status.next_claim_in)}.",
                    ephemeral=True,
                )
                return

        button.disabled = True
        button.label = f"Sauvetage par {interaction.user.display_name}"
        # Don't stop the view: "En savoir plus" stays usable until the timeout.
        await interaction.edit_original_response(view=self)
        await announce_rescue(interaction.followup.send, *saved)

    @discord.ui.button(label="En savoir plus", style=discord.ButtonStyle.secondary)
    async def more(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed = animal_embed(self.animal, full=True)
        if has_stats(self.animal.world):  # no description there: its ability and stats
            add_stats_field(embed, self.animal, [])
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        # Without this edit the buttons still look clickable after the view
        # dies, and clicks fail with "This interaction failed".
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


@dataclass
class RolledAnimal:
    """One animal of a roll, with what its card and wish pings need."""

    animal: Animal
    appeal: int
    points: int
    owned: list[int] = field(default_factory=list)  # the roller's copies' appeal, best first
    wishers: list[int] = field(default_factory=list)
    collection_wishers: dict[int, list[str]] = field(default_factory=dict)
    pack: bool = False  # the Théropodes' free 6th animal
    # The roller's rolls left right after this one (regular, then bonus).
    rolls_left: int = 0
    bonus_rolls: int = 0
    # Animals the shop's re-roll swapped away, in order (already owned).
    rerolled: list[Animal] = field(default_factory=list)
    wish_boosted: bool = False  # brought by the shop's wishlist boost
    pity: bool = False  # the dinosaur the pity guaranteed
    fossils_after: int = 0  # fragments held after one was found with this roll, else 0
    rank: RankPlan | None = None  # where the roller's best copy is with its rank (bot/ranks.py)


async def roller_rank(session, guild_id: int, user_id: int, animal: Animal) -> RankPlan | None:
    """The rank of the player's best copy of `animal` and the copies at hand
    for the next; None without a copy, or where there are no ranks."""
    if not has_stats(animal.world):
        return None
    return next(iter(await rank_plans(session, guild_id, user_id, animal.id)), None)


def _bonus_lines(roll: RolledAnimal) -> list[str]:
    """The lines above a card telling what else happened: the dinosaur pity,
    the wishlist boost or the animals the re-roll swapped away, a fossil
    fragment found."""
    lines = []
    words = dinosaurs.WORDS[roll.animal.world]
    if roll.pity:
        lines.append(f"{words.emoji} **{format_number(dinosaurs.DINO_PITY)} rolls {words.without} : celui-ci est garanti !**")
    if roll.wish_boosted:
        lines.append("🔶 Boost de wishlist !")
    if roll.rerolled:
        chain = " → ".join([*(a.name for a in roll.rerolled), f"**{roll.animal.name}**"])
        times = f" ×{len(roll.rerolled)}" if len(roll.rerolled) > 1 else ""
        lines.append(f"🔴 Re-roll{times} : {chain}")
    if roll.fossils_after:
        lines.append(f"{words.dig} +1 {words.fragment} ({roll.fossils_after}/{dinosaurs.FOSSILS_PER_DINO})")
    return lines


async def dino_pity(session, guild_id: int, user_id: int) -> int:
    """Regular rolls in a row without a dinosaur, counted from the Roll log:
    since the player's last dinosaur roll, only those made from luck 10
    (dinosaurs rollable) and after PITY_SINCE. The DINO_PITY-th is one."""
    player = (Roll.guild_id == guild_id, Roll.user_id == user_id)
    last = (
        await session.execute(select(func.max(Roll.id)).where(*player, Roll.rarity == dinosaurs.DINO_TIER))
    ).scalar()
    return (
        await session.execute(
            select(func.count()).where(
                *player,
                Roll.special.is_(None),
                Roll.luck_level >= RARITY_UNLOCK_LEVEL[dinosaurs.DINO_TIER],
                Roll.rolled_at >= dinosaurs.PITY_SINCE,
                Roll.id > (last or 0),
            )
        )
    ).scalar()


def roll_embed(roll: RolledAnimal, species: list[Animal], *, compact: bool = False) -> discord.Embed:
    """A roll's card: short description, photo, aura, collections, copies.
    `compact` (each card of a multi-roll) keeps only the header's first line,
    without the description and the IUCN status, and a shorter aura line."""
    animal = roll.animal
    embed = animal_embed(animal, full=False)
    if compact:
        embed.description = animal_header(animal).split("\n")[0]
    badge = animal_badge(animal)
    if badge:
        embed.title = f"{badge} {embed.title}"
    if not roll.owned:
        embed.title = f"{NEW_MARK} {embed.title}"
    embed.add_field(
        name="Aura",
        value=f"{format_appeal(roll.appeal)} · {hourly_income(animal, roll.appeal)} {currency(animal.world)}/h"
        + ("" if compact else " comme animal-totem" if animal.world == 1 else " en aventure")
        + (f"\n{power_emoji()} **{power_value(animal, roll.appeal)}** de puissance au rang 1" if has_stats(animal.world) else ""),
        inline=False,
    )
    # The collection groups this animal counts for, with the roller's
    # progress in each (✓ once complete).
    add_collections_field(embed, animal, species)
    if roll.owned:
        copies = "\n".join(format_appeal(a) for a in roll.owned[:MAX_COPIES_SHOWN])
        if len(roll.owned) > MAX_COPIES_SHOWN:
            copies += f"\n+{len(roll.owned) - MAX_COPIES_SHOWN} autres"
        if roll.rank:
            copies += f"\n{progress_text(roll.rank)}"
        embed.add_field(name=f"Déjà dans ta réserve (×{len(roll.owned)})", value=copies, inline=False)
    return embed


@dataclass
class WishNotices:
    """Who a roll notifies, per their /settings: pinged in the channel, or
    sent a private message ("wish" or "collection", for its wording)."""

    lines: list[str]
    pinged: list[int]
    dms: dict[int, str]


def _wish_lines(
    roll: RolledAnimal, roller_id: int, protected_until: int, prefs: dict[int, dict] | None = None
) -> WishNotices:
    """The lines above a roll about wishes, and who to notify. Players who
    wished for this animal (/wish add), or for a collection it's missing from
    (/wish add Collection : …), are named, except the roller, who's already
    looking at it, and notified the way their settings say (`prefs`, from
    settings_of; pinged when missing). A player on both lists is notified once,
    as a wisher of the animal."""
    others = [u for u in roll.wishers if u != roller_id]
    collectors = [u for u in roll.collection_wishers if u != roller_id and u not in roll.wishers]
    prefs = prefs or {}
    pinged, dms = [], {}
    for users, key, kind in ((others, "wish_notify", "wish"), (collectors, "collection_notify", "collection")):
        for u in users:
            mode = prefs.get(u, {}).get(key, "ping")
            if mode == "ping":
                pinged.append(u)
            elif mode == "dm":
                dms[u] = kind
    lines = []
    if others:
        lines.append(f"⭐ {roll.animal.name} souhaité par {' '.join(f'<@{u}>' for u in others)}")
    if collectors:
        lines.append(
            f"{roll.animal.name} manque à la collection de "
            + ", ".join(f"<@{u}> ({', '.join(roll.collection_wishers[u])})" for u in collectors)
        )
    if lines and protected_until > time.time():
        lines[0] += f" · sauvetage possible <t:{protected_until}:R>"
    if roller_id in roll.collection_wishers:
        lines.insert(0, f"{roll.animal.name} : nouveau pour ta collection {', '.join(roll.collection_wishers[roller_id])} !")
    if roller_id in roll.wishers:
        lines.insert(0, f"⭐ {roll.animal.name} est dans ta wishlist !")
    return WishNotices(lines, pinged, dms)


def _mentions(users: list[int]) -> discord.AllowedMentions:
    return discord.AllowedMentions(users=[discord.Object(u) for u in users])


def multi_roll_embed(rolled: list[RolledAnimal], roller: discord.abc.User) -> discord.Embed:
    """A multi-roll as a table (the "table" display of /settings), numbered
    like MultiRollView's buttons."""
    lines, kind = [], worlds.KINDS[rolled[0].animal.world]
    for index, roll in enumerate(rolled, 1):
        badge = animal_badge(roll.animal)
        badge = f"{badge} " if badge else ""
        if not roll.owned:
            badge = f"{NEW_MARK} {badge}"
        line = (
            f"**{index}.** {badge}**{roll.animal.name}** · {rarity_initials(roll.animal)}"
            f" · {format_appeal(roll.appeal)}"
            + (f" · {power_emoji()} {power_value(roll.animal, roll.appeal)}" if has_stats(roll.animal.world) else "")
            + f" · +{roll.points} {currency(roll.animal.world)}"
        )
        if roll.owned:
            line += f" · déjà ×{len(roll.owned)}"
        if roll.rank and roll.rank.need:
            line += f" · 🎖️ {roll.rank.count}"
        words = dinosaurs.WORDS[roll.animal.world]
        if roll.pity:
            line += f" · {words.emoji} garanti"
        if roll.wish_boosted:
            line += " · 🔶 boost"
        if roll.fossils_after:
            line += f" · {words.dig} +1 fragment"
        if roll.rerolled:
            line += f" · 🔴 re-roll{f' ×{len(roll.rerolled)}' if len(roll.rerolled) > 1 else ''}"
        if roller.id in roll.wishers:
            line += " · ⭐"
        if roll.pack:
            line += " · 🐺 chasse en meute"
        lines.append(line)
    rarest = max(rolled, key=lambda r: list(RARITY_ODDS).index(r.animal.rarity)).animal
    embed = discord.Embed(
        title=f"{len(rolled)} {kind.many} de {roller.display_name}",
        description="\n".join(lines),
        color=color_of(rarest),
    )
    embed.set_footer(text=f"Clique sur un numéro pour voir {kind.the} et {kind.it} sauver.")
    return embed


class MultiRollView(discord.ui.View):
    """Numbered buttons under a multi-roll table: each posts that animal's
    roll card (photo, details, Sauver button), once. During the first
    ROLL_PROTECTION_SECONDS only the roller can open them, like a rescue."""

    def __init__(self, rolled: list[RolledAnimal], species: list[Animal], guild_id: int, roller: discord.abc.User):
        super().__init__(timeout=ROLL_TIMEOUT_SECONDS)
        self.rolled = rolled
        self.species = species
        self.guild_id = guild_id
        self.roller = roller
        self.protected_until = int(time.time()) + ROLL_PROTECTION_SECONDS
        self.message: discord.Message | None = None
        for index, roll in enumerate(rolled):
            button = discord.ui.Button(
                label=f"{index + 1}. {roll.animal.name}"[:80],
                style=discord.ButtonStyle.primary,
                row=index // 5,
            )
            button.callback = self._opener(index, button)
            self.add_item(button)

    def _opener(self, index: int, button: discord.ui.Button):
        kind = worlds.KINDS[self.rolled[index].animal.world]

        async def callback(interaction: discord.Interaction):
            is_roller = interaction.user.id == self.roller.id
            if not is_roller and time.time() < self.protected_until:
                await interaction.response.send_message(
                    f"Ces {kind.many} sont réservé{kind.e}s à {self.roller.mention} pour l'instant. "
                    f"Tu pourras les voir <t:{self.protected_until}:R>.",
                    ephemeral=True,
                )
                return
            # Disabled before any await: one card per animal, so one rescue.
            if button.disabled:
                await interaction.response.send_message(f"{worlds.capital(kind.this)} est déjà affiché{kind.e} !", ephemeral=True)
                return
            button.disabled = True
            button.style = discord.ButtonStyle.secondary
            roll = self.rolled[index]
            view = RescueView(roll.animal, self.guild_id, roll.appeal, self.roller.id, protected=is_roller)
            # Wishers were notified with the table: name them, don't ping again.
            lines = [*_bonus_lines(roll), *_wish_lines(roll, self.roller.id, view.protected_until).lines]
            lines.append(f"-# Roll {index + 1}/{len(self.rolled)} de {self.roller.mention} · +{roll.points} {currency(roll.animal.world)}")
            await interaction.response.send_message(
                "\n".join(lines),
                embed=roll_embed(roll, self.species),
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.message = await interaction.original_response()
            if self.message is not None:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass

        return callback

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


PAGE_SIZE = 20
# Embed descriptions cap at 4096 chars; a page also ends before this many.
PAGE_CHARS = 4000
# Embed field values cap at 1024 chars.
FIELD_CHARS = 1024
# Copies of one animal whose appeal /reserve lists; the rest are just counted.
MAX_COPIES_SHOWN = 5
# Rarest first in listings.
RARITY_ORDER = {tier: i for i, tier in enumerate(reversed(RARITY_ODDS))}


def paginate(title: str, lines: list[str], color: discord.Color) -> list[discord.Embed]:
    # PAGE_SIZE lines a page, fewer when long lines (an animal with many
    # rescuers) would pass the 4096-char cap of an embed description.
    chunks: list[list[str]] = [[]]
    size = 0
    for line in lines:
        if chunks[-1] and (len(chunks[-1]) >= PAGE_SIZE or size + len(line) + 1 > PAGE_CHARS):
            chunks.append([])
            size = 0
        chunks[-1].append(line)
        size += len(line) + 1
    return _pages(title, chunks, color)


def find_group(text: str, world: int) -> "Collection | milestones.Milestone | None":
    """The collection or milestone of `world` named `text` (accent- and
    case-insensitive). A collection wins over a milestone of the same name."""
    needle = _fold(text)
    groups = [*collections_of(world), *milestones.milestones_of(world)]
    return next((g for g in groups if _fold(g.label) == needle), None)


def no_group(text: str, world: int) -> str:
    """What to answer when find_group finds nothing (world 2 has no collection)."""
    return f"{'Aucune collection ni aucun' if collections_of(world) else 'Aucun'} milestone ne s'appelle « {text} »."


async def context_world(guild: discord.Guild | None, user: discord.abc.User) -> int:
    """The world a command's invoker is in (world 1 outside a guild)."""
    return await worlds.player_world(guild.id, user.id) if guild is not None else 1


async def group_choices(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """Autocomplete over the invoker's world's collections then milestones
    (badge before the latter)."""
    world = await context_world(interaction.guild, interaction.user)
    needle = _fold(current)
    choices = [
        app_commands.Choice(name=c.label, value=c.label) for c in collections_of(world) if needle in _fold(c.label)
    ]
    world_milestones = milestones.milestones_of(world)
    choices += [
        app_commands.Choice(name=f"{m.badge} {m.label} (milestone)", value=m.label)
        for m in world_milestones
        if needle in _fold(m.label)
    ]
    # Discord caps autocomplete at 25 choices: keep milestones in when typing nothing.
    if len(choices) > 25:
        choices = choices[: 25 - len(world_milestones)] + choices[-len(world_milestones):]
    return choices


def _field_chunks(names: list[str]) -> list[str]:
    """Comma-joined names split into embed-field-sized values."""
    chunks = [""]
    for name in names:
        piece = name if not chunks[-1] else f", {name}"
        if len(chunks[-1]) + len(piece) > FIELD_CHARS:
            chunks.append(name)
        else:
            chunks[-1] += piece
    return chunks


def paginate_sections(
    title: str, sections: list[tuple[str, list[str]]], color: discord.Color, page_size: int = PAGE_SIZE
) -> list[discord.Embed]:
    """Like paginate, with a header line before each section. A section
    cut by a page break gets its header again, marked "(suite)", at the top
    of the next page. Headers count toward `page_size`, and a page also ends
    before PAGE_CHARS."""
    chunks: list[list[str]] = [[]]
    for header, lines in sections:
        for i, line in enumerate(lines):
            added = [header, line] if i == 0 else [line]
            full = len(chunks[-1]) + len(added) > page_size
            if chunks[-1] and (full or sum(len(x) + 1 for x in (*chunks[-1], *added)) > PAGE_CHARS):
                chunks.append([])
            if i == 0:
                chunks[-1].append(header)
            elif not chunks[-1]:
                chunks[-1].append(f"{header} (suite)")
            chunks[-1].append(line)
    return _pages(title, chunks, color)


def _pages(title: str, chunks: list[list[str]], color: discord.Color) -> list[discord.Embed]:
    pages = []
    for number, chunk in enumerate(chunks, 1):
        embed = discord.Embed(title=title, description="\n".join(chunk), color=color)
        if len(chunks) > 1:
            embed.set_footer(text=f"Page {number}/{len(chunks)}")
        pages.append(embed)
    return pages


class PaginatorView(discord.ui.View):
    def __init__(self, pages: list[discord.Embed], owner_id: int):
        super().__init__(timeout=180)
        self.pages = pages
        self.owner_id = owner_id
        self.index = 0
        self.message: discord.Message | None = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.first.disabled = self.previous.disabled = self.index == 0
        self.last.disabled = self.next.disabled = self.index == len(self.pages) - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # With a prefix command the message is public: don't let others flip it.
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Lance la commande toi-même pour feuilleter !", ephemeral=True)
            return False
        return True

    async def _show(self, interaction: discord.Interaction, index: int) -> None:
        self.index = index % len(self.pages)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary)
    async def first(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, 0)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.primary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, self.index - 1)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.primary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, self.index + 1)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary)
    async def last(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, len(self.pages) - 1)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


async def send_pages(
    ctx: commands.Context, pages: list[discord.Embed], *, content: str | None = None, ephemeral: bool = False
) -> None:
    if len(pages) == 1:
        await ctx.send(content, embed=pages[0], ephemeral=ephemeral)
        return
    view = PaginatorView(pages, ctx.author.id)
    view.message = await ctx.send(content, embed=pages[0], view=view, ephemeral=ephemeral)


class AnimalsView(PaginatorView):
    """/animals paginator with a button switching between the compact list
    and one card per animal (photo, collections, rescuers). Switching keeps
    the place: the first animal of the current list page, or the list page
    holding the current card."""

    def __init__(self, list_pages: list[discord.Embed], cards: list[discord.Embed], owner_id: int):
        self.list_pages = list_pages
        self.cards = cards
        super().__init__(list_pages, owner_id)

    @discord.ui.button(label="Fiches", emoji="🖼️", style=discord.ButtonStyle.success)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.pages is self.list_pages:
            self.pages, index = self.cards, self.index * PAGE_SIZE
            button.label, button.emoji = "Liste", "📋"
        else:
            self.pages, index = self.list_pages, self.index // PAGE_SIZE
            button.label, button.emoji = "Fiches", "🖼️"
        await self._show(interaction, index)


def _parse_animals_filter(text: str) -> tuple[str | None, str | None]:
    """(rarity key, group text) from "!animals" arguments: an optional rarity
    (label or key, "peu commun" is two words) first, then a group. Anything
    that doesn't start with a rarity is taken as a group name."""
    words = text.split()
    for size in (2, 1):
        head = _fold(" ".join(words[:size]))
        labels = {t: {t, *(_fold(rarity_label(t, world)) for world in dinosaurs.WORDS)} for t in RARITY_ODDS}
        tier = next((t for t in RARITY_ODDS if head in labels[t]), None)
        if tier is not None and len(words) >= size:
            return tier, " ".join(words[size:]) or None
    return None, text or None


def reserve_pages(
    rows: list[tuple[Animal, Rescue]], member: discord.abc.User, title: str | None = None
) -> list[discord.Embed]:
    """/reserve's pages for `member`'s rescues (sorted by rescue date).
    Shared with /profile's "Réserve" tab and /doubles (with its own title)."""
    # One section per rarity, rarest first; in each, one line per species,
    # best appeal first (then by first rescue: rows come sorted by date
    # and the sorts are stable). Each line has its first rescue date, each
    # copy's appeal (best first), and 🔺 (the shop's totem icon) before
    # the name if a copy is a totem, 🧭 if one is on an adventure.
    copies: dict[int, tuple[Animal, list[Rescue]]] = {}
    world = rows[0][0].world if rows else 1  # a reserve is one world's
    for a, rescue in rows:
        copies.setdefault(a.id, (a, []))[1].append(rescue)
    sections: dict[str, list[str]] = {}
    species = sorted(copies.values(), key=lambda c: -max(r.appeal for r in c[1]))
    for a, rescues in sorted(species, key=lambda c: RARITY_ORDER[c[0].rarity]):
        # Stored as naive UTC. A Discord timestamp shows in each viewer's
        # own timezone and date format.
        first = int(rescues[0].rescued_at.replace(tzinfo=timezone.utc).timestamp())
        rescues.sort(key=lambda r: (-r.appeal, -(r.absorbed or 0)))
        shown = " ".join(
            f"{r.appeal}{SIX_STAR if r.appeal > BASE_MAX_APPEAL else '★'}"
            + (f" (rang {rank})" if (rank := rank_of(r, a)) > 1 else "")
            for r in rescues[:MAX_COPIES_SHOWN]
        )
        if len(rescues) > MAX_COPIES_SHOWN:
            shown += f" +{len(rescues) - MAX_COPIES_SHOWN}"
        count = f" ×{len(rescues)}" if len(rescues) > 1 else ""
        marker = "🔺 " if any(r.in_reserve for r in rescues) else "🧭 " if any(is_away(r) for r in rescues) else ""
        # The collections it counts for, rather than the scientific name.
        labels = [c.label for c in collections_of(a.world) if c.includes(a)]
        groups = f" — {', '.join(labels)}" if labels else ""
        sections.setdefault(a.rarity, []).append(
            f"{marker}**{a.name}**{count}{groups} · {shown} · <t:{first}:d>"
        )
    total = len(rows)
    headers = [
        (f"__**{rarity_label(tier, world).capitalize()}**__ ({len(lines)})", lines)
        for tier, lines in sections.items()
    ]
    title = title or f"Réserve de {member.display_name} ({total})"
    pages = paginate_sections(title, headers, discord.Color.green())
    for page in pages:
        # display_avatar: the server avatar, else the account's, else
        # Discord's default one, so it's never missing.
        page.set_thumbnail(url=member.display_avatar.url)
    return pages


class Rolls(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # Wish DMs in flight: asyncio only keeps weak references to tasks.
        self._dm_tasks: set[asyncio.Task] = set()

    # Hybrid commands answer both /rescue and !rescue. With a prefix command,
    # ctx.defer() just shows "typing…" and ephemeral=True is ignored.
    # Hybrid aliases only cover the prefix side: /rc is registered below.
    # The optional group makes it the daily special roll (a shop unlock),
    # among that milestone's animals, from /rc and !rc too. Kept out of /help
    # on purpose (hidden_params).
    @commands.hybrid_command(
        name="rescue",
        aliases=["rc"],
        description="Tire un animal au hasard à sauver !",
        extras={"hidden_params": ["group"]},
    )
    @app_commands.describe(
        count=f"Nombre de rolls d'un coup (1 à {MAX_MULTI_ROLLS})",
        group="Roll spécial : le milestone dans lequel tirer (à débloquer au /shop)",
    )
    async def rescue(
        self,
        ctx: commands.Context,
        count: app_commands.Range[int, 1, MAX_MULTI_ROLLS] | None = None,
        *,
        group: str | None = None,
    ):
        # On the prefix side everything lands in `group` (!rc 5): read the
        # number from it. The slash option is already range-checked.
        if count is None and group is not None and group.strip().isdigit():
            count, group = int(group), None
            if not 1 <= count <= MAX_MULTI_ROLLS:
                await ctx.send(f"Tu peux faire entre 1 et {MAX_MULTI_ROLLS} rolls d'un coup.")
                return
        if group is None:
            # Without a number, the player's /settings decide (in _roll, after the defer).
            await self._roll(ctx, count=count)
            return
        if count is not None and count > 1:
            await ctx.send("Le roll spécial se fait un par un.")
            return
        needle = _fold(group)
        world_milestones = milestones.milestones_of(await context_world(ctx.guild, ctx.author))
        special = next((m for m in world_milestones if _fold(m.label) == needle), None)
        if special is None:
            labels = ", ".join(m.label for m in world_milestones)
            await ctx.send(f"Aucun milestone ne s'appelle « {group} ». Choisis parmi : {labels}.")
            return
        await self._roll(ctx, special)

    @rescue.autocomplete("group")
    async def rescue_group_autocomplete(self, interaction: discord.Interaction, current: str):
        needle = _fold(current)
        return [
            app_commands.Choice(name=m.label, value=m.label)
            for m in milestones.milestones_of(await context_world(interaction.guild, interaction.user))
            if needle in _fold(m.label)
        ][:25]

    async def _roll(
        self, ctx: commands.Context, special: milestones.Milestone | None = None, count: int | None = None,
        *, expected_scope: int | None = None,
    ) -> None:
        """`count` rolls at once: regular ones (/rescue, /rescue 5; None means
        the player's default_rolls setting), or the daily special roll among
        the animals of the `special` milestone (/rescue <groupe>, always one).
        All work the same once the animal is picked: points, wishes, rescue
        button. Several rolls are shown the way the player's multi_display
        setting says (see _post_multi)."""
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        await ctx.defer()

        rolled: list[RolledAnimal] = []
        async with SessionLocal() as session:
            # The player's world (bot/worlds.py) stands in for the guild.
            gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
            if expected_scope is not None and gid != expected_scope:
                return
            world = await worlds.world_of(session, gid)
            prefs = await get_settings(session, ctx.guild.id, ctx.author.id)
            if special is not None:
                count = 1
            elif count is None:
                count = prefs["default_rolls"]
            # Rescued animals stay rollable, and rescuable again.
            animals = list((await session.execute(select(Animal).where(worlds.animals_of(world)))).scalars().all())
            # The zones' bosses (bot/zones.py) are never rolled.
            rollable_animals = [a for a in animals if not a.boss]
            pool = [a for a in rollable_animals if special.includes(a)] if special else rollable_animals
            # The rolls don't change them; read before so the bonus is known.
            species = await rescued_species(session, gid, ctx.author.id)
            reached = milestones.completed(species, animals)
            # The Tyrannosaure only comes once the nine other dinosaurs are owned.
            dinos = await dinosaurs.owned_dino_bonus(session, gid, ctx.author.id)
            pool = dinosaurs.rollable(pool, dinos)
            owned_ids = {a.id for a in species}
            wished_ids = set(
                (
                    await session.execute(
                        select(Wish.animal_id).where(Wish.guild_id == gid, Wish.user_id == ctx.author.id)
                    )
                ).scalars()
            )
            # An empty pool (seed never run) mustn't cost a roll.
            status = None
            consume = consume_special_roll if special else consume_roll

            # Rolls without a dinosaur so far (the pity), and fragments found
            # in this command's rolls (shop), both updated by draw().
            pity = await dino_pity(session, gid, ctx.author.id)
            fossils_found = 0
            dino_level = RARITY_UNLOCK_LEVEL[dinosaurs.DINO_TIER]
            has_dinos = any(a.rarity == dinosaurs.DINO_TIER for a in pool)

            def draw(odds: dict[str, float], pack: bool = False) -> RolledAnimal:
                """One animal, logged and paid, as the roll it was spent on."""
                nonlocal pity, fossils_found
                hunted = status.hunt_animal_id if dinos.hunt else None
                # The pity only counts regular rolls from luck 10.
                counts = has_dinos and special is None and status.luck_level >= dino_level
                forced = counts and pity + 1 >= dinosaurs.DINO_PITY
                if forced:
                    odds = {dinosaurs.DINO_TIER: 1}
                animal = _weighted_pick(pool, odds, hunted)
                # Wishlist boost (shop): a chance to land on one of the
                # roller's wishes of the tier just drawn, if any is in the pool.
                boosted = False
                wished = [a for a in pool if a.rarity == animal.rarity and a.id in wished_ids]
                if wished and random.random() * 100 < WISH_BOOST_CHANCE[status.wish_boost_level]:
                    animal, boosted = random.choice(wished), True
                # Re-roll (shop): an animal already owned may be swapped for
                # another of its tier, within the same pool (so the same
                # milestone for a special roll), again while it lands on owned ones.
                rerolled = []
                chance = REROLL_CHANCE[status.reroll_level]
                # A wished animal is never swapped away: an owned one is wished
                # for a better aura.
                while (
                    chance and animal.id in owned_ids and animal.id not in wished_ids
                    and random.random() * 100 < chance
                ):
                    # Never one already seen in this chain.
                    seen = {animal.id, *(a.id for a in rerolled)}
                    others = [a for a in pool if a.rarity == animal.rarity and a.id not in seen]
                    if not others:
                        break
                    rerolled.append(animal)
                    animal = _weighted_pick(others, {animal.rarity: 1}, hunted)
                # Rolled per roll, not per animal: the same species can come back
                # with a better appeal, which makes rescuing it again worthwhile.
                appeal = roll_appeal(status.appeal_level)
                session.add(
                    Roll(
                        guild_id=gid,
                        user_id=ctx.author.id,
                        animal_id=animal.id,
                        rarity=animal.rarity,
                        appeal=appeal,
                        luck_level=status.luck_level,
                        appeal_level=status.appeal_level,
                        special=special.label if special else None,
                    )
                )
                # Every roll pays its rarity's points, in the same transaction
                # as the roll it was spent on (added by the caller). A re-roll
                # chain pays each animal of it: they're all of the same tier.
                points = milestone_points(RARITY_POINTS[animal.rarity], len(reached)) * (1 + len(rerolled))
                if animal.rarity == dinosaurs.DINO_TIER:
                    pity = 0
                elif counts:
                    pity += 1
                # Fragments in rolls (shop), from luck 10 like the dinosaurs.
                found = 0
                if status.luck_level >= dino_level and random.random() * 100 < FOSSIL_ROLL_CHANCE[status.fossil_roll_level]:
                    fossils_found += 1
                    found = status.fossils + fossils_found
                return RolledAnimal(
                    animal, appeal, points, pack=pack, rerolled=rerolled, wish_boosted=boosted,
                    pity=forced, fossils_after=found,
                )

            for _ in range(count if pool else 0):
                # Stops at the first refusal: as many rolls as are left.
                current = await consume(session, gid, ctx.author.id)
                if current is None:
                    break
                status = current
                # The special roll draws among the milestone's tiers from rare
                # up, boosted (special_odds); locked tiers stay locked. A
                # milestone with nothing that high falls back on the luck odds.
                odds = rarity_odds(status.luck_level)
                if special is not None:
                    boosted = special_odds(status.luck_level)
                    if any(a.rarity in boosted for a in pool):
                        odds = boosted
                rolled.append(draw(odds))
                rolled[-1].rolls_left, rolled[-1].bonus_rolls = status.rolls_left, status.bonus_rolls
            # Théropodes 3/3: a full multi-roll brings a free 6th animal, rare or better.
            if dinos.pack and special is None and count == MAX_MULTI_ROLLS and len(rolled) == count:
                floor = list(RARITY_ODDS).index(dinosaurs.PACK_MIN_RARITY)
                odds = {t: p for t, p in rarity_odds(status.luck_level).items() if list(RARITY_ODDS).index(t) >= floor}
                rolled.append(draw(odds, pack=True))
                rolled[-1].rolls_left, rolled[-1].bonus_rolls = status.rolls_left, status.bonus_rolls
            for roll in rolled:
                await add_points(session, gid, ctx.author.id, roll.points)
            if fossils_found:
                await add_fossils(session, gid, ctx.author.id, fossils_found)
            await session.commit()
            for roll in rolled:
                # The roller's own copies of this animal, best appeal first.
                roll.owned = list(
                    (
                        await session.execute(
                            select(Rescue.appeal)
                            .where(
                                Rescue.guild_id == gid,
                                Rescue.user_id == ctx.author.id,
                                Rescue.animal_id == roll.animal.id,
                            )
                            .order_by(Rescue.appeal.desc())
                        )
                    ).scalars()
                )
                if roll.owned:
                    roll.rank = await roller_rank(session, gid, ctx.author.id, roll.animal)
                roll.wishers = list(
                    (
                        await session.execute(
                            select(Wish.user_id).where(
                                Wish.guild_id == gid, Wish.animal_id == roll.animal.id
                            )
                        )
                    ).scalars()
                )
                roll.collection_wishers = await _collection_wishers(session, gid, roll.animal)
            # How each wisher wants to hear about it (ping, private message, nothing).
            wisher_prefs = await settings_of(
                session, ctx.guild.id, {u for r in rolled for u in [*r.wishers, *r.collection_wishers]}
            )

        if not pool:
            await ctx.send(f"Il n'y a encore {worlds.kind_in(gid).none} ! Lance `python -m bot.seed`.")
            return
        if status is None and special is not None:
            async with SessionLocal() as session:
                unlocked = (await get_status(session, gid, ctx.author.id)).special_roll
            if unlocked:
                await ctx.send(
                    f"Tu as déjà utilisé tes rolls spéciaux ! Ils reviennent à midi et à minuit, "
                    f"dans {format_wait(seconds_until_special_reset())}."
                )
            else:
                await ctx.send("Débloque d'abord le roll spécial dans le `/shop`.")
            return
        if status is None:
            await ctx.send(
                f"Tu n'as plus de rolls ! Ils reviennent dans {format_wait(seconds_until_reset())}.",
            )
            return

        total = sum(r.points for r in rolled)
        if special is not None:
            counters = (
                f"-# Roll spécial · {special.badge} {special.label} · +{format_number(total)} {currency_in(gid)}"
                # Rolls given by /admin can top the shop level: never "3/1".
                f" · {status.special_rolls_left}/{max(status.special_roll, status.special_rolls_left)} rolls spéciaux restants"
            )
        else:
            counters = f"-# +{format_number(total)} {currency_in(gid)} · {status.rolls_left}/{status.max_rolls} rolls restants"
            if status.bonus_rolls:
                counters += f" (+{status.bonus_rolls} bonus)"
        def claims_text(status) -> str:
            text = f"{status.claims}/{status.max_claims} claims"
            return text + (f" (+{status.bonus_claims} bonus)" if status.bonus_claims else "")

        if len(rolled) == 1:
            counters += f" · {claims_text(status)}"
            roll = rolled[0]
            view = RescueView(roll.animal, gid, roll.appeal, ctx.author.id)
            notices = _wish_lines(roll, ctx.author.id, view.protected_until, wisher_prefs)
            view.message = await ctx.send(
                "\n".join([*_bonus_lines(roll), *notices.lines, counters]),
                embed=roll_embed(roll, species),
                view=view,
                allowed_mentions=_mentions(notices.pinged),
            )
            self._send_wish_dms(ctx, roll, notices, view.message, view.protected_until)
            return

        if prefs["multi_display"] == "table":
            view = MultiRollView(rolled, species, gid, ctx.author)
            line = f"-# Roll de {ctx.author.mention} · +{format_number(total)} {currency_in(gid)} · {status.rolls_left}/{status.max_rolls} rolls restants"
            if status.bonus_rolls:
                line += f" (+{status.bonus_rolls} bonus)"
            line += f" · {claims_text(status)}"
            if len(rolled) < count:
                line += f" · plus assez de rolls : {len(rolled)} sur {count}"
            # Wishers are notified here, once per animal; the cards opened
            # from the buttons name them without pinging again.
            content, pinged, all_notices = [], [], []
            for index, roll in enumerate(rolled, 1):
                notices = _wish_lines(roll, ctx.author.id, view.protected_until, wisher_prefs)
                all_notices.append(notices)
                content += [f"**{index}.** {text}" for text in notices.lines]
                pinged += [u for u in notices.pinged if u not in pinged]
            view.message = await ctx.send(
                "\n".join([*content, line]),
                embed=multi_roll_embed(rolled, ctx.author),
                view=view,
                allowed_mentions=_mentions(pinged),
            )
            for roll, notices in zip(rolled, all_notices):
                self._send_wish_dms(ctx, roll, notices, view.message, view.protected_until)
            return

        # One card per animal, one after the other (compact unless the player
        # chose full cards), each with its own rescue button and wish
        # notices, whose roll it is, its berries, the rolls left after it and
        # the roller's claims (read again for each card: they may rescue
        # while the next ones are being posted).
        compact = prefs["multi_display"] != "full"
        for index, roll in enumerate(rolled, 1):
            view = RescueView(roll.animal, gid, roll.appeal, ctx.author.id)
            notices = _wish_lines(roll, ctx.author.id, view.protected_until, wisher_prefs)
            async with SessionLocal() as session:
                claims = claims_text(await get_status(session, gid, ctx.author.id))
            rolls = f"{roll.rolls_left}/{status.max_rolls} rolls restants"
            if roll.bonus_rolls:
                rolls += f" (+{roll.bonus_rolls} bonus)"
            line = f"-# Roll de {ctx.author.mention} · +{roll.points} {currency(roll.animal.world)} · {rolls} · {claims}"
            if roll.pack:
                line += " · 🐺 chasse en meute (gratuit)"
            if index == len(rolled) and len(rolled) < count:
                line += f" · plus assez de rolls : {len(rolled)} sur {count}"
            # Only the first card answers the command: with /rc, the next ones
            # sent as follow-ups would each repeat "X used /rc" above them.
            send = ctx.send if index == 1 else ctx.channel.send
            view.message = await send(
                "\n".join([*_bonus_lines(roll), *notices.lines, line]),
                embed=roll_embed(roll, species, compact=compact),
                view=view,
                allowed_mentions=_mentions(notices.pinged),
            )
            self._send_wish_dms(ctx, roll, notices, view.message, view.protected_until)

    def _send_wish_dms(
        self, ctx: commands.Context, roll: RolledAnimal, notices: WishNotices, message: discord.Message, protected_until: int
    ) -> None:
        """Private messages to the wishers who chose them in /settings, sent
        in the background so the next cards don't wait for them."""
        for user_id, kind in notices.dms.items():
            if kind == "wish":
                text = f"⭐ **{roll.animal.name}**, de ta wishlist, "
            else:
                text = (
                    f"📚 **{roll.animal.name}**, qui manque à ta collection "
                    f"{', '.join(roll.collection_wishers[user_id])}, "
                )
            text += (
                f"vient d'être roll par **{ctx.author.display_name}** sur **{ctx.guild.name}** "
                f"({rarity_initials(roll.animal)}, {format_appeal(roll.appeal)}) !"
            )
            if protected_until > time.time():
                text += f" Sauvetage possible <t:{protected_until}:R>."
            text += f"\n{message.jump_url}\n-# Modifiable avec `/settings` sur le serveur."
            task = asyncio.create_task(self._dm(user_id, text))
            self._dm_tasks.add(task)
            task.add_done_callback(self._dm_tasks.discard)

    async def _dm(self, user_id: int, text: str) -> None:
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(text)
        except discord.HTTPException:
            # Private messages closed, or the user is gone: nothing to do.
            pass

    @app_commands.command(
        name="rc", description="Raccourci pour /rescue.", extras={"hidden_params": ["group"]}
    )
    @app_commands.describe(
        count=f"Nombre de rolls d'un coup (1 à {MAX_MULTI_ROLLS})",
        group="Roll spécial : le milestone dans lequel tirer (à débloquer au /shop)",
    )
    async def rc(
        self,
        interaction: discord.Interaction,
        count: app_commands.Range[int, 1, MAX_MULTI_ROLLS] | None = None,
        group: str | None = None,
    ):
        ctx = await commands.Context.from_interaction(interaction)
        await self.rescue.callback(self, ctx, count, group=group)

    @rc.autocomplete("group")
    async def rc_group_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self.rescue_group_autocomplete(interaction, current)

    @commands.hybrid_command(name="reserve", description="Affiche ta réserve (ou celle d'un joueur) : les animaux sauvés.")
    @app_commands.describe(member="Le joueur dont voir la réserve (toi par défaut)")
    async def reserve(self, ctx: commands.Context, member: discord.Member | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        target = member or ctx.author
        await ctx.defer()
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)

        async with SessionLocal() as session:
            stmt = (
                select(Animal, Rescue)
                .join(Rescue, Rescue.animal_id == Animal.id)
                .where(
                    Rescue.guild_id == gid,
                    Rescue.user_id == target.id,
                )
                .order_by(Rescue.rescued_at)
            )
            rows = (await session.execute(stmt)).all()

        if not rows:
            if target == ctx.author:
                await ctx.send(f"Tu n'as encore sauvé {worlds.kind_in(gid).none} ! Essaie `/rescue`.")
            else:
                await ctx.send(
                    f"{target.mention} n'a encore sauvé {worlds.kind_in(gid).none}.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return

        pages = reserve_pages(rows, target)
        await send_pages(ctx, pages)

    @commands.hybrid_command(name="doubles", description="Affiche tes doublons (ou ceux d'un joueur) : les espèces en plusieurs exemplaires.")
    @app_commands.describe(member="Le joueur dont voir les doublons (toi par défaut)")
    async def doubles(self, ctx: commands.Context, member: discord.Member | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        target = member or ctx.author
        await ctx.defer()
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)

        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(Animal, Rescue)
                    .join(Rescue, Rescue.animal_id == Animal.id)
                    .where(Rescue.guild_id == gid, Rescue.user_id == target.id)
                    .order_by(Rescue.rescued_at)
                )
            ).all()
        counts: dict[int, int] = {}
        for animal, _ in rows:
            counts[animal.id] = counts.get(animal.id, 0) + 1
        rows = [(a, r) for a, r in rows if counts[a.id] > 1]

        if not rows:
            who = "Tu n'as" if target == ctx.author else f"{target.mention} n'a"
            await ctx.send(f"{who} aucun doublon pour l'instant.", allowed_mentions=discord.AllowedMentions.none())
            return
        species = len({a.id for a, _ in rows})
        spare = len(rows) - species
        title = f"Doublons de {target.display_name} ({species} espèces, {spare} en trop)"
        await send_pages(ctx, reserve_pages(rows, target, title))

    @commands.hybrid_command(name="animals", description="Liste tous les animaux, des plus communs aux plus rares.")
    @app_commands.describe(
        rarity="N'afficher qu'une rareté",
        member="N'afficher que les animaux sauvés par ce joueur",
        group="N'afficher qu'une collection ou un milestone",
    )
    @app_commands.choices(rarity=[app_commands.Choice(name=RARITY_LABEL[t].capitalize(), value=t) for t in RARITY_ODDS])
    async def animals(
        self,
        ctx: commands.Context,
        rarity: str | None = None,
        member: discord.Member | None = None,
        *,
        group: str | None = None,
    ):
        if ctx.interaction is None:
            # Typed by hand ("!animals @Bob peu commun félidés"): the words
            # don't split cleanly into the parameters, so parse the whole text,
            # mentions apart (the converter misses one typed before a rarity).
            text = " ".join(filter(None, [rarity, group]))
            if member is None and ctx.message.mentions:
                member = ctx.message.mentions[0]
            text = re.sub(r"<@!?\d+>", "", text).strip()
            rarity, group = _parse_animals_filter(text)
        elif rarity is not None and rarity not in RARITY_ODDS:
            rarity = ""  # can't happen with the choices, but don't trust it
        if rarity == "":
            labels = ", ".join(RARITY_LABEL.values())
            await ctx.send(f"Rareté inconnue. Choisis parmi : {labels}.")
            return
        collection = None
        if group:
            world = await context_world(ctx.guild, ctx.author)
            collection = find_group(group, world)
            if collection is None:
                await ctx.send(no_group(group, world))
                return
        if member is not None and ctx.guild is None:
            await ctx.send("Le filtre par joueur ne marche que dans un serveur.")
            return
        await self.send_animal_list(ctx, rarity, collection, member=member)

    @commands.hybrid_command(
        name="missing",
        description="Les animaux qu'il te manque, dans une rareté, une collection ou un milestone.",
    )
    @app_commands.describe(
        rarity="N'afficher qu'une rareté",
        group="N'afficher qu'une collection ou un milestone",
        member="Voir ce qu'il manque à ce joueur plutôt qu'à toi",
    )
    @app_commands.choices(rarity=[app_commands.Choice(name=RARITY_LABEL[t].capitalize(), value=t) for t in RARITY_ODDS])
    async def missing(
        self,
        ctx: commands.Context,
        rarity: str | None = None,
        member: discord.Member | None = None,
        *,
        group: str | None = None,
    ):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        if ctx.interaction is None:
            # "!missing @Bob rare félidés": parsed like !animals.
            text = " ".join(filter(None, [rarity, group]))
            if member is None and ctx.message.mentions:
                member = ctx.message.mentions[0]
            text = re.sub(r"<@!?\d+>", "", text).strip()
            rarity, group = _parse_animals_filter(text)
        elif rarity is not None and rarity not in RARITY_ODDS:
            rarity = ""
        if rarity == "":
            labels = ", ".join(RARITY_LABEL.values())
            await ctx.send(f"Rareté inconnue. Choisis parmi : {labels}.")
            return
        collection = None
        if group:
            world = await context_world(ctx.guild, ctx.author)
            collection = find_group(group, world)
            if collection is None:
                await ctx.send(no_group(group, world))
                return
        # Who owns each missing animal stays on the lines: who to trade with.
        await self.send_animal_list(ctx, rarity, collection, member=member or ctx.author, missing=True)

    @missing.autocomplete("group")
    async def missing_group_autocomplete(self, interaction: discord.Interaction, current: str):
        return await group_choices(interaction, current)

    async def send_animal_list(
        self,
        ctx: commands.Context,
        rarity: str | None,
        collection: Collection | milestones.Milestone | None,
        *,
        member: discord.abc.User | None = None,
        missing: bool = False,
        content: str | None = None,
    ) -> None:
        """The /animals list (and its cards), filtered by rarity, collection
        (or milestone group: both have a label and `includes`) and/or the
        player who rescued them (or, with `missing`, those `member` lacks:
        /missing). Shared with /collections <groupe> and
        /milestones <groupe>; `content` goes above."""
        # The caller may have deferred already, and deferring twice raises.
        if ctx.interaction is None or not ctx.interaction.response.is_done():
            await ctx.defer()
        async with SessionLocal() as session:
            # The invoker's world (bot/worlds.py): its animals and players. Out
            # of a server, world 1.
            gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id) if ctx.guild else None
            world = await worlds.world_of(session, gid) if gid else 1
            stmt = select(Animal).where(worlds.animals_of(world))
            if missing:
                stmt = stmt.where(~Animal.boss)
            if rarity is not None:
                stmt = stmt.where(Animal.rarity == rarity, ~Animal.boss)
            animals = list((await session.execute(stmt)).scalars().all())
            if collection is not None:
                animals = [a for a in animals if collection.includes(a)]
            owners: dict[int, list[int]] = {}
            # The invoker's species, for collection progress on the cards.
            species = None
            if ctx.guild is not None:
                species = await rescued_species(session, gid, ctx.author.id)
                rescues = await session.execute(
                    select(Rescue.animal_id, Rescue.user_id)
                    .where(Rescue.guild_id == gid)
                    .distinct()
                )
                for animal_id, user_id in rescues.all():
                    owners.setdefault(animal_id, []).append(user_id)
        if member is not None:
            animals = [a for a in animals if (member.id in owners.get(a.id, [])) != missing]

        # Most common first, names A→Z within a rarity.
        animals.sort(key=lambda a: (-RARITY_ORDER[a.rarity], _fold(a.name)))
        lines = []
        for a in animals:
            line = f"**{a.name}** — *{species_of(a)}* ({label_of(a)})"
            if a.id in owners:
                # Mentions inside embeds render as names but never ping.
                # Everyone is listed; paginate shortens pages with long lines.
                line += " · 🏠 " + ", ".join(f"<@{u}>" for u in owners[a.id])
            lines.append(line)

        kind = worlds.KINDS[world]
        agree = kind.e  # with "créatures", not with the signs
        title = collection.label if collection else worlds.capital(kind.many)
        if rarity is not None:
            tier = rarity_label(rarity, world)
            if world == bestiary.WORLD and rarity == dinosaurs.DINO_TIER:
                title = "Signes du zodiaque" if collection is None else f"{title} · zodiaque"
                agree = ""
            else:
                tier += kind.e if tier.endswith("commun") else ""
                title += f" {tier}s" if collection is None else f" · {tier}s"
        title += f" ({len(animals)})"
        if member is not None and missing:
            title = f"Il manque à {member.display_name} · {title}"
        elif member is not None:
            title += f" · sauvé{agree}s par {member.display_name}"
        elif ctx.guild is not None:
            saved = sum(a.id in owners for a in animals)
            title += f" · {saved} sauvé{agree}{'s' * (saved > 1)} ici"
        color = color_of(animals[0]) if rarity and animals else discord.Color.green()
        if not animals:
            if missing:
                lines = ["Rien ne manque ici, bravo ! 🎉"]
            await send_pages(ctx, paginate(title, lines, color), content=content)
            return

        # One card per animal, in the list's order, for the "Fiches" button.
        cards = []
        for number, a in enumerate(animals, 1):
            card = animal_embed(a, full=False)
            badge = animal_badge(a)
            if badge:
                card.title = f"{badge} {card.title}"
            add_collections_field(card, a, species)
            rescuers = owners.get(a.id)
            if rescuers:
                for i, names in enumerate(_field_chunks([f"<@{u}>" for u in rescuers])):
                    card.add_field(name=f"🏠 Sauvé{kind.e} par" + (" (suite)" if i else ""), value=names, inline=False)
            footer = [f"Fiche {number}/{len(animals)}", credit_of(a)]
            card.set_footer(text=" · ".join(filter(None, footer)))
            cards.append(card)
        list_pages = paginate(title, lines, color)
        view = AnimalsView(list_pages, cards, ctx.author.id)
        view.message = await ctx.send(content, embed=list_pages[0], view=view)

    @animals.autocomplete("group")
    async def animals_group_autocomplete(self, interaction: discord.Interaction, current: str):
        return await group_choices(interaction, current)

    @commands.hybrid_command(name="info", description="Affiche la fiche complète d'un animal.")
    @app_commands.describe(animal="L'animal à rechercher")
    async def info(self, ctx: commands.Context, *, animal: str):
        # The "*" makes "!info Panda roux" take the whole rest of the message.
        await ctx.defer()
        async with SessionLocal() as session:
            gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id) if ctx.guild else None
            world = await worlds.world_of(session, gid) if gid else 1
            animals = (await session.execute(select(Animal).where(worlds.animals_of(world)))).scalars().all()
            # The invoker's progress in each collection, like on a roll.
            species = None
            # Autocomplete sends the exact name, but "!info panda roux" is typed
            # by hand, so match case- and accent-insensitively.
            needle = _fold(animal)
            found = next((a for a in animals if _fold(a.name) == needle), None)
            copies: list[tuple[int, bool]] = []
            stat_copies: list[Rescue] = []
            rank_plan = None
            if ctx.guild is not None:
                species = await rescued_species(session, gid, ctx.author.id)
                if found is not None:
                    # The invoker's copies: (appeal, is a totem, or away).
                    copies = list(
                        (
                            await session.execute(
                                select(Rescue.appeal, Rescue.in_reserve if world == 1 else Rescue.away_until > int(time.time())).where(
                                    Rescue.guild_id == gid,
                                    Rescue.user_id == ctx.author.id,
                                    Rescue.animal_id == found.id,
                                )
                            )
                        ).tuples()
                    )
                    rank_plan = await roller_rank(session, gid, ctx.author.id, found)
                    if has_stats(world):
                        stat_copies = list(
                            (
                                await session.execute(
                                    select(Rescue).where(
                                        Rescue.guild_id == gid,
                                        Rescue.user_id == ctx.author.id,
                                        Rescue.animal_id == found.id,
                                    )
                                )
                            ).scalars()
                        )

        if found is None:
            await ctx.send(f"{worlds.capital(worlds.KINDS[world].none)} ne s'appelle « {animal} ».")
            return
        embed = animal_embed(found, full=True)
        add_collections_field(embed, found, species)
        if ctx.guild is not None:
            add_copies_field(embed, found, copies)
        if has_stats(found.world) and gid is not None:
            add_stats_field(embed, found, stat_copies)
            summary = animal_embed(found, full=False)
            if len(summary.description or "") > 550:
                summary.description = summary.description[:549] + "…"
            if found.image_url:
                summary.set_image(url=None)
                summary.set_thumbnail(url=found.image_url)
            profile = profile_of(found)
            lines = [f"{profile.emoji} {profile.label}"]
            ranked = sorted(stat_copies, key=lambda r: power(r, found), reverse=True)
            if ability := bestiary.ability_of(found):  # as the best copy's rank makes it
                lines.append(bestiary.ability_text(ability, ability_level(ranked[0], found) if ranked else 0))
            lines.append(f"{len(copies)} exemplaire(s) dans ta réserve")
            if ranked:
                lines.append(f"Meilleur : {format_appeal(ranked[0].appeal)} · {power_emoji()} {power(ranked[0], found)}")
            if rank_plan:
                lines.append(progress_text(rank_plan))
            if found.boss:
                lines.append("Boss d'une zone : ne se roll pas.")
            summary.add_field(name="Combat", value="\n".join(lines), inline=False)
            view = DetailView(ctx.author.id, gid, summary, embed)
            view.message = await ctx.send(embed=summary, view=view)
            return
        await ctx.send(embed=embed)

    @info.autocomplete("animal")
    async def info_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        async with SessionLocal() as session:
            world = 1
            if interaction.guild is not None:
                gid = await worlds.player_scope(session, interaction.guild.id, interaction.user.id)
                world = await worlds.world_of(session, gid)
            names = (
                await session.execute(select(Animal.name).where(worlds.animals_of(world)).order_by(Animal.name))
            ).scalars().all()
        needle = _fold(current)
        # Discord caps autocomplete at 25 choices.
        return [app_commands.Choice(name=n, value=n) for n in names if needle in _fold(n)][:25]


async def setup(bot: commands.Bot):
    await bot.add_cog(Rolls(bot))
