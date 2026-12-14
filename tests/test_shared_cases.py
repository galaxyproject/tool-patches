"""Cases both patch collections' tooling must read the same way: this file is byte-identical in the public and the
private collection. Each repository's checker has its own copy of the helpers these pin (mismatch_entry, undoing_op,
mismatch_message, combined_param_model, why_not_a_key); a change to one copy fails here until both read alike.

Each case is a mixed file on a small tool, evaluated with checker.evaluate_file as a content without kind: the whole
file's state, mismatch (as the report and check write it), deep lint's message for it, param_model, and each unit's
state, ops, mismatch and mismatches. Then why_not_a_key's words for Galaxy's reasons a path isn't a key, and the lines
lint reports for Galaxy's verdict on a file's bytes (checker.format_problems of validate_patch_bytes: Galaxy's problems
at their locations, and what it ignores or drops but param_model, which both collections carry).
"""

import os
import sys
import unittest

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
        "a compat op changes the security op's selector count",
        mixed(
            security(element(GUARDED)),
            compat({"add_element": {"parent": "inputs", "new": '<param name="y" type="text"/>', "occurrences": 1}}),
        ),
        {
            "state": "mismatch",
            "mismatch": {**UNDO, "op": 1, "matched_before": 1, "matched_after": 2},
            "message": "op 1 (compat) undoes op 0 (security): op 0 matches a different node count after patching"
            " (1 before, 2 after)",
            "param_model": "changed",
            "kinds": {
                "security": {"state": "applied", "ops": [0], "mismatch": None, "mismatches": []},
                "compat": {
                    "state": "mismatch",
                    "ops": [1],
                    "mismatch": {**UNDO, "op": 1, "matched_before": 1, "matched_after": 2},
                    "mismatches": [
                        {**UNDO, "op": 1, "matched_before": 1, "matched_after": 2},
                        {"reason": "parameter_model_changed"},
                    ],
                },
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
            "ops[0].replace_text: invalid selector 'command['",
            "checks[0].absent: a pattern needs a path below the tool root, not '.'",
            "checks[1].present: path must be non-empty (an ops selector such as command)",
        ],
    ),
    (
        "rules of element ops",
        b"format_version: 1\nkind: compat\nneeded_from: '26.1'\nreproducibility: identical\nreproducibility_doc: d\n"
        b"ops:\n- replace_element: {path: ./., old: <a/>, new: <a/>, occurrences: 1}\n"
        b"- add_element: {parent: inputs, new: '<tool/>', position: 'after:.', occurrences: 1}\n",
        False,
        [
            "ops[0].replace_element: selector './.' targets the tool root",
            "ops[0].replace_element: old and new are equal",
            "ops[1].add_element: new may not be a <tool> element",
            "ops[1].add_element: position must be first, last, before:<path> or after:<path>, not 'after:.'",
        ],
    ),
    (
        "rules tying the fields together",
        b"format_version: 1\nkind: compat\nreproducibility: rejects_inputs\nreproducibility_doc: ' '\n" + _OP,
        False,
        [
            "op 0: compat ops need needed_from (on the op or the file)",
            "reproducibility_doc is required with ops",
            "compat ops must be reproducibility: identical",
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

    def test_format_problems(self):
        for name, raw, override, want in FORMAT_CASES:
            with self.subTest(name):
                validation = galaxy_patches.validate_patch_bytes(raw, override=override)
                self.assertEqual(checker.format_problems(validation), want)

    def test_key_reasons(self):
        for path, why in KEY_CASES:
            with self.subTest(path):
                info = galaxy_patches.key_info_for_path(path)
                self.assertIsNone(info.key)
                self.assertEqual(checker.why_not_a_key(info), why)


if __name__ == "__main__":
    unittest.main()
