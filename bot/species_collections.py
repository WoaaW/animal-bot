from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .milestones import EARLY_TETRAPODS
from .models import Animal, Rescue

# Rescue this many different species of a group to complete its collection.
# The same for every group: difficulty comes from the group's makeup (how many
# common species it has), and the reward follows the difficulty.
COLLECTION_TARGET = 5

# Difficulty → (label, bonus in % on reserve income). The tiers follow the
# expected hours of rolls to find 5 species of each group (luck 0, 10 rolls/h):
# up to 25 h easy, 50 h medium, 75 h hard, 100 h very hard, beyond extreme.
DIFFICULTY = {
    "easy": ("Facile", 3),
    "medium": ("Moyen", 6),
    "hard": ("Difficile", 12),
    "very_hard": ("Très difficile", 18),
    "extreme": ("Extrême", 30),
}


@dataclass(frozen=True)
class Collection:
    label: str
    # Scientific names of families/orders/classes; an animal belongs to the
    # group if its Animal.taxa contains any of them.
    taxa: tuple[str, ...]
    difficulty: str
    # The world (bot/worlds.py) whose animals it groups.
    world: int = 1
    # Taxa left out even when one of `taxa` matches.
    exclude: tuple[str, ...] = ()

    @property
    def bonus(self) -> int:
        return DIFFICULTY[self.difficulty][1]

    def includes(self, animal: Animal) -> bool:
        return (
            animal.world == self.world
            # The dinosaur tier stands apart (bot/dinosaurs.py): world 2's
            # dinosaurs carry Dinosauria in their lineage like its birds.
            and animal.rarity != "dinosaur"
            # Nor do the zones' bosses (bot/zones.py), which are never rolled.
            and not animal.boss
            and bool(animal.taxa)
            and any(f"|{taxon}|" in animal.taxa for taxon in self.taxa)
            and not any(f"|{taxon}|" in animal.taxa for taxon in self.exclude)
        )


COLLECTIONS = [
    Collection("Squamates", ("Squamata",), "easy"),
    Collection("Rongeurs", ("Rodentia",), "easy"),
    Collection("Félidés", ("Felidae",), "easy"),
    Collection("Bovidés", ("Bovidae",), "easy"),
    # Diurnal raptors minus the falcons (Falconiformes, closer to parrots):
    # hawks and eagles, New World vultures, osprey and secretary bird.
    Collection("Accipitriformes", ("Accipitriformes",), "easy"),
    Collection("Primates", ("Primates",), "easy"),
    Collection("Psittaciformes", ("Psittaciformes",), "easy"),
    Collection("Anoures", ("Anura",), "easy"),
    Collection("Canidés", ("Canidae",), "easy"),
    Collection("Mustélidés", ("Mustelidae",), "medium"),
    Collection("Insectes", ("Insecta",), "medium"),
    Collection("Anatidés", ("Anatidae",), "medium"),
    Collection("Phocidés", ("Phocidae",), "medium"),
    Collection("Strigiformes", ("Strigiformes",), "medium"),
    Collection("Sphénisciformes", ("Spheniscidae",), "medium"),
    Collection("Chéloniens", ("Testudines",), "medium"),
    Collection("Chiroptères", ("Chiroptera",), "hard"),
    Collection("Chondrichtyens", ("Chondrichthyes",), "medium"),
    Collection(
        "Marsupiaux",
        ("Diprotodontia", "Dasyuromorphia", "Didelphimorphia", "Peramelemorphia",
         "Microbiotheria", "Paucituberculata", "Notoryctemorphia"),
        "medium",
    ),
    Collection("Cervidés", ("Cervidae",), "medium"),
    Collection("Corvidés", ("Corvidae",), "hard"),
    # Toothed whales. Odontoceti is a suborder, a rank the seed doesn't fetch
    # (TAXON_RANKS), so list its families.
    Collection(
        "Odontocètes",
        ("Delphinidae", "Iniidae", "Platanistidae", "Pontoporiidae", "Lipotidae",
         "Phocoenidae", "Physeteridae", "Kogiidae", "Ziphiidae", "Monodontidae"),
        "medium",
    ),
    Collection("Périssodactyles", ("Perissodactyla",), "very_hard"),
    Collection("Ursidés", ("Ursidae",), "very_hard"),
    Collection("Crocodiliens", ("Crocodilia",), "very_hard"),
    Collection("Grands singes", ("Hominidae",), "extreme"),
]


