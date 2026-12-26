"""How a fight is animated (bot/combat.py plays it whole, then one message is
edited frame by frame). Several styles, to compare on the test bot
(`!fight <style>`, default FIGHT_ANIMATION):

- a, classic: every round, health bars and the round's last actions;
- b, board: every round, one box per fighter with what happened to it;
- d, highlights: only the fight's big moments, each with the picture of the
  animal involved;
- t, tactical: enemy, directional attacks, front/back rows, full replay on demand;
- f, journal: the whole log scrolling in a coloured code block (ANSI, which
  Discord only colours on desktop).

Every style takes a list of enemies (FightResult.enemies). Not a cog."""

from dataclasses import dataclass

import discord

from ..combat import BACK, FRONT, ROW_LABEL, Event, FightResult, Fighter
from ..emojis import plain
from .rolls import format_number

BAR_CELLS = 10
SMALL_BAR = 5  # in a board's box or a moment's team list
NAME_CHARS = 16
SEPARATOR = "──────────────"
SHOWN_LINES = 6  # classic: actions shown per round


def bar(hp: int, max_hp: int, cells: int = BAR_CELLS) -> str:
    filled = -(-cells * hp // max_hp) if hp > 0 else 0  # rounded up: a sliver of life shows
    return "▰" * filled + "▱" * (cells - filled)


def short(name: str) -> str:
    return name if len(name) <= NAME_CHARS else name[: NAME_CHARS - 1] + "."


def fighter_line(f: Fighter, hp: int, cells: int = BAR_CELLS, numbers: bool = True) -> str:
    if hp <= 0:
        return f"{f.emoji} {short(f.name)} · ☠️ KO"
    line = f"{f.emoji} {short(f.name)} `{bar(hp, f.max_hp, cells)}`"
    return line + (f" {format_number(hp)}/{format_number(f.max_hp)}" if numbers else "")


@dataclass
class Scene:
    """What every frame shares."""
    title: str  # "⚔️ X attaque Y"
    color: discord.Color
    traits: str  # the active ones
    team_hp: list[int]  # at the start
    enemy_hp: list[int]
    note: str  # the opening frame's line


def _split(result: FightResult, hp: tuple[int, ...]) -> tuple[list[int], list[int]]:
    """An event's hit points as (team, enemies)."""
    n = len(result.team)
    return list(hp[:n]), list(hp[n:])


def _rows(result: FightResult, team_hp: list[int], cells: int = BAR_CELLS, numbers: bool = True) -> list[str]:
    rows = []
    for row in (FRONT, BACK):
        members = [(f, hp) for f, hp in zip(result.team, team_hp) if f.row == row]
        if members:
            rows.append(f"__{ROW_LABEL[row]}__")
            rows += [fighter_line(f, hp, cells, numbers) for f, hp in members]
    return rows


def _enemy_lines(result: FightResult, enemy_hp: list[int]) -> list[str]:
    return [fighter_line(e, hp) for e, hp in zip(result.enemies, enemy_hp)]


def _embed(scene: Scene, description: str, color: discord.Color | None = None) -> discord.Embed:
    return discord.Embed(title=scene.title, description=_with_traits(description, scene), color=color or scene.color)


def _with_traits(description: str, scene: Scene) -> str:
    """The active traits under it, in small: a footer can't show custom emojis."""
    traits = f"\n-# Traits : {scene.traits}"
    return description[:4096 - len(traits)] + traits


def _picture(f: Fighter | None) -> str | None:
    return f.image if f else None


# ---------------------------------------------------------------- what matters

# How much an event deserves to be shown (highlights, the board's caption).
PRIORITY = {
    "fall": 100, "ko": 90, "revive": 88, "item": 70, "sweep": 50, "skip": 45, "crit": 40,
    "block": 30, "effect": 25, "dodge": 15, "heal": 12, "attack": 10, "hurt": 10,
}


def _ko_text(events: list[Event], index: int) -> str:
    """A KO's line: the hit that caused it (its own text is empty)."""
    ko = events[index]
    for e in reversed(events[:index]):
        if e.kind == "hurt" and e.target is ko.target and e.text:
            return e.text
    return f"☠️ {ko.target.name} est KO !"


def _text(events: list[Event], index: int) -> str:
    e = events[index]
    return _ko_text(events, index) if e.kind == "ko" else e.text


def _key_events(events: list[Event], count: int) -> list[int]:
    """The indexes of a round's `count` most notable events, in order."""
    shown = [i for i, e in enumerate(events) if e.text or e.kind == "ko"]
    best = sorted(shown, key=lambda i: (PRIORITY[events[i].kind], events[i].amount), reverse=True)[:count]
    return sorted(best)


# ---------------------------------------------------------------- a: classic


def _classic(result: FightResult, scene: Scene, team_hp, enemy_hp, lines, color=None) -> discord.Embed:
    rows = _enemy_lines(result, enemy_hp) + [SEPARATOR] + _rows(result, team_hp)
    if lines:
        rows += [SEPARATOR] + lines[-SHOWN_LINES:]
    embed = _embed(scene, "\n".join(rows), color)
    if _picture(result.boss):
        embed.set_thumbnail(url=result.boss.image)
    return embed


def classic_frames(result: FightResult, scene: Scene) -> list[discord.Embed]:
    frames = [_classic(result, scene, scene.team_hp, scene.enemy_hp, [scene.note])]
    for rnd in result.rounds:
        frames.append(_classic(result, scene, rnd.team_hp, rnd.enemy_hp, [rnd.header] + rnd.lines))
    return frames


def classic_final(result: FightResult, scene: Scene, team_hp, enemy_hp, lines, color) -> discord.Embed:
    return _classic(result, scene, team_hp, enemy_hp, lines, color)


# ---------------------------------------------------------------- b: board


def _marks(f: Fighter, events: list[Event], enemy: bool) -> str:
    """What happened to a fighter this round, in icons."""
    marks = []
    dealt = sum(e.amount for e in events if e.actor is f and e.kind in ("attack", "crit", "effect"))
    if enemy:
        taken = sum(e.amount for e in events if e.target is f and e.kind in ("attack", "crit", "effect"))
    else:
        taken = sum(e.amount for e in events if e.target is f and e.kind == "hurt")
    if dealt:
        marks.append(f"⚔️ {format_number(dealt)}")
    if any(e.actor is f and e.kind == "crit" for e in events):
        marks.append("🎯")
    if taken:
        marks.append(f"💥 -{format_number(taken)}")
    if any(e.target is f and e.kind == "dodge" for e in events):
        marks.append("💨")
    if any(e.target is f and e.kind == "block" for e in events):
        marks.append("🛡️")
    healed = sum(e.amount for e in events if e.target is f and e.kind == "heal")
    if healed:
        marks.append(f"💚 +{format_number(healed)}")
    elif not enemy and any(e.kind == "heal" and e.target is None for e in events):
        marks.append("💚")  # the fern heals everyone
    if any(e.actor is f and e.kind == "item" for e in events):
        marks.append("✨")
    if any(e.actor is f and e.kind == "revive" for e in events):
        marks.append("🥚")
    if any(e.actor is f and e.kind == "sweep" for e in events):
        marks.append("🌪️")
    if any(e.actor is f and e.kind == "skip" for e in events):
        marks.append("💫")
    return " ".join(marks) or "\u200b"


def _box(f: Fighter, hp: int, events: list[Event], enemy: bool) -> tuple[str, str]:
    name = f"{f.emoji} {short(f.name)}"
    if hp <= 0:
        state = "☠️ KO"
    else:
        state = f"`{bar(hp, f.max_hp, SMALL_BAR)}` {format_number(hp)}"
    return name, f"{state}\n{_marks(f, events, enemy)}"


def _add_boxes(embed: discord.Embed, boxes: list[tuple[str, str]]) -> None:
    """Inline fields, three to a line, the last line padded so the next
    section starts on its own line."""
    for name, value in boxes:
        embed.add_field(name=name, value=value, inline=True)
    for _ in range(-len(boxes) % 3):
        embed.add_field(name="\u200b", value="\u200b", inline=True)


def _board(result: FightResult, scene: Scene, team_hp, enemy_hp, events: list[Event], caption: list[str],
           color=None) -> discord.Embed:
    embed = _embed(scene, "\n".join(caption), color)
    _add_boxes(embed, [_box(e, hp, events, True) for e, hp in zip(result.enemies, enemy_hp)])
    for row in (FRONT, BACK):
        members = [(f, hp) for f, hp in zip(result.team, team_hp) if f.row == row]
        if members:
            embed.add_field(name=f"__{ROW_LABEL[row]}__", value="\u200b", inline=False)
            _add_boxes(embed, [_box(f, hp, events, False) for f, hp in members])
    if _picture(result.boss):
        embed.set_image(url=result.boss.image)
    return embed


def board_frames(result: FightResult, scene: Scene) -> list[discord.Embed]:
    frames = [_board(result, scene, scene.team_hp, scene.enemy_hp, [], [scene.note])]
    for rnd in result.rounds:
        caption = [rnd.header] + [_text(rnd.events, i) for i in _key_events(rnd.events, 2)]
        frames.append(_board(result, scene, rnd.team_hp, rnd.enemy_hp, rnd.events, caption))
    return frames


def board_final(result: FightResult, scene: Scene, team_hp, enemy_hp, lines, color) -> discord.Embed:
    return _board(result, scene, team_hp, enemy_hp, [], lines, color)


# ---------------------------------------------------------------- d: highlights

MOMENTS = 7  # big moments shown at most
MAX_OF_KIND = {"ko": 3, "sweep": 2, "crit": 3, "dodge": 1, "block": 2, "skip": 1, "effect": 2, "heal": 1}
FILLERS = ("attack", "hurt", "heal")  # only to fill a dull fight's first moments
MOMENT_TITLE = {
    "fall": "☠️ {target} tombe !",
    "ko": "☠️ {target} est KO !",
    "revive": "🥚 {actor} revient au combat !",
    "item": "✨ Effet spécial !",
    "sweep": "🌪️ {actor} frappe toute l'équipe !",
    "skip": "💫 {actor} perd son tour",
    "crit": "🎯 Coup critique !",
    "block": "🛡️ Paré !",
    "effect": "🔥 Dégâts directs",
    "dodge": "💨 Esquive !",
    "attack": "💥 Gros coup !",
    "hurt": "💢 Coup dur",
    "heal": "💚 Soins",
}
MOMENT_COLOR = {
    "fall": discord.Color.gold(), "ko": discord.Color.dark_grey(), "revive": discord.Color.green(),
    "item": discord.Color.purple(), "sweep": discord.Color.red(), "skip": discord.Color.blue(),
    "crit": discord.Color.gold(), "block": discord.Color.teal(), "effect": discord.Color.orange(),
    "dodge": discord.Color.blue(), "heal": discord.Color.green(), "hurt": discord.Color.red(),
}


@dataclass
class Moment:
    header: str  # the round's
    event: Event
    text: str


def pick_moments(result: FightResult) -> list[Moment]:
    """The fight's MOMENTS most notable events, in order."""
    candidates = []  # (priority, amount, order, moment)
    order = 0
    for rnd in result.rounds:
        for i, e in enumerate(rnd.events):
            order += 1
            if not e.text and e.kind != "ko":
                continue  # a detail of another event
            if e.kind == "hurt" and "☠️ KO" in e.text:
                continue  # its KO tells it
            candidates.append((PRIORITY[e.kind], e.amount, order, Moment(rnd.header, e, _text(rnd.events, i))))
    chosen, per_kind, texts = [], {}, set()
    # Most notable first, the earliest among equals.
    for prio, amount, order, moment in sorted(candidates, key=lambda c: (-c[0], -c[1], c[2])):
        kind = moment.event.kind
        if kind in FILLERS and len(chosen) >= 3 or moment.text in texts:
            continue  # plain hits only fill a dull fight; the same line once
        if per_kind.get(kind, 0) >= MAX_OF_KIND.get(kind, MOMENTS):
            continue
        per_kind[kind] = per_kind.get(kind, 0) + 1
        texts.add(moment.text)
        chosen.append((order, moment))
        if len(chosen) == MOMENTS:
            break
    return [m for _, m in sorted(chosen, key=lambda c: c[0])]


def _subject(e: Event, result: FightResult) -> Fighter | None:
    """Whose picture a moment shows."""
    if e.kind in ("ko", "fall", "block"):
        return e.target
    if e.kind in ("sweep", "skip", "hurt"):
        return e.actor
    return e.actor or result.boss


def _moment(result: FightResult, scene: Scene, moment: Moment) -> discord.Embed:
    e = moment.event
    names = {"actor": e.actor.name if e.actor else "", "target": e.target.name if e.target else ""}
    team_hp, enemy_hp = _split(result, e.hp)
    lines = [moment.text, ""] + _enemy_lines(result, enemy_hp) + [SEPARATOR]
    lines += _rows(result, team_hp, SMALL_BAR, numbers=False)
    embed = discord.Embed(
        title=MOMENT_TITLE[e.kind].format(**names), description=_with_traits("\n".join(lines), scene),
        color=MOMENT_COLOR.get(e.kind, scene.color),
    )
    embed.set_author(name=f"{scene.title} · {moment.header.strip('*')}")
    subject = _subject(e, result)
    if _picture(subject):
        embed.set_image(url=subject.image)
    return embed


def highlight_frames(result: FightResult, scene: Scene) -> list[discord.Embed]:
    lines = [scene.note, ""] + _enemy_lines(result, scene.enemy_hp) + [SEPARATOR] + _rows(result, scene.team_hp)
    opening = _embed(scene, "\n".join(lines))
    if _picture(result.boss):
        opening.set_image(url=result.boss.image)
    return [opening] + [_moment(result, scene, m) for m in pick_moments(result)]


def highlight_final(result: FightResult, scene: Scene, team_hp, enemy_hp, lines, color) -> discord.Embed:
    rows = _enemy_lines(result, enemy_hp) + [SEPARATOR] + _rows(result, team_hp) + [SEPARATOR] + lines
    embed = _embed(scene, "\n".join(rows), color)
    if _picture(result.boss):
        embed.set_thumbnail(url=result.boss.image)
    return embed


# ---------------------------------------------------------------- f: journal

ESC = "\u001b"
# ANSI styles Discord knows (format;colour): 1 bold, 4 underline; 31 red,
# 32 green, 33 yellow, 34 blue, 35 pink, 36 cyan, 37 white.
JOURNAL_STYLE = {
    "crit": "1;33", "hurt": "0;31", "ko": "1;31", "dodge": "0;34", "block": "0;34", "heal": "0;32",
    "revive": "1;32", "item": "0;35", "effect": "0;33", "sweep": "1;31", "skip": "0;36", "fall": "1;4;33",
}
JOURNAL_CHARS = 3300  # of the code block at most, escapes included (the description holds 4096)


def _paint(text: str, style: str | None) -> str:
    text = plain(text.replace("**", ""))  # a code block shows no custom emoji
    return f"{ESC}[{style}m{text}{ESC}[0m" if style else text


def _journal_lines(result: FightResult, upto: int) -> list[str]:
    """The log of the first `upto` rounds, coloured."""
    lines = []
    for rnd in result.rounds[:upto]:
        lines.append(_paint(f"── {rnd.header.strip('*')} ──", "1;36"))
        for e in rnd.events:
            if e.text:
                kind = "ko" if e.kind == "hurt" and "☠️ KO" in e.text else e.kind
                lines.append(_paint(e.text, JOURNAL_STYLE.get(kind)))
    return lines


def _journal(result: FightResult, scene: Scene, team_hp, enemy_hp, log: list[str], after: list[str],
             color=None) -> discord.Embed:
    status = _enemy_lines(result, enemy_hp) + [SEPARATOR] + _rows(result, team_hp, SMALL_BAR)
    around = _with_traits("\n".join(status + ["```ansi\n\n```"] + after), scene)
    room = min(JOURNAL_CHARS, 4096 - len(around))
    kept, size = [], 0
    for line in reversed(log):  # the end of the log, as much as fits
        size += len(line) + 1
        if size > room:
            break
        kept.append(line)
    block = "```ansi\n" + "\n".join(reversed(kept) or [" "]) + "\n```"
    embed = _embed(scene, "\n".join(status + [block] + after), color)
    if _picture(result.boss):
        embed.set_thumbnail(url=result.boss.image)
    return embed


def journal_frames(result: FightResult, scene: Scene) -> list[discord.Embed]:
    frames = [_journal(result, scene, scene.team_hp, scene.enemy_hp, [_paint(scene.note, "0;36")], [])]
    for n, rnd in enumerate(result.rounds, 1):
        frames.append(_journal(result, scene, rnd.team_hp, rnd.enemy_hp, _journal_lines(result, n), []))
    return frames


def journal_final(result: FightResult, scene: Scene, team_hp, enemy_hp, lines, color) -> discord.Embed:
    return _journal(result, scene, team_hp, enemy_hp, _journal_lines(result, len(result.rounds)), lines, color)


# ---------------------------------------------------------------- t: tactical arena
# One text-only frame per round; full chronological replay on demand.

TACTICAL_LINES = 8
TACTICAL_CHARS = 900
TACTICAL_DIVIDER = "━━━━━━━━━━"


def _tactical_zone(title: str) -> str:
    # Full-width, non-inline fields, with a visible divider on mobile too.
    return f"{title}\n{TACTICAL_DIVIDER}"


def _tactical_names(result: FightResult) -> dict[int, str]:
    counts = {}
    for fighter in result.fighters:
        counts[fighter.name] = counts.get(fighter.name, 0) + 1
    seen, names = {}, {}
    for fighter in result.fighters:
        seen[fighter.name] = seen.get(fighter.name, 0) + 1
        name = discord.utils.escape_markdown(fighter.name)
        if counts[fighter.name] > 1:
            name += f" #{seen[fighter.name]}"
        names[id(fighter)] = name
    return names


def _tactical_action(event: Event, names: dict[int, str]) -> str:
    """Explicit source -> target for hits; preserve the engine's annotations."""
    if not event.text:
        return ""  # KO and embedded heals are already explained by their parent hit
    actor, target = event.actor, event.target
    if event.kind in ("attack", "crit", "hurt") and actor is not None and target is not None:
        source, dest = names[id(actor)], names[id(target)]
        _, found, rest = event.text.partition(actor.name + " ")
        verb, matched, extra = rest.partition(f" {target.name} : -{event.amount}")
        if not found or not matched:
            return event.text
        icon = "🎯" if event.kind == "crit" else "🔻" if event.kind == "hurt" else "⚔️"
        detail = " · critique" if event.kind == "crit" else ""
        if verb != "attaque":
            detail += f" · {verb.removesuffix(' sur')}"
        return f"{icon} **{source} → {dest}** : {format_number(event.amount)} dégâts{detail}{extra}"
    if event.kind == "dodge" and actor is not None and target is not None:
        return f"💨 **{names[id(actor)]} → {names[id(target)]}** : esquivé"
    # Named effects, heals, blocks, sweeps and revivals are already readable.
    return event.text


def _tactical_entries(result: FightResult, rnd) -> list[tuple[int, str]]:
    names = _tactical_names(result)
    return [(PRIORITY.get(event.kind, 0), line)
            for event in rnd.events if (line := _tactical_action(event, names))]


def _tactical_chunks(lines: list[str]) -> list[list[str]]:
    chunks = [[]]
    length = 0
    for line in lines:
        line = line if len(line) <= TACTICAL_CHARS else line[:TACTICAL_CHARS - 1] + "…"
        if chunks[-1] and (len(chunks[-1]) >= TACTICAL_LINES or length + len(line) + 1 > TACTICAL_CHARS):
            chunks.append([])
            length = 0
        chunks[-1].append(line)
        length += len(line) + 1
    return chunks


def _tactical_board(result: FightResult, scene: Scene, team_hp, enemy_hp, team_max,
                    header: str, actions: list[str], *, totals: str = "", note: str = "",
                    color=None, after: list[str] | None = None) -> discord.Embed:
    names = _tactical_names(result)
    embed = _embed(scene, f"**{header}**" + (f"\n{note}" if note else ""), color)
    enemies = []
    for f, hp in zip(result.enemies, enemy_hp):
        hp = max(0, hp)
        state = (f"{bar(min(hp, f.max_hp), f.max_hp)} {format_number(hp)}/{format_number(f.max_hp)} PV"
                 if hp else "☠️ 0 PV")
        enemies.append(f"{'👑 ' if f.boss else ''}{f.emoji} **{names[id(f)]}**\n{state}")
    embed.add_field(name=_tactical_zone("👑 BOSS" if result.boss.boss else "🦴 ADVERSAIRE" + "S" * (len(result.enemies) > 1)), value=("\n".join(enemies) or "—")[:1024], inline=False)
    # Keep the three arena zones adjacent and in the same order on every frame,
    # even if a row is empty. The variable-length action log lives below them.
    for row in (FRONT, BACK):
        members = []
        for f, hp, cap in zip(result.team, team_hp, team_max):
            if f.row != row:
                continue
            state = (f"{bar(min(hp, cap), cap, SMALL_BAR)} {format_number(hp)}/{format_number(cap)} PV"
                     if hp > 0 else "☠️ KO")
            members.append(f"{f.emoji} **{names[id(f)]}** · {state}")
        visible = []
        for line in members:
            if len("\n".join(visible + [line])) > 970:
                break
            visible.append(line)
        if len(visible) < len(members):
            visible.append(f"… {len(members) - len(visible)} autre(s)")
        title = f"{'🛡️' if row == FRONT else '🏹'} RANGÉE {ROW_LABEL[row].upper()}"
        embed.add_field(name=_tactical_zone(title),
                        value="\n".join(visible) or "*Aucun combattant*", inline=False)
    if actions:
        for i, chunk in enumerate(_tactical_chunks(actions)):
            embed.add_field(name=_tactical_zone("⚔️ ÉCHANGES · ordre des actions") if i == 0 else "Suite",
                            value="\n".join(chunk), inline=False)
    if totals:
        embed.add_field(name="Bilan du tour", value=totals, inline=False)
    if after:
        text = "\n".join(after)
        for i in range(0, min(len(text), 2000), 1000):
            embed.add_field(name="🎁 Résultat" if i == 0 else "Suite du résultat",
                            value=text[i:i + 1000], inline=False)
    return embed


def _tactical_totals(rnd) -> str:
    dealt = sum(e.amount for e in rnd.events if e.kind in ("attack", "crit", "effect"))
    taken = sum(e.amount for e in rnd.events if e.kind == "hurt")
    healed = sum(e.amount for e in rnd.events if e.kind == "heal")
    return f"⚔️ {format_number(dealt)} infligés · 💥 {format_number(taken)} subis · 💚 {format_number(healed)} soignés"


def tactical_round(result: FightResult, scene: Scene, rnd, actions: list[str],
                   note: str = "") -> discord.Embed:
    return _tactical_board(result, scene, rnd.team_hp, rnd.enemy_hp,
                           rnd.team_max_hp or [f.max_hp for f in result.team],
                           rnd.header.strip("*"), actions or ["Aucune action."],
                           totals=_tactical_totals(rnd),
                           note="PV à la fin de cette étape." + (f" {note}" if note else ""))


def tactical_frames(result: FightResult, scene: Scene) -> list[discord.Embed]:
    opening = _tactical_board(result, scene, scene.team_hp, scene.enemy_hp,
                              result.initial_team_hp or [f.max_hp for f in result.team],
                              "Début du combat", [], note=scene.note)
    frames = [opening]
    for rnd in result.rounds:
        entries = _tactical_entries(result, rnd)
        # Keep a chronological selection: first, last, then important events.
        # All visible actions remain in the replay.
        selected = set()
        if entries:
            selected = {0, len(entries) - 1}
            for i in sorted(range(len(entries)), key=lambda i: (-entries[i][0], i)):
                if len(selected) >= TACTICAL_LINES:
                    break
                if len("\n".join(entries[j][1] for j in sorted(selected | {i}))) <= TACTICAL_CHARS:
                    selected.add(i)
        lines = [entries[i][1] for i in sorted(selected)]
        lines = _tactical_chunks(lines)[0]
        omitted = len(entries) - len(lines)
        note = f"{omitted} action(s) supplémentaire(s) dans la relecture." if omitted else ""
        frames.append(tactical_round(result, scene, rnd, lines, note))
    return frames


def tactical_replay_pages(result: FightResult, scene: Scene) -> list[discord.Embed]:
    """Only built if the player requests the full history after the fight."""
    pages = []
    for rnd in result.rounds:
        chunks = _tactical_chunks([line for _, line in _tactical_entries(result, rnd)])
        for i, lines in enumerate(chunks, 1):
            note = f"Journal {i}/{len(chunks)} de cette étape." if len(chunks) > 1 else "Journal complet."
            pages.append(tactical_round(result, scene, rnd, lines, note))
    return pages


def tactical_final(result: FightResult, scene: Scene, team_hp, enemy_hp, lines, color) -> discord.Embed:
    return _tactical_board(result, scene, team_hp, enemy_hp, [f.max_hp for f in result.team],
                           "Combat terminé", [], after=lines, color=color)


# ---------------------------------------------------------------- styles


@dataclass(frozen=True)
class Style:
    key: str
    label: str
    seconds: float  # between two frames
    frames: object  # (result, scene) -> list of embeds, the opening first
    final: object  # (result, scene, team_hp, enemy_hp, lines, color) -> embed


STYLES = {
    s.key: s for s in (
        Style("a", "classique", 1.5, classic_frames, classic_final),
        Style("b", "plateau", 1.5, board_frames, board_final),
        Style("d", "temps forts", 2.5, highlight_frames, highlight_final),
        Style("f", "journal", 1.5, journal_frames, journal_final),
        Style("t", "tactique", 2.2, tactical_frames, tactical_final),
    )
}
STYLE_WORDS = {"classique": "a", "plateau": "b", "temps": "d", "forts": "d", "journal": "f", "tactique": "t", "arene": "t", "arène": "t", "plateau2": "t"}


def find_style(word: str | None) -> Style | None:
    if not word:
        return None
    word = word.lower()
    return STYLES.get(word) or STYLES.get(STYLE_WORDS.get(word, ""))
