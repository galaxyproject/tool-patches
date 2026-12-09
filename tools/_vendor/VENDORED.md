# Vendored code

## galaxy_tool_patches

`galaxy_tool_patches/` is a copy of Galaxy's tool patch package, `galaxy.tool_util.patches`: the patch file model and
its validation, the op engine, check evaluation, selector rules, keys and collection loading. Galaxy is the source of
truth for the tool patch format. Until a galaxy-tool-util release ships the package, this repository carries the copy;
`tools/galaxy_patches.py` imports the installed package when galaxy-tool-util has it, else this copy, and all of our
code reaches the package through that module.

- Source: https://github.com/galaxyproject/galaxy, `lib/galaxy/tool_util/patches/`
- Pull request: https://github.com/galaxyproject/galaxy/pull/25233
- Commit: `bf2b81bb6e3711854e4c051b8bef942bf4ddc76c`
- Commit date: 2026-12-08T20:50:22Z
- License: Galaxy's license (MIT for work contributed from 2021-04-07, Academic Free License 3.0 before), its
  `LICENSE.txt` at that commit copied to [`LICENSE.txt`](LICENSE.txt)
- Local changes: none

**Never edit the vendored files by hand.** Change Galaxy, then re-sync:

```sh
make vendor-sync GALAXY_REF=<full commit SHA> [GALAXY_REMOTE=<git URL>]
```

`tools/vendor_sync.py` fetches only `lib/galaxy/tool_util/patches/` and `LICENSE.txt` at that commit (a shallow,
blob-less git fetch into a temporary directory; a commit reachable only from a pull request head works), replaces
`galaxy_tool_patches/` and `LICENSE.txt`, and rewrites the commit and commit date above. Running it at the vendored
commit changes nothing. `make parity` then reports where the package and our tooling disagree.

Exit plan: when a galaxy-tool-util release ships `galaxy.tool_util.patches`, bump the galaxy-tool-util pin in
`requirements-ci.txt`, delete `tools/_vendor/` (this file, the copy and its license) and `tools/vendor_sync.py` and the
`vendor-sync` target, and drop the fallback from `tools/galaxy_patches.py`.
