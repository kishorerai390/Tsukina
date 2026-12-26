"""Official Spotify Web API client for playlist metadata import."""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp

_PLAYLIST_URL_RE = re.compile(
    r"^(?:https?://open\.spotify\.com/(?:intl-[a-z]{2}/)?playlist/|spotify:playlist:)([A-Za-z0-9]{10,64})(?:[/?#].*)?$"
)


class SpotifyError(RuntimeError):
    """Sanitized Spotify API error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class SpotifyTrackItem:
    title: str
    artist: str
    album: str
    duration_ms: int
    is_local: bool = False
    is_playable: bool = True
    spotify_id: str | None = None


@dataclass(slots=True)
class SpotifyPlaylist:
    playlist_id: str
    name: str
    owner: str
    url: str
    cover_url: str | None
    total_tracks: int
    items: list[SpotifyTrackItem] = field(default_factory=list)


def extract_playlist_id(url: str) -> str | None:
    """Validate a Spotify playlist URL/URI and return its playlist ID."""
    if not isinstance(url, str):
        return None
    match = _PLAYLIST_URL_RE.match(url.strip())
    return match.group(1) if match else None


class SpotifyService:
    """Async Spotify Web API client using Client Credentials OAuth."""

    TOKEN_URL = "https://accounts.spotify.com/api/token"
    API_BASE = "https://api.spotify.com/v1"

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        max_retries: int = 2,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._max_retries = max_retries
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def _credentials(self) -> tuple[str, str]:
        cid = (self._client_id or os.getenv("SPOTIFY_CLIENT_ID", "")).strip()
        csec = (self._client_secret or os.getenv("SPOTIFY_CLIENT_SECRET", "")).strip()
        if not cid or not csec:
            raise SpotifyError("Spotify API credentials are not configured.", status_code=401)
        return cid, csec

    async def _get_access_token(self, session: aiohttp.ClientSession) -> str:
        now = time.monotonic()
        if self._access_token and now < self._token_expires_at - 30:
            return self._access_token

        cid, csec = self._credentials()
        try:
            async with session.post(
                self.TOKEN_URL,
                data={"grant_type": "client_credentials"},
                auth=aiohttp.BasicAuth(cid, csec),
            ) as resp:
                if resp.status in (401, 403):
                    raise SpotifyError("Spotify OAuth authentication failed.", status_code=resp.status)
                if resp.status >= 400:
                    raise SpotifyError(f"Spotify OAuth error (HTTP {resp.status}).", status_code=resp.status)
                data = await resp.json()
        except SpotifyError:
            raise
        except Exception as exc:
            raise SpotifyError(f"Spotify OAuth network error: {type(exc).__name__}") from exc

        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise SpotifyError("Spotify OAuth returned no access token.", status_code=401)
        expires_in = int(data.get("expires_in", 3600))
        self._access_token = token
        self._token_expires_at = now + max(60, expires_in)
        return token

    async def _request_json(self, session: aiohttp.ClientSession, url: str, token: str) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"}
        for attempt in range(self._max_retries + 1):
            try:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 429:
                        if attempt >= self._max_retries:
                            raise SpotifyError("Spotify rate limit exceeded.", status_code=429)
                        retry_after = float(resp.headers.get("Retry-After", "1"))
                        await asyncio.sleep(min(max(retry_after, 0.1), 10.0))
                        continue
                    if resp.status == 401:
                        raise SpotifyError("Spotify token expired or unauthorized.", status_code=401)
                    if resp.status == 403:
                        raise SpotifyError("Spotify playlist is private or forbidden.", status_code=403)
                    if resp.status == 404:
                        raise SpotifyError("Spotify playlist not found.", status_code=404)
                    if resp.status >= 400:
                        raise SpotifyError(f"Spotify API error (HTTP {resp.status}).", status_code=resp.status)
                    return await resp.json()
            except SpotifyError:
                raise
            except Exception as exc:
                raise SpotifyError(f"Spotify network error: {type(exc).__name__}") from exc
        raise SpotifyError("Spotify request failed after retries.")

    async def fetch_playlist(
        self,
        playlist_id: str,
        session: aiohttp.ClientSession | None = None,
    ) -> SpotifyPlaylist:
        owns_session = session is None
        if session is None:
            session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        try:
            token = await self._get_access_token(session)
            meta_url = f"{self.API_BASE}/playlists/{playlist_id}?fields=id,name,owner(display_name),images,external_urls,tracks(total)"
            meta = await self._request_json(session, meta_url, token)

            images = meta.get("images") or []
            cover_url = images[0].get("url") if images and isinstance(images[0], dict) else None
            owner = (meta.get("owner") or {}).get("display_name") or "Spotify User"
            ext_url = (meta.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/playlist/{playlist_id}"
            total_tracks = int((meta.get("tracks") or {}).get("total", 0))

            items: list[SpotifyTrackItem] = []
            next_url: str | None = f"{self.API_BASE}/playlists/{playlist_id}/items?limit=100"
            while next_url:
                page = await self._request_json(session, next_url, token)
                for entry in page.get("items") or []:
                    if not isinstance(entry, dict):
                        continue
                    track_obj = entry.get("track") or entry.get("item")
                    if not isinstance(track_obj, dict):
                        continue
                    title = str(track_obj.get("name") or "").strip()
                    artists = track_obj.get("artists") or []
                    artist_names = ", ".join(
                        str(a.get("name")) for a in artists if isinstance(a, dict) and a.get("name")
                    )
                    album = str((track_obj.get("album") or {}).get("name") or "")
                    duration_ms = int(track_obj.get("duration_ms") or 0)
                    is_local = bool(entry.get("is_local") or track_obj.get("is_local"))
                    is_playable = track_obj.get("is_playable", True) is not False
                    items.append(
                        SpotifyTrackItem(
                            title=title,
                            artist=artist_names,
                            album=album,
                            duration_ms=duration_ms,
                            is_local=is_local,
                            is_playable=is_playable,
                            spotify_id=track_obj.get("id"),
                        )
                    )
                next_url = page.get("next")

            return SpotifyPlaylist(
                playlist_id=playlist_id,
                name=str(meta.get("name") or "Spotify Playlist"),
                owner=str(owner),
                url=str(ext_url),
                cover_url=cover_url,
                total_tracks=total_tracks or len(items),
                items=items,
            )
        finally:
            if owns_session:
                await session.close()
