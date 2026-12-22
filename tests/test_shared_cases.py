"""Cases both patch collections' tooling must read the same way: this file is byte-identical in the public and the
private collection. Each repository's checker has its own copy of the helpers these pin (mismatch_entry,
mismatch_message, combined_param_model, why_not_a_key, removal_problems); a change to one copy fails here until both
read alike.

Each case is a mixed file on a small tool, evaluated with checker.evaluate_file as a content without kind: the whole
file's state, mismatch (as the report and check write it), deep lint's message for it, param_model, and each unit's
state, ops, mismatch and mismatches. Then why_not_a_key's words for Galaxy's reasons a path isn't a key, and the lines
lint reports for Galaxy's verdict on a file's bytes (checker.format_problems of validate_patch_bytes: Galaxy's problems
at their locations, and what it ignores or drops but param_model, which both collections carry), and the lines of the
rules both collections add to Galaxy's format, which they word alike (POLICY_CASES), and that none of those rules adds a
line beside Galaxy's for a null (NULL_CASES), and the rule that security ops using remove_element need checks, read on
Galaxy's model of the file (REMOVAL_CHECKS_CASES). Then the checks Galaxy can't read, which it sets aside and doesn't
run, and lint refuses (UNREADABLE_CHECK_CASES), beside the malformed checks that stay Galaxy's errors. Last, deep lint's
rule for remove_element ops (removal_problems) on a content a file was written for, beside Galaxy's reading of the unit
judged there, its mismatch detail included (REMOVAL_CASES).
"""

import copy
import inspect
import os
import sys
import unittest
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import checker  # noqa: E402  (first: the private checker sets up Galaxy's lib before anything imports Galaxy)
import galaxy_patches  # noqa: E402

TOOL = """<tool id="v" name="v" version="1.0">
    <command>echo '$x' > out.txt</command>
    <inputs><param name="x" type="text"/></inputs>
    <outputs><data name="out" format="txt" from_work_dir="out.txt"/></outputs>
</tool>"""
PARAM = '<param name="x" type="text"/>'
GUARDED = '<param name="x" type="text"><validator type="regex">[a-z]+</validator></param>'
OUTPUT = '<data name="out" format="txt" from_work_dir="out.txt"/>'


def text(old, new):
    return {"replace_text": {"path": "command", "old": old, "new": new, "occurrences": 1}}


def element(new, old=PARAM, path="inputs/param"):
    return {"replace_element": {"path": path, "old": old, "new": new, "occurrences": 1}}


def security(op):
    return {"kind": "security", **op}


def compat(op):
    return {"kind": "compat", "needed_from": "26.1", **op}


def mixed(*ops):
    """A mixed file Galaxy's model takes, with these ops."""
    return {
        "format_version": 1,
        "kind": "mixed",
        "galaxy_change": [{"repo": "galaxyproject/galaxy", "pr": 1}],
        "upstream": [],
        "reproducibility": "rejects_inputs",
        "reproducibility_doc": "d",
        "reproducibility_reason": "r",
        "ops": list(ops),
        "provenance": {"authored_against": [{"repo": "example/tools", "commit": "a" * 40, "path": "t.xml"}]},
    }


REWRITE = text("echo", "printf --")
UNDO = {"reason": "undoes_earlier_unit", "unit": "compat", "earlier_unit": "security", "earlier_op": 0}

