"""Normalize a tree-sitter tree the way dry4clj normalizes a Clojure form.

The name in call position stays: `filter`, `Println`, `map`, an operator, the
type constructed by `new`. Local names, type names in argument position, and
literals become generic markers. Field names drop too, except in Kotlin: the
member of a qualified access stays, and so does a bare property name. A value
passed to a call still drops, so `filter(xs, odd)` and `filter(items, even)`
match. Two functions that call the same operations in the same shape therefore
share a fingerprint set even when their locals differ.

Kotlin puts the arguments of a call in `call_suffix`. A navigation suffix keeps
its member name. A `::` reference keeps both sides. Swift uses `call_suffix`
too, but a field name still drops. An argument label stays, including the
label on a trailing closure, and so do `...` and `..<`.
"""

from __future__ import annotations

from dryer.shape import K
from dryer.treesitter import node_text

_SKIP = {
    "comment",
    "line_comment",
    "block_comment",
    "documentation_comment",
    "doc_comment",
    "multiline_comment",
}

_IDENTIFIERS = {
    "identifier",
    "type_identifier",
    "field_identifier",
    "property_identifier",
    "shorthand_property_identifier",
    "shorthand_property_identifier_pattern",
    "package_identifier",
    "simple_identifier",
}

_LITERALS = {
    "string",
    "string_literal",
    "interpreted_string_literal",
    "raw_string_literal",
    "char_literal",
    "rune_literal",
    "character_literal",
    "number",
    "integer",
    "float",
    "decimal_integer_literal",
    "hex_integer_literal",
    "octal_integer_literal",
    "binary_integer_literal",
    "decimal_floating_point_literal",
    "hex_floating_point_literal",
    "int_literal",
    "float_literal",
    "imaginary_literal",
    "integer_literal",
    "real_literal",
    "long_literal",
    "unsigned_literal",
    "true",
    "false",
    "null",
    "nil",
    "none",
    "undefined",
    "null_literal",
    "boolean_literal",
    "template_string",
    "regex",
    "regex_literal",
    "line_string_literal",
    "multi_line_string_literal",
    "nil_literal",
    "real_literal",
}

_OPERATORS = {
    "+",
    "-",
    "*",
    "/",
    "%",
    "**",
    "==",
    "!=",
    "<",
    ">",
    "<=",
    ">=",
    "===",
    "!==",
    "&&",
    "||",
    "&",
    "|",
    "^",
    "<<",
    ">>",
    ">>>",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "&=",
    "|=",
    "^=",
    "<<=",
    ">>=",
    ">>>=",
    "!",
    "~",
    "++",
    "--",
    "and",
    "or",
    "not",
    "??",
    "?.",
    "=",
    ":=",
    "=>",
    "?",
    "?:",
    "!!",
    "..<",
    "as?",
    "...",
}

_CALLS = {
    "call",
    "call_expression",
    "method_invocation",
    "object_creation_expression",
    "new_expression",
}

_ATTRIBUTES = {
    "attribute",
    "member_expression",
    "selector_expression",
    "field_access",
    "field_expression",
    "navigation_expression",
}

# The spelling is the structure: Swift spells >= as custom_operator, and an
# argument label is part of the call name. A trailing closure's label is an
# identifier placed directly on the call_suffix, not a value_argument_label.
_TEXT_SYMBOLS = {"custom_operator", "value_argument_label"}
_INTERPOLATED = {
    "interpolation",
    "interpolated_identifier",
    "interpolated_expression",
}

_SCOPED = {
    "scoped_identifier",
    "scoped_type_identifier",
}

_ARG_LISTS = {"argument_list", "arguments", "call_suffix"}
_TYPE_ARGS = {"type_arguments", "type_parameters"}

_DATA: bytes = b""
# Kotlin only. None leaves every other language on the path that drops names.
# Swift also uses simple_identifier, so this is set from the language, not from
# the presence of that node.
_LANGUAGE = ""
_LOCALS: set[str] | None = None
_BINDERS: set[int] | None = None


