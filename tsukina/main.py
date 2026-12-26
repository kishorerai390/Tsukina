
import asyncio
import logging

from tsukina.config import Config
from tsukina.bot import TsukinaBot
from tsukina.logging_config import setup_logging
from tsukina.services.backup_service import BackupService

async def main():
    config = Config.load()

    setup_logging(config.log_level)

    logger = logging.getLogger("tsukina")

    backup_service = BackupService(config.database_path)
    await backup_service.restore_if_needed()

    bot = TsukinaBot(config)

    try:
        logger.info("Launching %s...", config.bot_name)
        backup_service.start_periodic_backups()

        async with bot:
            await bot.start(config.discord_token)

    except KeyboardInterrupt:
        logger.info("Shutdown requested.")

    except Exception:
        logger.exception("Tsukina encountered a fatal error.")
        raise
    finally:
        await backup_service.stop(timeout=10.0)

if __name__ == "__main__":
    asyncio.run(main())