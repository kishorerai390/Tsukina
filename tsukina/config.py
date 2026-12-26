
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent

load_dotenv(ROOT_DIR / ".env")

def optional_int(name: str) -> int | None:
    value = os.getenv(name, "").strip()

    if not value:
        return None

    try:
        result = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer.") from exc

    if result <= 0:
        raise ValueError(f"{name} must be positive.")

    return result

@dataclass(frozen=True)
class Config:
    discord_token: str
    bot_name: str
    default_prefix: str

    dev_guild_id: int | None

    database_path: Path

    dashboard_host: str
    dashboard_port: int

    log_level: str

    @classmethod
    def load(cls) -> "Config":
        token = os.getenv("BOT_TOKEN", "").strip()

        if not token or token == "YOUR_DISCORD_BOT_TOKEN":
            raise RuntimeError(
                "BOT_TOKEN is missing. Configure your .env file."
            )

        prefix = os.getenv("DEFAULT_PREFIX", "!")

        if not prefix or len(prefix) > 5:
            raise ValueError("DEFAULT_PREFIX must be 1-5 characters.")

        port = int(os.getenv("PORT") or os.getenv("DASHBOARD_PORT", "10000"))

        if not 1 <= port <= 65535:
            raise ValueError("DASHBOARD_PORT is invalid.")

        database_path = Path(
            os.getenv("DATABASE_PATH", "data/tsukina.db")
        )

        if not database_path.is_absolute():
            database_path = ROOT_DIR / database_path

        return cls(
            discord_token=token,
            bot_name=os.getenv("BOT_NAME", "Tsukina"),
            default_prefix=prefix,
            dev_guild_id=optional_int("DEV_GUILD_ID"),
            database_path=database_path,
            dashboard_host=(
                "0.0.0.0"
                if os.getenv("PORT")
                and os.getenv("DASHBOARD_HOST", "0.0.0.0").strip() in ("", "127.0.0.1", "localhost")
                else os.getenv("DASHBOARD_HOST", "0.0.0.0")
            ),
            dashboard_port=port,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )