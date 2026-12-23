"""Tests of the lint rules in tools/checker.py: upstream entries, provenance, checks, header lines, layout, and deep lint
on a small git repository built for the test.

    python -I -B -m unittest discover -s tests     (or: make test)
"""

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import checker  # noqa: E402
import galaxy_patches  # noqa: E402
import patch_yaml  # noqa: E402
import spec  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"

BASE = {
    "format_version": 1,
    "kind": "compat",
    "needed_from": "26.1",
    "galaxy_change": [{"repo": "galaxyproject/galaxy", "pr": 25005}],
    "upstream": [],
    "reproducibility": "identical",
    "reproducibility_doc": "Jobs write the same bytes. Other jobs are unchanged.",
    "reproducibility_reason": "A copy holds the same bytes as the link.",
    "ops": [{"replace_text": {"path": "command", "old": "ln -s", "new": "cp", "occurrences": 1}}],
    "provenance": {
        "authored_against": [{"repo": "example/tools", "commit": SHA, "path": "tools/t/t.xml"}],
    },
}


def patch(**changes):
    data = copy.deepcopy(BASE)
    for k, v in changes.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    return data


def upstream(**extra):
    return {"repo": "example/tools", "pr": 7, "merge_commit": SHA, **extra}


def authored(**extra):
    return {"repo": "example/tools", "commit": SHA, "path": "tools/t/t.xml", **extra}


def mixed(authored_against):
    """A mixed file (which this collection's lint refuses as a kind) with a security op and a compat op."""
    return patch(
        kind="mixed",
        ops=[
            {
                "kind": "security",
                "replace_text": {"path": "command", "old": "$input", "new": "'$input'", "occurrences": 1},
            },
            # anchored on the security op's result, so it is evaluated on the tree that op leaves
            {
                "kind": "compat",
                "replace_text": {"path": "command", "old": "ln -s '$input'", "new": "cp '$input'", "occurrences": 1},
            },
        ],
        provenance={"authored_against": authored_against},
    )


# A security op quoting $input, and an absent check for the unquoted $input it fixes.
SECURITY_OP = {"replace_text": {"path": "command", "old": "$input", "new": "'$input'", "occurrences": 1}}


def check(path="command", pattern=r"(?<!')\$input\b", reason="The input's path reaches the shell unquoted."):
    return {"absent": {"path": path, "pattern": pattern, "reason": reason}}


def guard(path, reason="The sample name's sanitizer can be switched off."):
    """An absent check without a pattern: it fails when its path selects any element."""
    return {"absent": {"path": path, "reason": reason}}


def present(path, pattern=None, within=None, reason="The sample name has no validator keeping it out of the shell."):
    body = {"within": within, "path": path, "pattern": pattern, "reason": reason}
    return {"present": {k: v for k, v in body.items() if v is not None}}


def security(*checks, **changes):
    """A security file (which this collection's lint refuses as a kind) with one op and the given checks, without
    needed_from, which Galaxy takes only in a file with compat ops."""
    return patch(
        **{"kind": "security", "needed_from": None, "ops": [SECURITY_OP], "checks": list(checks) or None, **changes}
    )


class StaticLintTest(unittest.TestCase):
    def assertClean(self, data):
        self.assertEqual(checker.lint_patch(data), [])

    def assertProblem(self, data, fragment):
        errs = checker.lint_patch(data)
        self.assertTrue(any(fragment in e for e in errs), f"no problem containing {fragment!r} in {errs}")

    def test_base_is_clean(self):
        self.assertClean(patch())

    # ---- Galaxy's verdict: its messages at its locations, and what it ignores or drops ----

    def test_galaxy_problems_with_their_locations(self):
        self.assertEqual(
            checker.lint_patch(patch(format_version=2, kind="x")),
            [
                "format_version: Input should be 1",
                "kind: Input should be 'python2to3', 'security', 'compat' or 'mixed'",
                "kind: kind must be one of ('compat',) in this collection",
            ],
        )
        self.assertEqual(checker.lint_patch(patch(needed_from=26.1)), ["needed_from: Input should be a valid string"])
        self.assertEqual(checker.lint_patch([1]), ["Input should be a valid dictionary or instance of PatchFile"])

    def test_what_galaxy_ignores_is_reported(self):
        self.assertEqual(checker.lint_patch(patch(origin="x")), ["ignored by Galaxy: origin"])
        # param_model is carried for deep lint, which Galaxy doesn't know
        self.assertClean(patch(param_model="unknown"))
        # fields of Galaxy's format this collection doesn't take
        self.assertEqual(checker.lint_patch(patch(fixes=["x"])), ["fixes: fixes isn't used in this collection"])

    def test_policy_on_top_of_galaxys_format(self):
        self.assertEqual(
            checker.lint_patch(patch(reproducibility_doc="TODO")),
            ["reproducibility_doc: reproducibility_doc is blank or a placeholder (TODO)"],
        )
        self.assertEqual(
            checker.lint_patch(patch(param_model="same")), ["param_model: param_model may only be 'unknown'"]
        )
        # a compat op touching dependencies: Galaxy wants changes_dependencies: true, which this collection doesn't take
        op = {"replace_text": {"path": ".//requirements/requirement", "old": "1.0", "new": "1.1", "occurrences": 1}}
        self.assertEqual(
            checker.lint_patch(patch(ops=[op])),
            [
                "changes_dependencies: changes_dependencies must be True for these ops",
                "ops[0]: compat ops can't touch dependencies (requirement or container elements), in a selector or"
                " a fragment (this collection takes no changes_dependencies)",
            ],
        )
        self.assertEqual(
            checker.lint_patch(patch(ops=[op], changes_dependencies=True)),
            [
                "changes_dependencies: changes_dependencies isn't used in this collection",
                "ops[0]: compat ops can't touch dependencies (requirement or container elements), in a selector or"
                " a fragment (this collection takes no changes_dependencies)",
            ],
        )
        # resource and credentials aren't dependencies (op_touches_dependencies' docstring): neither Galaxy nor this
        # rule reads an op on those children of requirements as touching dependencies
        op = {"replace_text": {"path": "requirements/resource", "old": "1", "new": "2", "occurrences": 1}}
        self.assertFalse(galaxy_patches.op_touches_dependencies(galaxy_patches.model.PatchOp.model_validate(op).body))
        self.assertClean(patch(ops=[op]))

    def test_a_null_is_galaxys_refusal(self):
        # Galaxy refuses an explicit null in an optional field, at the field, with its own message
        op = {"needed_from": None, **BASE["ops"][0]}
        self.assertEqual(checker.lint_patch(patch(ops=[op])), [f"ops[0].needed_from: {galaxy_patches.NULL_MESSAGE}"])
        data = security(present("validator", pattern=None))
        data["checks"][0]["present"]["within"] = None
        self.assertIn(f"checks[0].present.within: {galaxy_patches.NULL_MESSAGE}", checker.lint_patch(data))

    def test_a_null_provenance_is_refused(self):
        # Galaxy refuses provenance: null; deep lint, which runs on a file lint takes, has nothing to do
        self.assertEqual(
            checker.lint_patch(patch() | {"provenance": None}), [f"provenance: {galaxy_patches.NULL_MESSAGE}"]
        )
        contents = checker.Contents({}, "/nonexistent")
        try:
            self.assertEqual(checker.deep_lint(patch() | {"provenance": None}, contents), [])
        finally:
            contents.tmp.cleanup()

    def test_nulls_free_form_and_unknown(self):
        # fixes is free-form to Galaxy: only a null fixes is refused; an unknown key's null is Galaxy's ignored line
        self.assertEqual(
            checker.lint_patch(patch(fixes={"location": None})), ["fixes: fixes isn't used in this collection"]
        )
        self.assertEqual(
            checker.lint_patch(patch() | {"fixes": None}),
            [f"fixes: {galaxy_patches.NULL_MESSAGE}", "fixes: fixes isn't used in this collection"],
        )
        self.assertEqual(checker.lint_patch(patch() | {"origin": None}), ["ignored by Galaxy: origin"])
        self.assertEqual(
            checker.lint_patch(patch(upstream=[upstream(note=None)])), ["ignored by Galaxy: upstream[0].note"]
        )

    def test_every_printed_line_names_the_file(self):
        self.assertEqual(
            checker.print_lines("p.yml", "duplicate key 'kind'\n  in line 3"),
            "p.yml: duplicate key 'kind'\np.yml:     in line 3",
        )

    def test_remove_element_is_galaxys(self):
        op = {"remove_element": {"path": "inputs/param/validator", "old": "<validator/>", "occurrences": 1}}
        self.assertEqual(
            [e for e in checker.lint_patch(patch(ops=[op])) if "op" in e and "reproducibility" not in e], []
        )

    def test_the_files_bytes(self):
        # Galaxy reads the YAML itself: a duplicate key is an error, as is YAML that doesn't parse
        data, errs = checker.lint_file(b"format_version: 1\nformat_version: 1\n")
        self.assertIsNone(data)
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith("duplicate key 'format_version'"), errs)
        data, errs = checker.lint_file(b"ops: [\n")
        self.assertIsNone(data)
        self.assertEqual(len(errs), 1)

    # ---- upstream entries ----

    def test_merge_state_per_entry(self):
        self.assertClean(patch(upstream=[upstream(merge_state="applied"), upstream(pr=8, merge_state="mismatch")]))
        self.assertClean(patch(upstream=[upstream(), upstream(pr=8, merge_state="mismatch")]))

    def test_merge_state_values(self):
        # Galaxy reads an unknown merge_state as mismatch, and says so
        for state in ("already_applied", "skipped"):
            self.assertProblem(
                patch(upstream=[upstream(merge_state=state)]),
                f"ignored by Galaxy: upstream[0].merge_state {state!r} (read as 'mismatch')",
            )

    def test_subset_needs_dropped_or_variant(self):
        self.assertProblem(patch(upstream=[upstream(subset=True)]), "subset: true needs dropped")
        self.assertClean(patch(upstream=[upstream(subset=True, dropped="the help text changes")]))
        self.assertClean(patch(upstream=[upstream(subset=True, variant="quotes instead of a validator")]))
        self.assertClean(patch(upstream=[upstream(subset=True, dropped="the tests", variant="quotes")]))

    def test_dropped_and_variant_only_with_subset(self):
        self.assertProblem(patch(upstream=[upstream(dropped="the tests")]), "only go with subset: true")
        self.assertProblem(patch(upstream=[upstream(variant="quotes")]), "only go with subset: true")
        self.assertProblem(
            patch(upstream=[upstream(subset=False, dropped="the tests")]), "subset is written only as subset: true"
        )

    def test_dropped_and_variant_non_empty_strings(self):
        # Galaxy drops an entry whose note isn't a non-empty string; lint refuses one of white space only
        self.assertProblem(
            patch(upstream=[upstream(subset=True, dropped="")]),
            "ignored by Galaxy: upstream[0] dropped (dropped: String should have at least 1 character)",
        )
        self.assertProblem(patch(upstream=[upstream(subset=True, variant=" ")]), "upstream[0]: variant is blank")
        self.assertProblem(
            patch(upstream=[upstream(subset=True, dropped=["x"])]),
            "ignored by Galaxy: upstream[0] dropped (dropped: Input should be a valid string)",
        )

    def test_unknown_upstream_key(self):
        self.assertEqual(
            checker.lint_patch(patch(upstream=[upstream(state="applied")])), ["ignored by Galaxy: upstream[0].state"]
        )

    def test_merge_commit_is_the_full_sha(self):
        # Galaxy takes 7 to 40 hex digits; this collection writes the full sha, as provenance does
        self.assertEqual(
            checker.lint_patch(patch(upstream=[upstream(merge_commit=SHA[:11])])),
            ["upstream[0]: merge_commit must be the full sha, 40 lowercase hex digits"],
        )
        self.assertProblem(patch(upstream=[upstream(merge_commit="xyz")]), "ignored by Galaxy: upstream[0] dropped")

    # ---- reproducibility_reason and galaxy_change (rules Galaxy's lenient loading left to lint) ----

    def test_reproducibility_reason_non_empty(self):
        self.assertClean(patch(reproducibility_reason="Jobs write the same bytes."))
        for bad in ("", "  ", "TODO"):
            self.assertIn(
                "reproducibility_reason: reproducibility_reason is blank or a placeholder (TODO)",
                checker.lint_patch(patch(reproducibility_reason=bad)),
            )
        for bad in (5, ["a reason"]):
            self.assertProblem(
                patch(reproducibility_reason=bad),
                "ignored by Galaxy: reproducibility_reason dropped (Input should be a valid string)",
            )

    def test_galaxy_change_required(self):
        self.assertProblem(patch(galaxy_change=None), "galaxy_change: galaxy_change is required")

    def test_galaxy_change_refs_are_optional(self):
        # pr and commit are optional to Galaxy; this collection takes either, both or neither
        for entry in (
            {"repo": "galaxyproject/galaxy", "commit": "64360a61721"},
            {"repo": "galaxyproject/galaxy"},
            {"repo": "galaxyproject/galaxy", "pr": 25005, "commit": "64360a61721"},
        ):
            self.assertClean(patch(galaxy_change=[entry]))
        self.assertProblem(patch(galaxy_change=[{"repo": "galaxy", "pr": 1}]), "ignored by Galaxy: galaxy_change[0]")

    # ---- provenance ----

    def test_provenance_required(self):
        self.assertProblem(patch(provenance=None), "provenance: provenance is required")

    def test_authored_against_non_empty_list(self):
        self.assertProblem(patch(provenance={}), "authored_against must be a non-empty list")
        self.assertProblem(patch(provenance={"authored_against": []}), "authored_against must be a non-empty list")
        self.assertProblem(patch(provenance={"authored_against": [authored()], "origin": "x"}), "unknown key origin")

    def test_provenance_keys_are_strings(self):
        # YAML 1.1 reads an unquoted on: as True and 2026: as an int; Galaxy drops provenance with non-string keys
        for key in (True, 2026):
            self.assertProblem(
                patch(provenance={"authored_against": [authored()], key: "x"}),
                "ignored by Galaxy: provenance dropped (",
            )

    def test_authored_against_git(self):
        self.assertProblem(
            patch(provenance={"authored_against": [authored(commit=SHA[:11])]}), "commit must be the full sha"
        )
        self.assertProblem(patch(provenance={"authored_against": [authored(repo="tools-iuc")]}), "owner/name")
        self.assertProblem(patch(provenance={"authored_against": [authored(path="/abs/t.xml")]}), "relative")
        self.assertProblem(patch(provenance={"authored_against": [authored(), authored()]}), "listed twice")
        self.assertProblem(
            patch(provenance={"authored_against": [{"repo": "example/tools", "commit": SHA}]}), "needs ['commit'"
        )

    def test_authored_against_tool_shed_refused(self):
        self.assertProblem(
            patch(provenance={"authored_against": [{"tool_shed": "0123456789ab", "path": "t.xml"}]}),
            "provenance.authored_against[0]: a Tool Shed content isn't used in this collection",
        )
        self.assertProblem(
            patch(provenance={"authored_against": [{"tool_shed": "0123456789ab", "repo": "a/b", "path": "t.xml"}]}),
            "needs",
        )

    def test_authored_against_without_kind(self):
        self.assertClean(patch(provenance={"authored_against": [authored()]}))

    # ---- op selectors ----

    def test_op_selector(self):
        # Galaxy's selector rules, with Galaxy's messages at the op's location
        op = BASE["ops"][0]["replace_text"]
        for path in ("@name", "command["):
            data = patch(ops=[{"replace_text": {**op, "path": path}}])
            self.assertEqual(checker.lint_patch(data), [f"ops[0].replace_text.path: invalid selector {path!r}"])
        for path in ("{", "{}", "{a"):
            data = patch(ops=[{"replace_text": {**op, "path": path}}])
            self.assertProblem(
                data, f"ops[0].replace_text.path: namespaced name outside a quoted value in selector {path!r}"
            )

    def test_op_selector_tag_names(self):
        op = BASE["ops"][0]["replace_text"]
        data = patch(ops=[{"replace_text": {**op, "path": "inputs/param x"}}])
        self.assertProblem(
            data, "ops[0].replace_text.path: whitespace outside a quoted value in selector 'inputs/param x'"
        )
        add = {"add_element": {"parent": " inputs", "new": "<x/>", "position": "last", "occurrences": 1}}
        self.assertProblem(
            patch(ops=[add]), "ops[0].add_element.parent: whitespace outside a quoted value in selector ' inputs'"
        )
        for path, name in (("inputs/9x", "9x"), ("inputs/1a", "1a"), ("inputs/param[1a]", "1a")):
            data = patch(ops=[{"replace_text": {**op, "path": path}}])
            self.assertProblem(data, f"ops[0].replace_text.path: invalid tag name {name!r} in selector {path!r}")

    def test_position_child_selector(self):
        # the child path of before:/after: is a selector like any other (Galaxy's rules, at the op's location)
        def add(position):
            body = {"parent": "inputs", "new": '<param name="y" type="text"/>', "position": position, "occurrences": 1}
            return patch(ops=[{"add_element": body}])

        for position, problem in (
            ("before:param[", "ops[0].add_element.position: invalid selector 'param['"),
            ("after:param/1a", "ops[0].add_element.position: invalid tag name '1a' in selector 'param/1a'"),
            ("after:param[@type!='data']", "ops[0].add_element.position: '!=' is not supported by lxml's ElementPath"),
            ("before:param[@1x]", "ops[0].add_element.position: invalid attribute name '1x' in selector 'param[@1x]'"),
            ("before:param x", "ops[0].add_element.position: whitespace outside a quoted value in selector 'param x'"),
        ):
            self.assertProblem(add(position), problem)
        for position in ("first", "last", "before:param[@name='x']", "after:param[1]", "after:param[@name='a b']"):
            self.assertFalse(any("position" in e for e in checker.lint_patch(add(position))), position)
        # the parent itself is no child to insert next to
        for position in ("before:.", "after:.[@a]", "before:[1]"):
            self.assertProblem(
                add(position),
                f"ops[0].add_element.position: position must be first, last, before:<path> or after:<path>, not {position!r}",
            )
        self.assertFalse(any("position" in e for e in checker.lint_patch(add("after:./param"))))

    def test_position_is_written_out(self):
        # Galaxy reads a missing position as last; this collection writes it out
        body = {"parent": "inputs", "new": '<param name="y" type="text"/>', "occurrences": 1}
        self.assertEqual(
            checker.lint_patch(patch(ops=[{"add_element": body}])),
            ["ops[0]: add_element's position is written out (first, last, before:<path> or after:<path>)"],
        )

    def test_authored_against_kind_only_in_mixed_file(self):
        self.assertProblem(
            patch(provenance={"authored_against": [authored(kind="compat")]}), "kind is only for a mixed file"
        )
        errs = checker.lint_patch(mixed([authored(kind="compat"), authored(kind="security")]))
        self.assertFalse([e for e in errs if "authored_against" in e], errs)

    def test_authored_against_kind_values(self):
        self.assertProblem(mixed([authored(kind="mixed")]), "provenance.authored_against[0]: kind must be one of")
        self.assertProblem(mixed([authored(kind="python2to3")]), "the file has no python2to3 ops")


