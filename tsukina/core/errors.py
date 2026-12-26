"""Centralized exceptions and command error handling."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from tsukina.core.permissions import AccessLevel
from tsukina.ui.embeds import error_embed

logger = logging.getLogger(__name__)


class TsukinaError(commands.CheckFailure):
    """Base exception for Tsukina command check failures."""


class InsufficientAccessError(TsukinaError):
    """Raised when a user lacks the required AccessLevel."""

    def __init__(self, required: AccessLevel, current: AccessLevel) -> None:
        self.required = required
        self.current = current
        super().__init__(
            f"Requires `{required.name}` access (you have `{current.name}`)."
        )


class CommandCooldownError(TsukinaError):
    """Raised when a command is invoked while on cooldown."""

    def __init__(self, retry_after: float, scope: str) -> None:
        self.retry_after = retry_after
        self.scope = scope
        super().__init__(
            f"Command is on {scope} cooldown. Try again in `{retry_after:.1f}s`."
        )


class GuildOnlyError(TsukinaError):
    """Raised when a guild-only command is invoked in DMs."""

    def __init__(self) -> None:
        super().__init__("This command can only be used inside a Discord server.")


async def handle_command_error(
    ctx: commands.Context,
    error: commands.CommandError,
) -> None:
    """Centralized error handler for prefix and hybrid commands."""
    original = getattr(error, "original", error)

    if isinstance(error, commands.CommandNotFound):
        return

    if isinstance(original, InsufficientAccessError):
        await ctx.send(
            embed=error_embed("Access Denied", str(original)),
            ephemeral=True,
        )
        return

    if isinstance(original, CommandCooldownError):
        await ctx.send(
            embed=error_embed("Cooldown Active", str(original)),
            ephemeral=True,
        )
        return

    if isinstance(original, GuildOnlyError):
        await ctx.send(
            embed=error_embed("Server Only", str(original)),
            ephemeral=True,
        )
        return

    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(
            embed=error_embed(
                "Missing Argument",
                f"Missing required argument: `{error.param.name}`.",
            ),
            ephemeral=True,
        )
        return

    if isinstance(error, commands.BadArgument):
        await ctx.send(
            embed=error_embed("Invalid Argument", str(error)),
            ephemeral=True,
        )
        return

    if isinstance(error, commands.CheckFailure):
        await ctx.send(
            embed=error_embed("Check Failed", str(error) or "You cannot run this command."),
            ephemeral=True,
        )
        return

    logger.exception(
        "Unhandled error in command '%s'",
        ctx.command.qualified_name if ctx.command else "unknown",
        exc_info=original,
    )
    await ctx.send(
        embed=error_embed(
            "Unexpected Error",
            "An unexpected error occurred while running this command.",
        ),
        ephemeral=True,
    )


async def handle_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
) -> None:
    """Centralized error handler for slash/application commands."""
    original = getattr(error, "original", error)

    if isinstance(error, app_commands.MissingPermissions):
        embed = error_embed("Missing Permissions", str(error))
    elif isinstance(error, app_commands.CommandOnCooldown):
        embed = error_embed(
            "Cooldown Active",
            f"Command is on cooldown. Try again in `{error.retry_after:.1f}s`.",
        )
    elif isinstance(original, (InsufficientAccessError, CommandCooldownError, GuildOnlyError)):
        embed = error_embed("Command Error", str(original))
    elif isinstance(error, app_commands.CheckFailure):
        embed = error_embed("Check Failed", str(error) or "You cannot run this command.")
    else:
        cmd_name = interaction.command.qualified_name if interaction.command else "unknown"
        logger.exception("Unhandled error in app command '%s'", cmd_name, exc_info=original)
        embed = error_embed(
            "Unexpected Error",
            "An unexpected error occurred while running this command.",
        )

    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)
