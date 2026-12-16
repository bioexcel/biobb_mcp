#!/usr/bin/env python3
"""Write the conda environment for the e2e run: the union of the environment.yml files generated for A-C."""

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from biobb_mcp.catalog.load import load_catalog  # noqa: E402
from biobb_mcp.render.project import render_project  # noqa: E402
from tests.scenarios import scenario_a, scenario_b, scenario_c  # noqa: E402

cat = load_catalog()
deps: list[str] = []
for spec in (scenario_a(cat), scenario_b(cat), scenario_c()):
    for flavour in ("jupyter", "python"):
        env = yaml.safe_load(render_project(spec, cat, flavour).files["environment.yml"])
        deps += [d for d in env["dependencies"] if d not in deps]
out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "tests" / "e2e" / "work" / "environment.yml")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(yaml.safe_dump({"name": "biobb_mcp_e2e", "channels": ["conda-forge", "bioconda", "nodefaults"],
                               "dependencies": deps + ["nbconvert"]}, sort_keys=False))
print(out)