# Galaxy's rule, which its lenient loading dropped (checker.reason_below_proposal): a level below the static proposal
# needs a reproducibility_reason. This collection lints compat files only, which are identical, below every proposal;
# the other kinds are tested on the rule itself.
BELOW = "reproducibility_reason: reproducibility below the proposed 'unusual_inputs' needs reproducibility_reason"
COMMAND_OP = {"replace_text": {"path": "command", "old": "ln -s", "new": "cp", "occurrences": 1}}
VALIDATOR_OP = {
    "add_element": {
        "parent": ".//param[@name='x']",
        "new": '<validator type="regex">[a-z]+\\Z</validator>',
        "position": "last",
        "occurrences": 1,
    }
}


class ReasonBelowProposalTest(unittest.TestCase):
    def test_compat_file_below_the_proposal_needs_a_reason(self):
        self.assertIn(BELOW, checker.lint_patch(patch(reproducibility_reason=None)))
        self.assertEqual(checker.lint_patch(patch()), [])

    def test_level_at_or_above_the_proposal_needs_no_reason(self):
        for level in ("unusual_inputs", "ordinary_inputs"):
            self.assertIsNone(
                checker.reason_below_proposal(security(reproducibility=level, reproducibility_reason=None))
            )
        data = security(reproducibility="rejects_inputs", reproducibility_reason=None)
        self.assertEqual(checker.reason_below_proposal(data), BELOW)
        self.assertIsNone(checker.reason_below_proposal(dict(data, reproducibility_reason="Only bad names fail.")))
        self.assertIsNone(checker.reason_below_proposal(dict(data, ops=[VALIDATOR_OP])))

    def test_python2to3_file_is_exempt(self):
        data = patch(kind="python2to3", needed_from=None, reproducibility_reason=None)
        self.assertEqual(
            checker.galaxy_propose_level(galaxy_patches.validate_patch_data(data).patch.ops), "unusual_inputs"
        )
        self.assertIsNone(checker.reason_below_proposal(data))

    def test_mixed_file_governs_only_its_security_ops(self):
        ops = [dict(kind="security", **VALIDATOR_OP), dict(kind="compat", **COMMAND_OP)]
        data = patch(kind="mixed", ops=ops, reproducibility="rejects_inputs", reproducibility_reason=None)
        self.assertIsNone(checker.reason_below_proposal(data))
        ops = [dict(kind="security", **COMMAND_OP), dict(kind="compat", **VALIDATOR_OP)]
        self.assertEqual(checker.reason_below_proposal(dict(data, ops=ops)), BELOW)

    def test_mixed_file_without_security_ops_governs_all_its_ops(self):
        ops = [dict(kind="python2to3", **COMMAND_OP), dict(kind="compat", **VALIDATOR_OP)]
        data = patch(kind="mixed", ops=ops, reproducibility_reason=None)
        self.assertEqual(checker.reason_below_proposal(data), BELOW)

    def test_galaxy_proposal(self):
        def op(kind, **body):
            return {kind: {"occurrences": 1, **body}}

        cases = [
            (COMMAND_OP, "unusual_inputs"),
            (VALIDATOR_OP, "rejects_inputs"),
            # the selector's last step, predicates stripped, and each fragment's root tag; structural tags don't count
            (
                op("replace_text", path=".//param[@name='x']/validator[@type='regex']", old="a", new="b"),
                "rejects_inputs",
            ),
            (op("replace_text", path=".//conditional/when/param/sanitizer/valid", old="a", new="b"), "unusual_inputs"),
            (
                op("add_element", parent=".//sanitizer/valid", new='<remove value="x"/>', position="last"),
                "unusual_inputs",
            ),
            # a fragment's root tag only: a param holding a validator is an ordinary change
            (
                op(
                    "replace_element",
                    path=".//param[@name='x']",
                    old='<param name="x"/>',
                    new='<param name="x"><validator type="regex">a</validator></param>',
                ),
                "ordinary_inputs",
            ),
            (op("replace_text", path=".//requirements/requirement", old="1", new="2"), "ordinary_inputs"),
            (
                op(
                    "add_element",
                    parent=".",
                    new="<requirements><container>x</container></requirements>",
                    position="last",
                ),
                "ordinary_inputs",
            ),
            (op("replace_text", path="help", old="a", new="b"), "ordinary_inputs"),
        ]

        def model(o):
            return galaxy_patches.model.PatchOp.model_validate(o)

        for o, level in cases:
            self.assertEqual(checker.galaxy_propose_level([model(o)]), level, o)
        self.assertEqual(checker.galaxy_propose_level([model(VALIDATOR_OP), model(COMMAND_OP)]), "unusual_inputs")

    def test_ops_other_rules_refuse_are_not_judged(self):
        data = patch(reproducibility_reason=None, ops=[{"replace_text": dict(COMMAND_OP["replace_text"], path="{")}])
        self.assertNotIn(BELOW, checker.lint_patch(data))


