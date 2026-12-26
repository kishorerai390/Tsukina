"""Command metadata registry for help and introspection."""

from __future__ import annotations

from dataclasses import dataclass

from discord.ext import commands

from tsukina.core.permissions import AccessLevel


@dataclass(frozen=True)
class CommandMetadata:
    """Metadata describing a registered bot command."""

    name: str
    category: str
    description: str
    usage: str
    access_level: AccessLevel = AccessLevel.MEMBER
    hybrid: bool = False


class CommandRegistry:
    """Stores and queries registered command metadata without duplicates."""

    def __init__(self) -> None:
        self._commands: dict[str, CommandMetadata] = {}

    def register(self, meta: CommandMetadata) -> None:
        self._commands[meta.name] = meta

    def get(self, name: str) -> CommandMetadata | None:
        return self._commands.get(name)

    def all(self) -> list[CommandMetadata]:
        return sorted(self._commands.values(), key=lambda c: (c.category, c.name))

    def by_category(self) -> dict[str, list[CommandMetadata]]:
        grouped: dict[str, list[CommandMetadata]] = {}
        for meta in self.all():
            grouped.setdefault(meta.category, []).append(meta)
        return grouped

    @classmethod
    def from_bot(cls, bot: commands.Bot, prefix: str = "!") -> "CommandRegistry":
        """Build a registry from all commands currently loaded on `bot`."""
        registry = cls()
        for cmd in bot.commands:
            if cmd.hidden:
                continue
            category = cmd.cog_name or "General"
            description = cmd.description or cmd.short_doc or "No description provided."
            sig = f" {cmd.signature}" if cmd.signature else ""
            registry.register(
                CommandMetadata(
                    name=cmd.qualified_name,
                    category=category,
                    description=description,
                    usage=f"{prefix}{cmd.qualified_name}{sig}",
                    hybrid=isinstance(cmd, commands.HybridCommand),
                )
            )
        return registry
