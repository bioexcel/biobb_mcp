"""Validate a spec and render the whole project: notebook or workflow.py/yml, environment.yml, README.md."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import nbformat
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from biobb_mcp import __version__
from biobb_mcp.catalog.model import Catalog
from biobb_mcp.render.common import step_title
from biobb_mcp.render.env import env_name, render_env
from biobb_mcp.render.notebook import render_notebook
from biobb_mcp.render.python import render_python
from biobb_mcp.spec import BlockStep, CodeStep, ForeachGroup, WorkflowSpec
from biobb_mcp.validate import Report, validate

TEMPLATES = Path(__file__).parent / "templates"


@dataclass
class Project:
    ok: bool
    report: Report
    files: dict[str, str] = field(default_factory=dict)
    flavour: str = "jupyter"

    def summary(self) -> dict[str, Any]:
        return self.report.facts


def _fmt_time(ps: float) -> str:
    if ps >= 1000:
        return f"{ps / 1000:g} ns"
    return f"{ps:g} ps"


def _spec_excerpt(s: WorkflowSpec) -> dict[str, str] | None:
    """One block step of biobb_spec.json, as shown in the README: preferably one that is wired to an
    earlier step and has settings, so the excerpt shows both."""
    blocks = [st for st, _ in s.iter_steps() if isinstance(st, BlockStep)]
    if not blocks:
        return None
    def wired(st: BlockStep) -> bool:
        return any(str(v).startswith("dependency/") for v in st.paths.values())
    st = next((b for b in blocks if wired(b) and b.properties), None) or next((b for b in blocks if b.properties), blocks[0])
    d = st.model_dump(mode="json", exclude_none=True)
    shown = {k: d[k] for k in ("kind", "name", "tool", "title", "when", "paths", "properties") if d.get(k) not in (None, {}, "")}
    text = json.dumps(shown, indent=2)
    notes = []
    if wired(st):
        notes.append("`dependency/<step>/<output>` takes a file made by an earlier step")
    ph = re.search(r"\{([A-Za-z_]\w*)\}", text)
    if ph:
        loop_vars = {g.var for g in s.steps if isinstance(g, ForeachGroup)}
        what = ("the parameter" if ph.group(1) in s.parameters else
                "the loop variable" if ph.group(1) in loop_vars else "the variable")
        notes.append(f"`{{{ph.group(1)}}}` is replaced by the value of {what} `{ph.group(1)}`")
    if any(str(v).startswith("file:") for v in st.paths.values()):
        notes.append("`file:<name>` is a file you provide")
    return {"name": st.name, "json": text, "notes": "; ".join(notes),
            "setting": next(iter(st.properties), None)}


def render_project(spec: WorkflowSpec | dict | str, catalog: Catalog, flavour: str = "jupyter") -> Project:
    rep = validate(spec, catalog, [flavour])
    if not rep.ok or rep.spec is None:
        return Project(ok=False, report=rep, flavour=flavour)
    s = rep.spec
    ename = env_name(s)
    warnings = [w.message if w.where in ("spec", "") else f"{w.where}: {w.message}" for w in rep.warnings]
    files: dict[str, str] = {}
    if flavour == "jupyter":
        nb_file = f"{s.name}.ipynb"
        nb = render_notebook(s, catalog, ename, nb_file, warnings=None)
        uses_viz = any("molviewspec" in "".join(c.source) or "mvs." in "".join(c.source) for c in nb.cells if c.cell_type == "code")
        uses_plot = any("plotly" in "".join(c.source) for c in nb.cells if c.cell_type == "code")
        nbformat.validate(nb)
        files[nb_file] = nbformat.writes(nb)
        env_text, deps = render_env(s, catalog, "jupyter", uses_viz, uses_plot)
    else:
        yml, py = render_python(s, catalog)
        files["workflow.py"] = py
        files["workflow.yml"] = yml
        env_text, deps = render_env(s, catalog, "python")
    files["environment.yml"] = env_text

    steps_list = []
    for st in s.steps:
        if isinstance(st, ForeachGroup):
            inner = [step_title(x, catalog) for x in st.steps if isinstance(x, BlockStep)]
            steps_list.append(f"For each item of **{st.over}**: " + "; ".join(inner))
        elif isinstance(st, BlockStep):
            b = catalog.blocks[st.tool]
            steps_list.append(f"{step_title(st, catalog)} (`{st.tool}`, {b.package})" + (f", only if `{st.when}`" if st.when else ""))
    file_list = []
    if flavour == "jupyter":
        file_list.append({"name": f"{s.name}.ipynb", "what": "the Jupyter notebook, with the explanation of every step."})
    else:
        file_list.append({"name": "workflow.py", "what": "the Python script that runs every step."})
        file_list.append({"name": "workflow.yml", "what": "the configuration: inputs, outputs and settings of every step."})
    file_list.append({"name": "environment.yml", "what": "the conda environment with all the dependencies."})
    file_list.append({"name": "README.md", "what": "this file."})
    file_list.append({"name": "biobb_spec.json", "what": "the recipe these files were generated from (see *Modify this workflow*)."})
    spec_json = json.dumps(s.model_dump(mode="json", exclude_none=True), indent=2) + "\n"
    excerpt = _spec_excerpt(s)
    custom = [st.name for st, _ in s.iter_steps() if isinstance(st, CodeStep) and st.origin != "curated" and flavour in st.flavours]
    wrapped = []
    for st in s.block_steps():
        n = catalog.blocks[st.tool].wrapped_software.get("name")
        if n and n.lower() not in ("in house", "in-house", "biobb") and n not in wrapped:
            wrapped.append(n)
    md_runs = rep.facts.get("md_runs", [])
    env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined, keep_trailing_newline=True)
    readme = env.get_template("README.md.j2").render(
        title=s.title, description=(s.description or "").strip()[:2000],
        flavour=flavour, based_on=s.based_on.split("/")[0] if s.based_on else None, version=__version__,
        release_set=catalog.release_set or "", built_at=catalog.built_at[:10], files=file_list, steps=steps_list,
        loops=[g.name for g in s.steps if isinstance(g, ForeachGroup)], inputs=s.inputs,
        parameters=[(k, json.dumps(v)) for k, v in s.parameters.items()], env_name=ename,
        pins=", ".join(f"`{d}`" for d in deps if d.startswith("biobb_")) or "none", notebook=f"{s.name}.ipynb",
        working_dir=(s.global_properties.get("working_dir_path") or s.name), md_runs=md_runs,
        sim_time=_fmt_time(rep.facts.get("simulated_time_ps", 0) or 0), custom_code=", ".join(custom),
        warnings=warnings[:20], wrapped=", ".join(wrapped), excerpt=excerpt,
        excerpt_fence="````" if excerpt and "```" in excerpt["json"] else "```",
    )
    files["README.md"] = readme
    files["biobb_spec.json"] = spec_json
    return Project(ok=True, report=rep, files=files, flavour=flavour)
