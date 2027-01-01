"""Adventures, what world 2 has in place of world 1's totems: the player sends
a group of creatures to one of the lands for some hours, and at the return an
event asks them to play it safe or to try for more. Sometimes the group meets
a creature of that land, to rescue with a claim. `!adventure` and `!camp`
(bot/cogs/camp.py) show it.

One adventure at a time, with as many creatures as the player has team places,
the team's included: a team can't fight while one of its members is away
(`away_team`). Everything the return holds (loot, event, encounter) is settled
at the departure, so nothing done meanwhile changes it and looking twice draws
nothing again. A copy is away while its `Rescue.away_until` is in the future:
it can't be traded nor sacrificed, and needs nothing to be free again.

Every change goes through `teams.lock`, like the team's: commit or roll back
before sending anything to Discord."""

import math
import random
import time
from dataclasses import dataclass

from sqlalchemy import select, update

from . import teams, zones
from .bestiary import HABITATS, ZONES
from .economy import APPEAL, add_points, completed_milestones, get_status, milestone_bonus, reserve_income
from .models import Adventure, Animal, Rescue
from .stats import power, rank_of

# Runes an hour by rarity, times the aura's multiplier (economy.APPEAL). A
# quarter under the totems' rates, as the bonuses below add up to more than
# that. With the mastery and the milestones, a very active player earns in the
# long run what they do in world 1 (simulated: 15 900 an hour after 49 days
# and 23 800 after 90, against 15 500 and 24 100).
RATES = {"common": 2, "uncommon": 4, "rare": 7, "epic": 11, "legendary": 18, "mythic": 45, "dinosaur": 110}
HOME_BONUS = 40  # % more for a creature sent to its own land
LAND_BONUS = 3  # % more for each land after the first
# Mastery, in thousandths of the loot for each rank gained by a creature (its
# best copy counts, bot/ranks.py): it grows slowly and multiplies with the
# milestones, as world 1's collections do.
MASTERY = 5
DURATIONS = {4: 10, 8: 5, 12: 0}  # hours: % more an hour, for those who come back often
# The group's power (stats.power) for even chances, by land: what a group is
# worth when the player reaches it, and a bit more.
ADVISED = (200, 350, 700, 1200, 1800, 2300, 3000)

SAFE_BONUS, RISKY_BONUS = 10, 20  # % more loot; a failed attempt gives none
EVEN_CHANCE, MIN_CHANCE, MAX_CHANCE = 50, 20, 85
DIFFICULTIES = {20: "facile", 0: "normal", -20: "dangereux"}  # points of chance
ENCOUNTERS = {4: 15, 8: 30, 12: 45}  # % chance to meet a creature, by duration

assert len(ADVISED) == len(HABITATS)
assert [z.name for z in zones.ZONES] == [ZONES[key].label for key in HABITATS]


@dataclass(frozen=True)
class Tale:
    """An event: `hero` is a creature of the group. No text may agree with it,
    since nothing tells a creature's gender."""
    text: str
    safe: str  # the careful choice's button
    risky: str
    won: str
    lost: str


