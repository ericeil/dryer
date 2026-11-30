"""Pick the forms each language compares.

Clojure compares every top-level list except `ns`, matching dry4clj. The other
languages compare the functions and methods crapper scores: bodies, not
signatures alone, and not callbacks nested inside another function. Rust
functions inside `mod tests` are test code and are skipped unless tests are
included. Kotlin also compares property getters and setters, and a lambda or
anonymous function assigned directly to a property. Swift also compares
computed properties, a closure bound at file scope, and deinit.
"""

from __future__ import annotations

from dryer.astnorm import normalize
from dryer.clojure_read import is_candidate_form, max_line, normalize as normalize_clj
from dryer.clojure_read import read_source
from dryer.kotlin_source import prepare_kotlin
from dryer.model import Entry
from dryer.shape import fingerprints, node_count
from dryer.treesitter import (
    child_of_type,
    descendants,
    end_line,
    node_text,
    parse,
    real_parse_error,
    start_line,
)

_PARSE_WARNING = "parse error; duplicates in this file may be wrong."

_TS_FUNCTION = {
    "function_declaration",
    "method_definition",
    "arrow_function",
    "function_expression",
}
_DEFINITION_PARENTS = {
    "variable_declarator",
    "public_field_definition",
    "property_definition",
}


def _grammar(path: str) -> str:
    if path.endswith(".tsx"):
        return "tsx"
    return "typescript"


def _has(node, *types: str) -> bool:
    return child_of_type(node, *types) is not None


def _inside(node, types: set[str]) -> bool:
    current = node.parent
    while current is not None:
        if current.type in types:
            return True
        current = current.parent
    return False


def _python_nested(node) -> bool:
    """A function inside another function. A class in between keeps the method."""

    current = node.parent
    while current is not None:
        if current.type == "class_definition":
            return False
        if current.type == "function_definition":
            return True
        current = current.parent
    return False


def _rust_in_tests(data: bytes, node) -> bool:
    current = node.parent
    while current is not None:
        if current.type == "mod_item":
            ident = child_of_type(current, "identifier")
            if ident is not None and node_text(data, ident) == "tests":
                return True
        current = current.parent
    return False


def _java_nodes(data: bytes, root) -> list:
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "method_declaration":
            nested = _inside(
                node,
                {"method_declaration", "constructor_declaration", "lambda_expression"},
            )
            if _has(node, "block") and not nested:
                found.append(node)
            continue
        stack.extend(reversed(node.children))
    return found


def _go_nodes(data: bytes, root) -> list:
    found = []
    for node in descendants(root):
        if node.type in {"function_declaration", "method_declaration"} and _has(node, "block"):
            found.append(node)
    return found


def _python_nodes(data: bytes, root) -> list:
    found = []
    for node in descendants(root):
        if node.type == "function_definition" and not _python_nested(node):
            found.append(node)
    return found


def _keep_typescript_function(node) -> bool:
    return _has(node, "statement_block") and not _inside(node, _TS_FUNCTION)


def _typescript_parent(node):
    parent = node.parent
    if parent is None or parent.type not in _DEFINITION_PARENTS:
        return None
    if _inside(parent, _TS_FUNCTION):
        return None
    return parent


def _typescript_nodes(data: bytes, root) -> list:
    found = []
    for node in descendants(root):
        if node.type in {"function_declaration", "method_definition"}:
            if _keep_typescript_function(node):
                found.append(node)
        elif node.type in {"arrow_function", "function_expression"}:
            parent = _typescript_parent(node)
            if parent is not None:
                found.append(parent)
    return found


# A closure, a local function, and a function written inside a view body or a
# deinit stay inside the form that contains them. A protocol requirement has
# no body. deinit itself is a method with a body.
_SWIFT_NEST = {
    "function_declaration",
    "protocol_function_declaration",
    "lambda_literal",
    "computed_property",
    "init_declaration",
    "subscript_declaration",
    "deinit_declaration",
}
_SWIFT_FUNCTION = {"function_declaration", "deinit_declaration"}


def _swift_property(node) -> bool:
    return node.type == "property_declaration" and _has(node, "computed_property", "lambda_literal")


