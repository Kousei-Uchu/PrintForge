"""Checks a script as you type: syntax errors, unknown names, and wrong names on the app's own objects (D60).

It follows what each name holds well enough for the app's own types: `for a in assets.sources():` makes `a` an Asset, so `a.filamnets` is reported with a
suggestion; `forge.asets` and `assets.wher` are caught the same way. It is a guide, not a type checker: it never blocks running a script.
"""
from __future__ import annotations

import ast
import builtins
import difflib
from typing import Any

from app.services.scripting.schema import api_schema


def _diag(node: Any, severity: str, message: str) -> dict[str, Any]:
    return {"line": getattr(node, "lineno", 1), "col": getattr(node, "col_offset", 0), "end_line": getattr(node, "end_lineno", None) or getattr(node, "lineno", 1),
            "end_col": getattr(node, "end_col_offset", None) or getattr(node, "col_offset", 0) + 1, "severity": severity, "message": message}


def _near(name: str, options: list[str]) -> str:
    m = difflib.get_close_matches(name, options, n=1)
    return f" (did you mean '{m[0]}'?)" if m else ""


class _Env:
    def __init__(self, schema: dict[str, Any]):
        self.s = schema
        self.members = {t: {m["name"]: m for m in v["members"]} for t, v in schema["types"].items()}
        self.spaces = {n: {m["name"]: m for m in v["members"]} for n, v in schema["namespaces"].items()}
        self.funcs = {f["name"] for f in schema["functions"]}
        self.vars: dict[str, str] = {}

    def elem(self, t: str) -> str:
        if t == "AssetList":
            return "Asset"
        if t.startswith("list:"):
            return t[5:]
        if t.startswith("dict:"):
            return ""
        return ""

    def type_of(self, n: ast.AST) -> str:
        """'' unknown, 'ns:assets', 'Asset', 'AssetList', 'list:Project', ..."""
        if isinstance(n, ast.Name):
            if n.id in self.spaces:
                return "ns:" + n.id
            return self.vars.get(n.id, "forge" if n.id == "forge" else "")
        if isinstance(n, ast.Attribute):
            base = self.type_of(n.value)
            if base == "forge":
                return "ns:" + n.attr if n.attr in self.spaces else ""
            if base.startswith("ns:"):
                m = self.spaces[base[3:]].get(n.attr)
                return m["returns"] if m else ""
            m = self.members.get(base, {}).get(n.attr)
            return m["returns"] if m else ""
        if isinstance(n, ast.Call):
            return self.type_of(n.func)
        if isinstance(n, ast.Subscript):
            return self.elem(self.type_of(n.value)) if not isinstance(n.slice, ast.Slice) else self.type_of(n.value)
        if isinstance(n, (ast.ListComp, ast.GeneratorExp)):
            return ""
        return ""


