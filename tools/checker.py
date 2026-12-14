"""Lint this patch collection, evaluate a patch file against a tool, and apply it.

    python -I -B tools/checker.py lint [--deep --repo OWNER/NAME=PATH ...]
    python -I -B tools/checker.py check PATCH TOOL_XML [--galaxy-series YY.N]
    python -I -B tools/checker.py apply PATCH TOOL_XML -o OUT [--galaxy-series YY.N]
    python -I -B tools/checker.py digest

Run it with a Python that has galaxy-tool-util (requirements-ci.txt). docs/format.md#lint lists the rules.
"""

import argparse
import copy
import dataclasses
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from xml.etree.ElementPath import xpath_tokenizer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import yaml  # noqa: E402
from lxml import etree  # noqa: E402

import engine  # noqa: E402
import galaxy_patches as G  # noqa: E402
import patch_yaml  # noqa: E402
import spec  # noqa: E402

from galaxy.tool_util.parser.factory import get_tool_source  # noqa: E402

_VERSION_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]*$")


# ---- tools ------------------------------------------------------------------------------------


def expand(tool_path):
    """Macro-expanded root element of a tool XML (Galaxy's expansion)."""
    return get_tool_source(config_file=str(tool_path)).root


# ---- evaluating a file: Galaxy's engine (galaxy_patches) ---------------------------------------

# Galaxy names the states it reports by key, collection and file; lint reads the units and trees only.
_UNNAMED = {"key": (G.keys.LOCAL, "lint", "0"), "collection": G.CollectionRef(name="lint", version="0")}


def galaxy_patch(data):
    """Galaxy's model of a file's data; ValueError with Galaxy's error when Galaxy refuses the file."""
    validation = G.validate_patch_data(data)
    if validation.patch is None:
        raise ValueError(f"Galaxy refuses the file: {validation.error}")
    return validation.patch


def mismatch_entry(mismatch, evaluated, units, bodies):
    """A mismatch (Galaxy's UnitMismatch, or None) of the unit evaluated (a UnitEvaluation of units, the evaluation's
    units; bodies: the op bodies of the file's ops) as lint --report, check and deep lint keep it (JSON): {"reason"},
    with "op", the op it is about as an index into the file's ops, when it is about one op, and for
    selector_count_changed "matched_before" and "matched_after", the elements the op's selector matched before and
    after the unit applied. For undoes_earlier_unit, "unit" (this unit's kind), "earlier_unit" (the kind of the unit it
    undoes) and "earlier_op" (that unit's op it no longer leaves in place, a file index), "op" (the op of this unit that
    undid it: engine.undoing_op, as Galaxy names the earlier op only) and, when the earlier op still reads as applied
    but its selector matches another number of elements, "matched_before" and "matched_after". None without a
    mismatch."""
    if mismatch is None:
        return None
    out = {"reason": str(mismatch.reason)}
    if mismatch.op_index is not None:
        out["op"] = evaluated.ops[mismatch.op_index]
    if mismatch.reason == G.MismatchReason.UNDOES_EARLIER_UNIT:
        earlier = next(u for u in units if u.kind == mismatch.earlier_unit)
        earlier_op = earlier.ops[mismatch.earlier_op_index]
        out["op"] = engine.undoing_op(evaluated, bodies, bodies[earlier_op])
        out.update(unit=str(evaluated.kind), earlier_unit=str(mismatch.earlier_unit), earlier_op=earlier_op)
    if mismatch.matched_before is not None:
        out.update(matched_before=mismatch.matched_before, matched_after=mismatch.matched_after)
    return out


@dataclass(frozen=True)
class Unit:
    """One unit of a file's ops as Galaxy's engine evaluated it, or the units of several kinds combined (file_unit)."""

    kind: str | None  # None for the whole file
    ops: tuple[int, ...]  # the unit's ops (those needed_from lets run), as indexes into the file's ops
    bodies: tuple  # their op bodies (Galaxy's model)
    root: etree._Element | None  # the tree the unit is evaluated on (the whole file: the unpatched tool)
    state: str  # applied, already_applied, mismatch or skipped; absent for a kind the file has no ops of
    mismatch: dict | None  # mismatch_entry of its mismatch: the first rule it breaks
    patched: etree._Element | None  # the patched tree's root element when the unit (or a unit of the file) applied
    op_states: tuple = ()  # each op's classification on the unit's input (unit_op_states)
    skipped_ops: tuple = ()  # the unit's kind's ops needed_from gated out, as indexes into the file's ops
    param_model: str | None = None  # how an applied unit changes the parameter model: same or unknown (Galaxy's)
    mismatches: tuple = ()  # mismatch_entry of every rule it breaks, its mismatch first (Galaxy's every_rule)


def unit_op_states(result, n):
    """Each op's classification on the unit's input, as a UnitResult of n ops says it: all pre when the ops applied (or
    applied but broke a unit rule), all post when already applied, the classifications of an op_does_not_apply
    mismatch, and neither for the op that no longer applies once the ones before it did; none for a unit the script
    guard mismatched (no op was classified) or that was skipped (result None)."""
    if result is None:
        return ()
    mismatch = result.mismatch
    if result.state == G.engine.ALREADY_APPLIED:
        return (G.engine.POST,) * n
    if mismatch is None:
        return (G.engine.PRE,) * n
    if mismatch.reason == G.MismatchReason.SCRIPT_GUARD:
        return ()
    if mismatch.reason == G.MismatchReason.OP_DOES_NOT_APPLY:
        return mismatch.classifications
    states = [G.engine.PRE] * n
    if mismatch.reason == G.MismatchReason.NO_LONGER_APPLIES:
        states[mismatch.op_index] = G.engine.NEITHER
    return tuple(states)


def galaxy_units(data, root, galaxy_series=None, tool_dir=None):
    """The file's units as Galaxy evaluates them on root (evaluate_patch_file, with every rule): python2to3, security,
    then compat ops, each unit on the tree the ones before it leave and refused when it undoes one of them, under
    Galaxy's default site policy, which demotes no unit (it takes every reproducibility level and requirement changes).
    root itself is never changed."""
    patch = galaxy_patch(data)
    evaluation = G.evaluate_patch_file(
        patch,
        etree.ElementTree(root),
        **_UNNAMED,
        path="",
        sha256="",
        galaxy_series=galaxy_series,
        tool_dir=tool_dir,
        run_checks=False,
    )
    file_bodies = tuple(op.body for op in patch.ops or ())
    units = []
    for evaluated in evaluation.units:
        ops, result = evaluated.ops, evaluated.result
        bodies = tuple(file_bodies[i] for i in ops)
        of_kind = [
            i for op in patch.ops_of_kind(evaluated.kind) for i, file_op in enumerate(patch.ops or []) if file_op is op
        ]
        skipped = tuple(i for i in of_kind if i not in ops)
        unit = Unit(
            evaluated.kind, ops, bodies, evaluated.input_tree.getroot(), G.engine.SKIPPED, None, None, (), skipped
        )
        if result is not None:
            # Galaxy's mismatches lists every rule broken, its mismatch first: each entry built once
            mismatches = tuple(mismatch_entry(m, evaluated, evaluation.units, file_bodies) for m in result.mismatches)
            unit = dataclasses.replace(
                unit,
                state=result.state,
                mismatch=mismatches[0] if mismatches else None,
                patched=result.tree.getroot() if result.tree is not None else None,
                op_states=unit_op_states(result, len(ops)),
                param_model=None if result.parameter_model is None else str(result.parameter_model),
                mismatches=mismatches,
            )
        units.append(unit)
    return units


def combined_state(states):
    """One state for a file's units: skipped if every unit is, else mismatch if one is, else applied if one is, else
    already_applied."""
    states = [s for s in states if s != G.engine.SKIPPED]
    if not states:
        return G.engine.SKIPPED
    for state in (G.engine.MISMATCH, G.engine.APPLIED):
        if state in states:
            return state
    return G.engine.ALREADY_APPLIED


def combined_param_model(units):
    """How a file's units change the parameter model, together: changed when a unit Galaxy refused changes it (that unit
    stays out of the tool, but the file doesn't keep the model), else unknown when an applied unit can't tell (Galaxy
    can't build its input tree's model), else same when one applied; None when none applied and none changed it."""
    changed, unknown = str(G.ParameterModelComparison.CHANGED), str(G.ParameterModelComparison.UNKNOWN)
    if any(u.param_model == changed for u in units):
        return changed
    applied = [u.param_model for u in units if u.state == G.engine.APPLIED]
    if not applied:
        return None
    return unknown if unknown in applied else str(G.ParameterModelComparison.SAME)


