import logging
from pathlib import Path

from aiohttp import web

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


class Dashboard:
    def __init__(self, bot, host: str, port: int):
        self.bot = bot
        self.host = host
        self.port = port
        self.runner = None
        self.site = None

    async def home(self, request):
        """Serve the public Tsukina website at the service root."""
        return web.FileResponse(STATIC_DIR / "index.html")

    async def health(self, request):
        ready = self.bot.is_ready()

        return web.json_response({
            "application": "Tsukina",
            "status": "online" if ready else "starting",
            "discord_connected": ready,
            "guild_count": len(self.bot.guilds),
            "latency_ms": (
                round(self.bot.latency * 1000)
                if ready else None
            ),
            "database": (
                "connected"
                if self.bot.db.connection is not None
                else "disconnected"
            )
        })

    async def start(self):
        if self.runner is not None:
            return

        app = web.Application()
        app.router.add_get("/", self.home)
        app.router.add_get("/health", self.health)

        runner = web.AppRunner(app)
        await runner.setup()

        site = web.TCPSite(
            runner,
            self.host,
            self.port
        )

        try:
            await site.start()
        except Exception:
            await runner.cleanup()
            raise

        self.runner = runner
        self.site = site

        logger.info(
            "Dashboard running at http://%s:%s",
            self.host,
            self.port
        )

    async def stop(self):
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None
            self.site = None

        logger.info("Dashboard stopped.")
