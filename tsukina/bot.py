import logging

import discord
from discord.ext import commands

from tsukina.config import Config
from tsukina.core.cooldowns import CooldownManager
from tsukina.core.errors import handle_app_command_error, handle_command_error
from tsukina.services.prefix_service import PrefixService
from tsukina.database import Database
from tsukina.dashboard.app import Dashboard

logger = logging.getLogger(__name__)


class TsukinaBot(commands.Bot):
    def __init__(self, config: Config):
        self.config = config

        self.db = Database(config.database_path)
        self.cooldowns = CooldownManager()

        self.dashboard = Dashboard(
            bot=self,
            host=config.dashboard_host,
            port=config.dashboard_port,
        )

        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.message_content = True

        super().__init__(
            command_prefix=self._resolve_prefix,
            intents=intents,
            help_command=None,
            case_insensitive=True,
        )
        self.tree.on_error = handle_app_command_error
        self.prefix_service = PrefixService(self.db, default_prefix=config.default_prefix)

    async def _resolve_prefix(self, bot: commands.Bot, message: discord.Message) -> list[str]:
        prefix = await self.prefix_service.get_prefix(message.guild.id if message.guild else None)
        return commands.when_mentioned_or(prefix)(bot, message)

    async def setup_hook(self):
        logger.info("Starting Tsukina initialization...")

        # 1. Database
        await self.db.connect()
        await self.db.initialize()

        # 2. Load extensions
        extensions = [
            "tsukina.cogs.general",
            "tsukina.cogs.moderation",
            "tsukina.cogs.automod",
            "tsukina.cogs.logging",
            "tsukina.cogs.security",
            "tsukina.cogs.welcome",
            "tsukina.cogs.tickets",
            "tsukina.cogs.leveling",
            "tsukina.cogs.suggestions",
            "tsukina.cogs.utility",
            "tsukina.cogs.social",
            "tsukina.cogs.fun",
            "tsukina.cogs.games",
            "tsukina.cogs.music",
        ]

        for extension in extensions:
            await self.load_extension(extension)
            logger.info("Loaded extension: %s", extension)

        # 3. Start dashboard
        await self.dashboard.start()

        # 4. Publish application commands globally so they are available in
        # every server where Tsukina is installed. This must not depend on
        # DEV_GUILD_ID being configured.
        try:
            synced = await self.tree.sync()
            logger.info("Global slash-command sync completed: %s commands", len(synced))
        except discord.Forbidden:
            logger.exception(
                "Global slash-command sync failed (403 Forbidden / Missing Access). "
                "Ensure the bot is installed with the applications.commands scope. "
                "Continuing startup; global commands will remain unavailable until sync succeeds."
            )
        except discord.HTTPException:
            logger.exception(
                "Global slash-command sync failed due to a Discord API error. "
                "Continuing startup; global commands will remain unavailable until sync succeeds."
            )

        # 5. Keep an optional development-guild sync for fast iteration.
        # Production availability comes from the global sync above.
        if self.config.dev_guild_id:
            guild = discord.Object(id=self.config.dev_guild_id)
            self.tree.copy_global_to(guild=guild)

            try:
                guild_synced = await self.tree.sync(guild=guild)
                logger.info(
                    "Development guild sync completed: %s commands (guild_id=%s)",
                    len(guild_synced),
                    self.config.dev_guild_id,
                )
            except discord.Forbidden:
                logger.exception(
                    "Development guild slash-command sync failed (403 Forbidden / Missing Access) "
                    "for DEV_GUILD_ID=%s. Global command sync has already been attempted; "
                    "continuing startup.",
                    self.config.dev_guild_id,
                )
            except discord.HTTPException:
                logger.exception(
                    "Development guild slash-command sync failed due to a Discord API error "
                    "for DEV_GUILD_ID=%s. Global command sync has already been attempted; "
                    "continuing startup.",
                    self.config.dev_guild_id,
                )

        logger.info("Tsukina initialization completed.")

    async def on_ready(self):
        logger.info("Tsukina connected as %s", self.user)
        logger.info("Connected to %s Discord servers.", len(self.guilds))

    async def on_command_error(
        self,
        ctx: commands.Context,
        error: commands.CommandError,
    ) -> None:
        await handle_command_error(ctx, error)

    async def close(self):
        logger.info("Shutting down Tsukina...")

        try:
            await self.dashboard.stop()
        finally:
            try:
                await self.db.close()
            finally:
                await super().close()
