"""How a fight is told (bot/combat.py plays it whole, `show_fight` in
fights.py posts it), under its GIF (bot/fight_gif.py) if there is one: one
page per round, with every action in order and the hit points at its end, and
a summary of the whole fight. Works for any number of enemies (FightResult.enemies). Not a cog."""

from dataclasses import dataclass, field

import discord

from ..combat import BACK, FRONT, ROW_LABEL, Event, FightResult, Fighter, Round
from ..items import ITEM
from .rolls import format_number

BAR_CELLS = 10
SMALL_BAR = 5  # the team's
ROW_ICON = {FRONT: "🛡️", BACK: "🏹"}
LOG_CHARS = 2600  # of a round's log on a page (the description holds 4096, an embed 6000)
FIELD_CHARS = 1000


def bar(hp: int, max_hp: int, cells: int = BAR_CELLS) -> str:
    filled = -(-cells * hp // max_hp) if hp > 0 else 0  # rounded up: a sliver of life shows
    return "▰" * filled + "▱" * (cells - filled)


@dataclass
class Scene:
    """What every page shares."""
    title: str
    color: discord.Color
    note: str = ""  # the boss's ability, small on every page
    result: list[str] = field(default_factory=list)  # result, loot and what comes next
    headline: int = 1  # how many of these lines every round's page repeats


def fighter_names(result: FightResult) -> dict[int, str]:
    """By id(fighter): the names, numbered when several share one."""
    counts, seen, names = {}, {}, {}
    for f in result.fighters:
        counts[f.name] = counts.get(f.name, 0) + 1
    for f in result.fighters:
        seen[f.name] = seen.get(f.name, 0) + 1
        names[id(f)] = discord.utils.escape_markdown(f.name) + (f" #{seen[f.name]}" if counts[f.name] > 1 else "")
    return names


def action_line(event: Event, names: dict[int, str]) -> str:
    """Who does what to whom, with the engine's annotations; "" for a detail
    already in another event's line."""
    if not event.text:
        return ""
    actor, target = event.actor, event.target
    if event.kind in ("attack", "crit", "hurt") and actor is not None and target is not None:
        _, found, rest = event.text.partition(actor.name + " ")
        verb, matched, extra = rest.partition(f" {target.name} : -{event.amount}")
        if not found or not matched:
            return event.text
        icon = "🎯" if event.kind == "crit" else "🔻" if event.kind == "hurt" else "⚔️"
        detail = " · critique" if event.kind == "crit" else ""
        if verb != "attaque":
            detail += f" · {verb.removesuffix(' sur')}"
        return (f"{icon} **{names[id(actor)]} → {names[id(target)]}** : "
                f"{format_number(event.amount)} dégâts{detail}{extra}")
    if event.kind == "dodge" and actor is not None and target is not None:
        return f"💨 **{names[id(actor)]} → {names[id(target)]}** : esquivé"
    return event.text  # effects, heals, blocks, sweeps and revivals


def _split(lines: list[str], size: int) -> list[str]:
    """The lines joined into texts of at most `size` characters, none cut."""
    texts = []
    for line in lines:
        if texts and len(texts[-1]) + 1 + len(line) <= size:
            texts[-1] += "\n" + line
        else:
            texts.append(line)
    return texts


def _add_lines(embed: discord.Embed, name: str, lines: list[str]) -> None:
    for i, text in enumerate(_split(lines, FIELD_CHARS)):
        embed.add_field(name=name if i == 0 else "\u200b", value=text, inline=False)


def _enemies_title(result: FightResult, enemy_hp: list[int]) -> str:
    count = sum(hp >= 0 for hp in enemy_hp)  # -1: not arrived yet
    return "👑 Boss" if result.boss.boss and count == 1 else "⚔️ Adversaire" + "s" * (count > 1)


def by_row(fighters: list[Fighter], shown: dict[int, str]) -> list[str]:
    """Each one's text (by id, only those to show), under its row's name when there are two rows."""
    rows = [[shown[id(f)] for f in fighters if f.row == row and id(f) in shown] for row in (FRONT, BACK)]
    if not all(rows):
        return rows[0] + rows[1]
    return [f"-# {ROW_ICON[FRONT]} {ROW_LABEL[FRONT]}", *rows[0], f"-# {ROW_ICON[BACK]} {ROW_LABEL[BACK]}", *rows[1]]


def _picture(embed: discord.Embed, result: FightResult) -> None:
    if result.boss.image:
        embed.set_thumbnail(url=result.boss.image)


# ---------------------------------------------------------------- round by round


def _round_embed(result: FightResult, scene: Scene, rnd: Round, header: str, log: str) -> discord.Embed:
    names = fighter_names(result)
    embed = discord.Embed(
        title=scene.title, color=scene.color,
        description="\n".join([*scene.result[:scene.headline], "", f"__**{header}**__", log, *filter(None, [scene.note])]),
    )
    embed.add_field(name=_enemies_title(result, rnd.enemy_hp), inline=False, value="\n".join(by_row(result.enemies, {
        id(f): f"{'👑 ' if f.boss else ''}{f.emoji} **{names[id(f)]}** · "
        + (f"{bar(min(hp, f.max_hp), f.max_hp)} {format_number(hp)}/{format_number(f.max_hp)} PV" if hp > 0 else "☠️ KO")
        for f, hp in zip(result.enemies, rnd.enemy_hp) if hp >= 0
    })))
    caps = rnd.team_max_hp or [f.max_hp for f in result.team]
    for row in (FRONT, BACK):
        members = [
            f"{f.emoji} **{names[id(f)]}** · "
            + (f"{bar(min(hp, cap), cap, SMALL_BAR)} {format_number(hp)}/{format_number(cap)} PV" if hp > 0 else "☠️ KO")
            for f, hp, cap in zip(result.team, rnd.team_hp, caps) if f.row == row
        ]
        if members:
            _add_lines(embed, f"{ROW_ICON[row]} {ROW_LABEL[row]}", members)
    _picture(embed, result)
    return embed


def round_pages(result: FightResult, scene: Scene) -> list[discord.Embed]:
    """One page per round, more for a round too long for one."""
    names = fighter_names(result)
    pages = []
    for rnd in result.rounds:
        lines = [line for e in rnd.events if (line := action_line(e, names))] or ["Aucune action."]
        logs = _split(lines, LOG_CHARS)
        for i, log in enumerate(logs, 1):
            header = rnd.header.strip("*") + (f" ({i}/{len(logs)})" if len(logs) > 1 else "")
            pages.append(_round_embed(result, scene, rnd, header, log))
    for i, page in enumerate(pages, 1):
        page.set_footer(text=f"Page {i}/{len(pages)} · PV à la fin du tour")
    return pages


# ---------------------------------------------------------------- the whole fight


def _count(result: FightResult, *kinds: str) -> list[Event]:
    return [e for rnd in result.rounds for e in rnd.events if e.kind in kinds]


def _fell_in(result: FightResult, f: Fighter) -> str:
    """" (Tour 4)", the last time it fell."""
    for rnd in reversed(result.rounds):
        if any(e.kind in ("ko", "fall") and e.target is f for e in rnd.events):
            return f" ({rnd.header.strip('*')})"
    return ""


def _fighter_summary(result: FightResult, f: Fighter, hp: int, name: str) -> str:
    dealt = sum(e.amount for e in _count(result, "attack", "crit", "effect", "hurt") if e.actor is f)
    taken = sum(e.amount for e in _count(result, "attack", "crit", "effect", "hurt") if e.target is f)
    crits = sum(e.actor is f for e in _count(result, "crit"))
    dodges = sum(e.target is f for e in _count(result, "dodge"))
    state = f"{format_number(hp)}/{format_number(f.max_hp)} PV" if hp > 0 else f"☠️ KO{_fell_in(result, f)}"
    parts = [f"⚔️ {format_number(dealt)}", f"💥 {format_number(taken)}"]
    if crits:
        parts.append(f"🎯 {crits}")
    if dodges:
        parts.append(f"💨 {dodges}")
    return f"{'👑 ' if f.boss else ''}{f.emoji} **{name}** · {state}\n{' · '.join(parts)}"


def summary_embed(result: FightResult, scene: Scene) -> discord.Embed:
    """The result and the loot, then what each fighter and each item did."""
    names = fighter_names(result)
    last = result.rounds[-1] if result.rounds else None
    dealt = _count(result, "attack", "crit", "effect")
    rounds = sum(r.header.startswith("**Tour") for r in result.rounds)
    totals = [
        f"⏱️ {rounds} tour{'s' * (rounds > 1)}",
        f"⚔️ {format_number(sum(e.amount for e in dealt))} dégâts infligés",
        f"💥 {format_number(sum(e.amount for e in _count(result, 'hurt')))} subis",
        f"💚 {format_number(sum(e.amount for e in _count(result, 'heal')))} PV soignés",
    ]
    embed = discord.Embed(
        title=f"{scene.title} · Récap", color=scene.color,
        description="\n".join([*scene.result, "", " · ".join(totals), *filter(None, [scene.note])]),
    )
    team = [_fighter_summary(result, f, hp, names[id(f)])
            for f, hp in zip(result.team, last.team_hp if last else [f.hp for f in result.team])]
    shared = sum(e.amount for e in dealt if e.actor is None)
    if shared:
        team.append(f"🦂 Venin, brûlures et autres effets d'équipe · ⚔️ {format_number(shared)}")
    _add_lines(embed, "🐾 Ton équipe", team)
    enemy_hp = last.enemy_hp if last else [f.hp for f in result.enemies]
    _add_lines(embed, _enemies_title(result, enemy_hp), by_row(result.enemies, {
        id(f): _fighter_summary(result, f, hp, names[id(f)]) for f, hp in zip(result.enemies, enemy_hp) if hp >= 0
    }))
    def told(metrics: dict[str, int]) -> str:
        return " · ".join(f"{format_number(value)} {label}" for label, value in metrics.items())

    abilities = [f"**{key}** : {told(metrics)}" for key, metrics in result.ability_stats.items()]
    if abilities:
        _add_lines(embed, "✨ Effets des capacités", abilities)
    items = [
        (f"{ITEM[key].emoji} **{ITEM[key].label}**" if key in ITEM else key) + f" : {told(metrics)}"
        for key, metrics in result.item_stats.items()
    ]
    if items:
        _add_lines(embed, "🎒 Effets des items", items)
    embed.set_footer(text="⚔️ infligés · 💥 subis · 🎯 critiques · 💨 esquives"
                          + (" · Les simples bonus de stats ne sont pas comptés." if items or abilities else ""))
    _picture(embed, result)
    return embed
