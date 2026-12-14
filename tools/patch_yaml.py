"""How patch files are written as YAML, and the layout lint checks (docs/format.md#reading-multi-line-values).

- Top-level keys follow spec.TOP_LEVEL_ORDER; keys it doesn't name come after, in their order. The keys of each
  upstream entry follow spec.UPSTREAM_ORDER, each check's body spec.CHECK_ORDER, provenance's spec.PROVENANCE_ORDER,
  and each authored_against entry's spec.AUTHORED_ORDER, likewise.
- A multi-line string is a literal block (`|`, `|-`, `|+`, with an indentation indicator such as `|2-` when the value
  starts with a space or a line break) whenever a block holds it exactly.
- A multi-line string a block can't hold (a line with trailing spaces or tabs, a tab, a carriage return, another
  control character or a Unicode line separator) is double-quoted with one file line per line of the value: each line
  ends with an escaped `\\n` and a backslash, and a leading space on the next line is escaped as `\\ `.
- Every other value is plain or quoted as PyYAML chooses.

dump() checks that its output loads back to the data it was given.
"""

import io
import re

import yaml

import spec

STR_TAG = "tag:yaml.org,2002:str"
# A literal block turns \x85 into \n on reading and breaks lines at \u2028 and \u2029; PyYAML's analysis allows them.
_BLOCK_BREAKS = re.compile("[\x85\u2028\u2029]")
_LINES = re.compile(r"[^\n]*\n|[^\n]+")


class _Dumper(yaml.SafeDumper):
    def write_double_quoted(self, text, split=True):
        """One file line per line of a multi-line value; a value without an inner line break is written as PyYAML
        writes it."""
        if "\n" not in text[:-1]:
            return super().write_double_quoted(text, split)
        self.write_indicator('"', True)
        lines = _LINES.findall(text)
        for i, line in enumerate(lines):
            if i:
                self._write("\\")
                self.write_indent()
                self.whitespace = self.indention = False
                if line[0] == " ":
                    self._write("\\")  # an escaped space: the next line's leading white space would be dropped
            self._write("".join(self._escape(ch) for ch in line))
        self.write_indicator('"', False)

    def _write(self, data):
        self.column += len(data)
        self.stream.write(data.encode(self.encoding) if self.encoding else data)

    def _escape(self, ch):
        """A character as PyYAML's double-quoted writer writes it."""
        if ch not in '"\\\x85\u2028\u2029\ufeff' and (
            "\x20" <= ch <= "\x7e" or (self.allow_unicode and ("\xa0" <= ch <= "\ud7ff" or "\ue000" <= ch <= "\ufffd"))
        ):
            return ch
        if ch in self.ESCAPE_REPLACEMENTS:
            return "\\" + self.ESCAPE_REPLACEMENTS[ch]
        if ch <= "\xff":
            return f"\\x{ord(ch):02X}"
        if ch <= "\uffff":
            return f"\\u{ord(ch):04X}"
        return f"\\U{ord(ch):08X}"


_SCALARS = _Dumper(io.StringIO(), allow_unicode=True)


def block_safe(s):
    """True when a literal block scalar holds the string s exactly."""
    return _SCALARS.analyze_scalar(s).allow_block and not _BLOCK_BREAKS.search(s)


def multi_line_style(s):
    """The style dump() gives a multi-line string: '|' or '"'."""
    return "|" if block_safe(s) else '"'


def _str_rep(dumper, s):
    if "\n" in s:
        return dumper.represent_scalar(STR_TAG, s, style=multi_line_style(s))
    if _BLOCK_BREAKS.search(s):
        return dumper.represent_scalar(STR_TAG, s, style='"')  # PyYAML can write these plain, which reads them as \n
    return dumper.represent_scalar(STR_TAG, s)


_Dumper.add_representer(str, _str_rep)


def _in_order(d, order):
    """Mapping d with the keys in order first, then any others in their order; anything else unchanged."""
    if not isinstance(d, dict):
        return d
    return {k: d[k] for k in [k for k in order if k in d] + [k for k in d if k not in order]}


