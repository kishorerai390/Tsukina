"""Music cog: /music hybrid group, prefix shortcuts, and interactive player controls."""

from __future__ import annotations

import asyncio
from collections import deque
import inspect
import logging
import os
import time

import discord
from discord.ext import commands

from tsukina.core.cooldowns import scoped_cooldown
from tsukina.services.lavalink_service import LavalinkNodeManager, load_lavalink_nodes_from_env
from tsukina.services.music_service import MusicService, Track
from tsukina.services.spotify_service import SpotifyError, SpotifyPlaylist, SpotifyService, extract_playlist_id
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    add_safe_field,
    cyber_embed,
    error_embed,
    success_embed,
)

logger = logging.getLogger(__name__)
PLAYER_VIEW_TIMEOUT = 900.0


def _fmt_duration(seconds: int) -> str:
    if seconds <= 0:
        return "Live / Unknown"
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def build_ffmpeg_before_options(http_headers: dict[str, str] | None = None) -> str:
    """Build safe FFmpeg before_options forwarding non-sensitive yt-dlp HTTP headers."""
    parts = ["-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"]
    if not http_headers:
        return parts[0]

    ua = http_headers.get("User-Agent")
    if ua:
        clean_ua = ua.replace('"', "").replace("\r", "").replace("\n", "")
        parts.append(f'-user_agent "{clean_ua}"')

    extra = [
        f"{k}: {str(v).replace(chr(13), '').replace(chr(10), '').replace('\"', '')}"
        for k, v in http_headers.items()
        if k != "User-Agent" and v
    ]
    if extra:
        joined = "\\r\\n".join(extra) + "\\r\\n"
        parts.append(f'-headers "{joined}"')
    return " ".join(parts)


def get_music_banner_gif_url() -> str | None:
    """Return a validated HTTP(S) animated GIF banner URL from env, or None."""
    url = os.getenv("MUSIC_BANNER_GIF_URL", "").strip()
    if url.startswith(("https://", "http://")):
        return url
    return None


def _progress_bar(elapsed_sec: int, total_sec: int, width: int = 12) -> str:
    """Render a minimal playback progress bar."""
    if total_sec <= 0:
        return "▬" * width
    ratio = max(0.0, min(1.0, elapsed_sec / total_sec))
    pos = min(width - 1, int(ratio * width))
    return "▬" * pos + "🔘" + "▬" * (width - pos - 1)


