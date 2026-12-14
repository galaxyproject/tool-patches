"""Constants for the rules this collection adds to Galaxy's patch format (docs/format.md#lint). Galaxy's package
(tools/galaxy_patches.py) defines the format itself and validates it; these are the collection's own: what it takes,
how it writes files, and the provenance deep lint reads."""

FORMAT_VERSION = 1  # collection.yml's format_version

# Lint accepts compat files only for now; docs/format.md names the format's other kinds.
COMPAT = "compat"
COLLECTION_KINDS = (COMPAT,)
SECURITY = "security"
MIXED = "mixed"
PYTHON2TO3 = "python2to3"
# The kinds of ops, in the order a mixed file's units apply, each on the result of the ones before.
UNIT_ORDER = (PYTHON2TO3, SECURITY, COMPAT)

# Fields Galaxy ignores (it doesn't know them) that this collection carries for its own tools: param_model, deep lint's
# switch for the parameter-model rule. Lint reports every other field Galaxy ignores or drops.
CARRIED_FIELDS = ("param_model",)

GALAXY_CHANGE_REFS = ("pr", "commit")  # each galaxy_change entry has exactly one of these (Galaxy: either, or none)
REPO_NAME = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
# The keys of an upstream entry, in the order files list them. subset: true marks a patch that takes only part of the
# PR; dropped and variant (at least one with subset) say what it leaves out and how its fix differs from upstream's.
# merge_state is the state the entry's merge reads when it isn't already_applied.
UPSTREAM_ORDER = ("kind", "repo", "pr", "merge_commit", "subset", "dropped", "variant", "merge_state")
SUBSET_NOTES = ("dropped", "variant")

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
# Top-level keys Galaxy leaves optional that this collection requires (Galaxy requires format_version, kind, and with ops
# reproducibility and reproducibility_doc).
REQUIRED_KEYS = ("needed_from", "galaxy_change", "provenance")
COLLECTION_KEYS = {"name", "version", "format_version", "digest"}

# checks (docs/format.md#checks): what must be absent from, or present in, the tool Galaxy loads, for a security file
# with ops or a mixed file's security unit. Each check is a mapping with one check-type key. Its body's keys are
# written in CHECK_ORDER: within (an ops selector, present only: path is then relative to each element it selects),
# path (an ops selector), pattern (a Python regular expression, re.search; optional for both types: without it, a check
# reads whether its path selects an element) and reason.
ABSENT, PRESENT = "absent", "present"
CHECK_ORDER = ("within", "path", "pattern", "reason")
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