# (name, file, {state, mismatch, message, param_model, kinds: {kind: {state, ops, mismatch, mismatches}}})
CASES = (
    (
        "a compat op undoes the security op after an innocuous one",
        mixed(security(REWRITE), compat(text("> out.txt", ">out.txt")), compat(text("printf --", "echo"))),
        {
            "state": "mismatch",
            "mismatch": {**UNDO, "op": 2},
            "message": "op 2 (compat) undoes op 0 (security): op 0 doesn't read as applied after patching",
            "param_model": "same",
            "kinds": {
                "security": {"state": "applied", "ops": [0], "mismatch": None, "mismatches": []},
                "compat": {
                    "state": "mismatch",
                    "ops": [1, 2],
                    "mismatch": {**UNDO, "op": 2},
                    "mismatches": [{**UNDO, "op": 2}],
                },
            },
        },
    ),
    (
        # op 1 breaks the security op, op 2 restores it, op 3 breaks it for good: op 3 is the undoing op Galaxy finds
        # (op 1 is also not idempotent, as op 2 brings back what it replaced)
        "a break, a repair and a break again",
        mixed(
            security(REWRITE),
            compat(text("printf --", "ZZ")),
            compat(text("'$x'", "'$x'; printf --")),
            compat(text("> out.txt", "> out.txt; echo")),
        ),
        {
            "state": "mismatch",
            "mismatch": {"reason": "not_idempotent", "op": 1},
            "message": "apply is not idempotent: op 1 doesn't read as applied after patching",
            "param_model": "same",
            "kinds": {
                "security": {"state": "applied", "ops": [0], "mismatch": None, "mismatches": []},
                "compat": {
                    "state": "mismatch",
                    "ops": [1, 2, 3],
                    "mismatch": {"reason": "not_idempotent", "op": 1},
                    "mismatches": [{"reason": "not_idempotent", "op": 1}, {**UNDO, "op": 3}],
                },
            },
        },
    ),
    (
        # the security op still reads as applied: what its selector matches may change
        "a compat op adds an element the security op's selector also matches",
        mixed(
            security(element(OUTPUT.replace("/>", ' label="out"/>'), old=OUTPUT, path="outputs/data")),
            compat({"add_element": {"parent": "outputs", "new": '<data name="o" format="txt"/>', "occurrences": 1}}),
        ),
        {
            "state": "applied",
            "mismatch": None,
            "message": None,
            "param_model": "same",
            "kinds": {
                "security": {"state": "applied", "ops": [0], "mismatch": None, "mismatches": []},
                "compat": {"state": "applied", "ops": [1], "mismatch": None, "mismatches": []},
            },
        },
    ),
    (
        # the security unit applies; the compat unit changes the parameter model, so the file doesn't keep it
        "a later unit changes the parameter model",
        mixed(security(REWRITE), compat(element('<param name="x" type="integer"/>'))),
        {
            "state": "mismatch",
            "mismatch": {"reason": "parameter_model_changed"},
            "message": "parameter model changed after patching",
            "param_model": "changed",
            "kinds": {
                "security": {"state": "applied", "ops": [0], "mismatch": None, "mismatches": []},
                "compat": {
                    "state": "mismatch",
                    "ops": [1],
                    "mismatch": {"reason": "parameter_model_changed"},
                    "mismatches": [{"reason": "parameter_model_changed"}],
                },
            },
        },
    ),
    (
        "help and label reworded",
        mixed(
            security(element(GUARDED.replace('type="text">', 'type="text" label="x" help="letters only">'))),
            compat(text("> out.txt", ">out.txt")),
        ),
        {
            "state": "applied",
            "mismatch": None,
            "message": None,
            "param_model": "same",
            "kinds": {
                "security": {"state": "applied", "ops": [0], "mismatch": None, "mismatches": []},
                "compat": {"state": "applied", "ops": [1], "mismatch": None, "mismatches": []},
            },
        },
    ),
)

# A tool with two validators on its param, for the removal cases: the regex one is what the compat ops remove
REMOVAL_TOOL = TOOL.replace(
    PARAM,
    '<param name="x" type="text"><validator type="regex" message="letters">[a-z]+</validator>'
    '<validator type="length" max="9"/></param>',
)
REGEX = '<validator type="regex" message="letters">[a-z]+</validator>'


def removal(path, old=REGEX):
    """A mixed file: the security op REWRITE, then a compat op (op 1) removing old at path."""
    return mixed(security(REWRITE), compat({"remove_element": {"path": path, "old": old, "occurrences": 1}}))


_REMOVAL_LINE = "ops[1].remove_element.path: " + checker.REMOVAL_PATH + ": {}"
_NOTHING = "it selects nothing (Galaxy reads that as already applied)"
_EXACT = "inputs/param/validator[@type='regex']"
_MISSPELT = "inputs/param/valdator[@type='regex']"
# Galaxy's detail for a removal that isn't idempotent: its op numbered in the unit (the compat unit's op 0 is the file's
# op 1), with what its path still selects once applied
_STILL_SELECTS_ONE = "op 0 is not idempotent: its path still selects 1 element(s) once applied"

