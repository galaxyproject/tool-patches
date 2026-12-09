"""Parity of Galaxy's tool patch package with this repository's tooling.

    python -I -B tests/test_galaxy_parity.py [--deep] [--messages]     (or: make parity) prints the report, then the test

Galaxy's package (tools/galaxy_patches.py: the installed galaxy.tool_util.patches, else the vendored copy) is the source
of truth for the patch format. This module runs it and our tooling (tools/checker.py, tools/engine.py) on the same
inputs and reports every difference, in four categories:

- format: Galaxy's PatchFile against lint_patch for each patch file under patches/ and each file the tests lint; each
  op (PatchOp against _lint_op) and each check (PatchCheck against _lint_checks) of those files, on its own;
- ops: for each file and content the tests evaluate (evaluate_file), the state, each op's classification and the
  patched tree of Galaxy's engine (plan_units, evaluate_unit) against ours, and the tree loaded with every unit applied;
- checks: each check on each content the tests evaluate it on (engine.check_outcome), and each file's checks on the
  content it was written for and on the tree loaded from it, Galaxy's check_passes against ours;
- selectors: each selector the tests and the patch files lint, and a fuzz set, Galaxy's selector validation against
  _lint_selector (verdict and message);

and the collection: Galaxy's PatchCollection over this repository against lint's keys and digest.

The tests' inputs are captured by running tests/test_checker.py with the functions that take them wrapped. With --deep
(make parity, when content clones are in $TOOL_PATCHES_CLONES or .clones/), each patch file's deep lint is captured as
well: its ops and checks on the contents it was written for and at its upstream merges.

Lint's rules that are this collection's own policy (POLICY) aren't format differences. Every other difference is
compared against ALLOWED: one that isn't listed fails the test, and so does a listed one that no longer occurs (in a
category that ran), so the list only shrinks.
"""

import contextlib
import copy
import functools
import hashlib
import io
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
# comparison leaves them out of lint's verdict. (pattern, reason)
POLICY = (
    (r"^kind must be one of \('compat',\) in this collection$", "this collection takes compat files only"),
    (r"^op \d+: kind must be compat in this collection$", "this collection takes compat files only"),
    (
        r"^upstream \d+: ",
        "Galaxy reads upstream entries as metadata and leaves out one that fails validation; lint is strict",
    ),
    (
        r"^galaxy_change\b",
        "galaxy_change is metadata to Galaxy (optional; an entry that fails validation is left out); lint requires it",
    ),
    (r"^provenance\b", "provenance is the collection's own metadata, which Galaxy doesn't validate"),
    (r"^unknown key ", "Galaxy ignores a top-level key it doesn't know; lint takes only spec.TOP_LEVEL_ORDER"),
    (r"^needed_from is required$", "lint wants needed_from at the top level; Galaxy takes it on the op or the file"),
    (
        r"^reproducibility_reason must be a non-empty string$",
        "reproducibility_reason is metadata Galaxy leaves out when it fails validation",
    ),
    (
        r"^reproducibility below the proposed ",
        "Galaxy dropped the rule with its lenient loading (#25233 af8296f0c45); lint carries it",
    ),
    (r"^param_model may only be 'unknown'$", "param_model is this collection's deep-lint switch, unknown to Galaxy"),
    (r"^checks need an authored_against content ", "deep lint needs a content to evaluate the checks on"),
    (
        r"^check \d+: a param's first <sanitizer> is the only one Galaxy reads",
        "authoring rule: a present check reads the sanitizer Galaxy reads",
    ),
    (
        r"^op \d+: compat ops can't touch requirements$",
        "this collection writes no changes_requirements, so its compat ops can't touch requirements; Galaxy ties"
        " that to changes_requirements in the file",
    ),
)