def normalize(node, data: bytes, language: str = ""):
    """Normalized tree for `node`, or None when the node is only punctuation."""

    global _DATA, _LANGUAGE, _LOCALS, _BINDERS
    _DATA = data
    _LANGUAGE = language
    if language == "kotlin":
        _LOCALS, _BINDERS = _kotlin_bindings(node)
    else:
        _LOCALS, _BINDERS = None, None
    return _normalize(node)


def _text(node) -> str:
    return node_text(_DATA, node)


_PENDING = object()


def _is_literal(node) -> bool:
    if node.type not in _LITERALS:
        return False
    return not any(child.type in _INTERPOLATED for child in node.children)


def _named_before_args(node):
    incoming = []
    for child in node.named_children:
        if child.type in _ARG_LISTS:
            return incoming, child
        incoming.append(child)
    return incoming, None


def _without_type_args(nodes):
    type_args = [child for child in nodes if child.type in _TYPE_ARGS]
    rest = [child for child in nodes if child.type not in _TYPE_ARGS]
    return rest, type_args


def _callee_leaf(node):
    if node.type in _IDENTIFIERS:
        return [K("symbol"), _text(node)]
    return _PENDING


def _binder_name(node):
    """The simple name a Kotlin binder introduces, when this node is one."""

    if node.type not in {
        "parameter",
        "parameter_with_optional_type",
        "variable_declaration",
        "catch_block",
        "function_declaration",
    }:
        return None
    for child in node.named_children:
        if child.type == "simple_identifier":
            return child
    return None


def _kotlin_bindings(node):
    """Names bound in a Kotlin form, and the nodes that bind them.

    `(None, None)` means this tree has no Kotlin identifier, so other
    languages keep dropping every non-call name. `it` is the implicit lambda
    parameter. `field` is the implicit name in a getter or setter.
    """

    names: set[str] = set()
    binders: set[int] = set()
    saw = False
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "simple_identifier":
            saw = True
        elif current.type == "lambda_literal":
            if not any(child.type == "lambda_parameters" for child in current.named_children):
                names.add("it")
        elif current.type in {"getter", "setter"}:
            names.add("field")
        ident = _binder_name(current)
        if ident is not None:
            names.add(_text(ident))
            binders.add(ident.id)
        stack.extend(current.children)
    if not saw:
        return None, None
    return names, binders


def _is_argument_label(node) -> bool:
    """The name before `=` in a named argument. It names the parameter being set."""

    parent = node.parent
    if parent is None or parent.type != "value_argument":
        return False
    if not any(child.type == "=" for child in parent.children):
        return False
    named = parent.named_children
    return bool(named) and named[0].id == node.id


def _keep_kotlin_name(node) -> bool:
    """Keep a bare Kotlin property name. Drop locals and values passed to calls.

    `emptyByteArray` and `emptyShortArray` are different forms. `filter(xs, odd)`
    and `filter(items, even)` are not: the predicate is an argument value.
    Qualified member names are kept by the navigation suffix, not here.
    """

    if _LOCALS is None or _BINDERS is None or node.type != "simple_identifier":
        return False
    if node.id in _BINDERS:
        return False
    if _is_argument_label(node):
        return True
    if _text(node) in _LOCALS:
        return False
    parent = node.parent
    if parent is not None and parent.type == "value_argument":
        return False
    return True


def _named_leaf(node, head: bool):
    if node.type in _IDENTIFIERS:
        if head or _keep_kotlin_name(node):
            return [K("symbol"), _text(node)]
        return K("symbol")
    if _is_literal(node):
        return K("literal")
    return _PENDING


def _trailing_label(node) -> bool:
    """A trailing-closure label sits on the call, so its spelling stays."""

    parent = node.parent
    return parent is not None and parent.type == "call_suffix" and node.type in _IDENTIFIERS


def _try_leaf(node, mode: str, head: bool):
    if mode == "callee":
        return _callee_leaf(node)
    if mode == "path":
        return _PENDING
    if node.type in _SKIP:
        return None
    if node.type in _OPERATORS:
        return [K("symbol"), node.type]
    if node.type in _TEXT_SYMBOLS or _trailing_label(node):
        return [K("symbol"), _text(node)]
    if not node.is_named:
        return None
    return _named_leaf(node, head)


