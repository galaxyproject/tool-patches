"""Constants for the patch file format (docs/format.md) and the rules this collection adds to it."""

FORMAT_VERSION = 1

# Lint accepts compat files only for now; docs/format.md names the format's other kinds.
COMPAT = "compat"
COLLECTION_KINDS = (COMPAT,)
SECURITY = "security"
MIXED = "mixed"
PYTHON2TO3 = "python2to3"
# The kinds of ops, in the order a mixed file's units apply, each on the result of the ones before.
UNIT_ORDER = (PYTHON2TO3, SECURITY, COMPAT)

LEVELS = ("identical", "rejects_inputs", "unusual_inputs", "ordinary_inputs")

OP_KINDS = ("replace_text", "replace_element", "add_element")
OP_FIELDS = {
    "replace_text": {"path", "old", "new", "occurrences"},
    "replace_element": {"path", "old", "new", "occurrences"},
    "add_element": {"parent", "new", "position", "occurrences"},
}
OP_META_KEYS = ("kind", "needed_from")  # optional, next to the op type in each op mapping

# Elements Galaxy reads only one of; add_element refuses to add a second sibling.
SINGLETONS = frozenset(
    {"configfiles", "command", "inputs", "outputs", "tests", "requirements", "stdio", "help", "sanitizer", "valid"}
)
FORBIDDEN_ROOT_ATTRS = ("id", "version", "profile", "tool_type")
REQUIREMENT_TAGS = frozenset({"requirements", "requirement", "container"})

NEEDED_FROM = r"\d{2}\.\d+"  # a quoted Galaxy release series "YY.N"; never a point release or a list
GALAXY_CHANGE_REFS = ("pr", "commit")  # each galaxy_change entry has repo and exactly one of these
REPO_NAME = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
GIT_SHA = r"[0-9a-f]{7,40}"
UPSTREAM_KEYS = {"repo", "pr", "merge_commit"}
# The keys of an upstream entry, in the order files list them. subset: true marks a patch that takes only part of the
# PR; dropped and variant (at least one with subset) say what it leaves out and how its fix differs from upstream's.
# merge_state is the state the entry's merge reads when it isn't already_applied.
UPSTREAM_ORDER = ("kind", "repo", "pr", "merge_commit", "subset", "dropped", "variant", "merge_state")
UPSTREAM_OPTIONAL_KEYS = set(UPSTREAM_ORDER) - UPSTREAM_KEYS
MERGE_STATES = ("applied", "mismatch")  # an absent merge_state means already_applied

# Top-level keys this collection accepts, in the order files list them (docs/format.md#top-level-fields).
# tools/patch_yaml.py writes them in this order and lint reports a file that differs.
TOP_LEVEL_ORDER = (
    "format_version",
    "kind",
    "needed_from",
    "galaxy_change",
    "upstream",
    "reproducibility",
    "reproducibility_doc",
    "reproducibility_reason",
    "param_model",
    "ops",
    "checks",
    "provenance",
)
REQUIRED_KEYS = (
    "format_version",
    "kind",
    "needed_from",
    "galaxy_change",
    "reproducibility",
    "reproducibility_doc",
    "ops",
    "provenance",
)
COLLECTION_KEYS = {"name", "version", "format_version", "digest"}

# checks (docs/format.md#checks): what must be absent from, or present in, the tool Galaxy loads, for a security file
# with ops or a mixed file's security unit. Each check is a mapping with one check-type key. Its body's keys are
# written in CHECK_ORDER: within (an ops selector, present only: path is then relative to each element it selects),
# path (an ops selector), pattern (a Python regular expression, re.search; optional for both types: without it, a check
# reads whether its path selects an element) and reason.
ABSENT, PRESENT = "absent", "present"
CHECK_TYPES = (ABSENT, PRESENT)
CHECK_ORDER = ("within", "path", "pattern", "reason")
CHECK_FIELDS = {ABSENT: ("path", "pattern", "reason"), PRESENT: CHECK_ORDER}  # the keys each type may have
CHECK_REQUIRED = {ABSENT: ("path", "reason"), PRESENT: ("path", "reason")}  # and must have
# The authored_against contents and upstream entries a file's checks are evaluated on: those of the whole file (no
# kind) and those of its security unit.
CHECKED_KINDS = (None, SECURITY)

# provenance: the collection's own metadata about a file (Galaxy doesn't validate it). authored_against lists the
# contents the file was written for: in this collection, a git commit of a content repository with the tool's path
# (the format's Tool Shed entries, a changeset of the key's own repository, are refused here); kind (mixed files only)
# limits the content's checks to that kind's unit. open_upstream lists the indexes of the checks whose hole the security
# upstream merges leave open: deep lint requires them to fail at those merges instead of passing (lint only).
PROVENANCE_ORDER = ("authored_against", "open_upstream")
AUTHORED_GIT_KEYS = {"repo", "commit", "path"}
AUTHORED_SHED_KEYS = {"tool_shed", "path"}
AUTHORED_ORDER = ("repo", "commit", "tool_shed", "path", "kind")
AUTHORED_KINDS = UNIT_ORDER
FULL_SHA = r"[0-9a-f]{40}"

# Comments, the header included, are prose that no tool reads. Lint refuses a comment, a whole line or the end of
# one, that matches one of these patterns (on its text in lower case, with runs of white space as one space): shapes
# that once carried metadata. Each names the field that holds it now; None marks a shape refused in every one of
# Galaxy's patch collections whose field this collection doesn't have.
_NOTE_START = r"(?:^#+|[;,(]) ?"  # a note opens the comment or follows a separator
REFUSED_COMMENTS = (
    ("authored against", r"authored against\b", "provenance.authored_against"),
    ("merge state:", r"merge state ?:", "the upstream entry's merge_state"),
    ("review finding (", r"review finding ?\(", None),
    ("advisory (review finding", r"advisory ?\( ?review finding", None),
    ("dropped:", _NOTE_START + r"dropped ?:", "the upstream entry's dropped (with subset: true)"),
    ("variant:", _NOTE_START + r"variant ?:", "the upstream entry's variant (with subset: true)"),
    ("_lost_and_found:", r"_lost_and_found ?:", None),
)
