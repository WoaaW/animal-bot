import discord
from discord.ext import commands

from .. import adventures, dinosaurs, worlds
from ..config import PREFIX
from ..db import SessionLocal
from ..stats import format_stats
from ..economy import (
    CLAIM_REGEN_SECONDS,
    CURRENCY_WORD,
    UPGRADES,
    PlayerStatus,
    APPEAL,
    BASE_MAX_APPEAL,
    FOSSIL_ROLL_CHANCE,
    REROLL_CHANCE,
    WISH_BOOST_CHANCE,
    SIX_STAR_LEVEL,
    SIX_STAR_MAX_CHANCE,
    MAX_APPEAL_LEVEL,
    appeal_odds,
    buy_fossil,
    buy_upgrade,
    collect_reserve,
    currency,
    get_reserve_status,
    get_status,
    hatch_fossils,
    seconds_until_reset,
    seconds_until_day_reset,
    seconds_until_special_reset,
    upgrade_max_level,
    upgrade_maxed,
    upgrade_price,
)
from .rolls import (
    RolledAnimal,
    _bonus_lines,
    dino_pity,
    roll_embed,
    format_number,
    SIX_STAR,
    MENU_COLOR,
    RARITY_LABEL,
    RARITY_UNLOCK_LEVEL,
    format_appeal,
    format_rate,
    format_reserve_bonus,
    format_wait,
    new_dino_perks,
    rarity_initials,
    rarity_label,
    rarity_odds,
)

# The top tiers stay a surprise until a player unlocks them.
HIDDEN_TIERS = ("mythic", "dinosaur")


def _percent(pct: float) -> str:
    # French decimal comma: 53,7 %.
    return f"{pct:.{1 if pct >= 1 else 2}f} %".replace(".", ",")


def _words(status: PlayerStatus) -> dinosaurs.TierWords:
    return dinosaurs.WORDS[1 if status.first_world else 2]


def _format_odds(odds: dict[str, float], luck_level: int, world: int = 1) -> str:
    # The hidden tier keeps its "???" until the player has unlocked it, even
    # in the next level's preview.
    def label(tier: str) -> str:
        hidden = tier in HIDDEN_TIERS and luck_level < RARITY_UNLOCK_LEVEL[tier]
        return "???" if hidden else rarity_label(tier, world)

    return " · ".join(f"{label(tier)} {_percent(pct)}" for tier, pct in odds.items())


def _format_appeal_odds(odds: dict[int, float]) -> str:
    return " · ".join(
        f"{stars}{SIX_STAR if stars > BASE_MAX_APPEAL else '★'} {_percent(pct)}" for stars, pct in odds.items()
    )


def _level(status: PlayerStatus, upgrade: str) -> int:
    return {
        "rolls": status.shop_extra_rolls,
        "luck": status.luck_level,
        "claims": status.claim_slots,
        "reserve": status.reserve_slots,
        "appeal": status.appeal_level,
        "special": status.special_roll,
        "reroll": status.reroll_level,
        "wish": status.wish_boost_level,
        "fossil": status.fossil_roll_level,
    }[upgrade]


def _currency(status: PlayerStatus) -> str:
    return currency(1 if status.first_world else 2)


def _cost(status: PlayerStatus, upgrade: str) -> str:
    level = _level(status, upgrade)
    return "maximum atteint" if upgrade_maxed(upgrade, level) else f"{format_number(upgrade_price(upgrade, level))} {_currency(status)}"


def _progress(status: PlayerStatus, upgrade: str) -> str:
    """`|***-------|` 3/10: one * per level bought. In a code span, or
    Discord would read the stars as italics/bold."""
    level = _level(status, upgrade)
    max_level = upgrade_max_level(upgrade)
    if max_level is None:
        return f"Niveau **{level}**"
    return f"`|{'*' * level}{'-' * (max_level - level)}|` {level}/{max_level}"


# Shop order: cheapest first level first. Every upgrade is always shown
# (they used to unfold as peak_points reached their first price).
SHOP_ORDER = sorted(UPGRADES, key=lambda upgrade: upgrade_price(upgrade, 0))