# (name, file, the content's kind, Galaxy's reading of the unit judged (state, mismatch reason, mismatch detail), the
# lines of deep lint's rule for remove_element ops, checker.removal_problems): each file evaluated on REMOVAL_TOOL as a
# content it was written for, with that kind
REMOVAL_CASES: tuple = (
    ("a path that selects only old", removal(_EXACT), "compat", ("applied", None, None), []),
    (
        "a misspelt path",
        removal(_MISSPELT),
        "compat",
        ("already_applied", None, None),
        [_REMOVAL_LINE.format(_NOTHING)],
    ),
    (
        "a broad path that also selects a sibling",
        removal("inputs/param/validator"),
        "compat",
        ("mismatch", "not_idempotent", _STILL_SELECTS_ONE),
        [_REMOVAL_LINE.format("occurrences is 1 but it selects 2")],
    ),
    # validator[1] selects exactly old on the content, so the rule has nothing to say; once old is gone it selects the
    # validator that followed, and Galaxy refuses the unit (deep lint reports that mismatch)
    (
        "a positional path with another validator following old",
        removal("inputs/param/validator[1]"),
        "compat",
        ("mismatch", "not_idempotent", _STILL_SELECTS_ONE),
        [],
    ),
    (
        "a drifted target: the content's element has an attribute old lacks",
        removal(_EXACT, old='<validator type="regex">[a-z]+</validator>'),
        "compat",
        ("mismatch", "op_does_not_apply", "op 0: neither"),
        [_REMOVAL_LINE.format("an element it selects differs from old")],
    ),
    # Galaxy reads the whole file as applied: the security unit applies, the compat unit reads as already applied
    (
        "a misspelt path, the whole file",
        removal(_MISSPELT),
        None,
        ("applied", None, None),
        [_REMOVAL_LINE.format(_NOTHING)],
    ),
    ("a misspelt path, the security unit", removal(_MISSPELT), "security", ("applied", None, None), []),
)


def galaxy_detail(data, tool, kind):
    """Galaxy's mismatch detail (UnitResult.detail) for the unit a content of kind is judged by: that kind's unit, or
    without kind the first of the file's units that has one; None when there is none."""
    evaluation = galaxy_patches.evaluate_ops(galaxy_patches.PatchFile.model_validate(data).ops, tool.getroottree())
    details = [u.result.detail for u in evaluation.units if u.result is not None and kind in (None, u.kind)]
    return next((d for d in details if d), None)


# (path, why_not_a_key's words for Galaxy's reason); the lost-and-found reason is each collection's own
KEY_CASES = (
    (
        "patches/a/b/t.yml",
        "it isn't patches/<owner>/<repo>/<tool_id>/<version>.yml or patches/_local/<tool_id>/<version>.yml",
    ),
    ("other/a/b/t/1.0.yml", "it isn't under patches/"),
    ("patches/a/.b/t/1.0.yml", "'.b' isn't a key segment (empty, or hidden)"),
    ("patches/_local/CONVERTER_x/1.0.yml", "no keys for Galaxy-bundled tools (converters, __internal__ tools)"),
    ("patches/a/b/t/1.0.exclusions.yml", "an exclusions file, not a patch file"),
    ("patches/a/b/t/1.0.txt", "'1.0.txt' isn't a patch file (only .yml files are)"),
    (
        "patches/_local/t/1.0/@0123456789ab.yml",
        "'1.0' is a directory of overrides of a _local tool: an override, @<changeset>.yml, is for a Tool Shed tool,"
        " named by a changeset of 12 or 40 hex digits",
    ),
    (
        "patches/a/b/t/1.0/x.yml",
        "'x.yml' is in a version's directory of overrides: an override, @<changeset>.yml, is for a Tool Shed tool,"
        " named by a changeset of 12 or 40 hex digits",
    ),
)


_SECURITY = (
    b"format_version: 1\nkind: security\nreproducibility: rejects_inputs\nreproducibility_doc: d\n"
    b"reproducibility_reason: r\n"
)
_OP = b"ops:\n- replace_text: {path: command, old: a, new: b, occurrences: 1}\n"
_SHA = b"0" * 64