class ChecksLintTest(unittest.TestCase):
    """Static lint of checks. Lint refuses security and mixed files in this collection, so these look only at the
    problems about checks."""

    def check_problems(self, data):
        return [e for e in checker.lint_patch(data) if e.startswith("check")]

    def assertChecksClean(self, data):
        self.assertEqual(self.check_problems(data), [])

    def assertCheckProblem(self, data, fragment):
        errs = self.check_problems(data)
        self.assertTrue(any(fragment in e for e in errs), f"no problem containing {fragment!r} in {errs}")

    def test_security_file_with_checks(self):
        self.assertChecksClean(security(check()))
        self.assertChecksClean(security(check(), check(path="configfiles/configfile[@name='script']", pattern="x")))

    def test_mixed_file_with_security_ops(self):
        data = mixed([authored(kind="security")])
        data["checks"] = [check()]
        self.assertChecksClean(data)

    def test_refused_elsewhere(self):
        refused = "checks are only for a security file with ops or a mixed file with security ops, not a"
        self.assertCheckProblem(patch(checks=[check()]), f"{refused} compat file")
        data = mixed([authored(kind="compat")])
        data["ops"] = data["ops"][1:]
        data["checks"] = [check()]
        self.assertCheckProblem(data, f"{refused} mixed file without security ops")
        self.assertCheckProblem(security(check(), ops=None), f"{refused} security file without ops")
        self.assertCheckProblem(patch(kind="python2to3", checks=[check()]), f"{refused} python2to3 file")
        # the compat file a collection holds today: refused however the checks are written
        self.assertEqual(len(self.check_problems(patch(checks="x"))), 1)

    def test_non_empty_list(self):
        self.assertCheckProblem(security(checks=[]), "checks: List should have at least 1 item after validation, not 0")
        self.assertCheckProblem(security(checks={"absent": check()["absent"]}), "checks: Input should be a valid list")

    def test_one_check_type(self):
        self.assertEqual(
            self.check_problems(security({"exists": check()["absent"]})),
            ["checks[0].exists: Extra inputs are not permitted"],
        )
        self.assertCheckProblem(
            security({**check(), "kind": "security"}), "checks[0].kind: Extra inputs are not permitted"
        )
        self.assertCheckProblem(
            security(check(), "absent"), "checks[1]: Input should be a valid dictionary or instance of PatchCheck"
        )

    def test_misspelt_check(self):
        # Galaxy can't read a file with one, so it refuses the tool; lint has to catch it first
        body = check()["absent"]
        misspelt_key = {"patern" if k == "pattern" else k: v for k, v in body.items()}
        for bad, location in (({"Absent": body}, "Absent"), ({"absent": misspelt_key}, "absent.patern")):
            self.assertEqual(
                self.check_problems(security(bad)), [f"checks[0].{location}: Extra inputs are not permitted"]
            )

    def test_exact_fields(self):
        body = check()["absent"]
        for bad, message in (
            ({k: v for k, v in body.items() if k != "reason"}, "checks[0].absent.reason: Field required"),
            ({**body, "flags": "i"}, "checks[0].absent.flags: Extra inputs are not permitted"),
            (None, f"checks[0].absent: {galaxy_patches.NULL_MESSAGE}"),
        ):
            self.assertEqual(self.check_problems(security({"absent": bad})), [message])

    def test_fields_are_strings(self):
        for k in ("path", "pattern", "reason"):
            self.assertCheckProblem(
                security({"absent": {**check()["absent"], k: 1}}),
                f"checks[0].absent.{k}: Input should be a valid string",
            )
        for k in spec.CHECK_ORDER:
            body = {**present("validator", "x", within=".//param")["present"], k: 1}
            self.assertCheckProblem(
                security({"present": body}), f"checks[0].present.{k}: Input should be a valid string"
            )

    def test_present_fields(self):
        self.assertChecksClean(
            security(present(".//param[@name='sample_name']/validator", r"^\^\[A-Za-z0-9_.-\]\+\$$"))
        )
        self.assertChecksClean(security(present(".//param[@name='sample_name']/sanitizer[1][@invalid_char='']")))
        self.assertChecksClean(security(present("validator", "x", within=".//param[@type='text']")))
        for body, message in (
            ({"path": "validator"}, "checks[0].present.reason: Field required"),
            ({"reason": "r"}, "checks[0].present.path: Field required"),
            (
                {**present("validator")["present"], "flags": "i"},
                "checks[0].present.flags: Extra inputs are not permitted",
            ),
        ):
            self.assertCheckProblem(security({"present": body}), message)

    def test_absent_without_pattern(self):
        self.assertChecksClean(security(guard("inputs//param[@name='sample_name']/sanitizer[@sanitize]")))
        self.assertChecksClean(security(guard("options[@sanitize]"), check()))
        # without a pattern, a check may read the tool root
        self.assertChecksClean(security(guard(".")))
        within = {"within": ".", **guard("command")["absent"]}
        self.assertCheckProblem(security({"absent": within}), "checks[0].absent.within: Extra inputs are not permitted")
        self.assertCheckProblem(security(guard("sanitizer[")), "checks[0].absent.path: invalid selector 'sanitizer['")
        self.assertCheckProblem(
            security(guard("command", reason="TODO")), "checks[0]: reason is blank or a placeholder"
        )

    def test_present_reads_the_first_sanitizer(self):
        def message(field):
            return (
                "checks[0]: a param's first <sanitizer> is the only one Galaxy reads: write sanitizer[1] (first predicate)"
                f" in {field}"
            )

        for path in (
            "inputs//param[@name='sample_name']/sanitizer",
            "inputs//param[@name='sample_name']/sanitizer[@invalid_char='']",
            "inputs//param[@name='sample_name']/sanitizer[@invalid_char=''][1]",
            ".//sanitizer/valid",
            "inputs/param/sanitizer[1]/valid/../../sanitizer",
        ):
            self.assertEqual(self.check_problems(security(present(path))), [message("path")])
        for within in ("inputs//param[@name='sample_name']/sanitizer", ".//sanitizer/valid"):
            self.assertEqual(self.check_problems(security(present("remove", within=within))), [message("within")])
        both = present("sanitizer/valid", within=".//param/sanitizer")
        self.assertEqual(self.check_problems(security(both)), [message("within"), message("path")])
        for path in (
            "inputs//param[@name='sample_name']/sanitizer[1]",
            "inputs//param[@name='sample_name']/sanitizer[1][@invalid_char='']",
            ".//sanitizer[1]/valid",
            ".//param[sanitizer]/validator",
            "inputs/param[@name='sanitizer']/validator",
            ".//valid",
        ):
            self.assertChecksClean(security(present(path)))
        self.assertChecksClean(security(present("remove", within=".//sanitizer[1]/valid")))
        # absent checks read every sanitizer, the stricter reading
        self.assertChecksClean(security(guard("inputs//param[@name='sample_name']/sanitizer[@sanitize]")))
        self.assertChecksClean(security(check(path=".//sanitizer/valid", pattern="x")))

    def test_first_sanitizer_selector(self):
        # sanitizer[1][@a='v'] is the first sanitizer when it has a='v', not the first sanitizer that has it
        two = galaxy_patches.xmlutil.parse_fragment(
            '<tool><inputs><param name="x"><sanitizer/><sanitizer invalid_char=""><valid/></sanitizer></param>'
            '<param name="y"><sanitizer invalid_char=""><valid/></sanitizer><sanitizer><valid/></sanitizer></param>'
            "</inputs></tool>"
        )
        owner = [e.getparent().get("name") for e in two.findall("inputs/param/sanitizer[1][@invalid_char='']")]
        self.assertEqual(owner, ["y"])
        self.assertEqual([e.getparent().getparent().get("name") for e in two.findall(".//sanitizer[1]/valid")], ["y"])

    def test_pattern_non_empty(self):
        message = "pattern: String should have at least 1 character"
        self.assertCheckProblem(security(check(pattern="")), f"checks[0].absent.{message}")
        self.assertCheckProblem(security(present("validator", "")), f"checks[0].present.{message}")

    def test_within(self):
        self.assertCheckProblem(
            security({"absent": {"within": ".//param", **check()["absent"]}}),
            "checks[0].absent.within: Extra inputs are not permitted",
        )
        self.assertCheckProblem(
            security(present("validator", within="")),
            "checks[0].present.within: String should have at least 1 character",
        )
        self.assertCheckProblem(
            security(present("validator", within=" ")),
            "checks[0].present.within: whitespace outside a quoted value in selector ' '",
        )
        for within in ("param[", "@name"):
            self.assertCheckProblem(
                security(present("validator", within=within)), f"checks[0].present.within: invalid selector {within!r}"
            )
        self.assertCheckProblem(
            security(present("validator", within="{")),
            "checks[0].present.within: namespaced name outside a quoted value in selector '{'",
        )
        self.assertCheckProblem(
            security(present("validator", within="./@id")),
            "checks[0].present.within: selector './@id' targets a root identity attribute",
        )

    def test_pattern_compiles(self):
        self.assertCheckProblem(security(check(pattern="(?<!'\\$input")), "doesn't compile: missing ), unterminated")
        self.assertChecksClean(security(check(pattern="(?i)\\$INPUT")))

    def test_path_is_an_ops_selector(self):
        for path in ("command[", "//command", "/command", "@name"):
            self.assertCheckProblem(security(check(path=path)), f"checks[0].absent.path: invalid selector {path!r}")
        self.assertCheckProblem(
            security(check(path="./@id")), "checks[0].absent.path: selector './@id' targets a root identity attribute"
        )
        for path in ("{", "{}", "{a", "{urn:x}command"):  # tool XML has no namespaced names
            self.assertCheckProblem(
                security(check(path=path)),
                f"checks[0].absent.path: namespaced name outside a quoted value in selector {path!r}",
            )
        for path in ("./command", "configfiles/configfile", "outputs/data[@name='out']/filter"):
            self.assertChecksClean(security(check(path=path)))
        # Galaxy refuses an empty path, and a pattern on a path that selects the tool root, whose own text is only the
        # white space before its first child
        self.assertEqual(
            self.check_problems(security(check(path=""))),
            ["checks[0].absent.path: path must be non-empty (an ops selector such as command)"],
        )
        for path in (".", "./.", "inputs/.."):
            self.assertEqual(
                self.check_problems(security(check(path=path))),
                [f"checks[0].absent.path: a pattern needs a path below the tool root, not {path!r}"],
            )
        self.assertEqual(
            self.check_problems(security(present("..", "x", within="inputs"))),
            ["checks[0].present.path: a pattern needs a path below the tool root, not '..' within 'inputs'"],
        )

    def test_selector_tag_names(self):
        for path, name in (("inputs/9x", "9x"), ("inputs/param/1a", "1a"), ("inputs/param[1a]", "1a")):
            message = f"invalid tag name {name!r} in selector {path!r}"
            self.assertCheckProblem(security(check(path=path)), f"checks[0].absent.path: {message}")
            self.assertCheckProblem(security(present("validator", within=path)), f"checks[0].present.within: {message}")
        for path in (
            ".//sanitizer[valid][@sanitize]",
            "inputs/param[1]",
            "inputs/param[last()-1]",
            "inputs/param[@name='1a']",
            "inputs/param[@name='a!=b']",
            "inputs/*/param[.='x']",
        ):
            self.assertChecksClean(security(guard(path)))

    def test_not_equal_refused(self):
        path = "inputs//param[@type!='data']/sanitizer[1]"
        message = f"'!=' is not supported by lxml's ElementPath (it matches nothing): {path}"
        self.assertEqual(self.check_problems(security(present(path))), [f"checks[0].present.path: {message}"])
        self.assertEqual(self.check_problems(security(guard(path))), [f"checks[0].absent.path: {message}"])
        # lxml's ElementPath matches nothing with it, even where an XPath reading would match
        tool = galaxy_patches.xmlutil.parse_fragment(
            '<tool><inputs><param name="x" type="text"><sanitizer/></param></inputs></tool>'
        )
        self.assertEqual(tool.findall(path), [])

    def test_whitespace_outside_quotes(self):
        for path in ("inputs/param x", "inputs/param[@name = 'x']"):
            message = f"whitespace outside a quoted value in selector {path!r}"
            self.assertIn(f"checks[0].absent.path: {message}", self.check_problems(security(guard(path))))
        for path in ("inputs/param[@name='a b']", 'inputs/param[@name="a b"]', 'inputs/param[@name="it\'s x"]'):
            self.assertChecksClean(security(guard(path)))

    def test_attribute_names(self):
        for path, name in (("inputs/param[@1x]", "1x"), ("inputs/param[@1x='v']/validator", "1x")):
            message = f"invalid attribute name {name!r} in selector {path!r}"
            self.assertEqual(self.check_problems(security(guard(path))), [f"checks[0].absent.path: {message}"])

    def test_needs_a_content_to_be_evaluated_on(self):
        # a mixed file whose contents are all for its compat unit: its checks would be evaluated on nothing
        data = mixed([authored(kind="compat")])
        data["checks"] = [check()]
        message = (
            "checks: checks need an authored_against content without kind or with kind: security to be evaluated on"
        )
        self.assertEqual(self.check_problems(data), [message])
        data["provenance"]["authored_against"].append(authored(commit=SHA[::-1], kind="security"))
        self.assertChecksClean(data)
        data["provenance"]["authored_against"] = [authored()]
        self.assertChecksClean(data)

    # ---- provenance.open_upstream ----

    def open_problems(self, data):
        return [e for e in checker.lint_patch(data) if "open_upstream" in e]

    def with_open(self, listed, ups=None):
        """A security file with two checks, an upstream entry (or ups), and open_upstream listing listed."""
        return security(
            check(),
            check(pattern="ln -s"),
            upstream=[upstream()] if ups is None else list(ups),
            provenance={"authored_against": [authored()], "open_upstream": listed},
        )

    def test_open_upstream_clean(self):
        for listed in ([0], [1], [0, 1]):
            self.assertEqual(self.open_problems(self.with_open(listed)), [], listed)
        self.assertEqual(self.open_problems(self.with_open([0], ups=(upstream(kind="security"),))), [])

    def test_open_upstream_is_a_list_of_indexes(self):
        for listed in ([], 0, "0", [True], ["0"], None):
            self.assertEqual(
                self.open_problems(self.with_open(listed)),
                ["provenance.open_upstream: open_upstream must be a non-empty list of check indexes"],
                listed,
            )

    def test_open_upstream_distinct_and_ascending(self):
        for listed in ([1, 0], [0, 0]):
            self.assertIn(
                "provenance.open_upstream: indexes must be distinct and in ascending order",
                self.open_problems(self.with_open(listed)),
            )

    def test_open_upstream_in_range(self):
        self.assertEqual(
            self.open_problems(self.with_open([0, 2])), ["provenance.open_upstream: no check 2 (the file has 2)"]
        )
        self.assertIn(
            "provenance.open_upstream: no check -1 (the file has 2)", self.open_problems(self.with_open([-1]))
        )

    def test_open_upstream_only_with_checks(self):
        data = patch(upstream=[upstream()], provenance={"authored_against": [authored()], "open_upstream": [0]})
        self.assertEqual(
            self.open_problems(data), ["provenance.open_upstream: open_upstream is only for a file with checks"]
        )

    def test_open_upstream_needs_a_security_upstream_entry(self):
        message = "provenance.open_upstream: open_upstream needs an upstream entry without kind or with kind: security"
        for ups in ((), (upstream(kind="compat"),)):
            errs = self.open_problems(self.with_open([0], ups=ups))
            self.assertEqual(len(errs), 1, errs)
            self.assertIn(message, errs[0])

    def test_reason(self):
        for reason in (" ", "TODO"):
            self.assertEqual(
                self.check_problems(security(check(reason=reason))),
                ["checks[0]: reason is blank or a placeholder (TODO); say what the check guards against"],
            )
        self.assertCheckProblem(
            security(check(reason="")), "checks[0].absent.reason: String should have at least 1 character"
        )