def _each_in_order(items, order):
    return [_in_order(x, order) for x in items] if isinstance(items, list) else items


def _bodies_in_order(items, order):
    """A list of single-key mappings (type: body), such as checks, with each body's keys in order."""
    if not isinstance(items, list):
        return items
    return [{k: _in_order(v, order) for k, v in x.items()} if isinstance(x, dict) else x for x in items]


def ordered(data):
    """data with its keys in the orders of spec: top-level keys, upstream entries, check bodies, provenance and its
    entries."""
    data = _in_order(data, spec.TOP_LEVEL_ORDER)
    if not isinstance(data, dict):
        return data
    if "upstream" in data:
        data["upstream"] = _each_in_order(data["upstream"], spec.UPSTREAM_ORDER)
    if "checks" in data:
        data["checks"] = _bodies_in_order(data["checks"], spec.CHECK_ORDER)
    if "provenance" in data:
        prov = _in_order(data["provenance"], spec.PROVENANCE_ORDER)
        if isinstance(prov, dict) and "authored_against" in prov:
            prov["authored_against"] = _each_in_order(prov["authored_against"], spec.AUTHORED_ORDER)
        data["provenance"] = prov
    return data


def dump(data):
    """A patch file's YAML (without its header comment)."""
    out = yaml.dump(ordered(data), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10000)
    if yaml.safe_load(out) != data:
        raise ValueError("YAML output does not load back to the data")
    return out


def scalar_nodes(node, path=()):
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            yield from scalar_nodes(v, (*path, k.value))
    elif isinstance(node, yaml.SequenceNode):
        for i, v in enumerate(node.value):
            yield from scalar_nodes(v, (*path, i))
    elif isinstance(node, yaml.ScalarNode):
        yield path, node


def where(path):
    """A value's place in the file as Galaxy writes locations: ops[0].replace_text.new."""
    out = ""
    for part in path:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out


def _order_problems(node, order, what):
    if not isinstance(node, yaml.MappingNode):
        return []
    keys = [k.value for k, _ in node.value]
    want = list(_in_order(dict.fromkeys(keys), order))
    return [] if keys == want else [f"{what} must be in the order {want}"]


def layout_problems(text):
    """Layout lint for a patch file's text: the key order and the style of multi-line strings that dump() writes."""
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(node, yaml.MappingNode):
        return []
    errs = _order_problems(node, spec.TOP_LEVEL_ORDER, "top-level keys")
    for k, v in node.value:
        if k.value == "upstream" and isinstance(v, yaml.SequenceNode):
            for j, entry in enumerate(v.value):
                errs += _order_problems(entry, spec.UPSTREAM_ORDER, f"upstream[{j}]: keys")
        if k.value == "checks" and isinstance(v, yaml.SequenceNode):
            for j, entry in enumerate(v.value):
                for ck, body in entry.value if isinstance(entry, yaml.MappingNode) else ():
                    errs += _order_problems(body, spec.CHECK_ORDER, f"checks[{j}].{ck.value}: keys")
        if k.value == "provenance" and isinstance(v, yaml.MappingNode):
            errs += _order_problems(v, spec.PROVENANCE_ORDER, "provenance: keys")
            for pk, pv in v.value:
                if pk.value == "authored_against" and isinstance(pv, yaml.SequenceNode):
                    for j, entry in enumerate(pv.value):
                        errs += _order_problems(entry, spec.AUTHORED_ORDER, f"provenance.authored_against[{j}]: keys")
    for path, n in scalar_nodes(node):
        if n.tag != STR_TAG or "\n" not in n.value:
            continue
        if multi_line_style(n.value) == "|":
            if n.style != "|":
                errs.append(f"{where(path)}: a multi-line value must be a literal block (|)")
        elif n.style != '"' or n.end_mark.line - n.start_mark.line != n.value[:-1].count("\n"):
            errs.append(
                f"{where(path)}: a multi-line value a block can't hold must be double-quoted, one line per line"
            )
    return errs
