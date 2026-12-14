"""Parity of Galaxy's tool patch package with this repository's tooling.

    python -I -B tests/test_galaxy_parity.py [--deep] [--messages]     (or: make parity) prints the report, then the test

Galaxy's package (tools/galaxy_patches.py: the installed galaxy.tool_util.patches, else the vendored copy) is the source
of truth for the patch format. This module runs it and our tooling (tools/checker.py, tools/engine.py) on the same
inputs and reports every difference, in four categories:

- format: Galaxy's PatchFile against lint_patch for each patch file under patches/ and each file the tests lint; each
  op (PatchOp against _lint_op) and each check (PatchCheck against _lint_checks) of those files, on its own;
- ops: for each file and content the tests evaluate (evaluate_file, which evaluates on Galaxy's package), the state of
  the unit deep lint judges (checker.file_unit: for a mixed file without kind, Galaxy's units combined), each unit's
  state, file ops and mismatch (units), the patched tree of Galaxy's engine (plan_units, evaluate_unit) against the
  tooling's, and the tree loaded with every unit applied; each undoes_earlier_unit mismatch of every unit (undo:
  Galaxy's UnitMismatch fields, the earlier op numbered in the file by plain index arithmetic, against lint's JSON;
  tests/test_shared_cases.py's mixed files make sure there are some); and each op's reach into requirements, lint's
  rule (which reads the tree) against Galaxy's (the op);
- checks: each check on each content the tests evaluate it on (checker.check_outcome), and each file's checks on the
  content it was written for and on the tree loaded from it, Galaxy's check_passes against the tooling's;
- selectors: each selector the tests and the patch files lint, and a fuzz set, Galaxy's selector validation against
  _lint_selector (verdict and message);

and the collection: Galaxy's PatchCollection over this repository against lint's keys, and Galaxy's digest against
Galaxy's formula computed here from the files and against lint's digest.

The tests' inputs are captured by running tests/test_checker.py with the functions that take them wrapped. With --deep,
each patch file's deep lint is captured as well: its ops and checks on the contents it was written for and at its
upstream merges. make parity passes --deep when content clones are there, as deep lint finds them: $TOOL_PATCHES_CLONES
when it is set, else .clones/. A deep run fails when deep lint can't find a content (the clones are short of a
repository or a commit) or adds no input; without --deep the report says the deep part was skipped.

Since evaluation moved onto Galaxy's package (evaluate_patch_file, evaluate_check, key_for_path), the categories in
WIRING test wiring only: which unit, on which tree, needed_from gating, the units chained, a file's op numbers,
file_unit's reading, which key; both sides run Galaxy's code, and the printed report marks them. ops: touches
requirements (lint's tree rule against Galaxy's static one) is still independent, as are format, selectors and the
digest. That a change to evaluation leaves the corpus results
alone is shown by the deep report diff instead, a Finish step of such a change: run `checker.py lint --deep --report
AFTER.json` (with the clones make lint-deep uses) and compare it, file by file and evaluation by evaluation, with the
report taken before the change; every field that changes is to be listed as intended.

Lint's rules that are this collection's own policy (POLICY, each a specific message) aren't format differences. Where
both refuse an input, they agree only when Galaxy's first error is among lint's messages; otherwise that is a difference
too. Every difference is compared against ALLOWED: one that isn't listed fails the test, and so does a listed one that no
longer occurs (in a category that ran), and a POLICY entry that no lint message matched, so the lists only shrink.
"""

import contextlib
import copy
import functools
import hashlib
import io
import itertools
import json
import logging
import os
import random
import re
import sys
import unittest
from collections import Counter, defaultdict
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import test_checker  # noqa: E402
import test_shared_cases  # noqa: E402
import yaml  # noqa: E402
from lxml import etree  # noqa: E402
from pydantic import ValidationError  # noqa: E402

import checker  # noqa: E402
import engine  # noqa: E402
import galaxy_patches  # noqa: E402
import spec  # noqa: E402

G = galaxy_patches
DEEP = False  # set by --deep
FUZZ_SEED = 25233
FUZZ_SIZE = 20000

# ---- what isn't a difference ------------------------------------------------------------------

# Lint messages that are this collection's own policy, which Galaxy leaves to the collection's lint by design: the format
# comparison leaves them out of lint's verdict. Each entry is one message, as a regular expression that must match the
# whole of it after normalize() (quoted values '…', indexes N); an entry no lint message matches fails the test.
# {pattern: reason}
_COMPAT_ONLY = "this collection takes compat files only"
_UPSTREAM = "Galaxy reads upstream entries as metadata and leaves out one that fails validation; lint is strict"
_GALAXY_CHANGE = (
    "galaxy_change is metadata to Galaxy (optional; an entry that fails validation is left out); lint requires it"
)
_PROVENANCE = "provenance is the collection's own metadata (deep lint's inputs), which Galaxy doesn't read"
_REPRODUCIBILITY = "reproducibility_reason is metadata Galaxy leaves out when it fails validation"
POLICY = {
    r"kind must be one of \('…',\) in this collection": _COMPAT_ONLY,
    r"op N: kind must be compat in this collection": _COMPAT_ONLY,
    r"upstream N: kind must be compat in this collection": _COMPAT_ONLY,
    r"upstream N: needs \['…', '…', '…'\], and optionally \['…', '…', '…', '…', '…'\]": _UPSTREAM,
    r"upstream N: merge_state must be one of \('…', '…'\) \(absent means already_applied\)": _UPSTREAM,
    r"upstream N: subset is written only as subset: true": _UPSTREAM,
    r"upstream N: subset: true needs dropped \(what the patch leaves out, and why\) or variant": _UPSTREAM,
    r"upstream N: dropped must be a non-empty string": _UPSTREAM,
    r"upstream N: dropped only go with subset: true": _UPSTREAM,
    r"upstream N: variant must be a non-empty string": _UPSTREAM,
    r"upstream N: variant only go with subset: true": _UPSTREAM,
    r"needed_from is required": "a compat file names the Galaxy series it is needed from; " + _COMPAT_ONLY,
    r"galaxy_change is required": _GALAXY_CHANGE,
    r"galaxy_change N: needs repo and exactly one of \('…', '…'\)": _GALAXY_CHANGE,
    r"provenance is required": _PROVENANCE,
    r"provenance: unknown key \w+": _PROVENANCE,
    r"provenance: key \w+ must be a string; quote it": _PROVENANCE,
    r"provenance\.authored_against must be a non-empty list": _PROVENANCE,
    r"provenance\.authored_against N: needs \['…', '…', '…'\] \(a git commit\) or \['…', '…'\] \(a Tool Shed changeset\),"
    r" and optionally kind": _PROVENANCE,
    r"provenance\.authored_against N: a Tool Shed content isn't used in this collection, whose contents are git commits"
    r" of content repositories \(repo, commit, path\)": _PROVENANCE,
    r"provenance\.authored_against N: commit must be the full sha, 40 lowercase hex digits": _PROVENANCE,
    r"provenance\.authored_against N: repo must be owner/name": _PROVENANCE,
    r"provenance\.authored_against N: path must be relative to the repository root, without '…'": _PROVENANCE,
    r"provenance\.authored_against N: listed twice": _PROVENANCE,
    r"provenance\.authored_against N: kind must be one of \('…', '…', '…'\)": _PROVENANCE,
    r"provenance\.authored_against N: kind is only for a mixed file; here the content is checked for the whole file": (
        _PROVENANCE
    ),
    r"provenance\.authored_against N: the file has no python2to3 ops": _PROVENANCE,
    r"provenance\.open_upstream must be a non-empty list of check indexes": _PROVENANCE,
    r"provenance\.open_upstream is only for a file with checks": _PROVENANCE,
    r"provenance\.open_upstream: indexes must be distinct and in ascending order": _PROVENANCE,
    r"provenance\.open_upstream: no check (N|-\d+) \(the file has \d+\)": _PROVENANCE,
    r"provenance\.open_upstream needs an upstream entry without kind or with kind: security \(the merge that leaves the"
    r" hole open\)": _PROVENANCE,
    r"reproducibility_reason must be a non-empty string": _REPRODUCIBILITY,
    r"reproducibility below the proposed '…' needs reproducibility_reason": (
        "Galaxy dropped the rule with its lenient loading (#25233 af8296f0c45); lint carries it"
    ),
    r"checks need an authored_against content without kind or with kind: security to be evaluated on": (
        "deep lint needs a content to evaluate the checks on"
    ),
    r"check N: a param's first <sanitizer> is the only one Galaxy reads: write sanitizer\[1\] \(first predicate\) in"
    r" (path|within)": "authoring rule: a present check reads the sanitizer Galaxy reads",
}
POLICY_HITS: Counter = Counter()  # pattern -> lint messages it matched