IDENTIFIER = r"\$[!*]?[{(\[]?[ \t]*input1\.element_identifier\b"
IDENTIFIER_CHECK = {
    "absent": {
        "path": "command",
        "pattern": IDENTIFIER,
        "reason": "The input's element identifier reaches the shell unsanitized.",
    }
}
CLEANING = r"re\.sub\(r'\[\^\\w\.-\]', '_', str\(\$"
STEPPING_CHECK = check(pattern=rf"(?<![^\n])(?:{CLEANING}|(?!{CLEANING})[^\n])*?{IDENTIFIER}")
CLEANED = """<tool><command>
#set $clean = re.sub(r'[^\\w.-]', '_', str($input1.element_identifier))
echo 'identifier $clean' > 'output1';
</command></tool>"""
UNSANITIZED = "<tool><command>echo 'identifier $input1.element_identifier' > 'output1';</command></tool>"
SANITIZED = """<tool><command>
#set $clean_identifier = $input1.element_identifier.replace(".", "_")
echo 'identifier $clean_identifier' > 'output1';
</command></tool>"""


# A made-up tool with a text parameter, without and with a regular-expression validator.
UNGUARDED = """<tool><inputs><param name="sample_name" type="text"/></inputs>
<command>echo '$sample_name' > out</command></tool>"""
GUARDED = UNGUARDED.replace(
    '<param name="sample_name" type="text"/>',
    '<param name="sample_name" type="text"><validator type="regex">^[A-Za-z0-9_.-]+$</validator></param>',
)

# The made-up tool's text parameter with a sanitizer, whose rules are its attributes and children.
SANITIZED_PARAM = UNGUARDED.replace(
    '<param name="sample_name" type="text"/>',
    '<param name="sample_name" type="text"><sanitizer invalid_char=""/></param>',
)


class CheckEvaluationTest(unittest.TestCase):
    def outcome(self, xml, check):
        return checker.check_outcome(galaxy_patches.xmlutil.parse_fragment(xml), check)

    def hits(self, xml, check):
        """What an absent check finds, checking that it passes exactly when that is nothing."""
        passes, found = self.outcome(xml, check)
        self.assertEqual(passes, not found)
        return found

    def test_example(self):
        self.assertEqual(self.hits(UNSANITIZED, IDENTIFIER_CHECK), ["$input1.element_identifier"])
        for spelling in (
            "${input1.element_identifier}",
            "$(input1.element_identifier)",
            "$[ input1.element_identifier ]",
            "$!input1.element_identifier",
        ):
            respelled = UNSANITIZED.replace("$input1.element_identifier", spelling)
            self.assertTrue(self.hits(respelled, IDENTIFIER_CHECK), spelling)
        # replacing dots doesn't clean shell characters: the "fixed" fixture fails the check too
        self.assertEqual(self.hits(SANITIZED, IDENTIFIER_CHECK), ["$input1.element_identifier"])

    def test_stepping_over_a_cleaning_call(self):
        self.assertEqual(self.hits(CLEANED, IDENTIFIER_CHECK), ["$input1.element_identifier"])
        self.assertEqual(self.hits(CLEANED, STEPPING_CHECK), [])
        self.assertTrue(self.hits(UNSANITIZED, STEPPING_CHECK))
        self.assertTrue(self.hits(SANITIZED, STEPPING_CHECK))
        raw_too = CLEANED.replace("element_identifier))", "element_identifier)) + $input1.element_identifier")
        self.assertTrue(self.hits(raw_too, STEPPING_CHECK))
        self.assertTrue(
            self.hits(CLEANED.replace("</command>", "cat ${input1.element_identifier}</command>"), STEPPING_CHECK)
        )

    def test_any_matched_element(self):
        xml = "<tool><configfiles><configfile>safe</configfile><configfile>cat $x</configfile></configfiles></tool>"
        found = check(path="configfiles/configfile", pattern=r"\$x\b")
        self.assertEqual(self.hits(xml, found), ["$x"])
        self.assertEqual(self.hits(xml, check(path="configfiles/configfile", pattern="unsafe")), [])

    def test_no_element_passes(self):
        self.assertEqual(self.hits(UNSANITIZED, check(path="configfiles/configfile", pattern="x")), [])

    def test_own_text_only(self):
        # the element's own text (lxml .text), as replace_text reads it; an element without text reads as ""
        xml = "<tool><command>a<b/>$input</command><help/></tool>"
        self.assertEqual(self.hits(xml, check()), [])
        self.assertEqual(self.hits(xml, check(pattern="^a$")), ["a"])
        self.assertEqual(self.hits(xml, check(path="help", pattern="^$")), [""])

    def test_search_without_flags(self):
        self.assertEqual(self.hits(UNSANITIZED, check(pattern="IDENTIFIER")), [])
        self.assertEqual(self.hits(UNSANITIZED, check(pattern="(?i)IDENTIFIER")), ["identifier"])
        self.assertEqual(self.hits(UNSANITIZED, check(pattern="output1';$")), ["output1';"])

    def test_check_outcomes(self):
        data = security(check(pattern="nothing"), IDENTIFIER_CHECK, present("command", "echo"), present("help"))
        root = galaxy_patches.xmlutil.parse_fragment(UNSANITIZED)
        self.assertEqual(
            checker.check_outcomes(data, root),
            {0: (True, []), 1: (False, ["$input1.element_identifier"]), 2: (True, ["echo"]), 3: (False, [])},
        )

    def test_present(self):
        # passes when some element the path matches has the pattern in its text; without a pattern, when the path
        # matches any element; fails otherwise, also when the path matches nothing
        validator = present("inputs/param/validator", r"^\^\[A-Za-z0-9_.-\]\+\$$")
        self.assertEqual(self.outcome(GUARDED, validator), (True, ["^[A-Za-z0-9_.-]+$"]))
        self.assertEqual(self.outcome(UNGUARDED, validator), (False, []))
        self.assertEqual(self.outcome(GUARDED.replace("+$", "+"), validator), (False, []))
        self.assertEqual(
            self.outcome(GUARDED, present("inputs/param/validator")),
            (True, ['/tool/inputs/param/validator <validator type="regex">']),
        )
        self.assertEqual(self.outcome(UNGUARDED, present("inputs/param/validator")), (False, []))
        two = GUARDED.replace("<validator", '<validator type="length" min="1"/><validator', 1)
        self.assertEqual(self.outcome(two, validator), (True, ["^[A-Za-z0-9_.-]+$"]))

    def test_present_within(self):
        # path is relative to each element within selects; passes when every one has a match under it, and when
        # within selects nothing; when it fails, shows the elements without one
        each = present("validator", r"^\^\[A-Za-z0-9_.-\]\+\$$", within="inputs/param[@type='text']")
        self.assertEqual(self.outcome(GUARDED, each), (True, ["^[A-Za-z0-9_.-]+$"]))
        self.assertEqual(
            self.outcome(UNGUARDED, each), (False, ['/tool/inputs/param <param name="sample_name" type="text">'])
        )
        both = GUARDED.replace("</inputs>", '<param name="label" type="text"/></inputs>')
        self.assertEqual(self.outcome(both, each), (False, ['/tool/inputs/param[2] <param name="label" type="text">']))
        self.assertEqual(self.outcome(UNSANITIZED, each), (True, []))
        self.assertEqual(
            self.outcome(both, present(".", within="inputs/param")),
            (
                True,
                [
                    '/tool/inputs/param[1] <param name="sample_name" type="text">',
                    '/tool/inputs/param[2] <param name="label" type="text">',
                ],
            ),
        )

    def test_negate_false_counts_as_a_match(self):
        not_negated = GUARDED.replace('<validator type="regex">', '<validator type="regex" negate="false">')
        validator = present("inputs/param/validator", r"^\^\[A-Za-z0-9_.-\]\+\$$")
        self.assertEqual(self.outcome(not_negated, validator), (True, ["^[A-Za-z0-9_.-]+$"]))
        self.assertEqual(
            self.outcome(not_negated, present("inputs/param/validator")),
            (True, ['/tool/inputs/param/validator <validator type="regex" negate="false">']),
        )
        each = present("validator", r"^\^\[A-Za-z0-9_.-\]\+\$$", within="inputs/param[@type='text']")
        self.assertEqual(self.outcome(not_negated, each), (True, ["^[A-Za-z0-9_.-]+$"]))

    def test_present_never_matches_a_negated_element(self):
        # a validator whose negate is true (as Galaxy reads it: trimmed, in any case) inverts its test: not a guard
        validator = present("inputs/param/validator", r"^\^\[A-Za-z0-9_.-\]\+\$$")
        each = present("validator", r"^\^\[A-Za-z0-9_.-\]\+\$$", within="inputs/param[@type='text']")
        for value in ("true", "True", " TRUE ", "yes", "1"):
            negated = GUARDED.replace('<validator type="regex">', f'<validator type="regex" negate="{value}">')
            self.assertEqual(self.outcome(negated, validator), (False, []))
            self.assertEqual(self.outcome(negated, present("inputs/param/validator")), (False, []))
            self.assertEqual(
                self.outcome(negated, each), (False, ['/tool/inputs/param <param name="sample_name" type="text">'])
            )

    def test_present_matches_beside_a_negated_element(self):
        negated = '<validator type="regex" negate="true">^[A-Za-z0-9_.-]+$</validator>'
        both = GUARDED.replace('<validator type="regex">', negated + '<validator type="regex">')
        validator = present("inputs/param/validator", r"^\^\[A-Za-z0-9_.-\]\+\$$")
        self.assertEqual(self.outcome(both, validator), (True, ["^[A-Za-z0-9_.-]+$"]))
        self.assertEqual(
            self.outcome(both, present("inputs/param/validator")),
            (True, ['/tool/inputs/param/validator[2] <validator type="regex">']),
        )
        each = present("validator", r"^\^\[A-Za-z0-9_.-\]\+\$$", within="inputs/param[@type='text']")
        self.assertEqual(self.outcome(both, each), (True, ["^[A-Za-z0-9_.-]+$"]))

    def test_negate_other_than_true_counts_as_a_match(self):
        validator = present("inputs/param/validator", r"^\^\[A-Za-z0-9_.-\]\+\$$")
        for value in ("no", "", "maybe"):
            other = GUARDED.replace('<validator type="regex">', f'<validator type="regex" negate="{value}">')
            self.assertEqual(self.outcome(other, validator), (True, ["^[A-Za-z0-9_.-]+$"]))

    def test_absent_reads_a_negated_element(self):
        negated = GUARDED.replace('<validator type="regex">', '<validator type="regex" negate="true">')
        self.assertEqual(self.hits(negated, check(path="inputs/param/validator", pattern=r"\+\$$")), ["+$"])
        self.assertEqual(
            self.hits(negated, guard("inputs/param/validator")),
            ['/tool/inputs/param/validator <validator type="regex" negate="true">'],
        )

    def test_absent_without_pattern(self):
        # fails when its path selects any element, showing each one's path and start tag; passes when it selects none
        sanitize = guard("inputs//param[@name='sample_name']/sanitizer[@sanitize]")
        self.assertEqual(self.hits(SANITIZED_PARAM, sanitize), [])
        self.assertEqual(self.hits(UNGUARDED, sanitize), [])
        # whatever the value: an attribute test is exact, Galaxy's reading of sanitize isn't
        for value in ("False", "no", "0", "True"):
            off = SANITIZED_PARAM.replace("<sanitizer ", f'<sanitizer sanitize="{value}" ')
            self.assertEqual(
                self.hits(off, sanitize),
                [f'/tool/inputs/param/sanitizer <sanitizer sanitize="{value}" invalid_char="">'],
            )
        self.assertEqual(
            self.hits(SANITIZED_PARAM, guard("inputs/param")),
            ['/tool/inputs/param <param name="sample_name" type="text">'],
        )

    def test_absent_without_pattern_tool_wide(self):
        # a path is relative to the tool, so options[@sanitize] reads <tool>'s own <options>, not a select's
        tool_wide = guard("options[@sanitize]", reason="The tool's parameter sanitizing can be switched off.")
        select = SANITIZED_PARAM.replace(
            "</inputs>", '<param name="mode" type="select"><options sanitize="False"/></param></inputs>'
        )
        self.assertEqual(self.hits(select, tool_wide), [])
        off = SANITIZED_PARAM.replace("<tool>", '<tool><options sanitize="false"/>')
        self.assertEqual(self.hits(off, tool_wide), ['/tool/options <options sanitize="false">'])


