# Vendored code

## galaxy_tool_patches

`galaxy_tool_patches/` is a copy of Galaxy's tool patch package, `galaxy.tool_util.patches`: the patch file model and
its validation, the op engine, check evaluation, selector rules, keys and collection loading. Galaxy is the source of
truth for the tool patch format. Until a galaxy-tool-util release ships the package, this repository carries the copy;
`tools/galaxy_patches.py` imports the installed package when galaxy-tool-util has it, else this copy, and all of our
code reaches the package through that module.

Which copy wins: the installed `galaxy.tool_util.patches`, whenever the galaxy-tool-util in use has it, whatever its
version, even one older than the commit below; this copy only when that galaxy-tool-util lacks the package. `make
parity` prints which one it compared. `tools/galaxy_patches.py` loads this copy by file location as the package
`_vendor` (`__init__.py` here, which is ours and which the sync leaves alone), so no other `_vendor` can stand in for it.

- Source: https://github.com/jmchilton/galaxy, branch `tool_patches_api_25.1`, `lib/galaxy/tool_util/patches/`
- Branch: `tool_patches_api_25.1` is built on release_25.1 with https://github.com/galaxyproject/galaxy/pull/25233
  merged into it (merge commit `717d232283bd`), plus the follow-up branch `tool_patches_25.1_followups` (on
  release_25.1; no pull request yet) merged into the API branch
- Commit: `b9c7cbb60b2a017243dee672d2a68ea71f084e9f`
- Commit date: 2026-12-18T21:46:08Z
- License: Galaxy's license (MIT for work contributed from 2021-04-07, Academic Free License 3.0 before), its
  `LICENSE.txt` at that commit copied to [`LICENSE.txt`](LICENSE.txt)
- Local changes: none

**Never edit the vendored files by hand.** Change Galaxy, then re-sync:

```sh
make vendor-sync GALAXY_REF=<full commit SHA> [GALAXY_REMOTE=<git URL>]
```

`tools/vendor_sync.py` fetches only `lib/galaxy/tool_util/patches/` and `LICENSE.txt` at that commit (a shallow,
blob-less git fetch into a temporary directory; a commit reachable only from a pull request head works), replaces
`galaxy_tool_patches/` and `LICENSE.txt`, and rewrites the commit and commit date above. It checks everything, this
file's two lines included, before it replaces anything, so a failed sync leaves the old copy whole. Running it at the
vendored commit changes nothing. `make parity` then reports where the package and our tooling disagree.

## Exit plan

When a galaxy-tool-util release ships `galaxy.tool_util.patches`:

1. Bump the galaxy-tool-util pin in `requirements-ci.txt`.
2. Delete `tools/_vendor/` (this file, `__init__.py`, the copy and its license), `tools/vendor_sync.py`, the
   `vendor-sync` Makefile target and its variables, and the sync tests in `tests/test_galaxy_patches.py`.
3. Drop the fallback from `tools/galaxy_patches.py` (and its `TYPE_CHECKING` imports of `_vendor`), and its tests.
4. Remove the config that leaves the copy out: `pyproject.toml`'s ruff `extend-exclude` entry, mypy `exclude` and the
   `_vendor.*` mypy override; `.pre-commit-config.yaml`'s ruff excludes, where the repository has one.
5. Remove the doc entries for it: `README.md`'s `tools/_vendor/` line and any sentence on the copy's license; `make
   vendor-sync` and "never edit `tools/_vendor/`" in the agent rules (`AGENTS.md` or `CONTRIBUTING.md`); and, where the
   repository has them, the rows for `tools/vendor_sync.py` and the vendored copy in the authoring guide's tool table.
