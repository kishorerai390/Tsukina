"""Fun, personality, and rating hybrid commands."""

from __future__ import annotations

import random

import discord
from discord.ext import commands

from tsukina.core.cooldowns import scoped_cooldown
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_SUCCESS,
    CYBER_VOID_WARNING,
    add_safe_field,
    cyber_embed,
    error_embed,
)

_8BALL_ANSWERS: tuple[str, ...] = (
    "It is certain.",
    "Without a doubt.",
    "Yes, definitely.",
    "Most likely.",
    "Reply hazy, try again.",
    "Ask again later.",
    "Cannot predict now.",
    "Don't count on it.",
    "My sources say no.",
    "Very doubtful.",
)

_TRUTHS: tuple[str, ...] = (
    "What is a hobby you've always wanted to try?",
    "What is the funniest movie or anime you've ever watched?",
    "What is your favorite comfort food?",
    "If you could visit any fictional world for a day, which one would it be?",
    "What is a small thing that always makes your day better?",
    "What song do you currently have on repeat?",
)

_DARES: tuple[str, ...] = (
    "Send your favorite wholesome emoji in chat.",
    "Describe your favorite anime or game using only 3 emojis.",
    "Give a genuine compliment to the last person who spoke.",
    "Type your next message without using the letter 'e'.",
    "Share a fun fact you know!",
)

_ROASTS: tuple[str, ...] = (
    "has the Wi-Fi speed of a potato in a microwave.",
    "probably claps when the airplane lands.",
    "is the reason the tutorial has a 'skip' button.",
    "brings a spoon to a soup-eating contest... wait, that's actually smart.",
    "has main-character energy in a slice-of-life filler episode.",
)


def _bar(score: int) -> str:
    filled = round(max(0, min(100, score)) / 10)
    return "🟪" * filled + "⬛" * (10 - filled)


class Fun(commands.Cog):
    """Entertainment, games, and playful rating commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(name="8ball", description="Ask the magic 8-ball a question.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def eight_ball(self, ctx: commands.Context, *, question: str) -> None:
        q = question.strip()
        if not q:
            await ctx.send(embed=error_embed("Invalid Question", "Please provide a question.", footer="TSUKINA • FUN"), ephemeral=True)
            return
        answer = random.choice(_8BALL_ANSWERS)
        embed = cyber_embed("Magic 8-Ball", f"**Question:** {q[:200]}\n**Answer:** {answer}", color=CYBER_VOID_PRIMARY, footer="TSUKINA • FUN")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="coinflip", description="Flip a fair coin (Heads or Tails).")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def coinflip(self, ctx: commands.Context) -> None:
        result = random.choice(("Heads", "Tails"))
        embed = cyber_embed("Coin Flip", f"The coin landed on **{result}**!", color=CYBER_VOID_ACCENT, footer="TSUKINA • FUN")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="dice", description="Roll a dice (2-100 sides, default 6).")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def dice(self, ctx: commands.Context, sides: int = 6) -> None:
        if sides < 2 or sides > 100:
            await ctx.send(embed=error_embed("Invalid Sides", "Sides must be between `2` and `100`.", footer="TSUKINA • FUN"), ephemeral=True)
            return
        roll = random.randint(1, sides)
        embed = cyber_embed("Dice Roll", f"You rolled a **{roll}** (1d{sides}).", color=CYBER_VOID_ACCENT, footer="TSUKINA • FUN")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="truth", description="Get a random SFW truth question.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def truth(self, ctx: commands.Context) -> None:
        embed = cyber_embed("Truth", random.choice(_TRUTHS), color=CYBER_VOID_PRIMARY, footer="TSUKINA • FUN")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="dare", description="Get a random harmless SFW dare.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def dare(self, ctx: commands.Context) -> None:
        embed = cyber_embed("Dare", random.choice(_DARES), color=CYBER_VOID_WARNING, footer="TSUKINA • FUN")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="nitro", description="Roll a fictional Nitro Luck game!")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def nitro(self, ctx: commands.Context) -> None:
        luck = random.randint(0, 100)
        embed = cyber_embed(
            "Nitro Luck Roll",
            f"{ctx.author.mention} rolled **{luck}%** Nitro Luck!\n*Just for fun — this is a game and not a real Discord Nitro gift or code.*",
            color=CYBER_VOID_SUCCESS if luck >= 80 else CYBER_VOID_PRIMARY,
            footer="TSUKINA • FUN",
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="roast", description="Send a lighthearted, friendly roast.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def roast(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        target = member or ctx.author
        embed = cyber_embed("Lighthearted Roast", f"{target.mention} {random.choice(_ROASTS)}", color=CYBER_VOID_WARNING, footer="TSUKINA • FUN")
        await ctx.send(embed=embed)

    async def _send_rating(
        self,
        ctx: commands.Context,
        title: str,
        label: str,
        member: discord.Member | None,
        *,
        low: int = 0,
        high: int = 100,
        unit: str = "%",
        disclaimer: str = "For entertainment only — not a real measurement.",
    ) -> None:
        target = member or ctx.author
        score = random.randint(low, high)
        pct = int(((score - low) / max(1, high - low)) * 100)
        embed = cyber_embed(title, f"Target: {target.mention}\n*{disclaimer}*", color=CYBER_VOID_ACCENT, footer="TSUKINA • FUN")
        add_safe_field(embed, label, f"{_bar(pct)} **{score}{unit}**", inline=False)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="iq", description="Roll a fictional IQ-style score.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def iq(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional IQ Meter", "Score", member, low=60, high=200, unit=" IQ")

    @commands.hybrid_command(name="dumb", description="Roll a playful fictional dumbness meter.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def dumb(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Goofiness Meter", "Level", member)

    @commands.hybrid_command(name="simprate", description="Roll a fictional simp meter.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def simprate(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Simp Meter", "Rate", member)

    @commands.hybrid_command(name="toxic", description="Roll a fictional toxicity meter.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def toxic(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Spice Meter", "Level", member)

    @commands.hybrid_command(name="genius", description="Roll a fictional genius score.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def genius(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Genius Meter", "Score", member)

    @commands.hybrid_command(name="brainrate", description="Roll a fictional brainpower score.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def brainrate(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Brainpower", "Rate", member)

    @commands.hybrid_command(name="howhot", description="Roll a fictional luck-based heat meter.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def howhot(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Heat Meter", "Luck", member, disclaimer="Random entertainment only — not an appearance evaluation.")

    @commands.hybrid_command(name="cute", description="Roll a playful fictional cuteness score.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def cute(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Cuteness Meter", "Score", member)

    @commands.hybrid_command(name="intelligence", description="Roll a fictional intelligence score.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def intelligence(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        await self._send_rating(ctx, "Fictional Intelligence", "Score", member)

    @commands.hybrid_command(name="gaymeter", description="Roll a fictional rainbow-energy vibe meter.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def gaymeter(self, ctx: commands.Context) -> None:
        score = random.randint(0, 100)
        embed = cyber_embed(
            "Rainbow Energy Meter",
            f"{ctx.author.mention} rolled **{score}%** rainbow energy!\n*Purely fictional entertainment — says nothing about anyone's identity.*",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • FUN",
        )
        add_safe_field(embed, "Vibe", f"{_bar(score)} **{score}%**", inline=False)
        await ctx.send(embed=embed)
