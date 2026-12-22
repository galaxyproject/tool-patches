"""What lint keeps of its own patch engine. Galaxy's package (tools/galaxy_patches.py) classifies, applies and
evaluates ops and evaluates checks (tools/checker.py: evaluate_file, check_outcome).

Left here: deep lint's dependency rule, which reads the tree (touches_dependencies), and how deep-lint messages show an
element (start_tag, show_hit). Galaxy's validation reads the raw ops and checks (tools/checker.py: lint_patch).
"""

import galaxy_patches as G


def touches_dependencies(root, body):
    """True when an op (an op body of Galaxy's model) reaches into dependencies on root: an element its selector
    matches, or an ancestor of one, is a requirements, requirement or container element (Galaxy's DEPENDENCY_TAGS), or
    one of its fragments holds one."""
    tags = G.xmlutil.DEPENDENCY_TAGS
    if any(a.tag in tags for e in G.xmlutil.find(root, body.selector) for a in [e, *e.iterancestors()]):
        return True
    return any(G.xmlutil.fragment_touches_dependencies(f) for f in body.fragments)


def start_tag(tag, attributes):
    """An element's start tag from its tag and (name, value) attributes in document order, as <tag a="v">: how a check
    shows an element."""
    attrs = "".join(f' {k}="{v}"' for k, v in attributes)
    return f"<{tag}{attrs}>"


def show_hit(hit):
    """How a check names an element of Galaxy's evaluate_check (a CheckHit, or an UnmatchedElement: a within element it
    finds nothing under): its path in the tree (lxml's getpath) and its start tag, as
    `/tool/inputs/param[2] <param name="x" sanitize="False">`."""
    return f"{hit.path} {start_tag(hit.tag, hit.attributes)}"