# (name, a patch file's bytes, whether it is a per-changeset override, the lines lint reports for Galaxy's verdict)
FORMAT_CASES: tuple = (
    (
        "a duplicate key",
        b"format_version: 1\nkind: compat\nkind: compat\n",
        False,
        ["duplicate key 'kind'\n  in \"<byte string>\", line 3, column 1:\n    kind: compat\n    ^"],
    ),
    ("not a mapping", b"- 1\n", False, ["Input should be a valid dictionary or instance of PatchFile"]),
    (
        "selectors of an op and of checks",
        _SECURITY
        + b"ops:\n- replace_text: {path: 'command[', old: a, new: b, occurrences: 1}\n"
        + b"checks:\n- absent: {path: ., pattern: x, reason: r}\n- present: {within: inputs, path: '', reason: r}\n",
        False,
        [
            "ops[0].replace_text.path: invalid selector 'command['",
            "checks[0].absent.path: a pattern needs a path below the tool root, not '.'",
            "checks[1].present.path: path must be non-empty (an ops selector such as command)",
        ],
    ),
    (
        "rules of element ops",
        b"format_version: 1\nkind: compat\nneeded_from: '26.1'\nreproducibility: identical\nreproducibility_doc: d\n"
        b"ops:\n- replace_element: {path: ./., old: <a/>, new: <a/>, occurrences: 1}\n"
        b"- add_element: {parent: inputs, new: '<tool/>', position: 'after:.', occurrences: 1}\n",
        False,
        [
            "ops[0].replace_element.path: selector './.' targets the tool root",
            "ops[0].replace_element: old and new are equal",
            "ops[1].add_element.new: new may not be a <tool> element",
            "ops[1].add_element.position: position must be first, last, before:<path> or after:<path>, not 'after:.'",
        ],
    ),
    (
        "rules tying the fields together",
        b"format_version: 1\nkind: compat\nreproducibility: rejects_inputs\nreproducibility_doc: ' '\n" + _OP,
        False,
        [
            "ops[0]: op 0: compat ops need needed_from (on the op or the file)",
            "reproducibility_doc: reproducibility_doc is required with ops",
            "reproducibility: compat ops must be reproducibility: identical",
        ],
    ),
    (
        "values of another YAML type",
        b"format_version: 1.0\nkind: security\nadvisory: {fixed_in: '2.0', vulnerable: 1, action: upgrade, code: c,"
        b" reason: r}\n",
        False,
        ["format_version: Input should be 1", "advisory.vulnerable: Input should be True or 'unknown'"],
    ),
    (
        "a null in an optional field",
        _SECURITY
        + b"upstream: ~\nops:\n- replace_text: {path: command, old: a, new: b, occurrences: 1}\n  kind: ~\n"
        + b"checks:\n- present: {path: command, within: ~, pattern: x, reason: r}\n",
        False,
        [
            "upstream: Input is null; leave the key out",
            "ops[0].kind: Input is null; leave the key out",
            "checks[0].present.within: Input is null; leave the key out",
        ],
    ),
    (
        # refused at each entry, all together, never dropped like a wrongly typed entry
        "a null list entry",
        _SECURITY
        + b"upstream:\n- {repo: a/b, pr: 1, merge_commit: abcdef1}\n- ~\ngalaxy_change: [~]\n"
        + _OP
        + b"- ~\nchecks:\n- ~\n- present: {path: command, pattern: x, reason: r}\n",
        False,
        [
            "upstream[1]: Input is null; leave the entry out",
            "galaxy_change[0]: Input is null; leave the entry out",
            "ops[1]: Input is null; leave the entry out",
            "checks[0]: Input is null; leave the entry out",
        ],
    ),
    (
        # refused at the key, in metadata too: the entry isn't dropped as it is for a wrongly typed value
        "a null on a required key",
        _SECURITY + b"upstream:\n- {repo: a/b, pr: 1, merge_commit: ~}\ngalaxy_change:\n- {repo: ~, pr: 1}\n" + _OP,
        False,
        [
            "upstream[0].merge_commit: Input is null; give the key a value",
            "galaxy_change[0].repo: Input is null; give the key a value",
        ],
    ),
    (
        "what Galaxy ignores and drops",
        _SECURITY
        + b"foo: 1\nparam_model: unknown\nupstream:\n- {repo: a/b, pr: 0, merge_commit: abcdef1}\n"
        + b"- {repo: a/b, pr: 1, merge_commit: abcdef1, merge_state: skipped}\n"
        + _OP,
        False,
        [
            "ignored by Galaxy: foo",
            "ignored by Galaxy: upstream[1].merge_state 'skipped' (read as 'mismatch')",
            "ignored by Galaxy: upstream[0] dropped (pr: Input should be greater than 0)",
        ],
    ),
    (
        # Galaxy renamed the key to changes_dependencies; the old one is a key it doesn't know
        "the old changes_requirements key",
        _SECURITY + b"changes_requirements: true\n" + _OP,
        False,
        ["ignored by Galaxy: changes_requirements"],
    ),
    (
        "a script guard that isn't a plain key",
        _SECURITY + b'"script_sha\\x32\\x356": {path: s.py, sha256: "' + _SHA + b'"}\n' + _OP,
        False,
        ["script_sha256: script_sha256 must be written as a plain key"],
    ),
    (
        "expanded_sha256 outside an override",
        b"format_version: 1\nkind: security\nadvisory: {fixed_in: '2.0', vulnerable: true, action: upgrade, code: c,"
        b" reason: r, expanded_sha256: '" + _SHA + b"'}\n",
        False,
        ["advisory.expanded_sha256: expanded_sha256 is only for per-changeset overrides"],
    ),
    (
        "expanded_sha256 in an override",
        b"format_version: 1\nkind: security\nadvisory: {fixed_in: '2.0', vulnerable: true, action: upgrade, code: c,"
        b" reason: r, expanded_sha256: '" + _SHA + b"'}\n",
        True,
        [],
    ),
)


