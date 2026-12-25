
import logging

from aiohttp import web

logger = logging.getLogger(__name__)

class Dashboard:
    def __init__(self, bot, host: str, port: int):
        self.bot = bot
        self.host = host
        self.port = port

        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None

    async def health(self, request: web.Request):
        latency = self.bot.latency

        return web.json_response({
            "application": "Tsukina",
            "status": "online" if self.bot.is_ready() else "starting",
            "discord_connected": self.bot.is_ready(),
            "guild_count": len(self.bot.guilds),
            "latency_ms": (
                round(latency * 1000)
                if self.bot.is_ready()
                else None
            ),
            "database": (
                "connected"
                if self.bot.db.connection is not None
                else "disconnected"
            ),
        })

    async def start(self):
        if self.runner is not None:
            return

        app = web.Application()

        app.router.add_get("/health", self.health)

        self.runner = web.AppRunner(app)

        await self.runner.setup()

        self.site = web.TCPSite(
            self.runner,
            self.host,
            self.port,
        )

        try:
            await self.site.start()
        except Exception:
            await self.runner.cleanup()
            self.runner = None
            self.site = None
            raise

        logger.info(
            "Dashboard backend running at http://%s:%s",
            self.host,
            self.port,
        )

    async def stop(self):
        if self.runner is None:
            return

        await self.runner.cleanup()

        self.runner = None
        self.site = None

        logger.info("Dashboard backend stopped.")