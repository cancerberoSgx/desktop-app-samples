#!/usr/bin/env python3
"""One-command release: bumps an app's version with bump-app-version.py, then
commits the changed files, tags <app>-v<version> and pushes both - pushing the
tag triggers the app's GitHub Actions build and its public GitHub Release (see
the root README.md's "Versioning" section).

Usage:
  scripts/bump-app-version-complete.py <app> <new-version>   # e.g. my-data-viewer 1.1.0
  scripts/bump-app-version-complete.py <app> --patch         # 1.0.1 -> 1.0.2
  add --yes to skip the confirmation prompt

Safety checks before anything is changed: must be on main, the app's
version files must have no uncommitted changes, the local branch must not
be behind origin, and the tag must not already exist locally or on origin.
Only the files the bump touched are committed - other work in the tree is
left alone. The AUR repo (see AUR.md) is still updated by hand.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

REPO_ROOT = Path(__file__).resolve().parent.parent
BUMP_SCRIPT = REPO_ROOT / "scripts" / "bump-app-version.py"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
RELEASE_BRANCH = "main"


def fail(message: str) -> NoReturn:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True)
    if check and result.returncode != 0:
        fail(f"git {' '.join(args)} failed:\n{result.stderr.strip()}")
    return result.stdout.strip()


def run_step(*args: str) -> None:
    print(f"$ git {' '.join(args)}")
    if subprocess.run(["git", *args], cwd=REPO_ROOT).returncode != 0:
        fail(f"git {' '.join(args)} failed - fix it and finish the remaining steps by hand")


def version_files(app: str) -> list[str]:
    """Every file bump-app-version.py may touch for this app (repo-relative)."""
    candidates = ["VERSION", "pyproject.toml", "uv.lock", "aur/PKGBUILD", "aur/.SRCINFO"]
    return [f"{app}/{c}" for c in candidates if (REPO_ROOT / app / c).is_file()]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bump an app's version, commit, tag and push (triggers the CI release build).",
    )
    parser.add_argument("app", help="app directory, e.g. my-data-viewer")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("version", nargs="?", default=None, help="new semver, e.g. 1.1.0")
    group.add_argument("--patch", action="store_true", help="increment the patch number")
    parser.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    args = parser.parse_args()

    app = args.app.rstrip("/")
    version_file = REPO_ROOT / app / "VERSION"
    if not version_file.is_file():
        fail(f"{app} isn't set up for versioned releases (missing {app}/VERSION)")

    current = version_file.read_text().strip()
    if args.patch:
        if not SEMVER_RE.match(current):
            fail(f"current version isn't plain semver (X.Y.Z), got: {current}")
        major, minor, patch = current.split(".")
        new_version = f"{major}.{minor}.{int(patch) + 1}"
    else:
        new_version = args.version
        if not SEMVER_RE.match(new_version):
            fail(f"version must be plain semver (X.Y.Z), got: {new_version}")
        if new_version == current:
            fail(f"{app} is already at {current}")
    tag = f"{app}-v{new_version}"

    # --- pre-flight checks (nothing changed yet) ---
    branch = git("branch", "--show-current")
    if branch != RELEASE_BRANCH:
        fail(f"releases are cut from {RELEASE_BRANCH}, but you're on '{branch or 'detached HEAD'}'")

    files = version_files(app)
    dirty = git("status", "--porcelain", "--", *files)
    if dirty:
        fail(f"these version files have uncommitted changes - commit or revert them first:\n{dirty}")

    print("Fetching origin...")
    git("fetch", "--quiet", "origin", RELEASE_BRANCH)
    behind = git("rev-list", "--count", f"HEAD..origin/{RELEASE_BRANCH}")
    if behind != "0":
        fail(f"local {RELEASE_BRANCH} is {behind} commit(s) behind origin - pull first")

    if git("tag", "-l", tag):
        fail(f"tag {tag} already exists locally")
    if git("ls-remote", "--tags", "origin", f"refs/tags/{tag}"):
        fail(f"tag {tag} already exists on origin")

    print(f"\nAbout to release {app}: {current} -> {new_version}")
    print(f"  bump {', '.join(files)}")
    print(f"  commit \"{app}: bump to {new_version}\", tag {tag}")
    print(f"  push {RELEASE_BRANCH} and {tag} to origin (starts the CI build + GitHub Release)")
    if not args.yes:
        if input("Proceed? [y/N] ").strip().lower() not in ("y", "yes"):
            fail("aborted, nothing changed")

    # --- bump ---
    bump_args = [sys.executable, str(BUMP_SCRIPT), app, "--patch" if args.patch else new_version]
    if subprocess.run(bump_args, cwd=REPO_ROOT, capture_output=True, text=True).returncode != 0:
        git("checkout", "--", *files, check=False)
        fail("bump-app-version.py failed (version files reverted) - run it directly to see why")
    if version_file.read_text().strip() != new_version:
        fail(f"{app}/VERSION doesn't read {new_version} after bumping - check it by hand")

    changed = git("diff", "--name-only", "--", *version_files(app)).splitlines()
    if not changed:
        fail("the bump didn't change any files")

    # --- commit, tag, push ---
    run_step("add", "--", *changed)
    run_step("commit", "-m", f"{app}: bump to {new_version}", "--", *changed)
    run_step("tag", tag)
    run_step("push", "origin", RELEASE_BRANCH)
    run_step("push", "origin", tag)

    print(f"\nReleased {tag}. Watch the build: gh run list --workflow {app}-build.yml")
    if (REPO_ROOT / app / "aur" / "PKGBUILD").is_file():
        print("Then update the AUR git repo clone (PKGBUILD + .SRCINFO) and push - see AUR.md")


if __name__ == "__main__":
    main()
