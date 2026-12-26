"""Interactive Cyber Void Automod Control Center."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    cyber_embed,
    error_embed,
)
from tsukina.ui.punishment_wizard import PunishmentSelectView
from tsukina.utils.time import format_duration

if TYPE_CHECKING:
    from tsukina.cogs.automod.cog import Automod

_THRESHOLD_LABELS: dict[str, str] = {
    "spam_threshold": "Spam Threshold (messages)",
    "spam_window_seconds": "Spam Time Window (seconds)",
    "repeat_threshold": "Repeat Threshold (identical messages)",
    "caps_ratio": "Caps Ratio (0.1 to 1.0)",
    "caps_min_length": "Minimum Caps Length (characters)",
    "mentions_threshold": "Mention Threshold (mentions)",
    "warning_threshold": "Warning Threshold (active warnings)",
}


class _PanelView(discord.ui.View):
    def __init__(self, author_id: int, guild: discord.Guild, automod: Automod, *, timeout: float = 180.0) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.guild = guild
        self.automod = automod

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the administrator who opened this panel can control it.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for item in self.children:
            if hasattr(item, "disabled"):
                item.disabled = True  # type: ignore[attr-defined]


class ThresholdValueModal(discord.ui.Modal, title="Update Automod Threshold"):
    """Modal for updating a single automod threshold."""

    value_input: discord.ui.TextInput = discord.ui.TextInput(
        label="New Value",
        placeholder="Enter a valid number",
        required=True,
        max_length=16,
    )

    def __init__(self, parent_view: GeneralSettingsView, key: str) -> None:
        super().__init__(title=f"Set {_THRESHOLD_LABELS.get(key, key)[:32]}")
        self.parent_view = parent_view
        self.key = key

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            raw = float(str(self.value_input.value).strip())
            await self.parent_view.automod.update_threshold(
                self.parent_view.guild.id, self.key, raw
            )
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Invalid Threshold", str(exc)),
                ephemeral=True,
            )
            return
        except Exception as exc:
            await interaction.response.send_message(
                embed=error_embed("Database Error", f"Failed to save threshold: {exc}"),
                ephemeral=True,
            )
            return

        embed = await self.parent_view.build_embed()
        await interaction.response.edit_message(embed=embed, view=self.parent_view)


class GeneralSettingsView(_PanelView):
    """Enable/disable automod and configure detection thresholds."""

    def __init__(self, author_id: int, guild: discord.Guild, automod: Automod) -> None:
        super().__init__(author_id, guild, automod)
        options = [
            discord.SelectOption(label=label, value=key)
            for key, label in _THRESHOLD_LABELS.items()
        ]
        self.threshold_select = discord.ui.Select(
            placeholder="Configure a detection threshold...",
            options=options,
        )
        self.threshold_select.callback = self._on_threshold_select  # type: ignore[method-assign]
        self.add_item(self.threshold_select)

    async def build_embed(self) -> discord.Embed:
        cfg = await self.automod.get_config(self.guild.id)
        state = "Enabled" if cfg.enabled else "Disabled"
        return cyber_embed(
            "🛡️ General Automod Settings",
            f"**Status:** `{state}`\n\n"
            f"- **Spam:** `{cfg.spam_threshold}` messages / `{cfg.spam_window_seconds}s`\n"
            f"- **Repeat:** `{cfg.repeat_threshold}` identical messages\n"
            f"- **Caps:** `{int(cfg.caps_ratio * 100)}%` (min `{cfg.caps_min_length}` chars)\n"
            f"- **Mentions:** `{cfg.mentions_threshold}` mentions\n"
            f"- **Warning Threshold:** `{cfg.warning_threshold}` active warnings",
            color=CYBER_VOID_PRIMARY if cfg.enabled else CYBER_VOID_ACCENT,
        )

    async def _on_threshold_select(self, interaction: discord.Interaction) -> None:
        key = self.threshold_select.values[0]
        await interaction.response.send_modal(ThresholdValueModal(self, key))

    @discord.ui.button(label="Enable Automod", style=discord.ButtonStyle.success)
    async def enable_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.automod.set_enabled(self.guild.id, True)
            embed = await self.build_embed()
        except Exception as exc:
            await interaction.response.send_message(
                embed=error_embed("Database Error", f"Failed to enable automod: {exc}"),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Disable Automod", style=discord.ButtonStyle.danger)
    async def disable_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.automod.set_enabled(self.guild.id, False)
            embed = await self.build_embed()
        except Exception as exc:
            await interaction.response.send_message(
                embed=error_embed("Database Error", f"Failed to disable automod: {exc}"),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = AutomodControlCenterView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class ViolationSettingsView(_PanelView):
    """Dynamically inspect registered violations and their punishment rules."""

    def __init__(self, author_id: int, guild: discord.Guild, automod: Automod) -> None:
        super().__init__(author_id, guild, automod)
        options = [
            discord.SelectOption(label=v.display_name, value=v.id)
            for v in self.automod.punishments.registry.all()
        ]
        self.violation_select = discord.ui.Select(
            placeholder="Inspect a violation...",
            options=options,
        )
        self.violation_select.callback = self._on_select  # type: ignore[method-assign]
        self.add_item(self.violation_select)

    async def build_embed(self, selected_id: str | None = None) -> discord.Embed:
        configs = {
            c.violation_type: c
            for c in await self.automod.punishments.list_configs(self.guild.id)
        }
        if selected_id is not None:
            vdef = self.automod.punishments.registry.get(selected_id)
            cfg = configs.get(vdef.id)
            if cfg is None:
                desc = f"**ID:** `{vdef.id}`\n**Punishment:** `Not configured`"
            else:
                dur = format_duration(cfg.duration_seconds) if cfg.duration_seconds else "N/A"
                desc = (
                    f"**ID:** `{vdef.id}`\n"
                    f"**Punishment:** `{cfg.punishment_type}`\n"
                    f"**Duration:** `{dur}`\n"
                    f"**Trigger count:** `{cfg.trigger_count}`"
                )
            return cyber_embed(f"⚙️ Violation — {vdef.display_name}", desc, color=CYBER_VOID_PRIMARY)

        embed = cyber_embed(
            "⚙️ Registered Violations",
            "Select a violation below to inspect its configuration:",
            color=CYBER_VOID_PRIMARY,
        )
        for vdef in self.automod.punishments.registry.all():
            cfg = configs.get(vdef.id)
            val = f"`{cfg.punishment_type}` (x{cfg.trigger_count})" if cfg else "`Not configured`"
            embed.add_field(name=f"{vdef.display_name} (`{vdef.id}`)", value=val, inline=True)
        return embed

    async def _on_select(self, interaction: discord.Interaction) -> None:
        vid = self.violation_select.values[0]
        await interaction.response.edit_message(embed=await self.build_embed(vid), view=self)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = AutomodControlCenterView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class ExemptionsView(_PanelView):
    """Manage exempt roles and channels for the current guild."""

    def __init__(self, author_id: int, guild: discord.Guild, automod: Automod) -> None:
        super().__init__(author_id, guild, automod)
        self.role_select = discord.ui.RoleSelect(
            placeholder="Toggle exempt role (add/remove)...",
            min_values=1,
            max_values=1,
        )
        self.role_select.callback = self._on_role_select  # type: ignore[method-assign]
        self.add_item(self.role_select)

        self.channel_select = discord.ui.ChannelSelect(
            placeholder="Toggle exempt channel (add/remove)...",
            min_values=1,
            max_values=1,
        )
        self.channel_select.callback = self._on_channel_select  # type: ignore[method-assign]
        self.add_item(self.channel_select)

    async def build_embed(self) -> discord.Embed:
        cfg = await self.automod.get_config(self.guild.id)
        roles_text = ", ".join(f"<@&{r}>" for r in cfg.exempt_roles) or "None"
        chans_text = ", ".join(f"<#{c}>" for c in cfg.exempt_channels) or "None"
        return cyber_embed(
            "🚫 Automod Exemptions",
            f"**Exempt Roles:** {roles_text}\n**Exempt Channels:** {chans_text}",
            color=CYBER_VOID_PRIMARY,
        )

    async def _on_role_select(self, interaction: discord.Interaction) -> None:
        role = self.role_select.values[0]
        if getattr(role, "guild", None) is not None and role.guild.id != self.guild.id:
            await interaction.response.send_message(
                embed=error_embed("Invalid Role", "Role does not belong to this server."),
                ephemeral=True,
            )
            return
        try:
            await self.automod.toggle_exempt_role(self.guild.id, role.id)
            embed = await self.build_embed()
        except Exception as exc:
            await interaction.response.send_message(
                embed=error_embed("Database Error", f"Failed to update exempt role: {exc}"),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    async def _on_channel_select(self, interaction: discord.Interaction) -> None:
        channel = self.channel_select.values[0]
        if getattr(channel, "guild", None) is not None and channel.guild.id != self.guild.id:
            await interaction.response.send_message(
                embed=error_embed("Invalid Channel", "Channel does not belong to this server."),
                ephemeral=True,
            )
            return
        try:
            await self.automod.toggle_exempt_channel(self.guild.id, channel.id)
            embed = await self.build_embed()
        except Exception as exc:
            await interaction.response.send_message(
                embed=error_embed("Database Error", f"Failed to update exempt channel: {exc}"),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = AutomodControlCenterView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class EnforcementHistoryView(_PanelView):
    """Paginated enforcement & moderation history for the current guild."""

    def __init__(self, author_id: int, guild: discord.Guild, automod: Automod, *, page_size: int = 5) -> None:
        super().__init__(author_id, guild, automod)
        self.page_size = page_size
        self.page = 0
        self.total_pages = 1

    async def build_embed(self) -> discord.Embed:
        rows = await self.automod.db.fetchall(
            """
            SELECT e.violation_type, e.status, e.case_id, e.updated_at,
                   c.target_id, c.action
            FROM enforcement_events e
            LEFT JOIN moderation_cases c
              ON e.guild_id = c.guild_id AND e.case_id = c.case_id
            WHERE e.guild_id = ?
            ORDER BY e.id DESC
            LIMIT 50
            """,
            (self.guild.id,),
        )
        self.total_pages = max(1, (len(rows) + self.page_size - 1) // self.page_size)
        self.page = min(self.page, self.total_pages - 1)
        self.prev_btn.disabled = self.page <= 0
        self.next_btn.disabled = self.page >= self.total_pages - 1

        chunk = rows[self.page * self.page_size : (self.page + 1) * self.page_size]
        embed = cyber_embed(
            "📋 Enforcement History",
            f"Page {self.page + 1} of {self.total_pages}" if rows else "No enforcement events recorded yet.",
            color=CYBER_VOID_PRIMARY,
        )
        for r in chunk:
            target = f"<@{r['target_id']}>" if r["target_id"] else "N/A"
            action = r["action"] or "N/A"
            case_txt = f"#{r['case_id']}" if r["case_id"] else "N/A"
            embed.add_field(
                name=f"{r['violation_type']} • {r['status']} (Case {case_txt})",
                value=f"**Target:** {target} | **Action:** `{action}` | **At:** {r['updated_at']}",
                inline=False,
            )
        return embed

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = min(self.total_pages - 1, self.page + 1)
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = AutomodControlCenterView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class AutomodControlCenterView(_PanelView):
    """Main interactive Automod Control Center."""

    async def build_embed(self) -> discord.Embed:
        cfg = await self.automod.get_config(self.guild.id)
        punishments = await self.automod.punishments.list_configs(self.guild.id)
        registered = len(self.automod.punishments.registry.all())
        state = "Enabled" if cfg.enabled else "Disabled"
        return cyber_embed(
            "TSUKINA AUTOMOD CONTROL CENTER",
            "Manage your server's automatic moderation, violation detection, punishment rules, and exemptions from one place.\n\n"
            f"- **Automod Status:** `{state}`\n"
            f"- **Registered Violations:** `{registered}`\n"
            f"- **Configured Punishments:** `{len(punishments)}`\n"
            f"- **Exemptions:** `{len(cfg.exempt_roles)}` role(s), `{len(cfg.exempt_channels)}` channel(s)",
            color=CYBER_VOID_PRIMARY if cfg.enabled else CYBER_VOID_ACCENT,
        )

    @discord.ui.button(label="🛡️ General Settings", style=discord.ButtonStyle.primary, row=0)
    async def general_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = GeneralSettingsView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(label="⚙️ Violation Settings", style=discord.ButtonStyle.primary, row=0)
    async def violations_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = ViolationSettingsView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(label="🔨 Punishment Settings", style=discord.ButtonStyle.primary, row=0)
    async def punishments_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        async def _back_to_panel(back_inter: discord.Interaction) -> None:
            home = AutomodControlCenterView(self.author_id, self.guild, self.automod)
            await back_inter.response.edit_message(embed=await home.build_embed(), view=home)

        view = PunishmentSelectView(
            self.author_id,
            self.guild.id,
            self.automod.punishments,
            on_back=_back_to_panel,
        )
        self.stop()
        await interaction.response.edit_message(
            embed=cyber_embed(
                "Configure Automatic Punishment",
                "Select a **violation** (or **🌐 All Violations**) and the **punishment** Tsukina should apply.",
                color=CYBER_VOID_ACCENT,
            ),
            view=view,
        )

    @discord.ui.button(label="🚫 Exemptions", style=discord.ButtonStyle.secondary, row=1)
    async def exemptions_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = ExemptionsView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(label="📋 Enforcement History", style=discord.ButtonStyle.secondary, row=1)
    async def history_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = EnforcementHistoryView(self.author_id, self.guild, self.automod)
        self.stop()
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(label="🔄 Refresh", style=discord.ButtonStyle.secondary, row=1)
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="❌ Close", style=discord.ButtonStyle.danger, row=1)
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(view=None)
