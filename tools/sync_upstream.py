#!/usr/bin/env python3
"""Vendor the parent integration into this one, or check that the vendored copy is intact.

The Alarm.com half of this integration is not written here. It is the parent
project's integration (pyalarmdotcom/alarmdotcom) with its embedded
pyalarmdotcomajax library, copied under

    custom_components/telus_smarthome_alarmdotcom/upstream/

by this script. Nothing in that directory is edited by hand: a change there is
either a new parent release (run this script against it) or a patch in
tools/upstream_patches/ (add the patch, run this script). `--check` fails when
the directory no longer matches what the script recorded, which is how CI
catches a hand edit.

What the script does to the parent's files, in order:

1. Copies custom_components/alarmdotcom/ from a checkout of the parent, minus
   the files in EXCLUDE (brand imagery and the browser card, neither of which
   this integration serves).
2. Applies every tools/upstream_patches/*.patch, in name order. A patch that
   no longer applies stops the sync: the parent changed the code the patch
   touches, and the patch has to be re-made against the new code by a person
   who has read both.
3. Sets DOMAIN in const.py to this integration's domain. The parent's code
   reads its domain from that one constant.
4. Renames the embedded library from `_pyalarmdotcomajax` to
   LIBRARY_NAME. The parent imports it as a top-level module from a directory
   it adds to sys.path, so the name is process-wide: with the parent
   integration installed beside this one, whichever loaded first would
   silently serve its copy to both.
5. Stamps every file it changed with a one-line notice, and writes
   VENDORED.md and .vendored.json (source commit and a hash per file).

Usage:
    tools/sync_upstream.py --source /path/to/alarmdotcom-checkout
    tools/sync_upstream.py --check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INTEGRATION = REPO / "custom_components" / "telus_smarthome_alarmdotcom"
DEST = INTEGRATION / "upstream"
PATCHES = Path(__file__).resolve().parent / "upstream_patches"

UPSTREAM_REPO = "https://github.com/pyalarmdotcom/alarmdotcom"
UPSTREAM_SUBDIR = "custom_components/alarmdotcom"
UPSTREAM_DOMAIN = "alarmdotcom"
FORK_DOMAIN = "telus_smarthome_alarmdotcom"
UPSTREAM_LIBRARY = "_pyalarmdotcomajax"
LIBRARY_NAME = "_telus_pyalarmdotcomajax"

# Paths under the parent's integration directory that are not copied.
EXCLUDE = ("brand", "www", "__pycache__")
# License files outside the integration directory that must travel with it.
EXTRA_LICENSES = {"LICENSE": "LICENSE-APACHE-2.0", "LICENSE.md": "LICENSE-MIT"}

MANIFEST_NAME = ".vendored.json"
README_NAME = "VENDORED.md"
TEXT_SUFFIXES = {".py", ".json", ".yaml", ".yml", ".md", ".txt", ""}
NOTICE = (
    "# Vendored from pyalarmdotcom/alarmdotcom {tag} and modified by tools/sync_upstream.py"
    " (see VENDORED.md). Do not edit by hand.\n"
)
_LIBRARY_RE = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(UPSTREAM_LIBRARY) + r"(?![A-Za-z0-9])")


class SyncError(Exception):
    """A step of the sync could not be done. The message says which and why."""


def _git(source: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(source), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(root: Path) -> list[Path]:
    return sorted(
        p for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.name != MANIFEST_NAME
    )


def _is_text(path: Path) -> bool:
    return path.suffix in TEXT_SUFFIXES


def build(source: Path, out: Path) -> dict:
    """Produce the vendored tree in ``out`` from the parent checkout at ``source``."""
    src = source / UPSTREAM_SUBDIR
    if not (src / "const.py").is_file():
        raise SyncError(f"{src} is not the parent integration (no const.py).")
    if _git(source, "status", "--porcelain", "--", UPSTREAM_SUBDIR):
        raise SyncError(f"{source} has uncommitted changes under {UPSTREAM_SUBDIR}; vendor a clean commit.")

    commit = _git(source, "rev-parse", "HEAD")
    try:
        tag = _git(source, "describe", "--tags", "--exact-match")
    except subprocess.CalledProcessError:
        tag = commit[:12]

    shutil.copytree(src, out, ignore=shutil.ignore_patterns(*EXCLUDE))
    pristine = {p.relative_to(out): p.read_bytes() for p in _files(out)}

    # 2. Patches, against the parent's own names and layout.
    applied = []
    for patch in sorted(PATCHES.glob("*.patch")):
        result = subprocess.run(
            ["git", "apply", "--verbose", str(patch)], cwd=out, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise SyncError(
                f"{patch.name} does not apply to {tag}:\n{result.stderr.strip()}\n"
                "The parent changed the code this patch touches. Re-make the patch against the new code."
            )
        applied.append(patch.name)

    # 3. The domain.
    const = out / "const.py"
    text = const.read_text()
    domain_line = f'DOMAIN = "{UPSTREAM_DOMAIN}"\n'
    if text.count(domain_line) != 1:
        raise SyncError(f"const.py no longer has exactly one {domain_line.strip()!r} line.")
    const.write_text(text.replace(domain_line, f'DOMAIN = "{FORK_DOMAIN}"\n'))

    # 4. The library's name: the directory, then every mention of it.
    library = out / UPSTREAM_LIBRARY
    if not library.is_dir():
        raise SyncError(f"The parent no longer embeds {UPSTREAM_LIBRARY}/.")
    library.rename(out / LIBRARY_NAME)
    pristine = {
        Path(LIBRARY_NAME, *rel.parts[1:]) if rel.parts[0] == UPSTREAM_LIBRARY else rel: data
        for rel, data in pristine.items()
    }
    for path in _files(out):
        if not _is_text(path):
            continue
        text = path.read_text()
        renamed = _LIBRARY_RE.sub(LIBRARY_NAME, text)
        if renamed != text:
            path.write_text(renamed)

    # The license texts that cover the copied code but live outside its directory.
    for name, dest_name in EXTRA_LICENSES.items():
        license_file = source / name
        if not license_file.is_file():
            raise SyncError(f"The parent no longer has {name}; check what its code is licensed under.")
        shutil.copyfile(license_file, out / dest_name)

    # 5. Mark what was changed, and record what was produced.
    changed = []
    for path in _files(out):
        rel = path.relative_to(out)
        if rel not in pristine or pristine[rel] == path.read_bytes():
            continue
        changed.append(rel.as_posix())
        if path.suffix == ".py":
            path.write_text(NOTICE.format(tag=tag) + path.read_text())

    (out / README_NAME).write_text(_readme(tag, commit, applied, changed))

    upstream_manifest = json.loads((out / "manifest.json").read_text())
    manifest = {
        "source": UPSTREAM_REPO,
        "tag": tag,
        "commit": commit,
        "patches": {name: _sha256(PATCHES / name) for name in applied},
        "requirements": sorted(upstream_manifest.get("requirements", [])),
        "files": {p.relative_to(out).as_posix(): _sha256(p) for p in _files(out)},
    }
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def _readme(tag: str, commit: str, patches: list[str], changed: list[str]) -> str:
    patch_lines = "\n".join(f"- `tools/upstream_patches/{name}`" for name in patches) or "- none"
    changed_lines = "\n".join(f"- `{name}`" for name in changed)
    return f"""# Vendored code: do not edit by hand