# Known differences, by category and signature (the report prints each signature with examples): each is to be
# resolved in a later phase, after which its entry goes. {(category, signature): reason}
_LXML_ERROR = "lint adds lxml's error to Galaxy's message invalid selector '…'"
_IDENTITY = (
    "messages differ: galaxy selector '…' targets a root identity attribute"
    " / lint the selector targets a tool identity attribute"
)
ALLOWED = {
    # Galaxy's reason is any non-empty string; lint also refuses white space only and the placeholder TODO.
    ("format: checks", "lint refuses, galaxy accepts: check N: reason must be a non-empty string"): (
        "lint refuses a blank or TODO reason, Galaxy only an empty one"
    ),
    ("format: files", "lint refuses, galaxy accepts: check N: reason must be a non-empty string"): (
        "lint refuses a blank or TODO reason, Galaxy only an empty one"
    ),
    # Same verdicts; the wording of two selector messages differs.
    ("selectors: repository", _LXML_ERROR): "lint appends lxml's error to 'invalid selector …'; Galaxy doesn't",
    ("selectors: fuzz", _LXML_ERROR): "lint appends lxml's error to 'invalid selector …'; Galaxy doesn't",
    ("selectors: repository", _IDENTITY): "the identity attribute message is worded differently",
    ("selectors: fuzz", _IDENTITY): "the identity attribute message is worded differently",
}

# Both refuse, but Galaxy's first error isn't among lint's messages: (categories, Galaxy's message as the signature
# writes it, lint's first message, reason). Most are the same rule worded differently; the reason says where not.
_FILES_CHECKS = ("format: files", "format: checks")
_PYDANTIC = "Galaxy's message is pydantic's for the field; lint words its own"
_FIELDS = "Galaxy names the first missing or extra field (pydantic); lint lists the fields a check takes"
_FIELDS_3 = "fields must be ['…', '…', '…'] (pattern optional)"
_FIELDS_4 = "fields must be ['…', '…', '…', '…'] (within and pattern optional)"
_CHECKS_ON = "checks: only a security file with ops, or a mixed file with security ops, may carry checks; this is a"
_WORDED = (
    (_FILES_CHECKS, "<check>.flags: Extra inputs are not permitted", _FIELDS_3, _FIELDS),
    (_FILES_CHECKS, "<check>.flags: Extra inputs are not permitted", _FIELDS_4, _FIELDS),
    (_FILES_CHECKS, "<check>.path: Field required", _FIELDS_3, _FIELDS),
    (_FILES_CHECKS, "<check>.path: Field required", _FIELDS_4, _FIELDS),
    (_FILES_CHECKS, "<check>.reason: Field required", _FIELDS_3, _FIELDS),
    (_FILES_CHECKS, "<check>.reason: Field required", _FIELDS_4, _FIELDS),
    (_FILES_CHECKS, "a check needs exactly one of absent, present", _FIELDS_3, _FIELDS),
    (_FILES_CHECKS, "<check>.within: Extra inputs are not permitted", "within is only for present checks", _PYDANTIC),
    (_FILES_CHECKS, "<check>.path: Input should be a valid string", "path must be a string", _PYDANTIC),
    (_FILES_CHECKS, "<check>.pattern: Input should be a valid string", "pattern must be a string", _PYDANTIC),
    (_FILES_CHECKS, "<check>.reason: Input should be a valid string", "reason must be a string", _PYDANTIC),
    (_FILES_CHECKS, "<check>.within: Input should be a valid string", "within must be a string", _PYDANTIC),
    (_FILES_CHECKS, "<check>.pattern: String should have at least 1 character", "pattern must be non-empty", _PYDANTIC),
    (
        _FILES_CHECKS,
        "<check>.reason: String should have at least 1 character",
        "reason must be a non-empty string",
        _PYDANTIC,
    ),
    (
        _FILES_CHECKS,
        "<check>.within: String should have at least 1 character",
        "within must be a non-empty selector",
        _PYDANTIC,
    ),
    (
        _FILES_CHECKS,
        "exists: Extra inputs are not permitted",
        "unknown check exists; the check types are ['…', '…']",
        _PYDANTIC + " (an unknown check type)",
    ),
    (
        _FILES_CHECKS,
        "kind: Extra inputs are not permitted",
        "a check must be a single check-type key: {'…': {'…': '…', '…': '…', '…': '…'}, '…': '…'}; the check types"
        " are ['…', '…']",
        _PYDANTIC + " (a second key beside the check type)",
    ),
    (
        _FILES_CHECKS,
        "Input should be a valid dictionary or instance of PatchCheck",
        "a check must be a single check-type key: '…'; the check types are ['…', '…']",
        _PYDANTIC + " (a check that isn't a mapping)",
    ),
    (
        _FILES_CHECKS,
        "<check>: pattern '…' doesn't compile: missing ), unterminated subpattern at position 0",
        "pattern doesn't compile: missing ), unterminated subpattern at position 0",
        "Galaxy quotes the pattern in its message; lint doesn't",
    ),
    (
        _FILES_CHECKS,
        "<check>: selector '…' targets a root identity attribute",
        "the selector targets a tool identity attribute",
        "the identity attribute message is worded differently",
    ),
    (
        _FILES_CHECKS,
        "<check>: whitespace outside a quoted value in selector '…'",
        "within must be a non-empty selector",
        "a within of white space only: Galaxy's selector rule refuses the white space, lint reads it as empty",
    ),
    (
        ("format: files", "format: ops"),
        "<op>: position must be first, last, before:<path> or after:<path>, not '…'",
        "position must be first, last, before:<child path> or after:<child path>",
        "Galaxy quotes the position it refuses; lint says the anchor is a child path",
    ),
    (
        ("format: files",),
        "a patch file needs ops, an advisory or both",
        "ops is required",
        "this collection has no advisory-only files, so lint wants ops",
    ),
    (
        ("format: files",),
        "checks are only for a security file with ops or a mixed file with security ops, not a compat file",
        _CHECKS_ON + " compat file",
        "the same rule, worded differently",
    ),
    (
        ("format: files",),
        "checks are only for a security file with ops or a mixed file with security ops, not a python2to3 file",
        _CHECKS_ON + " python2to3 file",
        "the same rule, worded differently",
    ),
    (
        ("format: files",),
        "checks: Input should be a valid list",
        "checks must be a non-empty list",
        _PYDANTIC,
    ),
    (
        ("format: files",),
        "checks: List should have at least 1 item after validation, not 0",
        "checks must be a non-empty list",
        _PYDANTIC,
    ),
    (
        ("format: files",),
        "checks: Input should be a valid list",
        _CHECKS_ON + " compat file",
        "checks that aren't a list on a compat file: Galaxy reports the type first, lint the file's kind",
    ),
    (
        ("format: files",),
        "a mixed file needs ops of at least two kinds",
        _CHECKS_ON + " mixed file without security ops",
        "a mixed file of compat ops alone, with checks: Galaxy reports the single kind first, lint the checks (its"
        " rules for mixed files are POLICY: it takes compat files only)",
    ),
)
for _categories, _galaxy, _lint, _reason in _WORDED:
    for _category in _categories:
        ALLOWED[(_category, f"both refuse, worded differently: galaxy {_galaxy} / lint {_lint}")] = _reason
