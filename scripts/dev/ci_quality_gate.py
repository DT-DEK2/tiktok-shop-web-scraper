"""CI quality gate: fail only on NEW ruff/pyright findings vs a base ref.

A strict full-repo ``ruff check .`` would block every change while legacy debt
exists, and a full-repo pyright run says nothing about *this* change. This
script compares diagnostic fingerprints of the working tree against a base ref
and fails only when a *changed* Python file introduces a fingerprint the base
does not have, or repeats one more often than the base.

A fingerprint is ``(relative path, rule/code, message)`` -- line numbers are
deliberately excluded so moving code around does not count as new. Counts are
compared, not sets: adding a *second* copy of an already-present diagnostic to a
changed file is a new finding (a set comparison silently ignores it). New files
count as changed, so new code must be fully clean.

Known limitation: because only net counts per message are compared, a changed
file that *adds* one diagnostic while *removing* another with the identical
rule and message is not flagged. Everything else -- new messages, new rules,
extra occurrences, new files -- fails the gate.

Scope mirrors the repo configs: ruff lints every ``.py`` file (minus the
``.ruff.toml`` excludes), pyright only the paths in ``[tool.pyright]`` of
``pyproject.toml``, so a pyright fingerprint can only come from those trees.

Usage:
    uv run python scripts/dev/ci_quality_gate.py --base origin/main
    uv run python scripts/dev/ci_quality_gate.py --base HEAD --check ruff

Exit codes: 0 = clean, 1 = new findings, 2 = infrastructure error.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from collections import Counter
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
# No tree is excluded today: ruff covers the whole repo and pyright is already
# scoped by [tool.pyright] in pyproject.toml.
EXCLUDED_PREFIXES: tuple[str, ...] = ()
EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_INFRA = 2

# (relative path, rule/code, message); line numbers are intentionally excluded.
Fingerprint = tuple[str, str, str]


class _GateInfraError(RuntimeError):
    """Infrastructure failure (missing tool, broken git state, bad output)."""


def _resolve_cmd(name: str) -> str:
    """Return the absolute path of a required executable.

    Falls back to the running interpreter's own bin directory, so the gate also
    works when invoked as ``.venv/bin/python scripts/dev/ci_quality_gate.py``
    with the venv off ``PATH`` (ruff and pyright are dev dependencies).
    """
    path = shutil.which(name)
    if path is not None:
        return path
    candidate = Path(sys.executable).parent / name
    if candidate.is_file():
        return str(candidate)
    raise _GateInfraError(
        f"{name} executable not found on PATH or next to {sys.executable}"
    )


def _run(cmd: list[str], cwd: Path) -> str:
    """Run a command, returning stdout even when it exits non-zero."""
    try:
        completed = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise _GateInfraError(f"command failed to start: {cmd[0]} ({error})") from error
    return completed.stdout


def _git(git_bin: str, args: list[str], cwd: Path) -> str:
    """Run a git command, raising when it fails."""
    completed = subprocess.run(
        [git_bin, *args], cwd=cwd, capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        raise _GateInfraError(
            f"git {' '.join(args)} failed: {completed.stderr.strip()}"
        )
    return completed.stdout


def _split_nul(output: str) -> list[str]:
    """Split a NUL-separated ``git`` path list."""
    return [part for part in output.split("\0") if part]


def _in_scope(rel_path: str) -> bool:
    """True when a repo-relative path is linted by the gate."""
    return rel_path.endswith(".py") and not rel_path.startswith(EXCLUDED_PREFIXES)


def changed_files(git_bin: str, base: str) -> set[str]:
    """Python files changed vs ``base`` (tracked diff + untracked), in scope."""
    try:
        merge_base = _git(git_bin, ["merge-base", base, "HEAD"], REPO_ROOT).strip()
    except _GateInfraError:
        merge_base = ""
    merge_base = merge_base or base
    # Single-ended diff against the working tree (not MERGE_BASE..HEAD), so
    # uncommitted local changes are gated too; in CI the tree is clean, which
    # makes this identical to the committed diff.
    tracked = _split_nul(
        _git(
            git_bin, ["diff", "--name-only", "-z", merge_base, "--", "*.py"], REPO_ROOT
        )
    )
    untracked = _split_nul(
        _git(
            git_bin,
            ["ls-files", "--others", "--exclude-standard", "-z", "--", "*.py"],
            REPO_ROOT,
        )
    )
    return {path for path in (*tracked, *untracked) if _in_scope(path)}


def ruff_fingerprints(repo: Path, ruff_cmd: str) -> Counter[Fingerprint]:
    """All ruff findings in ``repo``, counted per ``(path, code, message)``."""
    raw = _run([ruff_cmd, "check", "--output-format", "json", "."], repo)
    try:
        items = json.loads(raw or "[]")
    except json.JSONDecodeError as error:
        raise _GateInfraError(f"could not parse ruff output: {error}") from error
    fingerprints: Counter[Fingerprint] = Counter()
    for item in items:
        filename = str(item.get("filename", ""))
        rel = (
            str(Path(filename).relative_to(repo))
            if Path(filename).is_absolute()
            else filename
        )
        if not _in_scope(rel):
            continue
        fingerprints[
            (rel, str(item.get("code", "?")), str(item.get("message", "")).strip())
        ] += 1
    return fingerprints


def pyright_fingerprints(
    repo: Path, pyright_cmd: str, python_exe: str
) -> Counter[Fingerprint]:
    """All pyright diagnostics in ``repo``, counted per ``(path, rule, message)``."""
    raw = _run([pyright_cmd, "--outputjson", "--pythonpath", python_exe], repo)
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as error:
        raise _GateInfraError(f"could not parse pyright output: {error}") from error
    fingerprints: Counter[Fingerprint] = Counter()
    for item in payload.get("generalDiagnostics", []):
        filename = str(item.get("file", ""))
        try:
            rel = str(Path(filename).relative_to(repo))
        except ValueError:
            continue
        if not _in_scope(rel):
            continue
        rule = str(item.get("rule") or "?")
        message = str(item.get("message", "")).strip().splitlines()
        fingerprints[(rel, rule, message[0] if message else "")] += 1
    return fingerprints


def new_fingerprints(
    head: Counter[Fingerprint],
    base: Counter[Fingerprint],
    changed: set[str],
) -> Counter[Fingerprint]:
    """Diagnostics that appear more often in ``head`` than in ``base``.

    Counting (not set algebra) is deliberate: a changed file that repeats an
    already-known diagnostic one more time is a regression the gate must catch.
    Only changed files can fail the gate; the rest is grandfathered debt.
    """
    surplus = head - base  # Counter subtraction drops non-positive counts.
    return Counter({fp: count for fp, count in surplus.items() if fp[0] in changed})


def collect(
    check: str, repo: Path, ruff_cmd: str, pyright_cmd: str
) -> Counter[Fingerprint]:
    """Collect fingerprints for one checker in one tree."""
    if check == "ruff":
        return ruff_fingerprints(repo, ruff_cmd)
    return pyright_fingerprints(repo, pyright_cmd, sys.executable)


def report_new(check: str, new_items: Counter[Fingerprint]) -> None:
    """Print new findings grouped by file, with per-message occurrence counts."""
    print(f"[{check}] new findings vs base: {sum(new_items.values())}")
    by_file: dict[str, list[tuple[str, str, int]]] = {}
    for (rel, rule, message), count in sorted(new_items.items()):
        by_file.setdefault(rel, []).append((rule, message, count))
    for rel, entries in by_file.items():
        print(f"  {rel}")
        for rule, message, count in entries:
            suffix = f" x{count}" if count > 1 else ""
            print(f"    - ({rule}){suffix} {message[:160]}")


def main(argv: list[str] | None = None) -> int:
    """Entry point for the quality gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", default=None, help="Base git ref (default: $GITHUB_BASE_SHA or HEAD)"
    )
    parser.add_argument(
        "--check", default="ruff,pyright", help="Comma-separated subset: ruff,pyright"
    )
    parser.add_argument("--ruff-cmd", default="ruff", help="Ruff executable")
    parser.add_argument("--pyright-cmd", default="pyright", help="Pyright executable")
    args = parser.parse_args(argv)

    checks = [item.strip() for item in str(args.check).split(",") if item.strip()]
    unknown = [item for item in checks if item not in ("ruff", "pyright")]
    if unknown:
        print(f"Unknown check(s): {', '.join(unknown)}", file=sys.stderr)
        return EXIT_INFRA
    failed = False
    try:
        ruff_bin = _resolve_cmd(str(args.ruff_cmd)) if "ruff" in checks else ""
        pyright_bin = _resolve_cmd(str(args.pyright_cmd)) if "pyright" in checks else ""
        git_bin = _resolve_cmd("git")
        base = args.base or os.getenv("GITHUB_BASE_SHA") or "HEAD"
        changed = changed_files(git_bin, str(base))
        if not changed:
            print(f"No in-scope Python changes vs {base}; gate passes.")
            return EXIT_CLEAN
        print(f"Changed in-scope files vs {base}: {len(changed)}")

        worktree = Path(tempfile.mkdtemp(prefix="ci-base-"))
        worktree.rmdir()
        try:
            _git(
                git_bin,
                ["worktree", "add", "--detach", str(worktree), str(base)],
                REPO_ROOT,
            )
            for check in checks:
                head_fps = collect(check, REPO_ROOT, ruff_bin, pyright_bin)
                base_fps = collect(check, worktree, ruff_bin, pyright_bin)
                new_items = new_fingerprints(head_fps, base_fps, changed)
                report_new(check, new_items)
                failed = failed or bool(new_items)
        finally:
            _git(git_bin, ["worktree", "remove", "--force", str(worktree)], REPO_ROOT)
    except _GateInfraError as error:
        print(f"Gate error: {error}", file=sys.stderr)
        return EXIT_INFRA
    return EXIT_FINDINGS if failed else EXIT_CLEAN


if __name__ == "__main__":
    raise SystemExit(main())
