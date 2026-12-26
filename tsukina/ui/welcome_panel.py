"""Interactive Cyber Void Welcome Control Panel and Member Onboarding UI."""

from __future__ import annotations

import logging

import discord

from tsukina.services.welcome_service import WelcomeService, render_template
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_WARNING,
    cyber_embed,
    error_embed,
    success_embed,
)

logger = logging.getLogger(__name__)


class OnboardingIntroModal(discord.ui.Modal, title="Introduce Yourself"):
    """Optional member introduction modal."""

    intro_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Tell us a bit about yourself",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=300,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        text = str(self.intro_input.value).strip()
        msg = "Introduction received! Welcome aboard." if text else "Welcome aboard!"
        await interaction.response.send_message(
            embed=success_embed("Onboarding Complete", msg),
            ephemeral=True,
        )


class OnboardingRulesView(discord.ui.View):
    """Rules acceptance screen for new members."""

    def __init__(self, target_user_id: int, guild: discord.Guild, service: WelcomeService) -> None:
        super().__init__(timeout=300.0)
        self.target_user_id = target_user_id
        self.guild = guild
        self.service = service
        self._accepted = False
        self._processing = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target_user_id:
            await interaction.response.send_message(
                "This onboarding prompt is for the joining member.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="✅ Accept Rules", style=discord.ButtonStyle.success)
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._processing or self._accepted:
            await interaction.response.defer()
            return
        self._processing = True
        try:
            cfg = await self.service.get_config(self.guild.id)
            role_note = ""
            if cfg.onboarding_role_id and isinstance(interaction.user, discord.Member):
                role = self.guild.get_role(cfg.onboarding_role_id)
                bot_member = self.guild.me
                if role is not None and bot_member.guild_permissions.manage_roles and role < bot_member.top_role:
                    try:
                        await interaction.user.add_roles(role, reason="Tsukina Onboarding Accepted")
                        role_note = f"\nAssigned role: {role.mention}"
                    except discord.HTTPException:
                        await interaction.response.send_message(
                            embed=error_embed(
                                "Role Assignment Failed",
                                "Could not assign verification role. Please try again.",
                            ),
                            ephemeral=True,
                        )
                        return

            self._accepted = True
            button.disabled = True
            self.stop()
            await interaction.response.edit_message(
                embed=success_embed("Rules Accepted", f"Thank you for accepting the rules!{role_note}"),
                view=None,
            )
        finally:
            self._processing = False

    @discord.ui.button(label="💬 Introduce Yourself", style=discord.ButtonStyle.secondary)
    async def intro_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(OnboardingIntroModal())


class OnboardingStartView(discord.ui.View):
    """Initial Start button attached to welcome messages when onboarding is enabled."""

    def __init__(self, target_user_id: int, guild: discord.Guild, service: WelcomeService) -> None:
        super().__init__(timeout=600.0)
        self.target_user_id = target_user_id
        self.guild = guild
        self.service = service

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target_user_id:
            await interaction.response.send_message(
                "Only the newly joined member can start this onboarding flow.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="🚀 Start", style=discord.ButtonStyle.primary)
    async def start_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.service.get_config(self.guild.id)
        rules_view = OnboardingRulesView(self.target_user_id, self.guild, self.service)
        await interaction.response.send_message(
            embed=cyber_embed(
                f"Server Rules — {self.guild.name}",
                cfg.onboarding_rules,
                color=CYBER_VOID_PRIMARY,
            ),
            view=rules_view,
            ephemeral=True,
        )


class _WelcomePanelBase(discord.ui.View):
    def __init__(self, author_id: int, guild: discord.Guild, service: WelcomeService, *, timeout: float = 180.0) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.guild = guild
        self.service = service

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


class MessageTemplateModal(discord.ui.Modal):
    """Modal to edit welcome or goodbye message template."""

    template_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Message Template",
        style=discord.TextStyle.paragraph,
        placeholder="Placeholders: {user}, {username}, {server}, {member_count}, {mention}",
        required=True,
        max_length=1000,
    )

    def __init__(self, parent_view: _WelcomePanelBase, field_name: str, title: str) -> None:
        super().__init__(title=title)
        self.parent_view = parent_view
        self.field_name = field_name

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            await self.parent_view.service.update_fields(
                self.parent_view.guild.id,
                **{self.field_name: str(self.template_input.value)},
            )
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Invalid Template", str(exc)),
                ephemeral=True,
            )
            return
        embed = await self.parent_view.build_embed()  # type: ignore[attr-defined]
        await interaction.response.edit_message(embed=embed, view=self.parent_view)


