"""Validate catalog/*.yaml and catalog/SUBMIT.md against plugins/ and git history."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")
_RAW_PREFIX = "https://raw.githubusercontent.com/tylerjharden/hermes-hackathon-ipp/"


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=check,
    )


def _baseline_ref() -> str:
    probe = _git("merge-base", "HEAD", "origin/main", check=False)
    if probe.returncode == 0 and probe.stdout.strip():
        return probe.stdout.strip()
    return "HEAD"


def _catalog_files() -> list[Path]:
    files = sorted((ROOT / "catalog").glob("*.yaml"))
    assert files, "expected at least one catalog/*.yaml entry"
    return files


def test_catalog_entries_match_plugin_manifests() -> None:
    for path in _catalog_files():
        entry = yaml.safe_load(path.read_text())
        subdir = entry["subdir"]
        manifest_path = ROOT / subdir / "plugin.yaml"
        assert manifest_path.is_file(), f"{path.name}: missing {manifest_path}"
        manifest = yaml.safe_load(manifest_path.read_text())

        assert entry["name"] == manifest["name"], path.name
        assert str(entry["version"]) == str(manifest["version"]), path.name
        assert entry["requires_hermes"] == manifest["requires_hermes"], path.name

        caps = entry["capabilities"]
        assert caps["provides_tools"] == manifest.get("provides_tools", []), path.name
        assert caps["provides_hooks"] == manifest.get("provides_hooks", []), path.name
        manifest_env = [item["name"] for item in manifest.get("requires_env", [])]
        assert caps["requires_env"] == manifest_env, path.name


def _catalog_changed_since(base: str) -> bool:
    diff = _git("diff", "--name-only", base, "--", "catalog")
    return bool(diff.stdout.strip())


def test_catalog_sha_pins_are_on_main_and_screenshots_exist() -> None:
    base = _baseline_ref()
    errors: list[str] = []
    for path in _catalog_files():
        entry = yaml.safe_load(path.read_text())
        sha = str(entry.get("sha") or "")
        if not _SHA_RE.fullmatch(sha):
            errors.append(f"{path.name}: sha must be a 40-char commit hash")
            continue
        is_anc = _git("merge-base", "--is-ancestor", sha, base, check=False)
        if is_anc.returncode != 0:
            errors.append(f"{path.name}: sha {sha} is not on main ({base[:12]})")
            continue

        for url in entry.get("screenshots") or []:
            if not url.startswith(f"{_RAW_PREFIX}{sha}/"):
                errors.append(
                    f"{path.name}: screenshot URL does not match pinned sha {sha[:12]}: {url}"
                )
                continue
            rel = url.removeprefix(f"{_RAW_PREFIX}{sha}/")
            if not (ROOT / rel).is_file():
                errors.append(f"{path.name}: missing screenshot file {rel}")

    assert not errors, "\n".join(errors)


def test_changed_catalog_pins_are_current() -> None:
    # A squash-merged plugin PR cannot pin its own merge commit, so freshness
    # is only enforced when a change re-pins the catalog.
    base = _baseline_ref()
    if not _catalog_changed_since(base):
        pytest.skip(f"catalog/ unchanged since {base[:12]}")
    errors: list[str] = []
    for path in _catalog_files():
        entry = yaml.safe_load(path.read_text())
        sha = str(entry.get("sha") or "")
        if not _SHA_RE.fullmatch(sha):
            continue
        subdir = entry["subdir"]
        diff = _git("diff", "--name-only", sha, base, "--", subdir, check=False)
        changed = [line for line in diff.stdout.splitlines() if line.strip()]
        if diff.returncode == 0 and changed:
            errors.append(
                f"{path.name}: sha {sha[:12]} is behind {base[:12]} for {subdir} "
                f"({len(changed)} files changed)"
            )

    assert not errors, "\n".join(errors)


def test_submit_doc_references_main_commits() -> None:
    base = _baseline_ref()
    text = (ROOT / "catalog" / "SUBMIT.md").read_text()
    stale = []
    for sha in sorted(set(_SHA_RE.findall(text))):
        if _git("merge-base", "--is-ancestor", sha, base, check=False).returncode != 0:
            stale.append(sha)
    assert not stale, (
        f"catalog/SUBMIT.md references commits not on main ({base[:12]}): {', '.join(stale)}"
    )