# Known differences, by category and signature (the report prints each signature with examples): each is to be
# resolved in a later phase, after which its entry goes. {(category, signature): reason}
_LXML_ERROR = "lint adds lxml's error to Galaxy's message invalid selector '…'"
_IDENTITY = (
    "messages differ: galaxy selector '…' targets a root identity attribute"
    " / lint the selector targets a tool identity attribute"
)
ALLOWED = {
    # Lint takes compat files only (POLICY), so it has no rule for needed_from in a file without compat ops; the
    # tests' security and mixed files keep the base file's needed_from, which Galaxy refuses there.
    ("format: files", "galaxy refuses, lint accepts: needed_from is only for files with compat ops"): (
        "lint has no rule for needed_from without compat ops (it takes compat files only)"
    ),
    # Galaxy's reason is any non-empty string; lint also refuses white space only and the placeholder TODO.
    ("format: checks", "lint refuses, galaxy accepts: check N: reason must be a non-empty string"): (
        "lint refuses a blank or TODO reason, Galaxy only an empty one"
    ),
    # Deep lint evaluates a mixed file on a content without kind (and at an upstream merge without kind) with every
    # op as one unit; Galaxy evaluates each kind's unit on the tree the units before it leave. Where one unit is
    # already applied and the other applies, lint reads a mismatch.
    ("ops: state", "mixed file, whole: lint mismatch / galaxy security:already_applied+compat:applied"): (
        "evaluate_file takes a mixed file's ops as one unit without kind; Galaxy evaluates each kind's unit"
    ),
    ("ops: state", "mixed file, whole: lint mismatch / galaxy security:applied+compat:already_applied"): (
        "evaluate_file takes a mixed file's ops as one unit without kind; Galaxy evaluates each kind's unit"
    ),
    # Same verdicts; the wording of two selector messages differs.
    ("selectors: repository", _LXML_ERROR): "lint appends lxml's error to 'invalid selector …'; Galaxy doesn't",
    ("selectors: fuzz", _LXML_ERROR): "lint appends lxml's error to 'invalid selector …'; Galaxy doesn't",
    ("selectors: repository", _IDENTITY): "the identity attribute message is worded differently",
    ("selectors: fuzz", _IDENTITY): "the identity attribute message is worded differently",
}


def is_policy(message):
    return any(re.search(pattern, message) for pattern, _ in POLICY)


# ---- the inputs: captured from the tests ------------------------------------------------------