Everything in this directory is a copy of the Home Assistant integration
[pyalarmdotcom/alarmdotcom]({UPSTREAM_REPO}) at `{tag}`
(commit `{commit}`), including its embedded `pyalarmdotcomajax` library. It is
produced by `tools/sync_upstream.py` and checked by `tools/sync_upstream.py --check`.

To change anything here, change the script or add a patch under
`tools/upstream_patches/`, then run the script again.

## Licenses

This directory is third-party code and keeps its own terms, which are not the
terms of the rest of this repository:

- `LICENSE-MIT`: the original integration and library (MIT).
- `LICENSE-HA-ADC`: the current maintainer's notice for the integration (MIT).
- `{LIBRARY_NAME}/LICENSE-upstream`: the library's original notice (MIT).
- `LICENSE-APACHE-2.0`: the parent project distributes its maintained
  contributions under Apache-2.0, subject to the MIT notices above.

## What differs from the parent

The script renames the embedded library from `{UPSTREAM_LIBRARY}` to
`{LIBRARY_NAME}`, sets `DOMAIN` in `const.py` to `{FORK_DOMAIN}`, leaves out
`brand/` and `www/`, and applies these patches:

{patch_lines}

Files that differ from the parent's (each Python file among them starts with a
one-line notice saying so):

{changed_lines}
"""


def _fork_requirements() -> set[str]:
    return set(json.loads((INTEGRATION / "manifest.json").read_text()).get("requirements", []))


def check() -> list[str]:
    """Return what is wrong with the vendored tree, or an empty list."""
    manifest_path = DEST / MANIFEST_NAME
    if not manifest_path.is_file():
        return [f"{manifest_path.relative_to(REPO)} is missing: the parent has not been vendored."]
    manifest = json.loads(manifest_path.read_text())
    problems = []

    recorded = manifest["files"]
    on_disk = {p.relative_to(DEST).as_posix(): p for p in _files(DEST)}
    for name in sorted(set(recorded) - set(on_disk)):
        problems.append(f"missing: upstream/{name}")
    for name in sorted(set(on_disk) - set(recorded)):
        problems.append(f"not produced by the sync: upstream/{name}")
    for name in sorted(set(recorded) & set(on_disk)):
        if _sha256(on_disk[name]) != recorded[name]:
            problems.append(f"edited by hand: upstream/{name}")

    patches = {p.name: _sha256(p) for p in sorted(PATCHES.glob("*.patch"))}
    if patches != manifest["patches"]:
        problems.append(
            "tools/upstream_patches/ differs from the patches the vendored tree was built with; run the sync again."
        )

    missing = sorted(set(manifest["requirements"]) - _fork_requirements())
    if missing:
        problems.append(
            "manifest.json does not declare what the vendored code needs: " + ", ".join(missing)
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path, help="a clean checkout of the parent repository, at the commit to vendor")
    mode.add_argument("--check", action="store_true", help="verify the vendored tree against its recorded hashes")
    args = parser.parse_args(argv)

    if args.check:
        problems = check()
        for problem in problems:
            print(f"FAIL: {problem}")
        if problems:
            return 1
        manifest = json.loads((DEST / MANIFEST_NAME).read_text())
        print(f"OK: upstream/ is the sync's output for {manifest['tag']} ({len(manifest['files'])} files).")
        return 0

    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "upstream"
            manifest = build(args.source.resolve(), out)
            if DEST.exists():
                shutil.rmtree(DEST)
            shutil.copytree(out, DEST)
    except SyncError as err:
        print(f"FAIL: {err}")
        return 1

    print(f"Vendored {manifest['tag']} ({manifest['commit'][:12]}): {len(manifest['files'])} files, "
          f"{len(manifest['patches'])} patches.")
    missing = sorted(set(manifest["requirements"]) - _fork_requirements())
    if missing:
        print("manifest.json must add these requirements: " + ", ".join(missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