def _kotlin_call(node) -> bool:
    # Swift calls use call_suffix too. Only Kotlin takes this path.
    if _LANGUAGE != "kotlin":
        return False
    return any(child.type == "call_suffix" for child in node.named_children)


def _kotlin_callee_and_suffix(node):
    """The callee is the first named child. `call_suffix` holds the arguments."""

    callee = None
    extras = []
    for child in node.named_children:
        if child.type == "call_suffix":
            extras.extend(child.named_children)
        elif callee is None:
            callee = child
    return callee, extras


def _kotlin_call_jobs(node):
    callee, extras = _kotlin_callee_and_suffix(node)
    jobs = []
    if callee is not None:
        jobs.append((callee, "callee", False))
    jobs.extend((child, "norm", False) for child in extras)
    return jobs


def _call_jobs(node):
    if _kotlin_call(node):
        return _kotlin_call_jobs(node)
    incoming, args = _named_before_args(node)
    rest, type_args = _without_type_args(incoming)
    jobs = []
    if rest:
        *receivers, callee = rest
        jobs.extend((child, "norm", False) for child in receivers)
        jobs.append((callee, "callee", False))
    jobs.extend((child, "norm", False) for child in type_args)
    if args is not None:
        jobs.append((args, "norm", False))
    return jobs


def _member_name(node):
    """Swift wraps the member in navigation_suffix. The name inside is the member."""

    if node.type != "navigation_suffix":
        return node
    for child in node.named_children:
        if child.type in _IDENTIFIERS:
            return child
    return node


def _attr_ends(node):
    named = list(node.named_children)
    if not named:
        return [], None
    *objects, name = named
    return objects, _member_name(name)


def _attr_jobs(node, head: bool):
    objects, name = _attr_ends(node)
    if name is None:
        return []
    jobs = [(obj, "norm", False) for obj in objects]
    if name.type in _IDENTIFIERS:
        return jobs
    if head:
        jobs.append((name, "callee", False))
    else:
        jobs.append((name, "norm", False))
    return jobs


def _path_jobs(node):
    if _LANGUAGE == "kotlin" and node.type == "navigation_expression":
        return _navigation_jobs(node, True, True)
    jobs = []
    for child in node.named_children:
        if child.type in _IDENTIFIERS:
            continue
        if child.type in _SCOPED or child.type == "generic_type":
            jobs.append((child, "path", False))
        else:
            jobs.append((child, "norm", False))
    return jobs


def _navigation_parts(node):
    named = list(node.named_children)
    if named and named[-1].type == "navigation_suffix":
        return named[:-1], named[-1]
    return named, None


def _reference_suffix(suffix) -> bool:
    return suffix is not None and any(child.type == "::" for child in suffix.children)


def _suffix_child_kept(child) -> bool:
    return child.is_named or child.type in _OPERATORS


def _navigation_object_mode(obj, reference: bool):
    """A `::` receiver keeps its names. A call receiver does not."""

    if reference and obj.type in _IDENTIFIERS:
        return "callee", False
    if reference and obj.type == "navigation_expression":
        return "path", False
    return "norm", False


def _navigation_jobs(node, _head: bool, keep_receiver: bool = False):
    objects, suffix = _navigation_parts(node)
    reference = keep_receiver or _reference_suffix(suffix)
    jobs = []
    for obj in objects:
        mode, is_head = _navigation_object_mode(obj, reference)
        jobs.append((obj, mode, is_head))
    if suffix is None:
        return jobs
    # The member name stays even when this navigation is not the call, so
    # `cvc5.q.copy` and `cvc5.nonlin.copy` stay distinct. The receiver is
    # still normalized, so a local to the left of the dot drops.
    for child in suffix.children:
        if child.type in _IDENTIFIERS:
            jobs.append((child, "callee", False))
            continue
        if _suffix_child_kept(child):
            jobs.append((child, "norm", False))
    return jobs


