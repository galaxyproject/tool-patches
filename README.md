# tool-patches

Tool patches for Galaxy: declarative patches for installed Galaxy tool versions. A patch edits the macro-expanded tool XML when Galaxy loads the tool, without changing the tool's version. Galaxy reads this repository as a **tool patch collection**, which needs a Galaxy with tool patch support (the `tool_patch_paths` option below). On an older Galaxy, or a Galaxy that doesn't list the collection, the tools load as they always did.

## Kinds of patches

Each patch file has a `kind`, and Galaxy applies and reports each kind on its own. The collection holds compat patches today; the other kinds are coming.

- **Compat** (`kind: compat`): keeps an older tool version working after a Galaxy release changed behaviour it relied on, with byte-identical job outputs. Gated on the Galaxy release series that made the change. The current patches restore tools that Galaxy 26.1 broke; [docs/compat.md](docs/compat.md) lists them.
- **Security** (`kind: security`, forthcoming): backports a security fix, usually a merged upstream fix, to tool versions that are already installed, without changing their version strings. Each patch states how far it can change what a job does, and sites cap that with `tool_patch_reproducibility` (below). It will also carry [checks](docs/format.md#checks): what must be absent from, or present in, the loaded tool, so Galaxy can tell whether the hole is closed.
- **python2to3** (`kind: python2to3`, forthcoming): rewrites the Python 2 code in an old tool's Cheetah templates as Python 3, proven to render the same, so Galaxy no longer has to convert it at run time and the template can be checked by static review.

## How Galaxy uses it

1. Get the collection onto the Galaxy server: clone this repository (or copy a release of it) somewhere Galaxy can read.
2. List it in `galaxy.yml`:

   ```yaml
   galaxy:
     tool_patch_paths:
       - /srv/galaxy/tool-patches
   ```

   `tool_patch_paths` is an ordered list of collection directories (`builtin` names the collection shipped with Galaxy). Relative paths resolve against Galaxy's configuration directory (`config_dir`).
3. Restart every Galaxy process. Collections are read once per process, so an update to this repository takes effect when the processes restart.

Galaxy matches each installed tool by its Tool Shed owner, repository, tool id and version, applies the patch right after macro expansion, and reports the patch state (`applied`, `already_applied`, `mismatch` or `skipped`) to admins in the tool API and the startup log. The patch's anchors decide whether it applies: a tool whose content already has the fix reads `already_applied`, and one whose content differs reads `mismatch` and loads unpatched.

When Galaxy can't read the collection, it doesn't start, and when it can't read a tool's security patch, it doesn't load that tool ([Files Galaxy can't read](docs/format.md#files-galaxy-cant-read)). Both come with [galaxyproject/galaxy#25512](https://github.com/galaxyproject/galaxy/pull/25512), which isn't merged yet. If a server fails to start after an update of this collection, upgrade Galaxy or go back to the collection version you had.

Two site options cap what Galaxy applies ([Reproducibility](docs/format.md#reproducibility) has the details); neither affects the current compat patches:

- `tool_patch_reproducibility` (default `ordinary_inputs`): the highest reproducibility impact a patch may have. Every compat patch is `identical`, the lowest level, so any setting applies them.
- `tool_patch_dependency_changes` (default `true`): whether patches may change a tool's dependencies, the packages and containers it runs with. No patch here touches dependencies.

## Contributing

Found an older tool that Galaxy 26.1 (or a later release) broke, where a small edit to the tool XML restores the old behaviour with identical outputs? See [CONTRIBUTING.md](CONTRIBUTING.md). The file format is in [docs/format.md](docs/format.md).

```sh
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-ci.txt
make lint        # ends with "N files, 0 with problems"
```

## Layout

```
collection.yml   name, CalVer version, format_version, digest over patches/
patches/         one .yml per tool version; the path is the key
  <owner>/<repo>/<tool_id>/<version>.yml
docs/format.md   the file format and the lint rules
docs/compat.md   the compat patches, by Galaxy change
tools/           lint, check and apply (tools/checker.py), on Galaxy's tool patch package (tools/galaxy_patches.py)
tools/_vendor/   Galaxy's tool patch package, vendored until galaxy-tool-util ships it (VENDORED.md)
tests/           tests of the lint rules (make test); make parity compares Galaxy's package with our tooling
index.html       the documentation site (make docs-serve), with _sidebar.md and .nojekyll
```

## License

MIT; see [LICENSE](LICENSE). `tools/_vendor/` holds Galaxy's code under Galaxy's license, in `tools/_vendor/LICENSE.txt`.
