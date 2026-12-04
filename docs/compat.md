# Compat patches

A compat patch keeps an older tool version working after a Galaxy release changed behaviour the tool relied on. It is a small edit to the tool XML that restores what the job did before, with byte-identical outputs. [CONTRIBUTING.md](../CONTRIBUTING.md#add-a-compat-patch) says how to write one.

Every compat patch is `kind: compat` and `reproducibility: identical`, and is gated on the Galaxy release series that made the change (`needed_from`). A Galaxy before that series reports the ops as `skipped` and sees the tool unchanged. Each file's `reproducibility_doc` says which jobs it affects.

## The patches

All of the patches here are gated on the 26.1 series (`needed_from: '26.1'`).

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

## What the Galaxy changes broke

- **#25005**: Galaxy 26.1 collects a named or `from_work_dir` output only from inside the job directory. These tools linked an input dataset (or, for `stacks2_shortreads`, the output dataset itself) into the job directory and wrote the output through that link, so the jobs fail. The patches copy the input instead of linking it (`stacks2_shortreads` creates the empty file the tool saw through the link): the tool writes the same bytes, and the input dataset is no longer modified.
- **#23404**: Galaxy 26.1 requires a discovered output file to resolve inside its discovery directory. `vpt_segment` linked its configfile and moved the link into the directory its `vpt_config_out` collection discovers; the link resolves outside that directory, so every job fails. The patch copies the configfile instead, so the discovered element has the same bytes.
