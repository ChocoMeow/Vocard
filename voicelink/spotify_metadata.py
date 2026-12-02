"""MIT License

Copyright (c) 2023 - present Vocard Development

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from __future__ import annotations

import asyncio
import os
import re
import time

import aiohttp

from .config import Config

_ACCOUNTS_URL = "https://accounts.spotify.com/api/token"
_TRACKS_URL = "https://api.spotify.com/v1/tracks"
_TIMEOUT_SECONDS = 8
_TOKEN_SKEW_SECONDS = 60
_EXACT_ID = re.compile(r"^[0-9A-Za-z]{22}$")
_TRACK_ID = re.compile(r"track[:/]([0-9A-Za-z]{22})")

_cached_token: str | None = None
_cached_client_id: str | None = None
_cached_deadline: float = 0.0
_token_lock = asyncio.Lock()


def explicit_token(info) -> str:
    """Leading space plus ``[E]`` when the track is explicit, otherwise empty."""
    if isinstance(info, dict) and info.get("explicit") is True:
        return " [E]"
    return ""


def album_token(info) -> str:
    """Album name when one is stored, otherwise empty."""
    if not isinstance(info, dict):
        return ""
    name = info.get("albumName")
    if isinstance(name, str) and name.strip():
        return name
    return ""


def year_token(info) -> str:
    """`` (1969)`` when the album is also present, ``(1969)`` for a year alone."""
    year = _year_text(info)
    if not year:
        return ""
    if album_token(info):
        return f" ({year})"
    return f"({year})"


def format_search_row(index: int, length: str, title: str, info: dict | None) -> str:
    """Search row. ``[E]``, album, and year are appended only when present."""
    row = f"`{index}.` `[{length}]` **{title[:35]}**"
    row += explicit_token(info)
    album = album_token(info)
    if album:
        row += f" · {album}"
    year = _year_text(info)
    if year:
        row += f" ({year})"
    return row


def append_nowplaying(description: str, info: dict | None, album_line: str | None) -> str:
    """Add `` [E]`` after the closed title block, then the album line when given."""
    if explicit_token(info):
        description += " [E]"
    if album_line is not None:
        description += "\n" + album_line
    return description


def _year_text(info) -> str:
    if not isinstance(info, dict):
        return ""
    year = info.get("releaseYear")
    if isinstance(year, bool) or year is None:
        return ""
    if isinstance(year, int):
        text = str(year)
    elif isinstance(year, str):
        text = year.strip()
    else:
        return ""
    return text


def _clean_credential(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _credentials() -> tuple[str, str]:
    """Config fields, then SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET."""
    client_id = None
    client_secret = None
    try:
        config = Config()
    except Exception:
        config = None
    if config is not None:
        client_id = getattr(config, "spotify_client_id", None)
        client_secret = getattr(config, "spotify_client_secret", None)
    if not client_id:
        client_id = os.getenv("SPOTIFY_CLIENT_ID")
    if not client_secret:
        client_secret = os.getenv("SPOTIFY_CLIENT_SECRET")
    return _clean_credential(client_id), _clean_credential(client_secret)


def _is_spotify(track) -> bool:
    source = getattr(track, "source", None)
    if not isinstance(source, str):
        info = getattr(track, "info", None)
        if isinstance(info, dict):
            source = info.get("sourceName")
    return isinstance(source, str) and source.lower() == "spotify"


def _spotify_id(track) -> str | None:
    if not _is_spotify(track):
        return None
    identifier = getattr(track, "identifier", None)
    if isinstance(identifier, str) and _EXACT_ID.fullmatch(identifier):
        return identifier
    uri = getattr(track, "uri", None)
    for candidate in (identifier, uri):
        if not isinstance(candidate, str):
            continue
        match = _TRACK_ID.search(candidate)
        if match:
            return match.group(1)
    return None


def _needs_lookup(info: dict) -> bool:
    return not ("explicit" in info and "albumName" in info and "releaseYear" in info)


def _collect(tracks) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for track in tracks:
        try:
            spotify_id = _spotify_id(track)
            info = getattr(track, "info", None)
        except Exception:
            continue
        if not spotify_id or not isinstance(info, dict) or not _needs_lookup(info):
            continue
        grouped.setdefault(spotify_id, []).append(track)
    return grouped


def _release_year(release_date) -> str | None:
    if not isinstance(release_date, str) or len(release_date) < 4:
        return None
    year = release_date[:4]
    if len(year) == 4 and year.isascii() and year.isdigit():
        return year
    return None


def _fill(info: dict, payload: dict) -> None:
    if "explicit" not in info:
        explicit = payload.get("explicit")
        if isinstance(explicit, bool):
            info["explicit"] = explicit

    album = payload.get("album")
    if not isinstance(album, dict):
        return

    if "albumName" not in info:
        name = album.get("name")
        if isinstance(name, str) and name.strip():
            info["albumName"] = name

    if "releaseYear" not in info:
        year = _release_year(album.get("release_date"))
        if year is not None:
            info["releaseYear"] = year


def _apply(grouped: dict[str, list], payloads: dict[str, dict]) -> None:
    for spotify_id, payload in payloads.items():
        if not isinstance(payload, dict):
            continue
        for track in grouped.get(spotify_id, ()):
            info = getattr(track, "info", None)
            if isinstance(info, dict):
                _fill(info, payload)


def _token_fresh(now: float, client_id: str) -> bool:
    return bool(
        _cached_token
        and _cached_client_id == client_id
        and now < _cached_deadline - _TOKEN_SKEW_SECONDS
    )


def _expires_in(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str) and value.isdigit():
        seconds = float(value)
    else:
        return None
    if seconds <= 0:
        return None
    return seconds


async def _access_token(session, client_id: str, client_secret: str, timeout) -> str | None:
    global _cached_token, _cached_client_id, _cached_deadline

    now = time.monotonic()
    if _token_fresh(now, client_id):
        return _cached_token

    async with _token_lock:
        now = time.monotonic()
        if _token_fresh(now, client_id):
            return _cached_token
        try:
            async with session.post(
                _ACCOUNTS_URL,
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    return None
                body = await resp.json()
        except Exception:
            return None

        if not isinstance(body, dict):
            return None
        access = body.get("access_token")
        expires = _expires_in(body.get("expires_in"))
        if not isinstance(access, str) or not access or expires is None:
            return None
        _cached_token = access
        _cached_client_id = client_id
        _cached_deadline = time.monotonic() + expires
        return access


def _payloads_from_batch(ids: list[str], body) -> dict[str, dict]:
    if not isinstance(body, dict):
        return {}
    items = body.get("tracks")
    if not isinstance(items, list):
        return {}
    known = set(ids)
    payloads: dict[str, dict] = {}
    for spotify_id, item in zip(ids, items):
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id != spotify_id:
            if item_id in known:
                payloads[item_id] = item
            continue
        payloads[spotify_id] = item
    return payloads


async def _fetch_batch(session, ids: list[str], headers: dict, timeout):
    url = f"{_TRACKS_URL}?ids={','.join(ids)}"
    try:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            status = resp.status
            if status != 200:
                return status, None
            return status, await resp.json()
    except Exception:
        return None, None


async def _fetch_one(session, spotify_id: str, headers: dict, timeout) -> tuple[str, dict | None]:
    url = f"{_TRACKS_URL}/{spotify_id}"
    try:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                return spotify_id, None
            body = await resp.json()
    except Exception:
        return spotify_id, None
    if not isinstance(body, dict):
        return spotify_id, None
    body_id = body.get("id")
    if isinstance(body_id, str) and body_id != spotify_id:
        return spotify_id, None
    return spotify_id, body


async def _fetch(session, token: str, ids: list[str], timeout) -> dict[str, dict]:
    headers = {"Authorization": f"Bearer {token}"}
    status, body = await _fetch_batch(session, ids, headers, timeout)
    if status == 200:
        return _payloads_from_batch(ids, body)
    # The single-track endpoint is only used when the batch call returns 403.
    if status != 403:
        return {}
    fetched = await asyncio.gather(*[
        _fetch_one(session, spotify_id, headers, timeout)
        for spotify_id in ids
    ])
    return {
        spotify_id: payload
        for spotify_id, payload in fetched
        if isinstance(payload, dict)
    }


async def _enrich(tracks) -> None:
    client_id, client_secret = _credentials()
    if not client_id or not client_secret:
        return

    grouped = _collect(tracks)
    if not grouped:
        return

    # One budget for the token, the batch call, and the parallel per-id fallback.
    timeout = aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            token = await _access_token(session, client_id, client_secret, timeout)
            payloads = await _fetch(session, token, list(grouped), timeout) if token else {}
        _apply(grouped, payloads)


async def enrich_spotify_tracks(tracks) -> None:
    """Fill Spotify ``explicit``, ``albumName``, and ``releaseYear``. Never raises."""
    try:
        await _enrich(tracks)
    except asyncio.CancelledError:
        raise
    except Exception:
        return
