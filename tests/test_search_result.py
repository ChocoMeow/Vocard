"""Search result line: title length, artist, and a missing artist."""

import ast
import builtins
from pathlib import Path

NAME = "Search Result Line"
DESCRIPTION = (
    "A title past 60 characters is cut to 60 inside the bold markers and ends with '...'. "
    "The length and artist stay on the line, which starts with '1. '. "
    "An empty author omits the em dash."
)

LENGTH = "3:05"
ARTIST = "Neko Case"
_FUNCTIONS = ("truncate_string", "format_search_result")


def _bold_title(line: str) -> str:
    """Return the text between the bold markers. The 60-character limit applies to that text."""
    start = line.find("**")
    end = line.find("**", start + 2)
    if start < 0 or end < 0:
        return ""
    return line[start + 2:end]


def _parameters(func: ast.FunctionDef) -> set[str]:
    names = {arg.arg for arg in (*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs)}
    if func.args.vararg is not None:
        names.add(func.args.vararg.arg)
    if func.args.kwarg is not None:
        names.add(func.args.kwarg.arg)
    return names


def _locals_in_body(func: ast.FunctionDef) -> set[str]:
    local = _parameters(func)
    declared_global: set[str] = set()

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.Global):
            declared_global.update(node.names)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local.add(node.name)
            return
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            local.add(node.id)
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    for statement in func.body:
        walk(statement)
    return local - declared_global


def _body_globals(func: ast.FunctionDef) -> list[str]:
    """Names the function body loads that are not locals of this function."""
    local = _locals_in_body(func)
    found: list[str] = []
    seen: set[str] = set()

    def walk(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for name in _body_globals(node):
                if name not in local and name not in seen:
                    seen.add(name)
                    found.append(name)
            return
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in local and node.id not in seen:
                seen.add(node.id)
                found.append(node.id)
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    for statement in func.body:
        walk(statement)
    return found


def _signature_builtins(func: ast.FunctionDef) -> list[str]:
    """Builtins the def line evaluates. They are not loads in the function body."""
    nodes: list[ast.AST] = []
    if func.returns is not None:
        nodes.append(func.returns)
    arguments = (*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs)
    if func.args.vararg is not None:
        arguments = (*arguments, func.args.vararg)
    if func.args.kwarg is not None:
        arguments = (*arguments, func.args.kwarg)
    for arg in arguments:
        if arg.annotation is not None:
            nodes.append(arg.annotation)
    for default in (*func.args.defaults, *func.args.kw_defaults):
        if default is not None:
            nodes.append(default)

    names: list[str] = []
    available = vars(builtins)
    for node in nodes:
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                if child.id in available and child.id not in names:
                    names.append(child.id)
    return names


def _load_functions() -> dict | None:
    utils_path = Path(__file__).resolve().parent.parent / "voicelink" / "utils.py"
    source = utils_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(utils_path))
    found: dict[str, ast.FunctionDef] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _FUNCTIONS:
            found[node.name] = node
    for name in _FUNCTIONS:
        if name not in found:
            print(name)
            return None

    needed: list[str] = []
    available = vars(builtins)
    for func_name in _FUNCTIONS:
        for name in _body_globals(found[func_name]):
            if name in _FUNCTIONS:
                continue
            if name in available:
                if name not in needed:
                    needed.append(name)
                continue
            print(name)
            return None
        for name in _signature_builtins(found[func_name]):
            if name not in needed:
                needed.append(name)

    namespace = {"__builtins__": {name: getattr(builtins, name) for name in needed}}
    module = ast.Module(body=[found[name] for name in _FUNCTIONS], type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(utils_path), "exec"), namespace)
    return namespace


def run() -> bool:
    namespace = _load_functions()
    if namespace is None:
        return False
    format_search_result = namespace["format_search_result"]

    title = "A" * 61
    line = format_search_result(1, title, LENGTH, ARTIST)
    shown = _bold_title(line)
    expected = title[:57] + "..."
    passed = True

    if shown != expected or len(shown) != 60 or not shown.endswith("..."):
        passed = False
        print("[FAIL] bold title is not 60 characters ending with '...'")
        print(f"  got {shown!r} ({len(shown)} characters)")
    else:
        print(
            "[PASS] a title longer than 60 characters is 60 characters "
            "inside the bold markers and ends with '...'"
        )

    if not (line.startswith("1. ") and LENGTH in line and ARTIST in line):
        passed = False
        print("[FAIL] line is missing the '1. ' prefix, the length, or the artist")
        print(f"  {line!r}")
    else:
        print(
            f"[PASS] the line starts with '1. ' and includes the length {LENGTH} and the artist"
        )

    missing = format_search_result(1, "Short Title", LENGTH, "")
    if "—" in missing:
        passed = False
        print("[FAIL] empty author still includes an em dash")
        print(f"  {missing!r}")
    else:
        print("[PASS] an empty author produces no em dash (—)")

    return passed
