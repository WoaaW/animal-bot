"""Informational equipment affinities; these labels never grant bonuses.

Rules describe possible interactions, not guarantees of a trigger. The combat
engine remains the source of truth. No simulation is run by a Discord menu.
"""
from dataclasses import dataclass

from .items import ITEM


FAMILIES = {
    "🎯 Prédation": ("obsidienne", "dent_requin", "griffe_faucille", "fulgurite", "pierre_aiguiser", "chaine_alimentaire", "silex", "croc_lait", "hurlement", "encre"),
    "🦂 Venin": ("dard", "ambre_poisseuse", "machoire", "pierre_aiguiser", "souffle_glaciaire", "ere_glaciaire"),
    "🛡️ Bastion": ("eclat_carapace", "os_moelle", "peau", "galet", "coquille_oeuf", "cuir_epineux", "bulle", "bouclier_ecailles", "corne_defi", "meteorite", "carbonifere", "coeur_volcan", "instinct_horde"),
    "🌿 Symbiose": ("baies", "racine", "resine", "peinture", "fougere", "os_grave", "crane_ancetre", "pangee", "cambrien"),
    "⚡ Frénésie": ("tendon", "duvet", "braise", "empreinte", "ammonite", "reflet_glace", "plume_quetzal", "fulgurite", "moustique"),
    "🔥 Brasier": ("suie", "criniere", "braise", "coeur_lave", "tendon"),
    "💫 Contrôle": ("oeil_fetero", "coeur_volcan", "ere_glaciaire", "corne_defi"),
    "🩸 Sacrifice": ("orbe_sang", "cri_ralliement", "coeur_lave", "oeuf_fossile", "sang_froid", "lazare", "dernier_geant", "meteorite", "baies", "racine"),
}


@dataclass(frozen=True)
class Affinity:
    family: str
    left: str
    right: str
    reason: str
    placement: str = "any"  # same copy, other copy, or either


