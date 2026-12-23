# Patch file format

This is the reference for `format_version: 1` as this collection uses it. Galaxy's tool patch package (`tools/galaxy_patches.py`) defines the format and validates it; `tools/checker.py lint` reports Galaxy's verdict with Galaxy's messages, then this collection's own rules, with constants from `tools/spec.py`; the [Lint](#lint) section at the end lists them.

The format is shared with Galaxy's tool patch support (`lib/galaxy/tool_util/patches`). It defines four file kinds, `compat`, `security`, `python2to3` and `mixed` ([Kinds](#kinds)), plus optional fields such as `advisory` and [`checks`](#checks). This collection holds `kind: compat` files today, and lint accepts nothing else; security and python2to3 patches are coming. The fields, ops and lint rules below are the compat subset. [Reproducibility](#reproducibility) spells out what each kind may change about a job, and what Galaxy does with that, for every kind.

<a id="collection-layout"></a>
## Layout of the collection

| Path | What it is |
|---|---|
| `collection.yml` | `name`, `version` (CalVer), `format_version: 1`, `digest` |
| `patches/<owner>/<repo>/<tool_id>/<version>.yml` | one patch file per tool version; the path is the key |
| `docs/`, `tools/`, `Makefile`, `.github/` | for contributors; Galaxy never reads them |

Galaxy reads `collection.yml` and `patches/` only, once per process at startup.

### collection.yml

`collection.yml` has exactly the keys `name`, `version`, `format_version` and `digest`.

- `version` is a quoted CalVer date, `"YYYY.MM.DD"`. Set it to the current date in any commit that changes a file under `patches/`. Commits on the same day share one version. Changes to docs or tools alone don't bump it.
- `digest` is the digest Galaxy computes for the collection: a sha256 over every patch file Galaxy reads under `patches/` (exclusions files and `_lost_and_found/` left out), in path order: for each file, the path relative to the repository root, a NUL byte, and the raw sha256 of the file's bytes; then a NUL byte, `codes.yml`, a NUL byte and the hex sha256 of `codes.yml` (empty, as this collection has none). `make digest` prints the current value, from Galaxy's own code; lint reports `digest is stale (run make digest)` when the stored one differs, and `Galaxy can't read the collection, so lint can't compute its digest: <Galaxy's error>` when Galaxy can't read `collection.yml` (a `format_version` other than 1 is reported once, as that). Galaxy doesn't read this field: it is there so that a reviewer sees every change to `patches/` reflected in `collection.yml`.

<a id="kinds"></a>
## Kinds

| Kind | Status | What it does | Reproducibility |
|---|---|---|---|
| `compat` | in this collection | keeps an older tool version working after a Galaxy release changed behaviour it relied on. Gated on that release series by `needed_from` | always `identical` |
| `security` | forthcoming | backports a security fix, usually one upstream merged into a later version, to tool versions that are already installed, without changing their version strings. Where a version can't be patched, the file carries an `advisory` instead | any level: the fix may have to change what some jobs do |
| `python2to3` | forthcoming | rewrites the Python 2 code in a tool's Cheetah templates (the command, or a named template configfile) as Python 3, so Galaxy doesn't have to convert it when it renders the template, and static review can read it. Only `replace_text` ops on those templates, and no `needed_from` or `galaxy_change` | always `identical`, proven for each template |
| `mixed` | forthcoming | ops of two or more kinds in one file. Each kind is evaluated, applied and reported on its own, python2to3 first, then security, then compat, each on the result of the ones before; a `mismatch` of one kind doesn't block another. Lint reads the whole file by those units ([Mixed files](#mixed-files)) | the file's level describes its security ops; its compat and python2to3 ops are `identical` |

## Keys and paths

The file path is the key, so a tool version has exactly one file.

| Tool | Path |
|---|---|
| Tool Shed tool | `patches/<owner>/<repo>/<tool_id>/<version>.yml` |
| Not from a Tool Shed | `patches/_local/<tool_id>/<version>.yml` |

- Owner, repository, tool id and version come from the tool's guid (`<shed host>/repos/<owner>/<repo>/<tool_id>/<version>`). The shed host is dropped. A Tool Shed tool never matches a `_local` key.
- Segments are stored verbatim, case included, and matched exactly. There is no path encoding.
- The version must match `^[A-Za-z0-9][A-Za-z0-9._+~-]*$`.
- `_local` tool ids can't start with `CONVERTER_` or `__`: Galaxy's bundled tools never get keys.
- Only files ending in `.yml` are read.

<a id="header"></a>
## Header

A patch file may start with YAML comment lines: the header, every line before the first line that doesn't start with `#`. It is optional prose for the reader, such as the Galaxy change in a sentence. No tool takes anything from it, and Galaxy ignores it.

```yaml
# compat for Galaxy PR #25005 (from_work_dir outputs must stay inside the job directory), needed from the 26.1 series
```

Everything a tool reads is a field: the contents a file was written for are in [`provenance`](#provenance), and the state an upstream merge reads is the entry's [`merge_state`](#upstream). Lint refuses a comment shaped like metadata, in the header or anywhere else in the file, a whole line or the end of one, and names the field that holds it here: a comment containing `authored against`, `merge state:`, `review finding (`, `advisory (review finding` or `_lost_and_found:`, or a `dropped:` or `variant:` note at its start or after `;`, `,` or `(`, in any case and with any spacing. The list is shared with Galaxy's other patch collections, so some of its shapes have no field in this one; lint says those aren't written in a comment. Lines inside a multi-line value, such as a `##` Cheetah comment in an `old` or `new`, are content, not comments.

<a id="top-level-fields"></a>
## Top-level fields

A key Galaxy doesn't know is reported (Galaxy ignores it), and so is a field of Galaxy's format this collection doesn't take (`changes_dependencies`, `fixes`, `script_sha256`, `advisory`). Files list the fields in this order (`spec.TOP_LEVEL_ORDER`), and lint reports a file that doesn't. Galaxy refuses a field written as null (YAML's `~`, or a key without a value), in metadata too: leave an optional key out (`Input is null; leave the key out`) and give a required one a value (`Input is null; give the key a value`). A null on a required key of an `upstream` or `galaxy_change` entry (`merge_commit: ~`, `repo: ~`) makes the file invalid, at that key; the entry isn't dropped as it is for a wrongly typed value. A null list entry is refused the same way: leave the entry out. It reads each value with its YAML type, so `format_version: 1.0` or `true` isn't `1`, and `vulnerable: 1` isn't `true`.

<a id="adding-fields"></a>
**Adding a field.** Lint reports every key Galaxy ignores, `param_model` aside. Galaxy, from the pull request [galaxyproject/galaxy#25233](https://github.com/galaxyproject/galaxy/pull/25233) (merged into release_25.1 at 717d232283b and carried to Galaxy's later branches; not yet in a release), loads a file strictly only where a mistake would change what it applies:

- **Strict:** the ops, the [checks](#checks), the file's `kind` and `format_version`, and the fields that gate the ops (`needed_from`, `reproducibility`, `reproducibility_doc`), with the rules tying them to the ops. Galaxy can't read a file with an invalid one, and [refuses the tool](#files-galaxy-cant-read) when the file may hold a security change.
- **Lenient:** an unknown key at the top level or inside an `upstream` or `galaxy_change` entry is ignored, with one warning per file naming what was left out. A wrongly typed `upstream`, `galaxy_change`, `reproducibility_reason` or `provenance` is dropped (of `upstream` and `galaxy_change`, only the bad entries), and named in the same warning. A null is never dropped: a field written as null, a required key of an entry included (`upstream[0].merge_commit: Input is null; give the key a value`), or a null entry of a list (`upstream: [~]`, and in `galaxy_change`, `ops` and `checks`), makes the file invalid, each reported where it is (`upstream[0]: Input is null; leave the entry out`). An unknown upstream `merge_state` reads as `mismatch`.
- **Lint only:** rules about how a file is written, such as `reproducibility_reason` against the level and the shape of `upstream` entries. Galaxy enforced some of them when it loaded a file, until its lenient loading; this collection's lint carries those too ([Lint](#lint)). Lint also reports what Galaxy ignores or drops, so a file this collection holds loads without a warning, except one that carries `param_model`, which Galaxy names in its warning as a key it ignores.

So **a new field that changes whether or how ops apply goes inside `ops`, where Galaxy is strict, or needs a `format_version` bump**: as a new top-level or entry key, an older Galaxy would ignore it as an unknown key and apply the ops anyway (Galaxy's patch file model says the same, from its commit 34cfd0f5145). **A new op type, check type or key in either takes tools offline on older servers:** a Galaxy that doesn't know it can't read the file, and a Galaxy that doesn't know a new `format_version` doesn't start with the collection listed ([Files Galaxy can't read](#files-galaxy-cant-read)). Plain metadata, which no Galaxy decision reads, can be added freely (to `tools/spec.py` as well, for lint).

| Field | Type | Required | Rules |
|---|---|---|---|
| `format_version` | int | yes | `1` |
| `kind` | `compat` | yes | the only kind lint accepts today |
| `needed_from` | quoted `"YY.N"` | yes | see [needed_from](#needed_from) |
| `galaxy_change` | list | yes | see [galaxy_change](#galaxy_change) |
| `upstream` | list | no | see [upstream](#upstream); `[]` and omitting it mean the same |
| `reproducibility` | `identical` | yes | compat ops never change job results; see [Reproducibility](#reproducibility) |
| `reproducibility_doc` | string | yes | which jobs the patch affects and how; non-empty, not `TODO` |
| `reproducibility_reason` | string | yes, as `identical` is below every [proposed level](#security-the-fix-may-change-what-jobs-do) | one sentence on why the outputs are unchanged; non-empty, not `TODO` |
| `param_model` | `unknown` | no | deep lint doesn't report the parameter model of the unpatched tool as one that can't be built; Galaxy ignores the field, and a patch that changes a parameter model it can build doesn't apply either way |
| `ops` | list | yes | non-empty; see [Ops](#ops) |
| `checks` | list | no; required when security ops use `remove_element` | security files, and mixed files' security units, only; so lint refuses it in this collection today; see [checks](#checks) |
| `provenance` | mapping | yes | the contents the file was written for; string keys only (Galaxy drops a `provenance` with others, such as an unquoted `on:`); see [provenance](#provenance) |

<a id="needed_from"></a>
### needed_from

The first Galaxy release series whose change breaks the unpatched tool.

- A quoted string `"YY.N"`, such as `"26.1"`; never a point release or a list. YAML reads an unquoted `26.1` as a number, and lint rejects that.
- It is a gate. Galaxy evaluates the ops only when its own series is at or above it (dev counts as the next series). Below it, the ops are `skipped`, so older Galaxy servers see byte-identical tools.
- Each release branch is assumed to be at its latest point release. A change backported to an older branch is recorded at that branch's series.
- An op may carry its own `needed_from`, next to the op type, which overrides the file's value for that op.

<a id="galaxy_change"></a>
### galaxy_change

A non-empty list of the Galaxy changes that made the ops necessary. Each entry has `repo` (`owner/name`), and `pr` (a positive integer) and `commit` (7 to 40 lowercase hex digits), both optional, as in Galaxy's format: an entry names its change by one of them, or both.

```yaml
galaxy_change:
- repo: galaxyproject/galaxy
  pr: 25005
```

The changes this collection covers today are both in the 26.1 series: [galaxyproject/galaxy#25005](https://github.com/galaxyproject/galaxy/pull/25005), "Keep named and from_work_dir outputs inside the job directory", recorded as `pr: 25005`; and [galaxyproject/galaxy#23404](https://github.com/galaxyproject/galaxy/pull/23404), "Harden tool-provided dynamic output collection", recorded by its commit, `commit: 64360a61721e1221e046e9519fbcfbd2aacec633`.

<a id="upstream"></a>
### upstream

The tool's own upstream PRs that made the same fix on a later version. Each entry has `repo`, `pr` and `merge_commit` (40 hex digits), and optionally the keys below. They are written in the order `kind`, `repo`, `pr`, `merge_commit`, `subset`, `dropped`, `variant`, `merge_state`.

| Key | Rules |
|---|---|
| `kind` | the kind of fix the PR made; `compat` in this collection |
| `subset` | `true` when the patch takes only part of the PR; written only as `true` |
| `dropped` | with `subset: true`: what the patch leaves out of the PR, and why. A non-empty string |
| `variant` | with `subset: true`: how the patch's fix differs from upstream's code. A non-empty string |
| `merge_state` | `applied` or `mismatch`: the state the file reads at this entry's `merge_commit`, when the upstream fix took another approach. Absent means `already_applied` |

An entry with `subset: true` needs at least one of `dropped` and `variant`, and neither is allowed without it. They are separate because a part left out and a fix done differently call for different scrutiny.

```yaml
upstream:
- repo: galaxyproject/tools-iuc
  pr: 6112
  merge_commit: 8586409c5f329eaf75902eedc3d29a6e82560788
  merge_state: applied
```

Deep lint evaluates the file at each entry's `merge_commit`, at the paths of the file's [`provenance.authored_against`](#provenance) contents in the same repository, and expects the entry's `merge_state`, or `already_applied` when it has none. Each entry is judged by its own state; in a `mixed` file, an entry with a `kind` is judged on that kind's ops.

<a id="checks"></a>
### checks

What must be absent from, or present in, the tool Galaxy loads: the vulnerable construct a security fix removes, or the guard it adds. A file's ops say how to close a hole; its checks say how to tell that the hole is closed, whoever closed it. Galaxy reads them, so they sit with the fields Galaxy reads, directly after `ops`.

```yaml
checks:
- absent:
    path: command
    pattern: \$[!*]?[{(\[]?[ \t]*input1\.element_identifier\b
    reason: The input's element identifier reaches the shell unsanitized.
```

This check is for Galaxy's test tool `identifier_single_unsanitized`, whose command's first line, `echo 'identifier $input1.element_identifier' > 'output1';`, reads the identifier raw. The pattern finds the identifier in every placeholder spelling Cheetah renders the same (`$x`, `${x}`, `$(x)`, `$[x]`, with an optional `!` or `*` after the `$` and spaces inside the bracket). It also fails on Galaxy's fixed fixture, `identifier_single_unsanitized_fixed`, which starts `#set $clean_identifier = $input1.element_identifier.replace(".", "_")`: replacing dots doesn't clean the quote or the other shell characters, so that fixture still lets them reach the shell, and a check that passed it would be telling the fix by its spelling. A fix that cleans the value with a real cleaning call passes a check that steps over that call ([CONTRIBUTING.md](../CONTRIBUTING.md#write-a-check) has one).

A fix that lives only in the inputs, such as a validator added to a parameter, leaves the command as it was, so there is no construct to forbid. Its check says what must be there instead. For a made-up tool whose text parameter `sample_name` reaches the command, and a fix that adds `<validator type="regex">^[A-Za-z0-9_.-]+$</validator>` to it:

```yaml
checks:
- present:
    path: inputs//param[@name='sample_name']/validator
    pattern: ^\^\[A-Za-z0-9_.-\]\+\$$
    reason: The sample name has no validator keeping it out of the shell.
```

The pattern matches the validator's whole text and is anchored at both ends, so a validator that lets everything through (`^[\s\S]*$`) or one without the fix's end anchor fails the check.

A guard the fix relies on can itself be switched off. Galaxy reads a `sanitize` attribute in two places: on a `<sanitizer>` element, which a false value switches off, and on an `<options>` element directly under `<tool>`, which can turn off sanitizing for every parameter of the tool, `<sanitizer>` elements included (only a false value does). (There is no `sanitize` attribute on `<param>`, and a select parameter's own `<options>` is a different element.) Galaxy reads the value as true only when it is `true`, `yes`, `on` or `1`, in any case; any other value switches sanitizing off. If the same made-up fix adds `<sanitizer invalid_char="">` (with the characters it keeps as children) to `sample_name`, a `present` check on `inputs//param[@name='sample_name']/sanitizer[1][@invalid_char='']` still passes when a variant writes `sanitize="False"` on it. An `absent` check without a `pattern` closes that gap:

```yaml
checks:
- present:
    path: inputs//param[@name='sample_name']/sanitizer[1][@invalid_char='']
    reason: The sample name has no sanitizer keeping it out of the shell.
- absent:
    path: inputs//param[@name='sample_name']/sanitizer[@sanitize]
    reason: The sample name's sanitizer can be switched off.
- absent:
    path: options[@sanitize]
    reason: The tool's parameter sanitizing can be switched off.
```

`[@sanitize]` selects the element when the attribute is there at all, whatever its value. An attribute test in a selector compares the value exactly, while Galaxy's reading of it doesn't, so one test per spelling Galaxy reads as false would miss the others. A tool that writes `sanitize="True"` explicitly fails these checks; deep lint shows it on the contents it evaluates, and a check per false spelling that occurs there is the fallback. A `path` is relative to the tool, so `options[@sanitize]` reads only the tool's own `<options>`.

`checks` is a non-empty list. Each check is a mapping with one key, the check type, like an op: `absent` or `present`; a file may carry both. The body's keys are written in this order, all strings:

| Key | Types | Rules |
|---|---|---|
| `within` | `present`, optional | the elements to check under: a selector, as `path` is; non-empty. With it, `path` is relative to each element `within` selects. Lint refuses it on `absent` |
| `path` | both, required | the element(s) to read: a selector with the semantics of an op's `path` ([Ops](#ops)), on the macro-expanded tool; not `''`. With a `pattern`, it can't select the tool root (`.`, `./.`, `inputs/..`; under `within`, read from each element `within` selects), whose own text is only the white space before its first child. The check reads each matched element's own text, the text `replace_text` reads (lxml `.text`; an element without text reads as an empty string). Attribute predicates (`[@name='x']`) select elements, as in ops; nothing reads an attribute's value as text |
| `pattern` | both, optional | a Python regular expression, applied with `re.search` and no flags; inline flags such as `(?i)` are the author's business. It must be non-empty and compile |
| `reason` | both, required | one sentence, what Galaxy shows when the check fails: the exposure, not how to exploit it. Not blank, not `TODO` |

**Evaluation.**

- An `absent` check fails when its `pattern` is found in the text of any element its `path` matches, and passes otherwise, including when the path matches no element. Without a `pattern`, it fails when its path matches any element, and passes when it matches none. What it shows for a failure is the text its pattern matches or, without a pattern, each element its path matches, named by its path in the tool and its start tag (`/tool/inputs/param[2]/sanitizer <sanitizer sanitize="False">`). A `present` check with `within` that fails names each element of `within` without a match the same way.
- A `present` check passes when some element its `path` matches has text in which its `pattern` is found, or, without a `pattern`, when its path matches any element. It fails otherwise, including when the path matches no element.
- A `present` check with `within` passes when **every** element `within` selects has such a match of `path` (and `pattern`) under it, and also when `within` selects nothing. It fails when one of them has none. `within: .//param[@type='text']` with `path: validator` asks for a validator on every text parameter; `within: .//param[@name='sample_name']` asks for one where that parameter exists, and passes where a later version drops it.
- A `present` check reads a parameter's first `<sanitizer>` only. Galaxy reads a parameter's sanitizer as its first `<sanitizer>` child and ignores any later one, so a guard found in a second sanitizer would pass the check while Galaxy doesn't apply it. Each step of a `present` check's `path` or `within` whose tag is `sanitizer` takes `[1]` as its first predicate: `sanitizer[1][@invalid_char='']` is the first sanitizer when it has that attribute (written the other way round, `sanitizer[@invalid_char=''][1]` would be the first sanitizer that has it in XPath; with `[1]` first, the reading doesn't depend on the selector engine), and `.//sanitizer[1]/valid` reaches only first sanitizers' `valid`. Lint refuses another spelling. `absent` checks, such as the switch checks above, read every sanitizer, the stricter reading.
- A `present` check never counts an element whose `negate` attribute is true as a match. A validator with `negate="true"` inverts its test: it lets through what its expression keeps out, so it is no guard. The value is read as Galaxy reads a validator's `negate`: `true`, `yes`, `on`, `y`, `t` or `1`, in any case, surrounding whitespace ignored. Any other value, or no attribute, isn't negated. This holds for whatever element `path` matches, so a negated validator never satisfies the check, with or without a `pattern`; with `within`, a negated element under a site isn't that site's guard, and a non-negated match beside it still is. `absent` checks read every element their path matches, negated or not.

When all of a file's checks pass, the hole is closed in the loaded tool.

**Which files.** A `security` file with ops, or a `mixed` file with security ops, whose checks belong to its security unit; a mixed file's compat and python2to3 units have none. No other file may carry checks: not `compat` or `python2to3` files, and not a security file with only an `advisory`. A file whose security ops use `remove_element` must carry checks: Galaxy reads a removal whose `path` selects nothing, a mistyped one included, as already applied, so only a check on the tool it loads catches that mistake. A `remove_element` op of another kind doesn't need them. This collection holds compat files only, so lint refuses `checks` in every file here today.

**What Galaxy does with them** (the pull request [galaxyproject/galaxy#25233](https://github.com/galaxyproject/galaxy/pull/25233), merged into release_25.1 at 717d232283b). Ops stay first-collection-only: Galaxy applies the ops of the first collection in `tool_patch_paths` that has a file for the key. Checks come from *every* collection with a file for the key, shadowed ones included, and run on the tool Galaxy finally loads, whatever patched it: this collection, a site's own collection listed first, an admin's edit, or an upstream fix. So a security fix dropped for any reason (a readable site file listed first, a `mismatch`, a [reproducibility cap](#what-galaxy-does-with-the-level)) still shows. A failing check gives the tool the security state `exposed`, with the check's `reason`; it is a report, and the tool still loads. A passing check after a `mismatch` means the hole was fixed some other way.

**Status.** #25233 runs checks: both types, `within`, an optional `pattern` on both, the negate rule (on `present` checks only), checks gathered from every collection's file, and the state `exposed`, as a report only. It is merged into release_25.1 (merge 717d232283b) but in no Galaxy release yet, and no file with `checks` goes into `main` until the maintainers say so.

**Deep lint** evaluates each check on the security contents the file names (see [Lint](#lint)):

1. each check with a `pattern`, and each `present` check, fails on each `provenance.authored_against` content without a `kind` or with `kind: security`: the hole is there in what the file was written for, and a check that passes there can't tell the hole from the fix. An `absent` check without a `pattern` may pass there, since it can guard a guard the fix adds, such as the sanitizer above, which the authored content lacks; but only when deep lint proves it can fail. Its `path` must end in an attribute test, `[@a]` or `[@a='v']`. Without that test the path selects the elements to switch: where it selects some in the patched tool, setting `a` on all of them (to `False` for `[@a]`, to `v` for `[@a='v']`) must make the check fail; where it selects none and is a single step under the tool, such as `options`, adding that element under the tool with `a` set the same way (`<options sanitize="False"/>`) must. Otherwise, as with a misspelt parameter name that selects nothing anywhere, the check must fail on the authored contents like any other. At least one of the file's checks fails on each of those contents, so a file can't consist only of guards that never fire;
2. each check passes on the tool loaded from each of those contents, with all of the file's units applied (each on the result of the ones before, as Galaxy applies them), and, in a mixed file with compat ops, on the tool loaded with its compat ops left out, as a Galaxy below their `needed_from` loads it: a check must not pass only because a compat op ran;
3. each check passes on the content at the `merge_commit` of each `upstream` entry without a `kind` or with `kind: security`, whatever its `merge_state`: the upstream fix must pass the check, and a `mismatch` merge that passes is the "fixed some other way" case. A check whose hole those merges leave open is listed in [`provenance.open_upstream`](#open_upstream) and must fail there instead.

[CONTRIBUTING.md](../CONTRIBUTING.md#write-a-check) says how to write a check. Not in the format yet: a site's waiver of a failing check, check kinds on single ops, a field for regular expression flags, selectors that read attribute values, and checks on files with only an `advisory`.

<a id="provenance"></a>
### provenance

The collection's own metadata about the file, last in the file. Galaxy reads the key but doesn't validate what is in it. Its keys are `authored_against` and, in a file with checks, `open_upstream`, in that order. `authored_against` is a non-empty list of the contents the file was written for, each one the tool as it is in a content repository. In this collection every entry is a git commit:

| Key | Rules |
|---|---|
| `repo` | the content repository, `owner/name` |
| `commit` | the full sha, 40 lowercase hex digits |
| `path` | the tool's path in the repository, relative to its root |
| `kind` | `security`, `compat` or `python2to3`; only in a `mixed` file, which lint accepts once this collection takes mixed files. The content is then checked for that kind's ops only; without `kind`, for the whole file, read by its units ([Mixed files](#mixed-files)) |

The keys are written in that order. The shared format also has Tool Shed entries (`tool_shed`, a changeset of the key's own Tool Shed repository, and `path`); this collection's contents are git commits, so lint refuses them here.

```yaml
provenance:
  authored_against:
  - repo: galaxyproject/tools-iuc
    commit: 9f0aeaf0d0b3d2d3ef48549db9a49e6a6fe4813f
    path: tools/hicexplorer/hicMergeMatrixBins.xml
```

List each content the file was checked on; deep lint evaluates each one.

<a id="open_upstream"></a>
`open_upstream` lists the [checks](#checks) whose hole the security upstream merges leave open: the upstream PR fixed other holes, not this one. It is a non-empty list of distinct check indexes into `checks`, in ascending order, each naming a check, and only in a file with checks and an `upstream` entry without a `kind` or with `kind: security`. Deep lint requires each listed check to **fail** at every such merge, instead of passing there, and still to fail on the contents the file was written for and pass on the patched tool. When a later merge closes the hole, deep lint reports `check N isn't open upstream any more`, and the index is dropped. It is for lint only: Galaxy doesn't read it.

```yaml
provenance:
  authored_against:
  - repo: example/tools
    commit: 0123456789abcdef0123456789abcdef01234567
    path: tools/sample/sample.xml
  open_upstream:
  - 0
```

Galaxy accepts `provenance` and the upstream keys `dropped`, `variant` and `merge_state` from the Galaxy change that adds them ([CONTRIBUTING.md](../CONTRIBUTING.md#galaxy-versions-that-read-these-files) names it); an older Galaxy refuses a file with them as having unknown keys.

<a id="reproducibility"></a>
## Reproducibility

A patch changes what a tool does at a version string that stays the same. So every file with ops says how far that reaches: a `reproducibility` level, and in `reproducibility_doc`, which jobs change and how. Galaxy reads both, shows them to admins, and applies a patch only when its level is within the site's cap. This section describes the rules as Galaxy's tool patch support implements them today, ahead of a release. Of them, this collection uses only `identical`.

### What a level measures

A level describes the jobs that **succeeded** before the patch and would run differently if run again with it. A job that failed before and succeeds now is not a reproducibility change. Neither is a job that was exploitable before and is safe now, as long as its ordinary outputs are the same.

### Levels

Levels are ordered, lowest first, and each one includes the ones before it.

| Level | Previously successful jobs that now differ | Typical ops |
|---|---|---|
| `identical` | none | compat fixes, python2to3 conversions, help and tests |
| `rejects_inputs` | some inputs that were accepted are now rejected when the job is submitted; the jobs that still run are unchanged | a new or tighter validator |
| `unusual_inputs` | only jobs with unusual values, such as quotes, shell metacharacters or odd characters | sanitizers, quoting and escaping, cleaning names that only name the job's internal files |
| `ordinary_inputs` | ordinary jobs too; Galaxy's default dataset names such as `data 1` count as ordinary | dependency changes, cleaning names that reach output content, a behaviour change the fix itself needs |

### Compat and python2to3: always identical

Compat and python2to3 patches must not change what any job does. Galaxy refuses a `compat` or `python2to3` file, or a `mixed` file without security ops, whose level isn't `identical`: it logs an error and skips the file, so the tool loads unpatched.

- **Compat** ops restore the behaviour the tool had before a Galaxy change broke it, with byte-identical outputs. They can't touch dependencies or the tool's identity ([What ops may not touch](#what-ops-may-not-touch)), and `reproducibility_doc` says which jobs they reach and why their outputs are the same.
- **python2to3** ops are identical by proof, not by review. For each template they change, the collection's deep lint compiles the original as Galaxy's runtime conversion does (Cheetah's generated code through Galaxy's Python 2 to 3 fixers) and the converted template as Python 3 Cheetah does, and requires the two to be the same code, the template's literal text included. A converted template therefore renders the same bytes for any parameters, and the job runs the same command with the same dependencies. A template the proof can't cover is left to Galaxy's runtime conversion.

Because they are `identical`, the site caps below never block compat or python2to3 ops, alone or in a mixed file.

### Security: the fix may change what jobs do

A security fix sometimes has to change how the tool behaves to make it safe: refusing a value that could inject a command, quoting or sanitizing a value before it reaches the shell, cleaning file names, or, rarely, updating a dependency. Those changes are the point of the patch, and the level says how far they reach.

- **The fix only.** Upstream PRs often bundle behaviour changes with a security fix, and upstream bumps the version for them. A patch carries only the fix; otherwise an old version string would behave like the new one. When one upstream edit is both the fix and a behaviour change, a security-only variant keeps the old behaviour where it can. So `ordinary_inputs` should mean that the fix *itself* changes ordinary jobs, which should be rare.
- **A proposed level from the ops.** Lint proposes the lowest level the ops' targets allow, from the last step of each op's selector (predicates stripped) and the root tag of each fragment it inserts or replaces, ignoring the structural tags (`tool`, `inputs`, `section`, `conditional`, `when`, `repeat`):
  - `validator`, with nothing besides it but `param`: `rejects_inputs`;
  - a sanitizer tag (`sanitizer`, `valid`, `mapping`, `add`, `remove`), `command`, `configfile` or `configfiles`: `unusual_inputs`;
  - dependencies (a `requirements`, `requirement` or `container` element named in the selector or anywhere in a fragment), or anything else: `ordinary_inputs`.

  The file's proposal is the highest of its ops'; in a mixed file only the security ops count, unless it has none, and python2to3 files are exempt. The proposal is never `identical`, so every compat file gives a reason. A file may declare a higher level than the proposal. A lower one needs `reproducibility_reason`, one sentence saying why the lower level is right. This is Galaxy's rule, which Galaxy enforced when it loaded a file until its lenient loading on #25233 left it to lint (`checker.reason_below_proposal`).
- **`changes_dependencies: true`** marks a file whose ops change the tool's dependencies. Dependencies are the packages and containers a tool runs with: the `requirement` and `container` elements of its `<requirements>`. Its `resource` and `credentials` elements aren't dependencies. Galaxy checks the key against the ops, which must touch dependencies exactly when it is set. It is independent of the level.
- **In a mixed file**, `reproducibility`, `reproducibility_doc` and `changes_dependencies` describe the security ops. Compat ops in a mixed file can't touch dependencies.

### What Galaxy does with the level

Two site options in `galaxy.yml` cap what Galaxy applies:

| Option | Default | Effect |
|---|---|---|
| `tool_patch_reproducibility` | `ordinary_inputs` | the highest level that is applied. By default every patch applies; a site that needs strict reproducibility lowers it, to `identical` at the strictest |
| `tool_patch_dependency_changes` | `true` | when `false`, patches with `changes_dependencies: true` aren't applied; for sites that can't take container or conda changes |

- **Never partly applied.** A security unit above the cap, or one that changes dependencies where that is turned off, isn't applied at all: the tool loads without it, and Galaxy reports an advisory to admins instead (`reproducibility_above_cap` or `dependency_changes_disabled`), saying which setting would apply it. The file's other kinds still apply.
- **Visible to admins.** For each patch, the tool API gives its state, its level, `reproducibility_doc` and `changes_dependencies`, and the startup log reports its state and any advisory.
- **The job cache.** Galaxy's job cache doesn't take patches into account. A job-cache hit for a patched tool reuses the earlier job's outputs, whether that job ran patched or unpatched: the cache returns the old outputs rather than running the tool again. A patch changes only the jobs that run.

<a id="ops"></a>
## Ops

Each op is a mapping with exactly one op-type key, and optionally `needed_from` next to it.

```yaml
ops:
- replace_text:
    path: command
    old: ln -s '$cond_download.trinotate_sqlite_in' Trinotate.sqlite
    new: cp '$cond_download.trinotate_sqlite_in' Trinotate.sqlite
    occurrences: 1
```

Ops run on the **macro-expanded** tool tree, never on raw files. Selectors (`path`, `parent`) are lxml ElementPath expressions evaluated with `findall` from the `<tool>` root; `.` or an empty string selects the root itself. Galaxy's selector rules (`selector_problems`) hold for every selector, an op's, a `position`'s child path and a check's `path` and `within`: no white space or `{` outside a quoted predicate value, a selector lxml's ElementPath and Python's tokenizer read, no `!=` (with which lxml matches nothing), tag and attribute names lxml accepts, and no identity attribute of the root.

| Op | Fields (exactly these) | Does |
|---|---|---|
| `replace_text` | `path`, `old`, `new`, `occurrences` | replaces text inside the matched elements |
| `replace_element` | `path`, `old`, `new`, `occurrences` | swaps matched elements that equal `old` for `new` |
| `add_element` | `parent`, `new`, `position`, `occurrences` | inserts `new` into every matched parent |
| `remove_element` | `path`, `old`, `occurrences` | removes matched elements that equal `old` |

`occurrences` is always an exact positive integer. There is no "at least" form.

- **replace_text**: `old` and `new` are plain, non-empty, different strings. The op reads and rewrites each matched element's own text (lxml `.text`): for an element with children, that is only the text before the first child. `occurrences` counts `old` summed over all matched elements. A pure deletion has no post-image, so include some context in both.
- **replace_element**: `old` and `new` are XML fragments with one root element, compared canonically (C14N, ignoring comments, whitespace-only text between children, and the tail), and different. It can't target the tool root in any spelling (`.`, `./.`, `inputs/..`, `.[@x]`), and neither fragment can be a `<tool>` element, a DOCTYPE or an entity reference other than the five predefined ones.
- **remove_element**: removes the `occurrences` elements `path` selects that equal `old`, compared as `replace_element` compares; the same root rule holds. A file whose security ops use it must carry [checks](#checks): Galaxy reads a removal whose `path` selects nothing, a mistyped one included, as already applied, so only a check on the tool it loads catches that mistake. `path` must select only the elements to remove. The op reads as applied only when `path` selects nothing, as still to apply when exactly `occurrences` of what it selects equal `old`, and as a mismatch for any other selection, such as an edited copy of `old` in its place. A `path` that also selects another element (a sibling a broader path finds) can read as still to apply, but that element is still there once the op applied, so the op is not idempotent and its unit is a mismatch. So is a positional `path` such as `validator[1]` when another element of that name follows `old`: it selects exactly `old` before the removal but that element after (`validator[last()]` does the same with one before `old`). Where none follows yet it applies, but it breaks once the tool gains one, so select by an attribute predicate such as `[@value=';']` instead. Either way the mismatch detail says how many elements the path still selects, such as `op 0 is not idempotent: its path still selects 1 element(s) once applied`. A `path` that selects nothing reads as applied even when it never matched the tool. Deep lint refuses a `path` that doesn't select exactly the occurrences of `old` on a content the file was written for ([Lint](#lint)).
- **add_element**: `parent` must match exactly `occurrences` elements. `position` is `first`, `last`, `before:<child path>` or `after:<child path>` (Galaxy reads a missing one as `last`; this collection writes it out); the child path must match exactly one direct child of each parent. The op refuses to add a second sibling of a singleton tag (`configfiles`, `command`, `inputs`, `outputs`, `tests`, `requirements`, `stdio`, `help`, `sanitizer`, `valid`), which Galaxy would silently ignore: under an existing `<configfiles>`, add a `<configfile>` instead.

### What ops may not touch

- The tool's identity: no selector may target the root's `@id`, `@version`, `@profile` or `@tool_type`, and `replace_element` may not replace the root.
- Dependencies: compat ops can't touch dependencies (`requirements`, `requirement` or `container` elements), in a selector or a fragment. Galaxy refuses such an op without `changes_dependencies: true`, a field this collection doesn't take; lint says so beside Galaxy's line (`ops[N]: compat ops can't touch dependencies (requirement or container elements), …`), since Galaxy's line (`changes_dependencies: changes_dependencies must be True for these ops`) points at a key this collection refuses. Both read the op as Galaxy's model does (`op_touches_dependencies`): a selector counts when one of its steps can select one of those elements (`.//requirements/requirement`, `.//container`, or `*` where it can land among the root's `requirements` and its children, such as `*` or `//*`), not when a predicate merely names one (`param[@name='container_type']`). An op on `requirements/resource` or `requirements/credentials` doesn't touch dependencies, for Galaxy or for lint: those elements aren't dependencies, though Galaxy reads them too; review such an op as carefully as one that does.

Everything else is patchable, including help and tests, because Galaxy builds its tool index from the patched source.

<a id="reading-multi-line-values"></a>
### Multi-line values

Patch files are written by `tools/patch_yaml.py`, and lint checks that every file is laid out as it would write it. A multi-line value (most often an `old` or `new`) is written one file line per value line:

- **A literal block** (`|`) whenever a block holds the value exactly. `|-` drops the final line break, `|` keeps one and `|+` keeps all. A digit, as in `|2-`, is the block's indentation beyond the key's own; it is there when the value starts with a space or a line break.
- **A double-quoted string, one file line per value line**, when a block can't hold the value (a line ends in spaces or a tab, or the value has a tab or another control character). Each file line but the last ends in `\n\`, and a value line that starts with spaces starts with `\ ` (an escaped space).

Single-line values are plain, or quoted where YAML needs it. To see a value as text: `.venv/bin/python -I -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["ops"][0]["replace_text"]["new"])' PATCH`.

<a id="how-a-file-is-evaluated"></a>
## How a file is evaluated

Galaxy's patch package evaluates a file (lint, deep lint and `checker.py check` call it; `tools/galaxy_patches.py`). Each op is classified on the expanded tree. The post-image is checked first, because insertions often have `old` inside `new`.

| Op | `post` (already fixed) | `pre` (ready to apply) |
|---|---|---|
| `replace_text` | `new` occurs exactly `occurrences` times, and no `old` occurs outside an occurrence of `new` | `old` occurs exactly `occurrences` times |
| `replace_element` | exactly `occurrences` elements equal `new`, and none equal `old` outside them | exactly `occurrences` elements equal `old` |
| `add_element` | every parent already has a direct child equal to `new` | no parent has it, every position resolves, and no singleton duplicate would be created |
| `remove_element` | `path` selects nothing | exactly `occurrences` of the elements `path` selects equal `old` |

Anything else is `neither`. The file's ops then give one state:

| Op states | State | Effect |
|---|---|---|
| all `post` | `already_applied` | nothing: the tool already has the fix |
| all `pre` | `applied` | the ops run in order on a copy; each op is re-checked on the evolving copy |
| anything else | `mismatch` | nothing; the tool loads unpatched |
| every op gated out by `needed_from` | `skipped` | nothing; the tool loads unpatched |

Application is atomic: a later op that no longer classifies as `pre` discards the copy, and the state becomes `mismatch`. Version strings get reused and content drifts within one version, so the anchors, not the key, decide whether a patch applies.

These properties hold wherever a unit is `applied`: Galaxy reads a unit that breaks one as a `mismatch`, and `checker.py check` and deep lint say which one:

- **Idempotence.** Every op classifies as `post` on the patched tree, so evaluating it again gives `already_applied`.
- **Selector invariance.** Every `path`/`parent` matches the same number of nodes before and after patching, or fixed content would report `mismatch` instead of `already_applied`.
- **Earlier units left in place.** In a file of several kinds, every op of the units before it that applied or were already applied still classifies as `post` once the unit has applied; what its selector matches may change (a later unit may add an element the earlier op's selector also matches), but a `remove_element` op reads as applied only while its `path` selects nothing, so a later unit that adds an element that path selects undoes it. A later unit that undoes an earlier one (takes its change out or alters it) is a `mismatch` (`undoes_earlier_unit`), and Galaxy leaves that unit out of the tool.
- **The same parameter model.** The patched tool's parameters, validators and sanitizers aside, are the unpatched tool's, unless Galaxy can't build the unpatched tool's model (deep lint reports that as `unknown`). A parameter's `help` and `label` (and a section's or an option's) aren't part of the model Galaxy compares, so a fix may reword them. Neither are a boolean's `truevalue` and `falsevalue` or a data input's `format`, so a fix may change those too. When a conditional tests that boolean, change the matching `<when value>` with it: a `when` that no longer matches makes the patch a `mismatch`.

<a id="mixed-files"></a>
**Mixed files.** A `mixed` file is evaluated one unit per kind, as above: python2to3 ops, then security, then compat, each unit on the tree the units before it leave, with `needed_from` gating its compat ops; only a unit that applies changes the tree. A content the file was written for without a `kind`, and an `upstream` entry without a `kind`, is judged by the whole file, read from those units (`checker.file_unit`): `skipped` when every unit is; else `mismatch` when one is, with the first mismatching unit's reason; else `applied` when one is; else `already_applied`. So a file whose security op is already there and whose compat op applies is `applied`, and a compat op may anchor on a security op's output, but not rewrite or remove it: that undoes the security unit, and the compat unit is a `mismatch`. With a `kind`, a content or entry is judged by that kind's unit alone. `checker.py check`, `lint --deep` and its `--report` read a file this one way.

Fragments are parsed without resolving entities. An inserted element takes the indentation of the sibling before it, or of its parent's first child, only when that is white space.

<a id="files-galaxy-cant-read"></a>
## Files Galaxy can't read

A site lists this collection to be protected by it, so Galaxy doesn't let a tool run when it can't read the tool's security patch. This is from the pull request [galaxyproject/galaxy#25512](https://github.com/galaxyproject/galaxy/pull/25512), which is open and not in any Galaxy release.

Galaxy can't read a file that is broken YAML, or that its model of the file refuses: an unknown op or check type, an unknown key in one, a null, or a missing or invalid field. It doesn't use the parts it can read: a file whose fix is fine but whose check is misspelt isn't applied at all.

| What Galaxy can't read | What happens |
|---|---|
| a file that may hold a security change: it names `security` as a kind, or it or one of its ops doesn't give a kind Galaxy knows | Galaxy refuses the tool: it isn't listed and can't be run. Other versions of it aren't affected. |
| a file that holds only `compat` or `python2to3` changes | The tool loads without them. If a later collection has a security patch that would have applied, Galaxy refuses the tool instead. |
| the collection: a `format_version` it doesn't know, or an invalid `collection.yml` | Galaxy doesn't start. |

The two file rows are about the first collection in `tool_patch_paths` with a file for the tool. When that file is readable, a broken one in a later collection doesn't stop the tool.

Admins see the reason in Galaxy's log and, for a refused tool, under *View Error Logs* on the admin page. A tool comes back when Galaxy restarts with a file it can read.

A patch Galaxy can read but doesn't apply is different: after a `mismatch`, or with a patch held back by a [site option](#what-galaxy-does-with-the-level), the tool still loads.

So a mistake in a security file takes its tool offline on every server that lists the collection. `make lint` reports each file as Galaxy reads it, and must pass before a change is merged. Lint checks against the vendored Galaxy only, so it can't tell that an older Galaxy doesn't know a newer op or check type.

<a id="lint"></a>
## Lint

`make lint` runs ruff and mypy on `tools/`, then `tools/checker.py lint`, which reads the repository only. It prints one line per problem, as `<path>: <message>` (each further line of a multi-line message, such as a YAML error, as `<path>:   <line>`), then `N files, M with problems`, and exits 1 when there are problems. Locations are written as Galaxy writes them (`upstream[0]`, `ops[1]`, `checks[0]`, `ops[0].replace_text.new`), Galaxy's and lint's own alike. A rule that reads Galaxy's model of the file runs once Galaxy takes the file, so fixing Galaxy's problems may show more.

**Galaxy's verdict first.** Lint validates each patch file's bytes as Galaxy's collection loads it (`validate_patch_bytes`: Galaxy's YAML reading, which refuses a duplicate key, its model, and the rules that read a file's bytes and place) and reports each problem with Galaxy's message, as `<path>: <location>: <message>`, where the location is Galaxy's: the field the problem is about (`ops[0].replace_text.path`, `checks[1].present.within`, `advisory.expanded_sha256`), for a rule tying fields together the op or field it is about (`ops[1]`, `reproducibility`), or the op or check for a rule on it as a whole (`ops[0].replace_text` for `old and new are equal`), and none for the file as a whole, such as a YAML error:

```text
patches/iuc/x/x/1.0.yml: ops[0].replace_text.path: invalid selector 'command['
patches/iuc/x/x/1.0.yml: checks[0].absent.path: a pattern needs a path below the tool root, not '.'
```

What Galaxy ignores in a file it reads (a key it doesn't know, an unknown value it reads as another) or drops (metadata with a wrongly typed value, such as an `upstream` entry; one with a null is refused, not dropped) is reported too, as Galaxy names it, `ignored by Galaxy: upstream[0] dropped (pr: Input should be greater than 0)`, except `param_model`, which this collection carries for deep lint. So the format's rules (fields and types, ops, selectors, fragments, positions, checks, the files that may carry checks, `needed_from`, the reproducibility fields) are Galaxy's, and their messages are Galaxy's; `tests/test_shared_cases.py` pins a handful, the same in both of Galaxy's patch collections.

**Then this collection's own rules**, each with its own message, at its location as Galaxy writes one (`<location>: <message>`, such as `param_model: param_model may only be 'unknown'` or `provenance.open_upstream: open_upstream is only for a file with checks`):

- **collection.yml**: exactly the four keys, `format_version: 1` (lint's own line, a null included, before Galaxy reads the file), a CalVer `version`, and a current `digest`.
- **Paths**: every file under `patches/` is a `.yml` key as in [Keys and paths](#keys-and-paths), with a path-safe version; for a path Galaxy's walk doesn't read, lint says why, from Galaxy's reason (`key_info_for_path`): the path isn't `patches/<owner>/<repo>/<tool_id>/<version>.yml` or `patches/_local/<tool_id>/<version>.yml`, a name isn't a key segment, a `_local` tool is one Galaxy bundles, the file is under `patches/_lost_and_found/` or is an exclusions file, or it is in an override's place (a version's directory) without an override's name, `@<changeset>.yml`, or under a `_local` tool.
- **What it takes**: `kind: compat`, and `kind: compat` on each op and `upstream` entry that has one (a `kind` written as null is Galaxy's line alone); no op touching dependencies; no field of Galaxy's format it doesn't take (`... isn't used in this collection`); a top-level `needed_from`, `galaxy_change` and `provenance`.
- **How it writes a file**: an `upstream` entry's `merge_commit` as the full sha, `subset` only as `subset: true`, which needs `dropped` or `variant`, and those only with it, not blank; `add_element`'s `position` written out; `reproducibility_doc` not `TODO`, and `reproducibility_reason` and each check's `reason` not blank or `TODO`; `param_model` only `unknown`.
- **Authoring rules**: a `reproducibility_reason` when the level is below Galaxy's [proposed level](#security-the-fix-may-change-what-jobs-do) (on Galaxy's model of the file); in a `present` check, each `sanitizer` step of `path` or `within` with `[1]` as its first predicate; at least one `provenance.authored_against` content without `kind` or with `kind: security`, for deep lint to evaluate the checks on; checks in a file whose security ops use `remove_element` (`checks: checks are required when security ops use remove_element (Galaxy reads a mistyped removal path as already applied)`, the reason under [checks](#checks)); a [`provenance`](#provenance) with full commit shas and a git content each; [`provenance.open_upstream`](#open_upstream), when present, a non-empty, distinct, ascending list of indexes of the file's checks, in a file with a security `upstream` entry.
- **Comments**: no comment line, in the header or elsewhere, shaped like metadata ([Header](#header)).
- **Layout**: key order (top-level, inside each `upstream` entry, inside each check and inside `provenance`) and the [multi-line value](#reading-multi-line-values) style.

`make lint-deep` adds deep lint: for each file it extracts every git content in `provenance.authored_against` from a local git clone (`git archive`, nothing from the clone is run), expands it with Galaxy's macro expansion, and expects `applied` (idempotent, with stable selectors and an unchanged parameter model, as [above](#how-a-file-is-evaluated)), no op that reaches into dependencies, and a parameter model Galaxy can build for the unpatched tool (unless the file has `param_model: unknown`). There, too, each `remove_element` op's `path` must select exactly the occurrences of `old`: exactly `occurrences` elements, each equal to `old`, on the tree its unit is evaluated on. The rule is this collection's: Galaxy reads a `path` that selects nothing as already applied, even a misspelt one, and refuses a broader one only once the op applied. Deep lint reports it at the op's path, as `ops[0].remove_element.path: the path must select exactly the occurrences of old on the content the file was written for: it selects nothing (Galaxy reads that as already applied)`; the other endings are `occurrences is 1 but it selects 2` and `an element it selects differs from old`. A positional `path` that selects exactly `old` there passes the rule; when another element of that name follows `old`, deep lint reports Galaxy's mismatch for the unit instead (`apply is not idempotent: op 0 doesn't read as applied after patching`). It then evaluates the file at each `upstream` entry's merge commit and expects the entry's `merge_state`, or `already_applied`. A file with [checks](#checks) also has them evaluated on those contents: each must fail on the security contents it was written for (an `absent` check without a `pattern` may pass there when deep lint [proves it can fail](#checks)), and at least one of the file's checks must fail on each of them; every check must pass on the patched tool (also without its compat ops) and at each security upstream merge, or fail there when `provenance.open_upstream` lists it; a problem names the check by its index and the content, with what the check shows there: the text an `absent` check matches, the element an `absent` check without a `pattern` selects, what a `present` check finds where it should fail, or the element of `within` under which it finds nothing. Clones are found as `--repo OWNER/NAME=PATH`, or by repository name under `$TOOL_PATCHES_CLONES` (default `.clones/`):

```sh
git clone --bare https://github.com/galaxyproject/tools-iuc.git .clones/tools-iuc
git clone --bare https://github.com/bgruening/galaxytools.git .clones/galaxytools
make lint-deep
```

`tools/checker.py lint --deep --report PATH` also writes, as JSON, each file's problems and every evaluation: the content (`role`, `repo`, `commit` resolved to the full sha, `path`, and `kind` when the entry has one), the state `expected` and `found` there (the state of the unit the content is judged by), `mismatch` for a mismatch (below), and on applied content `param_model` (on a content the file was written for, whatever the file's `param_model` says) and `touches_dependencies`. Two reports compare runs, for example before and after a change to the tooling: compare them file by file and evaluation by evaluation.

A `mismatch` is `{"reason": ...}`, Galaxy's reason (`op_does_not_apply`, `no_longer_applies`, `not_idempotent`, `selector_count_changed`, `undoes_earlier_unit`, `parameter_model_changed` or `script_guard`), with `op`, the op it is about numbered in the file, when it is about one op, and for `selector_count_changed` `matched_before` and `matched_after`, the elements the op's selector matched before and after the unit applied. For `undoes_earlier_unit`, `unit` is the unit's kind, `earlier_unit` the kind of the unit it undoes and `earlier_op` that unit's op it no longer leaves in place, and `op` the op of the unit that undid it, both numbered in the file: Galaxy's, the last of the unit's ops after which the earlier op stops reading as applied and stays that way (a break a later op repairs isn't the one named). Deep lint words it as `op 2 (compat) undoes op 0 (security): op 0 doesn't read as applied after patching`.

`make test` runs the tests of the lint rules in `tests/`; CI runs them with `make lint`.

<a id="check-and-apply"></a>
`tools/checker.py check PATCH TOOL.xml [--galaxy-series YY.N]` evaluates one file against one tool and prints the result as JSON; `apply … -o OUT` also writes the patched expanded XML, the tool Galaxy loads, when a unit applied. Without `--galaxy-series`, every op is evaluated. The JSON has the whole file's `state` and, for a mismatch, its `mismatch` (as in the report); `kinds`, each unit's `state`, the `ops` it evaluated (numbered in the file), `op_states`, each of those ops' classification on the unit's input (`pre`, `post` or `neither`; empty when the unit was skipped or the script guard didn't match), `skipped_ops`, its kind's ops `needed_from` gated out (when there are any), and for a mismatch its `mismatch`, the first rule the unit breaks, which names only the first op that doesn't apply (read `op_states` for every one), and `mismatches`, every rule it breaks, that one first (a unit that isn't idempotent may also change a selector's count and the parameter model; deep lint and the report give the first); `touches_dependencies`; `param_model` once a unit applied (`same` or `unknown`, Galaxy's comparison for the units that applied; `changed` when a later unit Galaxy refused changes the model, so the file as written doesn't keep it); and `expanded_sha256`, the sha256 of the unpatched tool's canonical expanded XML. It exits with:

| Exit | `check` | `apply` |
|---|---|---|
| 0 | `applied`, `already_applied` or `skipped` | `applied`; the patched tool is written |
| 1 | any other state, such as a `mismatch` an op that doesn't apply makes | nothing applied (`already_applied`, `skipped` or a `mismatch`); a unit that applied in a mixed file is still written |
| 2 | lint refuses the file | the same |
| 3 | a `mismatch` because ops that apply break a unit rule: not idempotent, a selector that matches another number of elements, an earlier unit undone, or a changed parameter model ([above](#how-a-file-is-evaluated)); stderr says which | the same; nothing of that unit is written |
| 4 | the tool doesn't expand: a file it includes, such as a macro file, is missing | the same |
