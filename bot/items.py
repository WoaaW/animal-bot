"""Items (worlds past the first): won in the zones' fights (bot/zones.py),
kept in a player's bag and equipped on their copies, ITEMS_PER_ANIMAL per
copy at most, never twice the same on one copy. Their effects are played by
the fight engine (bot/combat.py), which reads the numbers below; only one
mythic item works per team (the first, front row first).

Each kind has its rarity (each zone has its chances for them, `Zone.drops`). The Coffret de Mimic carries a creature's ability
(bot/abilities.py), drawn when it drops (`Item.ability`)."""

import random
from dataclasses import dataclass

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import aliased

from . import emojis
from .abilities import POWERS
from .bestiary import ENGRAVABLE
from .models import Item, Rescue

ITEMS_PER_ANIMAL = 2

# The keys are stored in the database and name the images (bot/data/emojis/):
# they never change, unlike the names, which come from the bestiary's creatures.

# Effects, read by bot/combat.py and quoted in the descriptions.
SILEX_ATK = 0.10
CARAPACE_DEF, CARAPACE_SHIELD_DEF = 0.15, 0.25
MOELLE_HP = 0.12
DUVET_GAUGE = 0.25
DUVET_DODGE = 50            # tenths of a percent
BAIES_HEAL = 0.04           # of max hp, end of every round
BRAISE_FIRST = 1.5          # first attack
PEAU_SWEEP = 0.7            # sweep damage taken
TENDON_SPEED = 0.12
OBSIDIENNE_CRIT = 60        # tenths of a percent
CROC_LAIT_DMG, CROC_LAIT_ROUNDS = 1.25, 5
RACINE_BELOW, RACINE_HEAL = 0.50, 0.35
CUIR_REFLECT, CUIR_SHIELD_REFLECT = 0.06, 0.15
GALET_DEF = 0.40            # front row
DENT_CRIT, DENT_RELAY = 100, 0.30  # tenths of a percent; damage of an ally's next attack
AMBRE_STEP, AMBRE_POISON_STEP, AMBRE_MAX = 0.02, 0.03, 0.20   # the enemy's attack, per hit, whole team
EMPREINTE_ATK, EMPREINTE_RELAY = 0.20, 0.15        # back row
BULLE_SHIELD = 0.30         # of the frailest's max hp, start of the fight
SUIE_PCT, SUIE_ROUNDS = 0.20, 2      # of the holder's attack, per round
CRINIERE_DMG = 0.15         # the team's hits on a burning enemy
CRINIERE_PCT, CRINIERE_ROUNDS = 0.30, 3    # its own burn, start of the fight
OEIL_DMG = 0.15             # the team's hits on a stunned or frozen enemy
ENCRE_DMG = 0.06            # the team's hits on the marked enemy
RESINE_HEAL = 0.08          # of the most wounded ally's max hp, at each of its attacks
AIGUISER_PIERCE, AIGUISER_POISON_PIERCE = 0.20, 0.35      # of the enemy's defense ignored
AMMONITE_DMG = 0.70
AMMONITE_EVERY = 3          # every third attack strikes twice
BOUCLIER_SHIELD = 0.25      # of max hp
RALLIEMENT_ATK, RALLIEMENT_MAX = 0.20, 0.60       # per fallen ally
DARD_PCT, DARD_STACKS = 0.06, 5      # of the holder's attack, per stack and round
PEINTURE_ATK, PEINTURE_RELAY = 0.05, 0.20  # whole team, while the holder stands; next attack of a healed ally
OEUF_REVIVE, OEUF_REBIRTH_DMG = 0.50, 0.50
GRIFFE_CRIT, GRIFFE_MULT = 150, 2.2
LAVE_STEP, LAVE_WOUNDED_ATK = 0.10, 0.15            # attack per round
CORNE_DEF, CORNE_HP = 0.30, 0.20
MACHOIRE_STEP, MACHOIRE_MAX = 0.06, 0.40  # the enemy's defense, per hit, whole team
HURLEMENT_ATK, HURLEMENT_ROUNDS = 0.20, 3
FOUGERE_HEAL = 0.05           # every ally, start of every round
ORBE_DMG, ORBE_COST = 1.5, 0.05
VOLCAN_DMG = 2.0
SANG_FROID_ROUNDS = 5
HORDE_STEP = 0.15           # attack and defense per standing ally
GLACIAIRE_ATK, GLACIAIRE_POISON = 0.15, 0.25        # the enemies' attack, whole fight; the poison's damage
CLONE_PCT = 0.40            # moustique: the boss's clone
LAZARE_REVIVE = 0.40
CARBONIFERE_MULT = 1.8
CHAINE_PCT, CHAINE_CAP = 0.15, 1.5  # of the other allies' damage, as attack; of its own attack at most
GEANT_ATK, GEANT_ROUNDS = 3.0, 3
METEORITE_PCT, METEORITE_SACRIFICE = 0.10, 0.05        # of the damage the team took
PLUME_SPEED = 1.5
REFLET_DODGE, REFLET_DMG = 150, 2.0
FULGURITE_STRIKES = 2


