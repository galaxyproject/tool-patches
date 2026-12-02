# tool-patches

Tool patches for Galaxy: declarative patches for installed Galaxy tool versions. A patch edits the macro-expanded tool XML when Galaxy loads the tool, without changing the tool's version. Galaxy reads this repository as a **tool patch collection**, which needs a Galaxy with tool patch support (the `tool_patch_paths` option below). On an older Galaxy, or a Galaxy that doesn't list the collection, the tools load as they always did.

The collection currently holds compat patches: they keep older tool versions working after Galaxy 26.1 changed behaviour they relied on, and leave job outputs byte-identical.

## What's in it

Every patch is `kind: compat`, `reproducibility: identical`, and gated on the 26.1 series (`needed_from: '26.1'`): a Galaxy before 26.1 reports the ops as `skipped` and sees the tools unchanged.

| Galaxy change | Tool (Tool Shed repository) | Versions |
|---|---|---|
| [galaxyproject/galaxy#25005](https://github.com/galaxyproject/galaxy/pull/25005), "Keep named and from_work_dir outputs inside the job directory" | `bgruening/hicexplorer_hiccorrectmatrix` | 3.3.1.0, 3.4.1.0, 3.4.2.0, 3.4.3.0, 3.6+galaxy0 |
| | `bgruening/hicexplorer_hicmergematrixbins` | 3.3.1.0, 3.4.1.0, 3.4.2.0, 3.4.3.0, 3.6+galaxy0, 3.6+galaxy1, 3.7.2+galaxy0 |
| | `bgruening/hicexplorer_hictransform` | 3.3.1.0, 3.4.1.0, 3.4.2.0, 3.4.3.0, 3.6+galaxy0, 3.6+galaxy1, 3.7.2+galaxy0 |
| | `iuc/crispr_studio` | 1+galaxy0 |
| | `iuc/sourmash_index` | 4.9.4+galaxy0 |
| | `iuc/stacks2_shortreads` | 2.4+galaxy1 |
| | `iuc/stacks_populations` | 1.46.0, 1.46.1, 1.46.2 |
| | `iuc/trinotate` | 3.0.1.0, 3.1.1, 3.2.1, 3.2.2+galaxy0 |
| [galaxyproject/galaxy#23404](https://github.com/galaxyproject/galaxy/pull/23404) (commit 64360a61721), "Harden tool-provided dynamic output collection" | `bgruening/vpt_segment` | 1.3.0+galaxy0, 1.3.0+galaxy1, 1.3.0+galaxy2, 1.3.0+galaxy3, 1.3.0+galaxy4 |

- **#25005**: Galaxy 26.1 collects a named or `from_work_dir` output only from inside the job directory. These tools linked an input dataset (or, for `stacks2_shortreads`, the output dataset itself) into the job directory and wrote the output through that link, so the jobs fail. The patches copy the input instead of linking it (`stacks2_shortreads` creates the empty file the tool saw through the link): the tool writes the same bytes, and the input dataset is no longer modified.
- **#23404**: Galaxy 26.1 requires a discovered output file to resolve inside its discovery directory. `vpt_segment` linked its configfile and moved the link into the directory its `vpt_config_out` collection discovers; the link resolves outside that directory, so every job fails. The patch copies the configfile instead, so the discovered element has the same bytes.

Each file's `reproducibility_doc` says which jobs are affected.

## How Galaxy uses it

1. Get the collection onto the Galaxy server: clone this repository (or copy a release of it) somewhere Galaxy can read.
2. List it in `galaxy.yml`:

   ```yaml
   galaxy:
     tool_patch_paths:
       - /srv/galaxy/tool-patches
   ```

   `tool_patch_paths` is an ordered list of collection directories (`builtin` names the collection shipped with Galaxy). Relative paths resolve against Galaxy's working directory.
3. Restart every Galaxy process. Collections are read once per process, so an update to this repository takes effect when the processes restart.

Galaxy matches each installed tool by its Tool Shed owner, repository, tool id and version, applies the patch right after macro expansion, and reports the patch state (`applied`, `already_applied`, `mismatch` or `skipped`) to admins in the tool API and the startup log. The patch's anchors decide whether it applies: a tool whose content already has the fix reads `already_applied`, and one whose content differs reads `mismatch` and loads unpatched.

Two site options cap what Galaxy applies; neither affects the current patches:

- `tool_patch_reproducibility` (default `ordinary_inputs`): the highest reproducibility impact a patch may have. Every patch here is `identical`, the lowest level, so any setting applies them.
- `tool_patch_requirement_changes` (default `false`): whether patches may change a tool's requirements. No patch here touches requirements.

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
tools/           lint, check and apply (tools/checker.py) and the evaluation engine
index.html       the documentation site (make docs-serve), with _sidebar.md and .nojekyll
```

## License

MIT; see [LICENSE](LICENSE).