# World 2, the Prehistory: groups can be clades (see milestones.py).
# Difficulties computed the same way as world 1's, on world 2's pool.
PREHISTORY_COLLECTIONS = [
    Collection("Plésiosaures", ("Plesiosauria",), "easy", 2),
    Collection("Ptérodactyloïdes", ("Pterodactyloidea",), "easy", 2),
    Collection("Crocodylomorphes", ("Crocodylomorpha",), "easy", 2),
    # Archosaurs that are neither crocodiles, dinosaurs nor pterosaurs.
    Collection(
        "Archosaures primitifs",
        ("Archosauriformes",),
        "easy",
        2,
        ("Crocodylomorpha", "Dinosauria", "Pterosauria"),
    ),
    Collection("Artiodactyles", ("Artiodactyla",), "easy", 2, ("Cetacea",)),
    Collection("Temnospondyles", ("Temnospondyli",), "easy", 2),
    Collection("Périssodactyles", ("Perissodactyla",), "easy", 2),
    Collection("Cétacés", ("Cetacea",), "easy", 2),
    Collection("Caniformes", ("Caniformia",), "easy", 2),
    Collection("Ichthyosaures", ("Ichthyopterygia",), "easy", 2),
    Collection("Oiseaux", ("Aves",), "easy", 2),
    Collection("Arthropodes du Cambrien", ("Dinocaridida", "Lobopodia", "Artiopoda"), "medium", 2),
    Collection("Marsupiaux", ("Metatheria",), "medium", 2),
    Collection("Requins et raies", ("Chondrichthyes",), "medium", 2),
    Collection("Poissons à nageoires charnues", ("Sarcopterygii",), "medium", 2, ("Tetrapoda", *EARLY_TETRAPODS)),
    Collection("Primates", ("Primates",), "medium", 2),
    Collection("Proboscidiens", ("Proboscidea",), "medium", 2),
    Collection("Gorgonopsiens", ("Gorgonopsia",), "medium", 2),
    Collection("Mosasaures", ("Mosasauria",), "medium", 2),
    Collection("Chélicérates", ("Chelicerata",), "medium", 2),
    Collection("Félidés et nimravidés", ("Felidae", "Nimravidae", "Barbourofelidae"), "medium", 2),
    Collection(
        "Pélycosaures",
        ("Pelycosauria", "Sphenacodontidae", "Caseidae", "Edaphosauridae", "Ophiacodontidae", "Varanopidae"),
        "medium",
        2,
    ),
    Collection("Cynodontes", ("Cynodontia",), "medium", 2, ("Mammalia",)),
    Collection("Xénarthres", ("Xenarthra",), "medium", 2),
    Collection("Dicynodontes", ("Dicynodontia",), "hard", 2),
    Collection("Dinocéphales", ("Dinocephalia",), "hard", 2),
    Collection("Placodermes", ("Placodermi",), "hard", 2),
    Collection("Céphalopodes", ("Cephalopoda",), "very_hard", 2),
    Collection("Ongulés d'Amérique du Sud", ("Meridiungulata", "Notoungulata", "Litopterna"), "very_hard", 2),
    Collection("Tortues", ("Testudinata", "Pantestudines"), "very_hard", 2),
    Collection(
        "Créodontes",
        ("Creodonta", "Hyaenodonta", "Oxyaenidae", "Hyaenodontidae"),
        "extreme",
        2,
    ),
]

COLLECTIONS_BY_WORLD = {1: COLLECTIONS, 2: PREHISTORY_COLLECTIONS}
ALL_COLLECTIONS = [c for group in COLLECTIONS_BY_WORLD.values() for c in group]


def collections_of(world: int) -> list[Collection]:
    """A world's collections, in display order."""
    return COLLECTIONS_BY_WORLD.get(world, [])


def progress(species: list[Animal], collection: Collection) -> int:
    """How many of `species` (distinct animals) count toward `collection`."""
    return sum(collection.includes(a) for a in species)


def completed(species: list[Animal]) -> list[Collection]:
    # Species are one world's: other worlds' collections include none of them.
    return [a for a in ALL_COLLECTIONS if progress(species, a) >= COLLECTION_TARGET]


def total_bonus(species: list[Animal]) -> int:
    """Reserve income bonus in %, summed over completed collections."""
    return sum(a.bonus for a in completed(species))


async def rescued_species(session: AsyncSession, guild_id: int, user_id: int) -> list[Animal]:
    """The distinct animals a player currently owns. Completion is computed
    from this, so trading away the last copy of a species can undo an collection."""
    stmt = (
        select(Animal)
        .where(
            Animal.id.in_(
                select(Rescue.animal_id).where(Rescue.guild_id == guild_id, Rescue.user_id == user_id)
            )
        )
    )
    return list((await session.execute(stmt)).scalars().all())
