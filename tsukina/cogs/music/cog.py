"""Music cog: /music hybrid group, prefix shortcuts, and interactive player controls."""

from __future__ import annotations

import asyncio
import logging
import os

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

    def __init__(self, cog: Music, guild_id: int) -> None:
        super().__init__(timeout=180.0)
        self.cog = cog
        self.guild_id = guild_id
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return False
        vc = interaction.guild.voice_client
        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if vc is None or user_vc is None or user_vc.id != vc.channel.id:
            await interaction.response.send_message(
                embed=error_embed("Voice Required", "Join the bot's voice channel to use player controls.", footer="TSUKINA • MUSIC"),
                ephemeral=True,
            )
            return False
        return True

    def disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, (discord.ui.Button, discord.ui.Select)):
                child.disabled = True

    async def on_timeout(self) -> None:
        self.disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, emoji="⏮️", row=0)
    async def previous_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        prev_track = await self.cog.service.play_previous(interaction.guild.id)
        if prev_track is None:
            await interaction.response.send_message("No previous track in history.", ephemeral=True)
            return
        vc = interaction.guild.voice_client
        if vc and (self.cog._vc_playing(vc) or self.cog._vc_paused(vc)):
            vc.stop()
        await interaction.response.send_message(f"Playing previous: **{prev_track.title}**", ephemeral=True)

    @discord.ui.button(label="Pause/Resume", style=discord.ButtonStyle.primary, emoji="⏯️", row=0)
    async def pause_resume_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc is None:
            await interaction.response.send_message("Not connected to voice.", ephemeral=True)
            return
        if self.cog._vc_paused(vc):
            vc.resume()
            await interaction.response.send_message("Playback resumed.", ephemeral=True)
        elif self.cog._vc_playing(vc):
            vc.pause()
            await interaction.response.send_message("Playback paused.", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="⏭️", row=0)
    async def skip_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc and (self.cog._vc_playing(vc) or self.cog._vc_paused(vc)):
            vc.stop()
            await interaction.response.send_message("Skipped current track.", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing to skip.", ephemeral=True)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️", row=0)
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild:
            await self.cog.service.cleanup(interaction.guild.id)
            vc = interaction.guild.voice_client
            if vc:
                vc.stop()
        self.disable_all()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Queue", style=discord.ButtonStyle.secondary, emoji="📜", row=1)
    async def queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        if not state.queue:
            await interaction.response.send_message("The queue is currently empty.", ephemeral=True)
            return
        lines = [f"`{i}.` {t.title} (`{_fmt_duration(t.duration)}`)" for i, t in enumerate(list(state.queue)[:8], 1)]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @discord.ui.button(label="Shuffle", style=discord.ButtonStyle.secondary, emoji="🔀", row=1)
    async def shuffle_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild:
            cnt = await self.cog.service.shuffle_queue(interaction.guild.id)
            await interaction.response.send_message(f"Shuffled `{cnt}` queued tracks.", ephemeral=True)

    @discord.ui.button(label="Loop", style=discord.ButtonStyle.secondary, emoji="🔁", row=1)
    async def loop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        modes = ("off", "track", "queue")
        next_mode = modes[(modes.index(state.loop_mode) + 1) % len(modes)] if state.loop_mode in modes else "off"
        await self.cog.service.set_loop(interaction.guild.id, next_mode)
        await interaction.response.send_message(f"Loop mode set to `{next_mode}`.", ephemeral=True)

    @discord.ui.button(label="Auto", style=discord.ButtonStyle.secondary, emoji="♾️", row=1)
    async def auto_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        new_auto = not getattr(state, "autoplay", False)
        setattr(state, "autoplay", new_auto)
        await interaction.response.send_message(f"Autoplay `{'On' if new_auto else 'Off'}`.", ephemeral=True)

    @discord.ui.button(label="Repeat", style=discord.ButtonStyle.secondary, emoji="🔂", row=1)
    async def repeat_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        next_mode = "off" if state.loop_mode == "track" else "track"
        await self.cog.service.set_loop(interaction.guild.id, next_mode)
        await interaction.response.send_message(f"Repeat track `{'On' if next_mode == 'track' else 'Off'}`.", ephemeral=True)

    @discord.ui.button(label="Rewind", style=discord.ButtonStyle.secondary, emoji="⏪", row=2)
    async def rewind_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc is None or not hasattr(vc, "seek"):
            await interaction.response.send_message("Seek is only supported on Lavalink.", ephemeral=True)
            return
        pos = max(0, int(getattr(vc, "position", 0) or 0) - 10_000)
        await vc.seek(pos)
        await interaction.response.send_message("Rewound `10s`.", ephemeral=True)

    @discord.ui.button(label="Forward", style=discord.ButtonStyle.secondary, emoji="⏩", row=2)
    async def forward_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if vc is None or not hasattr(vc, "seek"):
            await interaction.response.send_message("Seek is only supported on Lavalink.", ephemeral=True)
            return
        pos = int(getattr(vc, "position", 0) or 0) + 10_000
        await vc.seek(pos)
        await interaction.response.send_message("Forwarded `10s`.", ephemeral=True)

    @discord.ui.button(label="Vol -", style=discord.ButtonStyle.secondary, emoji="🔉", row=2)
    async def vol_down_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        cur_pct = int(round(state.volume * 100)) if state.volume <= 2.0 else int(state.volume)
        new_vol = max(10, cur_pct - 10)
        await self.cog.service.set_volume(interaction.guild.id, new_vol)
        vc = interaction.guild.voice_client
        if vc and hasattr(vc, "set_volume"):
            await vc.set_volume(int(new_vol))
        elif vc and getattr(vc, "source", None) and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = new_vol / 100.0
        await interaction.response.send_message(f"Volume set to `{new_vol}%`.", ephemeral=True)

    @discord.ui.button(label="Vol +", style=discord.ButtonStyle.secondary, emoji="🔊", row=2)
    async def vol_up_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None:
            return
        state = self.cog.service.get_state(interaction.guild.id)
        cur_pct = int(round(state.volume * 100)) if state.volume <= 2.0 else int(state.volume)
        new_vol = min(150, cur_pct + 10)
        await self.cog.service.set_volume(interaction.guild.id, new_vol)
        vc = interaction.guild.voice_client
        if vc and hasattr(vc, "set_volume"):
            await vc.set_volume(int(new_vol))
        elif vc and getattr(vc, "source", None) and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = new_vol / 100.0
        await interaction.response.send_message(f"Volume set to `{new_vol}%`.", ephemeral=True)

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

    @staticmethod
    def _vc_playing(vc: object) -> bool:
        fn = getattr(vc, "is_playing", None)
        return bool(fn()) if callable(fn) else bool(getattr(vc, "playing", False))

    @staticmethod
    def _vc_paused(vc: object) -> bool:
        fn = getattr(vc, "is_paused", None)
        return bool(fn()) if callable(fn) else bool(getattr(vc, "paused", False))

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
            self._player_messages.pop(member.guild.id, None)
            await self.service.cleanup(member.guild.id)

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: object) -> None:
        player = getattr(payload, "player", None)
        if player is None or getattr(player, "guild", None) is None:
            return
        state = self.service.get_state(player.guild.id)
        track = getattr(payload, "track", None)
        if state.loop_mode == "track" and track is not None:
            await player.play(track)
            return
        if state.loop_mode == "queue" and track is not None:
            await player.queue.put_wait(track)
        if not player.queue.is_empty:
            nxt = player.queue.get()
            await player.play(nxt)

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

        tracks = await wavelink.Playable.search(query)
        if not tracks:
            await ctx.send(embed=error_embed("No Results", "No matching tracks found.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        track = tracks[0]
        if player.playing:
            await player.queue.put_wait(track)
            await ctx.send(embed=success_embed("Added to Queue", f"**{track.title}** (Lavalink).", footer="TSUKINA • MUSIC"))
        else:
            await player.play(track)
            t_info = Track(
                title=getattr(track, "title", "Unknown Track"),
                webpage_url=getattr(track, "uri", "") or "",
                stream_url=getattr(track, "uri", "") or "",
                duration=int((getattr(track, "length", 0) or 0) // 1000),
                requester_id=ctx.author.id,
                source="Lavalink",
            )
            state = self.service.get_state(ctx.guild.id)
            embed = self._nowplaying_embed(t_info, len(player.queue), state.loop_mode, volume=state.volume)
            view = MusicPlayerView(self, ctx.guild.id)
            await self._upsert_player_message(ctx.guild.id, ctx.channel, embed, view)
            await ctx.send(embed=success_embed("Playback Started", f"Loaded **{track.title}** (Lavalink).", footer="TSUKINA • MUSIC"), ephemeral=True)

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
        track = await self.service.pop_next(guild.id)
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
            if channel is not None:
                embed = self._nowplaying_embed(track, len(state.queue), state.loop_mode, volume=state.volume)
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
        existing = self._player_messages.get(guild_id)
        if existing is not None:
            try:
                await existing.edit(embed=embed, view=view)
                view.message = existing
                return
            except discord.HTTPException:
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
        volume: int = 100,
        autoplay: bool = False,
    ) -> discord.Embed:
        title_text = track.title if len(track.title) <= 64 else f"{track.title[:61]}..."
        bar = _progress_bar(elapsed_sec, track.duration)
        time_str = f"`{_fmt_duration(elapsed_sec)} / {_fmt_duration(track.duration)}`"
        waveform = "`▁ ▂ ▃ ▄ ▅ ▆ ▇ █ ▆ ▄ ▂ ▁`"
        auto_str = "On" if autoplay else "Off"
        status_line = f"🎵 {queue_len} upcoming · Loop {loop_mode.title()} · Autoplay {auto_str} · Volume {volume}%"
        embed = cyber_embed(
            title_text,
            f"{waveform}\n{bar} {time_str}\n\n{status_line}",
            color=0x10B981,
            footer="TSUKINA • MUSIC",
        )
        embed.set_author(name=f"NOW PLAYING • {track.source.upper()}")
        banner_url = get_music_banner_gif_url()
        if banner_url:
            embed.set_image(url=banner_url)
        thumb = getattr(track, "thumbnail", None)
        if isinstance(thumb, str) and thumb.startswith(("https://", "http://")):
            embed.set_thumbnail(url=thumb)
        add_safe_field(embed, "Requester", f"<@{track.requester_id}>", inline=True)
        add_safe_field(embed, "Source", track.source, inline=True)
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
            vc.pause()
            await ctx.send(embed=success_embed("Paused", "Playback paused.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Not Playing", "Nothing is currently playing.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_resume(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        if vc and self._vc_paused(vc):
            vc.resume()
            await ctx.send(embed=success_embed("Resumed", "Playback resumed.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Not Paused", "Playback is not paused.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_skip(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        vc = ctx.guild.voice_client
        if vc and (self._vc_playing(vc) or self._vc_paused(vc)):
            vc.stop()
            await ctx.send(embed=success_embed("Skipped", "Skipped current track.", footer="TSUKINA • MUSIC"))
        else:
            await ctx.send(embed=error_embed("Nothing Playing", "There is no active track to skip.", footer="TSUKINA • MUSIC"), ephemeral=True)

    async def _cmd_stop(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.cleanup(ctx.guild.id)
        vc = ctx.guild.voice_client
        if vc:
            vc.stop()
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
        state = self.service.get_state(ctx.guild.id)
        if state.current is None:
            await ctx.send(embed=error_embed("Nothing Playing", "No track is currently playing.", footer="TSUKINA • MUSIC"), ephemeral=True)
            return
        await ctx.send(embed=self._nowplaying_embed(state.current, len(state.queue), state.loop_mode))

    async def _cmd_queue(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        state = self.service.get_state(ctx.guild.id)
        if not state.queue and state.current is None:
            await ctx.send(embed=cyber_embed("Music Queue", "The queue is currently empty.", color=CYBER_VOID_ACCENT, footer="TSUKINA • MUSIC"))
            return
        lines: list[str] = []
        if state.current:
            lines.append(f"**Now Playing:** {state.current.title} (`{_fmt_duration(state.current.duration)}`)")
        for idx, t in enumerate(list(state.queue)[:10], start=1):
            lines.append(f"`#{idx}` {t.title} (`{_fmt_duration(t.duration)}`)")
        if len(state.queue) > 10:
            lines.append(f"*...and {len(state.queue) - 10} more.*")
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