def _pct(x: float) -> str:
    return f"{x * 100:g} %".replace(".", ",")


def _pts(tenths: int) -> str:
    return f"{tenths / 10:g}".replace(".", ",")


@dataclass(frozen=True)
class ItemKind:
    key: str
    label: str
    standard_emoji: str
    rarity: str
    description: str

    @property
    def emoji(self) -> str:
        return emojis.get(f"item_{self.key}", self.standard_emoji)


ITEMS = (
    # Common: plain stats.
    ItemKind("silex", "Silex de Flinthare", "🪨", "common", f"+{_pct(SILEX_ATK)} d'Attaque"),
    ItemKind("eclat_carapace", "Ardoise de Slateback", "🛡️", "common", f"+{_pct(CARAPACE_DEF)} de Défense (+{_pct(CARAPACE_SHIELD_DEF)} avec un bouclier)"),
    ItemKind("os_moelle", "Gelée de slime", "🍮", "common", f"+{_pct(MOELLE_HP)} de PV"),
    ItemKind("duvet", "Touffe de Quickpaw", "🐇", "common", f"+{_pts(DUVET_DODGE)} points d'Esquive ; après une esquive, +0,25 de jauge (une fois par tour)"),
    ItemKind("baies", "Mûres de Bramblewisp", "🍇", "common", f"soigne {_pct(BAIES_HEAL)} de ses PV max à la fin de chaque tour"),
    ItemKind("braise", "Braise de Scorchy", "🔥", "common", f"sa première attaque normale fait +{_pct(BRAISE_FIRST - 1)} de dégâts"),
    ItemKind("peau", "Laine de Woolhorn", "🧶", "common", f"-{_pct(1 - PEAU_SWEEP)} de dégâts subis par les balayages"),
    ItemKind("tendon", "Brise en bocal", "🌬️", "common", f"+{_pct(TENDON_SPEED)} de Vitesse"),
    ItemKind("obsidienne", "Obsidienne de la Forge", "🔺", "common", f"+{_pts(OBSIDIENNE_CRIT)} points de Critique"),
    # Uncommon: conditions.
    ItemKind("croc_lait", "Croc de Sabreflare", "🦷", "uncommon",
             f"+{_pct(CROC_LAIT_DMG - 1)} de dégâts pendant les {CROC_LAIT_ROUNDS} premiers tours"),
    ItemKind("coquille_oeuf", "Coquille de Spiralback", "🐌", "uncommon", "annule le premier coup reçu"),
    ItemKind("cuir_epineux", "Épines de Prickler", "🌵", "uncommon", f"renvoie {_pct(CUIR_REFLECT)} des PV perdus et {_pct(CUIR_SHIELD_REFLECT)} des dégâts absorbés par son bouclier"),
    ItemKind("racine", "Fruit de Verdantmane", "🍎", "uncommon",
             f"la première fois qu'il passe sous {_pct(RACINE_BELOW)} de PV (sacrifice compris), se soigne de {_pct(RACINE_HEAL)} de ses PV max"),
    ItemKind("galet", "Roc des Pics Brisés", "⛰️", "uncommon", f"+{_pct(GALET_DEF)} de Défense à l'avant"),
    ItemKind("dent_requin", "Dent de Razormaw", "🦈", "uncommon", f"+{_pts(DENT_CRIT)} points de Critique ; son critique prépare la prochaine attaque normale réussie d'un autre allié : +{_pct(DENT_RELAY)} de dégâts (une fois par tour pour l'équipe)"),
    ItemKind("ambre_poisseuse", "Bave de Lickitoad", "👅", "uncommon",
             f"chaque coup réduit l'Attaque de l'ennemi touché de {_pct(AMBRE_STEP)}, ou {_pct(AMBRE_POISON_STEP)} s'il est déjà empoisonné (max. -{_pct(AMBRE_MAX)})"),
    ItemKind("empreinte", "Empreinte de Yeti", "👣", "uncommon", f"+{_pct(EMPREINTE_ATK)} d'Attaque à l'arrière ; si un autre allié attaque normalement deux fois dans le tour, +{_pct(EMPREINTE_RELAY)} de dégâts au prochain coup normal réussi (une fois par tour)"),
    ItemKind("bulle", "Bulle de Bubbly", "🫧", "uncommon",
             f"au début du combat, donne à la créature de l'équipe qui a le moins de PV un bouclier de {_pct(BULLE_SHIELD)} de ses PV max"),
    # Rare: builds.
    ItemKind("os_grave", "Coffret de Mimic", "📦", "rare", "donne en plus à son porteur la capacité enfermée dedans, celle d'une créature commune ou peu commune"),
    ItemKind("resine", "Sève de Grovewarden", "🍯", "rare",
             f"à chaque coup réussi, soigne l'allié le plus blessé de {_pct(RESINE_HEAL)} de ses PV max"),
    ItemKind("pierre_aiguiser", "Plume de Razortail", "🪶", "rare",
             f"ses coups ignorent {_pct(AIGUISER_PIERCE)} de la Défense de l'ennemi, ou {_pct(AIGUISER_POISON_PIERCE)} s'il est empoisonné"),
    ItemKind("ammonite", "Triple croc d'Hydra", "🔱", "rare", f"chaque {AMMONITE_EVERY}ᵉ attaque normale déclenche un coup gratuit à {_pct(AMMONITE_DMG)} de puissance"),
    ItemKind("bouclier_ecailles", "Carapace de Glacierback", "🧊", "rare",
             f"commence avec un bouclier de {_pct(BOUCLIER_SHIELD)} de ses PV max"),
    ItemKind("cri_ralliement", "Fil de Spectrula", "🕸️", "rare",
             f"+{_pct(RALLIEMENT_ATK)} d'Attaque par allié définitivement KO (max. +{_pct(RALLIEMENT_MAX)})"),
    ItemKind("dard", "Dard d'Hornette", "🐝", "rare",
             f"chaque coup empoisonne : l'ennemi perd {_pct(DARD_PCT)} de l'Attaque du porteur par tour "
             f"et par cumul (jusqu'à {DARD_STACKS})"),
    ItemKind("peinture", "Ramure de Duskhorn", "🦌", "rare",
             f"tant qu'il est debout, +{_pct(PEINTURE_ATK)} d'Attaque pour toute l'équipe, et chaque soin effectif prépare le prochain coup normal réussi de l'allié soigné : +{_pct(PEINTURE_RELAY)} de dégâts (une fois par allié et par tour)"),
    ItemKind("suie", "Suie de Cinderbat", "🦇", "rare",
             f"chaque coup brûle l'ennemi : il perd {_pct(SUIE_PCT)} de l'Attaque du porteur par tour, pendant {SUIE_ROUNDS} tours"),
    ItemKind("encre", "Encre d'Inkfin", "🦑", "rare",
             f"marque l'ennemi que son porteur touche : toute l'équipe le vise, même à l'arrière, jusqu'à ce qu'il tombe, "
             f"et lui fait +{_pct(ENCRE_DMG)} de dégâts"),
    # Epic: strong.
    ItemKind("oeuf_fossile", "Cendres de Garunix", "⚱️", "epic", f"revient une fois à {_pct(OEUF_REVIVE)} de PV ; son prochain coup normal réussi fait +{_pct(OEUF_REBIRTH_DMG)} de dégâts"),
    ItemKind("griffe_faucille", "Faux de Sickle Mantis", "🗡️", "epic",
             f"+{_pts(GRIFFE_CRIT)} points de Critique, et ses critiques font ×{_pts(GRIFFE_MULT * 10)} au lieu de ×1,5"),
    ItemKind("coeur_lave", "Cœur de Basaltor", "❤️‍🔥", "epic", f"+{_pct(LAVE_STEP)} d'Attaque par tour ; +{_pct(LAVE_WOUNDED_ATK)} supplémentaires sous 50 % de PV"),
    ItemKind("corne_defi", "Leurre de Lanternmaw", "🏮", "epic",
             f"les ennemis le visent en priorité, même à l'arrière ; +{_pct(CORNE_DEF)} de Défense et +{_pct(CORNE_HP)} de PV"),
    ItemKind("machoire", "Mâchoire de Death Worm", "🪱", "epic",
             f"chaque coup réduit la Défense de l'ennemi touché de {_pct(MACHOIRE_STEP)} pour toute l'équipe "
             f"(jusqu'à -{_pct(MACHOIRE_MAX)})"),
    ItemKind("reflet_glace", "Miroir d'Hexcat", "🪞", "epic",
             f"+{_pts(REFLET_DODGE)} points d'Esquive ; contre-attaque à {_pct(REFLET_DMG)} après une esquive (une fois par tour)"),
    ItemKind("hurlement", "Hurlement de Winterfang", "🐺", "epic",
             f"toute l'équipe a +{_pct(HURLEMENT_ATK)} d'Attaque pendant les {HURLEMENT_ROUNDS} premiers tours"),
    ItemKind("fougere", "Fleur d'Alicorn", "🌸", "epic",
             f"au début de chaque tour, soigne toute l'équipe de {_pct(FOUGERE_HEAL)} de ses PV max"),
    ItemKind("orbe_sang", "Calice de Drakenvamp", "🍷", "epic",
             f"+{_pct(ORBE_DMG - 1)} de dégâts, mais sacrifie {_pct(ORBE_COST)} de ses PV max par coup réussi (ne descend jamais sous 1 PV)"),
    ItemKind("criniere", "Crinière d'Hellmane", "🦁", "epic",
             f"les coups de l'équipe font +{_pct(CRINIERE_DMG)} de dégâts aux ennemis qui brûlent ; au début du combat, brûle un ennemi "
             f"de la première ligne ({_pct(CRINIERE_PCT)} de l'Attaque du porteur par tour, {CRINIERE_ROUNDS} tours)"),
    ItemKind("oeil_fetero", "Œil de Fetero", "🐓", "epic",
             f"les coups de l'équipe font +{_pct(OEIL_DMG)} de dégâts aux ennemis étourdis ou gelés ; étourdit le premier ennemi "
             "qui touche son porteur (une fois par combat)"),
    # Legendary: very strong.
    ItemKind("crane_ancetre", "Perle de Kitsune", "🔮", "legendary",
             "la capacité de son porteur compte double"),
    ItemKind("fulgurite", "Fulgurite des Dunes", "⚡", "legendary",
             f"le premier critique normal de l'équipe à chaque tour fait frapper gratuitement "
             f"{FULGURITE_STRIKES} autres alliés"),
    ItemKind("coeur_volcan", "Cratère de la Forge", "🌋", "legendary",
             f"quand un ennemi balaie, il entre en éruption ({_pct(VOLCAN_DMG)} de son Attaque) et l'étourdit : "
             "il saute son action suivante"),
    ItemKind("sang_froid", "Rubis de Carbuncle", "💎", "legendary",
             f"empêche un coup fatal par allié pendant les {SANG_FROID_ROUNDS} premiers tours (reste à 1 PV)"),
    ItemKind("plume_quetzal", "Aile de Scarlet Wyrm", "🪽", "legendary",
             f"immunisé au balayage, et Vitesse ×{_pts(PLUME_SPEED * 10)} à l'arrière"),
    ItemKind("instinct_horde", "Collier d'Inferni", "🐕", "legendary",
             f"+{_pct(HORDE_STEP)} d'Attaque et de Défense par allié debout (lui compris)"),
    ItemKind("souffle_glaciaire", "Souffle d'Helida", "❄️", "legendary",
             f"réduit l'Attaque des ennemis de {_pct(GLACIAIRE_ATK)} et augmente les dégâts du poison de {_pct(GLACIAIRE_POISON)}"),
    # Mythic: they change the rules. One works per team.
    ItemKind("meteorite", "Flèche de Sagittarius", "🏹", "mythic",
             f"si des ennemis tiennent encore à la fin, impact : {_pct(METEORITE_PCT)} des PV perdus et des dégâts absorbés par l'équipe, plus {_pct(METEORITE_SACRIFICE)} des PV sacrifiés"),
    ItemKind("moustique", "Reflet de Gemini", "♊", "mythic",
             f"un clone du boss (sinon de l'ennemi le plus fort), à {_pct(CLONE_PCT)} de ses forces, combat à tes côtés sans déclencher de relais ni d'attaques gratuites"),
    ItemKind("lazare", "Bâton d'Ophiuchus", "⚕️", "mythic", f"chaque allié qui tombe revient une fois à {_pct(LAZARE_REVIVE)} de PV"),
    ItemKind("pangee", "Larme de Tiamat", "💧", "mythic",
             "les capacités de toute l'équipe comptent double"),
    ItemKind("ere_glaciaire", "Sablier d'Ymir", "⏳", "mythic", "les ennemis n'agissent qu'un tour sur deux"),
    ItemKind("carbonifere", "Sandale de Daidarabotchi", "👡", "mythic",
             f"gigantisme : PV, Attaque et Défense ×{_pts(CARBONIFERE_MULT * 10)}, mais il occupe deux places d'équipe"),
    ItemKind("chaine_alimentaire", "Festin de Zeograth", "🍖", "mythic",
             f"gagne en Attaque {_pct(CHAINE_PCT)} des dégâts des autres alliés (max. +{_pct(CHAINE_CAP)} de son Attaque de base)"),
    ItemKind("cambrien", "Œil de Shaccad'Yoggoth", "👁️", "mythic", "à chaque tour, un allié au hasard gagne en plus la capacité d'une autre créature, jusqu'à la fin du combat"),
    ItemKind("dernier_geant", "Couronne de Bahamut", "👑", "mythic",
             f"après un KO définitif, s'il reste seul : PV au maximum, Attaque ×{_pts(GEANT_ATK * 10)} et intouchable pendant "
             f"{GEANT_ROUNDS} tours"),
)
ITEM = {k.key: k for k in ITEMS}


