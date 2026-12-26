"""Social & Relationships cog: reactions, compatibility, marriage, and friendships."""

from __future__ import annotations

import discord
from discord.ext import commands

from tsukina.core.cooldowns import scoped_cooldown
from tsukina.services.social_service import SocialService, compute_ship
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    add_safe_field,
    cyber_embed,
    error_embed,
    success_embed,
)

_REACTION_PHRASES: dict[str, str] = {
    "hug": "gave a warm hug to",
    "kiss": "kissed",
    "pat": "gently patted",
    "slap": "slapped",
    "cuddle": "cuddled with",
    "boop": "booped",
    "bonk": "bonked",
    "bite": "playfully bit",
    "greet": "greeted",
    "handholding": "held hands with",
    "hold": "held",
    "lick": "playfully licked",
    "nom": "nommed",
    "punch": "playfully punched",
    "stare": "stared at",
    "tickle": "tickled",
    "wave": "waved at",
    "highfive": "high-fived",
    "poke": "poked",
    "cheer": "cheered on",
}

_SOLO_PHRASES: dict[str, str] = {
    "blush": "blushed!",
    "boop": "booped the air!",
    "bonk": "bonked!",
    "bite": "bites!",
    "cry": "started crying...",
    "dance": "started dancing!",
    "deredere": "is feeling super lovey-dovey!",
    "greet": "says hello!",
    "grin": "grinned!",
    "happy": "is super happy!",
    "handholding": "wants to hold hands!",
    "hold": "holds on tight!",
    "lick": "licks!",
    "nom": "noms happily!",
    "pout": "pouted!",
    "punch": "threw a playful punch!",
    "smile": "smiled brightly!",
    "smug": "looked very smug!",
    "stare": "stared intently...",
    "thinking": "is deep in thought...",
    "tickle": "tickles!",
    "wave": "waved hello!",
    "highfive": "wants a high-five!",
    "poke": "pokes!",
    "cheer": "is cheering!",
}


class ProposalView(discord.ui.View):
    """Interactive marriage proposal view restricted to the target member."""

    def __init__(self, service: SocialService, guild_id: int, proposer_id: int, target_id: int) -> None:
        super().__init__(timeout=60.0)
        self.service = service
        self.guild_id = guild_id
        self.proposer_id = proposer_id
        self.target_id = target_id
        self._resolved = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target_id:
            await interaction.response.send_message(
                embed=error_embed("Not For You", "Only the proposed member can respond to this proposal."),
                ephemeral=True,
            )
            return False
        return True

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success, emoji="💍")
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._resolved:
            await interaction.response.send_message("This proposal has already been resolved.", ephemeral=True)
            return
        self._resolved = True
        self._disable_all()
        try:
            await self.service.marry(self.guild_id, self.proposer_id, self.target_id)
        except ValueError as exc:
            await interaction.response.edit_message(
                embed=error_embed("Proposal Failed", str(exc), footer="TSUKINA • SOCIAL"),
                view=self,
            )
            return
        await interaction.response.edit_message(
            embed=success_embed(
                "Married!",
                f"<@{self.proposer_id}> and <@{self.target_id}> are now married!",
                footer="TSUKINA • SOCIAL",
            ),
            view=self,
        )

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.danger, emoji="✖️")
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._resolved:
            await interaction.response.send_message("This proposal has already been resolved.", ephemeral=True)
            return
        self._resolved = True
        self._disable_all()
        await interaction.response.edit_message(
            embed=cyber_embed(
                "Proposal Declined",
                f"<@{self.target_id}> declined <@{self.proposer_id}>'s proposal.",
                color=CYBER_VOID_ACCENT,
                footer="TSUKINA • SOCIAL",
            ),
            view=self,
        )