for _category in ("format: files", "format: checks", "format: ops"):
    ALLOWED[(_category, _LXML_ERROR)] = "lint appends lxml's error to 'invalid selector …'; Galaxy doesn't"

# Galaxy refuses what lint takes, a rule Galaxy's validation added after lint's (a check path '', a pattern on a check
# path that selects the root): Galaxy's message, with the location a file's refusal has ("format: files") and a check's
# alone ("format: checks").
_PHASE_3 = "phase 3: lint takes Galaxy's validation"
for _galaxy in (
    "absent: path must be non-empty (an ops selector such as command)",
    "absent: a pattern needs a path below the tool root, not '…'",
):
    ALLOWED[("format: files", f"galaxy refuses, lint accepts: checks.N.{_galaxy}")] = _PHASE_3
    ALLOWED[("format: checks", f"galaxy refuses, lint accepts: {_galaxy}")] = _PHASE_3


def is_policy(message):
    """Whether message is one of POLICY's (counting the hit)."""
    normalized = normalize(message)
    for pattern in POLICY:
        if re.fullmatch(pattern, normalized):
            POLICY_HITS[pattern] += 1
            return True
    return False


# ---- the inputs: captured from the tests ------------------------------------------------------


@dataclass
class Corpus:
    files: dict = field(default_factory=dict)  # key -> (item, data): files lint_patch is given
    evaluations: dict = field(default_factory=dict)  # key -> (item, data, root, kind, galaxy_series): evaluate_file
    check_runs: dict = field(default_factory=dict)  # key -> (item, root, check): checker.check_outcome
    selectors: dict = field(default_factory=dict)  # selector -> item: _lint_selector
    tests_run: int = 0
    tests_failed: list = field(default_factory=list)
    deep: bool = False
    deep_files: int = 0  # patch files deep lint ran on
    deep_added: Counter = field(default_factory=Counter)  # evaluations and check evaluations deep lint added
    deep_problems: int = 0  # deep lint's problem lines
    missing: list = field(default_factory=list)  # (file, problem): the contents deep lint couldn't find


def _key(*parts):
    try:
        return json.dumps(parts, sort_keys=True, default=str)
    except TypeError:  # keys of several types, such as True and "a"
        return repr(parts)


def _c14n(root):
    return etree.tostring(root, method="c14n").decode("utf-8", errors="replace")


class _Capture:
    """Wraps the functions that take the tests' inputs, recording each input once (with the first test that gave it)."""

    def __init__(self, corpus):
        self.corpus = corpus
        self.item = None
        self._n = Counter()

    def _id(self, what):
        self._n[(self.item, what)] += 1
        return f"{self.item} {what}{self._n[(self.item, what)]}"

    def file(self, data):
        self.corpus.files.setdefault(_key(data), (self._id("file"), copy.deepcopy(data)))

    def evaluation(self, data, root, kind, galaxy_series, tool_path=None):
        k = _key(data, _c14n(root), kind, galaxy_series, tool_path)
        if k not in self.corpus.evaluations:
            item = self._id("evaluation")
            evaluation = (item, copy.deepcopy(data), copy.deepcopy(root), kind, galaxy_series, tool_path)
            self.corpus.evaluations[k] = evaluation

    def check_run(self, root, check):
        k = _key(_c14n(root), check)
        if k not in self.corpus.check_runs:
            self.corpus.check_runs[k] = (self._id("check"), copy.deepcopy(root), copy.deepcopy(check))

    def selector(self, target):
        if isinstance(target, str):
            self.corpus.selectors.setdefault(target, self._id("selector"))

    @contextlib.contextmanager
    def wrapped(self):
        originals = {
            (checker, "lint_patch"): checker.lint_patch,
            (checker, "evaluate_file"): checker.evaluate_file,
            (checker, "_lint_selector"): checker._lint_selector,
            (checker, "check_outcome"): checker.check_outcome,
        }

        def lint_patch(data):
            self.file(data)
            return originals[(checker, "lint_patch")](data)

        def evaluate_file(data, root, tool_path=None, galaxy_series=None, with_model=True, kind=None):
            self.evaluation(data, root, kind, galaxy_series, tool_path)
            return originals[(checker, "evaluate_file")](data, root, tool_path, galaxy_series, with_model, kind)

        def lint_selector(where, target):
            self.selector(target)
            return originals[(checker, "_lint_selector")](where, target)

        def check_outcome(root, check):
            self.check_run(root, check)
            return originals[(checker, "check_outcome")](root, check)

        replacements = {
            (checker, "lint_patch"): lint_patch,
            (checker, "evaluate_file"): evaluate_file,
            (checker, "_lint_selector"): lint_selector,
            (checker, "check_outcome"): check_outcome,
        }
        for (module, name), fn in replacements.items():
            setattr(module, name, fn)
        try:
            yield
        finally:
            for (module, name), fn in originals.items():
                setattr(module, name, fn)


