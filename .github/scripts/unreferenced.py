#!/usr/bin/env python3
"""Fail on dead production Python: `unreferenced.py <repo>`.

Reports on stderr, and exits 1 for, each def, class and module-level assignment target
(outside def, class, lambda and comprehension syntax) no other word of the tracked files'
UTF-8 text names (symlinks read through), and each annotated name in the body of a class
whose decorator mentions `dataclass` that no text reads as `.name` or a getattr literal,
unless a module naming the class calls asdict, astuple, fields or vars or reads __dict__.
Python files are `.py` or python-shebang files; test-like paths neither define nor
reference. Skipped: `__x__` methods and the `visit_<AST class>` methods of a class with a
base.
"""
import ast
import collections
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/production-code/scripts"))
from _quality_gate.path_policy import is_test_like_path  # noqa: E402

SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
          ast.GeneratorExp)


def bound(node: ast.AST) -> list[ast.Name]:
    """The names a module binds in its own scope, through compound statements but not nested scopes."""
    if isinstance(node, ast.Name):
        return [node] if isinstance(node.ctx, ast.Store) else []
    return [] if isinstance(node, SCOPES) else [name for child in ast.iter_child_nodes(node) for name in bound(child)]


def unreferenced(repo: str) -> list[str]:
    listed = subprocess.run(["git", "-C", repo, "ls-files", "-z"], capture_output=True, check=True).stdout.split(b"\0")
    files = {path: data for path in map(os.fsdecode, filter(None, listed)) if not is_test_like_path(path)
             and os.path.isfile(full := os.path.join(repo, path)) and b"\0" not in (data := Path(full).read_bytes())}
    text = b"\n".join(files.values()).decode("utf-8", "replace")
    words, reads = collections.Counter(re.findall(r"\w+", text)), set(re.findall(r"\.(\w+)", text))
    trees = {path: ast.parse(data, path) for path, data in files.items()
             if path.endswith(".py") or re.match(rb"#!.*python", data)}
    reads |= {node.args[1].value for tree in trees.values() for node in ast.walk(tree) if isinstance(node, ast.Call)
              and getattr(node.func, "id", None) == "getattr" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)}
    whole = [set(re.findall(r"\w+", files[path].decode("utf-8", "replace"))) for path, tree in trees.items()
             if any(getattr(node.func, "id", getattr(node.func, "attr", None)) in {"asdict", "astuple", "fields", "vars"}
                    for node in ast.walk(tree) if isinstance(node, ast.Call))
             or any(isinstance(node, ast.Attribute) and node.attr == "__dict__" for node in ast.walk(tree))]
    dispatched = {f"visit_{name}" for name in dir(ast) if isinstance(getattr(ast, name), type)}
    def implicit(node, field):
        class_names = {item.name for item in node.body if getattr(item, "name", None)}
        for decorator in node.decorator_list:
            if "dataclass" not in ast.unparse(decorator):
                continue
            options = {kw.arg: kw.value.value if isinstance(kw.value, ast.Constant) else False
                       for kw in getattr(decorator, "keywords", ())
                       if kw.arg in {"eq", "order", "repr", "frozen", "unsafe_hash"}}
            is_field = isinstance(field.value, ast.Call) and (
                getattr(field.value.func, "id", None) == "field"
                or getattr(field.value.func, "attr", None) == "field")
            own = {kw.arg: kw.value.value if isinstance(kw.value, ast.Constant) else True for kw in field.value.keywords} \
                if is_field else {}
            compared = options.get("eq", True) and "__eq__" not in class_names and own.get("compare", True)
            ordered = options.get("order") is True and own.get("compare", True) and any(
                name not in class_names for name in ("__lt__", "__le__", "__gt__", "__ge__"))
            hashed = "__hash__" not in class_names and (
                options.get("unsafe_hash") is True or options.get("eq", True) and options.get("frozen") is True)
            hashed = hashed and (own.get("compare", True) if own.get("hash") is None else own["hash"])
            shown = options.get("repr", True) and "__repr__" not in class_names and own.get("repr", True)
            return compared or ordered or hashed or shown
        return False
    found, fields, registered = [], [], set()
    for path, tree in trees.items():
        exempt = {id(item) for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.bases
                  for item in node.body if getattr(item, "name", None) in dispatched}
        found += [(path, node.lineno, node.name) for node in ast.walk(tree) if id(node) not in exempt
                  and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        found += [(path, name.lineno, name.id) for name in bound(tree)]
        fields += [(path, field.lineno, f"{node.name}.{field.target.id}") for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                   for field in node.body if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
                   if any("dataclass" in ast.unparse(d) for d in node.decorator_list)
                   and not implicit(node, field) and not any(node.name in names for names in whole)
                   and field.target.id not in reads]
    defined = collections.Counter(name for _, _, name in found)
    return [f"{path}:{line} {name}" for path, line, name in sorted(fields + [
        entry for entry in found if words[entry[2]] <= defined[entry[2]] and entry not in registered and not entry[2][:2] == entry[2][-2:] == "__"])]


if __name__ == "__main__":
    sys.exit("\n".join(unreferenced(sys.argv[1])) or None)
