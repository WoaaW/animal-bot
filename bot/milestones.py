from dataclasses import dataclass

from .models import Animal


@dataclass(frozen=True)
class Milestone:
    """A big group of animals to rescue entirely. Unlike collections, it gives
    no reserve income."""
    label: str
    # Scientific names of orders/classes; an animal belongs to the group if its
    # Animal.taxa contains any of them.
    taxa: tuple[str, ...]
    # Shown on rolls and in /milestones, and on the profile while the milestone
    # is complete. Not a specific animal: it stands for a whole group.
    badge: str
    # The world (bot/worlds.py) whose animals it groups.
    world: int = 1
    # Taxa left out even when one of `taxa` matches (e.g. the mammals inside
    # Synapsida), so that every animal falls in one group only.
    exclude: tuple[str, ...] = ()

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


# Every animal of the pool must fall in exactly one group, smallest group first.
# The order was also the (shelved) prestige order: level N required MILESTONES[N]. Fish and reptiles
# have no usable class: Wikidata splits fish into several classes (Gadiformes
# has none at all) and nests birds inside Reptilia, so reptiles go by order.
MILESTONES = [
    Milestone(
        "Invertébrés",
        ("Insecta", "Arachnida", "Malacostraca", "Merostomata", "Bivalvia", "Cephalopoda", "Gastropoda", "Hydrozoa"),
        "🌀",
    ),
    Milestone("Amphibiens", ("Amphibia",), "💧"),
    Milestone(
        "Poissons",
        ("Actinopteri", "Actinopterygii", "Chondrichthyes", "Coelacanthi", "Dipneusti",
         "Petromyzonti", "Petromyzontida", "Cephalaspidomorphi", "Myxini", "Gadiformes", "Teleostei"),
        "🌊",
    ),
    Milestone("Reptiles", ("Squamata", "Testudines", "Crocodilia", "Rhynchocephalia"), "🏜️"),
    Milestone("Oiseaux", ("Aves",), "🪶"),
    Milestone("Mammifères", ("Mammalia",), "🐾"),
]


# World 2, the Prehistory. Its animals carry their whole lineage in taxa
# (seed.fetch_lineage), so groups can be clades. Wikidata nests birds in
# Dinosauria and Reptilia, and mammals in Synapsida, hence the exclusions.
# Smallest group first, like world 1's.
MARINE_REPTILES = ("Ichthyopterygia", "Hupehsuchia", "Sauropterygia", "Mosasauria", "Thalattosuchia")
# The first four-limbed vertebrates, some of which Wikidata doesn't attach to
# Tetrapoda (Ichthyostega, Ventastega, Elginerpeton, Hynerpeton, Tulerpeton).
EARLY_TETRAPODS = ("Stegocephalia", "Ichthyostegidae", "Elginerpetontidae", "Tulerpetidae")
PREHISTORY_MILESTONES = [
    # Early tetrapods (Ichthyostega, Acanthostega…) included: every tetrapod
    # that isn't an amniote.
    Milestone("Amphibiens", ("Tetrapoda", *EARLY_TETRAPODS), "🐸", 2, ("Amniota", "Synapsida", "Reptilia", "Sauropsida")),
    # Every vertebrate that isn't a tetrapod, Tiktaalik included.
    Milestone("Poissons", ("Vertebrata",), "🐟", 2, ("Tetrapoda", *EARLY_TETRAPODS)),
    # Birds and Archaeopteryx: Wikidata nests them in Dinosauria, the
    # dinosaurs themselves being the dinosaur tier. Not "Oiseaux": a group
    # name must be unique in its world (find_group), and that's a collection's.
    Milestone("Plumes", ("Dinosauria",), "🪶", 2),
    # Pikaia and the other non-vertebrate chordates too.
    Milestone("Invertébrés", ("Animalia",), "🐚", 2, ("Vertebrata",)),
    Milestone("Ancêtres des mammifères", ("Synapsida",), "🦎", 2, ("Mammalia",)),
    Milestone("Ptérosaures", ("Pterosauria",), "🪽", 2),
    Milestone("Reptiles marins", MARINE_REPTILES, "🦕", 2),
    Milestone("Reptiles", ("Reptilia", "Sauropsida"), "🐊", 2, ("Dinosauria", "Pterosauria", *MARINE_REPTILES)),
    Milestone("Mammifères", ("Mammalia",), "🦣", 2),
]

MILESTONES_BY_WORLD = {1: MILESTONES, 2: PREHISTORY_MILESTONES}
ALL_MILESTONES = [m for group in MILESTONES_BY_WORLD.values() for m in group]


def milestones_of(world: int) -> list[Milestone]:
    """A world's milestones, in display order."""
    return MILESTONES_BY_WORLD.get(world, [])


def required_milestone(prestige_level: int) -> Milestone | None:
    """The milestone needed to go past `prestige_level`; None at the top."""
    return MILESTONES[prestige_level] if prestige_level < len(MILESTONES) else None


def milestone_of(animal: Animal) -> Milestone | None:
    """The group an animal belongs to; None only if its taxa are missing."""
    return next((m for m in milestones_of(animal.world) if m.includes(animal)), None)


def progress(species: list[Animal], milestone: Milestone) -> int:
    """How many of `species` (distinct animals) count toward `milestone`."""
    return sum(milestone.includes(a) for a in species)


def completed(species: list[Animal], pool: list[Animal]) -> list[Milestone]:
    """Milestones whose every animal of `pool` is in `species`. Computed like
    collections, so losing a species or a new animal in the pool undoes one.
    `pool` is one world's: other worlds' milestones include none of it."""
    owned = {a.id for a in species}
    return [
        m for m in ALL_MILESTONES
        if all(a.id in owned for a in pool if m.includes(a)) and any(m.includes(a) for a in pool)
    ]