def file_unit(data, units, kind=None):
    """The unit a content is judged by, from the file's units (galaxy_units): with kind (an authored content's kind, or
    a mixed file's upstream entry's), that kind's unit, with state "absent" when the file has no ops of that kind;
    without kind (or with the file's own kind), the whole file: its one unit, or for a file of several kinds Galaxy's
    units each on the tree the ones before it leave, combined (combined_state, with the first mismatching unit's
    mismatch, the units' parameter model together, combined_param_model, and the tree Galaxy loads).
    Deep lint (authored contents and merges), the report and check read a content through this one function."""
    if kind is not None and kind != data.get("kind"):
        unit = next((u for u in units if u.kind == kind), None)
        if unit is None:
            return Unit(kind, (), (), units[0].root if units else None, "absent", None, None)
        return unit
    if len(units) == 1:
        return units[0]
    mismatching = next((u for u in units if u.state == G.engine.MISMATCH), None)
    patched = next((u.patched for u in reversed(units) if u.patched is not None), None)
    return Unit(
        None,
        tuple(i for u in units for i in u.ops),
        tuple(b for u in units for b in u.bodies),
        units[0].root,
        combined_state([u.state for u in units]),
        mismatching.mismatch if mismatching else None,
        patched,
        param_model=combined_param_model(units),
    )


def loaded_root(data, root, galaxy_series=None):
    """The tool Galaxy loads from root: every unit of the file that applies applied, each on the tree the ones before
    it leave; root itself when none applies."""
    patched = file_unit(data, galaxy_units(data, root, galaxy_series)).patched
    return root if patched is None else patched


def loaded_root_without_compat(data, root):
    """The tool a Galaxy below a mixed file's compat ops' needed_from loads from root: the tree the compat unit, which
    comes last, is evaluated on."""
    units = galaxy_units(data, root)
    return next((u.root for u in units if u.kind == spec.COMPAT), loaded_root(data, root))


def unit_ops(data, kind):
    """The ops of one kind's unit (an op's kind defaults to the file's)."""
    return [op for op in data["ops"] if isinstance(op, dict) and op.get("kind", data.get("kind")) == kind]


def checks_allowed(data):
    """True for the files that may carry checks: a security file with ops, or a mixed file with security ops."""
    if not isinstance(data.get("ops"), list) or not data["ops"]:
        return False
    if data.get("kind") == spec.SECURITY:
        return True
    return data.get("kind") == spec.MIXED and bool(unit_ops(data, spec.SECURITY))


def checked_contents(data):
    """The provenance.authored_against entries a file's checks are evaluated on (spec.CHECKED_KINDS)."""
    prov = data.get("provenance")
    authored = prov.get("authored_against") if isinstance(prov, dict) else None
    if not isinstance(authored, list):
        return []
    return [a for a in authored if isinstance(a, dict) and a.get("kind") in spec.CHECKED_KINDS]


def check_outcome(root, check):
    """(passes, what to show) for one check (an entry of a file's checks) on root, evaluated by Galaxy
    (evaluate_check, docs/format.md#checks). What it shows is what the outcome rests on: for an absent check what it
    finds (it fails on that), for a present check what it finds (it passes on that), or, for a present check with within
    that fails, the elements of within under which it finds nothing. A find is the text the pattern matches, or, without
    a pattern, the element itself, its path and start tag (engine.show_hit, from Galaxy's CheckHit); a within element by
    its path and start tag too (engine.show_element: Galaxy gives its path only)."""
    evaluation = G.evaluate_check(root, G.model.PatchCheck.model_validate(check))
    if evaluation.unmatched_within:
        return False, [engine.show_element(root, path) for path in evaluation.unmatched_within]
    shown = [hit.match if hit.match is not None else engine.show_hit(hit) for hit in evaluation.hits]
    return evaluation.passed, shown


def check_outcomes(data, root):
    """{index: (passes, what to show)} of each of the file's checks on root (check_outcome)."""
    return {i: check_outcome(root, check) for i, check in enumerate(data.get("checks") or [])}


def is_guard(check):
    """Whether check is an absent check without a pattern. Deep lint lets such a check pass on a content the file was
    written for, where every other check must fail: it can guard a guard the fix relies on (an element the ops add,
    such as a sanitizer, that a variant could switch off with an attribute). It must then be proved able to fail
    (guard_proof)."""
    kind, body = engine.unpack_check(check)
    return kind == spec.ABSENT and "pattern" not in body


# The attribute test a guard's path ends in, [@a] or [@a='v'] (either quote), and a single step under the tool root.
_SWITCH = re.compile(r"\[\s*@([A-Za-z_][\w.-]*)\s*(?:=\s*(?:'([^']*)'|\"([^\"]*)\")\s*)?\]$")
_ROOT_STEP = re.compile(r"(?:\./)?([A-Za-z_][\w.-]*)(?:\[[^/]*\])?")


def guard_proof(check, patched):
    """None when a guard check (is_guard) is proved able to fail on patched (a patched tool, expanded), else why it
    isn't. Its path must end in an attribute test, [@a] or [@a='v']; without that one test the path, P, selects the
    elements to switch. Where P selects elements in patched, setting a on all of them (to False for [@a], to v for
    [@a='v']) must make the check fail; where P selects none and is a single step under the tool, such as options,
    adding <step a="False"/> (or v) under the tool must. Anything else isn't proved: such a check must fail on the
    contents the file was written for, like any other."""
    path = engine.unpack_check(check)[1]["path"]
    m = _SWITCH.search(path)
    base = path[: m.start()] if m else ""
    if not m or not base or base.endswith("/"):
        return "its path doesn't end in an attribute test, such as [@sanitize] or [@sanitize='False']"
    attr = m.group(1)
    value = next((v for v in m.group(2, 3) if v is not None), "False")
    work = copy.deepcopy(patched)
    sites = G.xmlutil.find(work, base)
    step = _ROOT_STEP.fullmatch(base)
    if sites:
        for site in sites:
            site.set(attr, value)
        mutation = f'{attr}="{value}" set on what {base} selects'
    elif step:
        etree.SubElement(work, step.group(1), {attr: value})
        mutation = f'<{step.group(1)} {attr}="{value}"/> added under the tool'
    else:
        return f"{base} selects no element in the patched tool, and isn't a single step under the tool"
    if check_outcome(work, check)[0]:
        return f"it still passes with {mutation}"
    return None


def evaluate_file(data, root, tool_path=None, galaxy_series=None, with_model=True, kind=None):
    """Evaluate a patch file on an expanded tool root with Galaxy's engine, for the unit file_unit gives (the whole
    file without kind): its state (applied, already_applied, mismatch or skipped) and, for a mismatch, why (Galaxy's
    UnitMismatch, its op numbered in the file: mismatch_entry); each unit's state, ops and mismatch (kinds); whether an
    op reaches into requirements; and, with with_model where the unit applied, how it changes the parameter model, same
    or unknown (Galaxy's UnitResult.parameter_model; Galaxy's unit doesn't apply when it changes). Galaxy's applied is
    idempotent, with every selector matching as many elements after as before and every earlier unit's ops left in
    place: each is a mismatch reason."""
    tool_dir = os.path.dirname(os.path.abspath(tool_path)) if tool_path else None
    units = galaxy_units(data, root, galaxy_series, tool_dir)
    unit = file_unit(data, units, kind)
    res = {"state": unit.state}
    if unit.mismatch is not None:
        res["mismatch"] = unit.mismatch
    res["kinds"] = {u.kind: unit_entry(u) for u in units}
    patched = unit.patched
    tree = unit.root if patched is None else patched
    res["touches_requirements"] = any(engine.touches_requirements(tree, body) for body in unit.bodies)
    if patched is not None:
        if with_model and unit.param_model is not None:
            res["param_model"] = unit.param_model
        res["_patched"] = patched
    return res


def unit_entry(unit):
    """One unit as check's kinds (and evaluate_file's) report it: its state, the ops it evaluated and each one's
    classification (op_states, in the same order; none when the unit was skipped or the script guard mismatched), the
    ops needed_from gated out (skipped_ops, when there are any), and for a mismatch its mismatch (mismatch_entry: the
    first rule it breaks) and mismatches (every rule it breaks, that one first)."""
    out = {"state": unit.state, "ops": list(unit.ops), "op_states": [str(s) for s in unit.op_states]}
    if unit.skipped_ops:
        out["skipped_ops"] = list(unit.skipped_ops)
    if unit.mismatch:
        out["mismatch"] = unit.mismatch
        out["mismatches"] = list(unit.mismatches)
    return out


