"""SIGTERM leaves voice without writing last-session.json.

Importing main.py constructs the bot and reads settings. These tests stub that
import surface, then call the real Vocard handler. They do not connect to Discord.
"""

import asyncio
import builtins
import io
import logging
import os
import signal
import sys
import tempfile
import types

from helpers import ROOT, detail, fail, ok

NAME = "SIGTERM Voice Leave"
DESCRIPTION = (
    "On SIGTERM, tear down each Player, disconnect any other voice client, "
    "and close the bot. A second signal is ignored, and last-session.json is not written."
)

_SESSION_NAME = "last-session.json"
_BLOCKED_NAMES = {"settings.json", ".env"}
_MISSING = object()


class _Guard:
    """Block token files and remember any last-session.json write or remove."""

    def __init__(self):
        self.writes: list[str] = []
        self.removes: list[str] = []
        self.blocked: list[str] = []
        self._open = builtins.open
        self._io_open = io.open
        self._remove = os.remove
        self._unlink = os.unlink

    def install(self) -> None:
        builtins.open = self._open_file
        io.open = self._open_file
        os.remove = self._remove_file
        os.unlink = self._remove_file

    def remove(self) -> None:
        builtins.open = self._open
        io.open = self._io_open
        os.remove = self._remove
        os.unlink = self._unlink

    def _open_file(self, file, mode="r", *args, **kwargs):
        name = os.path.basename(os.fspath(file))
        if name in _BLOCKED_NAMES:
            self.blocked.append(name)
            raise AssertionError(f"refusing to read {name}")

        mode_text = mode if isinstance(mode, str) else ""
        if name == _SESSION_NAME and any(flag in mode_text for flag in ("w", "a", "x", "+")):
            self.writes.append(os.fspath(file))
            return io.BytesIO() if "b" in mode_text else io.StringIO()

        return self._open(file, mode, *args, **kwargs)

    def _remove_file(self, path, *args, **kwargs):
        if os.path.basename(os.fspath(path)) == _SESSION_NAME:
            self.removes.append(os.fspath(path))
            return None
        return self._remove(path, *args, **kwargs)


class _Tasks:
    def __init__(self):
        self.tasks: list[asyncio.Task] = []
        self._orig = None

    def install(self) -> None:
        self._orig = asyncio.create_task

        def spy(coro, *args, **kwargs):
            task = self._orig(coro, *args, **kwargs)
            self.tasks.append(task)
            return task

        asyncio.create_task = spy

    def remove(self) -> None:
        if self._orig is not None:
            asyncio.create_task = self._orig
            self._orig = None


def _mod(name: str, previous: dict) -> types.ModuleType:
    previous[name] = sys.modules.get(name, _MISSING)
    module = types.ModuleType(name)
    module.__path__ = []
    module.__package__ = name
    sys.modules[name] = module
    if "." in name:
        parent, child = name.rsplit(".", 1)
        setattr(sys.modules[parent], child, module)
    return module


