"""Env layout check: keep ``.env.example`` and ``src/settings.py`` in sync.

``Settings`` (pydantic-settings) is the only configuration surface (ADR-004).
This script is the guard rail:

1. Every field of ``Settings`` has a key in ``.env.example`` (uppercase).
2. Every key in ``.env.example`` maps to a ``Settings`` field (no dead keys).
3. Every ``os.environ`` / ``os.getenv`` key read in ``src/``, ``scripts/`` or
   ``main.py`` has a template entry.
4. No key appears twice in ``.env.example``.

Usage:
    uv run python scripts/dev/env_check.py

Exit codes: 0 = clean, 1 = findings, 2 = infrastructure error.
"""

from __future__ import annotations

import ast
import re
import sys

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SETTINGS_PATH = ROOT / "src" / "settings.py"
TEMPLATE_PATH = ROOT / ".env.example"
SCANNED_PATHS = (ROOT / "src", ROOT / "scripts", ROOT / "main.py")

ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
SETTINGS_CLASS = "Settings"
SETTINGS_BASE = "BaseSettings"


def _is_settings_base(node: ast.expr) -> bool:
    """True for ``BaseSettings`` used directly or as ``module.BaseSettings``."""
    if isinstance(node, ast.Name):
        return node.id == SETTINGS_BASE
    return isinstance(node, ast.Attribute) and node.attr == SETTINGS_BASE


def settings_fields() -> set[str]:
    """Uppercase env keys for every annotated field of the ``Settings`` class.

    Only annotated assignments are fields: pydantic v2 ignores plain class
    attributes such as ``model_config``.
    """
    tree = ast.parse(SETTINGS_PATH.read_text(encoding="utf-8"))
    fields: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or node.name != SETTINGS_CLASS:
            continue
        if not any(_is_settings_base(base) for base in node.bases):
            continue
        for item in node.body:
            if not isinstance(item, ast.AnnAssign) or not isinstance(
                item.target, ast.Name
            ):
                continue
            if not item.target.id.startswith("_"):
                fields.add(item.target.id.upper())
    return fields


def template_keys() -> tuple[dict[str, int], list[str]]:
    """Keys declared in ``.env.example`` -> line number, plus duplicate keys."""
    keys: dict[str, int] = {}
    duplicates: list[str] = []
    for number, line in enumerate(
        TEMPLATE_PATH.read_text(encoding="utf-8").splitlines(), start=1
    ):
        match = ENV_LINE.match(line)
        if not match:
            continue
        key = match.group(1)
        if key in keys:
            duplicates.append(f"{key} (lines {keys[key]} and {number})")
            continue
        keys[key] = number
    return keys, duplicates


def env_reads(path: Path) -> set[str]:
    """Env keys read through ``os.environ`` / ``os.getenv`` in one file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name not in {"get", "getenv"}:
            continue
        owner = func.value if isinstance(func, ast.Attribute) else None
        is_environ = isinstance(owner, ast.Attribute) and owner.attr == "environ"
        is_getenv = isinstance(func, ast.Name) and name == "getenv"
        if not (is_environ or is_getenv):
            continue
        key = node.args[0]
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def python_files() -> list[Path]:
    """Application and tooling files scanned for direct env reads."""
    files: list[Path] = []
    for path in SCANNED_PATHS:
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(
                child
                for child in sorted(path.rglob("*.py"))
                if "__pycache__" not in child.parts
            )
    return files


def main() -> int:
    """Run the env layout check."""
    for path in (SETTINGS_PATH, TEMPLATE_PATH):
        if not path.is_file():
            print(f"[FAIL] missing {path.relative_to(ROOT)}", file=sys.stderr)
            return 2
    try:
        fields = settings_fields()
    except SyntaxError as error:
        print(
            f"[FAIL] cannot parse {SETTINGS_PATH.relative_to(ROOT)}: {error}",
            file=sys.stderr,
        )
        return 2
    if not fields:
        print(
            f"[FAIL] no {SETTINGS_CLASS}({SETTINGS_BASE}) fields found", file=sys.stderr
        )
        return 2

    keys, duplicates = template_keys()
    findings: list[str] = [
        f"missing .env.example entry: {key} (Settings field)"
        for key in sorted(fields - set(keys))
    ]
    findings.extend(
        f"unused .env.example entry: {key} (line {keys[key]})"
        for key in sorted(set(keys) - fields)
    )
    for path in python_files():
        findings.extend(
            f"missing .env.example entry: {key} (read by {path.relative_to(ROOT)})"
            for key in sorted(env_reads(path))
            if key not in keys
        )
    findings.extend(f"key in .env.example twice: {entry}" for entry in duplicates)

    print(f"[INFO] settings fields: {len(fields)} | .env.example keys: {len(keys)}")
    if findings:
        print(f"[FAIL] {len(findings)} finding(s):", file=sys.stderr)
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        return 1
    print("[DONE] .env.example, Settings and os.environ reads are in sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