TALES = {
    "foret": (
        Tale("{hero} s'arrête : un vieux chêne murmure ton nom. Entre ses racines, quelque chose luit.",
             "Fouiller autour", "Chercher sous les racines",
             "Le chêne laisse faire, et donne même un peu plus.",
             "Les racines se referment d'un coup. Tout le monde recule, sans rien de plus."),
        Tale("Des lucioles dessinent un chemin que personne n'avait vu. {hero} veut les suivre.",
             "Rester sur le sentier", "Suivre les lucioles",
             "Elles mènent à une clairière couverte de runes.", "Elles tournent en rond, puis s'éteignent."),
        Tale("Un nid abandonné, tout en haut d'un pin. {hero} jure y avoir vu un reflet.",
             "Fouiller au pied de l'arbre", "Grimper jusqu'au nid",
             "Une pie y gardait son trésor.", "La branche casse bien avant le nid."),
    ),
    "montagne": (
        Tale("Un pont de corde relie deux sommets. De l'autre côté, {hero} aperçoit un campement abandonné.",
             "Contourner", "Traverser le pont",
             "Le campement est intact, ses coffres aussi.", "Le vent se lève, il faut faire demi-tour."),
        Tale("Un éboulement vient d'ouvrir la montagne. {hero} entend tinter à l'intérieur.",
             "Trier les pierres tombées", "Entrer dans la faille",
             "Une veine de runes court le long de la paroi.", "Le tintement, c'était de l'eau."),
        Tale("Un vieux bouc barre le passage et pose une énigme à {hero}.",
             "Prendre un autre chemin", "Répondre à l'énigme",
             "Bonne réponse. Le bouc paie ses dettes.", "Mauvaise réponse. Le bouc en rit encore."),
    ),
    "mer": (
        Tale("Une épave penche sur le récif, la cale entrouverte. {hero} tourne déjà autour.",
             "Fouiller le récif", "Plonger dans la cale",
             "Le capitaine avait des goûts de luxe.", "Des caisses vides, et une murène de mauvaise humeur."),
        Tale("Un chant monte des profondeurs. {hero} connaît l'air.",
             "Écouter de loin", "Descendre vers la voix",
             "La voix offre un coquillage rempli de runes.", "Le chant s'arrête. Il n'y a plus personne."),
        Tale("La marée se retire d'un coup et découvre un temple. {hero} compte les vagues.",
             "Rester près de la rive", "Courir jusqu'au temple",
             "Le temple livre ses offrandes juste à temps.", "La mer revient plus vite que prévu."),
    ),
    "desert": (
        Tale("Le vent a mis au jour la porte d'un tombeau. {hero} gratte déjà le sable.",
             "Fouiller devant la porte", "Entrer dans le tombeau",
             "Le roi n'en avait plus besoin.", "La porte donne sur une autre porte, qui donne sur un mur."),
        Tale("Un marchand tend à {hero} un coffre fermé, sans dire ce qu'il contient.",
             "Lui vendre trois cailloux", "Accepter le coffre",
             "Il était plein à craquer.", "Du sable. Évidemment."),
        Tale("Une oasis apparaît, puis disparaît. {hero} jure que l'eau brillait.",
             "Suivre la caravane", "Marcher vers l'oasis",
             "Elle existe, et son fond est couvert de runes.", "Un mirage, et une longue marche pour rien."),
    ),
    "glace": (
        Tale("Sous la glace du lac, {hero} distingue un coffre.",
             "Chercher sur la rive", "Briser la glace",
             "Le coffre remonte tout seul.", "La glace est plus épaisse que la patience du groupe."),
        Tale("Une aurore descend toucher le sol, juste derrière la crête. {hero} ne tient plus en place.",
             "L'admirer d'ici", "Courir à sa rencontre",
             "Là où elle s'est posée, la neige est pleine de runes.", "Elle remonte au dernier moment."),
        Tale("Des empreintes énormes mènent à une grotte tiède. {hero} hésite.",
             "Passer sans bruit", "Entrer dans la grotte",
             "Son habitant dort à côté de son trésor.", "Son habitant ne dort pas. Tout le monde court."),
    ),
    "volcan": (
        Tale("Une coulée de lave a ouvert une ancienne forge. {hero} sent l'air chauffer.",
             "Ramasser les éclats froids", "Entrer dans la forge",
             "Sur l'enclume, des runes encore tièdes.", "La lave revient, la forge se referme."),
        Tale("Un geyser crache des pierres brillantes. {hero} a compté : la prochaine fois, c'est dans dix secondes.",
             "Attendre les retombées", "Se placer au bord",
             "Le compte est bon : il pleut des runes.", "C'était dans neuf secondes."),
        Tale("Au fond du cratère, quelque chose forge en chantonnant. {hero} veut marchander.",
             "Prendre les chutes de métal", "Descendre marchander",
             "L'affaire est excellente.", "On ne marchande pas avec un volcan."),
    ),
    "abime": (
        Tale("Une porte se tient au milieu de rien. {hero} entend frapper, de l'autre côté.",
             "Fouiller autour", "Ouvrir la porte",
             "Personne derrière, mais un cadeau sur le seuil.", "Personne derrière. Et la porte n'est plus là."),
        Tale("Un reflet de {hero} avance dans le noir et fait signe au groupe.",
             "Garder ses distances", "Suivre le reflet",
             "Il connaît les bonnes cachettes.", "Il se perd aussi bien que l'original."),
        Tale("Un puits sans fond répond à qui lui parle. {hero} se penche.",
             "Jeter un caillou", "Lui demander un trésor",
             "Le puits rend tout ce qu'on lui a jeté en mille ans.", "Le puits répond non."),
    ),
}
assert set(TALES) == set(HABITATS)