class WelcomeSettingsView(_WelcomePanelBase):
    def __init__(self, author_id: int, guild: discord.Guild, service: WelcomeService) -> None:
        super().__init__(author_id, guild, service)
        self.chan_select = discord.ui.ChannelSelect(placeholder="Select welcome channel...", min_values=1, max_values=1)
        self.chan_select.callback = self._on_channel  # type: ignore[method-assign]
        self.add_item(self.chan_select)

    async def build_embed(self) -> discord.Embed:
        cfg = await self.service.get_config(self.guild.id)
        ch = f"<#{cfg.welcome_channel_id}>" if cfg.welcome_channel_id else "Not set"
        return cyber_embed(
            "👋 Welcome Settings",
            f"**Enabled:** `{cfg.welcome_enabled}`\n"
            f"**Channel:** {ch}\n"
            f"**DM Welcome:** `{cfg.welcome_dm_enabled}`\n"
            f"**Message:**\n```{cfg.welcome_message}```",
            color=CYBER_VOID_PRIMARY,
        )

    async def _on_channel(self, interaction: discord.Interaction) -> None:
        ch = self.chan_select.values[0]
        try:
            await self.service.update_fields(self.guild.id, welcome_channel_id=ch.id)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to update welcome channel for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to save welcome channel. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Toggle Enable", style=discord.ButtonStyle.primary)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            cfg = await self.service.get_config(self.guild.id)
            await self.service.update_fields(self.guild.id, welcome_enabled=not cfg.welcome_enabled)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to toggle welcome_enabled for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to update welcome status. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Edit Message", style=discord.ButtonStyle.secondary)
    async def edit_msg_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(MessageTemplateModal(self, "welcome_message", "Edit Welcome Message"))

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = WelcomeControlPanelView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class GoodbyeSettingsView(_WelcomePanelBase):
    def __init__(self, author_id: int, guild: discord.Guild, service: WelcomeService) -> None:
        super().__init__(author_id, guild, service)
        self.chan_select = discord.ui.ChannelSelect(placeholder="Select goodbye channel...", min_values=1, max_values=1)
        self.chan_select.callback = self._on_channel  # type: ignore[method-assign]
        self.add_item(self.chan_select)

    async def build_embed(self) -> discord.Embed:
        cfg = await self.service.get_config(self.guild.id)
        ch = f"<#{cfg.goodbye_channel_id}>" if cfg.goodbye_channel_id else "Not set"
        return cyber_embed(
            "🚪 Goodbye Settings",
            f"**Enabled:** `{cfg.goodbye_enabled}`\n"
            f"**Channel:** {ch}\n"
            f"**Message:**\n```{cfg.goodbye_message}```",
            color=CYBER_VOID_PRIMARY,
        )

    async def _on_channel(self, interaction: discord.Interaction) -> None:
        ch = self.chan_select.values[0]
        try:
            await self.service.update_fields(self.guild.id, goodbye_channel_id=ch.id)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to update goodbye channel for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to save goodbye channel. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Toggle Enable", style=discord.ButtonStyle.primary)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            cfg = await self.service.get_config(self.guild.id)
            await self.service.update_fields(self.guild.id, goodbye_enabled=not cfg.goodbye_enabled)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to toggle goodbye_enabled for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to update goodbye status. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Edit Message", style=discord.ButtonStyle.secondary)
    async def edit_msg_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(MessageTemplateModal(self, "goodbye_message", "Edit Goodbye Message"))

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = WelcomeControlPanelView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class AutoRolesView(_WelcomePanelBase):
    def __init__(self, author_id: int, guild: discord.Guild, service: WelcomeService) -> None:
        super().__init__(author_id, guild, service)
        self.role_select = discord.ui.RoleSelect(placeholder="Toggle auto-role (add/remove)...", min_values=1, max_values=1)
        self.role_select.callback = self._on_role  # type: ignore[method-assign]
        self.add_item(self.role_select)

    async def build_embed(self) -> discord.Embed:
        cfg = await self.service.get_config(self.guild.id)
        roles = ", ".join(f"<@&{r}>" for r in cfg.autorole_ids) or "None"
        return cyber_embed(
            "🎭 Auto Roles",
            f"**Configured Roles:** {roles}\n"
            f"**Delay:** `{cfg.autorole_delay_seconds}s`\n"
            f"**Ignore Bots:** `{cfg.autorole_ignore_bots}`",
            color=CYBER_VOID_PRIMARY,
        )

    async def _on_role(self, interaction: discord.Interaction) -> None:
        role = self.role_select.values[0]
        try:
            await self.service.toggle_autorole(self.guild.id, role.id)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to toggle autorole %s for guild %s", role.id, self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to update auto-roles. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = WelcomeControlPanelView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)