class Social(commands.Cog):
    """Social interactions, compatibility, marriage, and friendships."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = SocialService(bot.db)  # type: ignore[attr-defined]

    @staticmethod
    def _validate_target(author: discord.abc.User, member: discord.Member, *, allow_bot: bool = False) -> str | None:
        if member.id == author.id:
            return "You cannot target yourself with this command."
        if not allow_bot and member.bot:
            return "You cannot target a bot with this command."
        return None

    async def _send_reaction(self, ctx: commands.Context, action: str, member: discord.Member) -> None:
        err = self._validate_target(ctx.author, member, allow_bot=False)
        if err:
            await ctx.send(embed=error_embed("Invalid Target", err, footer="TSUKINA • SOCIAL"), ephemeral=True)
            return
        phrase = _REACTION_PHRASES[action]
        gif_url = await self.service.fetch_reaction_gif(action)
        embed = cyber_embed(
            f"{action.title()}!",
            f"{ctx.author.mention} {phrase} {member.mention}!",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • SOCIAL",
        )
        if member.display_avatar:
            embed.set_thumbnail(url=member.display_avatar.url)
        if gif_url:
            embed.set_image(url=gif_url)
        await ctx.send(embed=embed)

    async def _send_optional_reaction(
        self,
        ctx: commands.Context,
        action: str,
        member: discord.Member | None = None,
    ) -> None:
        if member is not None:
            err = self._validate_target(ctx.author, member, allow_bot=False)
            if err:
                await ctx.send(embed=error_embed("Invalid Target", err, footer="TSUKINA • SOCIAL"), ephemeral=True)
                return
            phrase = _REACTION_PHRASES.get(action)
            desc = f"{ctx.author.mention} {phrase} {member.mention}!" if phrase else f"{ctx.author.mention} {_SOLO_PHRASES[action]}"
        else:
            desc = f"{ctx.author.mention} {_SOLO_PHRASES[action]}"

        gif_url = await self.service.fetch_reaction_gif(action)
        embed = cyber_embed(
            f"{action.title()}!",
            desc,
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • SOCIAL",
        )
        if member is not None and member.display_avatar:
            embed.set_thumbnail(url=member.display_avatar.url)
        if gif_url:
            embed.set_image(url=gif_url)
        await ctx.send(embed=embed)


    @commands.hybrid_command(name="blush", description="Send an anime blush reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def blush(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "blush", member)

    @commands.hybrid_command(name="boop", description="Send an anime boop reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def boop(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "boop", member)

    @commands.hybrid_command(name="bonk", description="Send an anime bonk reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def bonk(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "bonk", member)

    @commands.hybrid_command(name="bite", description="Send an anime bite reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def bite(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "bite", member)

    @commands.hybrid_command(name="cry", description="Send an anime cry reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def cry(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "cry", member)

    @commands.hybrid_command(name="dance", description="Send an anime dance reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def dance(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "dance", member)

    @commands.hybrid_command(name="deredere", description="Send an anime deredere reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def deredere(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "deredere", member)

    @commands.hybrid_command(name="greet", description="Send an anime greet reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def greet(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "greet", member)

    @commands.hybrid_command(name="grin", description="Send an anime grin reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def grin(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "grin", member)

    @commands.hybrid_command(name="happy", description="Send an anime happy reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def happy(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "happy", member)

    @commands.hybrid_command(name="handholding", description="Send an anime handholding reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def handholding(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "handholding", member)

    @commands.hybrid_command(name="hold", description="Send an anime hold reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def hold(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "hold", member)

    @commands.hybrid_command(name="lick", description="Send an anime lick reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def lick(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "lick", member)

    @commands.hybrid_command(name="nom", description="Send an anime nom reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def nom(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "nom", member)

    @commands.hybrid_command(name="pout", description="Send an anime pout reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def pout(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "pout", member)

    @commands.hybrid_command(name="punch", description="Send an anime punch reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def punch(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "punch", member)

    @commands.hybrid_command(name="smile", description="Send an anime smile reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def smile(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "smile", member)

    @commands.hybrid_command(name="smug", description="Send an anime smug reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def smug(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "smug", member)

    @commands.hybrid_command(name="stare", description="Send an anime stare reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def stare(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "stare", member)

    @commands.hybrid_command(name="thinking", description="Send an anime thinking reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def thinking(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "thinking", member)

    @commands.hybrid_command(name="tickle", description="Send an anime tickle reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def tickle(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "tickle", member)

    @commands.hybrid_command(name="wave", description="Send an anime wave reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def wave(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "wave", member)

    @commands.hybrid_command(name="highfive", description="Send an anime highfive reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def highfive(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "highfive", member)

    @commands.hybrid_command(name="poke", description="Send an anime poke reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def poke(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "poke", member)

    @commands.hybrid_command(name="cheer", description="Send an anime cheer reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def cheer(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "cheer", member)

    @commands.hybrid_command(name="hug", description="Give someone a hug.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def hug(self, ctx: commands.Context, member: discord.Member) -> None:
        await self._send_reaction(ctx, "hug", member)

    @commands.hybrid_command(name="kiss", description="Give someone a kiss.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def kiss(self, ctx: commands.Context, member: discord.Member) -> None:
        await self._send_reaction(ctx, "kiss", member)

    @commands.hybrid_command(name="pat", aliases=["pats"], description="Pat someone on the head.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def pat(self, ctx: commands.Context, member: discord.Member) -> None:
        await self._send_reaction(ctx, "pat", member)

    @commands.hybrid_command(name="slap", description="Playfully slap someone.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def slap(self, ctx: commands.Context, member: discord.Member) -> None:
        await self._send_reaction(ctx, "slap", member)

    @commands.hybrid_command(name="cuddle", description="Cuddle with someone.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def cuddle(self, ctx: commands.Context, member: discord.Member) -> None:
        await self._send_reaction(ctx, "cuddle", member)

    async def _send_compatibility(
        self,
        ctx: commands.Context,
        member1: discord.Member,
        member2: discord.Member | None,
        *,
        title: str = "Compatibility Check",
    ) -> None:
        first = member1 if member2 is not None else ctx.author
        second = member2 if member2 is not None else member1
        if first.id == second.id:
            await ctx.send(
                embed=error_embed("Invalid Target", "Choose two different members.", footer="TSUKINA • SOCIAL"),
                ephemeral=True,
            )
            return
        score, tier, bar = compute_ship(first.id, second.id)
        embed = cyber_embed(
            title,
            f"{first.mention} × {second.mention}",
            color=CYBER_VOID_ACCENT,
            footer="TSUKINA • SOCIAL",
        )
        add_safe_field(embed, "Score", f"{bar} **{score}%**", inline=False)
        add_safe_field(embed, "Rating", tier, inline=True)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="ship", description="Check compatibility between two members.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def ship(self, ctx: commands.Context, member1: discord.Member, member2: discord.Member | None = None) -> None:
        await self._send_compatibility(ctx, member1, member2)

    @commands.hybrid_command(name="compatibility", description="Check compatibility between two members.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def compatibility(
        self,
        ctx: commands.Context,
        member1: discord.Member,
        member2: discord.Member | None = None,
    ) -> None:
        await self._send_compatibility(ctx, member1, member2)

    @commands.hybrid_command(name="shipp", description="Check compatibility between two members.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def shipp(self, ctx: commands.Context, member1: discord.Member, member2: discord.Member | None = None) -> None:
        await self._send_compatibility(ctx, member1, member2)

    @commands.hybrid_command(name="love", description="Check playful love compatibility between two members.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def love(self, ctx: commands.Context, member1: discord.Member, member2: discord.Member | None = None) -> None:
        await self._send_compatibility(ctx, member1, member2, title="Love Compatibility")

    @commands.hybrid_command(name="lovemeter", description="Measure playful love meter for you or a target.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def lovemeter(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        target = member or (ctx.guild.me if ctx.guild else None)
        target_id = target.id if target is not None else 0
        target_label = target.mention if target is not None else "Tsukina"
        score, tier, bar = compute_ship(ctx.author.id, target_id)
        embed = cyber_embed(
            "Love Meter",
            f"{ctx.author.mention} × {target_label}",
            color=CYBER_VOID_ACCENT,
            footer="TSUKINA • SOCIAL",
        )
        add_safe_field(embed, "Score", f"{bar} **{score}%**", inline=False)
        add_safe_field(embed, "Rating", tier, inline=True)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="couple", description="View marriage status for yourself or another member.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def couple(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        assert ctx.guild is not None
        target = member or ctx.author
        partner_id = await self.service.get_partner(ctx.guild.id, target.id)
        if partner_id is None:
            embed = cyber_embed(
                f"Couple Status — {target.display_name}",
                f"{target.mention} is currently **Single** in this server.",
                color=CYBER_VOID_ACCENT,
                footer="TSUKINA • SOCIAL",
            )
        else:
            embed = cyber_embed(
                f"Couple Status — {target.display_name}",
                f"{target.mention} 💍 <@{partner_id}>",
                color=CYBER_VOID_PRIMARY,
                footer="TSUKINA • SOCIAL",
            )
        if target.display_avatar:
            embed.set_thumbnail(url=target.display_avatar.url)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="mydog", description="Fun SFW dog-themed interaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def mydog(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        target = member or ctx.author
        gif_url = await self.service.fetch_reaction_gif("pat")
        embed = cyber_embed(
            "Good Boy!",
            f"{target.mention} gets a loyal anime pupper companion!",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • SOCIAL",
        )
        if gif_url:
            embed.set_image(url=gif_url)
        await ctx.send(embed=embed)

    async def _send_optional_reaction(
        self,
        ctx: commands.Context,
        action: str,
        member: discord.Member | None = None,
    ) -> None:
        if member is not None:
            err = self._validate_target(ctx.author, member, allow_bot=False)
            if err:
                await ctx.send(embed=error_embed("Invalid Target", err, footer="TSUKINA • SOCIAL"), ephemeral=True)
                return
            phrase = _REACTION_PHRASES.get(action)
            desc = f"{ctx.author.mention} {phrase} {member.mention}!" if phrase else f"{ctx.author.mention} {_SOLO_PHRASES[action]}"
        else:
            desc = f"{ctx.author.mention} {_SOLO_PHRASES[action]}"

        gif_url = await self.service.fetch_reaction_gif(action)
        embed = cyber_embed(
            f"{action.title()}!",
            desc,
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • SOCIAL",
        )
        if member is not None and member.display_avatar:
            embed.set_thumbnail(url=member.display_avatar.url)
        if gif_url:
            embed.set_image(url=gif_url)
        await ctx.send(embed=embed)


    @commands.hybrid_command(name="blush", description="Send an anime blush reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def blush(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "blush", member)

    @commands.hybrid_command(name="boop", description="Send an anime boop reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def boop(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "boop", member)

    @commands.hybrid_command(name="bonk", description="Send an anime bonk reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def bonk(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "bonk", member)

    @commands.hybrid_command(name="bite", description="Send an anime bite reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def bite(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "bite", member)

    @commands.hybrid_command(name="cry", description="Send an anime cry reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def cry(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "cry", member)

    @commands.hybrid_command(name="dance", description="Send an anime dance reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def dance(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "dance", member)

    @commands.hybrid_command(name="deredere", description="Send an anime deredere reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def deredere(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "deredere", member)

    @commands.hybrid_command(name="greet", description="Send an anime greet reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def greet(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "greet", member)

    @commands.hybrid_command(name="grin", description="Send an anime grin reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def grin(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "grin", member)

    @commands.hybrid_command(name="happy", description="Send an anime happy reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def happy(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "happy", member)

    @commands.hybrid_command(name="handholding", description="Send an anime handholding reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def handholding(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "handholding", member)

    @commands.hybrid_command(name="hold", description="Send an anime hold reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def hold(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "hold", member)

    @commands.hybrid_command(name="lick", description="Send an anime lick reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def lick(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "lick", member)

    @commands.hybrid_command(name="nom", description="Send an anime nom reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def nom(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "nom", member)

    @commands.hybrid_command(name="pout", description="Send an anime pout reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def pout(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "pout", member)

    @commands.hybrid_command(name="punch", description="Send an anime punch reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def punch(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "punch", member)

    @commands.hybrid_command(name="smile", description="Send an anime smile reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def smile(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "smile", member)

    @commands.hybrid_command(name="smug", description="Send an anime smug reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def smug(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "smug", member)

    @commands.hybrid_command(name="stare", description="Send an anime stare reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def stare(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "stare", member)

    @commands.hybrid_command(name="thinking", description="Send an anime thinking reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def thinking(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "thinking", member)

    @commands.hybrid_command(name="tickle", description="Send an anime tickle reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def tickle(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "tickle", member)

    @commands.hybrid_command(name="wave", description="Send an anime wave reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def wave(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "wave", member)

    @commands.hybrid_command(name="highfive", description="Send an anime highfive reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def highfive(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "highfive", member)

    @commands.hybrid_command(name="poke", description="Send an anime poke reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def poke(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "poke", member)

    @commands.hybrid_command(name="cheer", description="Send an anime cheer reaction.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def cheer(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_optional_reaction(ctx, "cheer", member)

    @commands.hybrid_command(name="marry", description="Propose marriage to another member.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def marry(self, ctx: commands.Context, member: discord.Member) -> None:
        assert ctx.guild is not None
        err = self._validate_target(ctx.author, member, allow_bot=False)
        if err:
            await ctx.send(embed=error_embed("Invalid Proposal", err, footer="TSUKINA • SOCIAL"), ephemeral=True)
            return

        if await self.service.get_partner(ctx.guild.id, ctx.author.id) is not None:
            await ctx.send(
                embed=error_embed("Already Married", "You are already married in this server.", footer="TSUKINA • SOCIAL"),
                ephemeral=True,
            )
            return
        if await self.service.get_partner(ctx.guild.id, member.id) is not None:
            await ctx.send(
                embed=error_embed("Already Married", f"{member.mention} is already married in this server.", footer="TSUKINA • SOCIAL"),
                ephemeral=True,
            )
            return

        view = ProposalView(self.service, ctx.guild.id, ctx.author.id, member.id)
        embed = cyber_embed(
            "Marriage Proposal",
            f"{ctx.author.mention} has proposed to {member.mention}!",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • SOCIAL",
        )
        await ctx.send(embed=embed, view=view)

    @commands.hybrid_command(name="divorce", description="Divorce your current partner in this server.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def divorce(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        partner_id = await self.service.divorce(ctx.guild.id, ctx.author.id)
        if partner_id is None:
            await ctx.send(
                embed=error_embed("Not Married", "You are not married in this server.", footer="TSUKINA • SOCIAL"),
                ephemeral=True,
            )
            return
        await ctx.send(
            embed=success_embed(
                "Divorced",
                f"You and <@{partner_id}> are no longer married.",
                footer="TSUKINA • SOCIAL",
            )
        )

    @commands.hybrid_command(name="friend", description="Add or remove a friend in this server.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def friend(self, ctx: commands.Context, member: discord.Member) -> None:
        assert ctx.guild is not None
        err = self._validate_target(ctx.author, member, allow_bot=False)
        if err:
            await ctx.send(embed=error_embed("Invalid Target", err, footer="TSUKINA • SOCIAL"), ephemeral=True)
            return
        added = await self.service.add_friend(ctx.guild.id, ctx.author.id, member.id)
        if added:
            await ctx.send(
                embed=success_embed("Friend Added", f"You and {member.mention} are now friends!", footer="TSUKINA • SOCIAL")
            )
        else:
            await self.service.remove_friend(ctx.guild.id, ctx.author.id, member.id)
            await ctx.send(
                embed=cyber_embed(
                    "Friend Removed",
                    f"Removed {member.mention} from your friends list.",
                    color=CYBER_VOID_ACCENT,
                    footer="TSUKINA • SOCIAL",
                )
            )

    @commands.hybrid_command(name="friends", description="View your friends and marriage status in this server.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def friends(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        partner_id = await self.service.get_partner(ctx.guild.id, ctx.author.id)
        friend_ids = await self.service.list_friends(ctx.guild.id, ctx.author.id)
        partner_text = f"<@{partner_id}>" if partner_id else "Single"
        friends_text = ", ".join(f"<@{fid}>" for fid in friend_ids[:15]) if friend_ids else "None yet"

        embed = cyber_embed(
            f"Social Profile — {ctx.author.display_name}",
            f"**Partner:** {partner_text}\n**Friends ({len(friend_ids)}):** {friends_text}",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • SOCIAL",
        )
        if ctx.author.display_avatar:
            embed.set_thumbnail(url=ctx.author.display_avatar.url)
        await ctx.send(embed=embed)
