"""environment.yml for a generated project: exact biobb pins from the catalog + flavour extras."""

from __future__ import annotations

import re

import yaml

from biobb_mcp.catalog.model import Catalog
from biobb_mcp.render.common import extra_conda, packages_used
from biobb_mcp.spec import WorkflowSpec


def env_name(spec: WorkflowSpec) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "_", spec.name)


def render_env(spec: WorkflowSpec, catalog: Catalog, flavour: str, uses_viz: bool = False, uses_plot: bool = False) -> tuple[str, list[str]]:
    deps: list[str] = []
    for p in packages_used(spec, catalog, flavour):
        pk = catalog.packages.get(p)
        deps.append(f"{p}=={pk.version}" if pk else p)
    extras: list[str] = []
    if flavour == "jupyter":
        extras.append("jupyter")
        if uses_plot:
            extras.append("plotly")
        if uses_viz:
            extras.append("molviewspec>=1.8")
    extras += extra_conda(spec, flavour)
    if spec.based_on and flavour == "jupyter":
        wf = spec.based_on.split("/")[0]
        rec = catalog.workflows.get(wf)
        if rec:
            for d in rec.conda_extras:
                base = re.split(r"[<>=! ]", d)[0]
                if not any(re.split(r"[<>=! ]", x)[0] == base for x in extras):
                    extras.append(d)
    seen: set[str] = set()
    for d in extras:
        base = re.split(r"[<>=! ]", d)[0]
        if base not in seen and not any(re.split(r"[<>=! ]", x)[0] == base for x in deps):
            deps.append(d)
            seen.add(base)
    env = {"name": env_name(spec), "channels": ["conda-forge", "bioconda", "nodefaults"], "dependencies": deps}
    return yaml.safe_dump(env, sort_keys=False), deps