def write_collection(root, files):
    """A collection at root with files {key path under patches/: text} and a current collection.yml."""
    for rel, text in files.items():
        path = os.path.join(root, "patches", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    metadata = 'name: example/patches\nversion: "2026.12.04"\nformat_version: 1\n'
    with open(os.path.join(root, "collection.yml"), "w") as f:
        f.write(metadata)  # Galaxy reads collection.yml before it computes the digest, which is over patches/
    digest = checker.collection_digest(root)
    with open(os.path.join(root, "collection.yml"), "w") as f:
        f.write(f"{metadata}digest: {digest}\n")


KEY = "example/tools/t/1.0.yml"


class CollectionLintTest(unittest.TestCase):
    def test_path_that_isnt_a_key(self):
        with tempfile.TemporaryDirectory() as root:
            write_collection(root, {KEY: patch_yaml.dump(patch()), "example/t/1.0.yml": patch_yaml.dump(patch())})
            n, problems = checker.lint_collection(root)
        self.assertEqual(n, 2)
        self.assertEqual(
            problems,
            {
                os.path.join("patches", "example/t/1.0.yml"): [
                    "path is not a key Galaxy reads: it isn't patches/<owner>/<repo>/<tool_id>/<version>.yml or"
                    " patches/_local/<tool_id>/<version>.yml (docs/format.md#keys-and-paths)"
                ]
            },
        )

    def test_key_reasons(self):
        # Galaxy's reason (key_info_for_path), in lint's words
        for rel, why in (
            ("patches/a/b/t.yml", "it isn't patches/<owner>/<repo>/<tool_id>/<version>.yml or"),
            ("patches/a/b/t/1.0/@0123456789ab.yml/x.yml", "it isn't patches/<owner>/<repo>/<tool_id>/<version>.yml or"),
            # a directory in a version's directory of overrides, which the walk refuses as an override's name
            ("patches/a/b/c/d/e/f.yml", "'e' is in a version's directory of overrides: an override, @<changeset>.yml,"),
            ("patches/_local/__SET_METADATA__/1.0.yml", "no keys for Galaxy-bundled tools"),
            ("patches/_local/CONVERTER_x/1.0.yml", "no keys for Galaxy-bundled tools"),
            (
                "patches/_local/t/1.0/@0123456789ab.yml",
                "'1.0' is a directory of overrides of a _local tool: an override,",
            ),
            ("patches/_lost_and_found/t/1.0.yml", "Galaxy never reads patches/_lost_and_found/"),
            ("patches/a/.b/t/1.0.yml", "'.b' isn't a key segment"),
            (
                "patches/a/b/t/1.0/x.yml",
                "'x.yml' is in a version's directory of overrides: an override, @<changeset>.yml",
            ),
            ("patches/a/b/t/1.0.exclusions.yml", "an exclusions file"),
            ("patches/a/b/t/1.0.txt", "'1.0.txt' isn't a patch file"),
            ("patches/a/b/t/.v/@0123456789ab.yml", "'.v' isn't a key segment"),
            ("patches/a/b/t/.x.yml", "'.x' isn't a key segment"),
            ("other/a/b/t/1.0.yml", "it isn't under patches/"),
        ):
            info = galaxy_patches.key_info_for_path(rel)
            self.assertIsNone(info.key, rel)
            [problem] = checker.lint_key(info)
            self.assertTrue(problem.startswith(f"path is not a key Galaxy reads: {why}"), problem)
        self.assertEqual(checker.lint_key(galaxy_patches.key_info_for_path("patches/_local/t/1.0.yml")), [])
        self.assertEqual(checker.lint_key(galaxy_patches.key_info_for_path("patches/a/b/t/1.0/@0123456789ab.yml")), [])

    def collection_problems(self, text):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "patches"))
            with open(os.path.join(root, "collection.yml"), "w") as f:
                f.write(text)
            return checker.collection_problems(root)

    def test_a_wrong_format_version_is_reported_once(self):
        # Galaxy reads values with their YAML type: true and 1.0 aren't 1; a null is this rule's too, before Galaxy reads
        # the file (Galaxy's own line for it, "give the key a value", isn't printed beside it)
        for value in ("2", "true", "1.0", "~"):
            problems = self.collection_problems(f'name: c\nversion: "2026.12.07"\nformat_version: {value}\ndigest: x\n')
            self.assertEqual(problems, ["format_version must be 1"], value)

    def test_a_collection_galaxy_cant_read(self):
        [problem] = self.collection_problems('name: [c]\nversion: "2026.12.07"\nformat_version: 1\ndigest: x\n')
        self.assertTrue(
            problem.startswith("Galaxy can't read the collection, so lint can't compute its digest: invalid")
        )

    def test_digest(self):
        with tempfile.TemporaryDirectory() as root:
            write_collection(root, {KEY: patch_yaml.dump(patch())})
            self.assertEqual(checker.lint_collection(root), (1, {}))
            with open(os.path.join(root, "patches", KEY), "a") as f:
                f.write("# changed\n")
            n, problems = checker.lint_collection(root)
        self.assertEqual(problems, {"collection.yml": ["digest is stale (run make digest)"]})


class CommentLintTest(unittest.TestCase):
    def test_prose_is_free(self):
        self.assertEqual(checker.lint_comments(patch_yaml.dump(patch())), [])
        text = "# compat for Galaxy PR #25005, needed from the 26.1 series\n# any prose\n" + patch_yaml.dump(patch())
        self.assertEqual(checker.lint_comments(text), [])

    def test_machine_shaped_lines_refused(self):
        cases = {
            "# authored against tools-iuc 9f0aeaf0d0b (tools/t/t.xml)": "use provenance.authored_against",
            "# generated from example/tools#7; authored against example/tools 0123456 (t.xml)": "authored_against",
            "# merge state: applied": "use the upstream entry's merge_state",
            "# Merge  State: mismatch": "merge_state",
            "#merge state:\tapplied": "merge_state",
            "# review finding (code, category)": "refused in Galaxy's patch collections",
            "# + advisory (review finding, code, category)": "refused in Galaxy's patch collections",
            "# dropped: the tests": "use the upstream entry's dropped",
            "#  Dropped: the tests": "dropped",
            "## variant: quotes instead": "use the upstream entry's variant",
            "# _lost_and_found: something": "refused in Galaxy's patch collections",
            "# hand: a narrower fix; dropped: the tests": "use the upstream entry's dropped",
            "# hand, variant: quotes instead": "use the upstream entry's variant",
            "# a subset (dropped : the tests)": "dropped",
            "# merge state : applied": "merge_state",
            "# generated from example/tools#7; authored against": "use provenance.authored_against",
            "# authored  against example/tools": "authored_against",
        }
        body = patch_yaml.dump(patch())
        for line, message in cases.items():
            errs = checker.lint_comments("# prose\n" + line + "\n" + body)
            self.assertEqual(len(errs), 1, line)
            self.assertIn("line 2", errs[0])
            self.assertIn(message, errs[0])

    def test_refused_anywhere_in_the_file(self):
        body = patch_yaml.dump(patch())
        text = "# compat for Galaxy PR #25005\n\n# Merge state: mismatch\n" + body + "  # variant: x\n"
        with tempfile.TemporaryDirectory() as root:
            write_collection(root, {KEY: text})
            n, problems = checker.lint_collection(root)
        self.assertEqual(n, 1)
        errs = problems[os.path.join("patches", KEY)]
        self.assertEqual(len(errs), 2, errs)
        self.assertIn("line 3 '# Merge state: mismatch'", errs[0])
        self.assertIn("'# variant: x'", errs[1])

    def test_prose_mentions_are_free(self):
        body = patch_yaml.dump(patch())
        for line in ("# the patch has a variant of upstream's fix", "# it dropped nothing", "# authored againstx"):
            self.assertEqual(checker.lint_comments(line + "\n" + body), [], line)

    def test_comment_right_after_a_block_scalar(self):
        op = {"replace_text": {"path": "command", "old": "ln -s\nx", "new": "cp\nx", "occurrences": 1}}
        body = patch_yaml.dump(patch(ops=[op]))
        self.assertIn("    new: |-\n      cp\n      x\n", body)
        for gap in ("", "\n", "\n\n"):
            text = body.replace(
                "      x\n    occurrences", f"      x\n{gap}# merge state: mismatch\n    occurrences", 1
            )
            self.assertNotEqual(text, body)
            errs = checker.lint_comments(text)
            self.assertEqual(len(errs), 1, (gap, errs))
            self.assertIn("merge_state", errs[0])
        text = body.replace("    new: |-\n", "    new: |-  # dropped: the tests\n", 1)
        self.assertEqual(checker.yaml.safe_load(text), checker.yaml.safe_load(body))
        self.assertIn("dropped", checker.lint_comments(text)[0])

    def test_trailing_comments(self):
        body = patch_yaml.dump(patch(upstream=[upstream()]))
        text = body.replace("  pr: 7\n", "  pr: 7  # merge state: applied\n", 1)
        errs = checker.lint_comments(text)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'# merge state: applied'", errs[0])
        # a # inside a value is not a comment
        quoted = patch_yaml.dump(patch(reproducibility_doc="Galaxy #25005, merge state: applied #1"))
        self.assertIn("#25005", quoted)
        self.assertEqual(checker.lint_comments(quoted), [])

    def test_multi_line_values_are_content(self):
        op = {"replace_text": {"path": "command", "old": "ln -s\n## merge state: x\n", "new": "cp\n", "occurrences": 1}}
        text = patch_yaml.dump(patch(ops=[op]))
        self.assertIn("## merge state: x", text)
        self.assertEqual(checker.lint_comments(text), [])


class LayoutTest(unittest.TestCase):
    def test_dump_orders_nested_keys(self):
        data = patch(
            upstream=[
                {"merge_state": "applied", "subset": True, "variant": "v", "dropped": "d", **upstream(kind="compat")}
            ],
            provenance={
                "authored_against": [{"path": "tools/t/t.xml", "kind": "compat", "commit": SHA, "repo": "a/b"}]
            },
        )
        text = patch_yaml.dump(data)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        self.assertLess(text.index("- kind: compat"), text.index("  repo: example/tools"))
        self.assertLess(text.index("merge_commit:"), text.index("subset:"))
        self.assertLess(text.index("subset:"), text.index("dropped:"))
        self.assertLess(text.index("dropped:"), text.index("variant:"))
        self.assertLess(text.index("variant:"), text.index("merge_state:"))
        self.assertTrue(text.rstrip().endswith("kind: compat"))
        self.assertGreater(text.index("provenance:"), text.index("ops:"))

    def test_entry_order_reported(self):
        text = patch_yaml.dump(patch(upstream=[upstream(merge_state="applied")]))
        swapped = text.replace("  merge_state: applied\n", "").replace("  pr: 7\n", "  merge_state: applied\n  pr: 7\n")
        self.assertTrue(any("upstream[0]: keys" in e for e in patch_yaml.layout_problems(swapped)))
        text = patch_yaml.dump(patch(upstream=[upstream(kind="compat")]))
        self.assertIn("- kind: compat\n  repo: example/tools\n", text)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        swapped = text.replace("- kind: compat\n  repo: example/tools\n", "- repo: example/tools\n  kind: compat\n")
        self.assertTrue(any("upstream[0]: keys" in e for e in patch_yaml.layout_problems(swapped)))
        text = patch_yaml.dump(patch())
        block = (
            f"provenance:\n  authored_against:\n  - repo: example/tools\n    commit: {SHA}\n    path: tools/t/t.xml\n"
        )
        self.assertIn(block, text)
        swapped = text.replace(
            block,
            f"provenance:\n  authored_against:\n  - repo: example/tools\n    path: tools/t/t.xml\n    commit: {SHA}\n",
        )
        self.assertEqual(checker.yaml.safe_load(swapped), checker.yaml.safe_load(text))
        self.assertTrue(any("authored_against[0]: keys" in e for e in patch_yaml.layout_problems(swapped)))

    def test_checks_layout(self):
        reason = "The input's element identifier reaches the shell unsanitized in every output it names. " * 3
        body = {"reason": reason.strip(), "pattern": IDENTIFIER_CHECK["absent"]["pattern"], "path": "command"}
        data = security({"absent": body})
        data = {k: data[k] for k in ("provenance", "checks", *[k for k in data if k not in ("provenance", "checks")])}
        text = patch_yaml.dump(data)
        self.assertEqual(checker.yaml.safe_load(text), data)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        block = (
            "checks:\n- absent:\n    path: command\n"
            "    pattern: \\$[!*]?[{(\\[]?[ \\t]*input1\\.element_identifier\\b\n"
            f"    reason: {reason.strip()}\nprovenance:\n"
        )
        self.assertIn("    occurrences: 1\n" + block, text)  # between ops and provenance, the body in order
        swapped = text.replace("    path: command\n    pattern:", "    pattern:", 1).replace(
            "    reason:", "    path: command\n    reason:", 1
        )
        self.assertEqual(checker.yaml.safe_load(swapped), data)
        self.assertEqual(
            patch_yaml.layout_problems(swapped),
            ["checks[0].absent: keys must be in the order ['path', 'pattern', 'reason']"],
        )
        moved = text.replace(block, "provenance:\n").replace("ops:\n", block.replace("provenance:\n", "ops:\n"))
        self.assertEqual(checker.yaml.safe_load(moved), data)
        self.assertTrue(any(e.startswith("top-level keys must be") for e in patch_yaml.layout_problems(moved)))
        multi = security(check(reason="One sentence\nover two lines."))
        self.assertIn("    reason: |-\n      One sentence\n      over two lines.\n", patch_yaml.dump(multi))

    def test_open_upstream_layout(self):
        data = security(
            check(), upstream=[upstream()], provenance={"open_upstream": [0], "authored_against": [authored()]}
        )
        text = patch_yaml.dump(data)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        self.assertTrue(text.endswith("    path: tools/t/t.xml\n  open_upstream:\n  - 0\n"), text)
        block = f"  authored_against:\n  - repo: example/tools\n    commit: {SHA}\n    path: tools/t/t.xml\n"
        swapped = text.replace(block, "").replace("  - 0\n", "  - 0\n" + block)
        self.assertEqual(checker.yaml.safe_load(swapped), data)
        self.assertEqual(
            patch_yaml.layout_problems(swapped),
            ["provenance: keys must be in the order ['authored_against', 'open_upstream']"],
        )

    def test_absent_check_without_pattern_layout(self):
        reason = "The tool's parameter sanitizing can be switched off."
        data = security({"absent": {"reason": reason, "path": "options[@sanitize]"}})
        text = patch_yaml.dump(data)
        self.assertEqual(checker.yaml.safe_load(text), data)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        self.assertIn(f"checks:\n- absent:\n    path: options[@sanitize]\n    reason: {reason}\n", text)
        swapped = text.replace(
            f"    path: options[@sanitize]\n    reason: {reason}\n",
            f"    reason: {reason}\n    path: options[@sanitize]\n",
        )
        self.assertEqual(checker.yaml.safe_load(swapped), data)
        self.assertEqual(
            patch_yaml.layout_problems(swapped), ["checks[0].absent: keys must be in the order ['path', 'reason']"]
        )

    def test_present_check_layout(self):
        body = {"reason": "The sample name has no validator.", "path": "validator", "within": ".//param[@type='text']"}
        data = security({"present": body})
        text = patch_yaml.dump(data)
        self.assertEqual(checker.yaml.safe_load(text), data)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        self.assertIn(
            "checks:\n- present:\n    within: .//param[@type='text']\n    path: validator\n"
            "    reason: The sample name has no validator.\n",
            text,
        )
        swapped = text.replace(
            "    within: .//param[@type='text']\n    path: validator\n",
            "    path: validator\n    within: .//param[@type='text']\n",
        )
        self.assertEqual(checker.yaml.safe_load(swapped), data)
        self.assertEqual(
            patch_yaml.layout_problems(swapped),
            ["checks[0].present: keys must be in the order ['within', 'path', 'reason']"],
        )


