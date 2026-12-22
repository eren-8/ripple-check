"""Link a failure to the change in the library that most likely caused it.

Compare the two wheels symbol by symbol, then look for the changed symbols in
the error message and the traceback. This is a hint, so it says how it knows.
"""

import ast
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Change:
    kind: str  # "removed", "changed" or "added"
    file: str
    symbol: str
    line: int
    end: int

    @property
    def short(self) -> str:
        return self.symbol.rsplit(".", 1)[-1]


def symbols(source: str) -> dict[str, tuple[int, int, str]]:
    """Map each function, class, import and assignment to (first line, last line, content)."""
    found = {}

    def add(name, node):
        found[name] = (node.lineno, node.end_lineno, ast.dump(node))

    def visit(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                add(prefix + node.name, node)
                if isinstance(node, ast.ClassDef):
                    visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    add(prefix + (alias.asname or alias.name), node)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(t, ast.Name):
                        add(prefix + t.id, node)
            elif isinstance(node, (ast.If, ast.Try)):
                visit(node.body, prefix)
                visit(node.orelse, prefix)

    visit(ast.parse(source).body, "")
    return found


def _sources(wheel: Path) -> dict[str, dict]:
    result = {}
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            if name.endswith(".py"):
                try:
                    result[name] = symbols(z.read(name).decode("utf-8"))
                except (SyntaxError, UnicodeDecodeError, ValueError):
                    continue
    return result


def import_names(wheel: Path) -> list[str]:
    """The names you import: "werkzeug" for Werkzeug, "yaml" for PyYAML."""
    with zipfile.ZipFile(wheel) as z:
        tops = {n.split("/")[0] for n in z.namelist()}
    return sorted(t.removesuffix(".py") for t in tops if ".dist-info" not in t and ".data" not in t and ("." not in t or t.endswith(".py")))


def diff_wheels(baseline: Path, candidate: Path) -> list[Change]:
    old, new = _sources(baseline), _sources(candidate)
    changes = []
    for file in sorted(old.keys() | new.keys()):
        a, b = old.get(file, {}), new.get(file, {})
        for name in sorted(a.keys() | b.keys()):
            if name not in b:
                changes.append(Change("removed", file, name, *a[name][:2]))
            elif name not in a:
                changes.append(Change("added", file, name, *b[name][:2]))
            elif a[name][2] != b[name][2]:
                changes.append(Change("changed", file, name, *b[name][:2]))
    return changes


def _result(change: Change, reason: str, confidence: str) -> dict:
    return {
        "kind": change.kind, "file": change.file, "symbol": change.symbol,
        "line": change.line, "reason": reason, "confidence": confidence,
    }


def find_blame(message: str, frames: list, changes: list[Change]) -> dict | None:
    words = set(re.findall(r"[A-Za-z_]\w*", message))
    quoted = set(re.findall(r"['\"`]([A-Za-z_][\w.]*)['\"`]", message))
    names = {part for q in quoted for part in q.split(".")}

    # 1. The error names something that no longer exists.
    missing = re.search(r"cannot import name|has no attribute|No module named|is not defined", message)
    removed = [c for c in changes if c.kind == "removed" and c.short in names]
    if missing and removed:
        # Prefer the module the message points at, then top-level names.
        best = min(removed, key=lambda c: (Path(c.file).stem not in words, c.symbol.count("."), c.file))
        return _result(best, "the error names it, and it was removed", "high")

    # 2. The error passed through changed code. The deepest frame is closest to the cause.
    for path, line, _ in reversed(frames):
        relative = path.replace("\\", "/").partition("/site-packages/")[2]
        hits = [c for c in changes if c.file == relative and c.kind != "removed" and c.line <= line <= c.end]
        if hits:
            inner = min(hits, key=lambda c: c.end - c.line)
            return _result(inner, f"the traceback goes through it at line {line}", "medium")

    # 3. A call no longer matches the function's arguments.
    if call := re.search(r"([\w.]+)\(\) (?:got|missing|takes)", message):
        name = call[1].removesuffix(".__init__")
        for c in changes:
            if c.kind == "changed" and (c.symbol == name or c.symbol.endswith("." + name)):
                return _result(c, "the error is about calling it, and it was changed", "medium")
    return None