# ---------------------------------------------------------------- rules


def hourly_income(animal: Animal, appeal: int) -> int:
    """Berries an hour as a totem in world 1, runes an hour on an adventure
    past it, before any bonus; halves round up."""
    if animal.world == 1:
        return reserve_income(animal.rarity, appeal)
    return math.floor(RATES[animal.rarity] * APPEAL[appeal][1] + 0.5)


def at_home(animal: Animal, land: int) -> bool:
    return f"|{HABITATS[land]}|" in (animal.taxa or "")


def share(animal: Animal, appeal: int, land: int) -> int:
    """What a creature brings an hour there, in hundredths of a rune."""
    return hourly_income(animal, appeal) * (100 + (HOME_BONUS if at_home(animal, land) else 0))


def mastery(copies: teams.Team) -> int:
    """The ranks gained by the creatures among all the player's copies, only
    the best copy of each counting."""
    best: dict[int, int] = {}
    for r, a in copies:
        best[a.id] = max(best.get(a.id, 1), rank_of(r, a))
    return sum(rank - 1 for rank in best.values())


def format_mastery(ranks: int) -> str:
    """"+0,5 %", what these ranks add to the loot."""
    return f"+{ranks * MASTERY / 10:.1f}".removesuffix(".0").replace(".", ",") + " %"


def loot(group: teams.Team, land: int, hours: int, milestone_pct: int = 0, ranks: int = 0) -> int:
    """What the group brings back, before the event; rounded down."""
    base = sum(share(a, r.appeal, land) for r, a in group)
    return (base * hours * (100 + LAND_BONUS * land) * (100 + DURATIONS[hours]) * (100 + milestone_pct)
            * (1000 + MASTERY * ranks)) // (100**4 * 1000)


def with_bonus(pay: int, percent: int) -> int:
    return pay * (100 + percent) // 100


def group_power(group: teams.Team) -> int:
    return sum(power(r, a) for r, a in group)


def chance(strength: int, land: int, difficulty: int = 0) -> int:
    """% chance that the risky choice works."""
    return max(MIN_CHANCE, min(MAX_CHANCE, round(EVEN_CHANCE * strength / ADVISED[land]) + difficulty))


def expected(group: teams.Team, land: int, hours: int = 12) -> float:
    """What a land is worth on average for a player choosing well."""
    strength = group_power(group)
    gains = [max(SAFE_BONUS, RISKY_BONUS * chance(strength, land, d) / 100) for d in DIFFICULTIES]
    return loot(group, land, hours) * (100 + sum(gains) / len(gains)) / 100


