"""Spotify explicit, album, and year. No network."""

import asyncio
import copy
import importlib
import logging
import os
import re
import sys
import types
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

from helpers import detail, fail, ok

NAME = "Spotify Metadata"
DESCRIPTION = (
    "Fail-open Spotify lookup and the search, now-playing, and controller strings. "
    "A fake HTTP session covers missing credentials, a non-Spotify track, one batch "
    "for ten rows, a 403 that falls back to one request per id, a failed call, a "
    "timeout, and fields that are already present."
)

COME = "Come Together"
LONG = "This Title Is Longer Than Thirty Five Characters"
CUT = "This Title Is Longer Than Thirty Fi"
LENGTH = "3:42"
ALBUM = "Abbey Road"
YEAR = "1969"
NOW = "**Now Playing:**\n```{title}```"
ROW = "`1.` `[3:42]` **{title}**"
DOT = " \u00b7 "

_TOKEN_URL = "https://accounts.spotify.com/api/token"
_TRACKS = "https://api.spotify.com/v1/tracks"
_ID = re.compile(r"/tracks/([0-9A-Za-z]{22})$")
_ENV_KEYS = ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET")


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ensure_dotenv() -> None:
    if "dotenv" in sys.modules:
        return
    try:
        import dotenv  # noqa: F401
    except ModuleNotFoundError:
        dotenv = types.ModuleType("dotenv")
        dotenv.load_dotenv = lambda *args, **kwargs: False
        sys.modules["dotenv"] = dotenv


def _ensure_aiohttp():
    try:
        import aiohttp
        return aiohttp
    except ModuleNotFoundError:
        pass
    existing = sys.modules.get("aiohttp")
    if existing is not None and hasattr(existing, "ClientTimeout"):
        return existing

    aiohttp = types.ModuleType("aiohttp")

    class ClientTimeout:
        def __init__(self, *, total=None, **kwargs):
            self.total = total
            for key, value in kwargs.items():
                setattr(self, key, value)

    class ClientError(Exception):
        pass

    class ClientResponseError(ClientError):
        pass

    class ClientConnectionError(ClientError):
        pass

    class ServerTimeoutError(TimeoutError, ClientError):
        pass

    class ClientSession:
        def __init__(self, *args, **kwargs):
            raise AssertionError("HTTP client opened outside the fake session")

    aiohttp.ClientTimeout = ClientTimeout
    aiohttp.ClientError = ClientError
    aiohttp.ClientResponseError = ClientResponseError
    aiohttp.ClientConnectionError = ClientConnectionError
    aiohttp.ServerTimeoutError = ServerTimeoutError
    aiohttp.ClientSession = ClientSession
    sys.modules["aiohttp"] = aiohttp
    return aiohttp


def _load():
    root = _root()
    if root not in sys.path:
        sys.path.insert(0, root)
    _ensure_dotenv()
    _ensure_aiohttp()
    pkg = sys.modules.get("voicelink")
    if pkg is None:
        pkg = types.ModuleType("voicelink")
        pkg.__path__ = [os.path.join(root, "voicelink")]
        pkg.__package__ = "voicelink"
        sys.modules["voicelink"] = pkg
    try:
        config = importlib.import_module("voicelink.config")
    except Exception as exc:
        fail(f"could not import voicelink.config ({exc})")
        return None
    if not hasattr(pkg, "Config"):
        pkg.Config = config.Config
    try:
        return importlib.import_module("voicelink.spotify_metadata")
    except Exception as exc:
        fail(f"could not import voicelink.spotify_metadata ({exc})")
        detail(repr(exc))
        return None


def _expect(label: str, actual, expected) -> bool:
    if actual == expected:
        ok(label)
        return True
    fail(label)
    detail(f"expected: {expected!r}")
    detail(f"actual:   {actual!r}")
    return False