# A compat file both collections take, which each policy case changes in one rule.
_COMPAT_FILE: dict = {
    "format_version": 1,
    "kind": "compat",
    "needed_from": "26.1",
    "galaxy_change": [{"repo": "galaxyproject/galaxy", "pr": 25005}],
    "upstream": [],
    "reproducibility": "identical",
    "reproducibility_doc": "Jobs write the same bytes.",
    "reproducibility_reason": "A copy holds the same bytes as the link.",
    "ops": [{"replace_text": {"path": "command", "old": "ln -s", "new": "cp", "occurrences": 1}}],
    "provenance": {"authored_against": [{"repo": "example/tools", "commit": "a" * 40, "path": "tools/t/t.xml"}]},
}
_COMMAND_OP = {"replace_text": {"path": "command", "old": "ln -s", "new": "cp", "occurrences": 1}}
_ENTRY = {"repo": "example/tools", "pr": 7, "merge_commit": "b" * 40}
_CHECK = {"absent": {"path": "command", "pattern": "(?<!')\\$x", "reason": "x reaches the shell unquoted."}}
_SECURITY_OP = {"replace_text": {"path": "command", "old": "$x", "new": "'$x'", "occurrences": 1}}
_ADD = {"add_element": {"parent": "outputs", "new": "<data name='o' format='txt'/>", "occurrences": 1}}


def _compat(**fields):
    """The compat file with fields set."""
    return {**copy.deepcopy(_COMPAT_FILE), **fields}


def _without(key):
    return {k: v for k, v in copy.deepcopy(_COMPAT_FILE).items() if k != key}


def _security(*checks):
    """A file whose security op carries checks: a security file (the public collection's policy refuses its kind, which
    the cases leave aside)."""
    data = {k: v for k, v in _compat(kind="security", reproducibility="unusual_inputs").items() if k != "needed_from"}
    return {**data, "ops": [copy.deepcopy(_SECURITY_OP)], "checks": list(checks)}


def _mixed_for_compat_only():
    """A mixed file with checks whose only authored content is for its compat unit."""
    authored = dict(_COMPAT_FILE["provenance"]["authored_against"][0], kind="compat")
    return _compat(
        kind="mixed",
        reproducibility="unusual_inputs",
        ops=[{"kind": "security", **_SECURITY_OP}, {"kind": "compat", **_COMMAND_OP}],
        checks=[_CHECK],
        provenance={"authored_against": [authored]},
    )


def _upstream(**extra):
    return [{**_ENTRY, **extra}]


