"""Tests for Phase 19.2 Music System."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.music.cog import Music, MusicPlayerView
from tsukina.services.music_service import MusicService, Track


@pytest.mark.asyncio
async def test_music_service_queue_loop_volume_and_isolation() -> None:
    svc = MusicService()
    t1 = Track("Song 1", "https://s1", "https://w1", 120, 10)
    t2 = Track("Song 2", "https://s2", "https://w2", 180, 10)

    await asyncio.gather(svc.enqueue(1, t1), svc.enqueue(1, t2))
    assert len(svc.get_state(1).queue) == 2
    assert len(svc.get_state(2).queue) == 0  # guild isolation

    assert await svc.pop_next(1) == t1
    await svc.set_loop(1, "track")
    assert await svc.pop_next(1) == t1  # track loop

    await svc.set_loop(1, "queue")
    assert await svc.pop_next(1) == t2
    assert t1 in svc.get_state(1).queue  # queue loop

    await svc.set_loop(1, "off")
    assert await svc.remove_at(1, 1) == t1
    with pytest.raises(IndexError):
        await svc.remove_at(1, 99)

    assert await svc.set_volume(1, 150) == 1.5
    with pytest.raises(ValueError):
        await svc.set_volume(1, 250)
    with pytest.raises(ValueError):
        await svc.set_loop(1, "invalid")

    await svc.cleanup(1)
    assert len(svc.get_state(1).queue) == 0
    assert svc.get_state(1).current is None


@pytest.mark.asyncio
async def test_music_cog_registration_permissions_and_provider_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LAVALINK_ENABLED", "false")
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    await bot.load_extension("tsukina.cogs.music")
    cog = bot.get_cog("Music")
    assert isinstance(cog, Music)

    music_group = bot.get_command("music")
    assert isinstance(music_group, commands.HybridGroup)
    assert len(bot.tree.get_commands()) == 1  # only /music top-level slash command

    for sub in (
        "play", "search", "pause", "resume", "skip", "stop", "disconnect",
        "nowplaying", "queue", "previous", "remove", "clear", "shuffle",
        "loop", "volume", "replay", "247",
    ):
        assert music_group.get_command(sub) is not None

    for shortcut in ("play", "search", "pause", "resume", "skip", "stop", "queue", "volume", "nowplaying"):
        assert bot.get_command(shortcut) is not None

    # MusicPlayerView voice-channel authorization
    view = MusicPlayerView(cog, guild_id=1)
    intr_bad = MagicMock(spec=discord.Interaction)
    intr_bad.guild = MagicMock(voice_client=MagicMock(channel=MagicMock(id=100)))
    intr_bad.user = MagicMock(spec=discord.Member, voice=MagicMock(channel=MagicMock(id=200)))
    intr_bad.response = MagicMock(send_message=AsyncMock())
    assert await view.interaction_check(intr_bad) is False

    view.message = MagicMock(edit=AsyncMock())
    await view.on_timeout()
    assert all(isinstance(c, (discord.ui.Button, discord.ui.Select)) and c.disabled for c in view.children)

    # Provider failure handled gracefully
    with patch("asyncio.to_thread", side_effect=RuntimeError("HTTP 400")):
        with pytest.raises(RuntimeError):
            await cog.service.resolve_track("test", 1)

    await bot.close()


def test_ffmpeg_before_options_and_track_headers() -> None:
    from tsukina.cogs.music.cog import build_ffmpeg_before_options

    base = build_ffmpeg_before_options(None)
    assert "-reconnect 1" in base
    assert "-user_agent" not in base

    opts = build_ffmpeg_before_options({"User-Agent": "Mozilla/5.0", "Referer": "https://www.youtube.com/"})
    assert '-user_agent "Mozilla/5.0"' in opts
    assert '-headers "Referer: https://www.youtube.com/\\r\\n"' in opts

    t = Track("T", "https://s", "https://w", 10, 1, http_headers={"User-Agent": "UA"})
    assert t.http_headers == {"User-Agent": "UA"}


def test_lavalink_node_config_failover_and_redaction() -> None:
    from tsukina.services.lavalink_service import (
        LavalinkNodeConfig,
        LavalinkNodeManager,
        load_lavalink_nodes_from_env,
    )

    with pytest.raises(ValueError):
        LavalinkNodeConfig(identifier="n1", host="", port=2333, password="secret")
    with pytest.raises(ValueError):
        LavalinkNodeConfig(identifier="n1", host="localhost", port=99999, password="secret")

    nodes = load_lavalink_nodes_from_env(
        {
            "LAVALINK_ENABLED": "true",
            "LAVALINK_NODE_1_HOST": "127.0.0.1",
            "LAVALINK_NODE_1_PORT": "2333",
            "LAVALINK_NODE_1_PASSWORD": "super-secret-password",
            "LAVALINK_NODE_1_IDENTIFIER": "primary",
            "LAVALINK_NODE_2_HOST": "127.0.0.2",
            "LAVALINK_NODE_2_PORT": "2334",
            "LAVALINK_NODE_2_PASSWORD": "backup-password",
            "LAVALINK_NODE_2_IDENTIFIER": "backup",
        }
    )
    assert len(nodes) == 2

    mgr = LavalinkNodeManager()
    mgr.register_nodes(nodes)
    mgr.mark_connected("primary")
    mgr.mark_connected("backup")

    assigned = mgr.assign_guild(100)
    assert assigned is not None and assigned.config.identifier == "primary"

    # Simulate primary disconnect -> failover to backup
    affected = mgr.mark_disconnected("primary", "Connection lost")
    assert affected == [100]
    new_node = mgr.failover_guild(100, "primary")
    assert new_node is not None and new_node.config.identifier == "backup"

    diag = mgr.diagnostics()
    assert len(diag) == 2
    assert "super-secret-password" not in str(diag)
    assert "backup-password" not in str(diag)


@pytest.mark.asyncio
async def test_wavelink_backend_selection_and_pool_connect() -> None:
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    cog = Music(bot)

    # Default fallback when no Lavalink nodes are connected
    assert cog.active_backend() == "yt-dlp"

    from tsukina.services.lavalink_service import LavalinkNodeConfig

    cog.node_manager.register_nodes([LavalinkNodeConfig("primary", "127.0.0.1", 2333, "secret")])
    with patch("wavelink.Pool.connect", new=AsyncMock()) as mock_connect:
        connected = await cog.node_manager.connect_all(bot)
        assert connected == 1
        mock_connect.assert_awaited_once()
    assert cog.active_backend() == "lavalink"

    cog.node_manager.mark_disconnected("primary", "offline")
    assert cog.active_backend() == "yt-dlp"
    await bot.close()


@pytest.mark.asyncio
async def test_lavalink_playback_and_track_end_advancement() -> None:
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    cog = Music(bot)

    from tsukina.services.lavalink_service import LavalinkNodeConfig

    cog.node_manager.register_nodes([LavalinkNodeConfig("primary", "127.0.0.1", 2333, "secret")])
    cog.node_manager.mark_connected("primary")
    assert cog.active_backend() == "lavalink"

    # Mock wavelink.Player and track_end advancement
    next_track = MagicMock(title="Next Song")
    player = MagicMock()
    player.guild = MagicMock(id=1)
    player.queue = MagicMock(is_empty=False)
    player.queue.get.return_value = next_track
    player.play = AsyncMock()

    payload = MagicMock(player=player, track=MagicMock(title="Prev Song"))
    await cog.on_wavelink_track_end(payload)
    player.play.assert_awaited_once_with(next_track)
    await bot.close()


@pytest.mark.asyncio
async def test_minimal_animated_player_ui_and_gif_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.music.cog import Music, MusicPlayerView, get_music_banner_gif_url

    monkeypatch.delenv("MUSIC_BANNER_GIF_URL", raising=False)
    assert get_music_banner_gif_url() is None

    monkeypatch.setenv("MUSIC_BANNER_GIF_URL", "not-a-url")
    assert get_music_banner_gif_url() is None

    monkeypatch.setenv("MUSIC_BANNER_GIF_URL", "https://example.com/banner.gif")
    assert get_music_banner_gif_url() == "https://example.com/banner.gif"

    track = Track(
        title="Test Song",
        stream_url="https://example.com/stream",
        webpage_url="https://example.com/watch",
        duration=200,
        requester_id=42,
        source="Youtube",
    )
    embed = Music._nowplaying_embed(track, queue_len=2, loop_mode="queue", elapsed_sec=50, volume=100)
    assert embed.color.value == 0x10B981
    assert "NOW PLAYING" in (embed.author.name or "")
    assert embed.image.url == "https://example.com/banner.gif"
    assert embed.thumbnail.url is None
    assert "0:50 / 3:20" in (embed.description or "")
    assert "🎵 2 upcoming · Loop Queue · Autoplay Off · Volume 100%" in (embed.description or "")

    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    cog = Music(bot)
    view = MusicPlayerView(cog, guild_id=1)
    labels = [c.label for c in view.children if isinstance(c, discord.ui.Button)]
    for expected in (
        "Previous", "Pause/Resume", "Skip", "Stop",
        "Queue", "Shuffle", "Loop", "Auto", "Repeat",
        "Rewind", "Forward", "Vol -", "Vol +",
    ):
        assert expected in labels
    selects = [c for c in view.children if isinstance(c, discord.ui.Select)]
    assert len(selects) == 1
    assert selects[0].placeholder == "Audio Filters"
    await bot.close()


@pytest.mark.asyncio
async def test_spotify_url_validation_pagination_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.services.spotify_service import SpotifyError, SpotifyService, extract_playlist_id

    assert extract_playlist_id("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc") == "37i9dQZF1DXcBWIGoYBM5M"
    assert extract_playlist_id("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M") == "37i9dQZF1DXcBWIGoYBM5M"
    assert extract_playlist_id("https://example.com/not-spotify") is None
    assert extract_playlist_id("") is None

    class FakeResp:
        def __init__(self, status: int, data: dict, headers: dict | None = None) -> None:
            self.status = status
            self._data = data
            self.headers = headers or {}

        async def json(self) -> dict:
            return self._data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeSession:
        def __init__(self, responses: list[FakeResp]) -> None:
            self._responses = responses
            self.urls: list[str] = []

        def post(self, url: str, **kwargs):
            self.urls.append(url)
            return self._responses.pop(0)

        def get(self, url: str, **kwargs):
            self.urls.append(url)
            return self._responses.pop(0)

    # OAuth 401 error
    svc_auth_err = SpotifyService(client_id="id", client_secret="sec")
    with pytest.raises(SpotifyError) as exc_info:
        await svc_auth_err.fetch_playlist("37i9dQZF1DXcBWIGoYBM5M", session=FakeSession([FakeResp(401, {})]))
    assert exc_info.value.status_code == 401

    # Pagination + 429 Retry-After + local/unavailable/duplicate items
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    svc = SpotifyService(client_id="id", client_secret="sec")
    session = FakeSession([
        FakeResp(200, {"access_token": "tok", "expires_in": 3600}),
        FakeResp(429, {}, headers={"Retry-After": "0.1"}),
        FakeResp(200, {
            "id": "PL1234567890",
            "name": "Cyber Mix",
            "owner": {"display_name": "Tsukina"},
            "images": [{"url": "https://img.example.com/cover.jpg"}],
            "external_urls": {"spotify": "https://open.spotify.com/playlist/PL1234567890"},
            "tracks": {"total": 3},
        }),
        FakeResp(200, {
            "items": [
                {"is_local": False, "track": {"id": "1", "name": "Song A", "artists": [{"name": "Artist 1"}], "album": {"name": "Alb"}, "duration_ms": 180000, "is_playable": True}},
                {"is_local": True, "track": {"id": None, "name": "Local", "artists": [], "album": {"name": ""}, "duration_ms": 1000}},
            ],
            "next": "https://api.spotify.com/v1/playlists/PL1234567890/items?offset=2",
        }),
        FakeResp(200, {
            "items": [
                {"is_local": False, "track": {"id": "2", "name": "Song B", "artists": [{"name": "Artist 2"}], "album": {"name": "Alb2"}, "duration_ms": 200000, "is_playable": False}},
            ],
            "next": None,
        }),
    ])
    pl = await svc.fetch_playlist("PL1234567890", session=session)
    assert pl.name == "Cyber Mix"
    assert pl.cover_url == "https://img.example.com/cover.jpg"
    assert len(pl.items) == 3
    assert any("/playlists/PL1234567890/items" in u for u in session.urls)


@pytest.mark.asyncio
async def test_spotify_import_queue_ordering_cancellation_and_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.music.cog import Music, SpotifyImportCancelView, SpotifyImportConfirmView
    from tsukina.services.spotify_service import SpotifyPlaylist, SpotifyTrackItem

    monkeypatch.setenv("LAVALINK_ENABLED", "false")
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    cog = Music(bot)

    # Empty playlist
    cog.spotify.fetch_playlist = AsyncMock(
        return_value=SpotifyPlaylist("PL1234567890", "Empty", "Owner", "https://open.spotify.com/playlist/PL1234567890", None, 0, [])
    )
    ctx = MagicMock()
    ctx.guild = MagicMock(id=10)
    ctx.author = MagicMock(id=99)
    ctx.send = AsyncMock()
    await cog._cmd_import(ctx, "https://open.spotify.com/playlist/PL1234567890")
    assert "Empty Playlist" in ctx.send.call_args.kwargs["embed"].title

    # Queue ordering + duplicate/local skip + search failure + multi-guild isolation
    items = [
        SpotifyTrackItem("First", "Artist A", "Alb", 120000, False, True),
        SpotifyTrackItem("First", "Artist A", "Alb", 120000, False, True),  # duplicate
        SpotifyTrackItem("Local", "Artist L", "Alb", 120000, True, True),   # local
        SpotifyTrackItem("FailTrack", "Artist F", "Alb", 120000, False, True),
        SpotifyTrackItem("Second", "Artist B", "Alb", 150000, False, True),
    ]
    cog.spotify.fetch_playlist = AsyncMock(
        return_value=SpotifyPlaylist("PL1234567890", "Mix", "Owner", "https://open.spotify.com/playlist/PL1234567890", "https://img/c.jpg", 5, items)
    )

    async def fake_resolve(query: str, requester_id: int) -> Track:
        if "FailTrack" in query:
            raise RuntimeError("No match")
        return Track(query, "https://s", "https://w", 120, requester_id, "yt-dlp")

    cog.service.resolve_track = fake_resolve  # type: ignore[method-assign]
    cog.active_backend = lambda: "yt-dlp"  # type: ignore[method-assign]

    confirm_view = SpotifyImportConfirmView(99)
    confirm_view.confirmed = True
    confirm_view.wait = AsyncMock()
    cancel_view = SpotifyImportCancelView(99)

    monkeypatch.setattr("tsukina.cogs.music.cog.SpotifyImportConfirmView", lambda uid: confirm_view)
    monkeypatch.setattr("tsukina.cogs.music.cog.SpotifyImportCancelView", lambda uid: cancel_view)

    msg = MagicMock(edit=AsyncMock())
    ctx.send = AsyncMock(return_value=msg)
    await cog._cmd_import(ctx, "https://open.spotify.com/playlist/PL1234567890")

    q10 = list(cog.service.get_state(10).queue)
    assert [t.title for t in q10] == ["First Artist A", "Second Artist B"]
    assert len(cog.service.get_state(20).queue) == 0  # guild isolation
    await bot.close()


@pytest.mark.asyncio
async def test_reliability_fallback_failover_and_voice_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.music.cog import Music
    from tsukina.services.lavalink_service import LavalinkNodeConfig

    monkeypatch.setenv("LAVALINK_ENABLED", "false")
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    cog = Music(bot)

    # 1. Lavalink exception -> yt-dlp fallback success
    cog.active_backend = lambda: "lavalink"  # type: ignore[method-assign]
    cog._lavalink_play = AsyncMock(side_effect=RuntimeError("node down"))  # type: ignore[method-assign]
    vc = MagicMock(is_playing=MagicMock(return_value=False), is_paused=MagicMock(return_value=False))
    cog._ensure_voice = AsyncMock(return_value=vc)  # type: ignore[method-assign]
    cog.service.resolve_track = AsyncMock(return_value=Track("Fallback Song", "https://s", "https://w", 120, 1, "yt-dlp"))  # type: ignore[method-assign]
    cog._play_next = AsyncMock()  # type: ignore[method-assign]

    ctx = MagicMock()
    ctx.guild = MagicMock(id=55)
    ctx.author = MagicMock(id=1)
    ctx.channel = MagicMock()
    ctx.send = AsyncMock()

    await cog._cmd_play(ctx, "fallback song")
    assert cog._play_next.await_count == 1
    assert any("Lavalink Unavailable" in (c.kwargs["embed"].title or "") for c in ctx.send.call_args_list)

    # 2. Both backends failing
    cog.service.resolve_track = AsyncMock(side_effect=RuntimeError("yt-dlp failed"))  # type: ignore[method-assign]
    ctx.send.reset_mock()
    await cog._cmd_play(ctx, "bad song")
    assert any("Track Error" in (c.kwargs["embed"].title or "") for c in ctx.send.call_args_list)

    # 3. Primary node disconnect with healthy backup vs without backup
    n1 = LavalinkNodeConfig(identifier="n1", host="h1", port=443, password="p1")
    n2 = LavalinkNodeConfig(identifier="n2", host="h2", port=443, password="p2")
    cog.node_manager.register_nodes([n1, n2])
    cog.node_manager.mark_connected("n1")
    cog.node_manager.mark_connected("n2")
    cog._player_messages[55] = MagicMock()

    await cog.on_wavelink_node_closed(MagicMock(identifier="n1"), [])
    assert cog.node_manager.get_best_node().config.identifier == "n2"
    assert 55 in cog._player_messages

    await cog.on_wavelink_node_closed(MagicMock(identifier="n2"), [])
    assert cog.node_manager.get_best_node() is None
    assert 55 not in cog._player_messages

    # 4. Unexpected voice disconnect cleanup
    bot._connection.user = MagicMock(id=999)
    cog._player_messages[77] = MagicMock()
    await cog.service.enqueue(77, Track("Queued", "https://s", "https://w", 100, 1, "yt-dlp"))
    member = MagicMock(id=999, guild=MagicMock(id=77))
    await cog.on_voice_state_update(member, MagicMock(channel=MagicMock(id=1)), MagicMock(channel=None))
    assert 77 not in cog._player_messages
    assert len(cog.service.get_state(77).queue) == 0

    await bot.close()


@pytest.mark.asyncio
async def test_true_lavalink_node_migration_and_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    import wavelink
    from tsukina.cogs.music.cog import Music
    from tsukina.services.lavalink_service import LavalinkNodeConfig

    monkeypatch.setenv("LAVALINK_ENABLED", "false")
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    cog = Music(bot)

    n1 = LavalinkNodeConfig(identifier="n1", host="h1", port=443, password="p1")
    n2 = LavalinkNodeConfig(identifier="n2", host="h2", port=443, password="p2")
    cog.node_manager.register_nodes([n1, n2])
    cog.node_manager.mark_connected("n1")
    cog.node_manager.mark_connected("n2")

    new_player_1 = MagicMock(set_volume=AsyncMock(), play=AsyncMock(), pause=AsyncMock())
    new_player_2 = MagicMock(set_volume=AsyncMock(), play=AsyncMock(), pause=AsyncMock())

    ch1 = MagicMock(connect=AsyncMock(return_value=new_player_1))
    ch2 = MagicMock(connect=AsyncMock(return_value=new_player_2))

    vc1 = MagicMock(
        node=MagicMock(identifier="n1"),
        channel=ch1,
        current="track_a",
        position=42000,
        paused=True,
        volume=80,
        disconnect=AsyncMock(),
    )
    vc2 = MagicMock(
        node=MagicMock(identifier="n1"),
        channel=ch2,
        current="track_b",
        position=15000,
        paused=False,
        volume=100,
        disconnect=AsyncMock(),
    )

    g1 = MagicMock(id=101, voice_client=vc1)
    g2 = MagicMock(id=202, voice_client=vc2)
    monkeypatch.setattr(type(bot), "guilds", property(lambda self: [g1, g2]))
    monkeypatch.setattr(wavelink.Pool, "nodes", {"n2": MagicMock(identifier="n2")})

    await cog.service.enqueue(101, Track("Q1", "s", "w", 100, 1, "lavalink"))
    await cog.on_wavelink_node_closed(MagicMock(identifier="n1"), [])

    new_player_1.set_volume.assert_awaited_once_with(80)
    new_player_1.play.assert_awaited_once_with("track_a", start=42000)
    new_player_1.pause.assert_awaited_once_with(True)

    new_player_2.set_volume.assert_awaited_once_with(100)
    new_player_2.play.assert_awaited_once_with("track_b", start=15000)
    new_player_2.pause.assert_not_awaited()

    # Queue order preserved
    assert [t.title for t in cog.service.get_state(101).queue] == ["Q1"]

    # Duplicate migration prevention
    cog._migrating_guilds.add(101)
    assert await cog._migrate_guild_player(g1, vc1, "n2") is False
    cog._migrating_guilds.discard(101)

    await bot.close()


@pytest.mark.asyncio
async def test_migration_preserves_queue_on_voice_disconnect_and_binds_backup_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wavelink
    from tsukina.cogs.music.cog import Music
    from tsukina.services.lavalink_service import LavalinkNodeConfig

    monkeypatch.setenv("LAVALINK_ENABLED", "false")
    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    bot._connection.user = MagicMock(id=999)
    cog = Music(bot)

    n1 = LavalinkNodeConfig(identifier="n1", host="h1", port=443, password="p1")
    n2 = LavalinkNodeConfig(identifier="n2", host="h2", port=443, password="p2")
    cog.node_manager.register_nodes([n1, n2])
    cog.node_manager.mark_connected("n1")
    cog.node_manager.mark_connected("n2")

    backup_node_obj = MagicMock(identifier="n2")
    monkeypatch.setattr(wavelink.Pool, "nodes", {"n2": backup_node_obj})

    bound_nodes: list[object] = []
    new_player = MagicMock(set_volume=AsyncMock(), play=AsyncMock(), pause=AsyncMock())

    def fake_player_init(client, channel, *, nodes=None):
        bound_nodes.extend(nodes or [])
        return new_player

    monkeypatch.setattr(wavelink, "Player", fake_player_init)

    async def fake_connect(*, cls=None, **kwargs):
        return cls(bot, ch1) if cls else new_player

    ch1 = MagicMock(connect=AsyncMock(side_effect=fake_connect))
    guild = MagicMock(id=303)
    bot_member = MagicMock(id=999, guild=guild)

    async def fake_disconnect(force=True):
        # Simulate Discord firing on_voice_state_update during migration disconnect
        await cog.on_voice_state_update(
            bot_member,
            MagicMock(channel=ch1),
            MagicMock(channel=None),
        )

    vc = MagicMock(
        node=MagicMock(identifier="n1"),
        channel=ch1,
        current="track_x",
        position=12345,
        paused=False,
        volume=90,
        disconnect=AsyncMock(side_effect=fake_disconnect),
    )

    await cog.service.enqueue(303, Track("Preserved Track", "s", "w", 100, 1, "lavalink"))
    ok = await cog._migrate_guild_player(guild, vc, "n2")

    assert ok is True
    assert 303 not in cog._migrating_guilds
    assert bound_nodes == [backup_node_obj]
    assert [t.title for t in cog.service.get_state(303).queue] == ["Preserved Track"]

    # Normal unexpected disconnect (not migrating) still cleans up
    await cog.on_voice_state_update(bot_member, MagicMock(channel=ch1), MagicMock(channel=None))
    assert len(cog.service.get_state(303).queue) == 0

    # Failed migration preserves queue and clears guard
    await cog.service.enqueue(303, Track("Still Here", "s", "w", 100, 1, "lavalink"))
    ch_fail = MagicMock(connect=AsyncMock(side_effect=RuntimeError("connect failed")))
    vc_fail = MagicMock(node=MagicMock(identifier="n1"), channel=ch_fail, disconnect=AsyncMock())
    assert await cog._migrate_guild_player(guild, vc_fail, "n2") is False
    assert 303 not in cog._migrating_guilds
    assert [t.title for t in cog.service.get_state(303).queue] == ["Still Here"]

    await bot.close()


@pytest.mark.asyncio
async def test_music_non_blocking_lavalink_startup_and_unload(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from unittest.mock import MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music
    from tsukina.services.lavalink_service import LavalinkNodeConfig

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)

    monkeypatch.setattr(
        "tsukina.cogs.music.cog.load_lavalink_nodes_from_env",
        lambda: [LavalinkNodeConfig(identifier="n1", host="127.0.0.1", port=2333, password="pw", secure=False)],
    )

    started = asyncio.Event()
    cancelled = False

    async def slow_connect_all(_client: object) -> int:
        nonlocal cancelled
        started.set()
        try:
            await asyncio.sleep(30)
            return 1
        except asyncio.CancelledError:
            cancelled = True
            raise

    cog.node_manager.connect_all = slow_connect_all  # type: ignore[method-assign]

    # cog_load returns immediately without waiting for slow_connect_all
    await asyncio.wait_for(cog.cog_load(), timeout=1.0)
    await asyncio.wait_for(started.wait(), timeout=1.0)
    first_task = cog._lavalink_connect_task  # type: ignore[attr-defined]
    assert first_task is not None and not first_task.done()

    # Repeated cog_load does not create a duplicate task
    await cog.cog_load()
    assert cog._lavalink_connect_task is first_task  # type: ignore[attr-defined]

    # cog_unload cancels and awaits the background task
    await cog.cog_unload()
    assert cancelled is True
    assert first_task.done()


@pytest.mark.asyncio
async def test_music_background_lavalink_error_does_not_crash_cog_load(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music
    from tsukina.services.lavalink_service import LavalinkNodeConfig

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)

    monkeypatch.setattr(
        "tsukina.cogs.music.cog.load_lavalink_nodes_from_env",
        lambda: [LavalinkNodeConfig(identifier="n1", host="127.0.0.1", port=2333, password="pw", secure=False)],
    )

    async def failing_connect_all(_client: object) -> int:
        raise RuntimeError("Lavalink unreachable")

    cog.node_manager.connect_all = failing_connect_all  # type: ignore[method-assign]
    await cog.cog_load()
    await asyncio.sleep(0)  # let background task finish
    assert cog._lavalink_connect_task.done()  # type: ignore[attr-defined]
    assert cog.node_manager.get_best_node() is None


@pytest.mark.asyncio
async def test_music_wavelink_player_playing_paused_skip_pause_resume() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)

    # Simulate wavelink.Player: has .playing / .paused properties, NO is_playing()/is_paused()
    vc = MagicMock(spec=["playing", "paused", "stop", "pause", "resume"])
    vc.playing = True
    vc.paused = False

    ctx = MagicMock(spec=commands.Context, guild=MagicMock(id=1, voice_client=vc), send=AsyncMock())
    await cog._cmd_skip(ctx)
    vc.stop.assert_called_once()

    await cog._cmd_pause(ctx)
    vc.pause.assert_called_once()

    vc.playing = False
    vc.paused = True
    await cog._cmd_resume(ctx)
    vc.resume.assert_called_once()


@pytest.mark.asyncio
async def test_music_player_ui_upsert_and_missing_channel_and_volume() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music, MusicPlayerView
    from tsukina.services.music_service import Track

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)

    track = Track(title="Song A", webpage_url="https://example.com", stream_url="https://example.com", duration=120, requester_id=1)
    embed = cog._nowplaying_embed(track, queue_len=2, loop_mode="off", volume=0.8)
    view = MusicPlayerView(cog, guild_id=1)
    assert len(view.children) > 0

    msg = MagicMock(spec=discord.Message, edit=AsyncMock())
    ch = MagicMock(spec=discord.TextChannel, send=AsyncMock(return_value=msg))

    # First call sends new message
    await cog._upsert_player_message(1, ch, embed, view)
    ch.send.assert_awaited_once()
    assert cog._player_messages[1] is msg

    # Second call edits existing message
    await cog._upsert_player_message(1, ch, embed, view)
    msg.edit.assert_awaited_once()

    # Volume on wavelink.Player (no .source, has set_volume)
    wl_vc = MagicMock(spec=["set_volume"])
    wl_vc.set_volume = AsyncMock()
    ctx = MagicMock(spec=commands.Context, guild=MagicMock(id=1, voice_client=wl_vc), send=AsyncMock())
    await cog._cmd_volume(ctx, 25)
    wl_vc.set_volume.assert_awaited_once_with(25)


@pytest.mark.asyncio
async def test_lavalink_play_constructs_track_and_upserts_player_ui(monkeypatch: pytest.MonkeyPatch) -> None:
    import types
    import sys
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music, MusicPlayerView

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)

    class FakePlayer:
        def __init__(self) -> None:
            self.playing = False
            self.queue = []
            self.play = AsyncMock()

    fake_track = MagicMock(title="Radhimaa", uri="https://youtu.be/abc", length=180000, artwork="https://img/a.png", author="Artist")
    fake_player = FakePlayer()
    fake_wl = types.SimpleNamespace(
        Player=FakePlayer,
        Playable=types.SimpleNamespace(search=AsyncMock(return_value=[fake_track])),
    )
    monkeypatch.setitem(sys.modules, "wavelink", fake_wl)

    vc_ch = MagicMock()
    author = MagicMock(spec=discord.Member, id=42, voice=MagicMock(channel=vc_ch))
    guild = MagicMock(spec=discord.Guild, id=1, voice_client=fake_player)
    ctx = MagicMock(spec=commands.Context, guild=guild, author=author, channel=MagicMock(), send=AsyncMock())

    cog._upsert_player_message = AsyncMock()  # type: ignore[method-assign]
    await cog._lavalink_play(ctx, "raadhima")

    fake_player.play.assert_awaited_once_with(fake_track)
    cog._upsert_player_message.assert_awaited_once()
    call_args = cog._upsert_player_message.call_args.args
    assert call_args[0] == 1
    assert isinstance(call_args[2], discord.Embed)
    assert isinstance(call_args[3], MusicPlayerView)


@pytest.mark.asyncio
async def test_music_volume_buttons_integer_conversion_and_boundaries() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music, MusicPlayerView

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)
    view = MusicPlayerView(cog, guild_id=1)

    wl_vc = MagicMock(spec=["set_volume"])
    wl_vc.set_volume = AsyncMock()
    guild = MagicMock(id=1, voice_client=wl_vc)
    inter = MagicMock(spec=discord.Interaction, guild=guild)
    inter.response = MagicMock(send_message=AsyncMock())

    # 50% (0.5) -> Vol + -> 60 (int)
    await cog.service.set_volume(1, 50)
    await view.vol_up_btn.callback(inter)
    wl_vc.set_volume.assert_awaited_with(60)
    assert isinstance(wl_vc.set_volume.await_args.args[0], int)

    # 50% (0.5) -> Vol - -> 40 (int)
    await cog.service.set_volume(1, 50)
    await view.vol_down_btn.callback(inter)
    wl_vc.set_volume.assert_awaited_with(40)
    assert isinstance(wl_vc.set_volume.await_args.args[0], int)

    # Minimum boundary (10%)
    await cog.service.set_volume(1, 10)
    await view.vol_down_btn.callback(inter)
    wl_vc.set_volume.assert_awaited_with(10)

    # Maximum boundary (150%)
    await cog.service.set_volume(1, 150)
    await view.vol_up_btn.callback(inter)
    wl_vc.set_volume.assert_awaited_with(150)

    # Missing/disconnected player does not crash
    guild.voice_client = None
    await view.vol_up_btn.callback(inter)


@pytest.mark.asyncio
async def test_ensure_voice_replaces_wavelink_player_with_voice_client() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.music.cog import Music

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    cog = Music(bot)

    std_vc = MagicMock(spec=discord.VoiceClient, channel=MagicMock(id=10))
    target_ch = MagicMock(id=10, connect=AsyncMock(return_value=std_vc))
    target_ch.permissions_for.return_value = discord.Permissions(connect=True, speak=True)

    # 1. Existing standard VoiceClient is reused
    guild = MagicMock(spec=discord.Guild, id=1, me=MagicMock(), voice_client=std_vc)
    author = MagicMock(spec=discord.Member, id=5, voice=MagicMock(channel=target_ch))
    ctx = MagicMock(spec=commands.Context, guild=guild, author=author, send=AsyncMock())
    assert await cog._ensure_voice(ctx) is std_vc
    target_ch.connect.assert_not_awaited()

    # 2. Existing non-VoiceClient (e.g. wavelink.Player) is disconnected before reconnecting
    wl_player = MagicMock(spec=["channel", "disconnect"], channel=MagicMock(id=10), disconnect=AsyncMock())
    guild.voice_client = wl_player
    result = await cog._ensure_voice(ctx)
    wl_player.disconnect.assert_awaited_once_with(force=True)
    target_ch.connect.assert_awaited_once()
    assert result is std_vc

    # 3. Disconnect failure handled safely
    wl_fail = MagicMock(spec=["channel", "disconnect"], channel=MagicMock(id=10), disconnect=AsyncMock(side_effect=RuntimeError("boom")))
    guild.voice_client = wl_fail
    target_ch.connect.reset_mock()
    assert await cog._ensure_voice(ctx) is None
    target_ch.connect.assert_not_awaited()

    # 4. Reconnect failure handled safely
    guild.voice_client = None
    target_ch.connect = AsyncMock(side_effect=RuntimeError("connect fail"))
    assert await cog._ensure_voice(ctx) is None


def test_load_lavalink_nodes_from_env_diagnostics() -> None:
    from tsukina.services.lavalink_service import load_lavalink_nodes_from_env

    # Disabled
    assert load_lavalink_nodes_from_env({"LAVALINK_ENABLED": "false"}) == []
    # Enabled with empty nodes
    assert load_lavalink_nodes_from_env({"LAVALINK_ENABLED": "true"}) == []
    # Invalid port skipped safely
    assert load_lavalink_nodes_from_env({
        "LAVALINK_ENABLED": "true",
        "LAVALINK_NODE_1_HOST": "lavalink.example.com",
        "LAVALINK_NODE_1_PORT": "not-a-port",
    }) == []
    # Valid secure CrateHost-style node
    nodes = load_lavalink_nodes_from_env({
        "LAVALINK_ENABLED": "true",
        "LAVALINK_NODE_1_HOST": "lavalink-free.cratehost.in",
        "LAVALINK_NODE_1_PORT": "443",
        "LAVALINK_NODE_1_PASSWORD": "secret",
        "LAVALINK_NODE_1_IDENTIFIER": "primary",
        "LAVALINK_NODE_1_SECURE": "true",
    })
    assert len(nodes) == 1
    assert nodes[0].identifier == "primary"
    assert nodes[0].host == "lavalink-free.cratehost.in"
    assert nodes[0].port == 443
    assert nodes[0].secure is True


class _FakePlayable:
    def __init__(self, title: str, uri: str, length_ms: int = 180_000, author: str = "Artist", artwork: str | None = None) -> None:
        self.title = title
        self.uri = uri
        self.length = length_ms
        self.author = author
        self.artwork = artwork
        self.source = "YouTube"


class _FakeQueue:
    def __init__(self, items: list[_FakePlayable] | None = None) -> None:
        self._items = list(items or [])
        self.mode = None

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    @property
    def is_empty(self) -> bool:
        return not self._items

    async def put_wait(self, item: _FakePlayable) -> None:
        self._items.append(item)

    def put_at_front(self, item: _FakePlayable) -> None:
        self._items.insert(0, item)

    def get(self) -> _FakePlayable:
        return self._items.pop(0)

    def shuffle(self) -> None:
        self._items.reverse()

    def clear(self) -> None:
        self._items.clear()


class _FakeLavalinkPlayer:
    def __init__(self, guild: MagicMock) -> None:
        self.guild = guild
        self.channel = MagicMock(id=999)
        self.playing = False
        self.paused = False
        self.position = 15_000
        self.current: _FakePlayable | None = None
        self.queue = _FakeQueue()
        self.autoplay = None
        self.play_calls: list[tuple[_FakePlayable, dict]] = []
        self.skip_calls: list[dict] = []
        self.stop_count = 0

    async def play(self, track: _FakePlayable, **kwargs) -> None:
        self.current = track
        self.playing = True
        self.paused = False
        self.play_calls.append((track, kwargs))

    async def pause(self, value: bool = True) -> None:
        self.paused = value
        self.playing = not value

    async def skip(self, *, force: bool = False) -> None:
        self.skip_calls.append({"force": force})

    async def stop(self) -> None:
        self.stop_count += 1
        self.playing = False
        self.paused = False
        self.current = None


def _make_inter(guild: MagicMock) -> MagicMock:
    inter = MagicMock(spec=discord.Interaction, guild=guild)
    inter.user = MagicMock(spec=discord.Member, id=42)
    inter.user.voice = MagicMock(channel=guild.voice_client.channel if guild.voice_client else None)
    inter.response = MagicMock(send_message=AsyncMock(), edit_message=AsyncMock())
    return inter


@pytest.mark.asyncio
async def test_pr8_autoplay_on_and_off_uses_disabled_mode() -> None:
    import wavelink
    from tsukina.cogs.music.cog import Music, MusicPlayerView

    cog = Music(MagicMock())
    guild = MagicMock(spec=discord.Guild, id=1)
    player = _FakeLavalinkPlayer(guild)
    player.current = _FakePlayable("Song A", "https://example.com/a")
    player.playing = True
    guild.voice_client = player

    view = MusicPlayerView(cog, guild_id=1)
    view.message = MagicMock(edit=AsyncMock())
    cog._player_messages[1] = view.message

    # Turn Auto ON
    await view.auto_btn.callback(_make_inter(guild))
    assert cog.service.get_state(1).autoplay is True
    assert player.autoplay == wavelink.AutoPlayMode.enabled

    # Turn Auto OFF while playing -> MUST be disabled (NOT partial!)
    await view.auto_btn.callback(_make_inter(guild))
    assert cog.service.get_state(1).autoplay is False
    assert player.autoplay == wavelink.AutoPlayMode.disabled

    # Manual queue advancement still works with autoplay OFF
    nxt = _FakePlayable("Song B", "https://example.com/b")
    await player.queue.put_wait(nxt)
    payload = MagicMock(player=player, track=player.current, reason="finished")
    await cog.on_wavelink_track_end(payload)
    assert player.current == nxt
    assert len(player.play_calls) == 1


@pytest.mark.asyncio
async def test_pr8_previous_track_sequence_and_empty_history_ytdlp() -> None:
    from tsukina.cogs.music.cog import Music, MusicPlayerView

    cog = Music(MagicMock())
    t_a = Track("Song A", "https://s/a", "https://w/a", 120, 1)
    t_b = Track("Song B", "https://s/b", "https://w/b", 120, 1)
    t_c = Track("Song C", "https://s/c", "https://w/c", 120, 1)
    await cog.service.enqueue(1, t_a)
    await cog.service.enqueue(1, t_b)
    await cog.service.enqueue(1, t_c)

    # Empty history before anything finishes
    assert await cog.service.play_previous(1) is None

    # Play A -> B -> C
    assert await cog.service.pop_next(1) == t_a
    assert await cog.service.pop_next(1) == t_b
    assert await cog.service.pop_next(1) == t_c

    # Previous -> Song B, queue preserves Song C at front
    prev = await cog.service.play_previous(1)
    assert prev == t_b
    assert await cog.service.pop_next(1) == t_b
    assert list(cog.service.get_state(1).queue)[0] == t_c

    # Repeated Previous -> Song A, queue preserves [Song B, Song C]
    prev2 = await cog.service.play_previous(1)
    assert prev2 == t_a
    assert await cog.service.pop_next(1) == t_a
    assert [t.title for t in cog.service.get_state(1).queue] == ["Song B", "Song C"]

    # Extra Previous with empty history -> graceful message via button
    vc = MagicMock(spec=discord.VoiceClient, channel=MagicMock(id=999))
    vc.is_playing = lambda: True
    vc.is_paused = lambda: False
    guild = MagicMock(spec=discord.Guild, id=1, voice_client=vc)
    view = MusicPlayerView(cog, guild_id=1)
    inter = _make_inter(guild)
    await view.previous_btn.callback(inter)
    assert "No previous track" in inter.response.send_message.call_args.args[0]


@pytest.mark.asyncio
async def test_pr8_previous_track_sequence_lavalink() -> None:
    from tsukina.cogs.music.cog import Music, MusicPlayerView

    cog = Music(MagicMock())
    guild = MagicMock(spec=discord.Guild, id=2)
    player = _FakeLavalinkPlayer(guild)
    guild.voice_client = player

    p_a = _FakePlayable("Song A", "https://example.com/a")
    p_b = _FakePlayable("Song B", "https://example.com/b")
    p_c = _FakePlayable("Song C", "https://example.com/c")

    # Simulate A -> B completed naturally, C currently playing
    player.current = p_c
    player.playing = True
    cog._record_lavalink_history(2, p_a)
    cog._record_lavalink_history(2, p_b)
    # Duplicate consecutive entry must be ignored
    cog._record_lavalink_history(2, p_b)
    assert len(cog._get_lavalink_history(2)) == 2

    view = MusicPlayerView(cog, guild_id=2)
    view.message = MagicMock(edit=AsyncMock())
    cog._player_messages[2] = view.message

    # Previous -> Song B, Song C preserved at front of queue
    inter = _make_inter(guild)
    await view.previous_btn.callback(inter)
    assert player.current == p_b
    assert list(player.queue)[0] == p_c
    assert "Song B" in inter.response.send_message.call_args.args[0]

    # Repeated Previous -> Song A, queue is [Song B, Song C]
    inter2 = _make_inter(guild)
    await view.previous_btn.callback(inter2)
    assert player.current == p_a
    assert [t.title for t in list(player.queue)] == ["Song B", "Song C"]


@pytest.mark.asyncio
async def test_pr8_skip_normal_repeat_track_repeat_queue_and_paused() -> None:
    from tsukina.cogs.music.cog import Music, MusicPlayerView

    cog = Music(MagicMock())
    guild = MagicMock(spec=discord.Guild, id=3)
    player = _FakeLavalinkPlayer(guild)
    guild.voice_client = player

    p_a = _FakePlayable("Song A", "https://example.com/a")
    p_b = _FakePlayable("Song B", "https://example.com/b")
    player.current = p_a
    player.playing = True
    await player.queue.put_wait(p_b)

    view = MusicPlayerView(cog, guild_id=3)
    view.message = MagicMock(edit=AsyncMock())
    cog._player_messages[3] = view.message

    # 1. Normal skip passes force=True
    await view.skip_btn.callback(_make_inter(guild))
    assert player.skip_calls[-1] == {"force": True}

    # 2. Skip during Repeat Track MUST advance instead of replaying Song A
    await cog.service.set_loop(3, "track")
    cog._skip_requested.add(3)
    await cog.on_wavelink_track_end(MagicMock(player=player, track=p_a, reason="finished"))
    assert player.current == p_b

    # 3. Skip during Repeat Queue re-queues p_b and advances
    await cog.service.set_loop(3, "queue")
    await player.queue.put_wait(p_a)
    cog._skip_requested.add(3)
    await cog.on_wavelink_track_end(MagicMock(player=player, track=p_b, reason="finished"))
    assert player.current == p_a
    assert p_b in list(player.queue)

    # 4. Skip while paused works
    player.playing = False
    player.paused = True
    await view.skip_btn.callback(_make_inter(guild))
    assert player.skip_calls[-1] == {"force": True}

    # 5. 'replaced' track_end reason does NOT double-advance
    before_calls = len(player.play_calls)
    await cog.on_wavelink_track_end(MagicMock(player=player, track=p_a, reason="replaced"))
    assert len(player.play_calls) == before_calls


@pytest.mark.asyncio
async def test_pr8_live_updates_deleted_message_stop_and_finite_timeout() -> None:
    from tsukina.cogs.music.cog import PLAYER_VIEW_TIMEOUT, Music, MusicPlayerView

    cog = Music(MagicMock())
    guild = MagicMock(spec=discord.Guild, id=4)
    player = _FakeLavalinkPlayer(guild)
    guild.voice_client = player

    p_next = _FakePlayable(
        "Next Hit",
        "https://example.com/next",
        length_ms=215_000,
        author="Tsukina Artist",
        artwork="https://example.com/art.png",
    )
    msg = MagicMock(edit=AsyncMock())
    cog._player_messages[4] = msg

    # 1. Natural track start refreshes Now Playing without button click
    await cog.on_wavelink_track_start(MagicMock(player=player, track=p_next))
    msg.edit.assert_awaited_once()
    embed = msg.edit.call_args.kwargs["embed"]
    fresh_view = msg.edit.call_args.kwargs["view"]
    assert embed.url == "https://example.com/next"
    assert embed.thumbnail.url == "https://example.com/art.png"
    assert fresh_view.timeout == PLAYER_VIEW_TIMEOUT
    assert fresh_view.timeout is not None and fresh_view.timeout > 0

    # 2. Deleted player message handled gracefully without raising
    resp = MagicMock(status=404, reason="Not Found")
    msg.edit = AsyncMock(side_effect=discord.NotFound(resp, "Unknown Message"))
    await cog.on_wavelink_track_start(MagicMock(player=player, track=p_next))
    assert 4 not in cog._player_messages

    # 3. on_timeout disables controls and rejects future interactions clearly
    view = MusicPlayerView(cog, guild_id=4, timeout=1.0)
    view.message = MagicMock(edit=AsyncMock())
    await view.on_timeout()
    assert all(c.disabled for c in view.children)
    expired_inter = _make_inter(guild)
    assert await view.interaction_check(expired_inter) is False
    assert expired_inter.response.send_message.call_args.kwargs["embed"].title == "Player Expired"

    # 4. Stop disables all controls & clears state
    stop_view = MusicPlayerView(cog, guild_id=4)
    stop_inter = _make_inter(guild)
    await stop_view.stop_btn.callback(stop_inter)
    assert all(c.disabled for c in stop_view.children)
    assert player.stop_count == 1
    assert cog.service.get_state(4).current is None
    assert len(cog._get_lavalink_history(4)) == 0

    # 5. Disconnected player rejected clearly
    guild.voice_client = None
    disc_view = MusicPlayerView(cog, guild_id=4)
    disc_inter = _make_inter(guild)
    assert await disc_view.interaction_check(disc_inter) is False
    assert disc_inter.response.send_message.call_args.kwargs["embed"].title == "Player Disconnected"