TOOL = """<tool id="t" name="t" version="1.0">
    <command>ln -s {input} x.txt &amp;&amp; wc -l x.txt</command>
    <inputs><param name="input" type="data" format="txt"/></inputs>
    <outputs><data name="out" format="txt" from_work_dir="x.txt"/></outputs>
</tool>
"""


# A made-up tool whose text parameter reaches the command; the fix adds a validator.
V_PARAM = '<param name="sample_name" type="text"/>'
V_GUARDED = '<param name="sample_name" type="text"><validator type="regex">^[A-Za-z0-9_.-]+$</validator></param>'
V_TOOL = f"""<tool id="v" name="v" version="1.0">
    <command>echo '$sample_name' > out.txt</command>
    <inputs>{V_PARAM}</inputs>
    <outputs><data name="out" format="txt" from_work_dir="out.txt"/></outputs>
</tool>
"""
V_OP = {"replace_element": {"path": "inputs/param", "old": V_PARAM, "new": V_GUARDED, "occurrences": 1}}
# The same parameter with a sanitizer, and with one switched off; an op adding the sanitizer, and one switching it on.
S_GUARDED = '<param name="sample_name" type="text"><sanitizer invalid_char=""/></param>'
S_OFF = S_GUARDED.replace("<sanitizer ", '<sanitizer sanitize="False" ')
S_OP = {"replace_element": {"path": "inputs/param", "old": V_PARAM, "new": S_GUARDED, "occurrences": 1}}
S_ON_OP = {"replace_element": {"path": "inputs/param", "old": S_OFF, "new": S_GUARDED, "occurrences": 1}}
S_PATH = "inputs//param[@name='sample_name']/sanitizer"
S_FIRST = f"{S_PATH}[1]"  # a present check reads the first sanitizer, the one Galaxy reads
# whole value, end-anchored: the fix's validator, verbatim
V_PATTERN = r"^\^\[A-Za-z0-9_.-\]\+\$$"


class EvaluateFileTest(unittest.TestCase):
    """evaluate_file on Galaxy's engine: the state, why a mismatch is one (its op numbered in the file), and how deep
    lint words it on a content the file was written for."""

    RENAME_OP = {
        "replace_element": {
            "path": "inputs/param[@name='sample_name']",
            "old": V_PARAM,
            "new": '<param name="other" type="text"/>',
            "occurrences": 1,
        }
    }
    PRINTF_OP = {"replace_text": {"path": "command", "old": "echo", "new": "printf", "occurrences": 1}}

    def evaluate(self, data, kind=None):
        r = checker.evaluate_file(data, galaxy_patches.xmlutil.parse_fragment(V_TOOL), kind=kind)
        return r, checker._check_applied("here", r)

    def test_applied(self):
        r, problem = self.evaluate(patch(ops=[V_OP, self.PRINTF_OP]))
        self.assertEqual((r["state"], r["param_model"], r["touches_dependencies"]), ("applied", "same", False))
        self.assertNotIn("mismatch", r)
        self.assertIsNone(problem)

    def test_op_does_not_apply(self):
        missing = {"replace_text": {"path": "command", "old": "cat", "new": "head", "occurrences": 1}}
        r, problem = self.evaluate(patch(ops=[self.PRINTF_OP, missing]))
        self.assertEqual(r["state"], "mismatch")
        self.assertEqual(r["mismatch"], {"reason": "op_does_not_apply", "op": 1})
        self.assertEqual(problem, "here: mismatch, expected applied")

    def test_not_idempotent_numbers_the_op_in_the_file(self):
        # the security unit of a mixed file holds the file's op 1: renaming the parameter its path selects leaves an op
        # that doesn't read as applied on the patched tool
        ops = [dict(kind="compat", **self.PRINTF_OP), dict(kind="security", **self.RENAME_OP)]
        r, problem = self.evaluate(patch(kind="mixed", ops=ops), kind="security")
        self.assertEqual((r["state"], r["mismatch"]), ("mismatch", {"reason": "not_idempotent", "op": 1}))
        self.assertEqual(problem, "here: apply is not idempotent: op 1 doesn't read as applied after patching")

    def test_parameter_model_changed(self):
        integer = {"replace_element": {**V_OP["replace_element"], "new": '<param name="sample_name" type="integer"/>'}}
        r, problem = self.evaluate(patch(ops=[integer]))
        self.assertEqual((r["state"], r["mismatch"]), ("mismatch", {"reason": "parameter_model_changed"}))
        self.assertEqual(problem, "here: parameter model changed after patching")

    def test_a_label_or_help_change_leaves_the_parameter_model_alone(self):
        # Galaxy's parameter model leaves out a parameter's help and label: a fix may reword them
        for attr in ("label", "help"):
            reworded = V_GUARDED.replace('type="text">', f'type="text" {attr}="letters, digits, _ . and - only">')
            op = {"replace_element": {**V_OP["replace_element"], "new": reworded}}
            r, problem = self.evaluate(patch(ops=[op]))
            self.assertEqual((r["state"], r["param_model"]), ("applied", "same"), attr)
            self.assertNotIn("mismatch", r)
            self.assertIsNone(problem)

    def test_a_truevalue_or_format_change_leaves_the_parameter_model_alone(self):
        # Galaxy's comparison leaves these out: a fix may change them
        for old, new in (
            ('<param name="p" type="boolean" truevalue="-a"/>', '<param name="p" type="boolean" truevalue="-b"/>'),
            ('<param name="p" type="data" format="txt"/>', '<param name="p" type="data" format="tabular"/>'),
        ):
            op = {"replace_element": {"path": "inputs/param", "old": old, "new": new, "occurrences": 1}}
            root = galaxy_patches.xmlutil.parse_fragment(V_TOOL.replace(V_PARAM, old))
            r = checker.evaluate_file(patch(ops=[op]), root)
            self.assertEqual((r["state"], r["param_model"]), ("applied", "same"), new)

    def test_a_mixed_file_without_kind_reads_galaxys_units_combined(self):
        # file_unit: Galaxy's units, each on the tree the ones before it leave; the first mismatching unit's mismatch
        # (its op numbered in the file) is the whole file's
        ops = [dict(kind="compat", **self.PRINTF_OP), dict(kind="security", **self.RENAME_OP)]
        r, problem = self.evaluate(patch(kind="mixed", ops=ops))
        self.assertEqual((r["state"], r["mismatch"]), ("mismatch", {"reason": "not_idempotent", "op": 1}))
        self.assertEqual(
            r["kinds"],
            {
                "security": {
                    "state": "mismatch",
                    "ops": [1],
                    "op_states": ["pre"],
                    "mismatch": {"reason": "not_idempotent", "op": 1},
                    # every rule the unit breaks (Galaxy's every_rule), its mismatch first
                    "mismatches": [
                        {"reason": "not_idempotent", "op": 1},
                        {"reason": "selector_count_changed", "op": 1, "matched_before": 1, "matched_after": 0},
                        {"reason": "parameter_model_changed"},
                    ],
                },
                "compat": {"state": "applied", "ops": [0], "op_states": ["pre"]},
            },
        )
        self.assertEqual(problem, "here: apply is not idempotent: op 1 doesn't read as applied after patching")
        printed = V_TOOL.replace("echo", "printf")
        r = checker.evaluate_file(
            patch(kind="mixed", ops=[dict(kind="security", **V_OP), dict(kind="compat", **self.PRINTF_OP)]),
            galaxy_patches.xmlutil.parse_fragment(printed),
        )
        self.assertEqual((r["state"], r["kinds"]["compat"]["state"]), ("applied", "already_applied"))

    def test_a_script_guard_that_doesnt_match_mismatches_every_unit(self):
        # Galaxy's reading: every unit of the file is a script_guard mismatch, so a kinded content reads mismatch too
        data = patch(kind="mixed", ops=[dict(kind="security", **V_OP), dict(kind="compat", **self.PRINTF_OP)])
        data["script_sha256"] = {"path": "s.py", "sha256": "0" * 64}
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "s.py"), "w") as f:
                f.write("print(1)\n")
            tool = os.path.join(d, "v.xml")
            root = galaxy_patches.xmlutil.parse_fragment(V_TOOL)
            for kind in (None, "security", "compat"):
                r = checker.evaluate_file(data, root, tool, kind=kind)
                self.assertEqual((r["state"], r["mismatch"]), ("mismatch", {"reason": "script_guard"}), kind)
            self.assertEqual(
                r["kinds"]["compat"],
                {
                    "state": "mismatch",
                    "ops": [1],
                    "op_states": [],
                    "mismatch": {"reason": "script_guard"},
                    "mismatches": [{"reason": "script_guard"}],
                },
            )

    # a security op that rewrites echo, and a compat op that takes the rewrite out again
    REWRITE_OP = {"replace_text": {"path": "command", "old": "echo", "new": "printf --", "occurrences": 1}}
    UNDO_OP = {"replace_text": {"path": "command", "old": "printf --", "new": "echo", "occurrences": 1}}

    def test_a_later_unit_that_undoes_an_earlier_one_is_a_mismatch(self):
        # Galaxy refuses the compat unit: the security op no longer reads as applied once it ran. The message names both
        # ops in the file, the compat op that undid it (the second of its unit's ops) and the security op
        keep = {"replace_text": {"path": "command", "old": "> out.txt", "new": ">out.txt", "occurrences": 1}}
        ops = [
            dict(kind="security", **self.REWRITE_OP),
            dict(kind="compat", **keep),
            dict(kind="compat", **self.UNDO_OP),
        ]
        r, problem = self.evaluate(patch(kind="mixed", ops=ops))
        undone = {
            "reason": "undoes_earlier_unit",
            "op": 2,
            "unit": "compat",
            "earlier_unit": "security",
            "earlier_op": 0,
        }
        self.assertEqual((r["state"], r["mismatch"]), ("mismatch", undone))
        self.assertEqual({k: v["state"] for k, v in r["kinds"].items()}, {"security": "applied", "compat": "mismatch"})
        self.assertEqual(r["kinds"]["compat"]["mismatches"], [undone])
        self.assertEqual(
            problem, "here: op 2 (compat) undoes op 0 (security): op 0 doesn't read as applied after patching"
        )
        self.assertEqual(r["_patched"].findtext("command"), "printf -- '$sample_name' > out.txt")
        r, problem = self.evaluate(patch(kind="mixed", ops=ops), kind="security")
        self.assertEqual((r["state"], problem), ("applied", None))

    def test_a_later_unit_may_change_what_an_earlier_ops_selector_matches(self):
        # the security op still reads as applied once the compat op added an output its selector also matches: Galaxy
        # takes both units
        output = '<data name="out" format="txt" from_work_dir="out.txt"/>'
        labelled = {"replace_element": {"path": "outputs/data", "old": output, "occurrences": 1}}
        labelled["replace_element"]["new"] = output.replace("/>", ' label="out"/>')
        add = {"add_element": {"parent": "outputs", "new": '<data name="o" format="txt"/>', "occurrences": 1}}
        tool = '<tool id="v" name="v" version="1.0"><command>echo</command><outputs>' + output + "</outputs></tool>"
        r = checker.evaluate_file(
            patch(kind="mixed", ops=[dict(kind="security", **labelled), dict(kind="compat", **add)]),
            galaxy_patches.xmlutil.parse_fragment(tool),
        )
        self.assertEqual(
            (r["state"], {k: v["state"] for k, v in r["kinds"].items()}),
            ("applied", {"security": "applied", "compat": "applied"}),
        )


