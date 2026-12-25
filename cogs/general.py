
import discord
from discord.ext import commands

class General(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(
        name="ping",
        description="Check Tsukina's connection latency."
    )
    @commands.guild_only()
    async def ping(self, ctx: commands.Context):
        latency = round(self.bot.latency * 1000)

        embed = discord.Embed(
            title="🌙 Tsukina | Pong!",
            description="The bot is responding successfully.",
            color=discord.Color.from_rgb(139, 92, 246),
        )

        embed.add_field(
            name="WebSocket Latency",
            value=f"`{latency} ms`",
            inline=True,
        )

        embed.add_field(
            name="Status",
            value="🟢 Online",
            inline=True,
        )

        embed.set_footer(text="Tsukina • All-in-One Discord Bot")

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="about",
        description="View information about Tsukina."
    )
    @commands.guild_only()
    async def about(self, ctx: commands.Context):
        embed = discord.Embed(
            title="🌙 About Tsukina",
            description=(
                "Your all-in-one Discord server companion.\n\n"
                "Moderation • Security • Community • AI"
            ),
            color=discord.Color.from_rgb(139, 92, 246),
        )

        embed.add_field(
            name="Framework",
            value="discord.py",
            inline=True,
        )

        embed.add_field(
            name="Database",
            value="SQLite",
            inline=True,
        )

        embed.add_field(
            name="Developer",
            value="Tsukina Development Team",
            inline=False,
        )

        await ctx.send(embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(General(bot))