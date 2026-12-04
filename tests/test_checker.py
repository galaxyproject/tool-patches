"""Tests of the lint rules in tools/checker.py: upstream entries, provenance, header lines, layout, and deep lint on a
small git repository built for the test.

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
import patch_yaml  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"

BASE = {
    "format_version": 1,
    "kind": "compat",
    "needed_from": "26.1",
    "galaxy_change": [{"repo": "galaxyproject/galaxy", "pr": 25005}],
    "upstream": [],
    "reproducibility": "identical",
    "reproducibility_doc": "Jobs write the same bytes. Other jobs are unchanged.",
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


class StaticLintTest(unittest.TestCase):
    def assertClean(self, data):
        self.assertEqual(checker.lint_patch(data), [])

    def assertProblem(self, data, fragment):
        errs = checker.lint_patch(data)
        self.assertTrue(any(fragment in e for e in errs), f"no problem containing {fragment!r} in {errs}")

    def test_base_is_clean(self):
        self.assertClean(patch())

    # ---- upstream entries ----

    def test_merge_state_per_entry(self):
        self.assertClean(patch(upstream=[upstream(merge_state="applied"), upstream(pr=8, merge_state="mismatch")]))
        self.assertClean(patch(upstream=[upstream(), upstream(pr=8, merge_state="mismatch")]))

    def test_merge_state_values(self):
        self.assertProblem(patch(upstream=[upstream(merge_state="already_applied")]), "merge_state must be one of")
        self.assertProblem(patch(upstream=[upstream(merge_state="skipped")]), "merge_state must be one of")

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
        self.assertProblem(patch(upstream=[upstream(subset=True, dropped="")]), "dropped must be a non-empty string")
        self.assertProblem(patch(upstream=[upstream(subset=True, variant=" ")]), "variant must be a non-empty string")
        self.assertProblem(patch(upstream=[upstream(subset=True, dropped=["x"])]), "dropped must be a non-empty string")

    def test_unknown_upstream_key(self):
        self.assertProblem(patch(upstream=[upstream(state="applied")]), "upstream 0: needs")

    # ---- provenance ----

    def test_provenance_required(self):
        self.assertProblem(patch(provenance=None), "provenance is required")

    def test_authored_against_non_empty_list(self):
        self.assertProblem(patch(provenance={}), "authored_against must be a non-empty list")
        self.assertProblem(patch(provenance={"authored_against": []}), "authored_against must be a non-empty list")
        self.assertProblem(patch(provenance={"authored_against": [authored()], "origin": "x"}), "unknown key origin")

    def test_provenance_keys_are_strings(self):
        # YAML 1.1 reads an unquoted on: as True and 2026: as an int; Galaxy refuses non-string provenance keys.
        for key in (True, 2026):
            self.assertProblem(
                patch(provenance={"authored_against": [authored()], key: "x"}),
                f"provenance: key {key!r} must be a string; quote it",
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
            "provenance.authored_against 0: a Tool Shed content isn't used in this collection",
        )
        self.assertProblem(
            patch(provenance={"authored_against": [{"tool_shed": "0123456789ab", "repo": "a/b", "path": "t.xml"}]}),
            "needs",
        )

    def test_authored_against_without_kind(self):
        self.assertClean(patch(provenance={"authored_against": [authored()]}))

    def test_authored_against_kind_only_in_mixed_file(self):
        self.assertProblem(
            patch(provenance={"authored_against": [authored(kind="compat")]}), "kind is only for a mixed file"
        )
        errs = checker.lint_patch(mixed([authored(kind="compat"), authored(kind="security")]))
        self.assertFalse([e for e in errs if "authored_against" in e], errs)

    def test_authored_against_kind_values(self):
        self.assertProblem(mixed([authored(kind="mixed")]), "provenance.authored_against 0: kind must be one of")
        self.assertProblem(mixed([authored(kind="python2to3")]), "the file has no python2to3 ops")


def write_collection(root, files):
    """A collection at root with files {key path under patches/: text} and a current collection.yml."""
    for rel, text in files.items():
        path = os.path.join(root, "patches", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    with open(os.path.join(root, "collection.yml"), "w") as f:
        f.write('name: example/patches\nversion: "2026.12.04"\nformat_version: 1\n')
        f.write(f"digest: {checker.collection_digest(root)}\n")


KEY = "example/tools/t/1.0.yml"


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
        self.assertTrue(any("upstream 0: keys" in e for e in patch_yaml.layout_problems(swapped)))
        text = patch_yaml.dump(patch(upstream=[upstream(kind="compat")]))
        self.assertIn("- kind: compat\n  repo: example/tools\n", text)
        self.assertEqual(patch_yaml.layout_problems(text), [])
        swapped = text.replace("- kind: compat\n  repo: example/tools\n", "- repo: example/tools\n  kind: compat\n")
        self.assertTrue(any("upstream 0: keys" in e for e in patch_yaml.layout_problems(swapped)))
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
        self.assertTrue(any("authored_against 0: keys" in e for e in patch_yaml.layout_problems(swapped)))


TOOL = """<tool id="t" name="t" version="1.0">
    <command>ln -s {input} x.txt &amp;&amp; wc -l x.txt</command>
    <inputs><param name="input" type="data" format="txt"/></inputs>
    <outputs><data name="out" format="txt" from_work_dir="x.txt"/></outputs>
</tool>
"""


class DeepLintTest(unittest.TestCase):
    """Deep lint on a git repository with the tool at three commits: before the fix, with it, and fixed differently."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = os.path.join(cls.tmp.name, "tools")
        os.makedirs(os.path.join(cls.repo, "tools", "t"))
        git = ["git", "-C", cls.repo, "-c", "user.name=test", "-c", "user.email=test@example.org"]
        subprocess.run([*git, "init", "-q"], check=True)
        cls.commits = {}
        for name, command in (
            ("pre", "ln -s $input"),  # before the fix (and before quoting)
            ("post", "cp $input"),  # the compat fix applied
            ("other", "cat $input >"),  # upstream fixed it another way
            ("quoted", "ln -s '$input'"),  # only the security fix applied
        ):
            with open(os.path.join(cls.repo, "tools", "t", "t.xml"), "w") as f:
                f.write(TOOL.replace("ln -s {input}", command))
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
        # At "quoted" the security op is already applied and the compat op is ready: the whole file is a mismatch,
        # while the compat unit alone applies.
        quoted = self.commits["quoted"]
        errs, _ = self.deep(mixed([authored(commit=quoted)]))
        self.assertEqual(len(errs), 1)
        self.assertIn("mismatch, expected applied", errs[0])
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
        # At "post" the compat unit reads already_applied, but the whole file is a mismatch (the security op is ready,
        # the compat op's anchor isn't there): an entry without kind is judged on the whole file.
        data = mixed([authored(commit=self.commits["pre"], kind=k) for k in ("security", "compat")])
        data["upstream"] = [upstream(merge_commit=self.commits["post"], merge_state="mismatch")]
        errs, record = self.deep(data)
        self.assertEqual(errs, [])
        self.assertEqual((record[-1]["expected"], record[-1]["found"]), ("mismatch", "mismatch"))
        self.assertNotIn("kind", record[-1])
        data["upstream"] = [upstream(merge_commit=self.commits["post"])]
        errs, _ = self.deep(data)
        self.assertIn("mismatch, expected already_applied", errs[0])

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
                    "idempotent": True,
                    "unstable_selectors": [],
                    "param_model": "same",
                    "touches_requirements": False,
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
