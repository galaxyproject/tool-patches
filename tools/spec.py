"""Constants for the patch file format (docs/format.md) and the rules this collection adds to it."""

FORMAT_VERSION = 1

# Lint accepts compat files only for now; docs/format.md names the format's other kinds.
COMPAT = "compat"
COLLECTION_KINDS = (COMPAT,)

LEVELS = ("identical", "rejects_inputs", "unusual_inputs", "ordinary_inputs")
AUTHORING = ("hand",)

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
UPSTREAM_OPTIONAL_KEYS = {"kind"}

# Top-level keys this collection accepts, in the order files list them (docs/format.md#top-level-fields).
# tools/patch_yaml.py writes them in this order and lint reports a file that differs.
TOP_LEVEL_ORDER = (
    "format_version",
    "kind",
    "authoring",
    "needed_from",
    "galaxy_change",
    "upstream",
    "reproducibility",
    "reproducibility_doc",
    "reproducibility_reason",
    "param_model",
    "ops",
)
REQUIRED_KEYS = (
    "format_version",
    "kind",
    "needed_from",
    "galaxy_change",
    "reproducibility",
    "reproducibility_doc",
    "ops",
)
COLLECTION_KEYS = {"name", "version", "format_version", "digest"}

# Content repositories named by short name in `authored against` header lines; any other is written owner/name.
SHORT_REPOS = {
    "tools-iuc": "galaxyproject/tools-iuc",
    "galaxytools": "bgruening/galaxytools",
    "tools-galaxyp": "galaxyproteomics/tools-galaxyp",
}
