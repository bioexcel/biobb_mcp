"""Load the catalog snapshot and resolve '@template' references in specs."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from biobb_mcp.catalog.model import Catalog
from biobb_mcp.spec import TEMPLATE_REF, BlockStep, CodeStep, ForeachGroup, WorkflowSpec

DEFAULT_DATA = Path(__file__).resolve().parent.parent / "data"


def data_dir() -> Path:
    return Path(os.environ.get("BIOBB_MCP_DATA", DEFAULT_DATA))


@lru_cache(maxsize=4)
def load_catalog(path: str | None = None) -> Catalog:
    p = Path(path) if path else data_dir() / "catalog.json"
    if p.is_dir():
        p = p / "catalog.json"
    return Catalog.model_validate_json(p.read_text())


class TemplateRefError(ValueError):
    pass


def template_for(spec: WorkflowSpec, catalog: Catalog) -> WorkflowSpec | None:
    if not spec.based_on:
        return None
    wf, _, flavour = spec.based_on.partition("/")
    recipe = catalog.workflows.get(wf)
    if not recipe:
        return None
    return recipe.templates.get(flavour or "jupyter")


def resolve_template_refs(spec: WorkflowSpec, catalog: Catalog) -> tuple[WorkflowSpec, list[str]]:
    """A copy of the spec where every '@template' doc/code is replaced by the template's text."""
    errors: list[str] = []
    tmpl = template_for(spec, catalog)
    out = spec.model_copy(deep=True)
    tsteps = {s.name: s for s, _ in tmpl.iter_steps()} if tmpl else {}
    tgroups = {g.name: g for g in tmpl.steps if isinstance(g, ForeachGroup)} if tmpl else {}

    def fix(obj: BlockStep | CodeStep | ForeachGroup, where: str) -> None:
        if obj.doc == TEMPLATE_REF:
            src = tgroups.get(obj.name) if isinstance(obj, ForeachGroup) else tsteps.get(obj.name)
            if src is None:
                errors.append(f"{where}: doc is '@template' but {'no template' if not tmpl else f'the template has no step {obj.name!r}'}")
                obj.doc = None
            else:
                obj.doc = src.doc
        if isinstance(obj, CodeStep) and obj.code == TEMPLATE_REF:
            src = tsteps.get(obj.name)
            if not isinstance(src, CodeStep):
                errors.append(f"{where}: code is '@template' but {'no template' if not tmpl else f'the template has no code step {obj.name!r}'}")
                obj.code = "pass"
            else:
                obj.code = src.code

    if out.parameters_doc == TEMPLATE_REF:
        out.parameters_doc = tmpl.parameters_doc if tmpl else ""
    if out.description == TEMPLATE_REF:
        out.description = tmpl.description if tmpl else ""
    for i, s in enumerate(out.steps):
        fix(s, f"steps[{i}] ({s.name})")
        if isinstance(s, ForeachGroup):
            for j, inner in enumerate(s.steps):
                fix(inner, f"steps[{i}].steps[{j}] ({inner.name})")
    return out, errors


def with_template_refs(spec: WorkflowSpec) -> WorkflowSpec:
    """Replace curated docs and code by '@template' (what get_workflow returns, to save LLM context)."""
    out = spec.model_copy(deep=True)
    if out.parameters_doc:
        out.parameters_doc = TEMPLATE_REF
    for s in out.steps:
        items = [s] + (list(s.steps) if isinstance(s, ForeachGroup) else [])
        for it in items:
            if it.doc:
                it.doc = TEMPLATE_REF
            if isinstance(it, CodeStep) and it.origin == "curated":
                it.code = TEMPLATE_REF
    return out
