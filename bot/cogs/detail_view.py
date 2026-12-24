"""Owner-only progressive disclosure for world-specific Discord cards."""
import discord

from .. import worlds


class DetailView(discord.ui.View):
    def __init__(self, owner_id: int, scope: int, summary: discord.Embed, detail: discord.Embed):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.scope = scope
        self.summary = summary
        self.detail = detail
        self.expanded = False
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Cette fiche n'est pas à toi.", ephemeral=True)
            return False
        if interaction.guild_id is None or await worlds.scope(interaction.guild_id, self.owner_id) != self.scope:
            await interaction.response.send_message("Cette fiche appartient à un autre monde.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Voir les détails", style=discord.ButtonStyle.secondary, emoji="📊")
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.expanded = not self.expanded
        button.label = "Vue simple" if self.expanded else "Voir les détails"
        await interaction.response.edit_message(embed=self.detail if self.expanded else self.summary, view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
