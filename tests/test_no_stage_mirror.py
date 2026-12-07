"""Enforce that local copy-out staging folders are never committed to git."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_stage_directory_is_gitignored() -> None:
    lines = [
        line.strip()
        for line in (ROOT / ".gitignore").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "stage/" in lines, "Add 'stage/' to .gitignore so copy-out mirrors stay untracked"


def test_no_tracked_files_under_stage() -> None:
    proc = subprocess.run(
        ["git", "ls-files", "stage"],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=True,
    )
    tracked = [line for line in proc.stdout.splitlines() if line.strip()]
    assert not tracked, (
        f"Found {len(tracked)} tracked files under stage/ (stale copy-out mirror): "
        + ", ".join(tracked[:5])
    )
