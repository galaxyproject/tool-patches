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


def mismatch_entry(mismatch, evaluated, units):
    """A mismatch (Galaxy's UnitMismatch, or None) of the unit evaluated (a UnitEvaluation of units, the evaluation's
    units) as lint --report, check and deep lint keep it (JSON): {"reason"}, with "op", the op it is about as an index
    into the file's ops, when it is about one op, and for selector_count_changed "matched_before" and "matched_after",
    the elements the op's selector matched before and after the unit applied. For undoes_earlier_unit, "op" is the op of
    this unit that undid the earlier one (Galaxy's op_index), "unit" this unit's kind, "earlier_unit" the kind of the
    unit it undoes and "earlier_op" that unit's op it no longer leaves in place (a file index). None without a
    mismatch."""
    if mismatch is None:
        return None
    out = {"reason": str(mismatch.reason)}
    # None for a reason about no one op. For undoes_earlier_unit, never None through evaluate_patch_file, evaluate_ops
    # or a database load (UnitMismatch.op_index's docstring); the field is Optional, so an undo without it is kept,
    # worded without the later op (mismatch_message)
    if mismatch.op_index is not None:
        out["op"] = evaluated.ops[mismatch.op_index]
    if mismatch.reason == G.MismatchReason.UNDOES_EARLIER_UNIT:
        earlier = next(u for u in units if u.kind == mismatch.earlier_unit)
        out.update(
            unit=str(evaluated.kind),
            earlier_unit=str(mismatch.earlier_unit),
            earlier_op=earlier.ops[mismatch.earlier_op_index],
        )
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
    Galaxy's default site policy, which demotes no unit (it takes every reproducibility level and dependency changes).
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
            mismatches = tuple(mismatch_entry(m, evaluated, evaluation.units) for m in result.mismatches)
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
    its path and start tag too (engine.show_hit, from Galaxy's UnmatchedElement)."""
    evaluation = G.evaluate_check(root, G.model.PatchCheck.model_validate(check))
    if evaluation.unmatched_within:
        return False, [engine.show_hit(site) for site in evaluation.unmatched_within]
    shown = [hit.match if hit.match is not None else engine.show_hit(hit) for hit in evaluation.hits]
    return evaluation.passed, shown


def check_outcomes(data, root):
    """{index: (passes, what to show)} of each of the file's checks on root (check_outcome). Deep lint runs only on a
    file static lint passes, so each is a check Galaxy runs: none Galaxy can't read (UNREADABLE_CHECK)."""
    return {i: check_outcome(root, check) for i, check in enumerate(data.get("checks") or [])}


def check_body(check):
    """(check type, body) of one entry of a file's checks, which Galaxy's validation took."""
    ((kind, body),) = check.items()
    return kind, body


def is_guard(check):
    """Whether check is an absent check without a pattern. Deep lint lets such a check pass on a content the file was
    written for, where every other check must fail: it can guard a guard the fix relies on (an element the ops add,
    such as a sanitizer, that a variant could switch off with an attribute). It must then be proved able to fail
    (guard_proof)."""
    kind, body = check_body(check)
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
    path = check_body(check)[1]["path"]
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
    op reaches into dependencies; and, with with_model where the unit applied, how it changes the parameter model, same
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
    res["touches_dependencies"] = any(engine.touches_dependencies(tree, body) for body in unit.bodies)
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
        # (Galaxy always names the later op: UnitMismatch.op_index's docstring; a mismatch without it is worded without it)
        later = f"op {m['op']} ({m['unit']})" if "op" in m else f"a later {m['unit']} op"
        undone = f"{later} undoes op {m['earlier_op']} ({m['earlier_unit']})"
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


# This collection's rule for remove_element ops on a content the file was written for (removal_problems)
REMOVAL_PATH = "the path must select exactly the occurrences of old on the content the file was written for"


def removal_problems(data, root, kind=None):
    """Deep lint's rule for a file's remove_element ops on a content the file was written for (root, expanded), this
    collection's on top of Galaxy's unit rules: there, each op's path selects exactly occurrences elements, each equal to
    old. Galaxy reads a removal whose path selects nothing as already applied, a misspelt path included, and refuses a
    path that also selects a sibling only once the op applied (not idempotent); this rule names both, and an edited copy
    of old in its place, at the op's path.

    The ops are read as Galaxy reads them: unit by unit (evaluate_ops; with kind, an authored content's kind, that
    kind's unit only, as file_unit judges it), each unit's ops classified in turn on the tree the unit is evaluated on,
    the ones that classify as pre applied (classify_and_apply). An op whose path selects exactly occurrences elements
    classifies as pre only when each of them equals old (Galaxy's canonical comparison). Each problem is a line
    "<location>: <message>", at Galaxy's location for the op's path; none when Galaxy's model refuses an op (static lint
    reports that)."""
    ops = data.get("ops") if isinstance(data, dict) else None
    if not isinstance(ops, list) or not any(isinstance(op, dict) and "remove_element" in op for op in ops):
        return []
    try:
        patch_ops = [G.model.PatchOp.model_validate(op) for op in ops]
        evaluation = G.evaluate_ops(
            patch_ops, etree.ElementTree(root), kind=data.get("kind"), needed_from=data.get("needed_from")
        )
    except ValueError:  # (pydantic's ValidationError is a ValueError)
        return []
    out = []
    for unit in evaluation.units:
        if kind is not None and unit.kind != kind:
            continue
        bodies = [patch_ops[i].body for i in unit.ops]
        for i, body, op in zip(unit.ops, bodies, G.classify_and_apply(unit.input_tree, bodies).ops):
            if body.op_type != "remove_element":
                continue
            if not op.matched:
                why = "it selects nothing (Galaxy reads that as already applied)"
            elif len(op.matched) != body.occurrences:
                why = f"occurrences is {body.occurrences} but it selects {len(op.matched)}"
            elif not op.applied:
                why = "an element it selects differs from old"
            else:
                continue
            out.append(f"ops[{i}].remove_element.path: {REMOVAL_PATH}: {why}")
    return out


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


# ---- static lint: Galaxy's validation, then this collection's own rules -------------------------
# Galaxy is the source of truth for the patch format: lint reports Galaxy's verdict on each file with Galaxy's messages
# (format_problems), then the rules that are this collection's own (policy_problems; docs/format.md#lint lists them).


# A check Galaxy sets aside, unrun, in a file it reads (PatchValidation.unreadable_checks: an unknown check type, or a key
# its type doesn't have), by Galaxy's label for it: its reason, else "check <n>" (numbered from 1). A misspelt type or
# key reads as one too, and nothing but lint stops it, so lint refuses it.
UNREADABLE_CHECK = (
    "Galaxy can't read the check \"{}\" and won't run it (an unknown check type or key: misspelt, or from a"
    " later format)"
)


def format_problems(validation):
    """Galaxy's verdict on a patch file (validation: Galaxy's PatchValidation of it) as lint lines, Galaxy's messages
    verbatim: each problem that makes Galaxy refuse the file, as "<location>: <message>" (the message alone for the file
    as a whole: its YAML, or a rule tying its fields together); then, for a file Galaxy reads, each check it can't read,
    so sets aside and doesn't run (UNREADABLE_CHECK, at checks: Galaxy names it by a label, not its index), and each
    field Galaxy ignores (one it doesn't know, or an unknown value it reads as another) or drops (metadata that fails
    validation), as "ignored by Galaxy: <what>", except the fields this collection carries for its own tools
    (spec.CARRIED_FIELDS)."""
    lines = [f"{p.location}: {p.message}" if p.location else p.message for p in validation.problems]
    lines += [f"checks: {UNREADABLE_CHECK.format(label)}" for label in validation.unreadable_checks]
    lines += [
        f"ignored by Galaxy: {item}"
        for item in (*validation.ignored, *validation.dropped)
        if item not in spec.CARRIED_FIELDS
    ]
    return lines


def lint_patch(data, validation=None):
    """lint's problems with one patch file's data: Galaxy's verdict (format_problems of validation, Galaxy's validation
    of the file, by default validate_patch_data of data), then this collection's own rules (policy_problems)."""
    if validation is None:
        validation = G.validate_patch_data(data)
    return format_problems(validation) + policy_problems(data, validation.patch)


def lint_file(raw, override=False):
    """(data, problems) of a patch file's bytes: Galaxy validates them as its collection loads a file
    (validate_patch_bytes: its YAML reading, which refuses a duplicate key, then the model, and the rules that read the
    file's bytes and place; override: the file is a per-changeset override), then lint_patch. data is None when the
    YAML doesn't parse."""
    validation = G.validate_patch_bytes(raw, override=override)
    return validation.data, lint_patch(validation.data, validation)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def blank(value):
    """Whether a text field is white space only (Galaxy's non-empty strings take it; "" is Galaxy's to refuse)."""
    return isinstance(value, str) and value != "" and not value.strip()


def placeholder(value):
    """Whether a text field holds no text: empty, white space only, or the placeholder TODO."""
    return isinstance(value, str) and value.strip() in ("", "TODO")


PLACEHOLDER = "is blank or a placeholder (TODO)"


def _policy_upstream(ups):
    """This collection's rules for upstream entries, on top of Galaxy's (which refuses a null in an entry, drops an entry
    with a wrongly typed value, and ignores an unknown key or merge_state): compat only, a full merge commit, subset
    written only as true, and its notes (dropped, variant) only with subset: true, which needs one of them."""
    errs = []
    for j, u in enumerate(ups if isinstance(ups, list) else []):
        if not isinstance(u, dict):
            continue
        if u.get("kind") not in (None, spec.COMPAT):  # a null is Galaxy's to refuse
            errs.append(f"upstream[{j}]: kind must be compat in this collection")
        commit = u.get("merge_commit")
        if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{7,39}", commit):
            errs.append(f"upstream[{j}]: merge_commit must be the full sha, 40 lowercase hex digits")
        if "subset" in u and u["subset"] is not True:
            errs.append(f"upstream[{j}]: subset is written only as subset: true")
        notes = [k for k in spec.SUBSET_NOTES if k in u]
        errs += [f"upstream[{j}]: {k} is blank" for k in notes if blank(u[k])]
        if u.get("subset") is True and not notes:
            errs.append(
                f"upstream[{j}]: subset: true needs dropped (what the patch leaves out, and why) or variant (how the fix"
                " differs from upstream's), or both"
            )
        if notes and "subset" not in u:
            errs.append(f"upstream[{j}]: {' and '.join(notes)} only go with subset: true")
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
        return ["provenance.open_upstream: open_upstream must be a non-empty list of check indexes"]
    errs = []
    if listed != sorted(set(listed)):
        errs.append("provenance.open_upstream: indexes must be distinct and in ascending order")
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        errs.append("provenance.open_upstream: open_upstream is only for a file with checks")
    else:
        errs += [
            f"provenance.open_upstream: no check {i} (the file has {len(checks)})"
            for i in listed
            if not 0 <= i < len(checks)
        ]
    if not security_upstream(data):
        errs.append(
            "provenance.open_upstream: open_upstream needs an upstream entry without kind or with kind: security (the"
            " merge that leaves the hole open)"
        )
    return errs


def _lint_provenance(prov, data):
    """The provenance mapping (docs/format.md#provenance), the collection's own metadata, which Galaxy reads as a
    mapping of string keys and drops otherwise (format_problems reports that)."""
    if not isinstance(prov, dict):
        return []
    errs = [f"provenance: unknown key {k}" for k in prov if isinstance(k, str) and k not in spec.PROVENANCE_ORDER]
    authored = prov.get("authored_against")
    if not isinstance(authored, list) or not authored:
        return errs + ["provenance.authored_against: authored_against must be a non-empty list"]
    seen = set()
    for j, a in enumerate(authored):
        where = f"provenance.authored_against[{j}]"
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


def unindexed_sanitizer(target):
    """Whether a selector has a step whose tag is sanitizer without [1] as that step's first predicate. Galaxy reads
    only a parameter's first <sanitizer> child (input_elem.find("sanitizer")), so a present check must select that
    one; sanitizer[1][@a='v'] is the first sanitizer, when it has a='v'. Names inside predicates ([sanitizer]) aren't
    steps. For a selector Galaxy's validation accepts."""
    tokens = [t for t in xpath_tokenizer(target) if t != ("", "")]
    depth = 0
    for i, (op, tag) in enumerate(tokens):
        if depth == 0 and tag == "sanitizer" and (i == 0 or tokens[i - 1][0] != "@"):
            if [t for t in tokens[i + 1 : i + 4]] != [("[", ""), ("", "1"), ("]", "")]:
                return True
        depth += {"[": 1, "]": -1}.get(op, 0)
    return False


def _policy_ops(data):
    """This collection's rules for ops, on top of Galaxy's: compat only, add_element's position written out, and no
    op touching dependencies (Galaxy's rule, read on each op its model takes, is changes_dependencies: true, a key this
    collection doesn't take; this line says what to change instead)."""
    errs = []
    ops = data.get("ops")
    for i, op in enumerate(ops if isinstance(ops, list) else []):
        if not isinstance(op, dict):
            continue
        if op.get("kind") not in (None, spec.COMPAT):  # a null is Galaxy's to refuse
            errs.append(f"ops[{i}]: kind must be compat in this collection")
        if isinstance(op.get("add_element"), dict) and "position" not in op["add_element"]:
            errs.append(f"ops[{i}]: add_element's position is written out (first, last, before:<path> or after:<path>)")
        try:
            body = G.model.PatchOp.model_validate(op).body
        except ValueError:
            continue  # Galaxy's lines say why
        if G.op_touches_dependencies(body):
            errs.append(
                f"ops[{i}]: compat ops can't touch dependencies (requirement or container elements), in a selector or"
                " a fragment (this collection takes no changes_dependencies)"
            )
    return errs


REMOVAL_CHECKS = (
    "checks are required when security ops use remove_element (Galaxy reads a mistyped removal path as already applied)"
)


def _removal_needs_checks(patch):
    """The line for a file without checks whose security ops (the ops Galaxy's model reads as of kind security) use
    remove_element, else []: Galaxy reads a removal whose path selects nothing, a mistyped one included, as already
    applied, so only a check on the tool Galaxy loads catches it. (An empty checks list is Galaxy's to refuse.)"""
    if patch.checks or not any(op.body.op_type == "remove_element" for op in patch.ops_of_kind(spec.SECURITY)):
        return []
    return [f"checks: {REMOVAL_CHECKS}"]


def _policy_checks(data, patch):
    """This collection's rules for checks, on top of Galaxy's (read on Galaxy's model, so for a file Galaxy reads):
    checks with a security removal, a content to evaluate them on, a present check reading the first sanitizer, and a
    reason that says something."""
    if patch is None:
        return []
    if not patch.checks:
        return _removal_needs_checks(patch)
    errs = []
    if isinstance(data.get("provenance"), dict) and not checked_contents(data):
        errs.append(
            "checks: checks need an authored_against content without kind or with kind: security to be evaluated on"
        )
    for i, check in enumerate(patch.checks):
        if check.present is not None:
            errs += [
                f"checks[{i}]: a param's first <sanitizer> is the only one Galaxy reads: write sanitizer[1] (first predicate)"
                f" in {field}"
                for field, value in (("within", check.present.within), ("path", check.present.path))
                if value and unindexed_sanitizer(value)
            ]
        if placeholder(check.body.reason):
            errs.append(f"checks[{i}]: reason {PLACEHOLDER}; say what the check guards against")
    return errs


# ---- reproducibility_reason below the proposed level ---------------------------------------
# Galaxy's rule "reproducibility below the proposed level needs reproducibility_reason", which Galaxy enforced when it
# loaded a file (PatchFile._check_ops_fields in lib/galaxy/tool_util/patches/model.py) until its lenient loading on
# galaxyproject/galaxy#25233 (af8296f0c45) dropped it. Lint carries it now, ported as Galaxy wrote it: propose_level,
# _op_tags and selector_tag from model.py and xmlutil.py, on Galaxy's model of the file (its ops, op bodies and
# policy_ops), fragment parser and dependency rule (galaxy_patches.xmlutil). The proposal never is identical, so every
# compat file here needs a reason.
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


def _galaxy_op_tags(body):
    tags = {_galaxy_selector_tag(body.selector)} | {str(G.xmlutil.parse_fragment(f).tag) for f in body.fragments}
    return {t for t in tags if t is not None} - _GALAXY_STRUCTURAL_TAGS


def galaxy_propose_level(ops):
    """Galaxy's proposal for ops (Galaxy's PatchOp models): the lowest level their targets allow; never identical."""
    unusual = False
    for op in ops:
        tags = _galaxy_op_tags(op.body)
        if G.op_touches_dependencies(op.body):
            return "ordinary_inputs"
        if "validator" in tags and tags <= _GALAXY_VALIDATOR_TAGS:
            continue
        if tags & _GALAXY_UNUSUAL_TAGS:
            unusual = True
        else:
            return "ordinary_inputs"
    return "unusual_inputs" if unusual else "rejects_inputs"


def reason_below_proposal(data, patch=None):
    """The error for a file whose level is below Galaxy's proposal without a reproducibility_reason, else None.

    patch: Galaxy's model of data (by default validated here); a file Galaxy refuses isn't judged. python2to3 files are
    identical by construction, so they are exempt. This collection lints compat files only; the rule is Galaxy's, for
    every kind."""
    if patch is None:
        patch = G.validate_patch_data(data).patch
    if patch is None or not patch.ops or patch.kind == spec.PYTHON2TO3 or data.get("reproducibility_reason"):
        return None
    proposed = galaxy_propose_level(patch.policy_ops())
    if patch.reproducibility is not None and G.model.level_index(patch.reproducibility) < G.model.level_index(proposed):
        return f"reproducibility_reason: reproducibility below the proposed {proposed!r} needs reproducibility_reason"
    return None


def policy_problems(data, patch):
    """This collection's own rules for a patch file (docs/format.md#lint), on top of Galaxy's format: what it takes
    (compat files, its keys, a file-level needed_from, galaxy_change, provenance), how it writes them (full commit shas,
    add_element's position, no placeholder text) and its authoring rules (a reason below Galaxy's proposed level, the
    first sanitizer, checks with a security removal, provenance and open_upstream). patch is Galaxy's model of data, None when Galaxy refuses the file:
    the rules that read the ops and checks run on it."""
    if not isinstance(data, dict):
        return []
    galaxy_fields = set(G.PatchFile.model_fields)
    errs = [
        f"{k}: {k} isn't used in this collection" for k in data if k in galaxy_fields and k not in spec.TOP_LEVEL_ORDER
    ]
    errs += [f"{k}: {k} is required" for k in spec.REQUIRED_KEYS if k not in data]
    if data.get("kind") not in (None, *spec.COLLECTION_KINDS):  # a missing or null kind is Galaxy's to refuse
        errs.append(f"kind: kind must be one of {spec.COLLECTION_KINDS} in this collection")
    errs += _policy_upstream(data.get("upstream"))
    if isinstance(data.get("reproducibility_doc"), str) and data["reproducibility_doc"].strip() == "TODO":
        errs.append(f"reproducibility_doc: reproducibility_doc {PLACEHOLDER}")
    if placeholder(data.get("reproducibility_reason")):
        errs.append(f"reproducibility_reason: reproducibility_reason {PLACEHOLDER}")
    below = reason_below_proposal(data, patch) if patch is not None else None
    if below:
        errs.append(below)
    if "param_model" in data and data["param_model"] != "unknown":
        errs.append("param_model: param_model may only be 'unknown'")
    errs += _policy_ops(data)
    errs += _policy_checks(data, patch)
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
    if r["touches_dependencies"]:
        return f"{where}: an op reaches into dependencies"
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
    prov = data.get("provenance")
    authored = prov.get("authored_against") if isinstance(prov, dict) else None
    for a in authored if isinstance(authored, list) else []:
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
        errs += [f"{where}: {p}" for p in removal_problems(data, root, kind)]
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
    kind, body = check_body(data["checks"][i])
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
    model (on a content the file was authored against) and whether an op reaches into dependencies."""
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
        out.update({k: r[k] for k in ("param_model", "touches_dependencies") if k in r})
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
            with open(p, "rb") as f:
                raw = f.read()
            text = raw.decode("utf-8")
            data, errs = lint_file(raw, override=info.override)
            errs = lint_key(info) + errs + lint_comments(text)
            if data is not None:  # (a file whose YAML doesn't parse has no layout to read)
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


def is_format_version(value):
    """Whether value is the format_version Galaxy reads, the integer itself: not true or 1.0, which equal it in Python
    (Galaxy reads values with their YAML type)."""
    return type(value) is int and value == spec.FORMAT_VERSION


def collection_problems(collection_root):
    """Lint of collection.yml: its keys, format_version 1, a CalVer version, and a digest that is Galaxy's
    (collection_digest). A collection.yml whose format_version isn't 1 is reported once, as that (Galaxy can't read it
    either); one Galaxy can't read for another reason is reported with Galaxy's error, as no digest can be computed."""
    with open(os.path.join(collection_root, "collection.yml")) as f:
        c = yaml.safe_load(f)
    cerrs = []
    if not isinstance(c, dict) or set(c) != spec.COLLECTION_KEYS:
        cerrs.append(f"keys must be {sorted(spec.COLLECTION_KEYS)}")
    if not isinstance(c, dict) or not is_format_version(c.get("format_version")):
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


def print_lines(path, problem):
    """A problem as lint prints it: <path>: <problem>, each further line of a multi-line one (Galaxy's YAML errors) on a
    line of its own as <path>:   <line>, so every printed line names the file."""
    first, *rest = problem.splitlines() or [""]
    return "\n".join([f"{path}: {first}", *(f"{path}:   {line}" for line in rest)])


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
                print(print_lines(p, e))
        print(f"{n} files, {len(problems)} with problems")
        return 1 if problems else 0
    with open(args.patch, "rb") as f:
        data, errs = lint_file(f.read(), override=os.path.basename(args.patch).startswith("@"))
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
    the ops it evaluated (file indexes) and its mismatch (kinds); whether an op reaches into dependencies; the parameter
    model once a unit applied; and the tool's expanded_sha256."""
    out = {k: res[k] for k in ("state", "mismatch", "kinds", "touches_dependencies", "param_model") if k in res}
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