@dataclass
class Corpus:
    files: dict = field(default_factory=dict)  # key -> (item, data): files lint_patch is given
    evaluations: dict = field(default_factory=dict)  # key -> (item, data, root, kind, galaxy_series): evaluate_file
    check_runs: dict = field(default_factory=dict)  # key -> (item, root, check): engine.check_outcome
    selectors: dict = field(default_factory=dict)  # selector -> item: _lint_selector
    tests_run: int = 0
    tests_failed: list = field(default_factory=list)
    deep_files: int = 0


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

    def evaluation(self, data, root, kind, galaxy_series):
        k = _key(data, _c14n(root), kind, galaxy_series)
        if k not in self.corpus.evaluations:
            item = self._id("evaluation")
            self.corpus.evaluations[k] = (item, copy.deepcopy(data), copy.deepcopy(root), kind, galaxy_series)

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
            (engine, "check_outcome"): engine.check_outcome,
        }

        def lint_patch(data):
            self.file(data)
            return originals[(checker, "lint_patch")](data)

        def evaluate_file(data, root, tool_path=None, galaxy_series=None, with_model=True, kind=None):
            self.evaluation(data, root, kind, galaxy_series)
            return originals[(checker, "evaluate_file")](data, root, tool_path, galaxy_series, with_model, kind)

        def lint_selector(where, target):
            self.selector(target)
            return originals[(checker, "_lint_selector")](where, target)

        def check_outcome(root, check):
            self.check_run(root, check)
            return originals[(engine, "check_outcome")](root, check)

        replacements = {
            (checker, "lint_patch"): lint_patch,
            (checker, "evaluate_file"): evaluate_file,
            (checker, "_lint_selector"): lint_selector,
            (engine, "check_outcome"): check_outcome,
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


def capture(deep=False):
    """The inputs tests/test_checker.py gives the tooling, plus every patch file of the repository (and, with deep, each
    file's deep lint on the contents it names)."""
    corpus = Corpus()
    cap = _Capture(corpus)
    with cap.wrapped(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = _ItemResult(cap)
        unittest.TestLoader().loadTestsFromModule(test_checker).run(result)
        corpus.tests_run = result.testsRun
        corpus.tests_failed = [t.id() for t, _ in result.failures + result.errors]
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
                    checker.deep_lint(data, contents)
                finally:
                    contents.release()
        finally:
            if contents is not None:
                contents.tmp.cleanup()
    return corpus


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
        checks.setdefault(_key(check), ("engine.check_outcome", check))
    for item, op in ops.values():
        _, galaxy = _galaxy_validate(G.model.PatchOp, op)
        lint = [e for e in checker._lint_op(0, op) if not is_policy(e)]
        _verdicts(report, "format: ops", item, galaxy, lint)
    for item, check in checks.values():
        _, galaxy = _galaxy_validate(G.model.PatchCheck, check)
        alone = {"kind": spec.SECURITY, "ops": [test_checker.SECURITY_OP], "checks": [check]}
        lint = [e for e in checker._lint_checks(alone) if not is_policy(e)]
        _verdicts(report, "format: checks", item, galaxy, lint)


def _verdicts(report, category, item, galaxy, lint):
    """Galaxy's verdict (its first error, or None) against lint's (its errors, POLICY left out)."""
    if galaxy and lint:
        report.refusals[category].append((item, galaxy, lint))
    if bool(galaxy) == bool(lint):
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
    """[(kind, [op bodies])] in the order Galaxy applies them, without the ops gated out by needed_from: plan_units of
    the file when Galaxy's model takes it, else planned from its ops (each validated alone) the same way."""
    patch, _ = _galaxy_validate(G.model.PatchFile, data)
    if patch is not None:
        return [(u.kind, [op.body for op in u.ops]) for u in G.engine.plan_units(patch, galaxy_series)]
    ops = [G.model.PatchOp.model_validate(op) for op in data["ops"]]
    default = None if data.get("kind") == spec.MIXED else data.get("kind")
    units = []
    for kind in G.model.CHANGE_KINDS:
        of_kind = [op for op in ops if (op.kind or default) == kind]
        if of_kind:

            def needed(op, kind=kind):
                return (op.needed_from or data.get("needed_from")) if kind == spec.COMPAT else None

            units.append((kind, [op.body for op in of_kind if G.engine.series_satisfied(needed(op), galaxy_series)]))
    return units


def galaxy_evaluate(data, root, galaxy_series):
    """([(kind, state, input tree, UnitResult or None)], loaded tree): the units as Galaxy evaluates them, each on the
    tree the ones before leave, and the tree Galaxy loads (without site policy or script guards)."""
    tree = etree.ElementTree(copy.deepcopy(root))
    units = []
    for kind, bodies in galaxy_units(data, galaxy_series):
        if not bodies:
            units.append((kind, G.engine.SKIPPED, tree, None))
            continue
        result = G.engine.evaluate_unit(tree, bodies)
        units.append((kind, result.state, tree, result))
        if result.state == G.engine.APPLIED:
            tree = result.tree
    return units, tree


def lint_state(r):
    """evaluate_file's state, read as Galaxy's: applied only when apply is idempotent, the selectors match the same
    node counts afterwards and the parameter model isn't changed."""
    if r["state"] == engine.APPLIED and (
        not r.get("idempotent") or r.get("unstable_selectors") or r.get("param_model") == "changed"
    ):
        return engine.MISMATCH
    return r["state"]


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


def compare_ops(report, corpus):
    for item, data, root, kind, galaxy_series in corpus.evaluations.values():
        try:
            units, loaded = galaxy_evaluate(data, root, galaxy_series)
            bodies = {_key(op): G.model.PatchOp.model_validate(op).body for op in data["ops"]}
        except ValidationError as e:
            report.notes.append(f"ops: {item}: not evaluated, Galaxy refuses an op: {galaxy_error(e)}")
            continue
        mixed = data.get("kind") == spec.MIXED
        if mixed and kind is not None:
            our_input, ops = checker.unit_root(data, root, kind, galaxy_series), checker.unit_ops(data, kind)
            unit = [u for u in units if u[0] == kind]
        else:
            our_input, ops = root, data["ops"]
            unit = units
        r = checker.evaluate_file(data, root, None, galaxy_series, with_model=True, kind=kind)
        ours = lint_state(r)
        if len(unit) == 1:
            theirs, galaxy_input, result = unit[0][1], unit[0][2].getroot(), unit[0][3]
        else:  # a mixed file evaluated whole: evaluate_file takes every op as one unit, Galaxy each kind's
            states = {s for _, s, _, _ in unit}
            theirs = states.pop() if len(states) == 1 else "+".join(f"{k}:{s}" for k, s, _, _ in unit)
            galaxy_input, result = root, None
        what = f"kind {kind}" if kind else "whole file"
        if ours == theirs:
            report.compare("ops: state", item)
        else:
            shape = "mixed file, " + ("one unit" if kind else "whole") if mixed else "one unit"
            report.compare("ops: state", item, f"{shape}: lint {ours} / galaxy {theirs}", f"{what}: {r}")
        for i, op in enumerate(ops):
            op_type = engine.unpack(op)[0]
            a = _classify(engine.classify, our_input, op)
            b = _classify(G.engine.classify, galaxy_input, bodies[_key(op)])
            sig = None if a == b else f"{op_type}: lint {a} / galaxy {b}"
            report.compare("ops: classification", f"{item} op {i}", sig, what)
            # lint reads the tree (matched elements and their ancestors, and the fragments); Galaxy the op alone
            a = _classify(engine.touches_requirements, our_input, op)
            b = _classify(lambda _, body: G.model.op_touches_requirements(body), galaxy_input, bodies[_key(op)])
            sig = None if a == b else f"{op_type}: lint {a} / galaxy {b}"
            report.compare("ops: touches requirements", f"{item} op {i}", sig, what)
        patched = r.get("_patched")
        if patched is not None and result is not None and result.tree is not None:
            same = engine.canon(patched) == engine.canon(result.tree.getroot())
            report.compare("ops: patched tree", item, None if same else "canonical trees differ", what)
        if kind is None:
            ours_loaded = checker.loaded_root(data, root, galaxy_series)
            same = engine.canon(ours_loaded) == engine.canon(loaded.getroot())
            report.compare("ops: loaded tree", item, None if same else "canonical trees differ", what)
            if data.get("checks"):
                compare_file_checks(report, item, data, root, ours_loaded, loaded.getroot())


def compare_file_checks(report, item, data, root, ours_loaded, galaxy_loaded):
    for i, check in enumerate(data["checks"]):
        parsed, error = _galaxy_validate(G.model.PatchCheck, check)
        if parsed is None:
            report.notes.append(f"checks: {item} check {i}: not evaluated, Galaxy refuses it: {error}")
            continue
        for role, ours_root, galaxy_root in (("authored", root, root), ("loaded", ours_loaded, galaxy_loaded)):
            a = _passes(lambda r, c: engine.check_outcome(r, c)[0], ours_root, check)
            b = _passes(G.checks.check_passes, galaxy_root, parsed)
            sig = None if a == b else f"{role}, {_check_shape(check)}: lint {a} / galaxy {b}"
            report.compare(f"checks: file on {role} content", f"{item} check {i}", sig)


def compare_checks(report, corpus):
    for item, root, check in corpus.check_runs.values():
        parsed, error = _galaxy_validate(G.model.PatchCheck, check)
        if parsed is None:
            report.notes.append(f"checks: {item}: not evaluated, Galaxy refuses it: {error}")
            continue
        a = _passes(lambda r, c: engine.check_outcome(r, c)[0], root, check)
        b = _passes(G.checks.check_passes, root, parsed)
        sig = None if a == b else f"{_check_shape(check)}: lint {a} / galaxy {b}"
        report.compare("checks: tests' evaluations", item, sig)


# ---- the collection ---------------------------------------------------------------------------


def compare_collection(report):
    """Galaxy's PatchCollection over this repository: every file loads, under the key lint reads from its path; the
    digest is lint's with codes.yml folded in (this collection has none)."""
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
        key = checker.key_for_path(path, ROOT)
        ours = tuple(v for v in (key["owner"], key["repo"], key["tool_id"], key["version"]) if v is not None)
        if key["owner"] is None:
            ours = (G.keys.LOCAL, *ours)
        sig = None
        if collection.version_file(ours) != rel:
            sig = "lint's key isn't Galaxy's"
        elif loaded.get(rel) is None:
            sig = "Galaxy doesn't load the file"
        report.compare("collection: files", rel, sig)
    for message in refusals:
        report.compare("collection: log", "PatchCollection", f"Galaxy logs: {normalize(message)}", message)
    # lint's digest is Galaxy's without the codes.yml term (this collection has no codes.yml), over the same files
    parts = []
    for path in checker.iter_patch_files(ROOT):
        with open(path, "rb") as f:
            parts.append((os.path.relpath(path, ROOT), hashlib.sha256(f.read()).digest()))
    if _digest(parts) != checker.collection_digest(ROOT):
        report.notes.append("collection: lint's digest isn't the formula this module computes")
    sig = None
    if os.path.exists(os.path.join(ROOT, "codes.yml")):
        sig = "codes.yml present: not compared"
    elif collection.digest != _digest(parts, codes=True):
        sig = "Galaxy's digest isn't lint's with the codes.yml term"
        if collection.digest == _digest(sorted(parts), codes=True):
            sig += " (the files are hashed in another order)"
    report.compare("collection: digest", "collection.yml", sig)


def _digest(parts, codes=False):
    """sha256 over (relative path, NUL, sha256) of each file, and with codes the term Galaxy adds for no codes.yml."""
    h = hashlib.sha256()
    for rel, sha256 in parts:
        h.update(rel.encode("utf-8") + b"\0" + sha256)
    if codes:
        h.update(b"\0codes.yml\0")
    return h.hexdigest()


# ---- the report -------------------------------------------------------------------------------


@functools.cache
def build_report(deep=False):
    corpus = capture(deep)
    report = Report(corpus=corpus)
    report.notes.insert(
        0,
        f"captured from {corpus.tests_run} tests of tests/test_checker.py ({len(corpus.tests_failed)} failed)"
        f"{f' and deep lint of {corpus.deep_files} patch files' if deep else ''}: {len(corpus.files)} files,"
        f" {len(corpus.evaluations)} evaluations, {len(corpus.check_runs)} check evaluations,"
        f" {len(corpus.selectors)} selectors; Galaxy's package: {G.SOURCE} ({G.NAME})",
    )
    compare_format(report, corpus)
    compare_selectors(report, corpus)
    compare_ops(report, corpus)
    compare_checks(report, corpus)
    compare_collection(report)
    return report


def format_report(report, examples=3, messages=False):
    """The report; with messages, both sides' messages for every input both refuse."""
    lines = [*report.notes[:1], ""]
    for category in sorted(report.compared):
        n, d = report.compared[category], report.differ_count(category)
        both = f" ({len(report.refusals[category])} refused by both)" if category in report.refusals else ""
        lines.append(f"{category}: {n} compared, {n - d} agree{both}, {d} differ")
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
    stale = [k for k in ALLOWED if k[0] in report.compared and k not in report.differences]
    lines += ["", *[f"allowed but not found (drop it from ALLOWED): {c}: {s}" for c, s in stale]]
    lines += [f"note: {n}" for n in report.notes[1:]]
    return "\n".join(lines)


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

    def test_every_difference_is_allowed(self):
        unexpected = [k for k in self.report.differences if k not in ALLOWED]
        self.assertEqual(unexpected, [], "not in ALLOWED (python -I -B tests/test_galaxy_parity.py shows examples)")

    def test_every_allowed_difference_is_found(self):
        stale = [k for k in ALLOWED if k[0] in self.report.compared and k not in self.report.differences]
        self.assertEqual(stale, [], "drop these from ALLOWED")


if __name__ == "__main__":
    DEEP = "--deep" in sys.argv[1:]
    MESSAGES = "--messages" in sys.argv[1:]
    argv = [a for a in sys.argv if a not in ("--deep", "--messages")]
    print(format_report(build_report(DEEP), messages=MESSAGES), flush=True)
    unittest.main(argv=argv, verbosity=2)