class MusicPlayerView(discord.ui.View):
    """Interactive player controls restricted to members in the bot's voice channel."""

    def __init__(self, cog: Music, guild_id: int, *, timeout: float = PLAYER_VIEW_TIMEOUT) -> None:
        super().__init__(timeout=timeout)
        self.cog = cog
        self.guild_id = guild_id
        self.message: discord.Message | None = None
        self._expired = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return False
        if self._expired:
            await interaction.response.send_message(
                embed=error_embed(
                    "Player Expired",
                    "These controls have expired. Run `/music nowplaying` or `/music play` for fresh controls.",
                    footer="TSUKINA • MUSIC",
                ),
                ephemeral=True,
            )
            return False
        vc = interaction.guild.voice_client
        if vc is None:
            await interaction.response.send_message(
                embed=error_embed(
                    "Player Disconnected",
                    "No active playback session. Use `/music play` to start playing.",
                    footer="TSUKINA • MUSIC",
                ),
                ephemeral=True,
            )
            return False
        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None or user_vc.id != vc.channel.id:
            await interaction.response.send_message(
                embed=error_embed("Voice Required", "Join the bot's voice channel to use player controls.", footer="TSUKINA • MUSIC"),
                ephemeral=True,
            )
            return False
        return True

    def disable_all(self) -> None:
        self._expired = True
        for child in self.children:
            if isinstance(child, (discord.ui.Button, discord.ui.Select)):
                child.disabled = True

    async def on_timeout(self) -> None:
        self.disable_all()
        target = self.message
        if target is not None:
            try:
                await target.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                self.cog._player_messages.pop(self.guild_id, None)

    async def _build_live_embed(self, guild: discord.Guild) -> discord.Embed | None:
        vc = guild.voice_client
        track, queue_items = self.cog._get_active_track_and_queue(guild.id, vc)
        if track is None:
            return None
        state = self.cog.service.get_state(guild.id)
        paused = self.cog._vc_paused(vc) if vc is not None else False
        elapsed = self.cog._vc_elapsed_sec(vc, state)
        vol_pct = self.cog._volume_percent(state.volume)
        next_track = queue_items[0] if queue_items else None
        return self.cog._nowplaying_embed(
            track,
            len(queue_items),
            state.loop_mode,
            elapsed_sec=elapsed,
            volume=vol_pct,
            autoplay=state.autoplay,
            paused=paused,
            next_track=next_track,
        )

    async def _refresh_player_embed(self, guild: discord.Guild) -> None:
        lock = self.cog._get_edit_lock(guild.id)
        async with lock:
            target = self.message or self.cog._player_messages.get(guild.id)
            if target is None:
                return
            embed = await self._build_live_embed(guild)
            if embed is None:
                return
            try:
                await target.edit(embed=embed, view=self)
            except (discord.NotFound, discord.HTTPException):
                self.cog._player_messages.pop(guild.id, None)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, emoji="⏮️", row=0)
    async def previous_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        guild = interaction.guild
        vc = guild.voice_client
        if vc is None:
            await interaction.response.send_message("Not connected to voice.", ephemeral=True)
            return

        lock = self.cog._get_transition_lock(guild.id)
        async with lock:
            # Lavalink backend with unified playable history
            if hasattr(vc, "play") and hasattr(vc, "queue") and not isinstance(vc, discord.VoiceClient):
                ll_hist = self.cog._get_lavalink_history(guild.id)
                if not ll_hist:
                    await interaction.response.send_message("No previous track in history.", ephemeral=True)
                    return
                prev_playable = ll_hist.pop()
                current_playable = getattr(vc, "current", None)
                if current_playable is not None and hasattr(vc.queue, "put_at_front"):
                    vc.queue.put_at_front(current_playable)
                elif current_playable is not None and hasattr(vc.queue, "insert"):
                    vc.queue.insert(0, current_playable)
                prev_track = self.cog._playable_to_track(
                    prev_playable,
                    requester_id=self.cog.service.get_state(guild.id).current.requester_id
                    if self.cog.service.get_state(guild.id).current
                    else 0,
                )
                await self.cog.service.play_previous(guild.id)
                state = self.cog.service.get_state(guild.id)
                state.current = prev_track
                state.started_at = time.monotonic()
                self.cog._skip_requested.add(guild.id)
                await vc.play(prev_playable, replace=True)
                await interaction.response.send_message(f"Playing previous: **{prev_track.title}**", ephemeral=True)
                await self._refresh_player_embed(guild)
                return

            # yt-dlp backend
            prev_track = await self.cog.service.play_previous(guild.id)
            if prev_track is None:
                await interaction.response.send_message("No previous track in history.", ephemeral=True)
                return
            if self.cog._vc_playing(vc) or self.cog._vc_paused(vc):
                self.cog._skip_requested.add(guild.id)
                await self.cog._vc_stop(vc)
            await interaction.response.send_message(f"Playing previous: **{prev_track.title}**", ephemeral=True)

    @discord.ui.button(label="Pause/Resume", style=discord.ButtonStyle.primary, emoji="⏯️", row=0)
    async def pause_resume_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        vc = interaction.guild.voice_client
        if vc is None:
            await interaction.response.send_message("Not connected to voice.", ephemeral=True)
            return
        if self.cog._vc_paused(vc):
            await self.cog._vc_resume(vc)
            await interaction.response.send_message("Playback resumed.", ephemeral=True)
            await self._refresh_player_embed(interaction.guild)
        elif self.cog._vc_playing(vc):
            await self.cog._vc_pause(vc)
            await interaction.response.send_message("Playback paused.", ephemeral=True)
            await self._refresh_player_embed(interaction.guild)
        else:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="⏭️", row=0)
    async def skip_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        vc = interaction.guild.voice_client
        if vc and (self.cog._vc_playing(vc) or self.cog._vc_paused(vc)):
            self.cog._skip_requested.add(interaction.guild.id)
            await self.cog._vc_skip(vc, force=True)
            await interaction.response.send_message("Skipped current track.", ephemeral=True)
            await self._refresh_player_embed(interaction.guild)
        else:
            await interaction.response.send_message("Nothing to skip.", ephemeral=True)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️", row=0)
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild:
            guild_id = interaction.guild.id
            await self.cog.service.cleanup(guild_id)
            self.cog._lavalink_history.pop(guild_id, None)
            self.cog._skip_requested.discard(guild_id)
            vc = interaction.guild.voice_client
            if vc:
                if hasattr(vc, "queue") and hasattr(vc.queue, "clear"):
                    try:
                        vc.queue.clear()
                    except Exception:
                        pass
                await self.cog._vc_stop(vc)
        self.disable_all()
        stopped_embed = cyber_embed(
            "Playback Stopped",
            "Stopped playback and cleared the queue.",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • MUSIC",
        )
        await interaction.response.edit_message(embed=stopped_embed, view=self)

    @discord.ui.button(label="Queue", style=discord.ButtonStyle.secondary, emoji="📜", row=1)
    async def queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        vc = interaction.guild.voice_client
        current, queue_items = self.cog._get_active_track_and_queue(interaction.guild.id, vc)
        lines: list[str] = []
        if current is not None:
            lines.append(f"**Now Playing:** {current.title} (`{_fmt_duration(current.duration)}`)")
        if queue_items:
            for i, t in enumerate(queue_items[:8], 1):
                lines.append(f"`{i}.` {t.title} (`{_fmt_duration(t.duration)}`)")
            if len(queue_items) > 8:
                lines.append(f"*...and {len(queue_items) - 8} more.*")
        elif current is not None:
            lines.append("No more tracks queued.")
        if not lines:
            await interaction.response.send_message("The queue is currently empty.", ephemeral=True)
            return
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @discord.ui.button(label="Shuffle", style=discord.ButtonStyle.secondary, emoji="🔀", row=1)
    async def shuffle_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        vc = interaction.guild.voice_client
        if vc is not None and hasattr(vc, "queue") and hasattr(vc.queue, "shuffle") and len(vc.queue) > 0:
            vc.queue.shuffle()
            cnt = len(vc.queue)
        else:
            cnt = await self.cog.service.shuffle_queue(interaction.guild.id)
        await interaction.response.send_message(f"Shuffled `{cnt}` queued tracks.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Loop", style=discord.ButtonStyle.secondary, emoji="🔁", row=1)
    async def loop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        modes = ("off", "track", "queue")
        next_mode = modes[(modes.index(state.loop_mode) + 1) % len(modes)] if state.loop_mode in modes else "off"
        await self.cog.service.set_loop(interaction.guild.id, next_mode)
        self.cog._sync_lavalink_loop(interaction.guild.voice_client, next_mode)
        await interaction.response.send_message(f"Loop mode set to `{next_mode}`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Auto", style=discord.ButtonStyle.secondary, emoji="♾️", row=1)
    async def auto_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        new_auto = not state.autoplay
        state.autoplay = new_auto
        self.cog._sync_lavalink_autoplay(interaction.guild.voice_client, new_auto)
        await interaction.response.send_message(f"Autoplay `{'On' if new_auto else 'Off'}`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Repeat", style=discord.ButtonStyle.secondary, emoji="🔂", row=1)
    async def repeat_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        next_mode = "off" if state.loop_mode == "track" else "track"
        await self.cog.service.set_loop(interaction.guild.id, next_mode)
        self.cog._sync_lavalink_loop(interaction.guild.voice_client, next_mode)
        await interaction.response.send_message(f"Repeat track `{'On' if next_mode == 'track' else 'Off'}`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Rewind", style=discord.ButtonStyle.secondary, emoji="⏪", row=2)
    async def rewind_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        vc = interaction.guild.voice_client
        if vc is None or not hasattr(vc, "seek"):
            await interaction.response.send_message("Seek is only supported on Lavalink.", ephemeral=True)
            return
        pos = max(0, int(getattr(vc, "position", 0) or 0) - 10_000)
        await vc.seek(pos)
        await interaction.response.send_message("Rewound `10s`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Forward", style=discord.ButtonStyle.secondary, emoji="⏩", row=2)
    async def forward_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        vc = interaction.guild.voice_client
        if vc is None or not hasattr(vc, "seek"):
            await interaction.response.send_message("Seek is only supported on Lavalink.", ephemeral=True)
            return
        pos = int(getattr(vc, "position", 0) or 0) + 10_000
        await vc.seek(pos)
        await interaction.response.send_message("Forwarded `10s`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Vol -", style=discord.ButtonStyle.secondary, emoji="🔉", row=2)
    async def vol_down_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        cur_pct = self.cog._volume_percent(state.volume)
        new_vol = max(10, cur_pct - 10)
        await self.cog.service.set_volume(interaction.guild.id, new_vol)
        vc = interaction.guild.voice_client
        if vc and hasattr(vc, "set_volume"):
            await vc.set_volume(int(new_vol))
        elif vc and getattr(vc, "source", None) and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = new_vol / 100.0
        await interaction.response.send_message(f"Volume set to `{new_vol}%`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.button(label="Vol +", style=discord.ButtonStyle.secondary, emoji="🔊", row=2)
    async def vol_up_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        cur_pct = self.cog._volume_percent(state.volume)
        new_vol = min(150, cur_pct + 10)
        await self.cog.service.set_volume(interaction.guild.id, new_vol)
        vc = interaction.guild.voice_client
        if vc and hasattr(vc, "set_volume"):
            await vc.set_volume(int(new_vol))
        elif vc and getattr(vc, "source", None) and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = new_vol / 100.0
        await interaction.response.send_message(f"Volume set to `{new_vol}%`.", ephemeral=True)
        await self._refresh_player_embed(interaction.guild)

    @discord.ui.select(
        placeholder="Audio Filters",
        row=3,
        options=[
            discord.SelectOption(label="Off", value="off", description="Clear all audio filters"),
            discord.SelectOption(label="Bass Boost", value="bassboost", description="Enhance low-end bass"),
            discord.SelectOption(label="Nightcore", value="nightcore", description="Faster tempo and higher pitch"),
            discord.SelectOption(label="Vaporwave", value="vaporwave", description="Slower tempo and lower pitch"),
        ],
    )
    async def filter_select(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc is None or not hasattr(vc, "set_filters"):
            await interaction.response.send_message("Audio filters require an active Lavalink player.", ephemeral=True)
            return
        import wavelink  # type: ignore[import-not-found]

        choice = select.values[0]
        filters = wavelink.Filters()
        if choice == "nightcore":
            filters.timescale.set(speed=1.2, pitch=1.2, rate=1.0)
        elif choice == "vaporwave":
            filters.timescale.set(speed=0.85, pitch=0.85, rate=1.0)
        elif choice == "bassboost":
            filters.equalizer.set(bands=[{"band": 0, "gain": 0.25}, {"band": 1, "gain": 0.2}])
        await vc.set_filters(filters)
        await interaction.response.send_message(f"Applied filter: `{choice}`.", ephemeral=True)


class Music(commands.Cog):
    """Per-guild music playback, queue management, and player controls."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = MusicService()
        self.node_manager = LavalinkNodeManager()
        self.spotify = SpotifyService()
        self._player_messages: dict[int, discord.Message] = {}
        self._migrating_guilds: set[int] = set()
        self._lavalink_history: dict[int, deque[object]] = {}
        self._skip_requested: set[int] = set()
        self._edit_locks: dict[int, asyncio.Lock] = {}
        self._transition_locks: dict[int, asyncio.Lock] = {}

    def _get_edit_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._edit_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._edit_locks[guild_id] = lock
        return lock

    def _get_transition_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._transition_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._transition_locks[guild_id] = lock
        return lock

    def _get_lavalink_history(self, guild_id: int) -> deque[object]:
        hist = self._lavalink_history.get(guild_id)
        if hist is None:
            hist = deque(maxlen=25)
            self._lavalink_history[guild_id] = hist
        return hist

    def _record_lavalink_history(self, guild_id: int, playable: object) -> None:
        hist = self._get_lavalink_history(guild_id)
        uri = str(getattr(playable, "uri", "") or "")
        title = str(getattr(playable, "title", "") or "")
        if hist:
            last = hist[-1]
            last_uri = str(getattr(last, "uri", "") or "")
            last_title = str(getattr(last, "title", "") or "")
            if (uri and uri == last_uri and title == last_title) or (not uri and title == last_title):
                return
        hist.append(playable)

    @staticmethod
    def _vc_playing(vc: object) -> bool:
        fn = getattr(vc, "is_playing", None)
        return bool(fn()) if callable(fn) else bool(getattr(vc, "playing", False))

    @staticmethod
    def _vc_paused(vc: object) -> bool:
        fn = getattr(vc, "is_paused", None)
        return bool(fn()) if callable(fn) else bool(getattr(vc, "paused", False))

    @staticmethod
    async def _vc_pause(vc: object) -> None:
        fn = getattr(vc, "pause", None)
        if not callable(fn):
            return
        try:
            sig = inspect.signature(fn)
            has_param = any(
                p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            has_param = False
        result = fn(True) if has_param else fn()
        if inspect.isawaitable(result):
            await result

    @staticmethod
    async def _vc_resume(vc: object) -> None:
        resume_fn = getattr(vc, "resume", None)
        if callable(resume_fn):
            result = resume_fn()
            if inspect.isawaitable(result):
                await result
            return
        pause_fn = getattr(vc, "pause", None)
        if callable(pause_fn):
            result = pause_fn(False)
            if inspect.isawaitable(result):
                await result

    @staticmethod
    async def _vc_stop(vc: object) -> None:
        fn = getattr(vc, "stop", None)
        if callable(fn):
            result = fn()
            if inspect.isawaitable(result):
                await result

    @staticmethod
    async def _vc_skip(vc: object, *, force: bool = True) -> None:
        skip_fn = getattr(vc, "skip", None)
        if callable(skip_fn):
            try:
                sig = inspect.signature(skip_fn)
                supports_force = "force" in sig.parameters or any(
                    p.kind == p.VAR_KEYWORD for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                supports_force = False
            result = skip_fn(force=force) if supports_force else skip_fn()
            if inspect.isawaitable(result):
                await result
            return
        await Music._vc_stop(vc)

    @staticmethod
    def _volume_percent(vol: float | int) -> int:
        val = float(vol)
        return int(round(val * 100)) if val <= 2.0 else int(round(val))

    @staticmethod
    def _vc_elapsed_sec(vc: object | None, state: object) -> int:
        if vc is not None and hasattr(vc, "position"):
            pos = getattr(vc, "position", None)
            if isinstance(pos, (int, float)) and pos >= 0:
                return int(pos // 1000)
        started_at = getattr(state, "started_at", None)
        if isinstance(started_at, (int, float)):
            return max(0, int(time.monotonic() - started_at))
        return 0

    @staticmethod
    def _sync_lavalink_loop(vc: object | None, mode: str) -> None:
        if vc is None or not hasattr(vc, "queue") or not hasattr(vc.queue, "mode"):
            return
        try:
            import wavelink  # type: ignore[import-not-found]
            if mode == "track":
                vc.queue.mode = wavelink.QueueMode.loop
            elif mode == "queue":
                vc.queue.mode = wavelink.QueueMode.loop_all
            else:
                vc.queue.mode = wavelink.QueueMode.normal
        except Exception:
            pass

    @staticmethod
    def _sync_lavalink_autoplay(vc: object | None, enabled: bool) -> None:
        if vc is None or not hasattr(vc, "autoplay"):
            return
        try:
            import wavelink  # type: ignore[import-not-found]
            vc.autoplay = (
                wavelink.AutoPlayMode.enabled
                if enabled
                else wavelink.AutoPlayMode.disabled
            )
        except Exception:
            pass

    @staticmethod
    def _playable_to_track(playable: object, requester_id: int = 0) -> Track:
        uri = str(getattr(playable, "uri", "") or "")
        raw_thumb = getattr(playable, "artwork", None) or getattr(playable, "thumbnail", None)
        thumb = str(raw_thumb).strip() if isinstance(raw_thumb, str) and raw_thumb.strip().startswith(("https://", "http://")) else None
        raw_author = getattr(playable, "author", None)
        author = str(raw_author).strip() if raw_author else None
        return Track(
            title=str(getattr(playable, "title", "Unknown Track") or "Unknown Track"),
            webpage_url=uri,
            stream_url=uri,
            duration=int((getattr(playable, "length", 0) or 0) // 1000),
            requester_id=requester_id,
            source=str(getattr(playable, "source", None) or "Lavalink"),
            thumbnail=thumb,
            author=author,
        )

    def _get_active_track_and_queue(self, guild_id: int, vc: object | None) -> tuple[Track | None, list[Track]]:
        state = self.service.get_state(guild_id)
        if vc is not None and getattr(vc, "current", None) is not None and hasattr(vc, "queue"):
            req_id = state.current.requester_id if state.current is not None else 0
            current = self._playable_to_track(vc.current, requester_id=req_id)
            q_items = [self._playable_to_track(t, requester_id=0) for t in list(vc.queue)]
            return current, q_items
        return state.current, list(state.queue)

    def active_backend(self) -> str:
        return "lavalink" if self.node_manager.get_best_node() is not None else "yt-dlp"

    async def _connect_nodes_background(self) -> None:
        try:
            await self.node_manager.connect_all(self.bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background Lavalink connection failed: %s", exc)

    async def cog_load(self) -> None:
        existing = getattr(self, "_lavalink_connect_task", None)
        if existing is not None and not existing.done():
            return
        nodes = load_lavalink_nodes_from_env()
        if nodes:
            if not getattr(self.node_manager, "_nodes", None):
                self.node_manager.register_nodes(nodes)
            self._lavalink_connect_task = asyncio.create_task(self._connect_nodes_background())

    async def cog_unload(self) -> None:
        task = getattr(self, "_lavalink_connect_task", None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        try:
            import wavelink  # type: ignore[import-not-found]

            if wavelink.Pool.nodes:
                await wavelink.Pool.close()
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: object) -> None:
        node = getattr(payload, "node", None)
        ident = getattr(node, "identifier", None)
        if isinstance(ident, str):
            self.node_manager.mark_connected(ident)

    @commands.Cog.listener()
    async def on_wavelink_node_closed(self, node: object, disconnected: list[object]) -> None:
        ident = getattr(node, "identifier", None)
        if isinstance(ident, str):
            self.node_manager.mark_disconnected(ident, "Node closed")
        backup = self.node_manager.get_best_node()
        if backup is None:
            logger.warning("Lavalink node %s closed with no healthy backup node.", ident)
            for gid in list(self._player_messages.keys()):
                self._player_messages.pop(gid, None)
            return

        logger.info("Lavalink node %s closed; migrating affected guilds to %s.", ident, backup.config.identifier)
        affected: list[tuple[discord.Guild, object]] = []
        for guild in self.bot.guilds:
            vc = guild.voice_client
            vc_node = getattr(vc, "node", None)
            if vc is not None and getattr(vc_node, "identifier", None) == ident:
                affected.append((guild, vc))

        if affected:
            await asyncio.gather(
                *(self._migrate_guild_player(g, vc, backup.config.identifier) for g, vc in affected),
                return_exceptions=True,
            )

    async def _migrate_guild_player(
        self,
        guild: discord.Guild,
        player: object,
        backup_node_id: str,
    ) -> bool:
        if guild.id in self._migrating_guilds:
            return False
        self._migrating_guilds.add(guild.id)
        try:
            import wavelink  # type: ignore[import-not-found]

            backup_node = wavelink.Pool.nodes.get(backup_node_id)
            voice_channel = getattr(player, "channel", None)
            if backup_node is None or voice_channel is None:
                return False

            current_track = getattr(player, "current", None)
            position = int(getattr(player, "position", 0) or 0)
            paused = bool(getattr(player, "paused", False))
            volume = int(getattr(player, "volume", 100) or 100)

            try:
                await asyncio.wait_for(player.disconnect(force=True), timeout=5.0)
            except Exception:
                pass

            new_player = await asyncio.wait_for(
                voice_channel.connect(
                    cls=lambda client, channel: wavelink.Player(client, channel, nodes=[backup_node])
                ),
                timeout=15.0,
            )
            await new_player.set_volume(volume)
            state = self.service.get_state(guild.id)
            self._sync_lavalink_loop(new_player, state.loop_mode)
            self._sync_lavalink_autoplay(new_player, state.autoplay)
            if current_track is not None:
                await new_player.play(current_track, start=position)
                if paused:
                    await new_player.pause(True)
            return True
        except Exception as exc:
            logger.warning("Failed to migrate guild %s to %s: %s", guild.id, backup_node_id, exc)
            return False
        finally:
            self._migrating_guilds.discard(guild.id)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.bot.user is None or member.id != self.bot.user.id:
            return
        if member.guild.id in self._migrating_guilds:
            return
        if before.channel is not None and after.channel is None:
            guild_id = member.guild.id
            self._player_messages.pop(guild_id, None)
            self._lavalink_history.pop(guild_id, None)
            self._skip_requested.discard(guild_id)
            await self.service.cleanup(guild_id)

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: object) -> None:
        player = getattr(payload, "player", None)
        guild = getattr(player, "guild", None)
        track = getattr(payload, "track", None)
        if player is None or guild is None or track is None:
            return

        guild_id = guild.id
        state = self.service.get_state(guild_id)
        req_id = state.current.requester_id if state.current is not None else 0
        t_info = self._playable_to_track(track, requester_id=req_id)
        state.current = t_info
        state.started_at = time.monotonic()

        # Sync autoplay attribute on player with Tsukina state
        self._sync_lavalink_autoplay(player, state.autoplay)

        edit_lock = self._get_edit_lock(guild_id)
        async with edit_lock:
            target = self._player_messages.get(guild_id)
            if target is None:
                return
            q_items = [
                self._playable_to_track(t, requester_id=0)
                for t in list(getattr(player, "queue", []))
            ]
            embed = self._nowplaying_embed(
                t_info,
                len(q_items),
                state.loop_mode,
                elapsed_sec=0,
                volume=self._volume_percent(state.volume),
                autoplay=state.autoplay,
                paused=self._vc_paused(player),
                next_track=q_items[0] if q_items else None,
            )
            fresh_view = MusicPlayerView(self, guild_id)
            fresh_view.message = target
            try:
                await target.edit(embed=embed, view=fresh_view)
            except (discord.NotFound, discord.HTTPException):
                self._player_messages.pop(guild_id, None)

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: object) -> None:
        player = getattr(payload, "player", None)
        guild = getattr(player, "guild", None)
        if player is None or guild is None:
            return

        guild_id = guild.id
        reason = str(getattr(payload, "reason", "") or "").lower()
        track = getattr(payload, "track", None)
        state = self.service.get_state(guild_id)

        # Record completed track in unified history (skipping duplicates)
        if track is not None and reason not in ("replaced", "cleanup"):
            req_id = state.current.requester_id if state.current is not None else 0
            self._record_lavalink_history(guild_id, track)
            self.service.record_history(guild_id, self._playable_to_track(track, requester_id=req_id))

        # Manual Previous/Stop replacements already handle what plays next
        if reason in ("replaced", "stopped", "cleanup"):
            self._skip_requested.discard(guild_id)
            return

        was_skipped = guild_id in self._skip_requested
        self._skip_requested.discard(guild_id)

        # Respect Repeat Track ONLY when not explicitly skipped
        if not was_skipped and state.loop_mode == "track" and track is not None:
            await player.play(track)
            return

        if state.loop_mode == "queue" and track is not None:
            await player.queue.put_wait(track)

        # When Wavelink native autoplay is enabled and queue is empty, let Wavelink handle it
        if not player.queue.is_empty:
            nxt = player.queue.get()
            await player.play(nxt)
        elif not state.autoplay:
            state.current = None
            state.started_at = None

    @commands.Cog.listener()
    async def on_wavelink_track_exception(self, payload: object) -> None:
        player = getattr(payload, "player", None)
        exc = getattr(payload, "exception", None)
        guild_id = getattr(getattr(player, "guild", None), "id", "unknown")
        logger.warning("Wavelink track exception in guild %s: %s", guild_id, exc)
        if player is not None and not player.queue.is_empty:
            nxt = player.queue.get()
            await player.play(nxt)

    async def _lavalink_play(self, ctx: commands.Context, query: str) -> None:
        import wavelink  # type: ignore[import-not-found]

        assert ctx.guild is not None
        if not isinstance(ctx.author, discord.Member) or ctx.author.voice is None or ctx.author.voice.channel is None:
            await ctx.send(embed=error_embed("Voice Required", "Join a voice channel first.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        target_vc = ctx.author.voice.channel
        player = ctx.guild.voice_client
        if player is None:
            player = await target_vc.connect(cls=wavelink.Player)
        elif not isinstance(player, wavelink.Player):
            await ctx.send(embed=error_embed("Backend Busy", "Another audio backend is active in this server.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return

        state = self.service.get_state(ctx.guild.id)
        self._sync_lavalink_loop(player, state.loop_mode)
        self._sync_lavalink_autoplay(player, state.autoplay)

        tracks = await wavelink.Playable.search(query)
        if not tracks:
            await ctx.send(embed=error_embed("No Results", "No matching tracks found.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        track = tracks[0]
        if player.playing:
            await player.queue.put_wait(track)
            await ctx.send(embed=success_embed("Added to Queue", f"**{track.title}** (Lavalink).", footer="TSUKINA • MUSIC"))
        else:
            t_info = self._playable_to_track(track, requester_id=ctx.author.id)
            state.current = t_info
            state.started_at = time.monotonic()
            await player.play(track)
            q_items = [self._playable_to_track(t, requester_id=0) for t in list(player.queue)]
            embed = self._nowplaying_embed(
                t_info,
                len(q_items),
                state.loop_mode,
                elapsed_sec=0,
                volume=self._volume_percent(state.volume),
                autoplay=state.autoplay,
                paused=False,
                next_track=q_items[0] if q_items else None,
            )
            view = MusicPlayerView(self, ctx.guild.id)
            await self._upsert_player_message(ctx.guild.id, ctx.channel, embed, view)
            await ctx.send(embed=success_embed("Playback Started", f"Loaded **{t_info.title}** (Lavalink).", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _ensure_voice(self, ctx: commands.Context) -> discord.VoiceClient | None:
        assert ctx.guild is not None
        if not isinstance(ctx.author, discord.Member) or ctx.author.voice is None or ctx.author.voice.channel is None:
            await ctx.send(embed=error_embed("Voice Required", "Join a voice channel first.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return None

        target_vc = ctx.author.voice.channel
        vc = ctx.guild.voice_client
        if vc is not None:
            if vc.channel.id != target_vc.id:
                await ctx.send(embed=error_embed("Wrong Voice Channel", f"I am already connected to {vc.channel.mention}.", footer="TSUKINA • MUSIC"), ephemeral=True)
                return None
            if isinstance(vc, discord.VoiceClient):
                return vc
            try:
                await vc.disconnect(force=True)
            except Exception as exc:
                logger.warning("Failed to disconnect incompatible voice client in guild %s: %s", ctx.guild.id, exc)
                await ctx.send(embed=error_embed("Connection Failed", "Could not switch voice backend cleanly.", footer="TSUKINA • MUSIC"), ephemeral=True)
                return None

        perms = target_vc.permissions_for(ctx.guild.me)
        if not perms.connect or not perms.speak:
            await ctx.send(embed=error_embed("Missing Permissions", "I need `Connect` and `Speak` permissions in that voice channel.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return None

        try:
            return await target_vc.connect()
        except Exception as exc:
            await ctx.send(embed=error_embed("Connection Failed", f"Could not connect to voice: {exc}", footer="TSUKINA • MUSIC"), ephemeral=True)
            return None

    async def _play_next(self, guild: discord.Guild, channel: discord.abc.Messageable | None = None) -> None:
        vc = guild.voice_client
        if vc is None:
            return
        was_skipped = guild.id in self._skip_requested
        self._skip_requested.discard(guild.id)
        track = await self.service.pop_next(guild.id, force_skip=was_skipped)
        if track is None:
            return
        state = self.service.get_state(guild.id)
        try:
            source = discord.PCMVolumeTransformer(
                discord.FFmpegPCMAudio(
                    track.stream_url,
                    before_options=build_ffmpeg_before_options(track.http_headers),
                    options="-vn",
                ),
                volume=state.volume,
            )
            def _after(err: Exception | None) -> None:
                if err:
                    logger.warning("Playback error in guild %s: %s", guild.id, err)
                self.bot.loop.create_task(self._play_next(guild, channel))

            vc.play(source, after=_after)
            state.started_at = time.monotonic()
            if channel is not None:
                next_t = state.queue[0] if state.queue else None
                embed = self._nowplaying_embed(
                    track,
                    len(state.queue),
                    state.loop_mode,
                    elapsed_sec=0,
                    volume=self._volume_percent(state.volume),
                    autoplay=state.autoplay,
                    paused=False,
                    next_track=next_t,
                )
                view = MusicPlayerView(self, guild.id)
                await self._upsert_player_message(guild.id, channel, embed, view)
        except Exception as exc:
            logger.warning("Failed to start playback in guild %s: %s", guild.id, exc)
            await self._play_next(guild, channel)

    async def _upsert_player_message(
        self,
        guild_id: int,
        channel: discord.abc.Messageable,
        embed: discord.Embed,
        view: MusicPlayerView,
    ) -> None:
        lock = self._get_edit_lock(guild_id)
        async with lock:
            existing = self._player_messages.get(guild_id)
            if existing is not None:
                try:
                    await existing.edit(embed=embed, view=view)
                    view.message = existing
                    return
                except (discord.NotFound, discord.HTTPException):
                    self._player_messages.pop(guild_id, None)
            msg = await channel.send(embed=embed, view=view)
            self._player_messages[guild_id] = msg
            view.message = msg

    @staticmethod
    def _nowplaying_embed(
        track: Track,
        queue_len: int,
        loop_mode: str,
        elapsed_sec: int = 0,
        volume: int | float = 100,
        autoplay: bool = False,
        paused: bool = False,
        next_track: Track | None = None,
    ) -> discord.Embed:
        title_text = track.title if len(track.title) <= 64 else f"{track.title[:61]}..."
        vol_pct = Music._volume_percent(volume)
        safe_elapsed = max(0, elapsed_sec)
        if track.duration > 0:
            safe_elapsed = min(safe_elapsed, track.duration)
        bar = _progress_bar(safe_elapsed, track.duration)
        time_str = f"`{_fmt_duration(safe_elapsed)} / {_fmt_duration(track.duration)}`"
        waveform = "`▁ ▂ ▃ ▄ ▅ ▆ ▇ █ ▆ ▄ ▂ ▁`"
        auto_str = "On" if autoplay else "Off"
        state_prefix = "⏸️ Paused ·" if paused else "🎵"
        status_line = f"{state_prefix} {queue_len} upcoming · Loop {loop_mode.title()} · Autoplay {auto_str} · Volume {vol_pct}%"
        embed = cyber_embed(
            title_text,
            f"{waveform}\n{bar} {time_str}\n\n{status_line}",
            color=0xF59E0B if paused else 0x10B981,
            footer="TSUKINA • MUSIC",
        )
        if track.webpage_url and track.webpage_url.startswith(("https://", "http://")):
            embed.url = track.webpage_url
        header_label = "PAUSED" if paused else "NOW PLAYING"
        embed.set_author(name=f"{header_label} • {track.source.upper()}")
        banner_url = get_music_banner_gif_url()
        if banner_url:
            embed.set_image(url=banner_url)
        thumb = getattr(track, "thumbnail", None)
        if isinstance(thumb, str) and thumb.startswith(("https://", "http://")):
            embed.set_thumbnail(url=thumb)
        author = getattr(track, "author", None)
        if isinstance(author, str) and author.strip():
            add_safe_field(embed, "Artist", author.strip(), inline=True)
        requester_text = f"<@{track.requester_id}>" if track.requester_id else "Unknown"
        add_safe_field(embed, "Requester", requester_text, inline=True)
        add_safe_field(embed, "Duration", f"`{_fmt_duration(track.duration)}`", inline=True)
        add_safe_field(embed, "Source", track.source, inline=True)
        if next_track is not None:
            next_title = next_track.title if len(next_track.title) <= 50 else f"{next_track.title[:47]}..."
            add_safe_field(embed, "Up Next", f"{next_title} (`{_fmt_duration(next_track.duration)}`)", inline=False)
        return embed

    async def _cmd_play(self, ctx: commands.Context, query: str) -> None:
        assert ctx.guild is not None
        if self.active_backend() == "lavalink":
            logger.info("Using lavalink backend for guild %s", ctx.guild.id)
            try:
                await self._lavalink_play(ctx, query)
                return
            except Exception as exc:
                logger.warning("Lavalink playback failed for guild %s (%s); falling back to yt-dlp.", ctx.guild.id, exc)
                await ctx.send(
                    embed=error_embed(
                        "Lavalink Unavailable",
                        f"Falling back to `yt-dlp` ({exc}).",
                        footer="TSUKINA • MUSIC",
                    ),
                    ephemeral=True,
                )
        logger.info("Using yt-dlp backend for guild %s", ctx.guild.id)
        vc = await self._ensure_voice(ctx)
        if vc is None:
            return
        try:
            track = await self.service.resolve_track(query, ctx.author.id)
        except (ValueError, LookupError, TimeoutError, RuntimeError) as exc:
            await ctx.send(embed=error_embed("Track Error", str(exc), footer="TSUKINA • MUSIC"), ephemeral=True)
            return

        pos = await self.service.enqueue(ctx.guild.id, track)
        if not self._vc_playing(vc) and not self._vc_paused(vc):
            await self._play_next(ctx.guild, ctx.channel)
            await ctx.send(embed=success_embed("Playback Started", f"Loaded **{track.title}**.", footer="TSUKINA • MUSIC"), ephemeral=True)
        else:
            await ctx.send(embed=success_embed("Added to Queue", f"**{track.title}** (Position `#{pos}`).", footer="TSUKINA • MUSIC"))

    async def _cmd_pause(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        if vc and self._vc_playing(vc):
            await self._vc_pause(vc)
            await ctx.send(embed=success_embed("Paused", "Playback paused.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Not Playing", "Nothing is currently playing.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_resume(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        if vc and self._vc_paused(vc):
            await self._vc_resume(vc)
            await ctx.send(embed=success_embed("Resumed", "Playback resumed.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Not Paused", "Playback is not paused.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_skip(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        if vc and (self._vc_playing(vc) or self._vc_paused(vc)):
            self._skip_requested.add(ctx.guild.id)
            await self._vc_skip(vc, force=True)
            await ctx.send(embed=success_embed("Skipped", "Skipped current track.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Nothing Playing", "There is no active track to skip.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_stop(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.cleanup(ctx.guild.id)
        self._lavalink_history.pop(ctx.guild.id, None)
        self._skip_requested.discard(ctx.guild.id)
        vc = ctx.guild.voice_client
        if vc:
            if hasattr(vc, "queue") and hasattr(vc.queue, "clear"):
                try:
                    vc.queue.clear()
                except Exception:
                    pass
            await self._vc_stop(vc)
        await ctx.send(embed=success_embed("Stopped", "Stopped playback and cleared the queue.", footer="TSUKINA • MUSIC"))

    async def _cmd_disconnect(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.cleanup(ctx.guild.id)
        vc = ctx.guild.voice_client
        if vc:
            await vc.disconnect(force=False)
            await ctx.send(embed=success_embed("Disconnected", "Left the voice channel.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Not Connected", "I am not in a voice channel.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_nowplaying(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        current, queue_items = self._get_active_track_and_queue(ctx.guild.id, vc)
        if current is None:
            await ctx.send(embed=error_embed("Nothing Playing", "No track is currently playing.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        state = self.service.get_state(ctx.guild.id)
        paused = self._vc_paused(vc) if vc is not None else False
        elapsed = self._vc_elapsed_sec(vc, state)
        embed = self._nowplaying_embed(
            current,
            len(queue_items),
            state.loop_mode,
            elapsed_sec=elapsed,
            volume=self._volume_percent(state.volume),
            autoplay=state.autoplay,
            paused=paused,
            next_track=queue_items[0] if queue_items else None,
        )
        view = MusicPlayerView(self, ctx.guild.id)
        msg = await ctx.send(embed=embed, view=view)
        view.message = msg
        self._player_messages[ctx.guild.id] = msg

    async def _cmd_queue(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        current, queue_items = self._get_active_track_and_queue(ctx.guild.id, vc)
        if not queue_items and current is None:
            await ctx.send(embed=cyber_embed("Music Queue", "The queue is currently empty.", color=CYBER_VOID_ACCENT, footer="TSUKINA • MUSIC"))
            return
        lines: list[str] = []
        if current:
            lines.append(f"**Now Playing:** {current.title} (`{_fmt_duration(current.duration)}`)")
        for idx, t in enumerate(queue_items[:10], start=1):
            lines.append(f"`#{idx}` {t.title} (`{_fmt_duration(t.duration)}`)")
        if len(queue_items) > 10:
            lines.append(f"*...and {len(queue_items) - 10} more.*")
        await ctx.send(embed=cyber_embed(f"Queue — {ctx.guild.name}", "\n".join(lines), color=CYBER_VOID_ACCENT, footer="TSUKINA • MUSIC"))

    async def _cmd_volume(self, ctx: commands.Context, percent: int) -> None:
        assert ctx.guild is not None
        try:
            vol = await self.service.set_volume(ctx.guild.id, percent)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Volume", str(exc), footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        vc = ctx.guild.voice_client
        if vc is not None:
            src = getattr(vc, "source", None)
            if isinstance(src, discord.PCMVolumeTransformer):
                src.volume = vol
            elif hasattr(vc, "set_volume"):
                await vc.set_volume(percent)
        await ctx.send(embed=success_embed("Volume Updated", f"Volume set to **{percent}%**.", footer="TSUKINA • MUSIC"))

    @commands.hybrid_group(name="music", description="Play music and manage the server queue.")
    @commands.guild_only()
    async def music(self, ctx: commands.Context) -> None:
        await self._cmd_queue(ctx)

    @music.command(name="play", description="Play a track or search YouTube.")
    @commands.guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def music_play(self, ctx: commands.Context, *, query: str) -> None:
        await self._cmd_play(ctx, query)

    @music.command(name="search", description="Search and play a track.")
    @commands.guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def music_search(self, ctx: commands.Context, *, query: str) -> None:
        await self._cmd_play(ctx, query)

    @music.command(name="pause", description="Pause current playback.")
    @commands.guild_only()
    async def music_pause(self, ctx: commands.Context) -> None:
        await self._cmd_pause(ctx)

    @music.command(name="resume", description="Resume paused playback.")
    @commands.guild_only()
    async def music_resume(self, ctx: commands.Context) -> None:
        await self._cmd_resume(ctx)

    @music.command(name="skip", description="Skip the current track.")
    @commands.guild_only()
    async def music_skip(self, ctx: commands.Context) -> None:
        await self._cmd_skip(ctx)

    @music.command(name="stop", description="Stop playback and clear the queue.")
    @commands.guild_only()
    async def music_stop(self, ctx: commands.Context) -> None:
        await self._cmd_stop(ctx)

    @music.command(name="disconnect", description="Disconnect from the voice channel.")
    @commands.guild_only()
    async def music_disconnect(self, ctx: commands.Context) -> None:
        await self._cmd_disconnect(ctx)

    @music.command(name="nowplaying", description="Show the currently playing track.")
    @commands.guild_only()
    async def music_nowplaying(self, ctx: commands.Context) -> None:
        await self._cmd_nowplaying(ctx)

    @music.command(name="queue", description="Show the current music queue.")
    @commands.guild_only()
    async def music_queue(self, ctx: commands.Context) -> None:
        await self._cmd_queue(ctx)

    @music.command(name="previous", description="Replay the previous track.")
    @commands.guild_only()
    async def music_previous(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        state = self.service.get_state(ctx.guild.id)
        if not state.history:
            await ctx.send(embed=error_embed("No History", "No previous track in history.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        prev = state.history[-1]
        await self._cmd_play(ctx, prev.webpage_url)

    @music.command(name="remove", description="Remove a track from the queue by position.")
    @commands.guild_only()
    async def music_remove(self, ctx: commands.Context, index: int) -> None:
        assert ctx.guild is not None
        try:
            removed = await self.service.remove_at(ctx.guild.id, index)
        except IndexError as exc:
            await ctx.send(embed=error_embed("Invalid Index", str(exc), footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Removed", f"Removed **{removed.title}** from queue.", footer="TSUKINA • MUSIC"))

    @music.command(name="clear", description="Clear all queued tracks.")
    @commands.guild_only()
    async def music_clear(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cnt = await self.service.clear_queue(ctx.guild.id)
        await ctx.send(embed=success_embed("Queue Cleared", f"Removed `{cnt}` tracks.", footer="TSUKINA • MUSIC"))

    @music.command(name="shuffle", description="Shuffle the current queue.")
    @commands.guild_only()
    async def music_shuffle(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cnt = await self.service.shuffle_queue(ctx.guild.id)
        await ctx.send(embed=success_embed("Queue Shuffled", f"Shuffled `{cnt}` tracks.", footer="TSUKINA • MUSIC"))

    @music.command(name="loop", description="Set loop mode (off, track, queue).")
    @commands.guild_only()
    async def music_loop(self, ctx: commands.Context, mode: str) -> None:
        assert ctx.guild is not None
        try:
            new_mode = await self.service.set_loop(ctx.guild.id, mode)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Loop Mode", str(exc), footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Loop Updated", f"Loop mode set to **{new_mode}**.", footer="TSUKINA • MUSIC"))

    @music.command(name="volume", description="Set playback volume (0-200%).")
    @commands.guild_only()
    async def music_volume(self, ctx: commands.Context, percent: int) -> None:
        await self._cmd_volume(ctx, percent)

    @music.command(name="replay", description="Replay the current track.")
    @commands.guild_only()
    async def music_replay(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        state = self.service.get_state(ctx.guild.id)
        if state.current is None:
            await ctx.send(embed=error_embed("Nothing Playing", "No current track to replay.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        await self._cmd_play(ctx, state.current.webpage_url)

    @music.command(name="247", description="Toggle 24/7 voice stay mode.")
    @commands.guild_only()
    async def music_247(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        state = self.service.get_state(ctx.guild.id)
        state.stay_247 = not state.stay_247
        await ctx.send(embed=success_embed("24/7 Mode", f"24/7 mode is now **{'Enabled' if state.stay_247 else 'Disabled'}**.", footer="TSUKINA • MUSIC"))

    # Prefix shortcuts
    @commands.command(name="play")
    @commands.guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def prefix_play(self, ctx: commands.Context, *, query: str) -> None:
        await self._cmd_play(ctx, query)

    @commands.command(name="search")
    @commands.guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def prefix_search(self, ctx: commands.Context, *, query: str) -> None:
        await self._cmd_play(ctx, query)

    @commands.command(name="pause")
    @commands.guild_only()
    async def prefix_pause(self, ctx: commands.Context) -> None:
        await self._cmd_pause(ctx)

    @commands.command(name="resume")
    @commands.guild_only()
    async def prefix_resume(self, ctx: commands.Context) -> None:
        await self._cmd_resume(ctx)

    @commands.command(name="skip")
    @commands.guild_only()
    async def prefix_skip(self, ctx: commands.Context) -> None:
        await self._cmd_skip(ctx)

    @commands.command(name="stop")
    @commands.guild_only()
    async def prefix_stop(self, ctx: commands.Context) -> None:
        await self._cmd_stop(ctx)

    @commands.command(name="queue")
    @commands.guild_only()
    async def prefix_queue(self, ctx: commands.Context) -> None:
        await self._cmd_queue(ctx)

    @commands.command(name="volume")
    @commands.guild_only()
    async def prefix_volume(self, ctx: commands.Context, percent: int) -> None:
        await self._cmd_volume(ctx, percent)

    @commands.command(name="nowplaying")
    @commands.guild_only()
    async def prefix_nowplaying(self, ctx: commands.Context) -> None:
        await self._cmd_nowplaying(ctx)

    @music.command(name="import", description="Import a public Spotify playlist into the queue.")
    @discord.app_commands.describe(spotify_playlist_url="Public Spotify playlist URL")
    @commands.guild_only()
    async def music_import(self, ctx: commands.Context, spotify_playlist_url: str) -> None:
        await self._cmd_import(ctx, spotify_playlist_url)

    async def _cmd_import(self, ctx: commands.Context, spotify_playlist_url: str) -> None:
        assert ctx.guild is not None
        playlist_id = extract_playlist_id(spotify_playlist_url)
        if not playlist_id:
            await ctx.send(
                embed=error_embed(
                    "Invalid Spotify URL",
                    "Provide a valid public Spotify playlist URL (e.g. `https://open.spotify.com/playlist/...`).",
                    footer="TSUKINA • MUSIC",
                ),
                ephemeral=True,
            )
            return

        try:
            playlist = await self.spotify.fetch_playlist(playlist_id)
        except SpotifyError as exc:
            await ctx.send(
                embed=error_embed("Spotify Import Failed", str(exc), footer="TSUKINA • MUSIC"),
                ephemeral=True,
            )
            return

        if not playlist.items:
            await ctx.send(
                embed=error_embed("Empty Playlist", f"**{playlist.name}** has no importable tracks.", footer="TSUKINA • MUSIC"),
                ephemeral=True,
            )
            return

        confirm_embed = cyber_embed(
            "Import Spotify Playlist?",
            f"**[{playlist.name}]({playlist.url})**\nOwner: `{playlist.owner}` • Tracks: `{playlist.total_tracks}`",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • MUSIC • SPOTIFY",
        )
        if playlist.cover_url:
            confirm_embed.set_thumbnail(url=playlist.cover_url)

        view = SpotifyImportConfirmView(ctx.author.id)
        msg = await ctx.send(embed=confirm_embed, view=view)
        await view.wait()
        if not view.confirmed:
            cancelled_embed = error_embed("Import Cancelled", "Spotify playlist import was cancelled.", footer="TSUKINA • MUSIC")
            try:
                await msg.edit(embed=cancelled_embed, view=None)
            except discord.HTTPException:
                pass
            return

        cancel_view = SpotifyImportCancelView(ctx.author.id)
        progress_embed = cyber_embed(
            "Importing Playlist...",
            f"**[{playlist.name}]({playlist.url})**\nResolving `{len(playlist.items)}` tracks...",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • MUSIC • SPOTIFY",
        )
        if playlist.cover_url:
            progress_embed.set_thumbnail(url=playlist.cover_url)
        try:
            await msg.edit(embed=progress_embed, view=cancel_view)
        except discord.HTTPException:
            pass

        imported = 0
        failed = 0
        skipped = 0
        seen_keys: set[tuple[str, str]] = set()
        use_lavalink = self.active_backend() == "lavalink"

        for idx, item in enumerate(playlist.items, 1):
            if cancel_view.cancelled:
                break
            if item.is_local or not item.is_playable or not item.title:
                skipped += 1
                continue
            dedup_key = (item.title.lower(), item.artist.lower())
            if dedup_key in seen_keys:
                skipped += 1
                continue
            seen_keys.add(dedup_key)

            query = f"{item.title} {item.artist}".strip()
            try:
                if use_lavalink:
                    import wavelink  # type: ignore[import-not-found]

                    results = await wavelink.Playable.search(f"ytsearch:{query}")
                    if not results:
                        failed += 1
                        continue
                    best = results[0]
                    track = Track(
                        title=getattr(best, "title", item.title),
                        stream_url=getattr(best, "uri", "") or "",
                        webpage_url=getattr(best, "uri", "") or "",
                        duration=int(getattr(best, "length", item.duration_ms) // 1000),
                        requester_id=ctx.author.id,
                        source="Spotify -> Lavalink",
                    )
                else:
                    track = await self.service.resolve_track(query, ctx.author.id)
                await self.service.enqueue(ctx.guild.id, track)
                imported += 1
            except Exception:
                failed += 1

            if idx % 5 == 0:
                progress_embed.description = (
                    f"**[{playlist.name}]({playlist.url})**\n"
                    f"Progress: `{idx}/{len(playlist.items)}` • Imported: `{imported}` • Failed: `{failed}` • Skipped: `{skipped}`"
                )
                try:
                    await msg.edit(embed=progress_embed, view=cancel_view)
                except discord.HTTPException:
                    pass

        summary_title = "Import Cancelled" if cancel_view.cancelled else "Spotify Import Complete"
        summary_embed = success_embed(
            summary_title,
            f"**[{playlist.name}]({playlist.url})** by `{playlist.owner}`\n"
            f"Imported: `{imported}` • Failed: `{failed}` • Skipped: `{skipped}`",
            footer="TSUKINA • MUSIC • SPOTIFY",
        )
        if playlist.cover_url:
            summary_embed.set_thumbnail(url=playlist.cover_url)
        try:
            await msg.edit(embed=summary_embed, view=None)
        except discord.HTTPException:
            pass


class SpotifyImportConfirmView(discord.ui.View):
    def __init__(self, requester_id: int) -> None:
        super().__init__(timeout=60.0)
        self.requester_id = requester_id
        self.confirmed = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Only the requester can confirm this import.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm Import", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.confirmed = True
        await interaction.response.defer()
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger, emoji="❌")
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.confirmed = False
        await interaction.response.defer()
        self.stop()


class SpotifyImportCancelView(discord.ui.View):
    def __init__(self, requester_id: int) -> None:
        super().__init__(timeout=300.0)
        self.requester_id = requester_id
        self.cancelled = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Only the requester can cancel this import.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Cancel Import", style=discord.ButtonStyle.danger, emoji="⏹️")
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.cancelled = True
        await interaction.response.send_message("Cancelling import...", ephemeral=True)
        self.stop()