class _ItemResult(unittest.TestResult):
    def __init__(self, capture):
        super().__init__()
        self.capture = capture

    def startTest(self, test):
        self.capture.item = test.id().split(".", 1)[-1]
        super().startTest(test)


def _clones_dir():
    return os.environ.get("TOOL_PATCHES_CLONES") or os.path.join(ROOT, ".clones")


_NOT_FOUND = re.compile(r"^(?P<repo>[^ #]+)[ #].*: content not found: ")


def capture(deep=False):
    """The inputs tests/test_checker.py gives the tooling, plus every patch file of the repository (and, with deep, each
    file's deep lint on the contents it names, recording its problems and the contents it couldn't find)."""
    corpus = Corpus(deep=deep)
    cap = _Capture(corpus)
    with cap.wrapped(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = _ItemResult(cap)
        for module in (test_checker, test_shared_cases):
            unittest.TestLoader().loadTestsFromModule(module).run(result)
        corpus.tests_run = result.testsRun
        corpus.tests_failed = [t.id() for t, _ in result.failures + result.errors]
        before = Counter(evaluations=len(corpus.evaluations), check_runs=len(corpus.check_runs))
        contents = checker.Contents({}, _clones_dir()) if deep else None
        try:
            for path in checker.iter_patch_files(ROOT):
                cap.item = os.path.relpath(path, ROOT)
                with open(path, encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                if checker.lint_patch(data) or contents is None:
                    continue
                corpus.deep_files += 1
                try:
                    problems = checker.deep_lint(data, contents)
                finally:
                    contents.release()
                corpus.deep_problems += len(problems)
                corpus.missing += [(cap.item, p) for p in problems if _NOT_FOUND.match(p)]
        finally:
            if contents is not None:
                contents.tmp.cleanup()
        after = Counter(evaluations=len(corpus.evaluations), check_runs=len(corpus.check_runs))
        corpus.deep_added = after - before
    return corpus


def missing_by_repository(corpus):
    """'N contents of OWNER/NAME, ...' for the contents deep lint couldn't find."""
    counts = Counter(m.group("repo") for _, p in corpus.missing if (m := _NOT_FOUND.match(p)))
    return ", ".join(f"{n} of {repo}" for repo, n in sorted(counts.items()))


# ---- comparing --------------------------------------------------------------------------------


@dataclass
class Report:
    compared: Counter = field(default_factory=Counter)  # category -> inputs compared
    differences: dict = field(default_factory=lambda: defaultdict(list))  # (category, signature) -> [(item, detail)]
    notes: list = field(default_factory=list)
    refusals: dict = field(default_factory=lambda: defaultdict(list))  # category -> [(item, galaxy, lint)], both refuse
    corpus: Corpus | None = None

    def compare(self, category, item, signature=None, detail=""):
        self.compared[category] += 1
        if signature is not None:
            self.differences[(category, signature)].append((item, detail))

    def differ_count(self, category):
        return sum(len(v) for (c, _), v in self.differences.items() if c == category)


_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_INDEXED = re.compile(r"\b(op|check|upstream|galaxy_change|provenance\.authored_against) \d+\b")
_LOC_INDEX = re.compile(r"(?<=\.)\d+(?=\.|:|$)")


def normalize(message):
    """A message without what is particular to one input (quoted values, indexes), as a signature."""
    message = _QUOTED.sub("'…'", message)
    message = _INDEXED.sub(r"\1 N", message)
    return _LOC_INDEX.sub("N", message)


def galaxy_error(e):
    """The first error of a pydantic ValidationError, as '<location>: <message>'."""
    err = e.errors()[0]
    message = err["msg"].removeprefix("Value error, ")
    loc = ".".join(str(p) for p in err["loc"])
    return f"{loc}: {message}" if loc else message


def _galaxy_validate(model, data):
    """(object, None) or (None, Galaxy's first error)."""
    try:
        return model.model_validate(data), None
    except ValidationError as e:
        return None, galaxy_error(e)


def compare_format(report, corpus):
    ops, checks = {}, {}
    for item, data in corpus.files.values():  # the repository's patch files among them
        _, galaxy = _galaxy_validate(G.model.PatchFile, data) if isinstance(data, dict) else (None, "not a mapping")
        lint = [e for e in checker.lint_patch(data) if not is_policy(e)]
        _verdicts(report, "format: files", item, galaxy, lint)
        if not isinstance(data, dict):
            continue
        for op in data.get("ops") if isinstance(data.get("ops"), list) else ():
            ops.setdefault(_key(op), (item, op))
        for check in data.get("checks") if isinstance(data.get("checks"), list) else ():
            checks.setdefault(_key(check), (item, check))
    for _, _, check in corpus.check_runs.values():
        checks.setdefault(_key(check), ("checker.check_outcome", check))
    for item, op in ops.values():
        _, galaxy = _galaxy_validate(G.model.PatchOp, op)
        lint = [e for e in checker._lint_op(0, op) if not is_policy(e)]
        _verdicts(report, "format: ops", item, galaxy, lint)
    for item, check in checks.values():
        _, galaxy = _galaxy_validate(G.model.PatchCheck, check)
        alone = {"kind": spec.SECURITY, "ops": [test_checker.SECURITY_OP], "checks": [check]}
        lint = [e for e in checker._lint_checks(alone) if not is_policy(e)]
        _verdicts(report, "format: checks", item, galaxy, lint)


_GALAXY_WHERE = re.compile(r"^[\w.]+: ")  # galaxy_error's location
_LINT_WHERE = re.compile(r"^(?:op|check|upstream|galaxy_change|provenance\.authored_against) N(?: \w+)?: ")
_CONTAINER = re.compile(r"^(?:checks|ops)\.N(?:\.|: )")
_CHECK_TYPE = re.compile(r"^(?:absent|present)(?=[.:])")
_OP_TYPE = re.compile(r"^(?:replace_text|replace_element|add_element|remove_element)(?=[.:])")


def galaxy_message(galaxy):
    """Galaxy's first error without its location, normalized."""
    return normalize(_GALAXY_WHERE.sub("", galaxy))


def lint_message(message):
    """A lint message without the op, check or entry it names, normalized."""
    return _LINT_WHERE.sub("", normalize(message))


def refusal_signature(galaxy, lint):
    """None when Galaxy's first error is among lint's messages (both normalized, without where they point); else the
    difference's signature: lint adding lxml's error to Galaxy's message, or both messages, Galaxy's location reduced to
    the field (no check or op index, the check or op type as <check> or <op>)."""
    theirs, ours = galaxy_message(galaxy), [lint_message(m) for m in lint]
    if theirs in ours:
        return None
    if any(m.startswith(f"{theirs}: ") for m in ours):
        return f"lint adds lxml's error to Galaxy's message {theirs}"
    where = _OP_TYPE.sub("<op>", _CHECK_TYPE.sub("<check>", _CONTAINER.sub("", normalize(galaxy))))
    return f"both refuse, worded differently: galaxy {where} / lint {ours[0]}"


def _verdicts(report, category, item, galaxy, lint):
    """Galaxy's verdict (its first error, or None) against lint's (its errors, POLICY left out). Where both refuse, they
    agree only when Galaxy's first error is among lint's messages."""
    if galaxy and lint:
        report.refusals[category].append((item, galaxy, lint))
        signature = refusal_signature(galaxy, lint)
        report.compare(category, item, signature, f"galaxy {galaxy!r}; lint {lint!r}" if signature else "")
    elif bool(galaxy) == bool(lint):
        report.compare(category, item)
    elif galaxy:
        report.compare(category, item, f"galaxy refuses, lint accepts: {normalize(galaxy)}", galaxy)
    else:
        report.compare(category, item, f"lint refuses, galaxy accepts: {normalize(lint[0])}", lint[0])


def galaxy_selector_error(path):
    """Galaxy's selector validation of path (an ops selector), or None."""
    try:
        G.model._check_selector(path, element_op=False)
    except ValueError as e:
        return str(e)
    return None


def lint_selector_error(path):
    errs = checker._lint_selector("s", path)
    return errs[0].removeprefix("s: ") if errs else None


_FUZZ_TOKENS = (
    *("inputs", "param", "command", "sanitizer", "valid", "x", "9x", "a-b", "a.b", "_a", "é", "a:b", "x!"),
    *("*", ".", "..", "/", "//", "@name", "@id", "@version", "@9x", "@a:b", "text()", "last()", "()"),
    *("[", "]", "[1]", "[-1]", "[last()]", "[last()-1]", "[@name='x']", '[@name="x y"]', "[@type!='x']"),
    *("[.='x']", "[valid]", "[@a]", "=", "!=", "!", "'", '"', " ", "\t", "{urn:x}", "{", "}", "(", ")", "|", ":"),
)


def fuzz_selectors(n=FUZZ_SIZE, seed=FUZZ_SEED):
    """n selectors made of 1 to 6 tokens of _FUZZ_TOKENS, the same ones for a seed."""
    rng = random.Random(seed)
    return ["".join(rng.choice(_FUZZ_TOKENS) for _ in range(rng.randint(1, 6))) for _ in range(n)]


def _selector_paths(data):
    """Every selector of a patch file: ops' paths, parents and position children, checks' paths and withins."""
    out = []
    for op in data.get("ops") or ():
        for kind in spec.OP_KINDS:
            body = op.get(kind) if isinstance(op, dict) else None
            if isinstance(body, dict):
                out += [body[k] for k in ("path", "parent") if isinstance(body.get(k), str)]
                position = body.get("position")
                if isinstance(position, str) and position.partition(":")[0] in ("before", "after"):
                    out.append(position.partition(":")[2])
    for check in data.get("checks") or ():
        for body in check.values() if isinstance(check, dict) else ():
            if isinstance(body, dict):
                out += [body[k] for k in ("within", "path") if isinstance(body.get(k), str)]
    return out


def compare_selectors(report, corpus):
    selectors = dict(corpus.selectors)
    for path in checker.iter_patch_files(ROOT):
        with open(path, encoding="utf-8") as f:
            for s in _selector_paths(yaml.safe_load(f)):
                selectors.setdefault(s, os.path.relpath(path, ROOT))
    runs = [("selectors: repository", selectors.items())]
    runs.append(("selectors: fuzz", ((s, f"fuzz {i}") for i, s in enumerate(fuzz_selectors()))))
    for category, items in runs:
        for path, item in items:
            try:
                galaxy = galaxy_selector_error(path)
            except Exception as e:  # noqa: BLE001
                galaxy = f"raises {type(e).__name__}"
            try:
                lint = lint_selector_error(path)
            except Exception as e:  # noqa: BLE001
                lint = f"raises {type(e).__name__}"
            detail = f"{path!r}: galaxy {galaxy!r}, lint {lint!r}"
            if galaxy == lint:
                report.compare(category, item)
            elif bool(galaxy) != bool(lint):
                side = f"galaxy refuses, lint accepts: {normalize(galaxy)}" if galaxy else None
                report.compare(category, item, side or f"lint refuses, galaxy accepts: {normalize(lint)}", detail)
            elif lint.startswith(f"{galaxy}: "):
                report.compare(
                    category, item, f"lint adds lxml's error to Galaxy's message {normalize(galaxy)}", detail
                )
            else:
                report.compare(
                    category, item, f"messages differ: galaxy {normalize(galaxy)} / lint {normalize(lint)}", detail
                )


# ---- ops and checks ---------------------------------------------------------------------------


def galaxy_units(data, galaxy_series):
    """[(kind, [op bodies], [their indexes in the file's ops])] in the order Galaxy applies them, without the ops gated
    out by needed_from: plan_units of the file when Galaxy's model takes it, else planned from its ops (each validated
    alone) the same way."""
    patch, _ = _galaxy_validate(G.model.PatchFile, data)
    if patch is not None:
        out = []
        for u in G.engine.plan_units(patch, galaxy_series):
            indexes = [i for op in u.ops for i, file_op in enumerate(patch.ops or []) if file_op is op]
            out.append((u.kind, [op.body for op in u.ops], indexes))
        return out
    ops = [G.model.PatchOp.model_validate(op) for op in data["ops"]]
    default = None if data.get("kind") == spec.MIXED else data.get("kind")
    units = []
    for kind in G.model.CHANGE_KINDS:
        of_kind = [i for i, op in enumerate(ops) if (op.kind or default) == kind]
        if of_kind:

            def needed(op, kind=kind):
                return (op.needed_from or data.get("needed_from")) if kind == spec.COMPAT else None

            active = [i for i in of_kind if G.engine.series_satisfied(needed(ops[i]), galaxy_series)]
            units.append((kind, [ops[i].body for i in active], active))
    return units


def combined_state(states):
    """A whole file's state from its units' states, as this test reads the rule checker.file_unit documents: skipped if
    every unit is, else mismatch if one is, else applied if one is, else already_applied."""
    states = [s for s in states if s != G.engine.SKIPPED]
    if not states:
        return G.engine.SKIPPED
    return next((s for s in (G.engine.MISMATCH, G.engine.APPLIED) if s in states), G.engine.ALREADY_APPLIED)


def mismatch_dict(result, indexes, kind=None, units=()):
    """A unit's mismatch (Galaxy's UnitMismatch) as lint reports one: reason, the op numbered in the file, counts; for
    undoes_earlier_unit the unit's kind and the earlier unit's kind and op, numbered in the file (units: galaxy_evaluate's
    units). Not the op that undid it, which Galaxy doesn't name (lint's comes from engine.undoing_op: compare_ops leaves
    it out)."""
    mismatch = result.mismatch if result is not None else None
    if mismatch is None:
        return None
    out = {"reason": str(mismatch.reason)}
    if mismatch.op_index is not None:
        out["op"] = indexes[mismatch.op_index]
    if mismatch.reason == G.MismatchReason.UNDOES_EARLIER_UNIT:
        earlier = next(u[5] for u in units if u[0] == mismatch.earlier_unit)
        out.update(unit=kind, earlier_unit=str(mismatch.earlier_unit), earlier_op=earlier[mismatch.earlier_op_index])
    if mismatch.matched_before is not None:
        out.update(matched_before=mismatch.matched_before, matched_after=mismatch.matched_after)
    return out


def galaxy_evaluate(data, root, galaxy_series, tool_path=None):
    """([(kind, state, input tree, UnitResult or None, op bodies, their file indexes)], loaded tree): the units as
    Galaxy's engine evaluates them, each on the tree the ones before leave and refused when it undoes one of them, and
    the tree Galaxy loads (without site policy; a script_sha256 guard that doesn't match, read in tool_path's directory,
    mismatches every unit), from the engine's own functions (plan_units, evaluate_unit with earlier_unit,
    check_script_guard) rather than evaluate_patch_file, which the tooling calls."""
    failure = None
    if data.get("script_sha256"):
        guard = G.ScriptGuard.model_validate(data["script_sha256"])
        failure = G.check_script_guard(
            guard, os.path.dirname(os.path.abspath(tool_path)) if tool_path else None
        ).failure
    tree = etree.ElementTree(copy.deepcopy(root))
    units = []
    earlier = []  # the units whose change the tree holds, which a later unit may not undo
    for kind, bodies, indexes in galaxy_units(data, galaxy_series):
        if not bodies:
            units.append((kind, G.engine.SKIPPED, tree, None, bodies, indexes))
            continue
        if failure is not None:
            mismatch = G.UnitMismatch(G.MismatchReason.SCRIPT_GUARD)
            units.append(
                (kind, G.engine.MISMATCH, tree, G.UnitResult(G.engine.MISMATCH, mismatch=mismatch), bodies, indexes)
            )
            continue
        result = G.engine.evaluate_unit(tree, bodies, earlier, every_rule=True)
        units.append((kind, result.state, tree, result, bodies, indexes))
        if result.state == G.engine.APPLIED:
            tree = result.tree
        if result.state in (G.engine.APPLIED, G.engine.ALREADY_APPLIED):
            earlier.append(G.engine.earlier_unit(kind, tree, bodies))
    return units, tree


def compare_undo(report, item, result, units, mine):
    """Each undoes_earlier_unit mismatch of a unit (result: Galaxy's UnitResult, every rule) against lint's (mine: the
    unit as evaluate_file's kinds give it, its mismatches): Galaxy's reason, earlier unit, the earlier op numbered in the
    file by index arithmetic on Galaxy's units (units: galaxy_evaluate's), and the counts, independently of
    checker.mismatch_entry. The op that undid it is lint's alone (engine.undoing_op; tests/test_shared_cases.py pins
    it)."""
    undo = str(G.MismatchReason.UNDOES_EARLIER_UNIT)
    theirs = []
    for m in result.mismatches if result is not None else ():
        if m.reason == G.MismatchReason.UNDOES_EARLIER_UNIT:
            earlier = next(indexes for kind, *_, indexes in units if kind == m.earlier_unit)
            theirs.append((undo, str(m.earlier_unit), earlier[m.earlier_op_index], m.matched_before, m.matched_after))
    ours = [
        (m["reason"], m.get("earlier_unit"), m.get("earlier_op"), m.get("matched_before"), m.get("matched_after"))
        for m in mine.get("mismatches") or ()
        if m["reason"] == undo
    ]
    if theirs or ours:
        report.compare("ops: undo", item, None if ours == theirs else f"undo: lint {ours} / galaxy {theirs}")


def _classify(fn, root, op):
    try:
        return str(fn(root, op)).lower()
    except Exception as e:  # noqa: BLE001
        return f"raises {type(e).__name__}"


def _passes(fn, root, check):
    try:
        return bool(fn(root, check))
    except Exception as e:  # noqa: BLE001
        return f"raises {type(e).__name__}"


def _check_shape(check):
    kind, body = engine.unpack_check(check)
    return (
        kind + ("" if body.get("pattern") is not None else " without pattern") + (" within" if "within" in body else "")
    )


def _canon(root):
    return G.xmlutil.canon(root)


def compare_ops(report, corpus):
    for item, data, root, kind, galaxy_series, tool_path in corpus.evaluations.values():
        try:
            units, loaded = galaxy_evaluate(data, root, galaxy_series, tool_path)
        except ValidationError as e:  # Galaxy can't evaluate what our tooling evaluates
            error = galaxy_error(e)
            report.compare("ops: state", item, f"not evaluated: Galaxy refuses an op: {normalize(error)}", error)
            continue
        mixed = data.get("kind") == spec.MIXED
        unit = [u for u in units if u[0] == kind] if mixed and kind is not None else units
        r = checker.evaluate_file(data, root, tool_path, galaxy_series, with_model=True, kind=kind)
        ours = r["state"]
        if len(unit) == 1:
            theirs, result = unit[0][1], unit[0][3]
        else:  # a mixed file evaluated whole: Galaxy's units combined, as file_unit documents the rule
            theirs, result = combined_state([u[1] for u in unit]), None
        what = f"kind {kind}" if kind else "whole file"
        if ours == theirs:
            report.compare("ops: state", item)
        else:
            shape = "mixed file, " + ("one unit" if kind else "whole") if mixed else "one unit"
            report.compare("ops: state", item, f"{shape}: lint {ours} / galaxy {theirs}", f"{what}: {r}")
        # each unit: the file ops it evaluated, and its mismatch (reason, op numbered in the file, counts)
        for unit_kind, state, _, unit_result, _, indexes in units:
            mine = r["kinds"].get(unit_kind, {})
            theirs_unit = {
                "state": state,
                "ops": indexes,
                "mismatch": mismatch_dict(unit_result, indexes, unit_kind, units),
            }
            ours_mismatch = mine.get("mismatch")
            if ours_mismatch and ours_mismatch["reason"] == str(G.MismatchReason.UNDOES_EARLIER_UNIT):
                ours_mismatch = {k: v for k, v in ours_mismatch.items() if k != "op"}
            ours_unit = {"state": mine.get("state"), "ops": mine.get("ops"), "mismatch": ours_mismatch}
            sig = None
            if ours_unit != theirs_unit:
                differs = ", ".join(k for k in ours_unit if ours_unit[k] != theirs_unit[k])
                sig = f"unit {differs}: lint {ours_unit} / galaxy {theirs_unit}"
            report.compare("ops: units", f"{item} {unit_kind}", sig, what)
            compare_undo(report, f"{item} {unit_kind}", unit_result, units, mine)
        # lint reads the tree (matched elements and their ancestors, and the fragments); Galaxy the op alone
        for unit_kind, _, tree, _, bodies, _ in unit:
            for i, body in enumerate(bodies):
                a = _classify(engine.touches_requirements, tree.getroot(), body)
                b = _classify(lambda _, body: G.model.op_touches_requirements(body), tree.getroot(), body)
                sig = None if a == b else f"{type(body).__name__}: lint {a} / galaxy {b}"
                report.compare("ops: touches requirements", f"{item} {unit_kind} op {i}", sig, what)
        patched = r.get("_patched")
        if patched is not None and result is not None and result.tree is not None:
            same = _canon(patched) == _canon(result.tree.getroot())
            report.compare("ops: patched tree", item, None if same else "canonical trees differ", what)
        if kind is None:
            ours_loaded = checker.loaded_root(data, root, galaxy_series)
            same = _canon(ours_loaded) == _canon(loaded.getroot())
            report.compare("ops: loaded tree", item, None if same else "canonical trees differ", what)
            if data.get("checks"):
                compare_file_checks(report, item, data, root, ours_loaded, loaded.getroot())


def compare_file_checks(report, item, data, root, ours_loaded, galaxy_loaded):
    for i, check in enumerate(data["checks"]):
        parsed, error = _galaxy_validate(G.model.PatchCheck, check)
        for role, ours_root, galaxy_root in (("authored", root, root), ("loaded", ours_loaded, galaxy_loaded)):
            if parsed is None:  # Galaxy can't evaluate what our tooling evaluates
                sig = f"not evaluated: Galaxy refuses the check: {normalize(error)}"
                report.compare(f"checks: file on {role} content", f"{item} check {i}", sig, error)
                continue
            a = _passes(lambda r, c: checker.check_outcome(r, c)[0], ours_root, check)
            b = _passes(G.checks.check_passes, galaxy_root, parsed)
            sig = None if a == b else f"{role}, {_check_shape(check)}: lint {a} / galaxy {b}"
            report.compare(f"checks: file on {role} content", f"{item} check {i}", sig)


def compare_checks(report, corpus):
    for item, root, check in corpus.check_runs.values():
        parsed, error = _galaxy_validate(G.model.PatchCheck, check)
        if parsed is None:  # Galaxy can't evaluate what our tooling evaluates
            sig = f"not evaluated: Galaxy refuses the check: {normalize(error)}"
            report.compare("checks: tests' evaluations", item, sig, error)
            continue
        a = _passes(lambda r, c: checker.check_outcome(r, c)[0], root, check)
        b = _passes(G.checks.check_passes, root, parsed)
        sig = None if a == b else f"{_check_shape(check)}: lint {a} / galaxy {b}"
        report.compare("checks: tests' evaluations", item, sig)


# ---- the collection ---------------------------------------------------------------------------


def compare_collection(report):
    """Galaxy's PatchCollection over this repository: every file loads, under the key lint reads from its path; and the
    digest (compare_digest)."""
    refusals = []

    class Collect(logging.Handler):
        def emit(self, record):
            refusals.append(record.getMessage())

    handler = Collect(logging.WARNING)
    G.collection.log.addHandler(handler)
    try:
        collection = G.collection.PatchCollection(ROOT)
        loaded = {rel: collection.load(rel) for rel in collection.paths()}
    finally:
        G.collection.log.removeHandler(handler)
    for path in checker.iter_patch_files(ROOT):
        rel = os.path.relpath(path, ROOT)
        key = checker.key_info(path, ROOT).key
        sig = None
        if key is None or collection.version_file(key) != rel:
            sig = "lint's key isn't Galaxy's"
        elif loaded.get(rel) is None:
            sig = "Galaxy doesn't load the file"
        report.compare("collection: files", rel, sig)
    for message in refusals:
        report.compare("collection: log", "PatchCollection", f"Galaxy logs: {normalize(message)}", message)
    compare_digest(report, collection.digest)


_LOST_AND_FOUND = "patches/_lost_and_found/"
_EXCLUSIONS = ".exclusions.yml"


def digest_files(root):
    """(relative path, raw sha256) of every .yml file under patches/, in os.walk order (directories sorted, then each
    directory's names sorted), as lint walks them."""
    out = []
    for d, _, names in sorted(os.walk(os.path.join(root, "patches"))):
        for name in sorted(names):
            if name.endswith(".yml"):
                path = os.path.join(d, name)
                with open(path, "rb") as f:
                    out.append((os.path.relpath(path, root).replace(os.sep, "/"), hashlib.sha256(f.read()).digest()))
    return out


def digest(parts, codes_sha256=None):
    """sha256 over (relative path, NUL, raw sha256) of each file, then, unless codes_sha256 is None, the codes.yml term
    Galaxy adds: NUL, codes.yml, NUL and the hex sha256 of codes.yml ('' without one)."""
    h = hashlib.sha256()
    for rel, sha256 in parts:
        h.update(rel.encode("utf-8") + b"\0" + sha256)
    if codes_sha256 is not None:
        h.update(b"\0codes.yml\0" + codes_sha256.encode("ascii"))
    return h.hexdigest()


def galaxy_formula_variants(root):
    """{(changes from Galaxy's formula): digest}: Galaxy's formula over the files (every .yml under patches/ but
    _lost_and_found's and the exclusions files, which Galaxy's walk skips; paths sorted; the codes.yml term) under the
    key (), and the variants lint's digest may be, each named by what it changes."""
    walked = digest_files(root)
    codes = os.path.join(root, "codes.yml")
    codes_sha256 = ""
    if os.path.exists(codes):
        with open(codes, "rb") as f:
            codes_sha256 = hashlib.sha256(f.read()).hexdigest()
    variants = {}
    for lost, exclusions, walk_order, no_codes in itertools.product((False, True), repeat=4):
        files = [
            p
            for p in walked
            if (lost or not p[0].startswith(_LOST_AND_FOUND)) and (exclusions or not p[0].endswith(_EXCLUSIONS))
        ]
        changes = (
            ("with the _lost_and_found files",) * lost
            + ("with the exclusions files",) * exclusions
            + ("in os.walk order",) * walk_order
            + ("without the codes.yml term",) * no_codes
        )
        variants[changes] = digest(files if walk_order else sorted(files), None if no_codes else codes_sha256)
    return variants


def compare_digest(report, galaxy_digest):
    """Galaxy's digest against Galaxy's formula over the files, exactly; lint's digest against the same, a difference
    naming how lint's formula differs (the variant it equals, the fewest changes first)."""
    variants = galaxy_formula_variants(ROOT)
    sig = None if galaxy_digest == variants[()] else "Galaxy's digest isn't Galaxy's formula over the files"
    report.compare("collection: digest", "Galaxy's digest", sig)
    lint = checker.collection_digest(ROOT)
    found = [changes for changes, value in sorted(variants.items(), key=lambda kv: len(kv[0])) if value == lint]
    if not found:
        sig = "lint's digest is no variant of Galaxy's formula"
    elif found[0]:
        sig = f"lint's digest is Galaxy's formula {', '.join(found[0])}"
    else:
        sig = None
    report.compare("collection: digest", "lint's digest", sig)


# ---- the report -------------------------------------------------------------------------------


@functools.cache
def build_report(deep=False):
    corpus = capture(deep)
    report = Report(corpus=corpus)
    report.notes.insert(
        0,
        f"captured from {corpus.tests_run} tests of tests/test_checker.py and tests/test_shared_cases.py"
        f" ({len(corpus.tests_failed)} failed)"
        f"{f' and deep lint of {corpus.deep_files} patch files' if deep else ''}: {len(corpus.files)} files,"
        f" {len(corpus.evaluations)} evaluations, {len(corpus.check_runs)} check evaluations,"
        f" {len(corpus.selectors)} selectors; Galaxy's package: {G.SOURCE} ({G.NAME})",
    )
    if deep:
        missing = f": {missing_by_repository(corpus)} (clone them, or run without --deep)" if corpus.missing else ""
        report.notes.insert(
            1,
            f"deep: {corpus.deep_files} patch files added {corpus.deep_added['evaluations']} evaluations and"
            f" {corpus.deep_added['check_runs']} check evaluations; deep lint: {corpus.deep_problems} problem lines,"
            f" {len(corpus.missing)} contents not found{missing}",
        )
    else:
        report.notes.insert(
            1,
            "deep: SKIPPED, the inputs are the tests' alone (no --deep; make parity passes it when there are content"
            f" clones in $TOOL_PATCHES_CLONES, or in .clones/ when that is unset: here {_clones_dir()})",
        )
    compare_format(report, corpus)
    compare_selectors(report, corpus)
    compare_ops(report, corpus)
    compare_checks(report, corpus)
    compare_collection(report)
    return report


def format_report(report, examples=3, messages=False):
    """The report; with messages, both sides' messages for every input both refuse."""
    lines = [*report.notes[:2], ""]
    for category in sorted(report.compared):
        n, d = report.compared[category], report.differ_count(category)
        both = f" ({len(report.refusals[category])} refused by both)" if category in report.refusals else ""
        wiring = f" ({WIRING_NOTE})" if category in WIRING else ""
        lines.append(f"{category}: {n} compared, {n - d} agree{both}, {d} differ{wiring}")
        for item, galaxy, lint in report.refusals.get(category, []) if messages else ():
            lines.append(f"  both refuse {item}: galaxy {galaxy!r}; lint {lint!r}"[:400])
        for (c, signature), found in sorted(report.differences.items()):
            if c != category:
                continue
            reason = ALLOWED.get((c, signature))
            lines.append(f"  [{'allowed' if reason else 'NOT ALLOWED'}] {len(found)} x {signature}")
            if reason:
                lines.append(f"      reason: {reason}")
            lines += [f"      {item}: {detail}"[:300] for item, detail in found[:examples]]
    lines += ["", *[f"allowed but not found (drop it from ALLOWED): {c}: {s}" for c, s in stale_allowed(report)]]
    lines += [f"POLICY entry no lint message matched (drop it from POLICY): {p}" for p in stale_policy()]
    lines += [f"note: {n}" for n in report.notes[2:]]
    return "\n".join(lines)


def stale_allowed(report):
    """The ALLOWED signatures of the categories that ran that no longer occur."""
    return [k for k in ALLOWED if k[0] in report.compared and k not in report.differences]


def stale_policy():
    """The POLICY entries no lint message matched."""
    return [p for p in POLICY if not POLICY_HITS[p]]


# The categories that test wiring only (both sides run Galaxy's code): the printed report marks them.
WIRING = frozenset(
    {
        "ops: state",
        "ops: units",
        "ops: patched tree",
        "ops: loaded tree",
        "ops: undo",
        "checks: tests' evaluations",
        "checks: file on authored content",
        "checks: file on loaded content",
        "collection: files",
    }
)
WIRING_NOTE = "wiring: both sides run Galaxy's code"

# the categories every run compares something in
CATEGORIES = (
    "format: files",
    "format: ops",
    "format: checks",
    "selectors: repository",
    "selectors: fuzz",
    "ops: state",
    "ops: units",
    "ops: touches requirements",
    "ops: patched tree",
    "ops: loaded tree",
    "ops: undo",
    "checks: tests' evaluations",
    "checks: file on authored content",
    "checks: file on loaded content",
    "collection: files",
    "collection: digest",
)


class GalaxyParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = build_report(DEEP)

    def test_inputs_captured(self):
        corpus = self.report.corpus
        self.assertEqual(corpus.tests_failed, [])
        self.assertGreater(len(corpus.files), 0)
        self.assertGreater(len(corpus.evaluations), 0)
        self.assertGreater(len(corpus.check_runs), 0)
        self.assertGreater(len(corpus.selectors), 0)

    def test_deep_captured_every_content(self):
        corpus = self.report.corpus
        if not corpus.deep:
            self.skipTest("no --deep (make parity passes it when content clones are there)")
        if corpus.missing:
            self.fail(f"deep lint couldn't find {len(corpus.missing)} contents: {missing_by_repository(corpus)}")
        self.assertGreater(corpus.deep_files, 0)
        self.assertGreater(corpus.deep_added["evaluations"], 0, "deep lint added no evaluation")

    def test_categories_compared(self):
        for category in CATEGORIES:
            self.assertGreater(self.report.compared[category], 0, category)

    def test_wiring_categories_are_categories(self):
        self.assertLessEqual(WIRING, set(CATEGORIES))

    def test_every_difference_is_allowed(self):
        unexpected = [k for k in self.report.differences if k not in ALLOWED]
        self.assertEqual(unexpected, [], "not in ALLOWED (python -I -B tests/test_galaxy_parity.py shows examples)")

    def test_every_allowed_difference_is_found(self):
        self.assertEqual(stale_allowed(self.report), [], "drop these from ALLOWED")

    def test_every_policy_entry_matches(self):
        self.assertEqual(stale_policy(), [], "drop these from POLICY")


if __name__ == "__main__":
    DEEP = "--deep" in sys.argv[1:]
    MESSAGES = "--messages" in sys.argv[1:]
    argv = [a for a in sys.argv if a not in ("--deep", "--messages")]
    print(format_report(build_report(DEEP), messages=MESSAGES), flush=True)
    unittest.main(argv=argv, verbosity=2)