# (name, file, a line lint reports for it): one case per rule both collections add, worded alike
POLICY_CASES: tuple = (
    ("subset only as true", _compat(upstream=_upstream(subset=False)), "upstream[0]: subset is written only as subset: true"),
    ("subset needs a note", _compat(upstream=_upstream(subset=True)), "upstream[0]: subset: true needs dropped (what the patch leaves out, and why) or variant (how the fix differs from upstream's), or both"),
    ("a note only with subset", _compat(upstream=_upstream(dropped="the tests")), "upstream[0]: dropped only go with subset: true"),
    ("a blank note", _compat(upstream=_upstream(subset=True, variant=" ")), "upstream[0]: variant is blank"),
    ("reproducibility_doc TODO", _compat(reproducibility_doc="TODO"), "reproducibility_doc: reproducibility_doc is blank or a placeholder (TODO)"),
    ("reproducibility_reason TODO", _compat(reproducibility_reason="TODO"), "reproducibility_reason: reproducibility_reason is blank or a placeholder (TODO)"),
    ("below the proposed level", _without("reproducibility_reason"), "reproducibility_reason: reproducibility below the proposed 'unusual_inputs' needs reproducibility_reason"),
    ("position written out", _compat(ops=[_ADD]), "ops[0]: add_element's position is written out (first, last, before:<path> or after:<path>)"),
    ("param_model only unknown", _compat(param_model="same"), "param_model: param_model may only be 'unknown'"),
    ("the first sanitizer", _security({"present": {"path": "inputs/param/sanitizer", "reason": "No sanitizer."}}), "checks[0]: a param's first <sanitizer> is the only one Galaxy reads: write sanitizer[1] (first predicate) in path"),
    ("a check reason TODO", _security({"absent": dict(_CHECK["absent"], reason="TODO")}), "checks[0]: reason is blank or a placeholder (TODO); say what the check guards against"),
    ("checks need a content", _mixed_for_compat_only(), "checks: checks need an authored_against content without kind or with kind: security to be evaluated on"),
)  # fmt: skip


# (name, file, the lines lint reports for it): a null is Galaxy's to report, with no line of either collection's rules
# beside it (on a required key, as on an optional one)
NULL_CASES: tuple = (
    (
        "a null on a required key of an entry",
        _compat(upstream=_upstream(merge_commit=None), galaxy_change=[{"repo": None, "pr": 25005}]),
        [
            "upstream[0].merge_commit: Input is null; give the key a value",
            "galaxy_change[0].repo: Input is null; give the key a value",
        ],
    ),
    ("a null kind", _compat(kind=None), ["kind: Input is null; give the key a value"]),
    ("a null kind of an entry", _compat(upstream=_upstream(kind=None)), ["upstream[0].kind: Input is null; leave the key out"]),
    ("a null kind of an op", _compat(ops=[{"kind": None, **_COMMAND_OP}]), ["ops[0].kind: Input is null; leave the key out"]),
)  # fmt: skip


_REMOVAL_OP = {"remove_element": {"path": "inputs/param/validator[@type='regex']", "old": REGEX, "occurrences": 1}}
_REMOVAL_NEEDS_CHECKS = (
    "checks: checks are required when security ops use remove_element (Galaxy reads a mistyped removal path as already"
    " applied)"
)


def _security_ops(*ops, **fields):
    """A security file (no checks unless given) with these ops."""
    data = {k: v for k, v in _compat(kind="security", reproducibility="unusual_inputs").items() if k != "needed_from"}
    return {**data, "ops": [copy.deepcopy(op) for op in ops], **fields}


def _mixed_ops(*ops, **fields):
    """A mixed file (no checks unless given) with these (kind, op) ops."""
    data = _compat(kind="mixed", reproducibility="unusual_inputs")
    return {**data, "ops": [{"kind": kind, **copy.deepcopy(op)} for kind, op in ops], **fields}


# (name, file, whether Galaxy reads it, whether lint reports the rule's line): a file whose security ops use
# remove_element carries checks; a compat removal doesn't count, and a file Galaxy refuses gets Galaxy's lines alone
REMOVAL_CHECKS_CASES: tuple = (
    ("a security removal without checks", _security_ops(_SECURITY_OP, _REMOVAL_OP), True, True),
    ("a security removal with checks", _security_ops(_SECURITY_OP, _REMOVAL_OP, checks=[_CHECK]), True, False),
    ("a mixed file's security removal without checks", _mixed_ops(("security", _REMOVAL_OP), ("compat", _COMMAND_OP)), True, True),
    ("a mixed file's compat removal only, without checks", _mixed_ops(("security", _SECURITY_OP), ("compat", _REMOVAL_OP)), True, False),
    ("a security file without a removal or checks", _security_ops(_SECURITY_OP), True, False),
    ("an empty checks list beside a security removal", _security_ops(_REMOVAL_OP, checks=[]), False, False),
    # Galaxy runs no check, so the rule's line stands beside lint's line for the check it can't read
    ("a security removal whose only check Galaxy can't read", _security_ops(_REMOVAL_OP, checks=[{"Absent": _CHECK["absent"]}]), True, True),
)  # fmt: skip