AFFINITIES = (
    Affinity("🎯 Prédation", "obsidienne", "dent_requin", "Plus de chances de préparer le coup d'un allié.", "same"),
    Affinity("🎯 Prédation", "griffe_faucille", "dent_requin", "Les critiques préparent une attaque alliée.", "same"),
    Affinity("🎯 Prédation", "obsidienne", "griffe_faucille", "Plus de critiques puissants.", "same"),
    Affinity("🎯 Prédation", "griffe_faucille", "fulgurite", "Les critiques peuvent déclencher des attaques gratuites."),
    Affinity("🎯 Prédation", "obsidienne", "fulgurite", "Davantage de chances de déclencher la foudre."),
    Affinity("🦂 Venin", "dard", "ambre_poisseuse", "Le poison accélère la réduction d'Attaque."),
    Affinity("🦂 Venin", "dard", "pierre_aiguiser", "Le poison augmente la perforation."),
    Affinity("🦂 Venin", "dard", "souffle_glaciaire", "Le poison inflige davantage de dégâts."),
    Affinity("🦂 Venin", "dard", "machoire", "Combine dégâts progressifs et baisse de Défense."),
    Affinity("🛡️ Bastion", "bouclier_ecailles", "eclat_carapace", "Défense renforcée tant que le bouclier tient.", "same"),
    Affinity("🛡️ Bastion", "bouclier_ecailles", "cuir_epineux", "Les dégâts absorbés sont aussi renvoyés.", "same"),
    Affinity("🛡️ Bastion", "corne_defi", "cuir_epineux", "Attire des coups pour les renvoyer.", "same"),
    Affinity("🛡️ Bastion", "bouclier_ecailles", "meteorite", "Les dégâts absorbés alimentent l'impact final."),
    Affinity("🌿 Symbiose", "peinture", "baies", "Les soins préparent une attaque renforcée."),
    Affinity("🌿 Symbiose", "peinture", "racine", "Le soin d'urgence prépare une attaque renforcée."),
    Affinity("🌿 Symbiose", "peinture", "resine", "Les soins des alliés préparent leur attaque."),
    Affinity("🌿 Symbiose", "peinture", "fougere", "Les soins collectifs préparent les attaques."),
    Affinity("⚡ Frénésie", "tendon", "ammonite", "Plus d'attaques normales déclenchent plus de coups bonus.", "same"),
    Affinity("⚡ Frénésie", "plume_quetzal", "ammonite", "À l'arrière, la vitesse accélère les coups bonus.", "same"),
    Affinity("⚡ Frénésie", "duvet", "reflet_glace", "Une esquive donne de la jauge et une riposte.", "same"),
    Affinity("⚡ Frénésie", "tendon", "empreinte", "Les attaques successives préparent un allié à l'arrière.", "other"),
    Affinity("⚡ Frénésie", "plume_quetzal", "empreinte", "À l'arrière, les attaques rapides préparent un allié.", "other"),
    Affinity("⚡ Frénésie", "tendon", "dard", "Accumule le poison plus rapidement.", "same"),
    Affinity("⚡ Frénésie", "ammonite", "resine", "Les coups supplémentaires offrent d'autres soins.", "same"),
    Affinity("🔥 Brasier", "suie", "criniere", "La brûlure de l'un augmente les dégâts de toute l'équipe."),
    Affinity("💫 Contrôle", "coeur_volcan", "oeil_fetero", "Les ennemis étourdis subissent davantage de dégâts."),
    Affinity("💫 Contrôle", "ere_glaciaire", "oeil_fetero", "Les ennemis gelés subissent davantage de dégâts."),
    Affinity("💫 Contrôle", "corne_defi", "oeil_fetero", "Attire l'ennemi qui croisera son regard.", "same"),
    Affinity("🩸 Sacrifice", "orbe_sang", "racine", "Le sacrifice peut déclencher le soin d'urgence.", "same"),
    Affinity("🩸 Sacrifice", "orbe_sang", "baies", "Compense une partie des PV sacrifiés.", "same"),
    Affinity("🩸 Sacrifice", "orbe_sang", "coeur_lave", "Les PV bas renforcent l'Attaque.", "same"),
    Affinity("🩸 Sacrifice", "orbe_sang", "fougere", "Les soins collectifs compensent le sacrifice."),
    Affinity("🩸 Sacrifice", "orbe_sang", "meteorite", "Les PV sacrifiés alimentent l'impact final."),
    Affinity("🩸 Sacrifice", "oeuf_fossile", "corne_defi", "Une renaissance prolonge la protection.", "same"),
    Affinity("🩸 Sacrifice", "oeuf_fossile", "lazare", "Deux sources de renaissance distinctes."),
    Affinity("🩸 Sacrifice", "cri_ralliement", "dernier_geant", "Les KO définitifs renforcent le dernier survivant.", "same"),
)


def families_of(kind):
    return [family for family, kinds in FAMILIES.items() if kind in kinds]


def active_affinities(loadouts):
    """loadouts: iterable of (copy id, iterable of working item kinds)."""
    holders = {}
    for copy_id, kinds in loadouts:
        for kind in kinds:
            holders.setdefault(kind, set()).add(copy_id)
    found = []
    for rule in AFFINITIES:
        left, right = holders.get(rule.left, set()), holders.get(rule.right, set())
        if not left or not right:
            continue
        if rule.placement == "same" and not left & right:
            continue
        if rule.placement == "other" and not any(a != b for a in left for b in right):
            continue
        found.append(rule)
    return found


def suggestions(kind, loadouts, names=None):
    """Show compatible pieces already on the fighting team, optionally naming
    their carriers. Placement requirements remain explicit."""
    holders = {}
    for copy_id, kinds in loadouts:
        for k in kinds:
            holders.setdefault(k, []).append(copy_id)
    found = []
    for rule in AFFINITIES:
        other = rule.right if kind == rule.left else rule.left if kind == rule.right else None
        if other in holders:
            placement = {"same": " · même créature", "other": " · autre créature", "any": ""}[rule.placement]
            carriers = ""
            if names:
                labels = [names[i] for i in holders[other] if i in names]
                if labels:
                    carriers = " (" + ", ".join(labels[:2]) + (", …" if len(labels) > 2 else "") + ")"
            found.append(f"{ITEM[other].emoji} {ITEM[other].label}{carriers}{placement} : {rule.reason}")
    return found