def lands_open(won: int) -> int:
    """How many lands a player can go to: those whose zone they've reached."""
    return min(won // zones.FIGHTS_PER_ZONE + 1, len(HABITATS))


def best_group(copies: teams.Team, land: int, size: int) -> teams.Team:
    """The creatures that bring the most there, the strongest between equals."""
    return sorted(copies, key=lambda ra: (-share(ra[1], ra[0].appeal, land), -power(*ra), ra[0].id))[:size]


def best_land(copies: teams.Team, won: int, size: int) -> int:
    return max(range(lands_open(won)), key=lambda land: expected(best_group(copies, land, size), land))


# ---------------------------------------------------------------- state


def is_away(rescue: Rescue, now: int | None = None) -> bool:
    return (rescue.away_until or 0) > (now or time.time())


def state(row: Adventure | None, now: int | None = None) -> str:
    """"none" (never left, or all settled), "away", or "back" (its event is waiting)."""
    if row is None or row.choice:
        return "none"
    return "away" if row.ends_at > (now or time.time()) else "back"


def place_of(row: Adventure):
    return ZONES[row.land]


def summary(row: Adventure | None) -> str:
    """One line for /balance, /profile and the camp."""
    where = state(row)
    if where == "none":
        return "personne en route"
    place = place_of(row)
    return (f"{place.emoji} {place.label}, retour <t:{row.ends_at}:R>" if where == "away"
            else f"**le groupe est revenu** ({place.emoji} {place.label}) !")


def group_ids(row: Adventure) -> list[int]:
    return [int(i) for i in row.group.split(",") if i]


async def current(session, scope: int, user_id: int) -> Adventure | None:
    """The player's last adventure, over or not."""
    return await session.scalar(
        select(Adventure).where(Adventure.guild_id == scope, Adventure.user_id == user_id)
        # Not what this session may have loaded before a lock.
        .execution_options(populate_existing=True)
    )


async def copies_of(session, scope: int, user_id: int, ids: list[int] | None = None) -> teams.Team:
    """The player's copies, all or those of `ids`."""
    return await teams._copies(session, scope, user_id, *([] if ids is None else [Rescue.id.in_(ids)]))


async def away_team(session, scope: int, user_id: int) -> teams.Team:
    """The team members away: while there are any, the team can't fight."""
    return await teams._copies(session, scope, user_id, Rescue.team > 0, Rescue.away_until > int(time.time()))


def away_text(away: teams.Team, command: str) -> str:
    """Why the team can't fight."""
    names = [a.name for _, a in away]
    who = " et ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return (f"🧭 {who} {'est' if len(names) == 1 else 'sont'} en aventure (retour <t:{max(r.away_until for r, _ in away)}:R>) : "
            f"ton équipe ne peut pas combattre. Attends le retour, rappelle le groupe (`{command}`) ou change ton équipe.")


# ---------------------------------------------------------------- moves


@dataclass
class Departure:
    # None on success, else "busy" (one isn't settled), "land" (not open),
    # "gone" (a copy isn't the player's anymore, or no one) or "full".
    failure: str | None
    adventure: Adventure | None = None
    size: int = 0


def _encounter(pool: list[Animal], land: int, hours: int, status) -> tuple[Animal, int] | None:
    """The creature met, if any: drawn like the special roll's, the zodiac left
    out (it lives in no land). Those the player lacks aren't favoured: they'd
    complete the lands in half the time."""
    from .cogs.rolls import _weighted_pick, special_odds
    from .economy import roll_appeal

    if random.random() * 100 >= ENCOUNTERS[hours]:
        return None
    odds = special_odds(status.luck_level)
    living = [a for a in pool if not a.boss and at_home(a, land) and odds.get(a.rarity)]
    return (_weighted_pick(living, odds), roll_appeal(status.appeal_level)) if living else None