def _check(label: str, passed: bool, extra: str = "") -> bool:
    if passed:
        ok(label)
        return True
    fail(label)
    if extra:
        detail(extra)
    return False


class _Response:
    def __init__(self, status: int, payload):
        self.status = status
        self._payload = payload
        self.ok = status < 400
        self.headers = {}

    async def json(self, **kwargs):
        return self._payload

    async def text(self, **kwargs):
        import json
        return json.dumps(self._payload)

    def __await__(self):
        async def _self():
            return self
        return _self().__await__()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Raise:
    def __init__(self, exc: BaseException):
        self._exc = exc

    def __await__(self):
        async def _boom():
            raise self._exc
        return _boom().__await__()

    async def __aenter__(self):
        raise self._exc

    async def __aexit__(self, *args):
        return False


class _State:
    def __init__(self):
        self.mode = "ok"
        self.payloads = {}
        self.calls = []
        self.sessions = []
        self._saved = []

    def install(self, module) -> None:
        import aiohttp

        state = self

        def factory(*args, **kwargs):
            session = _Session(state)
            state.sessions.append((args, kwargs))
            return session

        targets = [aiohttp]
        module_http = getattr(module, "aiohttp", None)
        if module_http is not None and module_http is not aiohttp:
            targets.append(module_http)
        for target in targets:
            self._saved.append((target, "ClientSession", target.ClientSession))
            target.ClientSession = factory
        if hasattr(module, "ClientSession"):
            self._saved.append((module, "ClientSession", module.ClientSession))
            module.ClientSession = factory

    def restore(self) -> None:
        for obj, name, old in reversed(self._saved):
            setattr(obj, name, old)
        self._saved.clear()