def _install_stubs(tmp: str) -> dict:
    previous: dict = {}

    discord = _mod("discord", previous)
    app = _mod("discord.app_commands", previous)
    _mod("discord.ext", previous)
    commands = _mod("discord.ext.commands", previous)
    errors = _mod("discord.errors", previous)
    aiohttp = _mod("aiohttp", previous)
    client_exceptions = _mod("aiohttp.client_exceptions", previous)
    update = _mod("update", previous)
    function = _mod("function", previous)
    voicelink = _mod("voicelink", previous)
    utils = _mod("voicelink.utils", previous)

    class Translator:
        pass

    class CommandTree:
        pass

    class Intents:
        def __init__(self):
            self.message_content = False
            self.members = False
            self.voice_states = False
            self.presences = False

        @classmethod
        def default(cls):
            return cls()

    class Activity:
        def __init__(self, *args, **kwargs):
            pass

    class ActivityType:
        listening = "listening"

    class Tree:
        async def set_translator(self, translator):
            return None

        async def sync(self):
            raise AssertionError("tree.sync")

    class Bot:
        def __init__(self, *args, **kwargs):
            self.tree = Tree()
            self.voice_clients = []

        async def load_extension(self, name):
            raise AssertionError(name)

        def run(self, *args, **kwargs):
            raise AssertionError("bot.run")

    class Player:
        pass

    class Config:
        def __init__(self, settings=None):
            self.token = None
            self.logging = {"file": {"enable": False}, "level": {}}
            self.mongodb_url = ""
            self.mongodb_name = ""
            self.version = "test-offline"
            self.ipc_client = {"enable": False}
            self.bot_prefix = None
            self.embed_color = 0
            self.invite_link = ""

    class LangHandler:
        _local_langs: dict = {}

        @staticmethod
        def init():
            return None

    class MongoDBHandler:
        @staticmethod
        async def init(*args, **kwargs):
            return None

        @staticmethod
        async def get_settings(*args, **kwargs):
            return {}

    class IPCClient:
        def __init__(self, *args, **kwargs):
            pass

        async def connect(self):
            return None

    class VoicelinkException(Exception):
        pass

    class ClientOSError(Exception):
        pass

    app.Translator = Translator
    app.CommandTree = CommandTree
    app.locale_str = type("locale_str", (), {})
    app.TranslationContext = type("TranslationContext", (), {})
    discord.Intents = Intents
    discord.Activity = Activity
    discord.ActivityType = ActivityType
    discord.Message = type("Message", (), {})
    discord.Interaction = type("Interaction", (), {})
    discord.Locale = type("Locale", (), {})
    discord.Embed = type("Embed", (), {})
    discord.InteractionType = types.SimpleNamespace(application_command=1)
    errors.NotFound = type("NotFound", (Exception,), {})
    commands.Bot = Bot
    commands.Context = type("Context", (), {})
    for name in (
        "CommandNotFound",
        "CommandOnCooldown",
        "MissingPermissions",
        "RangeError",
        "BadArgument",
        "MissingRequiredArgument",
        "MissingRequiredAttachment",
    ):
        setattr(commands, name, type(name, (Exception,), {}))

    client_exceptions.ClientOSError = ClientOSError
    update.__version__ = "test-offline"

    def check_version(*args, **kwargs):
        raise AssertionError("check_version")

    def dispatch_message(*args, **kwargs):
        raise AssertionError("dispatch_message")

    def open_json(path):
        return {}

    def update_json(*args, **kwargs):
        raise AssertionError("update_json")

    update.check_version = check_version
    utils.dispatch_message = dispatch_message
    logger = logging.getLogger("vocard.shutdown.test")
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    function.logger = logger
    function.ROOT_DIR = tmp
    function.open_json = open_json
    function.update_json = update_json
    voicelink.Config = Config
    voicelink.LangHandler = LangHandler
    voicelink.MongoDBHandler = MongoDBHandler
    voicelink.IPCClient = IPCClient
    voicelink.VoicelinkException = VoicelinkException
    voicelink.Player = Player

    return previous


def _restore_stubs(previous: dict) -> None:
    sys.modules.pop("main", None)
    for name, old in previous.items():
        if old is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old


def _load_main(previous: dict):
    if "main" in sys.modules:
        raise RuntimeError("main was already imported")
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    import main

    main.bot_config.version = main.update.__version__
    main.bot_config.ipc_client = {"enable": False}
    return main


def _session_paths(main) -> list[str]:
    return [os.path.join(root, _SESSION_NAME) for root in (ROOT, os.getcwd(), main.func.ROOT_DIR)]


def _snapshot(paths: list[str]) -> dict:
    found = {}
    for path in paths:
        if not os.path.exists(path):
            found[path] = None
            continue
        stat = os.stat(path)
        found[path] = (stat.st_mtime_ns, stat.st_size)
    return found