class _Walk(ast.NodeVisitor):
    def __init__(self, env: _Env):
        self.env, self.out = env, []
        self.defined: set[str] = set(dir(builtins)) | set(env.s["globals"]) | {"__name__", "__file__"}
        self.loaded: list[ast.Name] = []

    def d(self, node: Any, sev: str, msg: str) -> None:
        self.out.append(_diag(node, sev, msg))

    def bind(self, target: ast.AST, t: str) -> None:
        if isinstance(target, ast.Name):
            self.defined.add(target.id)
            if t:
                self.env.vars[target.id] = t
            else:
                self.env.vars.pop(target.id, None)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for e in target.elts:
                self.bind(e, "")

    def visit_Assign(self, n: ast.Assign) -> None:
        self.visit(n.value)
        t = self.env.type_of(n.value)
        for tg in n.targets:
            self.bind(tg, t)

    def visit_AnnAssign(self, n: ast.AnnAssign) -> None:
        if n.value:
            self.visit(n.value)
        self.bind(n.target, self.env.type_of(n.value) if n.value else "")

    def visit_AugAssign(self, n: ast.AugAssign) -> None:
        self.visit(n.value)
        self.bind(n.target, "")

    def visit_For(self, n: ast.For) -> None:
        self.visit(n.iter)
        self.bind(n.target, self.env.elem(self.env.type_of(n.iter)))
        for s in n.body + n.orelse:
            self.visit(s)

    def _comp(self, n: Any, parts: list[ast.AST]) -> None:
        for g in n.generators:
            self.visit(g.iter)
            self.bind(g.target, self.env.elem(self.env.type_of(g.iter)))
            for c in g.ifs:
                self.visit(c)
        for p in parts:
            self.visit(p)

    def visit_ListComp(self, n: ast.ListComp) -> None: self._comp(n, [n.elt])
    def visit_SetComp(self, n: ast.SetComp) -> None: self._comp(n, [n.elt])
    def visit_GeneratorExp(self, n: ast.GeneratorExp) -> None: self._comp(n, [n.elt])
    def visit_DictComp(self, n: ast.DictComp) -> None: self._comp(n, [n.key, n.value])

    def visit_FunctionDef(self, n: ast.FunctionDef) -> None:
        self.defined.add(n.name)
        for a in n.args.args + n.args.kwonlyargs + n.args.posonlyargs:
            self.defined.add(a.arg)
        if n.args.vararg:
            self.defined.add(n.args.vararg.arg)
        if n.args.kwarg:
            self.defined.add(n.args.kwarg.arg)
        for s in n.body:
            self.visit(s)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, n: ast.ClassDef) -> None:
        self.defined.add(n.name)
        for s in n.body:
            self.visit(s)

    def visit_Import(self, n: ast.Import) -> None:
        for a in n.names:
            self.defined.add((a.asname or a.name).split(".")[0])

    def visit_ImportFrom(self, n: ast.ImportFrom) -> None:
        for a in n.names:
            self.defined.add(a.asname or a.name)

    def visit_With(self, n: ast.With) -> None:
        for it in n.items:
            self.visit(it.context_expr)
            if it.optional_vars is not None:
                self.bind(it.optional_vars, "")
        for s in n.body:
            self.visit(s)

    def visit_ExceptHandler(self, n: ast.ExceptHandler) -> None:
        if n.name:
            self.defined.add(n.name)
        for s in n.body:
            self.visit(s)

    def visit_NamedExpr(self, n: ast.NamedExpr) -> None:
        self.visit(n.value)
        self.bind(n.target, self.env.type_of(n.value))

    def visit_Global(self, n: ast.Global) -> None:
        self.defined.update(n.names)

    def visit_Lambda(self, n: ast.Lambda) -> None:
        for a in n.args.args:
            self.defined.add(a.arg)
        self.visit(n.body)

    def visit_Call(self, n: ast.Call) -> None:
        # a lambda given to a list's where / exclude / sort / group_by gets an Asset
        f = n.func
        if isinstance(f, ast.Attribute) and self.env.type_of(f.value) == "AssetList" and f.attr in ("where", "exclude", "sort", "group_by"):
            for arg in list(n.args) + [k.value for k in n.keywords]:
                if isinstance(arg, ast.Lambda) and arg.args.args:
                    old = self.env.vars.get(arg.args.args[0].arg)
                    self.env.vars[arg.args.args[0].arg] = "Asset"
                    self.visit(arg)
                    if old is None:
                        self.env.vars.pop(arg.args.args[0].arg, None)
                    else:
                        self.env.vars[arg.args.args[0].arg] = old
                else:
                    self.visit(arg)
            self.visit(f)
            return
        if isinstance(f, ast.Attribute) and self.env.type_of(f.value) in ("ns:assets",) and f.attr == "where":
            for arg in list(n.args):
                if isinstance(arg, ast.Lambda) and arg.args.args:
                    self.env.vars[arg.args.args[0].arg] = "Asset"
        self.generic_visit(n)

    def visit_Name(self, n: ast.Name) -> None:
        if isinstance(n.ctx, ast.Load):
            self.loaded.append(n)

    def visit_Attribute(self, n: ast.Attribute) -> None:
        self.visit(n.value)
        t = self.env.type_of(n.value)
        if t == "forge":
            ok = list(self.env.spaces) + sorted(self.env.funcs) + ["dry_run", "ForgeError", "Asset", "AssetList", "Project", "Product", "Filament", "Printer", "Op", "ASSET_FIELDS", "BATCH", "MARK", "BASE_URL", "MODE", "SLICERS", "ROLES"]
            if n.attr not in ok:
                self.d(n, "error", f"forge has no '{n.attr}'" + _near(n.attr, ok))
        elif t.startswith("ns:"):
            mem = self.env.spaces[t[3:]]
            if n.attr not in mem:
                self.d(n, "error", f"'{t[3:]}' has no '{n.attr}'" + _near(n.attr, list(mem)))
        elif t in self.env.members:
            mem = self.env.members[t]
            if n.attr not in mem and not n.attr.startswith("_"):
                label = {"AssetList": "a list of assets", "Asset": "an asset"}.get(t, "a " + t.lower())
                self.d(n, "error" if t != "Asset" else "warning", f"{label} has no '{n.attr}'" + _near(n.attr, list(mem)))
        elif t.startswith("list:") and n.attr not in dir([]):
            self.d(n, "warning", f"a list of {t[5:].lower()}s has no '{n.attr}' (loop over it, or index it)")


def check(code: str) -> list[dict[str, Any]]:
    try:
        tree = ast.parse(code, "<script>")
    except SyntaxError as e:
        line = e.lineno or 1
        col = max(0, (e.offset or 1) - 1)
        return [{"line": line, "col": col, "end_line": e.end_lineno or line, "end_col": (e.end_offset or col + 2) - 1, "severity": "error", "message": f"Syntax error: {e.msg}"}]
    env = _Env(api_schema())
    w = _Walk(env)
    w.visit(tree)
    out = list(w.out)
    for n in w.loaded:
        if n.id not in w.defined:
            out.append(_diag(n, "warning", f"'{n.id}' is not defined" + _near(n.id, sorted(w.defined - set(dir(builtins))))))
    out.sort(key=lambda d: (d["line"], d["col"]))
    return out