class _Session:
    def __init__(self, state: _State):
        self._state = state

    def post(self, url, **kwargs):
        self._state.calls.append(("POST", str(url), kwargs))
        return _Response(200, {
            "access_token": "test-token",
            "token_type": "Bearer",
            "expires_in": 3600,
        })

    def get(self, url, **kwargs):
        url = str(url)
        self._state.calls.append(("GET", url, kwargs))
        if self._state.mode == "timeout":
            import aiohttp
            exc_type = getattr(aiohttp, "ServerTimeoutError", TimeoutError)
            return _Raise(exc_type("timed out"))
        kind, ids = _classify(url, kwargs)
        if self._state.mode == "fail":
            return _Response(500, {"error": {"status": 500, "message": "server"}})
        if kind == "batch":
            if self._state.mode == "forbidden":
                return _Response(403, {"error": {"status": 403, "message": "Forbidden"}})
            tracks = [self._state.payloads[track_id] for track_id in ids if track_id in self._state.payloads]
            return _Response(200, {"tracks": tracks})
        if kind == "one":
            payload = self._state.payloads.get(ids[0])
            if payload is None:
                return _Response(404, {"error": {"status": 404, "message": "not found"}})
            return _Response(200, payload)
        return _Response(404, {"error": {"status": 404, "message": "not found"}})

    def request(self, method, url, **kwargs):
        if str(method).upper() == "POST":
            return self.post(url, **kwargs)
        return self.get(url, **kwargs)

    async def close(self):
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def _id_list(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        found = []
        for item in value:
            found.extend(_id_list(item))
        return found
    return [part.strip() for part in unquote(str(value)).split(",") if part.strip()]


def _classify(url: str, kwargs: dict) -> tuple[str, list[str]]:
    params = kwargs.get("params") or {}
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    if "ids" in params:
        return "batch", _id_list(params["ids"])
    if "ids" in query:
        return "batch", _id_list(query["ids"])
    match = _ID.search(parsed.path)
    if match:
        return "one", [match.group(1)]
    return "other", []


def _split(calls) -> tuple[list[list[str]], list[str], list[str]]:
    batch, single, other = [], [], []
    for method, url, kwargs in calls:
        if method != "GET":
            continue
        if "api.spotify.com" not in url or "/v1/tracks" not in url:
            other.append(url)
            continue
        kind, ids = _classify(url, kwargs)
        if kind == "batch":
            batch.append(ids)
        elif kind == "one":
            single.extend(ids)
        else:
            other.append(url)
    return batch, single, other


def _posts(calls) -> list[str]:
    return [url for method, url, kwargs in calls if method == "POST"]


def _timeout_total(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    total = getattr(value, "total", None)
    if total is None:
        return None
    try:
        return float(total)
    except (TypeError, ValueError):
        return None


def _track(track_id: str, info: dict, source: str = "spotify"):
    info = dict(info)
    info.setdefault("title", COME)
    info.setdefault("identifier", track_id)
    info.setdefault("sourceName", source)
    return SimpleNamespace(
        source=source,
        identifier=track_id,
        uri=f"https://open.spotify.com/track/{track_id}",
        title=info["title"],
        info=info,
    )


def _spotify_id(index: int) -> str:
    return f"B{index:021d}"


def _payload(track_id: str, album: str, year: str, explicit: bool = True) -> dict:
    return {
        "id": track_id,
        "name": COME,
        "explicit": explicit,
        "album": {
            "name": album,
            "release_date": f"{year}-09-26",
            "release_date_precision": "day",
        },
    }


def _config_objects(module) -> list:
    found = []
    seen = set()
    config_mod = sys.modules.get("voicelink.config")
    classes = []
    if hasattr(module, "Config"):
        classes.append(module.Config)
    if config_mod is not None and hasattr(config_mod, "Config"):
        classes.append(config_mod.Config)
    for cls in classes:
        if not callable(cls):
            continue
        try:
            obj = cls()
        except Exception:
            continue
        if isinstance(obj, type) or id(obj) in seen:
            continue
        seen.add(id(obj))
        found.append(obj)
    return found


def _apply_creds(module, client_id: str, client_secret: str) -> None:
    os.environ["SPOTIFY_CLIENT_ID"] = client_id
    os.environ["SPOTIFY_CLIENT_SECRET"] = client_secret
    for obj in _config_objects(module):
        obj.spotify_client_id = client_id
        obj.spotify_client_secret = client_secret


def _clear_token_cache(module) -> None:
    """Drop a process-level Spotify token so each lookup case starts cold."""
    for name in ("_cached_token", "_cached_client_id", "_TOKEN", "_token"):
        if not hasattr(module, name):
            continue
        current = getattr(module, name)
        if current is None or isinstance(current, str):
            if not isinstance(current, str) or ("http" not in current and "/" not in current):
                setattr(module, name, None)
    for name in ("_cached_deadline", "_TOKEN_EXPIRES_AT", "_token_expires_at"):
        if isinstance(getattr(module, name, None), (int, float)):
            setattr(module, name, 0)


def _calls(label: str, calls) -> str:
    lines = [f"{method} {url}" for method, url, kwargs in calls]
    return label + (": " + ", ".join(lines) if lines else ": no requests")


async def _enrich(fn, tracks):
    try:
        await fn(tracks)
    except Exception as exc:
        return exc
    return None


def _check_tokens(module) -> bool:
    explicit_token = module.explicit_token
    album_token = module.album_token
    year_token = module.year_token
    passed = True
    cases = (
        ("explicit_token missing", explicit_token, {}, ""),
        ("explicit_token none value", explicit_token, {"explicit": None}, ""),
        ("explicit_token false", explicit_token, {"explicit": False}, ""),
        ("explicit_token true", explicit_token, {"explicit": True}, " [E]"),
        ("explicit_token no info", explicit_token, None, ""),
        ("album_token missing", album_token, {}, ""),
        ("album_token none value", album_token, {"albumName": None}, ""),
        ("album_token empty", album_token, {"albumName": ""}, ""),
        ("album_token name", album_token, {"albumName": ALBUM}, ALBUM),
        ("album_token no info", album_token, None, ""),
        ("year_token missing", year_token, {}, ""),
        ("year_token year only", year_token, {"releaseYear": YEAR}, f"({YEAR})"),
        ("year_token album only", year_token, {"albumName": ALBUM}, ""),
        ("year_token empty album", year_token, {"albumName": "", "releaseYear": YEAR}, f"({YEAR})"),
        ("year_token none album", year_token, {"albumName": None, "releaseYear": YEAR}, f"({YEAR})"),
        ("year_token album and year", year_token, {"albumName": ALBUM, "releaseYear": YEAR}, f" ({YEAR})"),
        ("year_token empty year", year_token, {"albumName": ALBUM, "releaseYear": ""}, ""),
        ("year_token no info", year_token, None, ""),
    )
    print("Checking tokens...")
    for label, fn, info, expected in cases:
        try:
            actual = fn(info)
        except Exception as exc:
            passed = False
            fail(label)
            detail(repr(exc))
            continue
        passed = _expect(label, actual, expected) and passed
        if actual == "None" or not isinstance(actual, str):
            passed = False
            fail(f"{label} returned {actual!r}")
    return passed


def _check_search(module) -> bool:
    format_search_row = module.format_search_row
    print("Checking search rows...")
    if LONG[:35] != CUT:
        fail("long-title fixture is not the 35-character cut")
        return False

    base = ROW.format(title=COME)
    omitted = (
        None,
        {},
        {"explicit": False},
        {"albumName": ""},
        {"releaseYear": ""},
        {"explicit": False, "albumName": "", "releaseYear": ""},
        {"explicit": None, "albumName": None, "releaseYear": None},
    )
    rows = (
        ("Come Together plain", COME, None, base),
        ("Come Together explicit false", COME, {"explicit": False}, base),
        ("Come Together [E]", COME, {"explicit": True}, base + " [E]"),
        ("Come Together album", COME, {"albumName": ALBUM}, base + f"{DOT}{ALBUM}"),
        ("Come Together year", COME, {"releaseYear": YEAR}, base + f" ({YEAR})"),
        ("Come Together [E] album", COME, {"explicit": True, "albumName": ALBUM}, base + f" [E]{DOT}{ALBUM}"),
        ("Come Together [E] year", COME, {"explicit": True, "releaseYear": YEAR}, base + f" [E] ({YEAR})"),
        ("Come Together album year", COME, {"albumName": ALBUM, "releaseYear": YEAR}, base + f"{DOT}{ALBUM} ({YEAR})"),
        (
            "Come Together [E] album year",
            COME,
            {"explicit": True, "albumName": ALBUM, "releaseYear": YEAR},
            base + f" [E]{DOT}{ALBUM} ({YEAR})",
        ),
        (
            "long title cut with [E] outside the bold title",
            LONG,
            {"explicit": True, "albumName": ALBUM, "releaseYear": YEAR},
            ROW.format(title=CUT) + f" [E]{DOT}{ALBUM} ({YEAR})",
        ),
    )
    # The plan's rows, written out so a spacing change cannot hide in the builder.
    plan = {
        "Come Together plain": "`1.` `[3:42]` **Come Together**",
        "Come Together [E]": "`1.` `[3:42]` **Come Together** [E]",
        "Come Together album": "`1.` `[3:42]` **Come Together** \u00b7 Abbey Road",
        "Come Together year": "`1.` `[3:42]` **Come Together** (1969)",
        "Come Together [E] album": "`1.` `[3:42]` **Come Together** [E] \u00b7 Abbey Road",
        "Come Together [E] year": "`1.` `[3:42]` **Come Together** [E] (1969)",
        "Come Together album year": "`1.` `[3:42]` **Come Together** \u00b7 Abbey Road (1969)",
        "Come Together [E] album year": "`1.` `[3:42]` **Come Together** [E] \u00b7 Abbey Road (1969)",
        "long title cut with [E] outside the bold title": (
            "`1.` `[3:42]` **This Title Is Longer Than Thirty Fi** [E] \u00b7 Abbey Road (1969)"
        ),
    }
    passed = True
    for label, title, info, expected in rows:
        if label in plan and expected != plan[label]:
            passed = False
            fail(f"fixture drifted from the plan: {label}")
            detail(repr(expected))
            continue
        try:
            actual = format_search_row(1, LENGTH, title, info)
        except Exception as exc:
            passed = False
            fail(label)
            detail(repr(exc))
            continue
        passed = _expect(label, actual, expected) and passed
        if actual == "None" or "None" in str(actual):
            passed = False
            fail(f"{label} contains the string None")

    for info in omitted:
        try:
            actual = format_search_row(1, LENGTH, COME, info)
        except Exception as exc:
            passed = False
            fail("omitted search facts")
            detail(repr(exc))
            continue
        if actual != base:
            passed = False
            fail("omitted search facts add characters")
            detail(f"info: {info!r}")
            detail(f"extra: {actual[len(base):]!r}" if actual.startswith(base) else f"actual: {actual!r}")
    if passed:
        ok("omitted search facts add no characters")

    try:
        long_row = format_search_row(
            1, LENGTH, LONG, {"explicit": True, "albumName": ALBUM, "releaseYear": YEAR}
        )
    except Exception as exc:
        fail("long title structure")
        detail(repr(exc))
        return False
    bold = re.search(r"\*\*(.+?)\*\*", long_row)
    outside = bool(bold) and len(bold.group(1)) == 35 and bold.end() < long_row.index("[E]")
    passed = _check(
        "35-character cut keeps [E] outside the bold title",
        outside and LONG not in long_row and CUT in long_row,
        long_row,
    ) and passed
    return passed


def _check_nowplaying(module) -> bool:
    append_nowplaying = module.append_nowplaying
    print("Checking now playing...")
    plain = NOW.format(title=COME)
    marked = plain + " [E]"
    album_line = f"**Album:** {ALBUM}"
    album_year = f"**Album:** {ALBUM} ({YEAR})"
    long_plain = NOW.format(title=LONG)
    cases = (
        ("now playing plain", plain, {"explicit": False}, None, plain),
        ("now playing [E] after the title code block", plain, {"explicit": True}, None, marked),
        ("now playing year without an album adds no line", plain, {"explicit": False, "releaseYear": YEAR}, None, plain),
        (
            "now playing [E] and a year without an album adds no line",
            plain,
            {"explicit": True, "releaseYear": YEAR, "albumName": ""},
            None,
            marked,
        ),
        ("now playing album line", plain, {"explicit": False, "albumName": ALBUM}, album_line, plain + "\n" + album_line),
        (
            "now playing [E] and album year line",
            plain,
            {"explicit": True, "albumName": ALBUM, "releaseYear": YEAR},
            album_year,
            marked + "\n" + album_year,
        ),
        (
            "now playing does not invent an album line",
            plain,
            {"explicit": False, "albumName": ALBUM, "releaseYear": YEAR},
            None,
            plain,
        ),
        (
            "now playing long title is not cut",
            long_plain,
            {"explicit": True, "albumName": ALBUM, "releaseYear": YEAR},
            album_year,
            long_plain + " [E]\n" + album_year,
        ),
    )
    passed = True
    for label, description, info, album, expected in cases:
        try:
            actual = append_nowplaying(description, info, album)
        except Exception as exc:
            passed = False
            fail(label)
            detail(repr(exc))
            continue
        passed = _expect(label, actual, expected) and passed
        if "None" in str(actual):
            passed = False
            fail(f"{label} contains the string None")
    return passed


async def _check_lookup(module) -> bool:
    enrich = module.enrich_spotify_tracks
    state = _State()
    state.install(module)
    _clear_token_cache(module)
    env_was = {key: os.environ.get(key) for key in _ENV_KEYS}
    configs = _config_objects(module)
    saved_creds = [
        (
            obj,
            hasattr(obj, "spotify_client_id"),
            getattr(obj, "spotify_client_id", None),
            hasattr(obj, "spotify_client_secret"),
            getattr(obj, "spotify_client_secret", None),
        )
        for obj in configs
    ]
    print("Checking lookup...")
    passed = True
    try:
        passed = await _no_credentials(module, enrich, state) and passed
        _apply_creds(module, "client-id", "client-secret")
        passed = await _non_spotify(enrich, state) and passed
        passed = await _present_skip(enrich, state) and passed
        passed = await _ten_success(enrich, state) and passed
        passed = await _token_reuse(enrich, state) and passed
        passed = await _ten_forbidden(enrich, state) and passed
        passed = await _keep_present(enrich, state) and passed
        passed = await _failed_call(enrich, state) and passed
        passed = await _timeout(enrich, state) and passed
        passed = _session_timeouts(state) and passed
        _apply_creds(module, "", "")
        passed = await _no_credentials(module, enrich, state, cached=True) and passed
    finally:
        state.restore()
        for obj, had_id, old_id, had_secret, old_secret in saved_creds:
            if had_id:
                obj.spotify_client_id = old_id
            elif hasattr(obj, "spotify_client_id"):
                delattr(obj, "spotify_client_id")
            if had_secret:
                obj.spotify_client_secret = old_secret
            elif hasattr(obj, "spotify_client_secret"):
                delattr(obj, "spotify_client_secret")
        for key, value in env_was.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return passed


async def _no_credentials(module, enrich, state: _State, cached: bool = False) -> bool:
    passed = True
    pairs = (("", ""), ("", "client-secret"), ("client-id", ""))
    if cached:
        pairs = (("", ""),)
    for client_id, client_secret in pairs:
        _apply_creds(module, client_id, client_secret)
        label = "cached token still opens no HTTP client" if cached else (
            "no client id or secret" if not client_id and not client_secret
            else "missing client id" if not client_id
            else "missing client secret"
        )
        track = _track(_spotify_id(80), {"title": COME})
        before = copy.deepcopy(track.info)
        sessions = len(state.sessions)
        calls = len(state.calls)
        exc = await _enrich(enrich, [track])
        if exc is not None:
            passed = False
            fail(label)
            detail(repr(exc))
            continue
        same = track.info == before
        quiet = len(state.sessions) == sessions and len(state.calls) == calls
        passed = _check(
            f"{label}: info unchanged and no HTTP client",
            same and quiet,
            _calls("requests", state.calls[calls:]) if not quiet else f"info: {track.info!r}",
        ) and passed
    return passed


async def _non_spotify(enrich, state: _State) -> bool:
    track = _track("dQw4w9WgXcQ", {"title": "Video"}, source="youtube")
    track.uri = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    before = copy.deepcopy(track.info)
    calls = len(state.calls)
    exc = await _enrich(enrich, [track])
    if exc is not None:
        fail("non-Spotify track")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    return _check(
        "non-Spotify track: no HTTP call and info unchanged",
        track.info == before and delta == [],
        _calls("requests", delta) if delta else f"info: {track.info!r}",
    )


async def _present_skip(enrich, state: _State) -> bool:
    track_id = _spotify_id(70)
    state.payloads[track_id] = _payload(track_id, "CHANGED", "2001", explicit=True)
    state.mode = "ok"
    info = {
        "title": COME,
        "explicit": False,
        "albumName": ALBUM,
        "releaseYear": YEAR,
    }
    track = _track(track_id, info)
    before = copy.deepcopy(track.info)
    calls = len(state.calls)
    sessions = len(state.sessions)
    exc = await _enrich(enrich, [track])
    if exc is not None:
        fail("present explicit false")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    return _check(
        "present keys, including explicit false, skip the call",
        track.info == before and delta == [] and len(state.sessions) == sessions,
        _calls("requests", delta) if delta else f"info: {track.info!r}",
    )


async def _ten_success(enrich, state: _State) -> bool:
    state.mode = "ok"
    tracks = []
    ids = []
    for index in range(10):
        track_id = _spotify_id(index)
        ids.append(track_id)
        album = f"Album {index}"
        year = str(1969 + index)
        state.payloads[track_id] = _payload(track_id, album, year, explicit=True)
        tracks.append(_track(track_id, {"title": COME}))
    calls = len(state.calls)
    sessions = len(state.sessions)
    posts = len(_posts(state.calls))
    exc = await _enrich(enrich, tracks)
    if exc is not None:
        fail("ten Spotify rows")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    batch, single, other = _split(delta)
    new_posts = _posts(delta)
    filled = all(
        track.info.get("explicit") is True
        and track.info.get("albumName") == f"Album {index}"
        and str(track.info.get("releaseYear")) == str(1969 + index)
        and track.info.get("title") == COME
        for index, track in enumerate(tracks)
    )
    one_batch = (
        len(batch) == 1
        and set(batch[0]) == set(ids)
        and len(batch[0]) == len(ids)
        and single == []
        and other == []
        and len(new_posts) == 1
        and _TOKEN_URL in new_posts[0]
        and len(state.sessions) == sessions + 1
    )
    return _check(
        "ten Spotify rows: one batch request",
        filled and one_batch and posts + 1 == len(_posts(state.calls)),
        _calls("requests", delta),
    )


async def _token_reuse(enrich, state: _State) -> bool:
    track_id = _spotify_id(50)
    state.mode = "ok"
    state.payloads[track_id] = _payload(track_id, ALBUM, YEAR, explicit=True)
    track = _track(track_id, {"title": COME})
    calls = len(state.calls)
    exc = await _enrich(enrich, [track])
    if exc is not None:
        fail("token reuse")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    batch, single, other = _split(delta)
    reused = _posts(delta) == [] and len(batch) == 1 and single == [] and other == []
    filled = (
        track.info.get("explicit") is True
        and track.info.get("albumName") == ALBUM
        and str(track.info.get("releaseYear")) == YEAR
    )
    return _check(
        "a later lookup reuses the access token and sends one batch",
        reused and filled,
        _calls("requests", delta),
    )


async def _ten_forbidden(enrich, state: _State) -> bool:
    state.mode = "forbidden"
    tracks = []
    ids = []
    for index in range(10):
        track_id = _spotify_id(20 + index)
        ids.append(track_id)
        album = f"Album {index}"
        year = str(1969 + index)
        state.payloads[track_id] = _payload(track_id, album, year, explicit=True)
        tracks.append(_track(track_id, {"title": COME}))
    calls = len(state.calls)
    sessions = len(state.sessions)
    exc = await _enrich(enrich, tracks)
    if exc is not None:
        fail("batch 403")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    batch, single, other = _split(delta)
    filled = all(
        track.info.get("explicit") is True
        and track.info.get("albumName") == f"Album {index}"
        and str(track.info.get("releaseYear")) == str(1969 + index)
        for index, track in enumerate(tracks)
    )
    once = (
        len(batch) == 1
        and set(batch[0]) == set(ids)
        and len(batch[0]) == len(ids)
        and set(single) == set(ids)
        and len(single) == len(ids)
        and other == []
        and _posts(delta) == []
        and len(state.sessions) == sessions + 1
    )
    passed = _check(
        "batch 403 then one request per id and no further request",
        filled and once,
        _calls("requests", delta),
    )
    calls = len(state.calls)
    sessions = len(state.sessions)
    exc = await _enrich(enrich, tracks)
    if exc is not None:
        fail("second enrich")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    passed = _check(
        "second enrich of the same tracks makes no further HTTP call",
        delta == [] and len(state.sessions) == sessions,
        _calls("requests", delta),
    ) and passed
    return passed


async def _keep_present(enrich, state: _State) -> bool:
    track_id = _spotify_id(60)
    state.mode = "ok"
    state.payloads[track_id] = _payload(track_id, "Abbey Road", "1977", explicit=True)
    info = {"title": COME, "explicit": False, "albumName": "Please Please Me"}
    track = _track(track_id, info)
    calls = len(state.calls)
    exc = await _enrich(enrich, [track])
    if exc is not None:
        fail("present keys")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    batch, single, other = _split(delta)
    kept = (
        track.info.get("explicit") is False
        and track.info.get("albumName") == "Please Please Me"
        and str(track.info.get("releaseYear")) == "1977"
        and track.info.get("title") == COME
        and len(batch) == 1
        and single == []
        and other == []
    )
    return _check(
        "present explicit false and album are not overwritten",
        kept,
        _calls("requests", delta) + f" info={track.info!r}",
    )


async def _failed_call(enrich, state: _State) -> bool:
    track_id = _spotify_id(61)
    state.mode = "fail"
    state.payloads[track_id] = _payload(track_id, ALBUM, YEAR, explicit=True)
    track = _track(track_id, {"title": COME})
    before = copy.deepcopy(track.info)
    calls = len(state.calls)
    exc = await _enrich(enrich, [track])
    if exc is not None:
        fail("failed call")
        detail(repr(exc))
        return False
    delta = state.calls[calls:]
    batch, single, other = _split(delta)
    quiet = track.info == before and len(batch) == 1 and single == [] and other == []
    return _check(
        "failed call leaves info unchanged and does not fall back per id",
        quiet,
        _calls("requests", delta) + f" info={track.info!r}",
    )


async def _timeout(enrich, state: _State) -> bool:
    track_id = _spotify_id(62)
    state.mode = "timeout"
    state.payloads[track_id] = _payload(track_id, ALBUM, YEAR, explicit=True)
    track = _track(track_id, {"title": COME})
    before = copy.deepcopy(track.info)
    calls = len(state.calls)
    exc = await _enrich(enrich, [track])
    delta = state.calls[calls:]
    batch, single, other = _split(delta)
    attempted = len(batch) + len(single) + len(other) >= 1
    return _check(
        "timeout leaves info unchanged",
        exc is None and track.info == before and attempted,
        repr(exc) if exc is not None else _calls("requests", delta) + f" info={track.info!r}",
    )


def _session_timeouts(state: _State) -> bool:
    if not state.sessions:
        fail("lookup did not open an HTTP client")
        return False
    totals = []
    for args, kwargs in state.sessions:
        timeout = kwargs.get("timeout")
        if timeout is None:
            for arg in args:
                if _timeout_total(arg) is not None:
                    timeout = arg
                    break
        totals.append(_timeout_total(timeout))
    return _check(
        "lookup sessions use one 8 second timeout",
        totals != [] and all(total == 8.0 for total in totals),
        f"totals: {totals!r}",
    )


def _require(module) -> bool:
    names = (
        "enrich_spotify_tracks",
        "format_search_row",
        "append_nowplaying",
        "explicit_token",
        "album_token",
        "year_token",
    )
    missing = [name for name in names if not callable(getattr(module, name, None))]
    if missing:
        fail("spotify_metadata is missing " + ", ".join(missing))
        return False
    return True


def run() -> bool:
    module = _load()
    if module is None or not _require(module):
        return False
    logging.disable(logging.CRITICAL)
    try:
        passed = _check_tokens(module)
        passed = _check_search(module) and passed
        passed = _check_nowplaying(module) and passed
        passed = asyncio.run(_check_lookup(module)) and passed
    finally:
        logging.disable(logging.NOTSET)
    return passed