def visible_upgrades(status: PlayerStatus) -> list[str]:
    return list(SHOP_ORDER)


def shop_embed(status: PlayerStatus) -> discord.Embed:
    next_luck = status.luck_level + 1
    world = 1 if status.first_world else 2
    kind = worlds.KINDS[world]
    unlocks = [
        "???" if tier in HIDDEN_TIERS else f"**{RARITY_LABEL[tier]}**"
        for tier, level in RARITY_UNLOCK_LEVEL.items()
        if level == next_luck
    ]
    luck_effect = f"Débloque : {', '.join(unlocks)}." if unlocks else f"Un peu plus de chances pour les {kind.many} rares."
    regen = format_wait(CLAIM_REGEN_SECONDS)

    embed = discord.Embed(
        title="Boutique",
        description=f"Tu as **{format_number(status.points)}** {_currency(status)}.",
        color=MENU_COLOR,
    )
    # upgrade -> (field name, field value). A maxed upgrade shows where the
    # player stands instead of "a → b".
    fields: dict[str, tuple[str, str]] = {}
    rolls_maxed = upgrade_maxed("rolls", _level(status, "rolls"))
    fields["rolls"] = (
        f"🔷 Rolls — {_cost(status, 'rolls')}",
        f"**{status.max_rolls}** rolls par heure." if rolls_maxed
        else f"{status.max_rolls} → **{status.max_rolls + 1}** rolls par heure.",
    )
    luck_maxed = upgrade_maxed("luck", status.luck_level)
    fields["luck"] = (
        f"🟢 Chance {'' if luck_maxed else f'niveau {next_luck} '}— {_cost(status, 'luck')}",
        ("" if luck_maxed else f"{luck_effect}\n")
        + f"Tes chances : {_format_odds(rarity_odds(status.luck_level), status.luck_level, world)}"
        + ("" if luck_maxed else
           f"\nAu niveau suivant : {_format_odds(rarity_odds(next_luck), status.luck_level, world)}"),
    )
    claims_maxed = upgrade_maxed("claims", status.claim_slots)
    fields["claims"] = (
        f"🟨 Stock de claims — {_cost(status, 'claims')}",
        (f"Garde jusqu'à **{status.max_claims}** claims" if claims_maxed
         else f"Garde jusqu'à {status.max_claims} → **{status.max_claims + 1}** claims")
        + f" (recharge : 1 claim par {regen}).",
    )
    reserve_maxed = upgrade_maxed("reserve", status.reserve_slots)
    fields["reserve"] = (
        f"🔺 Place de totem — {_cost(status, 'reserve')}",
        f"Jusqu'à **{status.max_reserve}** `/totem`." if reserve_maxed
        else f"Jusqu'à {status.max_reserve} → **{status.max_reserve + 1}** `/totem`.",
    ) if status.first_world else (  # past it, the places are the team's and the adventures'
        f"🔺 Place de groupe — {_cost(status, 'reserve')}",
        "Jusqu'à " + (f"**{status.max_reserve}**" if reserve_maxed else f"{status.max_reserve} → **{status.max_reserve + 1}**")
        + " créatures dans ton équipe et en aventure.",
    )
    appeal_maxed = upgrade_maxed("appeal", status.appeal_level)
    fields["appeal"] = (
        f"🟣 Aura {'' if appeal_maxed else f'niveau {status.appeal_level + 1} '}— {_cost(status, 'appeal')}",
        f"Plus de chances de tirer des {kind.many} avec une bonne aura. "
        + (f"Dès le niveau {SIX_STAR_LEVEL}, les {kind.many} **6 étoiles** ({SIX_STAR * (BASE_MAX_APPEAL + 1)}, "
           f"×{APPEAL[BASE_MAX_APPEAL + 1][1]} de revenu en {'totem' if status.first_world else 'aventure'}), jusqu'à {SIX_STAR_MAX_CHANCE} % au niveau {MAX_APPEAL_LEVEL}.\n")
        + f"Tes chances : {_format_appeal_odds(appeal_odds(status.appeal_level))}"
        + ("" if appeal_maxed else
           f"\nAu niveau suivant : {_format_appeal_odds(appeal_odds(status.appeal_level + 1))}"),
    )
    special = status.special_roll
    special_maxed = upgrade_maxed("special", special)
    fields["special"] = (
        f"🟠 Roll spécial — {_cost(status, 'special')}",
        (f"**{special}** rolls spéciaux" if special_maxed
         else f"{special} → **{special + 1}** roll{'s' if special else ''} spécia{'ux' if special else 'l'}")
        + f" à midi et à minuit, parmi les {kind.many} du milestone de ton choix (`/rescue <groupe>`), en plus de tes rolls "
        "habituels. Toujours **rare** ou mieux, avec plus de chances pour les raretés au-dessus.",
    )
    level = status.reroll_level
    reroll_maxed = upgrade_maxed("reroll", level)
    fields["reroll"] = (
        f"🔴 Re-roll — {_cost(status, 'reroll')}",
        (f"**{REROLL_CHANCE[level]} %**" if reroll_maxed
         else f"{REROLL_CHANCE[level]} % → **{REROLL_CHANCE[level + 1]} %**")
        + f" de chances, quand tu tires {kind.one} que tu as déjà, d'en tirer un{kind.e} autre de la même rareté "
        "(et du même groupe pour un roll spécial). Ça peut recommencer si tu l'as déjà aussi.",
    )
    level = status.wish_boost_level
    wish_maxed = upgrade_maxed("wish", level)
    fields["wish"] = (
        f"🔶 Boost de wishlist — {_cost(status, 'wish')}",
        (f"**{WISH_BOOST_CHANCE[level]} %**" if wish_maxed
         else f"{WISH_BOOST_CHANCE[level]} % → **{WISH_BOOST_CHANCE[level + 1]} %**")
        + f" de chances, à chaque roll, de tomber sur {kind.one} de ta `/wish list` de la rareté tirée "
        f"(s'il y en a un{kind.e})." + (" Pas pour la collection souhaitée." if status.first_world else ""),
    )
    level = status.fossil_roll_level
    fossil_maxed = upgrade_maxed("fossil", level)
    unlock, words = RARITY_UNLOCK_LEVEL[dinosaurs.DINO_TIER], _words(status)
    fields["fossil"] = (
        f"🟤 {words.fragments.capitalize()} — {_cost(status, 'fossil')}",
        (f"**{_percent(FOSSIL_ROLL_CHANCE[level])}**" if fossil_maxed
         else f"{_percent(FOSSIL_ROLL_CHANCE[level])} → **{_percent(FOSSIL_ROLL_CHANCE[level + 1])}**")
        + f" de chances, à chaque roll dès la chance {unlock}, de {words.found} un {words.fragment}. "
        f"Avec {dinosaurs.FOSSILS_PER_DINO} fragments, tu {words.wake}s {words.one}.",
    )
    for upgrade in visible_upgrades(status):
        name, value = fields[upgrade]
        embed.add_field(name=name, value=f"{_progress(status, upgrade)}\n{value}", inline=False)
    if status.dinos.fossils:
        embed.add_field(name=f"⛏️ Fouilles — {format_number(dinosaurs.FOSSIL_PRICE)} {_currency(status)}", value=_fossil_text(status), inline=False)
    elif status.fossils:
        name = "⛏️ Fossiles" if status.first_world else f"{words.dig} {words.fragments.capitalize()}"
        embed.add_field(name=name, value=_fossil_text(status), inline=False)
    return embed


