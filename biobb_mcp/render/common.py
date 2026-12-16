"""Helpers shared by the renderers: safe Python expressions, step facts, packages used.

Code safety: every value from a spec reaches generated code through ``pyexpr``, which emits Python
literals (``repr``) and joins placeholders as variable names that the validator has checked to be
identifiers. Nothing from a spec is pasted into code as raw text, except code steps.
"""

from __future__ import annotations

import re
from typing import Any

from biobb_mcp.catalog.model import Catalog
from biobb_mcp.codeinfo import CONDA_FOR_MODULE, analyze, third_party_imports
from biobb_mcp.spec import (PLACEHOLDER_RE, BlockStep, CodeStep, ForeachGroup, WorkflowSpec, output_var,
                            parse_ref)

STRUCTURE_EXTS = {"pdb": "pdb", "ent": "pdb", "gro": "gro", "cif": "mmcif", "mmcif": "mmcif", "mol2": "mol2",
                  "sdf": "sdf", "mol": "mol", "xyz": "xyz", "pqr": "pqr", "bcif": "bcif"}
PLOT_EXTS = {"xvg"}


def str_expr(template: str, string_names: set[str] | None = None) -> str:
    """'{pdbCode}_x.gro' -> "pdbCode + '_x.gro'" (tutorial style); literal parts are repr()'d."""
    string_names = string_names or set()
    m = re.fullmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", template)
    if m:
        name = m.group(1)
        return name if name in string_names else f"str({name})"
    parts: list[str] = []
    pos = 0
    for mm in PLACEHOLDER_RE.finditer(template):
        if mm.start() > pos:
            parts.append(repr(template[pos:mm.start()]))
        name = mm.group(1)
        parts.append(name if name in string_names else f"str({name})")
        pos = mm.end()
    if pos < len(template):
        parts.append(repr(template[pos:]))
    return " + ".join(parts) if parts else "''"


def pyexpr(value: Any, string_names: set[str] | None = None, indent: int = 0, width: int = 88) -> str:
    """A Python expression for a JSON-like value; strings with placeholders become concatenations."""
    if isinstance(value, str):
        if PLACEHOLDER_RE.search(value):
            m = re.fullmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
            if m:
                return m.group(1)
            return str_expr(value, string_names)
        return repr(value)
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, dict):
        items = [f"{repr(str(k))}: {pyexpr(v, string_names, indent + 4, width)}" for k, v in value.items()]
        one = "{" + ", ".join(items) + "}"
        if len(one) + indent <= width and "\n" not in one:
            return one
        pad = " " * (indent + 4)
        return "{\n" + ",\n".join(pad + it for it in items) + "\n" + " " * indent + "}"
    if isinstance(value, (list, tuple)):
        items = [pyexpr(v, string_names, indent + 4, width) for v in value]
        one = "[" + ", ".join(items) + "]"
        if len(one) + indent <= width and "\n" not in one:
            return one
        pad = " " * (indent + 4)
        return "[\n" + ",\n".join(pad + it for it in items) + "\n" + " " * indent + "]"
    return repr(str(value))


def indent(code: str, n: int) -> str:
    pad = " " * n
    return "\n".join((pad + l) if l.strip() else l for l in code.splitlines())


def string_params(spec: WorkflowSpec) -> set[str]:
    return {k for k, v in spec.parameters.items() if isinstance(v, str)}


def code_steps_for(spec: WorkflowSpec, flavour: str) -> list[CodeStep]:
    return [s for s, _ in spec.iter_steps() if isinstance(s, CodeStep) and flavour in s.flavours]


def ext_of(filename: str) -> str:
    base = filename.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def consumed_outputs(spec: WorkflowSpec) -> set[tuple[str, str]]:
    used: set[tuple[str, str]] = set()
    for st in spec.block_steps():
        for v in st.paths.values():
            kind, a, b = parse_ref(v)
            if kind == "dependency" and b:
                used.add((a, b))
    return used


def packages_used(spec: WorkflowSpec, catalog: Catalog, flavour: str) -> list[str]:
    pkgs = {catalog.blocks[s.tool].package for s in spec.block_steps() if s.tool in catalog.blocks}
    for cs in code_steps_for(spec, flavour):
        info = analyze(cs.code, strip_shell=True)
        for m in info.imports:
            if m.startswith("biobb_") and m in catalog.packages:
                pkgs.add(m)
        for name in info.called:
            if name in catalog.blocks:
                pkgs.add(catalog.blocks[name].package)
    return sorted(pkgs)


def extra_conda(spec: WorkflowSpec, flavour: str) -> list[str]:
    deps: list[str] = []
    for cs in code_steps_for(spec, flavour):
        info = analyze(cs.code, strip_shell=True)
        for m in sorted(third_party_imports(info.imports)):
            d = CONDA_FOR_MODULE.get(m)
            if d and d not in deps:
                deps.append(d)
    return deps


def step_title(step: BlockStep | CodeStep | ForeachGroup, catalog: Catalog | None = None) -> str:
    if step.title:
        return step.title
    if isinstance(step, BlockStep) and catalog and step.tool in catalog.blocks:
        b = catalog.blocks[step.tool]
        text = (b.summary or b.description or "").strip()
        m = re.match(r"(.+?\.)(\s|$)", text)
        first = (m.group(1) if m else text).rstrip(".")
        return f"{b.class_name or b.name}: {first}" if first else (b.class_name or step.tool)
    return step.name.replace("_", " ")


def final_outputs(spec: WorkflowSpec, catalog: Catalog) -> list[tuple[BlockStep, str, str]]:
    """(step, port, var) of outputs no later step consumes: the products of the workflow."""
    used = consumed_outputs(spec)
    out = []
    for st in spec.block_steps():
        b = catalog.blocks.get(st.tool)
        for port, v in st.paths.items():
            p = b.port(port) if b else None
            if p and p.io == "output" and (st.name, port) not in used:
                out.append((st, port, output_var(st, port)))
    return out
