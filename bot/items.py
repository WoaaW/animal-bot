"""Items (worlds past the first): won in the zones' fights (bot/zones.py),
kept in a player's bag and equipped on their copies, ITEMS_PER_ANIMAL per
copy at most, never twice the same on one copy. Their effects are played by
the fight engine (bot/combat.py), which reads the numbers below; only one
mythic item works per team (the first, front row first).

Each kind has its rarity (each zone has its chances for them, `Zone.drops`). The Os gravé carries a trait, drawn when it drops
(`Item.trait`)."""

import random
from dataclasses import dataclass

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import aliased

from . import emojis
from .models import Item, Rescue

ITEMS_PER_ANIMAL = 2

# Effects, read by bot/combat.py and quoted in the descriptions.
SILEX_ATK = 0.10
CARAPACE_DEF = 0.15
MOELLE_HP = 0.12
DUVET_DODGE = 50            # tenths of a percent
BAIES_HEAL = 0.04           # of max hp, end of every round
BRAISE_FIRST = 1.5          # first attack
PEAU_SWEEP = 0.7            # sweep damage taken
TENDON_SPEED = 0.12
OBSIDIENNE_CRIT = 60        # tenths of a percent
CROC_LAIT_DMG, CROC_LAIT_ROUNDS = 1.25, 5
RACINE_BELOW, RACINE_HEAL = 0.50, 0.35
CUIR_REFLECT = 0.04
GALET_DEF = 0.40            # front row
DENT_CRIT = 150             # tenths of a percent
AMBRE_STEP, AMBRE_MAX = 0.02, 0.20   # the enemy's attack, per hit, whole team
EMPREINTE_ATK = 0.20        # back row
RESINE_HEAL = 0.12          # of the most wounded ally's max hp, at each of its attacks
AIGUISER_PIERCE = 0.30      # of the enemy's defense ignored
AMMONITE_EVERY = 3          # every third attack strikes twice
BOUCLIER_SHIELD = 0.25      # of max hp
RALLIEMENT_ATK = 0.20       # per fallen ally
DARD_PCT, DARD_STACKS = 0.06, 5      # of the holder's attack, per stack and round
PEINTURE_ATK = 0.06         # whole team, while the holder stands
OEUF_REVIVE = 0.50
GRIFFE_CRIT, GRIFFE_MULT = 200, 2.5
LAVE_STEP = 0.10            # attack per round
CORNE_DEF, CORNE_HP = 0.50, 0.30
MACHOIRE_STEP, MACHOIRE_MAX = 0.08, 0.60  # the enemy's defense, per hit, whole team
HURLEMENT_ATK, HURLEMENT_ROUNDS = 0.20, 3
FOUGERE_HEAL = 0.05           # every ally, start of every round
ORBE_DMG, ORBE_COST = 1.5, 0.05
CRANE_BOOST = 2.0
VOLCAN_DMG = 2.0
SANG_FROID_ROUNDS = 5
HORDE_STEP = 0.15           # attack and defense per standing ally
GLACIAIRE_ATK = 0.20        # the enemies' attack, whole fight
CLONE_PCT = 0.40            # moustique: the boss's clone
LAZARE_REVIVE = 0.40
CARBONIFERE_MULT = 1.8
CHAINE_PCT = 0.10           # of the team's damage, as attack
GEANT_ATK, GEANT_ROUNDS = 5.0, 3
PANGEE_LEVEL = 3
METEORITE_PCT = 0.10        # of the damage the team took
PLUME_SPEED = 1.5
REFLET_DODGE, REFLET_DMG = 150, 2.0
FULGURITE_CRIT, FULGURITE_STRIKES = 150, 2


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
    ItemKind("silex", "Silex taillé", "🪨", "common", f"+{_pct(SILEX_ATK)} d'Attaque"),
    ItemKind("eclat_carapace", "Éclat de carapace", "🛡️", "common", f"+{_pct(CARAPACE_DEF)} de Défense"),
    ItemKind("os_moelle", "Os à moelle", "🦴", "common", f"+{_pct(MOELLE_HP)} de PV"),
    ItemKind("duvet", "Duvet", "🪶", "common", f"+{_pts(DUVET_DODGE)} points d'Esquive"),
    ItemKind("baies", "Baies séchées", "🫐", "common", f"soigne {_pct(BAIES_HEAL)} de ses PV max à la fin de chaque tour"),
    ItemKind("braise", "Braise", "🔥", "common", f"sa première attaque fait +{_pct(BRAISE_FIRST - 1)} de dégâts"),
    ItemKind("peau", "Peau de bête", "🧥", "common", f"-{_pct(1 - PEAU_SWEEP)} de dégâts subis par les balayages"),
    ItemKind("tendon", "Tendon séché", "🦵", "common", f"+{_pct(TENDON_SPEED)} de Vitesse"),
    ItemKind("obsidienne", "Obsidienne", "🔺", "common", f"+{_pts(OBSIDIENNE_CRIT)} points de Critique"),
    # Uncommon: conditions.
    ItemKind("croc_lait", "Croc de lait", "🦷", "uncommon",
             f"+{_pct(CROC_LAIT_DMG - 1)} de dégâts pendant les {CROC_LAIT_ROUNDS} premiers tours"),
    ItemKind("coquille_oeuf", "Coquille d'œuf", "🥚", "uncommon", "annule le premier coup reçu"),
    ItemKind("cuir_epineux", "Cuir épineux", "🌵", "uncommon", f"renvoie {_pct(CUIR_REFLECT)} des dégâts reçus à l'ennemi"),
    ItemKind("racine", "Racine amère", "🍂", "uncommon",
             f"la première fois qu'il passe sous {_pct(RACINE_BELOW)} de PV, se soigne de {_pct(RACINE_HEAL)}"),
    ItemKind("galet", "Galet de rivière", "🪨", "uncommon", f"+{_pct(GALET_DEF)} de Défense à l'avant"),
    ItemKind("dent_requin", "Dent de requin", "🦈", "uncommon", f"+{_pts(DENT_CRIT)} points de Critique"),
    ItemKind("ambre_poisseuse", "Ambre poisseuse", "🍯", "uncommon",
             f"chaque coup réduit l'Attaque de l'ennemi touché de {_pct(AMBRE_STEP)} (jusqu'à -{_pct(AMBRE_MAX)})"),
    ItemKind("empreinte", "Empreinte", "🐾", "uncommon", f"+{_pct(EMPREINTE_ATK)} d'Attaque à l'arrière"),
    # Rare: builds.
    ItemKind("os_grave", "Os gravé", "🏷️", "rare", "donne un 2ᵉ trait au porteur"),
    ItemKind("resine", "Résine de conifère", "🌲", "rare",
             f"à chacune de ses attaques, soigne l'allié le plus blessé de {_pct(RESINE_HEAL)} de ses PV max"),
    ItemKind("pierre_aiguiser", "Pierre à aiguiser", "🔪", "rare",
             f"ses coups ignorent {_pct(AIGUISER_PIERCE)} de la Défense de l'ennemi"),
    ItemKind("ammonite", "Ammonite", "🐚", "rare", f"chaque {AMMONITE_EVERY}ᵉ attaque frappe deux fois"),
    ItemKind("bouclier_ecailles", "Bouclier d'écailles", "🛡️", "rare",
             f"commence avec un bouclier de {_pct(BOUCLIER_SHIELD)} de ses PV max"),
    ItemKind("cri_ralliement", "Cri de ralliement", "📯", "rare",
             f"+{_pct(RALLIEMENT_ATK)} d'Attaque chaque fois qu'un allié tombe"),
    ItemKind("dard", "Dard venimeux", "🦂", "rare",
             f"chaque coup empoisonne : l'ennemi perd {_pct(DARD_PCT)} de l'Attaque du porteur par tour "
             f"et par cumul (jusqu'à {DARD_STACKS})"),
    ItemKind("peinture", "Peinture rupestre", "🎨", "rare",
             f"+{_pct(PEINTURE_ATK)} d'Attaque pour toute l'équipe tant qu'il est debout"),
    # Epic: strong.
    ItemKind("oeuf_fossile", "Œuf fossile", "🥚", "epic", f"la première fois qu'il tombe, revient à {_pct(OEUF_REVIVE)} de PV"),
    ItemKind("griffe_faucille", "Griffe en faucille", "🗡️", "epic",
             f"+{_pts(GRIFFE_CRIT)} points de Critique, et ses critiques font ×{_pts(GRIFFE_MULT * 10)} au lieu de ×1,5"),
    ItemKind("coeur_lave", "Cœur de lave", "🌋", "epic", f"+{_pct(LAVE_STEP)} d'Attaque à chaque tour, cumulable"),
    ItemKind("corne_defi", "Corne de défi", "📣", "epic",
             f"les ennemis le visent en priorité, même à l'arrière ; +{_pct(CORNE_DEF)} de Défense et +{_pct(CORNE_HP)} de PV"),
    ItemKind("machoire", "Mâchoire broyeuse", "🦴", "epic",
             f"chaque coup réduit la Défense de l'ennemi touché de {_pct(MACHOIRE_STEP)} pour toute l'équipe "
             f"(jusqu'à -{_pct(MACHOIRE_MAX)})"),
    ItemKind("reflet_glace", "Reflet de glace", "🧊", "epic",
             f"+{_pts(REFLET_DODGE)} points d'Esquive ; quand il esquive un ennemi, il contre-attaque à {_pct(REFLET_DMG)}"),
    ItemKind("hurlement", "Hurlement de la meute", "🐺", "epic",
             f"toute l'équipe a +{_pct(HURLEMENT_ATK)} d'Attaque pendant les {HURLEMENT_ROUNDS} premiers tours"),
    ItemKind("fougere", "Fougère géante", "🌿", "epic",
             f"au début de chaque tour, soigne toute l'équipe de {_pct(FOUGERE_HEAL)} de ses PV max"),
    ItemKind("orbe_sang", "Orbe de sang", "⚖️", "epic",
             f"+{_pct(ORBE_DMG - 1)} de dégâts, mais perd {_pct(ORBE_COST)} de ses PV max à chaque attaque"),
    # Legendary: very strong.
    ItemKind("crane_ancetre", "Crâne de l'ancêtre", "💀", "legendary",
             f"son trait compte double (actif à lui seul), et ses bonus sont ×{_pts(CRANE_BOOST * 10)}"),
    ItemKind("fulgurite", "Fulgurite", "⚡", "legendary",
             f"+{_pts(FULGURITE_CRIT)} points de Critique ; chaque critique de l'équipe fait frapper gratuitement "
             f"{FULGURITE_STRIKES} autres alliés"),
    ItemKind("coeur_volcan", "Cœur de volcan", "🌋", "legendary",
             f"quand un ennemi balaie, il entre en éruption ({_pct(VOLCAN_DMG)} de son Attaque) et l'étourdit : "
             "il saute son action suivante"),
    ItemKind("sang_froid", "Sang-froid", "🩸", "legendary",
             f"aucun allié ne peut tomber sous 1 PV pendant les {SANG_FROID_ROUNDS} premiers tours"),
    ItemKind("plume_quetzal", "Plume de Quetzalcoatlus", "🪽", "legendary",
             f"immunisé au balayage, et Vitesse ×{_pts(PLUME_SPEED * 10)} à l'arrière"),
    ItemKind("instinct_horde", "Instinct de horde", "🐘", "legendary",
             f"+{_pct(HORDE_STEP)} d'Attaque et de Défense par allié debout (lui compris)"),
    ItemKind("souffle_glaciaire", "Souffle glaciaire", "❄️", "legendary",
             f"l'Attaque des ennemis est réduite de {_pct(GLACIAIRE_ATK)} pendant tout le combat"),
    # Mythic: they change the rules. One works per team.
    ItemKind("meteorite", "Météorite de Chicxulub", "☄️", "mythic",
             f"si des ennemis tiennent encore à la fin du combat, l'impact leur inflige {_pct(METEORITE_PCT)} de tous les dégâts que l'équipe a subis"),
    ItemKind("moustique", "Moustique dans l'ambre", "🦟", "mythic",
             f"un clone du boss (sinon du premier ennemi), à {_pct(CLONE_PCT)} de ses forces, combat à tes côtés"),
    ItemKind("lazare", "Taxon Lazare", "🐟", "mythic", f"chaque allié qui tombe revient une fois à {_pct(LAZARE_REVIVE)} de PV"),
    ItemKind("pangee", "Pangée", "🌍", "mythic",
             f"tous les traits de l'équipe sont actifs et ×{PANGEE_LEVEL}, même seuls"),
    ItemKind("ere_glaciaire", "Ère glaciaire", "🧊", "mythic", "les ennemis n'agissent qu'un tour sur deux"),
    ItemKind("carbonifere", "Atmosphère du Carbonifère", "🫁", "mythic",
             f"gigantisme : PV, Attaque et Défense ×{_pts(CARBONIFERE_MULT * 10)}, mais il occupe deux places d'équipe"),
    ItemKind("chaine_alimentaire", "Chaîne alimentaire", "🍖", "mythic",
             f"gagne en Attaque {_pct(CHAINE_PCT)} de tous les dégâts infligés par l'équipe"),
    ItemKind("cambrien", "Explosion cambrienne", "💥", "mythic", "à chaque tour, l'équipe gagne un trait au hasard, doublé"),
    ItemKind("dernier_geant", "Dernier des géants", "🦕", "mythic",
             f"s'il reste seul debout : PV au maximum, Attaque ×{_pts(GEANT_ATK * 10)} et intouchable pendant "
             f"{GEANT_ROUNDS} tours"),
)
ITEM = {k.key: k for k in ITEMS}
ITEM_RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic")
ITEMS_BY_RARITY: dict[str, list[ItemKind]] = {}
for _kind in ITEMS:
    ITEMS_BY_RARITY.setdefault(_kind.rarity, []).append(_kind)


