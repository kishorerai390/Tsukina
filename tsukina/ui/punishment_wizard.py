"""Interactive Cyber Void wizard for configuring automatic punishments."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import discord

from tsukina.services.punishment_service import PunishmentService
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    cyber_embed,
    error_embed,
    success_embed,
)
from tsukina.utils.time import MAX_TIMEOUT_SECONDS, format_duration, parse_duration

ALL_VIOLATIONS_VALUE = "__all__"

_PUNISHMENT_DESCRIPTIONS = {
    "warn": "Record an official warning for the member.",
    "timeout": "Temporarily mute the member (requires a duration).",
    "kick": "Remove the member from the server.",
    "ban": "Permanently ban the member from the server.",
    "softban": "Ban and immediately unban to clear recent messages.",
}


class _AuthorizedView(discord.ui.View):
    def __init__(self, author_id: int, *, timeout: float = 120.0) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the administrator who started this setup can interact with it.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for item in self.children:
            if hasattr(item, "disabled"):
                item.disabled = True  # type: ignore[attr-defined]


class PunishmentConfirmView(_AuthorizedView):
    """Final confirmation step before saving a punishment rule."""

    def __init__(
        self,
        author_id: int,
        guild_id: int,
        service: PunishmentService,
        violation_id: str,
        punishment_type: str,
        duration_seconds: int | None,
        trigger_count: int = 1,
    ) -> None:
        super().__init__(author_id=author_id)
        self.guild_id = guild_id
        self.service = service
        self.violation_id = violation_id
        self.punishment_type = punishment_type
        self.duration_seconds = duration_seconds
        self.trigger_count = trigger_count
        if self.violation_id == ALL_VIOLATIONS_VALUE:
            self.save_button.label = "✅ Apply to All"

    def build_embed(self) -> discord.Embed:
        dur_text = (
            format_duration(self.duration_seconds)
            if self.duration_seconds is not None
            else "Not required"
        )
        if self.violation_id == ALL_VIOLATIONS_VALUE:
            count = len(self.service.registry.all())
            return cyber_embed(
                "Configure All Violations",
                f"- **Scope:** All registered violations\n"
                f"- **Punishment:** {self.punishment_type.title()}\n"
                f"- **Duration:** {dur_text}\n"
                f"- **Trigger count:** {self.trigger_count} violation(s)\n"
                f"- **Affected configurations:** {count}\n\n"
                f"⚠️ This will update the punishment configuration for every registered violation in this server.",
                color=CYBER_VOID_PRIMARY,
            )
        vdef = self.service.registry.get(self.violation_id)
        return cyber_embed(
            f"Configure {vdef.display_name} Punishment",
            f"- **Violation:** {vdef.display_name}\n"
            f"- **Action:** {self.punishment_type.title()}\n"
            f"- **Duration:** {dur_text}\n"
            f"- **Trigger count:** {self.trigger_count} violation(s)",
            color=CYBER_VOID_PRIMARY,
        )

    @discord.ui.button(label="✅ Save Configuration", style=discord.ButtonStyle.success)
    async def save_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        try:
            if self.violation_id == ALL_VIOLATIONS_VALUE:
                configs = await self.service.set_all_configs(
                    guild_id=self.guild_id,
                    punishment_type=self.punishment_type,
                    updated_by=interaction.user.id,
                    duration_seconds=self.duration_seconds,
                    trigger_count=self.trigger_count,
                )
                self.stop()
                dur_line = (
                    f"\n**Duration:** `{format_duration(self.duration_seconds)}`"
                    if self.duration_seconds
                    else ""
                )
                await interaction.response.edit_message(
                    embed=success_embed(
                        "All Punishments Updated",
                        f"**Updated violations:** `{len(configs)}`\n"
                        f"**Action:** `{self.punishment_type}`{dur_line}",
                    ),
                    view=None,
                )
                return

            cfg = await self.service.set_config(
                guild_id=self.guild_id,
                violation_type=self.violation_id,
                punishment_type=self.punishment_type,
                updated_by=interaction.user.id,
                duration_seconds=self.duration_seconds,
                trigger_count=self.trigger_count,
            )
        except ValueError as exc:
            self.stop()
            await interaction.response.edit_message(
                embed=error_embed("Invalid Configuration", str(exc)),
                view=None,
            )
            return

        self.stop()
        dur_line = (
            f"\n**Duration:** `{format_duration(cfg.duration_seconds)}`"
            if cfg.duration_seconds
            else ""
        )
        await interaction.response.edit_message(
            embed=success_embed(
                "Punishment Saved",
                f"**Violation:** `{cfg.violation_type}`\n"
                f"**Action:** `{cfg.punishment_type}`{dur_line}",
            ),
            view=None,
        )

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.danger)
    async def cancel_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(
            embed=error_embed("Cancelled", "Punishment configuration was cancelled."),
            view=None,
        )


class CustomTriggerCountModal(discord.ui.Modal, title="Custom Violation Count"):
    """Modal prompting for a custom violation count (1-100)."""

    count_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Violations Before Punishment",
        placeholder="Enter a number between 1 and 100",
        required=True,
        max_length=3,
    )

    def __init__(
        self,
        author_id: int,
        guild_id: int,
        service: PunishmentService,
        violation_id: str,
        punishment_type: str,
        duration_seconds: int | None,
    ) -> None:
        super().__init__()
        self.author_id = author_id
        self.guild_id = guild_id
        self.service = service
        self.violation_id = violation_id
        self.punishment_type = punishment_type
        self.duration_seconds = duration_seconds

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            count = int(str(self.count_input.value).strip())
            if count < 1 or count > 100:
                raise ValueError("Count must be between 1 and 100.")
        except ValueError:
            await interaction.response.send_message(
                embed=error_embed("Invalid Count", "Enter a whole number between `1` and `100`."),
                ephemeral=True,
            )
            return

        confirm = PunishmentConfirmView(
            author_id=self.author_id,
            guild_id=self.guild_id,
            service=self.service,
            violation_id=self.violation_id,
            punishment_type=self.punishment_type,
            duration_seconds=self.duration_seconds,
            trigger_count=count,
        )
        await interaction.response.edit_message(embed=confirm.build_embed(), view=confirm)


class PunishmentTriggerCountView(_AuthorizedView):
    """Step 3: Choose how many violations should happen before punishment."""

    def __init__(
        self,
        author_id: int,
        guild_id: int,
        service: PunishmentService,
        violation_id: str,
        punishment_type: str,
        duration_seconds: int | None,
    ) -> None:
        super().__init__(author_id=author_id)
        self.guild_id = guild_id
        self.service = service
        self.violation_id = violation_id
        self.punishment_type = punishment_type
        self.duration_seconds = duration_seconds

        options = [
            discord.SelectOption(label="1 violation", value="1", description="Punish immediately on the first violation."),
            discord.SelectOption(label="2 violations", value="2", description="Punish on the 2nd violation."),
            discord.SelectOption(label="3 violations", value="3", description="Punish on the 3rd violation."),
            discord.SelectOption(label="5 violations", value="5", description="Punish on the 5th violation."),
            discord.SelectOption(label="10 violations", value="10", description="Punish on the 10th violation."),
            discord.SelectOption(label="Custom count", value="custom", description="Enter a custom number (1-100)."),
        ]
        self.count_select = discord.ui.Select(
            placeholder="How many violations before punishment?",
            options=options,
        )
        self.count_select.callback = self._on_count_select  # type: ignore[method-assign]
        self.add_item(self.count_select)

    def build_embed(self) -> discord.Embed:
        return cyber_embed(
            "How many violations should happen before punishment?",
            "Choose how many qualifying violations must occur before Tsukina applies this punishment.",
            color=CYBER_VOID_ACCENT,
        )

    async def _on_count_select(self, interaction: discord.Interaction) -> None:
        choice = self.count_select.values[0]
        if choice == "custom":
            await interaction.response.send_modal(
                CustomTriggerCountModal(
                    author_id=self.author_id,
                    guild_id=self.guild_id,
                    service=self.service,
                    violation_id=self.violation_id,
                    punishment_type=self.punishment_type,
                    duration_seconds=self.duration_seconds,
                )
            )
            return

        confirm = PunishmentConfirmView(
            author_id=self.author_id,
            guild_id=self.guild_id,
            service=self.service,
            violation_id=self.violation_id,
            punishment_type=self.punishment_type,
            duration_seconds=self.duration_seconds,
            trigger_count=int(choice),
        )
        self.stop()
        await interaction.response.edit_message(embed=confirm.build_embed(), view=confirm)


class TimeoutDurationModal(discord.ui.Modal, title="Set Timeout Duration"):
    """Modal prompting for a timeout duration (e.g. 10m, 2h, 7d)."""

    duration_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Timeout Duration",
        placeholder="e.g. 10s, 10m, 2h, 7d (max 28d)",
        required=True,
        max_length=16,
    )

    def __init__(
        self,
        author_id: int,
        guild_id: int,
        service: PunishmentService,
        violation_id: str,
    ) -> None:
        super().__init__()
        self.author_id = author_id
        self.guild_id = guild_id
        self.service = service
        self.violation_id = violation_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            delta = parse_duration(str(self.duration_input.value), max_seconds=MAX_TIMEOUT_SECONDS)
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Invalid Duration", str(exc)),
                ephemeral=True,
            )
            return

        trigger_view = PunishmentTriggerCountView(
            author_id=self.author_id,
            guild_id=self.guild_id,
            service=self.service,
            violation_id=self.violation_id,
            punishment_type="timeout",
            duration_seconds=int(delta.total_seconds()),
        )
        await interaction.response.edit_message(embed=trigger_view.build_embed(), view=trigger_view)


class PunishmentSelectView(_AuthorizedView):
    """Step 2: Select violation and punishment action."""

    def __init__(
        self,
        author_id: int,
        guild_id: int,
        service: PunishmentService,
        *,
        on_back: Callable[[discord.Interaction], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(author_id=author_id)
        self.guild_id = guild_id
        self.service = service
        self._on_back = on_back
        self.selected_violation: str | None = None
        self.selected_punishment: str | None = None

        v_options = [
            discord.SelectOption(
                label="🌐 All Violations",
                value=ALL_VIOLATIONS_VALUE,
                description="Apply the selected punishment to every registered violation at once.",
            )
        ] + [
            discord.SelectOption(label=v.display_name, value=v.id)
            for v in self.service.registry.all()
        ]
        self.violation_select = discord.ui.Select(
            placeholder="1. Choose a violation...",
            options=v_options,
        )
        self.violation_select.callback = self._on_violation_select  # type: ignore[method-assign]
        self.add_item(self.violation_select)

        p_options = [
            discord.SelectOption(
                label=p.title(),
                value=p,
                description=_PUNISHMENT_DESCRIPTIONS[p],
            )
            for p in ("warn", "timeout", "kick", "ban", "softban")
        ]
        self.punishment_select = discord.ui.Select(
            placeholder="2. Choose a punishment...",
            options=p_options,
        )
        self.punishment_select.callback = self._on_punishment_select  # type: ignore[method-assign]
        self.add_item(self.punishment_select)

        if self._on_back is not None:
            back_btn = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary)
            back_btn.callback = self._handle_back  # type: ignore[method-assign]
            self.add_item(back_btn)

    async def _handle_back(self, interaction: discord.Interaction) -> None:
        if self._on_back is not None:
            self.stop()
            await self._on_back(interaction)

    async def _maybe_advance(self, interaction: discord.Interaction) -> None:
        if self.selected_violation is None or self.selected_punishment is None:
            await interaction.response.defer()
            return

        if self.selected_punishment == "timeout":
            await interaction.response.send_modal(
                TimeoutDurationModal(
                    author_id=self.author_id,
                    guild_id=self.guild_id,
                    service=self.service,
                    violation_id=self.selected_violation,
                )
            )
            return

        trigger_view = PunishmentTriggerCountView(
            author_id=self.author_id,
            guild_id=self.guild_id,
            service=self.service,
            violation_id=self.selected_violation,
            punishment_type=self.selected_punishment,
            duration_seconds=None,
        )
        self.stop()
        await interaction.response.edit_message(embed=trigger_view.build_embed(), view=trigger_view)

    async def _on_violation_select(self, interaction: discord.Interaction) -> None:
        self.selected_violation = self.violation_select.values[0]
        await self._maybe_advance(interaction)

    async def _on_punishment_select(self, interaction: discord.Interaction) -> None:
        self.selected_punishment = self.punishment_select.values[0]
        await self._maybe_advance(interaction)


class PunishmentEntryView(_AuthorizedView):
    """Step 1: One-button entry into the punishment configuration wizard."""

    def __init__(
        self,
        author_id: int,
        guild_id: int,
        service: PunishmentService,
    ) -> None:
        super().__init__(author_id=author_id)
        self.guild_id = guild_id
        self.service = service

    @discord.ui.button(label="⚙️ Configure Punishment", style=discord.ButtonStyle.primary)
    async def configure_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        select_view = PunishmentSelectView(
            author_id=self.author_id,
            guild_id=self.guild_id,
            service=self.service,
        )
        self.stop()
        await interaction.response.edit_message(
            embed=cyber_embed(
                "Configure Automatic Punishment",
                "Select a **violation** and the **punishment** Tsukina should apply.",
                color=CYBER_VOID_ACCENT,
            ),
            view=select_view,
        )
