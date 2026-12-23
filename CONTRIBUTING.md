# Contributing

This repository holds tool patches for Galaxy. Today they are compat patches ([docs/compat.md](docs/compat.md)): small edits to installed tool versions that restore what a Galaxy release changed, with byte-identical job outputs. Security and python2to3 patches are coming ([Kinds of patches](README.md#kinds-of-patches)). These instructions are for people and coding agents alike. The file format is in [docs/format.md](docs/format.md).

## Setup

You need Python 3.12.

```sh
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-ci.txt
# or: uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements-ci.txt
make lint
```

`make lint` ends with `N files, 0 with problems`. If it fails with `ModuleNotFoundError`, `PY` is a Python without the dependencies: create the venv above, or pass `PY=.venv/bin/python`.

## Add a compat patch

1. **Find the Galaxy change** (a PR or a commit) that broke the tool, and the first Galaxy release series that has it. That series is `needed_from`, a quoted `"YY.N"`; a change backported to an older release branch is recorded at that branch's series.
2. **Find the content.** Use the tool's git history (for example tools-iuc) at the commit that holds the version you are patching; that commit, written as its full sha (`git rev-parse <commit>`), goes in `provenance.authored_against`. If several commits hold the same version with different content, check the patch on each and add an entry for each.
3. **Write `patches/<owner>/<repo>/<tool_id>/<version>.yml`**, with the fields in this order:

   ```yaml
   # compat for Galaxy PR #<n> (<what the change refuses>), needed from the <YY.N> series
   format_version: 1
   kind: compat
   needed_from: '<YY.N>'
   galaxy_change:
   - repo: galaxyproject/galaxy
     pr: <n>
   upstream: []
   reproducibility: identical
   reproducibility_doc: <which jobs the patch affects and how, and why the outputs are the same; end with "Other jobs are unchanged." when that holds>
   reproducibility_reason: <one sentence on why the outputs are identical>
   ops:
   - replace_text:
       path: command
       old: <the text before the fix, exactly as in the expanded tool>
       new: <the text after the fix>
       occurrences: <exact count>
   provenance:
     authored_against:
     - repo: galaxyproject/tools-iuc
       commit: <the full sha, 40 digits>
       path: <tool path>
   ```

   - The `#` header is optional prose for the reader; no tool takes anything from it. Every fact a tool needs is a field ([Header](docs/format.md#header)).
   - Anchor on the expanded tool: macros are already expanded when ops run. Keep `old` short but unique, and count `occurrences` exactly.
   - `upstream` lists the tool's own upstream PR that made the same fix on a later version, if there is one. When that PR took another approach, its merge doesn't read `already_applied`: add `merge_state: applied` or `merge_state: mismatch` to the entry, whichever it reads. When the patch takes only part of the PR, add `subset: true` with `dropped` (what it leaves out, and why) or `variant` (how its fix differs from upstream's), or both ([upstream](docs/format.md#upstream)).
   - A compat patch must not change job outputs, and must not touch the tool's dependencies (packages and containers) or its id, version or profile. If the only fix changes outputs, it doesn't belong here.
4. **Check the gate and the anchors** on the tool XML (with its macro files beside it, as in the repository):

   ```sh
   .venv/bin/python -I -B tools/checker.py check --galaxy-series 26.1 PATCH TOOL.xml   # "state": "applied"
   .venv/bin/python -I -B tools/checker.py check --galaxy-series 26.0 PATCH TOOL.xml   # "state": "skipped"
   ```

   `check` exits 3 when the ops apply but aren't idempotent, a selector matches a different number of nodes after patching, or the parameter model changes (a parameter's `help` and `label` don't count, nor do a boolean's `truevalue` and `falsevalue` or a data input's `format`); [Check and apply](docs/format.md#check-and-apply) lists every exit status.
5. **Update `collection.yml`**: set `version` to today's date (`"YYYY.MM.DD"`) and `digest` to the output of `make digest`.
6. **Run `make lint` and `make lint-deep`**. Deep lint needs a clone of each content repository your files name ([docs/format.md](docs/format.md#lint)); both end with `N files, 0 with problems`.
7. **Update the table** in [docs/compat.md](docs/compat.md#the-patches), and the notes under it when a new Galaxy change is involved.

<a id="write-a-check"></a>
## Write a check (security files, forthcoming)

A security file will also carry [`checks`](docs/format.md#checks): what must be absent from, or present in, the tool Galaxy loads, so Galaxy can tell whether the hole is closed whichever collection, edit or upstream fix closed it. A file whose security ops use `remove_element` must carry them: Galaxy reads a removal whose `path` selects nothing, a mistyped one included, as already applied, so only a check on the tool it loads catches that mistake. This collection holds no security files yet, and only galaxyproject/galaxy#25233, merged into release_25.1 and not yet in a release, runs checks so far (a tool whose check fails reads `exposed`, and still loads); this is how a check will be written.

**Which type.** Write one check per independent hole the ops close.

- The fix is in the command or a configfile's text (a `replace_text`, or a `replace_element` there): an `absent` check on the vulnerable construct the op removes.
- The fix is only in the inputs (a validator or sanitizer added to a parameter, or a parameter replaced by a guarded one), and the command reads the same before and after: a `present` check on the guard the op adds. There is nothing to forbid.
- Both: one check of each type, each for its own hole.
- The fix relies on a guard a variant could switch off, such as a `<sanitizer>` it adds (Galaxy reads `sanitize` on the sanitizer, and on the tool's own `<options>`): add an `absent` check without a `pattern` on the switch, next to the check for the hole. When the authored content itself has the guard switched off and the ops switch it on, that `absent` check is the check for the hole.

Prefer the check any sound fix passes: deep lint requires upstream's own fix to pass it too.

An `absent` check:

1. **Pick the element the op edits**, usually the `command` or a `configfiles/configfile`, and use the op's `path` as the check's `path`.
2. **Start from the bare value.** The first pattern to try is the value's placeholder alone, in every spelling Cheetah renders the same: `$name`, `${name}`, `$(name)`, `$[name]`, `$!name` and `${ name }` are all matched by `\$[!*]?[{(\[]?[ \t]*name\b`. Add context only when the bare value can't tell the hole from the fix.
3. **Exclude only a real cleaning, never the fix's incidental spelling.** A fix usually keeps reading the value it fixes, inside the call that cleans it or inside quotes. Exclude that context only when it really makes the value safe: a cleaning call such as `re.sub` with a class that keeps shell characters out, or `shlex.quote`, or quoting suited to the value (single quotes around a value whose sanitizer keeps the quote out). A `.replace(".", "_")` that leaves quotes and other shell characters through is no cleaning, and neither is `str(`, a closing bracket, a method that doesn't clean or the text next to the value. Don't tell the hole from the fix by how either is written (braces, whitespace, quote style): a hole written the fix's way would pass. A lookbehind can't step over a call (Python's are fixed width), so scan the value's line from its start, stepping over each place the call takes the value. For a made-up fix `#set $clean = re.sub(r'[^\w.-]', '_', str($input1.element_identifier))`:

   ```
   (?<![^\n])(?:re\.sub\(r'\[\^\\w\.-\]', '_', str\(\$|(?!re\.sub\(r'\[\^\\w\.-\]', '_', str\(\$)[^\n])*?\$[!*]?[{(\[]?[ \t]*input1\.element_identifier\b
   ```

   finds nothing on the fix's line, so the check passes there, and still finds the identifier read raw anywhere else, also later on the same line.

An `absent` check without a `pattern`:

1. **Select the switch, not its value**: `inputs//param[@name='sample_name']/sanitizer[@sanitize]` for the sanitizer the fix adds to `sample_name`, `options[@sanitize]` for the tool-wide switch (a `path` is relative to the tool, so this is the tool's own `<options>`, not a select parameter's). The check fails when the path selects any element. `[@sanitize]` matches whatever the value: a selector compares values exactly, and Galaxy reads anything but `true`, `yes`, `on` or `1` (in any case) as off.
2. **Expect it to pass on the content the file was written for** when that content lacks the guard: it guards the fix, and another check in the file finds the hole. Deep lint requires at least one of the file's checks to fail there.
3. **Prove it can fail.** With `sanitize="False"` set on that sanitizer in the patched tool (or `<options sanitize="False"/>` added under the tool), the check must fail. Deep lint makes that change wherever the check passes on the content the file was written for, and refuses the check when it still passes: a misspelt parameter name selects nothing, so no sanitizer gets the switch. It can't tell a misspelt switch attribute (`[@santize]`), since it sets that attribute; spell it as Galaxy reads it.

A `present` check:

1. **Select the guard** the op adds, under the parameter it guards: `inputs//param[@name='sample_name']/validator` (`//` reaches a parameter inside a conditional or section). Narrow it with attribute predicates where that makes it a guard (`validator[@type='regex']`). A sanitizer step takes `[1]` first, `sanitizer[1][@invalid_char='']`: Galaxy reads only a parameter's first `<sanitizer>`, and lint refuses a `present` check that could find its guard in a later one.
2. **Use `within` for several sites, or a parameter a later version may drop.** `within` selects the sites (`.//param[@type='text']`, or `.//param[@name='sample_name']`) and `path` the guard under each (`validator`): the check passes when every site has the guard, and where there is no site.
3. **Match what makes it a guard.** For a regular-expression validator, match its whole value, anchored at both ends, with the fix's end anchor in it: `^\^\[A-Za-z0-9_.-\]\+\$$` for the fix's `^[A-Za-z0-9_.-]+$`. A looser pattern lets a validator that doesn't guard pass: `^[\s\S]*$` lets everything through, and `^[A-Za-z0-9_.-]+` without `$` only needs the value to start right. An element whose rules are children and attributes, not text, such as a sanitizer, takes no `pattern`: its path alone. The authored content must not have the guard already.

Both types:

1. **Write one `reason` sentence** describing the exposure, as an admin should read it ("The input's element identifier reaches the shell unsanitized.", "The sample name has no validator keeping it out of the shell."), never how to exploit it.
2. **Spell the check type and its keys exactly.** Galaxy can't read a file with a misspelt one (`Absent:`, `patern:`) and [refuses the tool](docs/format.md#files-galaxy-cant-read), even when the fix itself is right. `make lint` reports it.
3. **Run `make lint-deep`.** It requires each check to fail on the content the file was written for (an `absent` check without a `pattern` may pass there once proved able to fail), at least one of the file's checks to fail there, and every check to pass on the patched tool (in a mixed file, also with its compat ops left out, as a Galaxy below their `needed_from` loads it) and on the content at each security `upstream` merge. An `absent` check that the upstream fix trips is too broad: narrow the pattern. A `present` check that the upstream fix fails names a form of guard upstream didn't write: if upstream's guard is sound, pick a pattern both pass. When upstream's merge really leaves the hole open (the PR fixed other holes, not this one), list the check's index in [`provenance.open_upstream`](docs/format.md#open_upstream): deep lint then requires it to fail at the merge, and says when a later merge closes the hole, so the index can be dropped.

## Galaxy versions that read these files

Galaxy accepts `provenance` and the upstream keys `dropped`, `variant` and `merge_state` from the pull request [galaxyproject/galaxy#25233](https://github.com/galaxyproject/galaxy/pull/25233) (merged into release_25.1 at 717d232283b; its commit 2d3048884b7 adds them to Galaxy's patch file model), and Galaxy's later branches get them by merging forward. It isn't in a Galaxy release yet. An older Galaxy with tool patch support refuses a file with them as having unknown keys.

#25233 runs [`checks`](docs/format.md#checks) (merged into release_25.1 at 717d232283b; not yet in a release): both types, `within`, an optional `pattern` on both, the negate rule (on `present` checks only), checks gathered from every collection's file, and the state `exposed`, as a report only (the tool still loads). No file with `checks` goes into `main` until the maintainers say so.

A Galaxy with [galaxyproject/galaxy#25512](https://github.com/galaxyproject/galaxy/pull/25512) (open) refuses a tool when it can't read the tool's security patch, and doesn't start when it can't read the collection ([Files Galaxy can't read](docs/format.md#files-galaxy-cant-read)). So an op type, a check type or a key that a later Galaxy adds takes the tool offline on every older server that lists this collection.

The tooling vendors Galaxy's patch package from #25233 and the tooling API branch on it ([`tools/_vendor/VENDORED.md`](tools/_vendor/VENDORED.md)). At the vendored commit, Galaxy refuses a later unit of a file that undoes an earlier one (`undoes_earlier_unit`: an op of the earlier unit no longer reads as applied; what its selector matches may change), and its parameter-model comparison leaves out `help`, `label`, `truevalue`, `falsevalue` and input formats ([How a file is evaluated](docs/format.md#how-a-file-is-evaluated)); `make lint-deep` reads files the same way. It reads values with their YAML type and refuses a field or list entry written as null: leave an optional key or an entry out, and give a required key a value (a null in an `upstream` or `galaxy_change` entry makes the file invalid; the entry isn't dropped). `make lint` reports Galaxy's own validation of each file, with Galaxy's messages and locations, at the field a problem is about (`ops[0].replace_text.path: invalid selector 'command['`), and what Galaxy ignores or drops (`ignored by Galaxy: ...`); the rules it adds are this collection's own ([Lint](docs/format.md#lint) lists them).

## Tables of patches by kind

A kind whose patches can be listed usefully gets its own page with a table of them, and a pull request that adds or removes a patch updates that table. That is encouraged for compat ([docs/compat.md](docs/compat.md)) and for python2to3, once it arrives; it can be left out where a list wouldn't help a reader. The README describes the kinds and links to their pages rather than listing patches.

## Pull requests

Say in the description:

- the Galaxy change, and what a job of the unpatched tool does on a Galaxy with it (the error);
- the contents you checked the patch on (they are the `provenance.authored_against` entries);
- the job runs, if you made them: the unpatched tool before the change, the patched tool after it, and whether the outputs were byte-identical.

## Documentation site

The docs also render as a [docsify](https://docsify.js.org/) site. docsify renders the Markdown in the browser, so nothing is generated or copied. `make docs-serve` serves it on `http://127.0.0.1:8351/` (`DOCS_PORT=N` for another port); stop it with Ctrl-C. The browser loads docsify and its plugins from jsDelivr and the fonts from Google Fonts, so the preview needs network access. The site uses Galaxy's look: its brand colors, with a light and a dark scheme, and the Atkinson Hyperlegible fonts; the theme is the `<style>` block in `index.html`.

The site root is the repository root, so a page's address on the site is its path in the repository, and links between docs work as they do on GitHub. The site's files are `index.html` (docsify, its plugins and their settings), `_sidebar.md` (the navigation) and `.nojekyll`.

The site is published at https://galaxyproject.github.io/tool-patches/. On every push to `main` that changes the docs, `.github/workflows/docs.yml` copies the site's files (`index.html`, `_sidebar.md`, `.nojekyll`, README, CONTRIBUTING, LICENSE and `docs/`) to the `gh-pages` branch, which GitHub Pages serves. A new page under `docs/` is published with no change to the workflow; a new top-level file needs adding to its copy step and its `paths` list.

To add a page:

1. Write it as `docs/<name>.md`, starting with a `# Title` heading.
2. Link to other docs with relative links, as on GitHub: from a page in `docs/`, `format.md#ops` reaches a section of the format and `../README.md` the README. An anchor is a heading's GitHub slug, or an explicit `<a id="...">` on its own line before the heading it marks. A link to a file that isn't Markdown, such as `LICENSE`, opens the file itself.
3. Add it to `_sidebar.md`, under the section it belongs to: `Start here`, `Writing patches` or `Reference`. A new section is a new top-level item. Sidebar links start with `/`, the repository root, like the entries already there, because docsify resolves them against the page being shown.
4. Run `make docs-serve` and check that the page and its links render.

Leave `index.html` alone for a new page. Change it only to change the site as a whole.

## For coding agents

- Edit only `patches/`, `collection.yml`, the table of the kind you're adding to ([docs/compat.md](docs/compat.md)), and `docs/`, `tools/` or `tests/` when asked. Never hand-edit `digest`: run `make digest`.
- Never edit `tools/_vendor/`: it is Galaxy's tool patch package, copied unchanged (`tools/_vendor/VENDORED.md`). Change Galaxy, then re-sync with `make vendor-sync GALAXY_REF=SHA`.
- When you change `tools/`, run `make test` as well as `make lint`; a new lint rule gets a test in `tests/`. A rule about the format itself belongs in Galaxy (`tools/galaxy_patches.py`); lint adds only this collection's own rules, and `make parity` checks that every other message lint reports is Galaxy's.
- Write files exactly in the layout lint checks (field order, multi-line values as in [docs/format.md](docs/format.md#reading-multi-line-values)); `make lint` reports any difference.
- Don't run code from the tool repositories you read; deep lint extracts them with `git archive` and only parses them.
- Stop and ask when the fix would change outputs, touch dependencies, or needs a kind other than `compat`.
