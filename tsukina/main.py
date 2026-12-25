
import asyncio
import logging

from tsukina.config import Config
from tsukina.bot import TsukinaBot
from tsukina.logging_config import setup_logging

async def main():
    config = Config.load()

    setup_logging(config.log_level)

    logger = logging.getLogger("tsukina")

    bot = TsukinaBot(config)

    try:
        logger.info("Launching %s...", config.bot_name)

        async with bot:
            await bot.start(config.discord_token)

    except KeyboardInterrupt:
        logger.info("Shutdown requested.")

    except Exception:
        logger.exception("Tsukina encountered a fatal error.")
        raise

if __name__ == "__main__":
    asyncio.run(main())