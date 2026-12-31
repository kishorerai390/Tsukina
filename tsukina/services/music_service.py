"""Per-guild music queue, state, and yt-dlp track resolution service."""

from __future__ import annotations

import asyncio
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Any

VALID_LOOP_MODES: tuple[str, ...] = ("off", "track", "queue")


_SAFE_HEADERS = ("User-Agent", "Referer", "Accept", "Accept-Language", "Origin")


@dataclass(frozen=True, slots=True)
class Track:
    title: str
    stream_url: str
    webpage_url: str
    duration: int
    requester_id: int
    source: str = "YouTube"
    http_headers: dict[str, str] = field(default_factory=dict)
    thumbnail: str | None = None
    author: str | None = None


@dataclass(slots=True)
class GuildMusicState:
    guild_id: int
    queue: deque[Track] = field(default_factory=deque)
    history: deque[Track] = field(default_factory=lambda: deque(maxlen=25))
    current: Track | None = None
    loop_mode: str = "off"
    volume: float = 0.5
    stay_247: bool = False
    autoplay: bool = False
    started_at: float | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class MusicService:
    """Guild-isolated music queue and track-resolution service."""

    def __init__(self) -> None:
        self._states: dict[int, GuildMusicState] = {}

    def get_state(self, guild_id: int) -> GuildMusicState:
        state = self._states.get(guild_id)
        if state is None:
            state = GuildMusicState(guild_id=guild_id)
            self._states[guild_id] = state
        return state

    async def enqueue(self, guild_id: int, track: Track) -> int:
        state = self.get_state(guild_id)
        async with state.lock:
            state.queue.append(track)
            return len(state.queue)

    def _same_track(self, a: Track | None, b: Track | None) -> bool:
        if a is None or b is None:
            return False
        if a.webpage_url and b.webpage_url:
            return a.webpage_url == b.webpage_url and a.title == b.title
        return a.title == b.title and a.duration == b.duration

    def record_history(self, guild_id: int, track: Track) -> None:
        state = self.get_state(guild_id)
        if state.history and self._same_track(state.history[-1], track):
            return
        state.history.append(track)

    async def pop_next(self, guild_id: int, *, force_skip: bool = False) -> Track | None:
        state = self.get_state(guild_id)
        async with state.lock:
            if not force_skip and state.loop_mode == "track" and state.current is not None:
                return state.current
            if state.current is not None:
                if not state.history or not self._same_track(state.history[-1], state.current):
                    state.history.append(state.current)
                if state.loop_mode == "queue":
                    state.queue.append(state.current)
            if not state.queue:
                state.current = None
                state.started_at = None
                return None
            nxt = state.queue.popleft()
            state.current = nxt
            return nxt

    async def play_previous(self, guild_id: int) -> Track | None:
        state = self.get_state(guild_id)
        async with state.lock:
            if not state.history:
                return None
            prev = state.history.pop()
            if state.current is not None:
                state.queue.appendleft(state.current)
            state.current = None
            state.queue.appendleft(prev)
            return prev

    async def remove_at(self, guild_id: int, index: int) -> Track:
        state = self.get_state(guild_id)
        async with state.lock:
            if index < 1 or index > len(state.queue):
                raise IndexError(f"Track index must be between 1 and {len(state.queue)}.")
            items = list(state.queue)
            removed = items.pop(index - 1)
            state.queue = deque(items)
            return removed

    async def clear_queue(self, guild_id: int) -> int:
        state = self.get_state(guild_id)
        async with state.lock:
            count = len(state.queue)
            state.queue.clear()
            return count

    async def shuffle_queue(self, guild_id: int) -> int:
        state = self.get_state(guild_id)
        async with state.lock:
            items = list(state.queue)
            random.shuffle(items)
            state.queue = deque(items)
            return len(items)

    async def set_loop(self, guild_id: int, mode: str) -> str:
        cleaned = mode.strip().lower()
        if cleaned not in VALID_LOOP_MODES:
            raise ValueError(f"Loop mode must be one of: {', '.join(VALID_LOOP_MODES)}.")
        state = self.get_state(guild_id)
        async with state.lock:
            state.loop_mode = cleaned
            return cleaned

    async def set_volume(self, guild_id: int, percent: int) -> float:
        if percent < 0 or percent > 200:
            raise ValueError("Volume must be between 0 and 200.")
        state = self.get_state(guild_id)
        async with state.lock:
            state.volume = percent / 100.0
            return state.volume

    async def cleanup(self, guild_id: int) -> None:
        state = self._states.get(guild_id)
        if state is None:
            return
        async with state.lock:
            state.queue.clear()
            state.history.clear()
            state.current = None
            state.loop_mode = "off"
            state.autoplay = False
            state.started_at = None

    async def resolve_track(self, query: str, requester_id: int) -> Track:
        cleaned = query.strip()
        if not cleaned:
            raise ValueError("Please provide a search query or URL.")

        def _extract() -> dict[str, Any]:
            import yt_dlp  # type: ignore[import-not-found]

            import os

            opts: dict[str, Any] = {
                "format": "bestaudio*/best",
                "noplaylist": True,
                "quiet": True,
                "default_search": "ytsearch",
                "extract_flat": False,
            }
            cookies_file = os.getenv("YTDLP_COOKIES_FILE", "").strip()
            if cookies_file and os.path.isfile(cookies_file):
                opts["cookiefile"] = cookies_file
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(cleaned, download=False)
                if isinstance(info, dict) and "entries" in info:
                    entries = [e for e in (info.get("entries") or []) if e]
                    if not entries:
                        raise LookupError("No matching tracks found.")
                    return entries[0]
                if not isinstance(info, dict):
                    raise LookupError("No matching tracks found.")
                return info

        try:
            data = await asyncio.wait_for(asyncio.to_thread(_extract), timeout=15.0)
        except asyncio.TimeoutError as exc:
            raise TimeoutError("Track resolution timed out.") from exc
        except LookupError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Could not resolve track: {exc}") from exc

        stream_url = str(data.get("url") or "")
        if not stream_url:
            raise RuntimeError("No playable audio stream URL was returned.")
        raw_headers = data.get("http_headers") if isinstance(data.get("http_headers"), dict) else {}
        safe_headers = {
            k: str(v)
            for k, v in raw_headers.items()
            if k in _SAFE_HEADERS and v is not None
        }
        raw_thumb = data.get("thumbnail")
        thumb = str(raw_thumb).strip() if isinstance(raw_thumb, str) and raw_thumb.strip().startswith(("https://", "http://")) else None
        raw_author = data.get("artist") or data.get("uploader") or data.get("channel")
        author = str(raw_author).strip() if raw_author else None
        return Track(
            title=str(data.get("title") or "Unknown Track"),
            stream_url=stream_url,
            webpage_url=str(data.get("webpage_url") or stream_url),
            duration=int(data.get("duration") or 0),
            requester_id=requester_id,
            source=str(data.get("extractor_key") or "YouTube"),
            http_headers=safe_headers,
            thumbnail=thumb,
            author=author,
        )
