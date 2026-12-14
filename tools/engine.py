"""What lint keeps of its own patch engine. Galaxy's package (tools/galaxy_patches.py) classifies, applies and
evaluates ops and evaluates checks (tools/checker.py: evaluate_file, check_outcome).

Left here: how format lint reads a raw op or check (unpack, unpack_check, OpError), deep lint's requirement rule, which
reads the tree (touches_requirements), and how deep-lint messages show an element (start_tag, show_element).
"""

from lxml import etree

import galaxy_patches as G
import spec


class OpError(Exception):
    pass


def unpack(op):
    """(op type, body), ignoring the op's meta keys (kind, needed_from)."""
    rest = {k: v for k, v in op.items() if k not in spec.OP_META_KEYS} if isinstance(op, dict) else None
    if rest is None or len(rest) != 1:
        raise OpError(f"op must be a single op-type key plus optional {spec.OP_META_KEYS}: {op!r}")
    ((kind, body),) = rest.items()
    if kind not in spec.OP_KINDS:
        raise OpError(f"unknown op {kind}")
    return kind, body


def touches_requirements(root, body):
    """True when an op (an op body of Galaxy's model) reaches into requirements on root: an element its selector
    matches, or an ancestor of one, is a requirement element, or one of its fragments holds one."""
    tags = G.xmlutil.REQUIREMENT_TAGS
    if any(a.tag in tags for e in G.xmlutil.find(root, body.selector) for a in [e, *e.iterancestors()]):
        return True
    return any(G.xmlutil.fragment_touches_requirements(f) for f in body.fragments)


def unpack_check(check):
    """(check type, body) of one entry of a file's checks."""
    if not isinstance(check, dict) or len(check) != 1:
        raise OpError(f"a check must be a single check-type key: {check!r}")
    ((kind, body),) = check.items()
    if kind not in spec.CHECK_TYPES:
        raise OpError(f"unknown check {kind}")
    return kind, body


def start_tag(el):
    """An element's start tag, as <tag a="v"> with its attributes in document order: how a check shows an element."""
    attrs = "".join(f' {k}="{v}"' for k, v in el.attrib.items())
    return f"<{el.tag}{attrs}>"


def show_element(root, path):
    """How a check names an element: its path in root's tree (a CheckHit's path, lxml's getpath) and its start tag,
    as `/tool/inputs/param[2] <param name="x" sanitize="False">`; the path alone when it doesn't name one element."""
    found = root.getroottree().xpath(path)
    if len(found) != 1 or not isinstance(found[0], etree._Element):
        return path
    return f"{path} {start_tag(found[0])}"