def _unreadable(label):
    """lint's line for a check Galaxy can't read, by Galaxy's label for it."""
    return f"checks: {checker.UNREADABLE_CHECK.format(label)}"


_EXTRA = "Extra inputs are not permitted"
_TYPO = {"Absent": {"path": "command", "pattern": "x", "reason": "A misspelt check type."}}

# (name, the checks of a security file, Galaxy's labels of the checks it can't read (None: Galaxy refuses the file), the
# lines lint reports for Galaxy's verdict): Galaxy sets aside an unknown check type holding a mapping, and an absent or
# present check with a key neither type has, holding a value, beside a valid body; lint refuses each (a misspelt type or
# key reads as one too). An unknown type holding no mapping, a key of the other check type and an unknown key holding
# null stay Galaxy's errors.
UNREADABLE_CHECK_CASES: tuple = (
    ("a misspelt check type", [_TYPO], ["A misspelt check type."], [_unreadable("A misspelt check type.")]),
    ("a misspelt key of an absent check", [{"absent": {"path": "command", "patern": "x", "reason": "A misspelt key."}}], ["A misspelt key."], [_unreadable("A misspelt key.")]),
    ("an unknown key of a present check", [{"present": {"path": "inputs/param", "flavour": "x", "reason": "An unknown key."}}], ["An unknown key."], [_unreadable("An unknown key.")]),
    ("a check Galaxy can't read, without a reason", [_CHECK, {"exists": {"path": "command"}}], ["check 2"], [_unreadable("check 2")]),
    ("an unknown check type holding no mapping", [{"exists": "command"}], None, [f"checks[0].exists: {_EXTRA}"]),
    ("within under absent", [{"absent": dict(_CHECK["absent"], within="inputs")}], None, [f"checks[0].absent.within: {_EXTRA}"]),
    ("an unknown key holding null", [{"absent": dict(_CHECK["absent"], flags=None)}], None, [f"checks[0].absent.flags: {_EXTRA}"]),
    ("one good check and one Galaxy can't read", [_CHECK, _TYPO], ["A misspelt check type."], [_unreadable("A misspelt check type.")]),
)  # fmt: skip


def lint_patch(data):
    """checker.lint_patch on data, with a key where the collection's lint takes one (the private collection's)."""
    if "key" in inspect.signature(checker.lint_patch).parameters:
        return checker.lint_patch(data, {"owner": "iuc", "repo": "r", "tool_id": "t", "version": "1.0"})
    return checker.lint_patch(data)