def _fossil_text(status: PlayerStatus) -> str:
    """The fragments' field: the Cuirassés' fossil shop (3/3), or just the
    gauge for a player who found fragments in rolls."""
    total, words = dinosaurs.FOSSILS_PER_DINO, _words(status)
    held = min(status.fossils, total)
    text = f"`|{'*' * held}{'-' * (total - held)}|` {status.fossils}/{total} {words.fragments}\n"
    if status.dinos.fossils:
        text += f"Un fragment par jour. Avec {total} fragments, tu réveilles un dinosaure de la famille de ton choix."
    else:
        text += f"Avec {total} fragments, tu {words.wake}s {words.one} au hasard"
        text += " (3 Cuirassés 🛡️ te laissent choisir sa famille)." if status.first_world else "."
    if status.fossils >= total:
        text += (
            "\n**Choisis sa famille avec les boutons !**" if status.dinos.fossils
            else f"\n**{words.wake.capitalize()}-le avec le bouton !**"
        )
    elif status.dinos.fossils and not status.fossil_ready:
        text += f"\nProchain fragment dans {format_wait(seconds_until_day_reset())}."
    return text


def _special_line(status: PlayerStatus) -> str:
    """/balance's line on the special roll, once unlocked."""
    if not status.special_roll:
        return ""
    line = f"\nRolls spéciaux : **{status.special_rolls_left}/{status.special_roll}** (`/rescue <groupe>`)"
    if status.special_rolls_left < status.special_roll:
        line += f" (recharge dans {format_wait(seconds_until_special_reset())})"
    return line


