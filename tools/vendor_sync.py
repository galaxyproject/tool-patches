"""Replace tools/_vendor/galaxy_tool_patches/ with Galaxy's lib/galaxy/tool_util/patches/ at one commit.

    python -I -B tools/vendor_sync.py GALAXY_REF [--remote URL]

Fetches only that directory and Galaxy's LICENSE.txt at GALAXY_REF (a full commit SHA; a commit reachable only from a
pull request head works) with a shallow, blob-less git fetch into a temporary directory, replaces the vendored tree
and tools/_vendor/LICENSE.txt, and rewrites the commit and commit date in tools/_vendor/VENDORED.md. Running it at the
vendored commit changes nothing. Never edit the vendored files by hand: change Galaxy and re-sync.
"""

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(HERE, "_vendor")
PACKAGE = os.path.join(VENDOR, "galaxy_tool_patches")
LICENSE = os.path.join(VENDOR, "LICENSE.txt")
VENDORED_MD = os.path.join(VENDOR, "VENDORED.md")

DEFAULT_REMOTE = "https://github.com/galaxyproject/galaxy.git"
SOURCE_DIR = "lib/galaxy/tool_util/patches"
SOURCE_LICENSE = "LICENSE.txt"
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_COMMIT_LINE = re.compile(r"^(- Commit: )`[0-9a-f]{40}`$", re.M)
_DATE_LINE = re.compile(r"^(- Commit date: ).*$", re.M)


def _git(cwd, *args, capture=False):
    return subprocess.run(
        ["git", "-c", "advice.detachedHead=false", *args],
        cwd=cwd,
        check=True,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
    ).stdout


def fetch(ref, remote, workdir):
    """(full commit SHA, commit date, {relative path: bytes}) for SOURCE_DIR and SOURCE_LICENSE at ref."""
    _git(workdir, "init", "-q")
    _git(workdir, "remote", "add", "origin", remote)
    _git(workdir, "fetch", "-q", "--depth", "1", "--filter=blob:none", "--no-tags", "origin", ref)
    sha = _git(workdir, "rev-parse", "FETCH_HEAD^{commit}", capture=True).decode().strip()
    date = _git(workdir, "show", "-s", "--format=%cI", sha, capture=True).decode().strip()
    archive = _git(workdir, "archive", "--format=tar", sha, SOURCE_DIR, SOURCE_LICENSE, capture=True)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            data = tar.extractfile(member)
            assert data is not None
            files[member.name] = data.read()
    return sha, date, files


def _safe_relative(name):
    parts = name.split("/")
    if name.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise SystemExit(f"refusing an unexpected path in the archive: {name!r}")
    return os.path.join(*parts)


def install(sha, date, files):
    prefix = SOURCE_DIR + "/"
    package = {_safe_relative(name[len(prefix) :]): data for name, data in files.items() if name.startswith(prefix)}
    if "__init__.py" not in package or SOURCE_LICENSE not in files:
        raise SystemExit(f"{SOURCE_DIR}/__init__.py or {SOURCE_LICENSE} is missing at {sha}")
    shutil.rmtree(PACKAGE, ignore_errors=True)
    for rel, data in sorted(package.items()):
        dest = os.path.join(PACKAGE, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(data)
    with open(LICENSE, "wb") as fh:
        fh.write(files[SOURCE_LICENSE])
    with open(VENDORED_MD, encoding="utf-8") as fh:
        text = fh.read()
    new, n_commit = _COMMIT_LINE.subn(lambda m: f"{m.group(1)}`{sha}`", text)
    new, n_date = _DATE_LINE.subn(lambda m: f"{m.group(1)}{date}", new)
    if n_commit != 1 or n_date != 1:
        raise SystemExit(f"{VENDORED_MD}: expected one '- Commit: `SHA`' line and one '- Commit date: ' line")
    with open(VENDORED_MD, "w", encoding="utf-8") as fh:
        fh.write(new)
    return len(package)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ref", help="the Galaxy commit to vendor (a full 40-character SHA)")
    parser.add_argument("--remote", default=DEFAULT_REMOTE, help=f"the Galaxy git remote (default {DEFAULT_REMOTE})")
    args = parser.parse_args(argv)
    if not _FULL_SHA.match(args.ref):
        parser.error("GALAXY_REF must be a full 40-character commit SHA")
    with tempfile.TemporaryDirectory(prefix="galaxy-vendor-sync-") as workdir:
        sha, date, files = fetch(args.ref, args.remote, workdir)
    count = install(sha, date, files)
    print(f"vendored {count} files of {SOURCE_DIR} from {args.remote} at {sha} ({date})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