class CheckCommandTest(unittest.TestCase):
    """check and apply: the JSON (check_report) and the exit status (exit_code), as the private collection's."""

    def run_cli(self, cmd, data, tool=TOOL, series=None):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "p.yml"), "w") as f:
                f.write(patch_yaml.dump(data))
            with open(os.path.join(d, "t.xml"), "w") as f:
                f.write(tool)
            out = os.path.join(d, "out.xml")
            args = [cmd, os.path.join(d, "p.yml"), os.path.join(d, "t.xml")]
            args += ["-o", out] if cmd == "apply" else []
            args += ["--galaxy-series", series] if series else []
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = checker.main(args)
            return code, json.loads(stdout.getvalue() or "null"), stderr.getvalue(), os.path.exists(out)

    def test_json_fields(self):
        code, out, _, _ = self.run_cli("check", patch())
        self.assertEqual(code, 0)
        self.assertEqual(list(out), ["state", "kinds", "touches_dependencies", "param_model", "expanded_sha256"])
        self.assertEqual(out["kinds"], {"compat": {"state": "applied", "ops": [0], "op_states": ["pre"]}})

    def test_op_states_show_every_op_that_doesnt_apply(self):
        # the re-pointing workflow reads each op's classification (kinds.<kind>.op_states); mismatch names the first
        missing = {"replace_text": {"path": "command", "old": "cat", "new": "head", "occurrences": 1}}
        ops = [missing, BASE["ops"][0], dict(missing, replace_text=dict(missing["replace_text"], old="tac"))]
        code, out, _, _ = self.run_cli("check", patch(ops=ops))
        self.assertEqual(code, 1)
        unit = out["kinds"]["compat"]
        self.assertEqual(unit["op_states"], ["neither", "pre", "neither"])
        self.assertEqual(unit["mismatch"], {"reason": "op_does_not_apply", "op": 0})

    def test_skipped_ops(self):
        gated = [dict(BASE["ops"][0], needed_from="26.1")]
        code, out, _, _ = self.run_cli("check", patch(ops=gated), series="26.0")
        self.assertEqual(code, 0)
        self.assertEqual(out["kinds"], {"compat": {"state": "skipped", "ops": [], "op_states": [], "skipped_ops": [0]}})

    def test_skipped_and_already_applied(self):
        self.assertEqual(self.run_cli("check", patch(), series="26.0")[:2][0], 0)
        code, out, err, written = self.run_cli("apply", patch(), series="26.0")
        self.assertEqual((code, out["state"], written), (1, "skipped", False))
        self.assertIn("not applied: skipped", err)
        done = TOOL.replace("ln -s", "cp")
        self.assertEqual(self.run_cli("check", patch(), tool=done)[0], 0)
        self.assertEqual(self.run_cli("apply", patch(), tool=done)[0], 1)
        self.assertEqual(self.run_cli("apply", patch())[0::3], (0, True))

    def test_mismatch(self):
        missing = {"replace_text": {"path": "command", "old": "cat", "new": "head", "occurrences": 1}}
        code, out, _, _ = self.run_cli("check", patch(ops=[missing]))
        self.assertEqual((code, out["mismatch"]), (1, {"reason": "op_does_not_apply", "op": 0}))

    def test_unit_rules_exit_3(self):
        integer = {"replace_element": {**V_OP["replace_element"], "new": '<param name="sample_name" type="integer"/>'}}
        for cmd in ("check", "apply"):
            code, out, err, written = self.run_cli(cmd, patch(ops=[integer]), tool=V_TOOL)
            self.assertEqual((code, out["mismatch"], written), (3, {"reason": "parameter_model_changed"}, False))
            self.assertIn("parameter model changed after patching", err)
        # a later unit that undoes an earlier one (a mixed file, which this collection's lint refuses, so exit_code alone)
        undone = {
            "reason": "undoes_earlier_unit",
            "op": 1,
            "unit": "compat",
            "earlier_unit": "security",
            "earlier_op": 0,
        }
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(checker.exit_code("check", {"state": "mismatch", "mismatch": undone}, None), 3)
        self.assertIn("op 1 (compat) undoes op 0 (security)", stderr.getvalue())

    def test_a_missing_macro_file_exits_4(self):
        tool = TOOL.replace("<command>", "<macros><import>../macros/shared.xml</import></macros><command>")
        code, out, err, _ = self.run_cli("check", patch(), tool=tool)
        self.assertEqual((code, out), (4, None))
        self.assertIn("shared.xml", err)


