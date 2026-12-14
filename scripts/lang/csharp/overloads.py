"""Narrow indexed C# calls on demand, without inferring conversions or generic types."""
from __future__ import annotations

import re
from pathlib import Path

from tree_sitter import Node, Parser

from .parser import _at, _calls, _csharp_language, _declarations
from ..treesitter import node_text


def _parse(path: str) -> Node:
    return Parser(_csharp_language()).parse(Path(path).read_bytes()).root_node


def declarations(path: str, symbol: str) -> dict[tuple[str, ...], list[int]]:
    owner, _, name = symbol.rpartition('.')
    found: dict[tuple[str, ...], list[int]] = {}
    for _, node in _declarations(_parse(path)):
        body = node.child_by_field_name('body')
        if not body or node_text(node.child_by_field_name('name')) != owner:
            continue
        for method in body.named_children:
            if method.type != 'method_declaration' or node_text(method.child_by_field_name('name')) != name:
                continue
            params = method.child_by_field_name('parameters')
            if not params or params.has_error:
                continue
            types = tuple(node_text(p.child_by_field_name('type')) for p in params.named_children if p.type == 'parameter')
            # Optional, variadic and generic overloads require more than a fixed argument count.
            if method.child_by_field_name('type_parameters') or any(
                c.type == 'params' or (c.type == 'parameter' and any(t.type == '=' for t in c.children))
                for c in params.children
            ):
                return {}
            found.setdefault(types, []).append(method.start_point[0] + 1)
    return found


def _literal(arg: Node) -> str:
    if len(arg.named_children) != 1 or arg.child_by_field_name('name'):
        return ''
    value = arg.named_children[0]
    if value.type == 'integer_literal' and re.fullmatch(r'[0-9]{1,9}', node_text(value)):
        return 'int'
    return {'string_literal': 'string', 'boolean_literal': 'bool', 'character_literal': 'char'}.get(value.type, '')


def matches(path: str, wanted: tuple[str, ...], signatures: dict[tuple[str, ...], list[int]]) -> dict[tuple[int, int], bool | None]:
    """True for a unique match, False for a different overload, None for uncertainty."""
    result: dict[tuple[int, int], bool | None] = {}
    for _, method, _ in _calls(_parse(path)):
        args = method.parent.parent.child_by_field_name('arguments')
        if not args or args.has_error:
            continue
        actual = tuple(_literal(a) for a in args.named_children if a.type == 'argument')
        candidates = [s for s in signatures if len(s) == len(actual)]
        pos = tuple(_at(method))
        if wanted not in candidates:
            result[pos] = False
        elif len(candidates) == 1:
            result[pos] = True
        elif actual in candidates:
            result[pos] = actual == wanted
        else:
            result[pos] = None
    return result
