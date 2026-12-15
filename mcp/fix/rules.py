"""Rule checks for a proposed fix (SPEC 17, layer 2). Pure functions, standard library only.

A fix is a list of exact text replacements on ONE file (the test app's app.py copy):
  [{"old_text": "...", "new_text": "..."}, ...]   each old_text must occur exactly once.
There is no path input: the file is fixed by the tool, so other files cannot be touched.

Checks on the result (all must pass):
- size: at most MAX_EDITS edits, MAX_CHANGED_LINES added+removed lines, file under MAX_FILE_BYTES
- it still parses (ast)
- on the changed lines (AST nodes that overlap them, and the raw text):
  no import; no access to an attribute whose name starts with "__"; no use of the names
  getattr/setattr/delattr/globals/locals/vars/eval/exec/compile/__import__/open/breakpoint/input;
  no use of modules or functions that run commands, open network connections or delete/change files
  (remove/rename/replace/truncate/link are refused on os/pathlib; str.replace stays allowed)
- dunder text ("__") is refused anywhere in the changed lines, so it cannot be smuggled in a string
"""
from __future__ import annotations

import ast
import difflib

MAX_EDITS = 5
MAX_CHANGED_LINES = 20
MAX_FILE_BYTES = 40_000

BANNED_NAMES = frozenset({
    "getattr", "setattr", "delattr", "globals", "locals", "vars",
    "eval", "exec", "compile", "__import__", "open", "breakpoint", "input", "memoryview",
})
BANNED_MODULES = frozenset({
    "subprocess", "socket", "shutil", "ctypes", "importlib", "urllib", "http", "requests", "httpx",
    "pickle", "marshal", "multiprocessing", "asyncio", "ssl", "ftplib", "smtplib", "telnetlib", "pty",
})
BANNED_ATTRS = frozenset({  # banned whatever object they are called on
    "system", "popen", "spawn", "spawnl", "spawnv", "execv", "execve", "execl", "execlp", "execvp",
    "fork", "kill", "killpg", "unlink", "rmdir", "removedirs", "rmtree", "chmod", "chown", "symlink",
    "putenv", "unsetenv", "write_text", "write_bytes", "urlopen", "create_connection",
})
FS_ROOTS = frozenset({"os", "Path", "pathlib"})
FS_ATTRS = frozenset({"remove", "rename", "replace", "truncate", "link"})  # banned on os/pathlib only
# (str.replace and list.remove stay allowed: they are ordinary fixes)


class EditError(ValueError):
    pass


def apply_edits(original: str, edits: list) -> str:
    if not isinstance(edits, list) or not edits:
        raise EditError("edits must be a non-empty list of {old_text, new_text}")
    if len(edits) > MAX_EDITS:
        raise EditError(f"at most {MAX_EDITS} edits")
    text = original
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict) or not isinstance(e.get("old_text"), str) or not isinstance(e.get("new_text"), str):
            raise EditError(f"edit {i}: needs string old_text and new_text")
        old, new = e["old_text"], e["new_text"]
        if not old:
            raise EditError(f"edit {i}: old_text must not be empty")
        n = text.count(old)
        if n != 1:
            raise EditError(f"edit {i}: old_text must occur exactly once (found {n})")
        text = text.replace(old, new, 1)
    if text == original:
        raise EditError("the edits change nothing")
    return text


def diff_lines(original: str, patched: str) -> tuple[list[str], set[int], int]:
    """Unified diff text, the 1-based line numbers changed in `patched`, and added+removed count."""
    a, b = original.splitlines(), patched.splitlines()
    changed_new: set[int] = set()
    count = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        count += (i2 - i1) + (j2 - j1)
        changed_new.update(range(j1 + 1, j2 + 1))
        if j1 == j2:  # pure deletion: mark the neighbouring line so the context is still checked
            changed_new.add(max(1, j1))
    diff = list(difflib.unified_diff(a, b, "app.py (original)", "app.py (patched)", lineterm="", n=2))
    return diff, changed_new, count


def _touches(node: ast.AST, lines: set[int]) -> bool:
    start = getattr(node, "lineno", None)
    if start is None:
        return False
    end = getattr(node, "end_lineno", start) or start
    return any(start <= n <= end for n in lines) if (end - start) < 50 else start in lines


def _root_name(node: ast.AST) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def check(original: str, patched: str) -> dict:
    """{"ok", "violations", "changed_lines", "diff"} for a patched app.py."""
    v: list[str] = []
    diff, changed, count = diff_lines(original, patched)
    if len(patched.encode("utf-8")) > MAX_FILE_BYTES:
        v.append(f"file larger than {MAX_FILE_BYTES} bytes")
    if count > MAX_CHANGED_LINES:
        v.append(f"{count} changed lines (limit {MAX_CHANGED_LINES})")
    new_lines = patched.splitlines()
    for n in sorted(changed):
        if n <= len(new_lines) and "__" in new_lines[n - 1]:
            v.append(f"line {n}: '__' is not allowed in changed lines")
    try:
        tree = ast.parse(patched)
    except SyntaxError as e:
        v.append(f"does not parse: {e.msg} (line {e.lineno})")
        return {"ok": False, "violations": v, "changed_lines": count, "diff": diff}

    for node in ast.walk(tree):
        if not _touches(node, changed):
            continue
        line = getattr(node, "lineno", "?")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            v.append(f"line {line}: imports are not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                v.append(f"line {line}: access to '{node.attr}' is not allowed")
            if node.attr in BANNED_ATTRS:
                v.append(f"line {line}: '{node.attr}' (command/network/file deletion) is not allowed")
            root = _root_name(node)
            if root in FS_ROOTS and node.attr in FS_ATTRS:
                v.append(f"line {line}: '{root}.{node.attr}' (file change) is not allowed")
            if root in BANNED_MODULES:
                v.append(f"line {line}: module '{root}' is not allowed")
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES:
                v.append(f"line {line}: '{node.id}' is not allowed")
            if node.id in BANNED_MODULES:
                v.append(f"line {line}: module '{node.id}' is not allowed")
    v = list(dict.fromkeys(v))  # keep order, drop duplicates
    return {"ok": not v, "violations": v, "changed_lines": count, "diff": diff}
