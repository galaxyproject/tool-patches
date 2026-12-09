"""Evaluate and apply a patch file's ops on a macro-expanded tool tree (lxml only).

The rules are the ones Galaxy's patch engine follows (docs/format.md#how-a-file-is-evaluated): each op is classified
as POST (already fixed), PRE (ready to apply) or NEITHER; all POST is already_applied, all PRE is applied (atomically),
anything else is a mismatch. Compat ops whose needed_from is above the running Galaxy series are skipped.

A file's checks (docs/format.md#checks) are evaluated on the tool Galaxy finally loads, separately from its ops.
"""

import copy
import re

from lxml import etree

import spec

PRE, POST, NEITHER = "PRE", "POST", "NEITHER"
APPLIED, ALREADY_APPLIED, MISMATCH, SKIPPED = "applied", "already_applied", "mismatch", "skipped"


class OpError(Exception):
    pass


def parse_fragment(text):
    return etree.fromstring(text.strip().encode("utf-8"))


def _normalized(el):
    el = copy.deepcopy(el)
    for c in list(el.iter(etree.Comment, etree.ProcessingInstruction)):
        p = c.getparent()
        if p is not None:
            if c.tail and c.tail.strip():
                prev = c.getprevious()
                if prev is not None:
                    prev.tail = (prev.tail or "") + c.tail
                else:
                    p.text = (p.text or "") + c.tail
            p.remove(c)
    for e in el.iter():
        if e.text is not None and not e.text.strip() and len(e):
            e.text = None
        if e.tail is not None and not e.tail.strip():
            e.tail = None
    el.tail = None
    return el


def canon(el):
    """C14N bytes ignoring comments, whitespace-only text between children, and tail."""
    if isinstance(el, str):
        el = parse_fragment(el)
    return etree.tostring(_normalized(el), method="c14n")


def find(root, path):
    if path in (".", ""):
        return [root]
    return root.findall(path)


def _ancestors(el):
    p = el.getparent()
    while p is not None:
        yield p
        p = p.getparent()


def _position_index(parent, position):
    """Insertion index in parent for position; None if the anchor is not exactly one child."""
    children = list(parent)
    if position == "first":
        return 0
    if position == "last":
        return len(children)
    side, _, child_path = position.partition(":")
    if side not in ("before", "after") or not child_path:
        raise OpError(f"bad position {position!r}")
    hits = [c for c in parent.findall(child_path) if c.getparent() is parent]
    if len(hits) != 1:
        return None
    i = children.index(hits[0])
    return i if side == "before" else i + 1


def _spans(text, s):
    out, i = [], text.find(s)
    while i >= 0:
        out.append((i, i + len(s)))
        i = text.find(s, i + len(s))
    return out


def _outside(text, old, new):
    """Occurrences of old in text that are not contained in an occurrence of new."""
    news = _spans(text, new)
    return sum(1 for a, b in _spans(text, old) if not any(x <= a and b <= y for x, y in news))


def unpack(op):
    """(op type, body), ignoring the op's meta keys (kind, needed_from)."""
    rest = {k: v for k, v in op.items() if k not in spec.OP_META_KEYS} if isinstance(op, dict) else None
    if rest is None or len(rest) != 1:
        raise OpError(f"op must be a single op-type key plus optional {spec.OP_META_KEYS}: {op!r}")
    ((kind, body),) = rest.items()
    if kind not in spec.OP_KINDS:
        raise OpError(f"unknown op {kind}")
    return kind, body


def classify(root, op):
    """PRE, POST or NEITHER for one op on root (POST is checked first)."""
    kind, body = unpack(op)
    n = body["occurrences"]
    if kind == "replace_text":
        old, new = body["old"], body["new"]
        texts = [e.text or "" for e in find(root, body["path"])]
        if not texts:
            return NEITHER
        n_old = sum(t.count(old) for t in texts)
        if sum(t.count(new) for t in texts) == n and sum(_outside(t, old, new) for t in texts) == 0:
            return POST
        return PRE if n_old == n else NEITHER
    if kind == "replace_element":
        cands = find(root, body["path"])
        if any(c is root for c in cands):
            raise OpError("replace_element may not target the tool root")
        c_old, c_new = canon(body["old"]), canon(body["new"])
        keyed = [(c, canon(c)) for c in cands]
        news = [c for c, k in keyed if k == c_new]
        olds = [c for c, k in keyed if k == c_old]
        olds_outside = [c for c in olds if not any(a in news for a in _ancestors(c))]
        if len(news) == n and not olds_outside:
            return POST
        return PRE if len(olds) == n else NEITHER
    # add_element
    parents = find(root, body["parent"])
    if len(parents) != n:
        return NEITHER
    frag = parse_fragment(body["new"])
    c_new = canon(frag)
    has = [any(isinstance(ch.tag, str) and canon(ch) == c_new for ch in p) for p in parents]
    if all(has):
        return POST
    if any(has):
        return NEITHER
    for p in parents:
        if frag.tag in spec.SINGLETONS and any(ch.tag == frag.tag for ch in p):
            return NEITHER  # refuse a duplicate singleton sibling
        if _position_index(p, body.get("position", "last")) is None:
            return NEITHER
    return PRE