async def give_item(session, scope: int, user_id: int, rarity: str | None = None, *,
                    kind: str | None = None, trait: str | None = None) -> Item:
    """A new item in the player's bag: of that rarity and a random kind, or
    of that kind (/admin item). The Os gravé's trait is drawn unless given.
    Doesn't commit."""
    from .combat import TRAITS  # combat imports this module

    chosen = ITEM[kind] if kind else random.choice(ITEMS_BY_RARITY[rarity])
    if chosen.key == "os_grave":
        trait = trait or random.choice(TRAITS).key
    else:
        trait = None
    item = Item(guild_id=scope, user_id=user_id, kind=chosen.key, rarity=chosen.rarity, trait=trait)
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


def item_name(item: Item) -> str:
    """"🏷️ Os gravé (🔥 Féroce)"."""
    from .combat import TRAIT

    kind = ITEM.get(item.kind)
    name = f"{kind.emoji} {kind.label}" if kind else item.kind
    trait = TRAIT.get(item.trait)
    return f"{name} ({trait.emoji} {trait.label})" if trait else name


def format_item(item: Item, rarity_label: dict[str, str], *, effect: bool = False) -> str:
    kind = ITEM.get(item.kind)
    line = f"`#{item.id}` {item_name(item)} · {rarity_label.get(item.rarity, item.rarity)}"
    return f"{line}\n  *{kind.description}*" if effect and kind else line

