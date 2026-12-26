
import logging

import discord
from discord.ext import commands

from tsukina.config import Config
from tsukina.core.cooldowns import CooldownManager
from tsukina.core.errors import handle_app_command_error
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

        # 4. Sync only to development guild
        if self.config.dev_guild_id:
            guild = discord.Object(
                id=self.config.dev_guild_id
            )

            self.tree.copy_global_to(guild=guild)

            try:
                synced = await self.tree.sync(guild=guild)

                logger.info(
                    "Development guild sync completed: %s commands",
                    len(synced),
                )
            except discord.Forbidden:
                logger.error(
                    "Development guild slash-command sync failed (403 Forbidden / Missing Access) "
                    "for DEV_GUILD_ID=%s. Ensure the bot is in that guild and was invited with "
                    "the 'applications.commands' scope. Continuing startup without guild sync.",
                    self.config.dev_guild_id,
                )
        else:
            logger.warning(
                "DEV_GUILD_ID not configured. "
                "Slash command synchronization skipped."
            )

        logger.info("Tsukina initialization completed.")

    async def on_ready(self):
        logger.info(
            "Tsukina connected as %s",
            self.user,
        )

        logger.info(
            "Connected to %s Discord servers.",
            len(self.guilds),
        )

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