def _infix_operands(node):
    named = list(node.named_children)
    if len(named) == 3 and named[1].type in _IDENTIFIERS:
        return named
    return None


def _infix_jobs(node):
    named = _infix_operands(node)
    if named is None:
        return [(child, "norm", False) for child in node.children]
    left, name, right = named
    return [(left, "norm", False), (name, "callee", False), (right, "norm", False)]


def _callable_reference_jobs(node):
    return [
        (child, "norm", False)
        for child in node.named_children
        if child.type not in _IDENTIFIERS
    ]


def _special_jobs(node, head: bool):
    if _LANGUAGE == "kotlin" and node.type == "navigation_expression":
        return _navigation_jobs(node, head)
    if node.type == "infix_expression":
        return _infix_jobs(node)
    if node.type == "callable_reference":
        return _callable_reference_jobs(node)
    return None


def _callee_jobs(node):
    if _LANGUAGE == "kotlin" and node.type == "navigation_expression":
        return _navigation_jobs(node, True)
    if node.type == "callable_reference":
        return _callable_reference_jobs(node)
    if node.type in _ATTRIBUTES:
        return _attr_jobs(node, True)
    if node.type in _SCOPED or node.type == "generic_type":
        return _path_jobs(node)
    return [(node, "norm", True)]


def _jobs(node, mode: str, head: bool):
    if mode == "callee":
        return _callee_jobs(node)
    if mode == "path":
        return _path_jobs(node)
    if node.type == "parenthesized_expression" and len(node.named_children) == 1:
        return [(node.named_children[0], "norm", head)]
    special = _special_jobs(node, head)
    if special is not None:
        return special
    if node.type in _CALLS:
        return _call_jobs(node)
    if node.type in _ATTRIBUTES:
        return _attr_jobs(node, head)
    return [(child, "norm", False) for child in node.children]


def _name_value(name, head: bool, cache):
    """Keep a member's spelling when it is the thing being called."""

    if name.type in _IDENTIFIERS:
        if head:
            return [K("symbol"), _text(name)]
        return K("symbol")
    if head:
        return cache[(id(name), "callee", False)]
    return cache[(id(name), "norm", False)]


def _assemble_kotlin_call(node, cache):
    callee, extras = _kotlin_callee_and_suffix(node)
    out = [K(node.type)]
    if callee is not None:
        out.append(cache[(id(callee), "callee", False)])
    for child in extras:
        norm = cache[(id(child), "norm", False)]
        if norm is not None:
            out.append(norm)
    return out


def _assemble_call(node, cache):
    if _kotlin_call(node):
        return _assemble_kotlin_call(node, cache)
    incoming, args = _named_before_args(node)
    rest, type_args = _without_type_args(incoming)
    out = [K(node.type)]
    if rest:
        *receivers, callee = rest
        for child in receivers:
            norm = cache[(id(child), "norm", False)]
            if norm is not None:
                out.append(norm)
        out.append(cache[(id(callee), "callee", False)])
    for child in type_args:
        norm = cache[(id(child), "norm", False)]
        if norm is not None:
            out.append(norm)
    if args is not None:
        norm = cache[(id(args), "norm", False)]
        if norm is not None:
            out.append(norm)
    return out


def _assemble_attr(node, head: bool, cache):
    objects, name = _attr_ends(node)
    if name is None:
        return [K(node.type)]
    parts = [K(node.type)]
    for obj in objects:
        norm = cache[(id(obj), "norm", False)]
        if norm is not None:
            parts.append(norm)
    nested = _name_value(name, head, cache)
    if nested is not None:
        parts.append(nested)
    return parts


def _assemble_path(node, cache):
    """A callee path keeps each name in the path. Type arguments stay structural."""

    if _LANGUAGE == "kotlin" and node.type == "navigation_expression":
        return _assemble_navigation(node, True, cache, True)
    parts = [K(node.type)]
    for child in node.named_children:
        if child.type in _IDENTIFIERS:
            parts.append([K("symbol"), _text(child)])
        elif child.type in _SCOPED or child.type == "generic_type":
            parts.append(cache[(id(child), "path", False)])
        else:
            norm = cache[(id(child), "norm", False)]
            if norm is not None:
                parts.append(norm)
    return parts