def mismatch_message(mismatch):
    """How deep lint words a unit that applied but broke one of Galaxy's unit rules (mismatch: mismatch_entry, its ops
    numbered in the file); None for any other mismatch, which deep lint words by its state."""
    m = mismatch or {}
    reason = m.get("reason")
    counts = f"({m['matched_before']} before, {m['matched_after']} after)" if "matched_before" in m else ""
    if reason == str(G.MismatchReason.NOT_IDEMPOTENT):
        return f"apply is not idempotent: op {m['op']} doesn't read as applied after patching"
    if reason == str(G.MismatchReason.SELECTOR_COUNT_CHANGED):
        return f"op {m['op']} matches a different node count after patching {counts}"
    if reason == str(G.MismatchReason.UNDOES_EARLIER_UNIT):
        undone = f"op {m['op']} ({m['unit']}) undoes op {m['earlier_op']} ({m['earlier_unit']})"
        if counts:
            return f"{undone}: op {m['earlier_op']} matches a different node count after patching {counts}"
        return f"{undone}: op {m['earlier_op']} doesn't read as applied after patching"
    if reason == str(G.MismatchReason.PARAMETER_MODEL_CHANGED):
        return "parameter model changed after patching"
    return None


# Galaxy's mismatch reasons for a unit whose ops applied but broke one of its rules (check and apply exit 3)
UNIT_RULES = tuple(
    str(r)
    for r in (
        G.MismatchReason.NOT_IDEMPOTENT,
        G.MismatchReason.SELECTOR_COUNT_CHANGED,
        G.MismatchReason.UNDOES_EARLIER_UNIT,
        G.MismatchReason.PARAMETER_MODEL_CHANGED,
    )
)


# ---- the collection ---------------------------------------------------------------------------


def iter_patch_files(collection_root):
    """Every .yml file under patches/, directories and names sorted."""
    base = os.path.join(collection_root, "patches")
    for d, _, files in sorted(os.walk(base)):
        for f in sorted(files):
            if f.endswith(".yml"):
                yield os.path.join(d, f)


def collection_digest(collection_root):
    """The digest Galaxy computes for the collection (collection_digest; docs/format.md#collectionyml), which
    collection.yml carries."""
    return G.collection_digest(collection_root)


def key_info(path, collection_root):
    """What Galaxy's collection walk makes of the patch file at path (key_info_for_path): its key (a tuple, None for a
    path it doesn't read as a patch file), an override's changeset, or why it has no key (why_not_a_key words it)."""
    return G.key_info_for_path(collection_rel(path, collection_root))


def collection_rel(path, collection_root):
    """path relative to the collection root, with "/" separators, as Galaxy's walk names a file."""
    return os.path.relpath(os.path.abspath(path), os.path.abspath(collection_root)).replace(os.sep, "/")


_LAYOUT = "it isn't patches/<owner>/<repo>/<tool_id>/<version>.yml or patches/_local/<tool_id>/<version>.yml"
_OVERRIDE = "an override, @<changeset>.yml, is for a Tool Shed tool, named by a changeset of 12 or 40 hex digits"


def why_not_a_key(info):
    """Why Galaxy's walk doesn't key a file, in lint's words, from Galaxy's reason (info: key_info_for_path's
    PathKeyInfo, with no key)."""
    reason, name = info.reason, info.name
    words = {
        G.NotAKeyReason.OUTSIDE_PATCHES: "it isn't under patches/",
        G.NotAKeyReason.LOST_AND_FOUND: f"Galaxy never reads patches/{G.keys.LOST_AND_FOUND}/",
        G.NotAKeyReason.WRONG_DEPTH: _LAYOUT,
        G.NotAKeyReason.NOT_A_SEGMENT: f"{name!r} isn't a key segment (empty, or hidden)",
        G.NotAKeyReason.BUNDLED_TOOL: "no keys for Galaxy-bundled tools (converters, __internal__ tools)",
        G.NotAKeyReason.EXCLUSIONS_FILE: "an exclusions file, not a patch file",
        G.NotAKeyReason.NOT_A_PATCH_FILE: f"{name!r} isn't a patch file (only .yml files are)",
        G.NotAKeyReason.LOCAL_OVERRIDE: f"{name!r} is a directory of overrides of a _local tool: {_OVERRIDE}",
        G.NotAKeyReason.OVERRIDE_NAME: f"{name!r} is in a version's directory of overrides: {_OVERRIDE}",
    }
    return words.get(reason, f"Galaxy's walk doesn't read it ({reason})")


def _scalar_spans(node):
    """((line, column), (line, column)) of every scalar in a composed document, keys included; a block scalar's span
    starts after its header (| or > and indicators), where a comment may follow."""
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            yield from _scalar_spans(k)
            yield from _scalar_spans(v)
    elif isinstance(node, yaml.SequenceNode):
        for v in node.value:
            yield from _scalar_spans(v)
    elif isinstance(node, yaml.ScalarNode):
        start, end = (node.start_mark.line, node.start_mark.column), (node.end_mark.line, node.end_mark.column)
        if node.style in ("|", ">"):
            start = (start[0] + 1, 0)  # the content starts on the next line; end is column 0 after its last line
        yield start, end


def comment_lines(text):
    """(line number, comment) for every comment of a patch file's text: the text from a # that starts a line or
    follows white space, outside every scalar (so not a # inside a value, such as a Cheetah ## comment in a command or
    an issue number in a quoted string)."""
    lines = text.splitlines()
    spans = {i: [] for i in range(len(lines))}
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        node = None
    for (sl, sc), (el, ec) in _scalar_spans(node) if node is not None else ():
        for i in range(sl, min(el, len(lines) - 1) + 1):
            a = sc if i == sl else 0
            b = ec if i == el else len(lines[i])
            if a < b:
                spans[i].append((a, b))
    out = []
    for i, line in enumerate(lines):
        for m in re.finditer(r"(?:^|(?<=\s))#", line):
            if not any(a <= m.start() < b for a, b in spans[i]):
                out.append((i + 1, line[m.start() :]))
                break
    return out


# ---- static lint ------------------------------------------------------------------------------


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _lint_needed_from(v, where="needed_from"):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return [f'{where} must be a quoted string such as "26.1"; YAML read it as the number {v}']
    if not isinstance(v, str) or not re.fullmatch(spec.NEEDED_FROM, v):
        return [f'{where} must be one release series "YY.N" (e.g. "26.1"), not {v!r}']
    return []


def _lint_galaxy_change(changes):
    if not isinstance(changes, list) or not changes:
        return ["galaxy_change must be a non-empty list of {repo, pr | commit}"]
    errs = []
    for j, g in enumerate(changes):
        refs = [r for r in spec.GALAXY_CHANGE_REFS if isinstance(g, dict) and r in g]
        if not isinstance(g, dict) or set(g) != {"repo", *refs} or len(refs) != 1:
            errs.append(f"galaxy_change {j}: needs repo and exactly one of {spec.GALAXY_CHANGE_REFS}")
            continue
        if not isinstance(g["repo"], str) or not re.fullmatch(spec.REPO_NAME, g["repo"]):
            errs.append(f"galaxy_change {j}: repo must be owner/name")
        if "pr" in g and (not _is_int(g["pr"]) or g["pr"] < 1):
            errs.append(f"galaxy_change {j}: pr must be a positive integer")
        if "commit" in g and (not isinstance(g["commit"], str) or not re.fullmatch(spec.GIT_SHA, g["commit"])):
            errs.append(f"galaxy_change {j}: commit must be 7-40 lowercase hex digits")
    return errs


