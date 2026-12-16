"""Static facts about a piece of Python code: what it reads, defines, imports and which blocks it calls."""

from __future__ import annotations

import ast
import builtins
import sys
from dataclasses import dataclass, field

BUILTINS = set(dir(builtins)) | {"display", "get_ipython", "__file__", "__name__"}
STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}

# python module -> conda package (conda-forge), for the generated environment.yml
CONDA_FOR_MODULE = {
    "numpy": "numpy", "pandas": "pandas", "matplotlib": "matplotlib", "plotly": "plotly",
    "molviewspec": "molviewspec>=1.8", "MDAnalysis": "mdanalysis", "ipywidgets": "ipywidgets",
    "sklearn": "scikit-learn", "scipy": "scipy", "seaborn": "seaborn", "requests": "requests",
    "yaml": "pyyaml", "Bio": "biopython", "IPython": "ipython", "nglview": "nglview",
    "py3Dmol": "py3dmol", "mdtraj": "mdtraj", "pytraj": "pytraj", "simpletraj": "simpletraj",
    "torch": "pytorch", "lightning": "lightning", "rdkit": "rdkit", "openbabel": "openbabel",
    "tqdm": "tqdm", "jinja2": "jinja2", "networkx": "networkx", "PIL": "pillow", "h5py": "h5py",
    "parmed": "parmed", "pdbfixer": "pdbfixer", "openmm": "openmm",
}


@dataclass
class CodeInfo:
    ok: bool = True
    error: str | None = None
    reads: set[str] = field(default_factory=set)
    defines: set[str] = field(default_factory=set)
    imports: set[str] = field(default_factory=set)  # top-level module names
    called: list[str] = field(default_factory=list)  # names of functions called, in order
    shell_lines: list[int] = field(default_factory=list)


def shell_escape_lines(code: str) -> list[int]:
    return [i + 1 for i, line in enumerate(code.splitlines()) if line.lstrip().startswith(("!", "%"))]


class _Visitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.loads: list[str] = []
        self.stores: set[str] = set()
        self.imports: set[str] = set()
        self.called: list[str] = []

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.loads.append(node.id)
        else:
            self.stores.add(node.id)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.stores.add(node.name)
        for a in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
            self.stores.add(a.arg)
        if node.args.vararg:
            self.stores.add(node.args.vararg.arg)
        if node.args.kwarg:
            self.stores.add(node.args.kwarg.arg)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for a in node.args.args + node.args.kwonlyargs:
            self.stores.add(a.arg)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.stores.add(node.name)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.imports.add(a.name.split(".")[0])
            self.stores.add((a.asname or a.name).split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and node.level == 0:
            self.imports.add(node.module.split(".")[0])
        for a in node.names:
            self.stores.add(a.asname or a.name)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.stores.add(node.name)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name):
            self.called.append(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            self.called.append(node.func.attr)
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:
        self.stores.update(node.names)


def analyze(code: str, strip_shell: bool = False) -> CodeInfo:
    info = CodeInfo()
    info.shell_lines = shell_escape_lines(code)
    src = code
    if strip_shell and info.shell_lines:
        src = "\n".join((l[: len(l) - len(l.lstrip())] + "pass") if l.lstrip().startswith(("!", "%")) else l
                        for l in code.splitlines())
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        info.ok = False
        info.error = f"SyntaxError: {e.msg} (line {e.lineno})"
        return info
    v = _Visitor()
    v.visit(tree)
    info.defines = set(v.stores)
    info.reads = {n for n in v.loads if n not in v.stores and n not in BUILTINS}
    info.imports = v.imports
    info.called = v.called
    return info


def third_party_imports(modules: set[str]) -> set[str]:
    return {m for m in modules if m not in STDLIB and not m.startswith("biobb_")}
