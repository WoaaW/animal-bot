"""/settings: a player's preferences (bot/settings.py), one menu each."""

import discord
from discord.ext import commands

from ..db import SessionLocal
from ..settings import SETTING_BY_KEY, SETTINGS, get_settings, set_setting
from .rolls import MENU_COLOR

SETTINGS_TIMEOUT_SECONDS = 300
# A message holds five rows of components: four selects per page, and the
# fifth row for the page buttons when the settings don't fit on one.
SELECTS_PER_PAGE = 4


def settings_embed(member: discord.abc.User, values: dict) -> discord.Embed:
    embed = discord.Embed(
        title=f"Réglages de {member.display_name}",
        description="Change un réglage avec le menu correspondant ci-dessous. Ils valent pour ce serveur.",
        color=MENU_COLOR,
    )
    for setting in SETTINGS:
        embed.add_field(
            name=f"{setting.emoji} {setting.label}",
            value=f"**{setting.label_of(values[setting.key])}**\n-# {setting.help}",
            inline=False,
        )
    return embed


class SettingsView(discord.ui.View):
    """One select per setting, the current choice preselected, on pages of
    SELECTS_PER_PAGE (a message holds five rows at most) with ◀️▶️ below; the
    embed shows every setting whatever the page. Only the owner can change them."""

    def __init__(self, guild_id: int, owner: discord.abc.User, values: dict):
        super().__init__(timeout=SETTINGS_TIMEOUT_SECONDS)
        self.guild_id = guild_id
        self.owner = owner
        self.values = values
        self.message: discord.Message | None = None
        self.page = 0
        self._build()

    @property
    def pages(self) -> int:
        return -(-len(SETTINGS) // SELECTS_PER_PAGE)

    def _build(self) -> None:
        self.clear_items()
        start = self.page * SELECTS_PER_PAGE
        for row, setting in enumerate(SETTINGS[start : start + SELECTS_PER_PAGE]):
            select = discord.ui.Select(
                placeholder=f"{setting.emoji} {setting.label}",
                options=[
                    discord.SelectOption(
                        label=f"{setting.label} : {label}"[:100],
                        value=str(value),
                        emoji=setting.emoji,
                        default=value == self.values[setting.key],
                    )
                    for value, label in setting.choices
                ],
                row=row,
            )
            select.callback = self._changer(setting.key, select)
            self.add_item(select)
        if self.pages > 1:
            for emoji, step in (("◀️", -1), ("▶️", 1)):
                button = discord.ui.Button(emoji=emoji, style=discord.ButtonStyle.secondary, row=SELECTS_PER_PAGE)
                button.callback = self._flipper(step)
                self.add_item(button)

    def _flipper(self, step: int):
        async def callback(interaction: discord.Interaction):
            self.page = (self.page + step) % self.pages
            self._build()
            await interaction.response.edit_message(view=self)

        return callback

    def _changer(self, key: str, select: discord.ui.Select):
        async def callback(interaction: discord.Interaction):
            setting = SETTING_BY_KEY[key]
            value = next(v for v, _ in setting.choices if str(v) == select.values[0])
            async with SessionLocal() as session:
                await set_setting(session, self.guild_id, self.owner.id, key, value)
                await session.commit()
            self.values[key] = value
            self._build()
            await interaction.response.edit_message(embed=settings_embed(self.owner, self.values), view=self)

        return callback

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner.id:
            await interaction.response.send_message(
                "Ce ne sont pas tes réglages : fais `/settings` pour les tiens.", ephemeral=True
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class Settings(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="settings", description="Tes réglages : notifications de wish, rolls, cadeaux.")
    async def settings(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        await ctx.defer()
        async with SessionLocal() as session:
            values = await get_settings(session, ctx.guild.id, ctx.author.id)
        view = SettingsView(ctx.guild.id, ctx.author, values)
        view.message = await ctx.send(embed=settings_embed(ctx.author, values), view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Settings(bot))