class SharedCasesTest(unittest.TestCase):
    def test_mixed_files(self):
        for name, data, want in CASES:
            with self.subTest(name):
                r = checker.evaluate_file(data, galaxy_patches.xmlutil.parse_fragment(TOOL))
                got = {
                    "state": r["state"],
                    "mismatch": r.get("mismatch"),
                    "message": checker.mismatch_message(r.get("mismatch")),
                    "param_model": r.get("param_model"),
                    "kinds": {
                        kind: {
                            "state": unit["state"],
                            "ops": list(unit["ops"]),
                            "mismatch": unit.get("mismatch"),
                            "mismatches": list(unit.get("mismatches") or []),
                        }
                        for kind, unit in r["kinds"].items()
                    },
                }
                self.assertEqual(got, want)

    def test_an_undo_mismatch_without_the_later_op(self):
        # Galaxy's evaluate_patch_file and evaluate_ops always name the op that undid the earlier one (op_index's
        # docstring on UnitMismatch); the field is Optional, so a mismatch without it, built here by hand, is kept and
        # worded without it
        G = galaxy_patches
        mismatch_entry = getattr(checker, "mismatch_entry", None) or checker.engine.mismatch_entry
        tree = G.xmlutil.parse_fragment(TOOL).getroottree()
        security = G.UnitEvaluation("security", (0,), G.UnitResult(G.engine.APPLIED), tree)
        for op_index, op, later in ((None, None, "a later compat op"), (1, 2, "op 2 (compat)")):
            with self.subTest(op_index=op_index):
                undo = G.UnitMismatch(
                    G.MismatchReason.UNDOES_EARLIER_UNIT, op_index=op_index, earlier_unit="security", earlier_op_index=0
                )
                compat = G.UnitEvaluation("compat", (1, 2), G.UnitResult(G.engine.MISMATCH, mismatch=undo), tree)
                entry = mismatch_entry(undo, compat, (security, compat))
                self.assertEqual(entry, {**UNDO, **({} if op is None else {"op": op})})
                self.assertEqual(
                    checker.mismatch_message(entry),
                    f"{later} undoes op 0 (security): op 0 doesn't read as applied after patching",
                )

    def test_format_problems(self):
        for name, raw, override, want in FORMAT_CASES:
            with self.subTest(name):
                validation = galaxy_patches.validate_patch_bytes(raw, override=override)
                self.assertEqual(checker.format_problems(validation), want)

    def test_policy_lines(self):
        self.assertEqual(lint_patch(_compat()), [])
        for name, data, want in POLICY_CASES:
            with self.subTest(name):
                self.assertIn(want, lint_patch(data))

    def test_nulls_are_galaxys_lines_alone(self):
        for name, data, want in NULL_CASES:
            with self.subTest(name):
                self.assertEqual(lint_patch(data), want)

    def test_removal_needs_checks(self):
        for name, data, read, line in REMOVAL_CHECKS_CASES:
            with self.subTest(name):
                self.assertEqual(galaxy_patches.validate_patch_data(data).patch is not None, read)
                self.assertEqual(lint_patch(data).count(_REMOVAL_NEEDS_CHECKS), int(line))

    def test_unreadable_checks(self):
        for name, checks, labels, want in UNREADABLE_CHECK_CASES:
            with self.subTest(name):
                data = _security(*checks)
                validation = galaxy_patches.validate_patch_data(data)
                read = None if validation.patch is None else list(validation.unreadable_checks)
                self.assertEqual(read, labels)
                self.assertEqual(checker.format_problems(validation), want)
                for line in want:
                    self.assertIn(line, lint_patch(data))

    def test_the_checks_galaxy_reads_still_run(self):
        # one good check and one Galaxy can't read: the good one runs on the tool Galaxy loads, and the file's checks
        # outcome is failed when it fails there, else unreadable (the other check didn't run); Galaxy warns once
        G = galaxy_patches
        data = _security(_CHECK, _TYPO)
        patch = G.validate_patch_data(data).patch
        self.assertEqual((len(patch.checks), patch.unreadable_checks), (1, ["A misspelt check type."]))
        # the op applies on the first tool (the check passes on the patched tool), not on the second (it fails on it)
        for n, (command, outcome, failed) in enumerate(
            (("echo $x", "unreadable", []), ("echo $x $x", "failed", [_CHECK["absent"]["reason"]]))
        ):
            with self.subTest(outcome):
                tree = G.xmlutil.parse_fragment(TOOL.replace("echo '$x' > out.txt", command)).getroottree()
                # Galaxy warns once per file in a process, and parity runs these tests too: a path of this run's own
                path = f"shared/unreadable_{n}_{uuid.uuid4().hex}.yml"
                with self.assertLogs(level="WARNING") as logs:
                    evaluation = G.evaluate_patch_file(
                        patch, tree, key=(G.keys.LOCAL, "shared", "1"), collection=G.CollectionRef(name="shared", version="1"), path=path, sha256=""
                    )  # fmt: skip
                state = evaluation.states[0]  # the security unit's (then, when a check fails, exposed)
                got: tuple = (state.checks, state.failed_checks, state.unreadable_checks)
                self.assertEqual(got, (outcome, failed, ["A misspelt check type."]))
                self.assertIn(
                    f'shared 1 {path} has checks Galaxy can\'t read, not run: "A misspelt check type."', logs.output[-1]
                )

    def test_removal_paths(self):
        tool = galaxy_patches.xmlutil.parse_fragment(REMOVAL_TOOL)
        for name, data, kind, galaxy, want in REMOVAL_CASES:
            with self.subTest(name):
                r = checker.evaluate_file(data, tool)
                unit = r if kind is None else r["kinds"][kind]
                reading = (unit["state"], (unit.get("mismatch") or {}).get("reason"), galaxy_detail(data, tool, kind))
                self.assertEqual(reading, galaxy)
                self.assertEqual(checker.removal_problems(data, tool, kind), want)

    def test_key_reasons(self):
        for path, why in KEY_CASES:
            with self.subTest(path):
                info = galaxy_patches.key_info_for_path(path)
                self.assertIsNone(info.key)
                self.assertEqual(checker.why_not_a_key(info), why)


if __name__ == "__main__":
    unittest.main()