def _lint_upstream(ups):
    if not isinstance(ups, list):
        return ["upstream must be a list"]
    errs = []
    for j, u in enumerate(ups):
        if (
            not isinstance(u, dict)
            or not spec.UPSTREAM_KEYS <= set(u) <= spec.UPSTREAM_KEYS | spec.UPSTREAM_OPTIONAL_KEYS
        ):
            errs.append(
                f"upstream {j}: needs {sorted(spec.UPSTREAM_KEYS)}, and optionally {sorted(spec.UPSTREAM_OPTIONAL_KEYS)}"
            )
            continue
        if not isinstance(u["repo"], str) or not re.fullmatch(spec.REPO_NAME, u["repo"]):
            errs.append(f"upstream {j}: repo must be owner/name")
        if not _is_int(u["pr"]) or u["pr"] < 1:
            errs.append(f"upstream {j}: pr must be a positive integer")
        if not isinstance(u["merge_commit"], str) or not re.fullmatch(r"[0-9a-f]{40}", u["merge_commit"]):
            errs.append(f"upstream {j}: merge_commit must be 40 lowercase hex digits")
        if "kind" in u and u["kind"] != spec.COMPAT:
            errs.append(f"upstream {j}: kind must be compat in this collection")
        if "subset" in u and u["subset"] is not True:
            errs.append(f"upstream {j}: subset is written only as subset: true")
        notes = [k for k in ("dropped", "variant") if k in u]
        for k in notes:
            if not isinstance(u[k], str) or not u[k].strip():
                errs.append(f"upstream {j}: {k} must be a non-empty string")
        if u.get("subset") is True and not notes:
            errs.append(f"upstream {j}: subset: true needs dropped (what the patch leaves out, and why) or variant")
        if notes and "subset" not in u:
            errs.append(f"upstream {j}: {' and '.join(notes)} only go with subset: true")
        if "merge_state" in u and u["merge_state"] not in spec.MERGE_STATES:
            errs.append(f"upstream {j}: merge_state must be one of {spec.MERGE_STATES} (absent means already_applied)")
    return errs


def _lint_path(where, path):
    if not isinstance(path, str) or not path.strip():
        return [f"{where}: path must be a non-empty string"]
    if path.startswith("/") or ".." in path.split("/"):
        return [f"{where}: path must be relative to the repository root, without '..'"]
    return []


def open_upstream(data):
    """The check indexes provenance.open_upstream lists, as a set; empty when it lists none, or isn't a list of
    integers (lint reports that)."""
    prov = data.get("provenance")
    listed = prov.get("open_upstream") if isinstance(prov, dict) else None
    if not isinstance(listed, list) or not all(_is_int(i) for i in listed):
        return set()
    return set(listed)


def security_upstream(data):
    """The upstream entries a file's checks are evaluated at (spec.CHECKED_KINDS)."""
    ups = data.get("upstream")
    return (
        [u for u in ups if isinstance(u, dict) and u.get("kind") in spec.CHECKED_KINDS] if isinstance(ups, list) else []
    )


def _lint_open_upstream(data):
    """provenance.open_upstream (docs/format.md#provenance): a non-empty list of distinct check indexes in ascending
    order, each naming one of the file's checks, in a file with a security upstream entry."""
    prov = data["provenance"]
    if not isinstance(prov, dict) or "open_upstream" not in prov:
        return []
    listed = prov["open_upstream"]
    if not isinstance(listed, list) or not listed or not all(_is_int(i) for i in listed):
        return ["provenance.open_upstream must be a non-empty list of check indexes"]
    errs = []
    if listed != sorted(set(listed)):
        errs.append("provenance.open_upstream: indexes must be distinct and in ascending order")
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        errs.append("provenance.open_upstream is only for a file with checks")
    else:
        errs += [
            f"provenance.open_upstream: no check {i} (the file has {len(checks)})"
            for i in listed
            if not 0 <= i < len(checks)
        ]
    if not security_upstream(data):
        errs.append(
            "provenance.open_upstream needs an upstream entry without kind or with kind: security (the merge that"
            " leaves the hole open)"
        )
    return errs