async def depart(session, scope: int, user_id: int, land: int, hours: int, ids: list[int]) -> Departure:
    """Send the group away. An encounter not rescued yet leaves for good.
    Doesn't commit; roll back a failure, to release the lock."""
    await teams.lock(session, scope, user_id)
    row = await current(session, scope, user_id)
    if state(row) != "none":
        return Departure("busy", row)
    won = (await zones.progress(session, scope, user_id)).won
    if hours not in DURATIONS or not 0 <= land < lands_open(won):
        return Departure("land")
    status = await get_status(session, scope, user_id)
    group = await copies_of(session, scope, user_id, ids)
    if not group or len(group) != len(set(ids)):
        return Departure("gone")
    if len(group) > status.max_reserve:
        return Departure("full", size=status.max_reserve)
    now = int(time.time())
    if row is None:
        row = Adventure(guild_id=scope, user_id=user_id, number=0)
    pool = list(await session.scalars(select(Animal).where(Animal.world == zones.WORLD)))
    met = _encounter(pool, land, hours, status)
    row.number += 1
    row.land, row.hours = HABITATS[land], hours
    row.started_at, row.ends_at = now, now + hours * 3600
    row.group = ",".join(str(r.id) for r, _ in group)
    row.hero = random.choice(group)[1].name
    row.power = group_power(group)
    row.pay = loot(group, land, hours, milestone_bonus(len(await completed_milestones(session, scope, user_id))),
                   mastery(await copies_of(session, scope, user_id)))
    row.tale, row.difficulty = random.randrange(len(TALES[row.land])), random.choice(list(DIFFICULTIES))
    row.encounter_id, row.encounter_appeal = (met[0].id, met[1]) if met else (None, 0)
    row.encounter_saved, row.choice, row.paid = False, "", 0
    for r, _ in group:
        r.away_until = row.ends_at
    session.add(row)
    await session.flush()
    return Departure(None, row)


def risk_of(row: Adventure) -> int:
    """% chance that this adventure's risky choice works."""
    return chance(row.power, HABITATS.index(row.land), row.difficulty)


async def _mine(session, scope: int, user_id: int, number: int, wanted: str) -> Adventure | None:
    """The adventure the player saw, if it's still in that state (else a double
    click, or an old screen)."""
    await teams.lock(session, scope, user_id)
    row = await current(session, scope, user_id)
    return row if row is not None and row.number == number and state(row) == wanted else None


async def settle(session, scope: int, user_id: int, number: int, risky: bool) -> Adventure | None:
    """Answer the event of a group that is back, and pay its loot. Doesn't commit."""
    row = await _mine(session, scope, user_id, number, "back")
    if row is None:
        return None
    if not risky:
        row.choice, bonus = "safe", SAFE_BONUS
    elif random.random() * 100 < risk_of(row):
        row.choice, bonus = "won", RISKY_BONUS
    else:
        row.choice, bonus = "lost", 0
    row.paid = with_bonus(row.pay, bonus)
    await add_points(session, scope, user_id, row.paid)
    await session.flush()
    return row


async def recall(session, scope: int, user_id: int, number: int) -> Adventure | None:
    """Bring the group home at once, with nothing. Doesn't commit."""
    row = await _mine(session, scope, user_id, number, "away")
    if row is None:
        return None
    row.choice, row.encounter_id = "recalled", None
    await _free(session, scope, user_id)
    await session.flush()
    return row


async def _free(session, scope: int, user_id: int) -> None:
    await session.execute(
        update(Rescue).where(Rescue.guild_id == scope, Rescue.user_id == user_id, Rescue.away_until > 0)
        .values(away_until=0).execution_options(synchronize_session=False)
    )


async def hurry(session, scope: int, user_id: int) -> bool:
    """For /admin: the group is back now. Doesn't commit."""
    await teams.lock(session, scope, user_id)
    row = await current(session, scope, user_id)
    if state(row) != "away":
        return False
    row.ends_at = int(time.time())
    await _free(session, scope, user_id)
    await session.flush()
    return True


def met(row: Adventure | None) -> int | None:
    """The id of the creature waiting to be rescued, once the event is settled."""
    settled = row is not None and row.choice in ("safe", "won", "lost")
    return row.encounter_id if settled and not row.encounter_saved else None


async def take_encounter(session, scope: int, user_id: int, number: int) -> tuple[Animal, int] | None:
    """Mark the creature met as rescued, and return it with its aura: the
    caller then rescues it, or rolls back (no claim). Doesn't commit."""
    row = await _mine(session, scope, user_id, number, "none")
    if met(row) is None:
        return None
    row.encounter_saved = True
    await session.flush()
    return await session.get(Animal, row.encounter_id), row.encounter_appeal