def _assemble_navigation(node, _head: bool, cache, keep_receiver: bool = False):
    objects, suffix = _navigation_parts(node)
    reference = keep_receiver or _reference_suffix(suffix)
    parts = [K(node.type)]
    for obj in objects:
        mode, is_head = _navigation_object_mode(obj, reference)
        norm = cache[(id(obj), mode, is_head)]
        if norm is not None:
            parts.append(norm)
    if suffix is None:
        return parts
    for child in suffix.children:
        if child.type in _IDENTIFIERS:
            parts.append(cache[(id(child), "callee", False)])
            continue
        if _suffix_child_kept(child):
            norm = cache[(id(child), "norm", False)]
            if norm is not None:
                parts.append(norm)
    return parts


def _assemble_infix(node, cache):
    named = _infix_operands(node)
    if named is None:
        return _assemble_children(node, cache)
    parts = [K(node.type)]
    for child, mode in zip(named, ("norm", "callee", "norm")):
        norm = cache[(id(child), mode, False)]
        if norm is not None:
            parts.append(norm)
    return parts


def _assemble_callable_reference(node, cache):
    """Both sides of `::` stay. The grammar reads the receiver as a type name."""

    parts = [K(node.type)]
    for child in node.named_children:
        if child.type in _IDENTIFIERS:
            parts.append([K("symbol"), _text(child)])
            continue
        norm = cache[(id(child), "norm", False)]
        if norm is not None:
            parts.append(norm)
    return parts


def _special_value(node, head: bool, cache):
    if _LANGUAGE == "kotlin" and node.type == "navigation_expression":
        return _assemble_navigation(node, head, cache)
    if node.type == "infix_expression":
        return _assemble_infix(node, cache)
    if node.type == "callable_reference":
        return _assemble_callable_reference(node, cache)
    return _PENDING


def _callee_value(node, cache):
    if _LANGUAGE == "kotlin" and node.type == "navigation_expression":
        return _assemble_navigation(node, True, cache)
    if node.type == "callable_reference":
        return _assemble_callable_reference(node, cache)
    if node.type in _ATTRIBUTES:
        return _assemble_attr(node, True, cache)
    if node.type in _SCOPED or node.type == "generic_type":
        return _assemble_path(node, cache)
    return cache[(id(node), "norm", True)]


def _assemble_children(node, cache):
    children = []
    for child in node.children:
        norm = cache[(id(child), "norm", False)]
        if norm is not None:
            children.append(norm)
    return [K(node.type), *children]


def _assemble(node, mode: str, head: bool, cache):
    if mode == "callee":
        return _callee_value(node, cache)
    if mode == "path":
        return _assemble_path(node, cache)
    if node.type == "parenthesized_expression" and len(node.named_children) == 1:
        child = node.named_children[0]
        return cache[(id(child), "norm", head)]
    special = _special_value(node, head, cache)
    if special is not _PENDING:
        return special
    if node.type in _CALLS:
        return _assemble_call(node, cache)
    if node.type in _ATTRIBUTES:
        return _assemble_attr(node, head, cache)
    return _assemble_children(node, cache)


def _normalize(node, head: bool = False):
    # Post-order. A 1,200-deep expression must not raise RecursionError.
    cache = {}
    stack = [(node, "norm", head, False)]
    while stack:
        current, mode, is_head, expanded = stack.pop()
        key = (id(current), mode, is_head)
        if not expanded:
            if key in cache:
                continue
            leaf = _try_leaf(current, mode, is_head)
            if leaf is not _PENDING:
                cache[key] = leaf
                continue
            stack.append((current, mode, is_head, True))
            for child, child_mode, child_head in reversed(_jobs(current, mode, is_head)):
                stack.append((child, child_mode, child_head, False))
            continue
        cache[key] = _assemble(current, mode, is_head, cache)
    return cache[(id(node), "norm", head)]
