"""What lint keeps of its own patch engine. Galaxy's package (tools/galaxy_patches.py) classifies, applies and
evaluates ops and evaluates checks (tools/checker.py: evaluate_file, check_outcome).

Left here: how format lint reads a raw op or check (unpack, unpack_check, OpError), deep lint's requirement rule, which
reads the tree (touches_requirements), which op of a unit undid an earlier unit's op (undoing_op: Galaxy names the
earlier op only), and how deep-lint messages show an element (start_tag, show_hit, show_element).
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


def undoing_op(evaluated, bodies, earlier_body):
    """The op of a unit (evaluated: Galaxy's UnitEvaluation; bodies: the op bodies its ops index) that undid an earlier
    unit's op (earlier_body), as an index into the ops given: the unit's ops applied in order on its input tree
    (Galaxy's classify_and_apply), the start of the final run of ops after which the earlier op doesn't hold (no longer
    reads as applied, or its selector matches another number of elements than on the input tree), the run that lasts
    to the end of the unit, where Galaxy found it undone. A break that a later op repairs isn't the one reported.
    Galaxy's undoes_earlier_unit mismatch names the earlier op only (t28 is asked to report the undoing op too, which
    would replace this)."""
    tree = evaluated.input_tree
    unit_bodies = [bodies[i] for i in evaluated.ops]
    count = len(G.xmlutil.find(tree.getroot(), earlier_body.selector))

    def holds(root):
        return (
            G.engine.classify(root, earlier_body) == G.engine.POST
            and len(G.xmlutil.find(root, earlier_body.selector)) == count
        )

    # the longest prefix of the unit's ops after which the earlier op still holds (none: the input tree, where it does)
    for n in range(len(unit_bodies) - 1, 0, -1):
        if holds(G.classify_and_apply(tree, unit_bodies[:n]).tree.getroot()):
            return evaluated.ops[n]
    return evaluated.ops[0]


def start_tag(tag, attributes):
    """An element's start tag from its tag and (name, value) attributes in document order, as <tag a="v">: how a check
    shows an element."""
    attrs = "".join(f' {k}="{v}"' for k, v in attributes)
    return f"<{tag}{attrs}>"


def show_hit(hit):
    """How a check names an element it found (Galaxy's CheckHit): its path in the tree (lxml's getpath) and its start
    tag, as `/tool/inputs/param[2] <param name="x" sanitize="False">`."""
    return f"{hit.path} {start_tag(hit.tag, hit.attributes)}"


def show_element(root, path):
    """show_hit for an element known by its path in root's tree only (a within element Galaxy's evaluate_check found
    nothing under); the path alone when it doesn't name one element."""
    found = root.getroottree().xpath(path)
    if len(found) != 1 or not isinstance(found[0], etree._Element):
        return path
    return f"{path} {start_tag(found[0].tag, found[0].attrib.items())}"
