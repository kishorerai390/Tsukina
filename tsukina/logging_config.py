
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

def setup_logging(level: str = "INFO") -> None:
    root_dir = Path(__file__).resolve().parent.parent
    log_dir = root_dir / "logs"

    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / "tsukina.log"

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | "
        "%(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )

    file_handler.setFormatter(formatter)

    root = logging.getLogger()

    root.setLevel(getattr(logging, level, logging.INFO))

    root.handlers.clear()
    root.addHandler(console)
    root.addHandler(file_handler)

    logging.getLogger("discord").setLevel(logging.INFO)