async def _install(bot):
    found = {}
    loop = asyncio.get_running_loop()
    original = loop.add_signal_handler

    def capture(sig, callback, *args):
        found["sig"] = sig
        found["callback"] = callback

    loop.add_signal_handler = capture
    try:
        await bot.setup_hook()
    finally:
        loop.add_signal_handler = original

    if found.get("sig") is not signal.SIGTERM or found.get("callback") != bot._request_shutdown:
        return None
    return found["callback"]


async def _prepare(main, clients, close):
    bot = main.Vocard()
    callback = await _install(bot)
    bot.voice_clients = list(clients)
    bot.close = close
    return bot, callback


async def _finish(callback):
    spy = _Tasks()
    spy.install()
    try:
        callback()
        if spy.tasks:
            await asyncio.wait_for(asyncio.gather(*spy.tasks), timeout=2)
        return spy
    finally:
        spy.remove()
        pending = [task for task in spy.tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def _case_player(main, guard) -> bool:
    order = []
    player = main.Player()

    async def teardown():
        order.append("teardown")

    async def close():
        order.append("close")

    player.teardown = teardown
    _bot, callback = await _prepare(main, [player], close)
    if callback is None:
        fail("setup_hook did not install the SIGTERM handler")
        return False

    await _finish(callback)
    if order != ["teardown", "close"]:
        fail("A player in voice was not torn down and then closed")
        detail(f"calls: {order}")
        return False

    ok("One player: teardown() then close()")
    return True


async def _case_second_signal(main, guard) -> bool:
    counts = {"teardown": 0, "close": 0}
    started = asyncio.Event()
    release = asyncio.Event()
    player = main.Player()

    async def teardown():
        counts["teardown"] += 1
        started.set()
        await release.wait()

    async def close():
        counts["close"] += 1

    player.teardown = teardown
    _bot, callback = await _prepare(main, [player], close)
    if callback is None:
        fail("setup_hook did not install the SIGTERM handler")
        return False

    spy = _Tasks()
    spy.install()
    try:
        callback()
        await asyncio.wait_for(started.wait(), timeout=2)
        if counts != {"teardown": 1, "close": 0} or len(spy.tasks) != 1:
            fail("The first SIGTERM did not start a single shutdown")
            detail(f"counts: {counts}, tasks: {len(spy.tasks)}")
            return False

        callback()
        await asyncio.sleep(0)
        if counts != {"teardown": 1, "close": 0} or len(spy.tasks) != 1:
            fail("A second SIGTERM called teardown or close again")
            detail(f"counts: {counts}, tasks: {len(spy.tasks)}")
            return False

        release.set()
        await asyncio.wait_for(spy.tasks[0], timeout=2)
        callback()
        await asyncio.sleep(0)
        if counts != {"teardown": 1, "close": 1} or len(spy.tasks) != 1:
            fail("Shutdown ran teardown or close more than once")
            detail(f"counts: {counts}, tasks: {len(spy.tasks)}")
            return False
    finally:
        release.set()
        spy.remove()
        pending = [task for task in spy.tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    ok("Second SIGTERM does not tear down or close again")
    return True


async def _case_no_session_file(main, guard) -> bool:
    paths = _session_paths(main)
    before = _snapshot(paths)
    writes = len(guard.writes)
    removes = len(guard.removes)
    done = []
    player = main.Player()

    async def teardown():
        done.append("teardown")

    async def close():
        done.append("close")

    player.teardown = teardown
    _bot, callback = await _prepare(main, [player], close)
    if callback is None:
        fail("setup_hook did not install the SIGTERM handler")
        return False

    await _finish(callback)
    if done != ["teardown", "close"]:
        fail("Shutdown did not finish, so the session file check did not run")
        detail(f"calls: {done}")
        return False
    if guard.writes[writes:] or guard.removes[removes:] or _snapshot(paths) != before:
        fail("Shutdown wrote or removed last-session.json")
        detail(f"writes: {guard.writes[writes:]}")
        detail(f"removes: {guard.removes[removes:]}")
        return False

    ok("Finished shutdown does not write last-session.json")
    return True


async def _case_other_client(main, guard) -> bool:
    order = []

    class OtherVoice:
        async def disconnect(self, *, force=False):
            order.append(("disconnect", force))

    async def close():
        order.append("close")

    _bot, callback = await _prepare(main, [OtherVoice()], close)
    if callback is None:
        fail("setup_hook did not install the SIGTERM handler")
        return False

    await _finish(callback)
    if order != [("disconnect", True), "close"]:
        fail("A non-player voice client was not disconnected with force=True")
        detail(f"calls: {order}")
        return False

    ok("Non-player voice client: disconnect(force=True) then close()")
    return True


async def _case_leave_failure(main, guard) -> bool:
    counts = {"good": 0, "close": 0}

    class Bad(main.Player):
        def __init__(self):
            self.guild = "guild-boom"

        async def teardown(self):
            raise RuntimeError("leave failed")

    class Good(main.Player):
        async def teardown(self):
            counts["good"] += 1

    async def close():
        counts["close"] += 1

    handler = logging.Handler()
    records = []
    handler.emit = records.append
    main.func.logger.addHandler(handler)
    try:
        _bot, callback = await _prepare(main, [Bad(), Good()], close)
        if callback is None:
            fail("setup_hook did not install the SIGTERM handler")
            return False
        await _finish(callback)
    finally:
        main.func.logger.removeHandler(handler)

    logged = [
        record for record in records
        if record.levelno >= logging.ERROR and record.exc_info and "guild-boom" in record.getMessage()
    ]
    if counts != {"good": 1, "close": 1} or not logged:
        fail("A failed leave skipped another client, skipped close, or was not logged")
        detail(f"counts: {counts}, error logs: {len(logged)}")
        return False

    ok("A failed leave is logged and the remaining client still closes")
    return True


async def _case_unsupported(main, guard) -> bool:
    bot = main.Vocard()
    loop = asyncio.get_running_loop()
    original_signal = loop.add_signal_handler
    original_init = main.MongoDBHandler.init
    continued = {"init": 0}

    def boom(sig, callback, *args):
        raise NotImplementedError("signals are unavailable")

    async def init(*args, **kwargs):
        continued["init"] += 1

    handler = logging.Handler()
    records = []
    handler.emit = records.append
    main.func.logger.addHandler(handler)
    main.MongoDBHandler.init = init
    loop.add_signal_handler = boom
    raised = False
    try:
        await bot.setup_hook()
    except NotImplementedError:
        raised = True
    finally:
        loop.add_signal_handler = original_signal
        main.MongoDBHandler.init = original_init
        main.func.logger.removeHandler(handler)

    warnings = [
        record for record in records
        if record.levelno == logging.WARNING and "SIGTERM" in record.getMessage()
    ]
    if raised or continued["init"] != 1 or not warnings:
        fail("NotImplementedError did not log a warning and continue startup")
        detail(f"raised: {raised}, init calls: {continued['init']}, warnings: {len(warnings)}")
        return False

    ok("Unsupported SIGTERM install logs a warning and startup continues")
    return True


async def _cases(main, guard) -> bool:
    checks = (
        _case_player,
        _case_second_signal,
        _case_no_session_file,
        _case_other_client,
        _case_leave_failure,
        _case_unsupported,
    )
    passed = True
    for check in checks:
        try:
            if not await check(main, guard):
                passed = False
        except Exception as exc:
            fail(f"{check.__name__} raised {type(exc).__name__}: {exc}")
            passed = False

    if guard.blocked:
        fail("A settings or env file was read")
        passed = False
    return passed


def run() -> bool:
    guard = _Guard()
    guard.install()
    tmp = tempfile.TemporaryDirectory(prefix="vocard-sigterm-")
    previous = {}
    try:
        os.makedirs(os.path.join(tmp.name, "cogs"))
        previous = _install_stubs(tmp.name)
        main = _load_main(previous)
        return asyncio.run(_cases(main, guard))
    except Exception as exc:
        fail(f"Could not load the SIGTERM handler: {type(exc).__name__}: {exc}")
        return False
    finally:
        guard.remove()
        _restore_stubs(previous)
        tmp.cleanup()