def apply_op(root, op):
    kind, body = unpack(op)
    if kind == "replace_text":
        for e in find(root, body["path"]):
            if e.text:
                e.text = e.text.replace(body["old"], body["new"])
    elif kind == "replace_element":
        c_old = canon(body["old"])
        for e in [c for c in find(root, body["path"]) if canon(c) == c_old]:
            new = parse_fragment(body["new"])
            new.tail = e.tail
            e.getparent().replace(e, new)
    else:
        for p in find(root, body["parent"]):
            new = parse_fragment(body["new"])
            i = _position_index(p, body.get("position", "last"))
            children = list(p)
            ref = children[i - 1] if i > 0 else None
            new.tail = (ref.tail if ref is not None else p.text) if len(children) else None
            p.insert(i, new)


def touches_requirements(root, op):
    """True when an op's matched elements (or their ancestors) or its fragments are requirement elements."""
    kind, body = unpack(op)
    els = find(root, body.get("path", body.get("parent")))
    frags = [parse_fragment(body["new"])] if kind != "replace_text" else []
    if kind == "replace_element":
        frags.append(parse_fragment(body["old"]))
    if any(a.tag in spec.REQUIREMENT_TAGS for e in els for a in [e, *_ancestors(e)]):
        return True
    return any(isinstance(x.tag, str) and x.tag in spec.REQUIREMENT_TAGS for f in frags for x in f.iter())


def selector_counts(root, ops):
    """Node count matched by each op's path/parent."""
    return [len(find(root, unpack(op)[1].get("path", unpack(op)[1].get("parent")))) for op in ops]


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


# galaxy.util.asbool's true values, which Galaxy reads a validator's negate with (trimmed, in any case)
_TRUE_VALUES = frozenset({"true", "yes", "on", "y", "t", "1"})


def negated(el):
    """Whether el's negate attribute is true, read as Galaxy reads a validator's (galaxy.util.asbool): a negated
    validator inverts its test, so a present check doesn't count the element as a match. Any other value, or no
    attribute, isn't negated."""
    return el.get("negate", "").strip().lower() in _TRUE_VALUES


def _found(base, kind, body):
    """What a check's path (and pattern) finds from base: for each element the path matches, in document order, the
    first match of the pattern in the element's own text (lxml .text, as replace_text reads it; no text reads as "");
    without a pattern, the element itself, as its start tag. A present check skips negated elements; an absent check
    reads every element its path matches."""
    els = find(base, body["path"])
    if kind == spec.PRESENT:
        els = [e for e in els if not negated(e)]
    if body.get("pattern") is None:
        return [start_tag(e) for e in els]
    pattern = re.compile(body["pattern"])
    return [m.group(0) for e in els if (m := pattern.search(e.text or ""))]


def check_outcome(root, check):
    """(passes, what to show) for one check on root (docs/format.md#checks).

    - absent: fails when its path and pattern find anything, or, without a pattern, when its path matches any element
      (negated or not); shows what they find.
    - present: passes when its path (and pattern) find something; shows what they find. An element whose negate
      attribute is true (negated) is never a match.
    - present with within: passes when they find something under every element within selects, also when within
      selects none; when it fails, shows the start tags of the elements under which they find nothing.
    """
    kind, body = unpack_check(check)
    if kind == spec.ABSENT:
        found = _found(root, kind, body)
        return not found, found
    if "within" not in body:
        found = _found(root, kind, body)
        return bool(found), found
    per_site = [(site, _found(site, kind, body)) for site in find(root, body["within"])]
    missing = [start_tag(site) for site, found in per_site if not found]
    return (False, missing) if missing else (True, [x for _, found in per_site for x in found])


def _series(s):
    major, minor = s.split(".")
    return int(major), int(minor)


def series_satisfied(needed_from, galaxy_series):
    """galaxy_series None evaluates every op (as lint does)."""
    return galaxy_series is None or needed_from is None or _series(galaxy_series) >= _series(needed_from)


def apply(root, ops, file_needed_from=None, galaxy_series=None):
    """Evaluate a file's ops on root; root is never mutated.

    Returns (state, per-op states with None for skipped ops, patched root or None).
    """
    active = [i for i, op in enumerate(ops) if series_satisfied(op.get("needed_from", file_needed_from), galaxy_series)]
    states = [None] * len(ops)
    if not active:
        return SKIPPED, states, None
    for i in active:
        states[i] = classify(root, ops[i])
    if all(states[i] == POST for i in active):
        return ALREADY_APPLIED, states, None
    if not all(states[i] == PRE for i in active):
        return MISMATCH, states, None
    work = copy.deepcopy(root)
    for i in active:
        # re-check on the evolving tree so later anchors see earlier ops' output
        if classify(work, ops[i]) != PRE:
            states[i] = NEITHER
            return MISMATCH, states, None
        apply_op(work, ops[i])
    return APPLIED, states, work