def _lint_provenance(prov, data):
    """The provenance mapping (docs/format.md#provenance)."""
    if not isinstance(prov, dict):
        return ["provenance must be a mapping"]
    # Galaxy reads provenance as dict[str, Any] and refuses a non-string key (YAML reads unquoted on/no/2026 as
    # bool or int).
    errs = [f"provenance: key {k!r} must be a string; quote it" for k in prov if not isinstance(k, str)]
    errs += [f"provenance: unknown key {k}" for k in prov if isinstance(k, str) and k not in spec.PROVENANCE_ORDER]
    authored = prov.get("authored_against")
    if not isinstance(authored, list) or not authored:
        return errs + ["provenance.authored_against must be a non-empty list"]
    seen = set()
    for j, a in enumerate(authored):
        where = f"provenance.authored_against {j}"
        if not isinstance(a, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        keys = set(a) - {"kind"}
        if keys == spec.AUTHORED_GIT_KEYS:
            if not isinstance(a["repo"], str) or not re.fullmatch(spec.REPO_NAME, a["repo"]):
                errs.append(f"{where}: repo must be owner/name")
            if not isinstance(a["commit"], str) or not re.fullmatch(spec.FULL_SHA, a["commit"]):
                errs.append(f"{where}: commit must be the full sha, 40 lowercase hex digits")
        elif keys == spec.AUTHORED_SHED_KEYS:
            errs.append(
                f"{where}: a Tool Shed content isn't used in this collection, whose contents are git commits of content"
                " repositories (repo, commit, path)"
            )
            continue
        else:
            errs.append(
                f"{where}: needs {sorted(spec.AUTHORED_GIT_KEYS)} (a git commit) or {sorted(spec.AUTHORED_SHED_KEYS)}"
                " (a Tool Shed changeset), and optionally kind"
            )
            continue
        errs += _lint_path(where, a["path"])
        if "kind" in a:
            if a["kind"] not in spec.AUTHORED_KINDS:
                errs.append(f"{where}: kind must be one of {spec.AUTHORED_KINDS}")
            elif data.get("kind") != spec.MIXED:
                errs.append(f"{where}: kind is only for a mixed file; here the content is checked for the whole file")
            elif isinstance(data.get("ops"), list) and not unit_ops(data, a["kind"]):
                errs.append(f"{where}: the file has no {a['kind']} ops")
        ident = tuple(sorted((k, str(v)) for k, v in a.items()))
        if ident in seen:
            errs.append(f"{where}: listed twice")
        seen.add(ident)
    return errs


def _tokens(target):
    """ElementPath's tokens of a selector, without white space; raises SyntaxError (or KeyError, ValueError) on one it
    can't tokenize, such as a prefix without a namespace map."""
    return [t for t in xpath_tokenizer(target) if t != ("", "")]


def selector_tags(target):
    """The tag names a selector's steps name, in order, predicates included ([valid]): ElementPath's tokens, without
    attribute names, compared values, positions ([1], last()-1) and function names. lxml's ElementPath checks no
    name once "{" is refused: a name lxml refuses as an element's (inputs/9x) matches nothing."""
    tokens = _tokens(target)
    names, depth = [], 0
    for i, (op, tag) in enumerate(tokens):
        depth += {"[": 1, "]": -1}.get(op, 0)
        if not tag:
            continue
        before = tokens[i - 1][0] if i else ""
        after = tokens[i + 1][0] if i + 1 < len(tokens) else ""
        if before in ("@", "=", "!=") or after == "()" or (depth and re.fullmatch(r"-?\d+", tag)):
            continue
        names.append(tag)
    return names


def selector_attributes(target):
    """The attribute names a selector's predicates test ([@name], [@name='v']), in order. lxml's ElementPath checks
    none once "{" is refused: one lxml refuses to set ([@9x]) matches nothing."""
    tokens = _tokens(target)
    return [tag for i, (_, tag) in enumerate(tokens) if tag and i and tokens[i - 1][0] == "@"]


def unindexed_sanitizer(target):
    """Whether a selector has a step whose tag is sanitizer without [1] as that step's first predicate. Galaxy reads
    only a parameter's first <sanitizer> child (input_elem.find("sanitizer")), so a present check must select that
    one; sanitizer[1][@a='v'] is the first sanitizer, when it has a='v'. Names inside predicates ([sanitizer]) aren't
    steps. A selector that doesn't tokenize has none (selector lint refuses it)."""
    try:
        tokens = _tokens(target)
    except (SyntaxError, KeyError, ValueError):
        return False
    depth = 0
    for i, (op, tag) in enumerate(tokens):
        if depth == 0 and tag == "sanitizer" and (i == 0 or tokens[i - 1][0] != "@"):
            if [t for t in tokens[i + 1 : i + 4]] != [("[", ""), ("", "1"), ("]", "")]:
                return True
        depth += {"[": 1, "]": -1}.get(op, 0)
    return False


def _outside_quotes(target):
    """The characters of a selector outside its quoted predicate values ('...' or "...")."""
    quote = None
    for c in target:
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        else:
            yield c


def _brace_outside_quotes(target):
    """Whether a selector has a "{" outside a quoted predicate value: a namespaced name ({urn:x}param). Tool XML has no
    namespaced elements or attributes, and a quote inside the braces ({urn:'x}param x) would hide what follows from
    the whitespace scan, so lint refuses them."""
    return "{" in _outside_quotes(target)


def _whitespace_outside_quotes(target):
    """Whether a selector has white space outside a quoted predicate value ('...' or "..."): lxml raises "Empty tag
    name" on 'inputs/param x' only when it evaluates it, and accepts [@name = "x"], which selectors don't write so
    that they keep one form."""
    return any(c.isspace() for c in _outside_quotes(target))


def _bad_tag(name):
    try:
        etree.Element(name)
    except ValueError:
        return True
    return False


def _bad_attribute(name):
    try:
        etree.Element("x").set(name, "")
    except ValueError:
        return True
    return False


def _lint_selector(where, target):
    """A selector string (an op's path or parent, an add_element position's child path, a check's path or within): not
    a tool identity attribute, without white space or "{" outside a quoted value, parsable by lxml's ElementPath,
    without "!=" (which lxml's ElementPath doesn't support: it matches nothing), and every tag name and every attribute
    name a predicate tests in it one lxml accepts; . or an empty string is the tool root. The names are checked one by
    one, since lxml's ElementPath checks none of them (one it refuses just matches nothing)."""
    errs = []
    if _whitespace_outside_quotes(target):
        errs.append(f"{where}: whitespace outside a quoted value in selector {target!r}")
    if _brace_outside_quotes(target):
        errs.append(f"{where}: namespaced name outside a quoted value in selector {target!r}")
    if errs:  # (before the probe, whose "Empty tag name" or "Invalid tag name" would say less)
        return errs
    attrs = "|".join(spec.FORBIDDEN_ROOT_ATTRS)
    if re.search(rf"(^|/)\.?/?@({attrs})\b", target):
        errs.append(f"{where}: the selector targets a tool identity attribute")
    try:
        if target not in (".", ""):
            etree.fromstring("<tool><x/></tool>").findall(target)
        tokens = _tokens(target)
    except (SyntaxError, KeyError, ValueError) as e:
        return [*errs, f"{where}: invalid selector {target!r}: {e}"]
    if any(op == "!=" for op, _ in tokens):
        errs.append(f"{where}: '!=' is not supported by lxml's ElementPath (it matches nothing): {target}")
    errs += [
        f"{where}: invalid tag name {name!r} in selector {target!r}" for name in selector_tags(target) if _bad_tag(name)
    ]
    errs += [
        f"{where}: invalid attribute name {name!r} in selector {target!r}"
        for name in selector_attributes(target)
        if _bad_attribute(name)
    ]
    return errs


def _lint_checks(data):
    """The checks list (docs/format.md#checks): its shape, and the files that may carry it. A body's key order is
    layout lint's (tools/patch_yaml.py)."""
    checks = data["checks"]
    if not checks_allowed(data):
        kind = data.get("kind")
        what = {spec.SECURITY: "a security file without ops", spec.MIXED: "a mixed file without security ops"}
        return [
            "checks: only a security file with ops, or a mixed file with security ops, may carry checks; this is"
            f" {what.get(kind, f'a {kind} file')}"
        ]
    if not isinstance(checks, list) or not checks:
        return ["checks must be a non-empty list"]
    errs = []
    if isinstance(data.get("provenance"), dict) and not checked_contents(data):
        errs.append("checks need an authored_against content without kind or with kind: security to be evaluated on")
    for i, check in enumerate(checks):
        where = f"check {i}"
        try:
            kind, body = engine.unpack_check(check)
        except engine.OpError as e:
            errs.append(f"{where}: {e}; the check types are {list(spec.CHECK_TYPES)}")
            continue
        fields, required = spec.CHECK_FIELDS[kind], spec.CHECK_REQUIRED[kind]
        if kind == spec.ABSENT and isinstance(body, dict) and "within" in body:
            errs.append(f"{where}: within is only for present checks")
            continue
        if not isinstance(body, dict) or not set(required) <= set(body) <= set(fields):
            optional = [k for k in fields if k not in required]
            note = f" ({' and '.join(optional)} optional)" if optional else ""
            errs.append(f"{where} {kind}: fields must be {list(fields)}{note}")
            continue
        bad = [k for k in fields if k in body and not isinstance(body[k], str)]
        errs += [f"{where}: {k} must be a string" for k in bad]
        if "within" in body and "within" not in bad:
            if not body["within"].strip():
                errs.append(f"{where}: within must be a non-empty selector")
            else:
                errs += _lint_selector(f"{where} within", body["within"])
        if "path" not in bad:
            errs += _lint_selector(where, body["path"])
        if kind == spec.PRESENT:
            errs += [
                f"{where}: a param's first <sanitizer> is the only one Galaxy reads: write sanitizer[1] (first predicate)"
                f" in {field}"
                for field in ("within", "path")
                if field in body and field not in bad and unindexed_sanitizer(body[field])
            ]
        if "pattern" in body and "pattern" not in bad:
            try:
                re.compile(body["pattern"])
            except re.error as e:
                errs.append(f"{where}: pattern doesn't compile: {e}")
            if not body["pattern"]:
                errs.append(f"{where}: pattern must be non-empty")
        if "reason" not in bad and body["reason"].strip() in ("", "TODO"):
            errs.append(f"{where}: reason must be a non-empty string")
    return errs


def _lint_op(i, op):
    errs = []
    try:
        kind, body = engine.unpack(op)
    except engine.OpError as e:
        return [f"op {i}: {e}"]
    if "kind" in op and op["kind"] != spec.COMPAT:
        errs.append(f"op {i}: kind must be compat in this collection")
    if "needed_from" in op:
        errs += _lint_needed_from(op["needed_from"], f"op {i}: needed_from")
    need = spec.OP_FIELDS[kind]
    if not isinstance(body, dict) or set(body) != need:
        return errs + [f"op {i} {kind}: fields must be {sorted(need)}"]
    if not _is_int(body["occurrences"]) or body["occurrences"] < 1:
        errs.append(f"op {i}: occurrences must be an exact positive integer")
    target = body.get("path", body.get("parent"))
    if not isinstance(target, str):
        return errs + [f"op {i}: the selector must be a string"]
    for fk in ("old", "new"):
        if fk in body and (not isinstance(body[fk], str) or not body[fk]):
            errs.append(f"op {i}: {fk} must be a non-empty string")
    if errs:
        return errs
    if kind == "replace_text" and body["old"] == body["new"]:
        errs.append(f"op {i}: old == new")
    if kind == "replace_element" and target in (".", ""):
        errs.append(f"op {i}: replace_element on the tool root is forbidden")
    if re.search(r"requirement|container", target):
        errs.append(f"op {i}: compat ops can't touch requirements")
    errs += _lint_selector(f"op {i}", target)
    if kind == "add_element":
        pos = body["position"]
        if pos not in ("first", "last") and not re.fullmatch(r"(before|after):\S.*", str(pos)):
            errs.append(f"op {i}: position must be first, last, before:<child path> or after:<child path>")
        elif pos not in ("first", "last"):
            child = pos.partition(":")[2]
            child_errs = _lint_selector(f"op {i} position", child)
            if not child_errs and _GALAXY_ROOT_SELF.match(child.strip()):  # (the parent itself: no child)
                child_errs = [f"op {i}: position must be first, last, before:<child path> or after:<child path>"]
            errs += child_errs
    for fk in ("old", "new"):
        if kind == "replace_text" or fk not in body:
            continue
        try:
            frag = G.xmlutil.parse_fragment(body[fk])
        except etree.XMLSyntaxError as e:
            errs.append(f"op {i}: {fk} is not an XML fragment: {e}")
            continue
        if frag.tag == "tool":
            errs.append(f"op {i}: a fragment may not be a <tool> element")
        if any(isinstance(x.tag, str) and x.tag in spec.REQUIREMENT_TAGS for x in frag.iter()):
            errs.append(f"op {i}: compat ops can't touch requirements")
    return errs


# ---- reproducibility_reason below the proposed level ---------------------------------------
# Galaxy's rule "reproducibility below the proposed level needs reproducibility_reason", which Galaxy enforced when it
# loaded a file (PatchFile._check_ops_fields in lib/galaxy/tool_util/patches/model.py) until its lenient loading on
# galaxyproject/galaxy#25233 (af8296f0c45) dropped it. Lint carries it now, ported as Galaxy wrote it: propose_level,
# _op_tags, policy_governs and policy_ops from model.py, selector_tag and selects_root from xmlutil.py, on Galaxy's
# fragment parser and requirement rule (galaxy_patches.xmlutil). The proposal never is identical, so every compat file
# here needs a reason.
_GALAXY_STRUCTURAL_TAGS = frozenset({"tool", "inputs", "section", "conditional", "when", "repeat"})
_GALAXY_VALIDATOR_TAGS = frozenset({"validator", "param"})
_GALAXY_UNUSUAL_TAGS = frozenset(
    {"sanitizer", "valid", "mapping", "add", "remove", "command", "configfile", "configfiles"}
)
_GALAXY_PREDICATE = re.compile(r"\[[^\]]*\]")
_GALAXY_ROOT_SELF = re.compile(r"^\.?(\[[^\]]*\])*$")


def _galaxy_selector_tag(path):
    """Tag of the last ElementPath step with predicates stripped; None for the root."""
    if _GALAXY_ROOT_SELF.match(path.strip()):
        return None
    last = _GALAXY_PREDICATE.sub("", path).rstrip("/").split("/")[-1]
    return last or None


def _galaxy_op_parts(op):
    """(selector, fragments) of an op, as Galaxy's op bodies give them."""
    kind, body = engine.unpack(op)
    selector = body["parent"] if kind == "add_element" else body["path"]
    if not isinstance(selector, str) or _lint_selector("op", selector):
        raise ValueError(f"invalid selector {selector!r}")  # Galaxy refuses the file before it proposes a level
    if kind == "add_element":
        return selector, [body["new"]]
    if kind == "replace_element":
        return selector, [body["old"], body["new"]]
    return selector, []


def _galaxy_op_tags(selector, fragments):
    tags = {_galaxy_selector_tag(selector)} | {str(G.xmlutil.parse_fragment(f).tag) for f in fragments}
    return {t for t in tags if t is not None} - _GALAXY_STRUCTURAL_TAGS


def galaxy_propose_level(ops):
    """Galaxy's proposal for ops: the lowest level their targets allow; never identical."""
    unusual = False
    for op in ops:
        selector, fragments = _galaxy_op_parts(op)
        tags = _galaxy_op_tags(selector, fragments)
        if G.xmlutil.selector_mentions_requirements(selector) or any(
            G.xmlutil.fragment_touches_requirements(f) for f in fragments
        ):
            return "ordinary_inputs"
        if "validator" in tags and tags <= _GALAXY_VALIDATOR_TAGS:
            continue
        if tags & _GALAXY_UNUSUAL_TAGS:
            unusual = True
        else:
            return "ordinary_inputs"
    return "unusual_inputs" if unusual else "rejects_inputs"


def policy_ops(data):
    """The ops reproducibility describes: all of them, except in a mixed file with security ops, only those."""
    ops = data["ops"]
    if data.get("kind") != spec.MIXED:
        return ops
    kinds = [op.get("kind") for op in ops]
    return [op for op, k in zip(ops, kinds) if k == spec.SECURITY or spec.SECURITY not in kinds]


def reason_below_proposal(data):
    """The error for a file whose level is below Galaxy's proposal without a reproducibility_reason, else None.

    python2to3 files are identical by construction, so they are exempt. A file whose ops other rules refuse isn't
    judged. This collection lints compat files only; the rule is Galaxy's, for every kind."""
    level = data.get("reproducibility")
    if data.get("kind") == spec.PYTHON2TO3 or level not in spec.LEVELS or data.get("reproducibility_reason"):
        return None
    try:
        proposed = galaxy_propose_level(policy_ops(data))
    except (engine.OpError, etree.XMLSyntaxError, AttributeError, KeyError, TypeError, ValueError):
        return None
    if spec.LEVELS.index(level) < spec.LEVELS.index(proposed):
        return f"reproducibility below the proposed {proposed!r} needs reproducibility_reason"
    return None


def lint_patch(data):
    """Static checks of one patch file's data; a list of error strings."""
    if not isinstance(data, dict):
        return ["file is not a mapping"]
    errs = [f"unknown key {k}" for k in data if k not in spec.TOP_LEVEL_ORDER]
    errs += [f"{k} is required" for k in spec.REQUIRED_KEYS if k not in data]
    if data.get("format_version") != spec.FORMAT_VERSION:
        errs.append("format_version must be 1")
    if data.get("kind") not in spec.COLLECTION_KINDS:
        errs.append(f"kind must be one of {spec.COLLECTION_KINDS} in this collection")
    if "needed_from" in data:
        errs += _lint_needed_from(data["needed_from"])
    if "galaxy_change" in data:
        errs += _lint_galaxy_change(data["galaxy_change"])
    errs += _lint_upstream(data.get("upstream", []))
    if "reproducibility" in data and data["reproducibility"] != "identical":
        errs.append("compat ops must be reproducibility: identical")
    for k in ("reproducibility_doc", "reproducibility_reason"):
        if k in data and (not isinstance(data[k], str) or data[k].strip() in ("", "TODO")):
            errs.append(f"{k} must be a non-empty string")
    if isinstance(data.get("ops"), list) and data["ops"]:
        below = reason_below_proposal(data)
        if below:
            errs.append(below)
    if "param_model" in data and data["param_model"] != "unknown":
        errs.append("param_model may only be 'unknown'")
    ops = data.get("ops")
    if "ops" in data and (not isinstance(ops, list) or not ops):
        errs.append("ops must be a non-empty list")
    elif isinstance(ops, list):
        for i, op in enumerate(ops):
            errs += _lint_op(i, op)
    if "checks" in data:
        errs += _lint_checks(data)
    if "provenance" in data:
        errs += _lint_provenance(data["provenance"], data)
        errs += _lint_open_upstream(data)
    return errs


def lint_comments(text):
    """Comments, the header included, are prose no tool reads (docs/format.md#header); lint refuses comments shaped
    like metadata, wherever they are in the file."""
    errs = []
    for n, comment in comment_lines(text):
        norm = re.sub(r"\s+", " ", comment.strip()).lower()
        for label, pattern, field in spec.REFUSED_COMMENTS:
            if re.search(pattern, norm):
                where = f"line {n} {comment.strip()!r}: {label!r} isn't written in a comment"
                errs.append(
                    f"{where}; use {field}" if field else f"{where} (a shape refused in Galaxy's patch collections)"
                )
                break
    return errs


def lint_key(info):
    """A file's key (info: key_info): Galaxy reads the path as a patch file (why_not_a_key, from Galaxy's reason, says
    why not), and the version is path-safe."""
    if info.key is None:
        return [f"path is not a key Galaxy reads: {why_not_a_key(info)} (docs/format.md#keys-and-paths)"]
    v = info.key[-1]
    return [] if _VERSION_SAFE.match(v) and v not in (".", "..") else [f"version not path-safe: {v}"]


# ---- deep lint: evaluate each file on the contents it names -----------------------------------


class Contents:
    """Tool contents read from local git clones of the content repositories, extracted with `git archive`."""

    def __init__(self, repos, clones_dir):
        self.repos = repos  # owner/name -> clone path
        self.clones_dir = clones_dir
        self.tmp = tempfile.TemporaryDirectory(prefix="tool-patches-")
        self._n = 0

    def release(self):
        """Delete the extracted contents (called after each file, so extracts don't accumulate)."""
        for name in os.listdir(self.tmp.name):
            shutil.rmtree(os.path.join(self.tmp.name, name), ignore_errors=True)

    def clone(self, repo):
        path = self.repos.get(repo) or os.path.join(self.clones_dir, repo.split("/")[1])
        return path if os.path.isdir(path) else None

    def _git(self, clone, *args):
        return subprocess.run(["git", "-C", clone, *args], capture_output=True, check=False)

    def resolve(self, repo, commit):
        """The full sha of commit in repo's clone, or commit itself when it can't be resolved uniquely."""
        clone = self.clone(repo)
        if clone is None:
            return commit
        r = self._git(clone, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
        return r.stdout.decode().strip() if r.returncode == 0 else commit

    def _extract(self, clone, commit, dirs):
        self._n += 1
        dest = os.path.join(self.tmp.name, str(self._n))
        os.makedirs(dest)
        r = self._git(clone, "archive", "--format=tar", commit, "--", *sorted(dirs))
        if r.returncode:
            raise LookupError(r.stderr.decode(errors="replace").strip())
        with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
            tar.extractall(dest, filter="data")
        return dest

    def expand(self, repo, commit, path):
        """(root, tool path) of the expanded tool at path in commit of repo; raises LookupError."""
        clone = self.clone(repo)
        if clone is None:
            raise LookupError(f"no clone of {repo} (pass --repo {repo}=PATH, or clone it into {self.clones_dir})")
        if self._git(clone, "cat-file", "-e", f"{commit}^{{commit}}").returncode:
            raise LookupError(f"commit {commit} not in the clone at {clone}")
        if self._git(clone, "cat-file", "-e", f"{commit}:{path}").returncode:
            raise LookupError(f"{path} absent at {commit}")
        dirs = {os.path.dirname(path) or "."}
        for _ in range(4):  # add the directories of macro files the tool imports from outside its own
            base = self._extract(clone, commit, dirs)
            try:
                tool = os.path.join(base, path)
                return expand(tool), tool
            except FileNotFoundError as e:
                missing = os.path.relpath(os.path.realpath(str(e.filename or "")), os.path.realpath(base))
                if not e.filename or missing.startswith(".."):
                    raise
                dirs.add(os.path.dirname(missing) or ".")
        raise LookupError(f"{path} at {commit} did not expand")


def _check_applied(where, r, model=True):
    """The problem with a content the file was authored against, or None: the state Galaxy's engine gives (evaluate_file),
    worded by the unit rule its ops break where they apply but break one (mismatch_message); with model (the file
    doesn't say param_model: unknown), a parameter model that can't be built for the unpatched tool."""
    rule = mismatch_message(r.get("mismatch"))
    if rule is not None:
        return f"{where}: {rule}"
    if r["state"] != G.engine.APPLIED:
        return f"{where}: {r['state']}, expected applied"
    if r["touches_requirements"]:
        return f"{where}: an op reaches into requirements"
    if model and r.get("param_model", "same") != "same":
        return f"{where}: parameter model {r['param_model']} after patching"
    return None


def deep_lint(data, contents, record=None):
    """Evaluate a file on each content in provenance.authored_against (applied, idempotent, stable selectors, the same
    parameter model; for that kind's unit when the entry has a kind) and at each upstream entry's merge (its
    merge_state, default already_applied; for the entry's kind's unit in a mixed file). A file's checks are evaluated
    on the security contents (checks_authored_problems) and at the security upstream merges (checks_merge_problems).
    When record is a list, each evaluation is appended to it (see lint --report)."""
    errs = []
    paths = []
    for a in data["provenance"]["authored_against"]:
        kind = a.get("kind")
        where = f"{a['repo']} {a['commit'][:11]} ({a['path']})" + (f" [{kind}]" if kind else "")
        paths.append((a["repo"], a["path"]))
        try:
            root, tool = contents.expand(a["repo"], a["commit"], a["path"])
        except (LookupError, OSError, etree.XMLSyntaxError) as e:
            errs.append(f"{where}: content not found: {e}")
            continue
        r = evaluate_file(data, root, tool, kind=kind)  # (the report has param_model on every applied authored content)
        if record is not None:
            record.append(
                _evaluation("authored_against", contents, a["repo"], a["commit"], a["path"], G.engine.APPLIED, r, kind)
            )
        problem = _check_applied(where, r, model=data.get("param_model") != "unknown")
        if problem:
            errs.append(problem)
        if data.get("checks") and kind in spec.CHECKED_KINDS:
            errs += checks_authored_problems(where, data, root)
    for u in data.get("upstream") or []:
        want = u.get("merge_state", G.engine.ALREADY_APPLIED)
        # a mixed file's entry is judged by its kind's unit (file_unit); another file's by the whole file
        kind = u.get("kind") if data.get("kind") == spec.MIXED else None
        merge_paths = sorted({path for repo, path in paths if repo == u["repo"]})
        if not merge_paths:
            errs.append(f"{u['repo']}#{u['pr']}: no authored_against content in {u['repo']} to find the tool at")
        for path in merge_paths:
            where = f"{u['repo']}#{u['pr']} merge {u['merge_commit'][:11]} ({path})"
            try:
                root, tool = contents.expand(u["repo"], u["merge_commit"], path)
            except (LookupError, OSError, etree.XMLSyntaxError) as e:
                errs.append(f"{where}: content not found: {e}")
                continue
            r = evaluate_file(data, root, tool, with_model=False, kind=kind)
            if record is not None:
                upstream = f"{u['repo']}#{u['pr']}"
                record.append(_evaluation(upstream, contents, u["repo"], u["merge_commit"], path, want, r, kind))
            if r["state"] != want:
                errs.append(f"{where}: {r['state']}, expected {want}")
            if data.get("checks") and u.get("kind") in spec.CHECKED_KINDS:
                errs += checks_merge_problems(where, data, root)
    return errs


def checks_authored_problems(where, data, root):
    """Deep lint of the checks on a content the file was written for (root, expanded): each check fails on it, since
    the hole is there, except a guard (is_guard), which may pass there when guard_proof proves it can fail on the
    patched tool; at least one of the file's checks fails on it. Every check passes on the tool Galaxy loads from it
    with every unit of the file applied and, for a mixed file with compat ops, on the tool with its compat unit left
    out, which a Galaxy below the compat ops' needed_from loads (so a check can't pass only because a compat op ran)."""
    checks = data["checks"]
    authored = check_outcomes(data, root)
    loaded = loaded_root(data, root)
    passing = [i for i, (ok, _) in authored.items() if ok]
    errs = [_check_message(where, data, i, "authored", authored[i][1]) for i in passing if not is_guard(checks[i])]
    if not errs and len(passing) == len(authored):
        errs.append(f"{where}: {NO_FAILING_CHECK}")
    for i in passing:
        why = guard_proof(checks[i], loaded) if is_guard(checks[i]) else None
        if why:
            errs.append(
                f"{where}: check {i} passes on the content the file was written for and can't be proved to fail: {why}"
            )
    patched = check_outcomes(data, loaded)
    errs += [_check_message(where, data, i, "patched", shown) for i, (ok, shown) in patched.items() if not ok]
    if data.get("kind") == spec.MIXED and unit_ops(data, spec.COMPAT):
        for i, (ok, shown) in check_outcomes(data, loaded_root_without_compat(data, root)).items():
            if not ok and patched[i][0]:
                errs.append(_check_message(where, data, i, "without_compat", shown))
    return errs


def checks_merge_problems(where, data, root):
    """Deep lint of the checks at an upstream entry's merge (root, expanded): every check passes on the merged content,
    whatever the entry's merge_state, since upstream's fix must pass them; a check provenance.open_upstream lists fails
    there instead, since the merge leaves its hole open."""
    still_open = open_upstream(data)
    return [
        _check_message(where, data, i, "open" if i in still_open else "merge", shown)
        for i, (ok, shown) in check_outcomes(data, root).items()
        if ok == (i in still_open)
    ]


# The file-level rule on a content the file was written for (checks_authored_problems).
NO_FAILING_CHECK = (
    "no check fails on the content the file was written for: absent checks without a pattern may pass there, so the"
    " file needs a check that finds the hole"
)
# How deep lint words a broken rule, by check type (an absent check without a pattern has its own wording):
# authored (the check passes on a content the file was written for), patched and without_compat (it fails on the patched
# tool, with or without the compat ops), merge (it fails at an upstream merge) and open (a check provenance.open_upstream
# lists passes at an upstream merge).
_ABSENT_PATH = "absent without pattern"
_CHECK_MESSAGES = {
    spec.ABSENT: {
        "authored": "doesn't match the content the file was written for",
        "patched": "matches the patched tool",
        "without_compat": "matches the patched tool without its compat ops",
        "merge": "matches the merged content",
        "open": "isn't open upstream any more (it doesn't match the merged content): drop it from open_upstream",
    },
    _ABSENT_PATH: {
        "patched": "selects an element in the patched tool",
        "without_compat": "selects an element in the patched tool without its compat ops",
        "merge": "selects an element in the merged content",
        "open": "isn't open upstream any more (it selects no element in the merged content): drop it from open_upstream",
    },
    spec.PRESENT: {
        "authored": "already finds its guard in the content the file was written for",
        "patched": "doesn't find its guard in the patched tool",
        "without_compat": "doesn't find its guard in the patched tool without its compat ops",
        "merge": "doesn't find its guard in the merged content",
        "open": "isn't open upstream any more (it finds its guard in the merged content): drop it from open_upstream",
    },
}


def _check_message(where, data, i, rule, shown):
    """A deep-lint problem with check i, and what it shows: the text an absent check matches, the element an absent
    check without a pattern selects, what a present check finds where it shouldn't, or the element of within under
    which it finds nothing."""
    kind, body = engine.unpack_check(data["checks"][i])
    wording = _ABSENT_PATH if kind == spec.ABSENT and "pattern" not in body else kind
    message = f"{where}: check {i} {_CHECK_MESSAGES[wording][rule]}"
    if not shown or rule == "open":
        return message
    if wording == _ABSENT_PATH:
        return f"{message}: {shown[0]}"
    return f"{message} under {shown[0]}" if kind == spec.PRESENT and rule != "authored" else f"{message}: {shown[0]!r}"


def _evaluation(role, contents, repo, commit, path, expected, r, kind=None):
    """One deep-lint evaluation as lint --report records it: which content, the state expected and found there (the
    state of the unit file_unit judges), why a mismatch is one (mismatch_entry), and on applied content the parameter
    model (on a content the file was authored against) and whether an op reaches into requirements."""
    out = {
        "role": role,
        "repo": repo,
        "commit": contents.resolve(repo, commit),
        "path": path,
        "expected": expected,
        "found": r["state"],
    }
    if kind is not None:
        out["kind"] = kind
    if "mismatch" in r:
        out["mismatch"] = r["mismatch"]
    if r["state"] == G.engine.APPLIED:
        out.update({k: r[k] for k in ("param_model", "touches_requirements") if k in r})
    return out


# ---- commands ---------------------------------------------------------------------------------


def lint_collection(collection_root, contents=None, report=None):
    """(number of files, {path: problems}). With contents, deep lint runs on each file that passes static lint; when
    report is a dict, it gets each file's deep-lint evaluations and problems."""
    problems = {}
    n = 0
    for p in iter_patch_files(collection_root):
        n += 1
        rel = os.path.relpath(p, collection_root)
        try:
            info = key_info(p, collection_root)
            with open(p, encoding="utf-8") as f:
                text = f.read()
            data = yaml.safe_load(text)
            errs = lint_key(info) + lint_patch(data) + lint_comments(text)
            errs += patch_yaml.layout_problems(text)
            if contents is not None and not errs:
                record = [] if report is not None else None
                try:
                    errs = deep_lint(data, contents, record)
                finally:
                    contents.release()
                if report is not None:
                    report[rel] = {"evaluations": record}
        except Exception as e:  # noqa: BLE001
            errs = [f"{type(e).__name__}: {e}"]
        if errs:
            problems[rel] = errs
        if report is not None:
            report.setdefault(rel, {})["problems"] = errs
    for d, _, files in os.walk(os.path.join(collection_root, "patches")):
        for f in files:
            if not f.endswith(".yml"):
                problems[os.path.relpath(os.path.join(d, f), collection_root)] = [
                    "only .yml files belong under patches/"
                ]
    cerrs = collection_problems(collection_root)
    if cerrs:
        problems["collection.yml"] = cerrs
    return n, problems


def collection_problems(collection_root):
    """Lint of collection.yml: its keys, format_version 1, a CalVer version, and a digest that is Galaxy's
    (collection_digest). A collection.yml whose format_version isn't 1 is reported once, as that (Galaxy can't read it
    either); one Galaxy can't read for another reason is reported with Galaxy's error, as no digest can be computed."""
    with open(os.path.join(collection_root, "collection.yml")) as f:
        c = yaml.safe_load(f)
    cerrs = []
    if not isinstance(c, dict) or set(c) != spec.COLLECTION_KEYS:
        cerrs.append(f"keys must be {sorted(spec.COLLECTION_KEYS)}")
    if not isinstance(c, dict) or c.get("format_version") != spec.FORMAT_VERSION:
        return [*cerrs, f"format_version must be {spec.FORMAT_VERSION}"]
    if not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", str(c.get("version"))):
        cerrs.append("version must be a CalVer date YYYY.MM.DD (quoted)")
    try:
        if c.get("digest") != collection_digest(collection_root):
            cerrs.append("digest is stale (run make digest)")
    except G.CollectionError as e:
        cerrs.append(f"Galaxy can't read the collection, so lint can't compute its digest: {e}")
    return cerrs


def _repos(pairs):
    out = {}
    for pair in pairs:
        name, sep, path = pair.partition("=")
        if not sep or not re.fullmatch(spec.REPO_NAME, name):
            raise SystemExit(f"--repo takes OWNER/NAME=PATH, not {pair!r}")
        out[name] = os.path.abspath(os.path.expanduser(path))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="checker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("lint", help="lint every file in the collection")
    lp.add_argument("collection", nargs="?", default=ROOT)
    lp.add_argument("--deep", action="store_true", help="also evaluate each file on the contents it names")
    lp.add_argument("--repo", action="append", default=[], metavar="OWNER/NAME=PATH", help="a content clone")
    lp.add_argument(
        "--clones",
        default=os.environ.get("TOOL_PATCHES_CLONES") or os.path.join(ROOT, ".clones"),
        help="directory of content clones named by repository (default $TOOL_PATCHES_CLONES or .clones/)",
    )
    lp.add_argument(
        "--report",
        metavar="PATH",
        help="with --deep, write each file's evaluations (content, expected and found state, checks) and problems as JSON",
    )
    for name, helptext in (("check", "evaluate a patch file against a tool XML"), ("apply", "write the patched XML")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("patch")
        p.add_argument("tool")
        p.add_argument(
            "--galaxy-series", help='running Galaxy series "YY.N"; ops needed from a later series are skipped'
        )
        if name == "apply":
            p.add_argument("-o", "--output", required=True)
    sub.add_parser("digest", help="print the digest collection.yml should carry")
    args = ap.parse_args(argv)
    if args.cmd == "digest":
        print(collection_digest(ROOT))
        return 0
    if args.cmd == "lint":
        if args.report and not args.deep:
            raise SystemExit("--report needs --deep")
        contents = Contents(_repos(args.repo), args.clones) if args.deep else None
        report = {} if args.report else None
        try:
            n, problems = lint_collection(args.collection, contents, report)
        finally:
            if contents is not None:
                contents.tmp.cleanup()
        if report is not None:
            with open(args.report, "w", encoding="utf-8") as f:
                json.dump({"files": report}, f, indent=1, sort_keys=True)
                f.write("\n")
        for p, errs in problems.items():
            for e in errs:
                print(f"{p}: {e}")
        print(f"{n} files, {len(problems)} with problems")
        return 1 if problems else 0
    with open(args.patch, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    errs = lint_patch(data)
    if errs:
        print("lint:", errs, file=sys.stderr)
        return 2
    try:
        root = expand(args.tool)
    except FileNotFoundError as e:
        print(
            f"expand: {args.tool} needs {e.filename or e}, which is missing (or links to a missing file): add the "
            "directory that holds it (for example a shared macros/ directory) next to the tool, as in the repository",
            file=sys.stderr,
        )
        return 4
    res = evaluate_file(data, root, args.tool, args.galaxy_series)
    patched = res.pop("_patched", None)
    out = check_report(res, hashlib.sha256(etree.tostring(root, method="c14n")).hexdigest())
    print(json.dumps(out, indent=1))
    if args.cmd == "apply" and patched is not None:
        with open(args.output, "wb") as f:
            f.write(etree.tostring(patched, xml_declaration=True, encoding="utf-8"))
    return exit_code(args.cmd, out, patched)


def check_report(res, sha256):
    """check's JSON from evaluate_file's result: state and mismatch, the whole file's (file_unit); each unit's state,
    the ops it evaluated (file indexes) and its mismatch (kinds); whether an op reaches into requirements; the parameter
    model once a unit applied; and the tool's expanded_sha256."""
    out = {k: res[k] for k in ("state", "mismatch", "kinds", "touches_requirements", "param_model") if k in res}
    out["expanded_sha256"] = sha256
    return out


def exit_code(cmd, out, patched):
    """check's and apply's exit status (docs/format.md#check-and-apply), from check_report's out: 0 when the file is
    applied, already_applied or skipped (apply: when it applied, and the patched tool was written); 3 when it is a
    mismatch because applied ops break one of Galaxy's unit rules (not idempotent, a selector matching another number
    of elements, an earlier unit undone, a changed parameter model); else 1 (apply: also when nothing applied)."""
    state, mismatch = out["state"], out.get("mismatch") or {}
    if mismatch.get("reason") in UNIT_RULES:
        print(f"the ops apply but break a unit rule: {mismatch_message(mismatch)}", file=sys.stderr)
        return 3
    if cmd == "apply" and patched is None:
        print(f"not applied: {state}", file=sys.stderr)
        return 1
    ok = (G.engine.APPLIED,) if cmd == "apply" else (G.engine.APPLIED, G.engine.ALREADY_APPLIED, G.engine.SKIPPED)
    return 0 if state in ok else 1


if __name__ == "__main__":
    sys.exit(main())