class WelcomeControlPanelView(_WelcomePanelBase):
    """Main Welcome & Onboarding Control Panel."""

    async def build_embed(self) -> discord.Embed:
        cfg = await self.service.get_config(self.guild.id)
        return cyber_embed(
            "TSUKINA WELCOME & ONBOARDING PANEL",
            f"- **Welcome:** `{'Enabled' if cfg.welcome_enabled else 'Disabled'}`\n"
            f"- **Goodbye:** `{'Enabled' if cfg.goodbye_enabled else 'Disabled'}`\n"
            f"- **Auto Roles:** `{len(cfg.autorole_ids)}` role(s)\n"
            f"- **Onboarding:** `{'Enabled' if cfg.onboarding_enabled else 'Disabled'}`",
            color=CYBER_VOID_PRIMARY,
        )

    @discord.ui.button(label="Welcome Settings", style=discord.ButtonStyle.primary, row=0)
    async def welcome_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        v = WelcomeSettingsView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await v.build_embed(), view=v)

    @discord.ui.button(label="Goodbye Settings", style=discord.ButtonStyle.primary, row=0)
    async def goodbye_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        v = GoodbyeSettingsView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await v.build_embed(), view=v)

    @discord.ui.button(label="Auto Roles", style=discord.ButtonStyle.primary, row=0)
    async def autorole_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        v = AutoRolesView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await v.build_embed(), view=v)

    @discord.ui.button(label="Toggle Onboarding", style=discord.ButtonStyle.secondary, row=1)
    async def onboarding_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            cfg = await self.service.get_config(self.guild.id)
            await self.service.update_fields(self.guild.id, onboarding_enabled=not cfg.onboarding_enabled)
            embed = await self.build_embed()
        except Exception:
            logger.exception("Failed to toggle onboarding for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to update onboarding status. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Preview", style=discord.ButtonStyle.secondary, row=1)
    async def preview_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.service.get_config(self.guild.id)
        rendered = render_template(cfg.welcome_message, interaction.user, self.guild)
        await interaction.response.send_message(
            embed=cyber_embed("Welcome Preview", rendered, color=CYBER_VOID_ACCENT),
            ephemeral=True,
        )

    @discord.ui.button(label="Reset Settings", style=discord.ButtonStyle.danger, row=1)
    async def reset_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        confirm = WelcomeResetConfirmView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(
            embed=cyber_embed(
                "Confirm Reset",
                "Are you sure you want to reset all Welcome, Goodbye, Auto-Role, and Onboarding settings for this server?",
                color=CYBER_VOID_WARNING,
            ),
            view=confirm,
        )


class WelcomeResetConfirmView(_WelcomePanelBase):
    """Confirmation view before resetting welcome_configs for a guild."""

    def __init__(self, author_id: int, guild: discord.Guild, service: WelcomeService) -> None:
        super().__init__(author_id, guild, service)
        self._processing = False

    @discord.ui.button(label="Confirm Reset", style=discord.ButtonStyle.danger)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._processing:
            await interaction.response.defer()
            return
        self._processing = True
        try:
            await self.service.reset_config(self.guild.id)
            home = WelcomeControlPanelView(self.author_id, self.guild, self.service)
            embed = await home.build_embed()
        except Exception:
            self._processing = False
            logger.exception("Failed to reset welcome_configs for guild %s", self.guild.id)
            await interaction.response.send_message(
                embed=error_embed("Database Error", "Unable to reset settings. Please try again."),
                ephemeral=True,
            )
            return
        self.stop()
        await interaction.response.edit_message(embed=embed, view=home)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        home = WelcomeControlPanelView(self.author_id, self.guild, self.service)
        self.stop()
        await interaction.response.edit_message(embed=await home.build_embed(), view=home)