def _dino_lines(status: PlayerStatus) -> str:
    """/balance's lines on the dinosaurs' daily perks, once unlocked."""
    lines = ""
    if status.dinos.refresh:
        lines += "\nRefresh (`/refresh`) : " + (
            "**prêt**" if status.refresh_ready else f"recharge dans {format_wait(seconds_until_day_reset())}"
        )
    if status.dinos.fossils or status.fossils or status.fossil_roll_level:
        lines += f"\n{_words(status).fragments.capitalize()} : **{status.fossils}/{dinosaurs.FOSSILS_PER_DINO}**"
    return lines


def pity_line(status: PlayerStatus, pity: int) -> str:
    """Where the dinosaur pity stands, once dinosaurs are rollable."""
    if status.luck_level < RARITY_UNLOCK_LEVEL[dinosaurs.DINO_TIER]:
        return ""
    words = _words(status)
    return (
        f"\n{words.emoji} Pitié : **{format_number(pity)}/{format_number(dinosaurs.DINO_PITY)}** rolls {words.without} "
        "(le dernier est garanti)"
    )


class ShopView(discord.ui.View):
    def __init__(self, owner_id: int, guild_id: int, status: PlayerStatus):
        super().__init__(timeout=120)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.status = status
        self.message: discord.Message | None = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        # Only the upgrades shown in the embed get a button, in the same order.
        buttons = {
            "rolls": self.rolls,
            "luck": self.luck,
            "claims": self.claims,
            "reserve": self.reserve,
            "appeal": self.appeal,
            "special": self.special,
            "reroll": self.reroll,
            "wish": self.wish,
            "fossil": self.fossil,
        }
        if not self.status.first_world:
            self.reserve.label = "Place de groupe"
        # Past five buttons, discord.py starts a second row.
        self.clear_items()
        for upgrade in visible_upgrades(self.status):
            button = buttons[upgrade]
            button.disabled = upgrade_maxed(upgrade, _level(self.status, upgrade))
            self.add_item(button)
        # Cuirassés 3/3: the fossil dig, then one button per family once
        # there are enough fragments.
        if self.status.dinos.fossils:
            dig = discord.ui.Button(emoji="⛏️", label="Fouiller", style=discord.ButtonStyle.primary, row=2)
            dig.disabled = not self.status.fossil_ready or self.status.fossils >= dinosaurs.FOSSILS_PER_DINO
            dig.callback = self._dig
            self.add_item(dig)
            if self.status.fossils >= dinosaurs.FOSSILS_PER_DINO:
                for group in dinosaurs.DINO_GROUPS:
                    button = discord.ui.Button(
                        emoji=group.badge, label=group.label, style=discord.ButtonStyle.success, row=3
                    )
                    button.callback = self._hatcher(group.key)
                    self.add_item(button)
        # Fragments found in rolls, without the Cuirassés: a dinosaur of any family.
        elif self.status.fossils >= dinosaurs.FOSSILS_PER_DINO:
            words = _words(self.status)
            button = discord.ui.Button(
                emoji=words.emoji, label=f"{words.wake.capitalize()}r {words.one}", style=discord.ButtonStyle.success, row=2
            )
            button.callback = self._hatcher(None)
            self.add_item(button)

    async def _dig(self, interaction: discord.Interaction) -> None:
        async with SessionLocal() as session:
            bought = await buy_fossil(session, self.guild_id, self.owner_id)
            await session.commit()
            self.status = bought or await get_status(session, self.guild_id, self.owner_id)
        self._sync_buttons()
        await interaction.response.edit_message(embed=shop_embed(self.status), view=self)
        if bought is None:
            if not self.status.fossil_ready:
                message = "Tu as déjà fouillé aujourd'hui !"
            else:
                message = (
                    f"Pas assez de {_currency(self.status)} : un fragment coûte {format_number(dinosaurs.FOSSIL_PRICE)}, "
                    f"tu en as {format_number(self.status.points)}."
                )
            await interaction.followup.send(message, ephemeral=True)

    def _hatcher(self, group_key: str | None):
        async def callback(interaction: discord.Interaction) -> None:
            async with SessionLocal() as session:
                before = await dinosaurs.active_dinos(session, self.guild_id, self.owner_id)
                hatch = await hatch_fossils(
                    session, self.guild_id, self.owner_id, group_key, settings_guild_id=interaction.guild.id
                )
                await session.commit()
                self.status = await get_status(session, self.guild_id, self.owner_id)
            self._sync_buttons()
            await interaction.response.edit_message(embed=shop_embed(self.status), view=self)
            if hatch is None:
                await interaction.followup.send("Tu n'as plus assez de fragments.", ephemeral=True)
                return
            animal = hatch.rescue.animal
            # The dinosaur's card, as if it had been rolled (already rescued,
            # so no button), with the boost and re-roll lines above it.
            roll = RolledAnimal(
                animal, hatch.rescue.appeal, 0, owned=hatch.owned,
                rerolled=hatch.rerolled, wish_boosted=hatch.wish_boosted,
            )
            words = _words(self.status)
            lines = [
                f"{words.dig} {interaction.user.mention} a {words.wake[:-1]}é **{animal.name}** · "
                f"{rarity_initials(animal)} ({format_appeal(hatch.rescue.appeal)}) "
                + ("grâce aux fouilles !" if self.status.first_world else f"grâce à ses {words.fragments} !"),
            ]
            if stats := format_stats(hatch.rescue, animal):  # worlds with combat stats
                lines.append(stats)
            message = "\n".join(lines + _bonus_lines(roll)) + new_dino_perks(before, animal)
            if hatch.unwished:
                message += "\n⭐ Retiré de ta wishlist."
            await interaction.followup.send(
                message, embed=roll_embed(roll, hatch.species), allowed_mentions=discord.AllowedMentions.none(),
            )

        return callback

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # With !shop the message is public, so others could click it.
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Ce n'est pas ta boutique ! Ouvre la tienne avec `/shop`.", ephemeral=True)
            return False
        if interaction.guild is None or await worlds.scope(interaction.guild.id, interaction.user.id) != self.guild_id:
            await interaction.response.send_message("Cette boutique appartient à un autre monde.", ephemeral=True)
            return False
        return True

    async def _buy(self, interaction: discord.Interaction, upgrade: str) -> None:
        # Pay for the level shown on screen, not whatever it is by now.
        from_level = _level(self.status, upgrade)
        async with SessionLocal() as session:
            bought = await buy_upgrade(session, self.guild_id, self.owner_id, upgrade, from_level)
            await session.commit()
            self.status = bought or await get_status(session, self.guild_id, self.owner_id)

        self._sync_buttons()
        await interaction.response.edit_message(embed=shop_embed(self.status), view=self)
        if bought is None:
            if upgrade_maxed(upgrade, from_level):
                message = "Cette amélioration est déjà au maximum."
            elif _level(self.status, upgrade) != from_level:
                message = "Le prix a changé entre-temps, regarde à nouveau la boutique."
            else:
                price = upgrade_price(upgrade, from_level)
                message = (
                    f"Pas assez de {_currency(self.status)} : ça coûte {format_number(price)}, "
                    f"tu en as {format_number(self.status.points)}."
                )
            await interaction.followup.send(message, ephemeral=True)

    @discord.ui.button(emoji="🔷", label="Rolls", style=discord.ButtonStyle.primary)
    async def rolls(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "rolls")

    @discord.ui.button(emoji="🟢", label="Chance", style=discord.ButtonStyle.primary)
    async def luck(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "luck")

    @discord.ui.button(emoji="🟨", label="Stock de claims", style=discord.ButtonStyle.primary)
    async def claims(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "claims")

    @discord.ui.button(emoji="🔺", label="Place de totem", style=discord.ButtonStyle.primary)
    async def reserve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "reserve")

    @discord.ui.button(emoji="🟣", label="Aura", style=discord.ButtonStyle.primary)
    async def appeal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "appeal")

    @discord.ui.button(emoji="🟠", label="Roll spécial", style=discord.ButtonStyle.primary)
    async def special(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "special")

    @discord.ui.button(emoji="🔴", label="Re-roll", style=discord.ButtonStyle.primary)
    async def reroll(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "reroll")

    @discord.ui.button(emoji="🟤", label="Fragments", style=discord.ButtonStyle.primary)
    async def fossil(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "fossil")

    @discord.ui.button(emoji="🔶", label="Boost de wishlist", style=discord.ButtonStyle.primary)
    async def wish(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._buy(interaction, "wish")

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class Economy(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="balance", description=f"Affiche tes {CURRENCY_WORD}, tes rolls et tes claims.")
    async def balance(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()

        async with SessionLocal() as session:
            status = await get_status(session, gid, ctx.author.id)
            reserve = await get_reserve_status(session, gid, ctx.author.id)
            pity = await dino_pity(session, gid, ctx.author.id)
            adventure = await adventures.current(session, gid, ctx.author.id) if gid < 0 else None

        claims = f"Claims : **{status.claims}/{status.max_claims}**"
        if status.bonus_claims:
            claims += f" (+{status.bonus_claims} bonus)"
        if status.next_claim_in:
            claims += f" (prochain dans {format_wait(status.next_claim_in)})"
        await ctx.send(
            f"Tu as **{format_number(status.points)}** {_currency(status)}.\n"
            f"Rolls : **{status.rolls_left}/{status.max_rolls}**"
            + (f" (+{status.bonus_rolls} bonus)" if status.bonus_rolls else "")
            + f" (recharge dans {format_wait(seconds_until_reset())}).\n"
            f"{claims}\n"
            + (f"Totems : **{reserve.used}/{reserve.max_slots}**, {format_rate(reserve.rate)} {_currency(status)}/h"
               + format_reserve_bonus(reserve)
               + f", **{reserve.pending}** à récolter (avec `/totem` ou `/shop`).\n" if gid > 0
               else f"Aventure : {adventures.summary(adventure)} (`{PREFIX}adventure`)\n")
            + f"Niveau de chance : **{status.luck_level}** · niveau d'aura : **{status.appeal_level}**\n"
            f"Échanges restants aujourd'hui : **{status.trades_left}**"
            + _special_line(status)
            + _dino_lines(status)
            + pity_line(status, pity),
        )

    @commands.hybrid_command(name="shop", description=f"Dépense tes {CURRENCY_WORD} en améliorations.")
    async def shop(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()

        # Opening the shop collects the totems, so their berries can be spent.
        async with SessionLocal() as session:
            paid = await collect_reserve(session, gid, ctx.author.id)
            await session.commit()
            status = await get_status(session, gid, ctx.author.id)

        view = ShopView(ctx.author.id, gid, status)
        content = f"Tu as récolté **{format_number(paid)}** {_currency(status)} grâce à tes totems !" if paid else None
        view.message = await ctx.send(content, embed=shop_embed(status), view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Economy(bot))