def named(key: str) -> str:
    """"🐇 Touffe de Quickpaw", for the fights' messages."""
    return f"{ITEM[key].emoji} {ITEM[key].label}"


ITEM_RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic")
ITEMS_BY_RARITY: dict[str, list[ItemKind]] = {}
for _kind in ITEMS:
    ITEMS_BY_RARITY.setdefault(_kind.rarity, []).append(_kind)
async def give_item(session, scope: int, user_id: int, rarity: str | None = None, *,
                    kind: str | None = None, ability: str | None = None) -> Item:
    """A new item in the player's bag: of that rarity and a random kind, or
    of that kind (/admin item). The Coffret de Mimic's ability is drawn unless given.
    Doesn't commit."""
    chosen = ITEM[kind] if kind else random.choice(ITEMS_BY_RARITY[rarity])
    ability = (ability or random.choice(ENGRAVABLE)) if chosen.key == "os_grave" else None
    item = Item(guild_id=scope, user_id=user_id, kind=chosen.key, rarity=chosen.rarity, ability=ability)
    session.add(item)
    await session.flush()
    return item


async def equip(session, scope: int, user_id: int, item_id: int, rescue_id: int) -> bool:
    """Equip one of the player's items on one of their copies, moving it
    from wherever it was; False if the copy already holds ITEMS_PER_ANIMAL
    or one of the same kind (checked inside the UPDATE, with aliased
    subqueries, or SQLAlchemy correlates them away). Doesn't commit."""
    other = aliased(Item)
    held = (
        select(func.count()).select_from(other)
        .where(other.rescue_id == rescue_id, other.id != item_id)
        .scalar_subquery()
    )
    result = await session.execute(
        update(Item)
        .where(
            Item.id == item_id, Item.guild_id == scope, Item.user_id == user_id, held < ITEMS_PER_ANIMAL,
            exists().where(Rescue.id == rescue_id, Rescue.guild_id == scope, Rescue.user_id == user_id),
            # Never twice the same kind on a copy.
            ~exists().where(other.rescue_id == rescue_id, other.kind == Item.kind, other.id != item_id),
        )
        .values(rescue_id=rescue_id)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def unequip(session, scope: int, user_id: int, item_id: int) -> bool:
    """Put an equipped item back in the bag. Doesn't commit."""
    result = await session.execute(
        update(Item)
        .where(Item.id == item_id, Item.guild_id == scope, Item.user_id == user_id, Item.rescue_id.is_not(None))
        .values(rescue_id=None)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def items_of(session, scope: int, user_id: int) -> list[Item]:
    return list(
        (
            await session.execute(
                select(Item).where(Item.guild_id == scope, Item.user_id == user_id).order_by(Item.id)
            )
        ).scalars()
    )


async def equipped_on(session, rescue_ids: list[int]) -> dict[int, list[Item]]:
    """The items equipped on each of these copies."""
    if not rescue_ids:
        return {}
    rows = (await session.execute(select(Item).where(Item.rescue_id.in_(rescue_ids)).order_by(Item.id))).scalars()
    found: dict[int, list[Item]] = {}
    for item in rows:
        found.setdefault(item.rescue_id, []).append(item)
    return found


def unequip_rescue(rescue_id):
    """The UPDATE putting back in the bag every item a copy holds (a trade)."""
    return (
        update(Item).where(Item.rescue_id == rescue_id).values(rescue_id=None)
        .execution_options(synchronize_session=False)
    )


def _engraved(item: Item) -> str:
    """" (Croque-cheville)", the Coffret de Mimic's ability."""
    return f" ({POWERS[item.ability].label})" if item.ability in POWERS else ""


def item_name(item: Item) -> str:
    """"📦 Coffret de Mimic (Croque-cheville)"."""
    kind = ITEM.get(item.kind)
    return (f"{kind.emoji} {kind.label}" if kind else item.kind) + _engraved(item)


def item_effect(item: Item) -> str:
    """What it does; for a Coffret de Mimic, what its ability does."""
    kind = ITEM.get(item.kind)
    if item.ability in POWERS:
        return f"donne en plus la capacité de {item.ability} : {POWERS[item.ability].effect()}"
    return kind.description if kind else ""


def item_option(item: Item) -> tuple[str, str | None]:
    """The label and icon of an item in a select menu, whose labels can't
    show custom emojis: ("Coffret de Mimic (Croque-cheville)", its emoji)."""
    kind = ITEM.get(item.kind)
    label = (kind.label if kind else item.kind) + _engraved(item)
    return label[:100], kind.emoji if kind else None


def format_item(item: Item, rarity_label: dict[str, str], *, effect: bool = False) -> str:
    line = f"`#{item.id}` {item_name(item)} · {rarity_label.get(item.rarity, item.rarity)}"
    return f"{line}\n  *{item_effect(item)}*" if effect else line