def _swift_nodes(data: bytes, root) -> list:
    found = []
    for node in descendants(root):
        if _inside(node, _SWIFT_NEST):
            continue
        if node.type in _SWIFT_FUNCTION:
            found.append(node)
        elif node.type == "protocol_function_declaration" and _has(node, "statements"):
            found.append(node)
        elif _swift_property(node):
            found.append(node)
    return found


def _rust_nodes(data: bytes, root, *, include_tests: bool = False) -> list:
    found = []
    for node in descendants(root):
        if node.type != "function_item" or not _has(node, "block"):
            continue
        if node.parent is not None and node.parent.type == "block":
            continue
        if not include_tests and _rust_in_tests(data, node):
            continue
        found.append(node)
    return found


_KOTLIN_NEST = {
    "function_declaration",
    "anonymous_function",
    "lambda_literal",
    "getter",
    "setter",
    "secondary_constructor",
    "anonymous_initializer",
}


def _kotlin_function(node) -> bool:
    """A function, getter, or setter with a body that is not nested in one."""

    if not _has(node, "function_body"):
        return False
    return not _inside(node, _KOTLIN_NEST)


def _kotlin_binding(node):
    """A property a lambda is assigned to, when that property is not inside a function."""

    parent = node.parent
    if parent is None or parent.type != "property_declaration":
        return None
    if _inside(parent, _KOTLIN_NEST):
        return None
    return parent


def _kotlin_nodes(data: bytes, root) -> list:
    found = []
    for node in descendants(root):
        if node.type in {"function_declaration", "getter", "setter"} and _kotlin_function(node):
            found.append(node)
        elif node.type in {"lambda_literal", "anonymous_function"}:
            binding = _kotlin_binding(node)
            if binding is not None:
                found.append(binding)
    return found


_PICKERS = {
    "java": ("java", _java_nodes),
    "go": ("go", _go_nodes),
    "python": ("python", _python_nodes),
    "typescript": (_grammar, _typescript_nodes),
    "rust": ("rust", _rust_nodes),
    "kotlin": ("kotlin", _kotlin_nodes),
    "swift": ("swift", _swift_nodes),
}


def _parse_warning(root) -> str | None:
    if real_parse_error(root):
        return _PARSE_WARNING
    return None


def _tree_entries(
    language: str, source: str, path: str, file: str, include_tests: bool
) -> tuple[list[Entry], str | None]:
    grammar_or_name, pick = _PICKERS[language]
    grammar = grammar_or_name(path) if callable(grammar_or_name) else grammar_or_name
    # The Kotlin grammar misses context receivers and misreads a few
    # statements. The preparation keeps every line number.
    if language == "kotlin":
        source = prepare_kotlin(source)
    data, tree = parse(source, grammar)
    if language == "rust":
        nodes = pick(data, tree.root_node, include_tests=include_tests)
    else:
        nodes = pick(data, tree.root_node)
    entries = []
    for node in nodes:
        normalized = normalize(node, data, language)
        if normalized is None:
            continue
        entries.append(
            Entry(
                language=language,
                file=file,
                start_line=start_line(node),
                end_line=end_line(node),
                nodes=node_count(normalized),
                fingerprints=fingerprints(normalized),
            )
        )
    return entries, _parse_warning(tree.root_node)


def _clojure_entries(source: str, file: str) -> tuple[list[Entry], str | None]:
    forms, warning = read_source(source)
    entries = []
    for form in forms:
        if not is_candidate_form(form):
            continue
        normalized = normalize_clj(form)
        entries.append(
            Entry(
                language="clojure",
                file=file,
                start_line=form.line,
                end_line=max_line(form),
                nodes=node_count(normalized),
                fingerprints=fingerprints(normalized),
            )
        )
    return entries, warning


def entries_in_source(
    language: str,
    source: str,
    path: str,
    file: str,
    *,
    include_tests: bool = False,
) -> tuple[list[Entry], str | None]:
    if language == "clojure":
        return _clojure_entries(source, file)
    if language not in _PICKERS:
        return [], None
    return _tree_entries(language, source, path, file, include_tests)