class DeepLintTest(unittest.TestCase):
    """Deep lint on a git repository with the tool at three commits: before the fix, with it, and fixed differently."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = os.path.join(cls.tmp.name, "tools")
        os.makedirs(os.path.join(cls.repo, "tools", "t"))
        os.makedirs(os.path.join(cls.repo, "tools", "v"))
        git = ["git", "-C", cls.repo, "-c", "user.name=test", "-c", "user.email=test@example.org"]
        subprocess.run([*git, "init", "-q"], check=True)
        cls.commits = {}
        for name, path, text in (
            ("pre", "t", TOOL.replace("ln -s {input}", "ln -s $input")),  # before the fix (and before quoting)
            ("post", "t", TOOL.replace("ln -s {input}", "cp $input")),  # the compat fix applied
            ("other", "t", TOOL.replace("ln -s {input}", "cat $input >")),  # upstream fixed it another way
            ("quoted", "t", TOOL.replace("ln -s {input}", "ln -s '$input'")),  # only the security fix applied
            # a text parameter without a validator, with the one the fix adds, and with one that lets anything through
            ("unguarded", "v", V_TOOL),
            ("guarded", "v", V_TOOL.replace(V_PARAM, V_GUARDED)),
            ("lax", "v", V_TOOL.replace(V_PARAM, V_GUARDED.replace("[A-Za-z0-9_.-]+", "[\\s\\S]*"))),
            # with a sanitizer, and with it switched off
            ("sanitized", "v", V_TOOL.replace(V_PARAM, S_GUARDED)),
            ("sanitizer_off", "v", V_TOOL.replace(V_PARAM, S_OFF)),
        ):
            with open(os.path.join(cls.repo, "tools", path, f"{path}.xml"), "w") as f:
                f.write(text)
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", name], check=True)
            out = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
            cls.commits[name] = out.stdout.strip()
        cls.contents = checker.Contents({"example/tools": cls.repo}, cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.contents.tmp.cleanup()
        cls.tmp.cleanup()

    def deep(self, data):
        record = []
        try:
            return checker.deep_lint(data, self.contents, record), record
        finally:
            self.contents.release()

    def file(self, *ups, at="pre"):
        return patch(
            upstream=list(ups),
            provenance={"authored_against": [authored(commit=self.commits[at])]},
        )

    def test_authored_against_without_kind(self):
        errs, record = self.deep(self.file())
        self.assertEqual(errs, [])
        self.assertEqual(
            [(r["role"], r["expected"], r["found"]) for r in record], [("authored_against", "applied", "applied")]
        )
        self.assertEqual(record[0]["commit"], self.commits["pre"])
        errs, _ = self.deep(self.file(at="post"))
        self.assertEqual(len(errs), 1)
        self.assertIn("already_applied, expected applied", errs[0])

    def test_merge_state_per_entry(self):
        fixed = upstream(merge_commit=self.commits["post"])
        other = upstream(pr=8, merge_commit=self.commits["other"], merge_state="mismatch")
        errs, record = self.deep(self.file(fixed, other))
        self.assertEqual(errs, [])
        self.assertEqual(
            [(r["role"], r["expected"], r["found"]) for r in record[1:]],
            [("example/tools#7", "already_applied", "already_applied"), ("example/tools#8", "mismatch", "mismatch")],
        )
        errs, _ = self.deep(self.file(upstream(merge_commit=self.commits["other"])))
        self.assertEqual(len(errs), 1)
        self.assertIn("mismatch, expected already_applied", errs[0])
        errs, _ = self.deep(self.file(upstream(merge_commit=self.commits["post"], merge_state="applied")))
        self.assertIn("already_applied, expected applied", errs[0])

    def test_authored_against_with_kind(self):
        # At "quoted" the security op is already applied and the compat op is ready: read as Galaxy reads the file's
        # units (file_unit), the whole file is applied, and so is the compat unit alone.
        quoted = self.commits["quoted"]
        errs, record = self.deep(mixed([authored(commit=quoted)]))
        self.assertEqual(errs, [])
        self.assertEqual(record[0]["found"], "applied")
        errs, record = self.deep(mixed([authored(commit=quoted, kind="compat")]))
        self.assertEqual(errs, [])
        self.assertEqual(record[0]["kind"], "compat")
        errs, _ = self.deep(mixed([authored(commit=quoted, kind="security")]))
        self.assertIn("[security]: already_applied, expected applied", errs[0])
        # At "pre" both units apply, the compat one on the result of the security one.
        errs, _ = self.deep(mixed([authored(commit=self.commits["pre"], kind=k) for k in ("security", "compat")]))
        self.assertEqual(errs, [])

    def test_upstream_kind_in_mixed_file(self):
        data = mixed([authored(commit=self.commits["pre"], kind=k) for k in ("security", "compat")])
        data["upstream"] = [upstream(kind="compat", merge_commit=self.commits["post"])]
        errs, record = self.deep(data)
        self.assertEqual(errs, [])
        self.assertEqual(record[-1]["kind"], "compat")

    def test_upstream_without_kind_in_mixed_file(self):
        # At "post" the compat unit reads already_applied and the security op is ready: an entry without kind is judged
        # on the whole file, Galaxy's units combined (file_unit), which reads applied.
        data = mixed([authored(commit=self.commits["pre"], kind=k) for k in ("security", "compat")])
        data["upstream"] = [upstream(merge_commit=self.commits["post"], merge_state="applied")]
        errs, record = self.deep(data)
        self.assertEqual(errs, [])
        self.assertEqual((record[-1]["expected"], record[-1]["found"]), ("applied", "applied"))
        self.assertNotIn("kind", record[-1])
        data["upstream"] = [upstream(merge_commit=self.commits["post"])]
        errs, _ = self.deep(data)
        self.assertIn("applied, expected already_applied", errs[0])

    def test_a_removals_path_selects_only_old_where_authored(self):
        # deep lint's rule for remove_element ops (removal_problems; tests/test_shared_cases.py has its cases): Galaxy
        # reads a removal whose path selects nothing as already applied; lint names the misspelt path at the op's path
        validator = '<validator type="regex">^[A-Za-z0-9_.-]+$</validator>'  # (V_GUARDED's)
        content = [authored(commit=self.commits["guarded"], path="tools/v/v.xml")]

        def removal(path):
            op = {"remove_element": {"path": path, "old": validator, "occurrences": 1}}
            return patch(ops=[op], provenance={"authored_against": content})

        errs, record = self.deep(removal("inputs/param/validator"))
        self.assertEqual(errs, [])
        self.assertEqual(record[0]["found"], "applied")
        errs, _ = self.deep(removal("inputs/param/valdator"))
        where = f"example/tools {self.commits['guarded'][:11]} (tools/v/v.xml)"
        nothing = "it selects nothing (Galaxy reads that as already applied)"
        self.assertEqual(
            errs,
            [
                f"{where}: ops[0].remove_element.path: {checker.REMOVAL_PATH}: {nothing}",
                f"{where}: already_applied, expected applied",
            ],
        )

    # ---- checks ----

    def checked(self, *checks, at="pre", ups=()):
        """A security file authored against the content at, with the given checks and upstream entries."""
        return security(
            *checks, upstream=list(ups), provenance={"authored_against": [authored(commit=self.commits[at])]}
        )

    def test_checks_pass(self):
        # unquoted $input at "pre", quoted in the patched tool and at the upstream merge "quoted"
        fixed = upstream(merge_commit=self.commits["quoted"])
        errs, record = self.deep(self.checked(check(), ups=[fixed]))
        self.assertEqual(errs, [])
        self.assertEqual([r["found"] for r in record], ["applied", "already_applied"])

    def test_check_must_match_the_authored_content(self):
        errs, _ = self.deep(self.checked(check(), check(pattern="nothing here")))
        self.assertEqual(
            errs,
            [
                f"example/tools {self.commits['pre'][:11]} (tools/t/t.xml): check 1 doesn't match the"
                " content the file was written for"
            ],
        )

    def test_check_must_not_match_the_patched_tool(self):
        errs, _ = self.deep(self.checked(check(pattern=r"\$input\b")))
        self.assertEqual(
            errs,
            [f"example/tools {self.commits['pre'][:11]} (tools/t/t.xml): check 0 matches the patched tool: '$input'"],
        )

    def test_check_must_not_match_the_merge(self):
        # whatever the merge_state: a merge that leaves the hole fails its checks ("other" and "post" read applied)
        for at in ("other", "post"):
            fixed = upstream(merge_commit=self.commits[at], merge_state="applied")
            errs, _ = self.deep(self.checked(check(), ups=[fixed]))
            where = f"example/tools#7 merge {self.commits[at][:11]} (tools/t/t.xml)"
            self.assertEqual(errs, [f"{where}: check 0 matches the merged content: '$input'"])
        # a merge that closed the hole some other way passes them (here the hole is linking the unquoted input)
        fixed = upstream(merge_commit=self.commits["other"], merge_state="applied")
        errs, _ = self.deep(self.checked(check(pattern=r"ln -s \$input\b"), ups=[fixed]))
        self.assertEqual(errs, [])

    def guarded(self, *checks, at="unguarded", ups=()):
        """A security file adding the validator, authored against the made-up tool's content at."""
        authored_v = authored(commit=self.commits[at], path="tools/v/v.xml")
        return security(*checks, ops=[V_OP], upstream=list(ups), provenance={"authored_against": [authored_v]})

    def v_where(self, at):
        return f"example/tools {self.commits[at][:11]} (tools/v/v.xml)"

    def test_present_checks_pass(self):
        fixed = upstream(merge_commit=self.commits["guarded"])
        checks = (
            present("inputs/param[@name='sample_name']/validator", V_PATTERN),
            present("inputs/param[@name='sample_name']/validator"),
            present("validator", V_PATTERN, within="inputs/param[@type='text']"),
        )
        errs, record = self.deep(self.guarded(*checks, ups=[fixed]))
        self.assertEqual(errs, [])
        self.assertEqual([r["found"] for r in record], ["applied", "already_applied"])

    def test_present_check_must_fail_on_the_authored_content(self):
        errs, _ = self.deep(self.guarded(present("inputs/param/validator", V_PATTERN), at="guarded"))
        self.assertIn(
            f"{self.v_where('guarded')}: check 0 already finds its guard in the content the file was written for:"
            " '^[A-Za-z0-9_.-]+$'",
            errs,
        )

    def test_present_check_must_pass_on_the_patched_tool(self):
        errs, _ = self.deep(self.guarded(present("inputs/param/sanitizer[1]")))
        self.assertEqual(errs, [f"{self.v_where('unguarded')}: check 0 doesn't find its guard in the patched tool"])
        errs, _ = self.deep(self.guarded(present("sanitizer[1]", within="inputs/param")))
        self.assertEqual(
            errs,
            [
                f"{self.v_where('unguarded')}: check 0 doesn't find its guard in the patched tool"
                ' under /tool/inputs/param <param name="sample_name" type="text">'
            ],
        )

    def test_present_check_must_pass_at_the_merge(self):
        # An upstream validator that lets anything through fails a whole-value, end-anchored pattern, whatever the
        # merge_state; a loose pattern would let it pass.
        lax = upstream(merge_commit=self.commits["lax"], merge_state="mismatch")
        errs, _ = self.deep(self.guarded(present("inputs/param/validator", V_PATTERN), ups=[lax]))
        where = f"example/tools#7 merge {self.commits['lax'][:11]} (tools/v/v.xml)"
        self.assertEqual(errs, [f"{where}: check 0 doesn't find its guard in the merged content"])
        errs, _ = self.deep(self.guarded(present("inputs/param/validator", r"^\^\[[^\]]*\][+*]\$$"), ups=[lax]))
        self.assertEqual(errs, [])

    # ---- absent checks without a pattern ----

    def sanitized(self, *checks, ops=(S_OP,), at="unguarded", ups=()):
        """A security file adding (or switching on) the sanitizer, authored against the made-up tool's content at."""
        authored_v = authored(commit=self.commits[at], path="tools/v/v.xml")
        return security(*checks, ops=list(ops), upstream=list(ups), provenance={"authored_against": [authored_v]})

    def test_absent_without_pattern_may_pass_on_the_authored_content(self):
        # it guards the sanitizer the op adds, which the authored content lacks; the present check finds the hole
        fixed = upstream(merge_commit=self.commits["sanitized"])
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard(f"{S_PATH}[@sanitize]"), ups=[fixed]))
        self.assertEqual(errs, [])

    def test_absent_without_pattern_as_the_hole_check(self):
        # the authored content switches the sanitizer off and the op switches it on: the check fails there, and passes
        # on the patched tool
        errs, _ = self.deep(self.sanitized(guard(f"{S_PATH}[@sanitize]"), ops=[S_ON_OP], at="sanitizer_off"))
        self.assertEqual(errs, [])

    def test_some_check_must_fail_on_the_authored_content(self):
        errs, _ = self.deep(self.sanitized(guard(f"{S_PATH}[@sanitize]")))
        self.assertEqual(
            errs,
            [
                f"{self.v_where('unguarded')}: no check fails on the content the file was written for: absent checks"
                " without a pattern may pass there, so the file needs a check that finds the hole"
            ],
        )
        # a check that proves the hole and passes there is reported on its own (the op reads already_applied there)
        errs, _ = self.deep(self.sanitized(guard(f"{S_PATH}[@sanitize]"), present(S_FIRST), at="sanitized"))
        where = self.v_where("sanitized")
        self.assertEqual(
            errs,
            [
                f"{where}: already_applied, expected applied",
                f"{where}: check 1 already finds its guard in the content the file was written for:"
                " '/tool/inputs/param/sanitizer <sanitizer invalid_char=\"\">'",
            ],
        )

    def unproved(self, i, why):
        return (
            f"{self.v_where('unguarded')}: check {i} passes on the content the file was written for and can't be proved"
            f" to fail: {why}"
        )

    def test_guard_must_be_proved_able_to_fail(self):
        # a misspelt parameter name, or attribute in its predicate: the guard selects nothing anywhere, and no switch
        # set on what the rest of its path selects can make it fail
        for typo in ("inputs//param[@name='sample_nmae']/sanitizer", "inputs//param[@nmae='sample_name']/sanitizer"):
            errs, _ = self.deep(self.sanitized(present(S_FIRST), guard(f"{typo}[@sanitize]")))
            why = f"{typo} selects no element in the patched tool, and isn't a single step under the tool"
            self.assertEqual(errs, [self.unproved(1, why)])
        # a path that doesn't end in an attribute test
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard(f"{S_PATH}/valid")))
        why = "its path doesn't end in an attribute test, such as [@sanitize] or [@sanitize='False']"
        self.assertEqual(errs, [self.unproved(1, why)])
        # the switch set to the value it tests for
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard(f"{S_PATH}[@sanitize='false']")))
        self.assertEqual(errs, [])

    def test_tool_wide_guard(self):
        # the patched tool has no <options>: adding <options sanitize="False"/> under the tool makes the check fail
        tool_wide = guard("options[@sanitize]", reason="The tool's parameter sanitizing can be switched off.")
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard(f"{S_PATH}[@sanitize]"), tool_wide))
        self.assertEqual(errs, [])
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard("./options[@sanitize='0']")))
        self.assertEqual(errs, [])
        # an added <options> can't meet the step's other predicate, and a deeper step can't be added at all
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard("options[@mode='x'][@sanitize]")))
        why = 'it still passes with <options sanitize="False"/> added under the tool'
        self.assertEqual(errs, [self.unproved(1, why)])
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard("inputs/options[@sanitize]")))
        why = "inputs/options selects no element in the patched tool, and isn't a single step under the tool"
        self.assertEqual(errs, [self.unproved(1, why)])

    def test_absent_without_pattern_must_pass_on_the_patched_tool(self):
        off_op = {"replace_element": {**S_OP["replace_element"], "new": S_OFF}}
        errs, _ = self.deep(self.sanitized(present(S_FIRST), guard(f"{S_PATH}[@sanitize]"), ops=[off_op]))
        self.assertEqual(
            errs,
            [
                f"{self.v_where('unguarded')}: check 1 selects an element in the patched tool:"
                ' /tool/inputs/param/sanitizer <sanitizer sanitize="False" invalid_char="">'
            ],
        )

    def test_absent_without_pattern_must_pass_at_the_merge(self):
        off = upstream(merge_commit=self.commits["sanitizer_off"], merge_state="mismatch")
        checks = (present(S_FIRST), guard(f"{S_PATH}[@sanitize]"))
        errs, _ = self.deep(self.sanitized(*checks, ups=[off]))
        where = f"example/tools#7 merge {self.commits['sanitizer_off'][:11]} (tools/v/v.xml)"
        shown = '/tool/inputs/param/sanitizer <sanitizer sanitize="False" invalid_char="">'
        self.assertEqual(errs, [f"{where}: check 1 selects an element in the merged content: {shown}"])
        errs, _ = self.deep(self.opened(self.sanitized(*checks, ups=[off]), 1))
        self.assertEqual(errs, [])
        fixed = upstream(merge_commit=self.commits["sanitized"])
        errs, _ = self.deep(self.opened(self.sanitized(*checks, ups=[fixed]), 1))
        where = f"example/tools#7 merge {self.commits['sanitized'][:11]} (tools/v/v.xml)"
        self.assertEqual(
            errs,
            [
                f"{where}: check 1 isn't open upstream any more (it selects no element in the merged content): drop it"
                " from open_upstream"
            ],
        )

    # ---- provenance.open_upstream ----

    def opened(self, data, *listed):
        data["provenance"]["open_upstream"] = list(listed)
        return data

    def test_open_upstream_check_fails_at_the_merge(self):
        # "other" reads $input unquoted: the merge leaves check 0's hole open, and closes check 1's ("ln -s")
        other = upstream(merge_commit=self.commits["other"], merge_state="applied")
        checks = (check(), check(pattern=r"ln -s \$input\b"))
        where = f"example/tools#7 merge {self.commits['other'][:11]} (tools/t/t.xml)"
        errs, _ = self.deep(self.checked(*checks, ups=[other]))
        self.assertEqual(errs, [f"{where}: check 0 matches the merged content: '$input'"])
        errs, _ = self.deep(self.opened(self.checked(*checks, ups=[other]), 0))
        self.assertEqual(errs, [])
        errs, _ = self.deep(self.opened(self.checked(*checks, ups=[other]), 0, 1))
        self.assertEqual(
            errs,
            [
                f"{where}: check 1 isn't open upstream any more (it doesn't match the merged content): drop it from"
                " open_upstream"
            ],
        )

    def test_open_upstream_check_still_proved_on_authored_and_patched(self):
        other = upstream(merge_commit=self.commits["other"], merge_state="applied")
        errs, _ = self.deep(self.opened(self.checked(check(pattern=r"\$input\b"), ups=[other]), 0))
        self.assertEqual(
            errs,
            [f"example/tools {self.commits['pre'][:11]} (tools/t/t.xml): check 0 matches the patched tool: '$input'"],
        )
        errs, _ = self.deep(self.opened(self.checked(check(pattern="nothing here"), ups=[other]), 0))
        self.assertIn("check 0 doesn't match the content the file was written for", errs[0])

    def test_open_upstream_present_check(self):
        # the lax upstream validator leaves the hole open; the guarded merge closes it
        check_v = present("inputs/param/validator", V_PATTERN)
        lax = upstream(merge_commit=self.commits["lax"], merge_state="mismatch")
        errs, _ = self.deep(self.opened(self.guarded(check_v, ups=[lax]), 0))
        self.assertEqual(errs, [])
        fixed = upstream(merge_commit=self.commits["guarded"])
        errs, _ = self.deep(self.opened(self.guarded(check_v, ups=[fixed]), 0))
        where = f"example/tools#7 merge {self.commits['guarded'][:11]} (tools/v/v.xml)"
        self.assertEqual(
            errs,
            [
                f"{where}: check 0 isn't open upstream any more (it finds its guard in the merged content): drop it"
                " from open_upstream"
            ],
        )

    def test_present_check_without_compat_ops(self):
        # a mixed file whose compat op adds the guard: the check passes only because the compat op ran
        security_op = {
            "kind": "security",
            "replace_text": {"path": "command", "old": "'$sample_name'", "new": "'${sample_name}'", "occurrences": 1},
        }
        data = patch(
            kind="mixed",
            ops=[security_op, {"kind": "compat", **V_OP}],
            checks=[present("inputs/param/validator", V_PATTERN)],
            provenance={"authored_against": [authored(commit=self.commits["unguarded"], path="tools/v/v.xml")]},
        )
        errs, _ = self.deep(data)
        self.assertEqual(
            errs,
            [f"{self.v_where('unguarded')}: check 0 doesn't find its guard in the patched tool without its compat ops"],
        )

    def test_checks_in_mixed_file(self):
        both = [authored(commit=self.commits["pre"], kind=k) for k in ("security", "compat")]
        data = mixed(both)
        data["checks"] = [check()]
        errs, _ = self.deep(data)
        self.assertEqual(errs, [])
        # "ln -s" is gone only once the compat unit runs after the security one, and a Galaxy below the compat ops'
        # needed_from loads the tool without it: a check passing only because a compat op ran is refused.
        data["checks"] = [check(), check(pattern="ln -s")]
        errs, _ = self.deep(data)
        where = f"example/tools {self.commits['pre'][:11]} (tools/t/t.xml) [security]"
        self.assertEqual(errs, [f"{where}: check 1 matches the patched tool without its compat ops: 'ln -s'"])
        data["checks"] = [check()]
        # Contents and merges of the compat unit aren't checked: at "quoted" and "post" the check doesn't match / does.
        data["provenance"]["authored_against"].append(authored(commit=self.commits["quoted"], kind="compat"))
        data["upstream"] = [upstream(kind="compat", merge_commit=self.commits["post"])]
        errs, _ = self.deep(data)
        self.assertEqual(errs, [])
        # An entry without kind is the whole file's, so it is checked.
        data["upstream"] = [upstream(merge_commit=self.commits["post"], merge_state="applied")]
        errs, _ = self.deep(data)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("check 0 matches the merged content: '$input'", errs[0])

    def test_report(self):
        text = patch_yaml.dump(self.file(upstream(merge_commit=self.commits["post"])))
        with tempfile.TemporaryDirectory() as root:
            write_collection(root, {KEY: text})
            out = os.path.join(root, "report.json")
            args = ["lint", root, "--deep", "--repo", f"example/tools={self.repo}", "--report", out]
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(checker.main(args), 0)
            self.assertIn("1 files, 0 with problems", stdout.getvalue())
            with open(out) as f:
                report = json.load(f)
        self.assertEqual(list(report), ["files"])
        entry = report["files"][os.path.join("patches", KEY)]
        self.assertEqual(entry["problems"], [])
        self.assertEqual(
            entry["evaluations"],
            [
                {
                    "role": "authored_against",
                    "repo": "example/tools",
                    "commit": self.commits["pre"],
                    "path": "tools/t/t.xml",
                    "expected": "applied",
                    "found": "applied",
                    "param_model": "same",
                    "touches_dependencies": False,
                },
                {
                    "role": "example/tools#7",
                    "repo": "example/tools",
                    "commit": self.commits["post"],
                    "path": "tools/t/t.xml",
                    "expected": "already_applied",
                    "found": "already_applied",
                },
            ],
        )

    def test_report_needs_deep(self):
        with self.assertRaisesRegex(SystemExit, "--report needs --deep"):
            checker.main(["lint", "--report", os.path.join(self.tmp.name, "report.json")])


if __name__ == "__main__":
    unittest.main()
