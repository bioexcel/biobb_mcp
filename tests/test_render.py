import ast
import json

import nbformat
import pytest
import yaml

from biobb_mcp.catalog.load import data_dir
from biobb_mcp.catalog.templates import _is_colab_cell
from biobb_mcp.render.project import render_project
from tests.scenarios import scenario_a, scenario_b, scenario_c


def _parse_cell(src: str) -> ast.Module:
    return ast.parse("\n".join((l[: len(l) - len(l.lstrip())] + "pass") if l.lstrip().startswith(("!", "%")) else l
                               for l in src.splitlines()))


def _block_calls(src: str, blocks: set[str]) -> list[str]:
    out: list[str] = []

    class V(ast.NodeVisitor):
        def visit_Call(self, node):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
            if name in blocks:
                out.append(name)
            self.generic_visit(node)

    V().visit(_parse_cell(src))
    return out


def test_templates_round_trip(catalog):
    """Rendering a curated template calls the same blocks in the same order as the original."""
    blocks = set(catalog.blocks)
    wf_dir = data_dir() / "workflows"
    for r in catalog.workflows.values():
        for flavour, spec in r.templates.items():
            pr = render_project(spec, catalog, flavour)
            assert pr.ok, (r.name, flavour)
            if flavour == "python":
                orig = _block_calls((wf_dir / r.name / "workflow.py").read_text(), blocks)
                new = _block_calls(pr.files["workflow.py"], blocks)
            else:
                nb = json.loads((wf_dir / r.name / "notebook.ipynb").read_text())
                orig = [c for cell in nb["cells"] if cell["cell_type"] == "code" and not _is_colab_cell("".join(cell["source"]))
                        for c in _block_calls("".join(cell["source"]), blocks)]
                nb2 = json.loads(pr.files[f"{spec.name}.ipynb"])
                new = [c for cell in nb2["cells"] if cell["cell_type"] == "code" for c in _block_calls("".join(cell["source"]), blocks)]
            assert orig == new, (r.name, flavour)


@pytest.mark.parametrize("flavour", ["jupyter", "python"])
@pytest.mark.parametrize("which", ["a", "b", "c"])
def test_scenarios_render(catalog, flavour, which):
    spec = {"a": scenario_a, "b": scenario_b}.get(which, lambda c: scenario_c())(catalog)
    pr = render_project(spec, catalog, flavour)
    assert pr.ok, pr.report.as_dict()
    assert {"environment.yml", "README.md", "biobb_spec.json"} <= set(pr.files)
    env = yaml.safe_load(pr.files["environment.yml"])
    assert env["channels"] == ["conda-forge", "bioconda", "nodefaults"]
    pins = [d for d in env["dependencies"] if d.startswith("biobb_")]
    assert pins and all("==" in d for d in pins)
    if flavour == "jupyter":
        nb = nbformat.reads(pr.files[f"{spec['name']}.ipynb"], as_version=4)
        nbformat.validate(nb)
        for c in nb.cells:
            if c.cell_type == "code":
                _parse_cell(c.source)
        assert "jupyter" in env["dependencies"]
    else:
        ast.parse(pr.files["workflow.py"])
        conf = yaml.safe_load(pr.files["workflow.yml"])
        assert conf["global_properties"]["working_dir_path"] == spec["name"]
        for k, v in conf.items():
            if k != "global_properties":
                assert "tool" in v
    # the spec in the bundle can be given back as is
    back = json.loads(pr.files["biobb_spec.json"])
    assert render_project(back, catalog, flavour).ok


def test_values_cannot_inject_code(catalog):
    evil = "x'); import os; os.system('echo pwned'); ('"
    spec = scenario_c()
    spec["parameters"] = {"label": evil}
    spec["steps"][1]["properties"]["selection"] = "Backbone"
    spec["steps"][4]["properties"]["method"] = "linkage"
    spec["title"] = evil
    spec["description"] = evil + "\n```\nimport os\n```"
    for flavour in ("jupyter", "python"):
        pr = render_project(spec, catalog, flavour)
        assert pr.ok, pr.report.as_dict()
        sources = [pr.files["workflow.py"]] if flavour == "python" else [
            c.source for c in nbformat.reads(pr.files[f"{spec['name']}.ipynb"], as_version=4).cells if c.cell_type == "code"]
        for src in sources:
            tree = ast.parse(src)
            calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "system"]
            assert not calls, src


def test_python_flavour_loop_uses_prefix(catalog):
    pr = render_project(scenario_b(catalog), catalog, "python")
    py = pr.files["workflow.py"]
    assert "conf.get_paths_dic(prefix=str(protein))" in py
    assert "prop['step1_pdb']['pdb_code'] = protein" in py
    conf = yaml.safe_load(pr.files["workflow.yml"])
    assert conf["global_properties"]["pdb_codes"] == ["1AKI", "2LZM"]
    import re
    assert not re.search(r"\{[A-Za-z_]\w*\}", json.dumps(conf))  # no placeholders left in workflow.yml


def test_no_tutorial_install_instructions(catalog):
    """Template texts must not carry the tutorial repo's own install section (git clone ...)."""
    for r in catalog.workflows.values():
        for flavour, spec in r.templates.items():
            pr = render_project(spec, catalog, flavour)
            readme = pr.files["README.md"]
            assert "git clone" not in readme, (r.name, flavour)
            assert readme.count("conda env create") == 1, (r.name, flavour)
            if flavour == "jupyter":
                header = nbformat.reads(pr.files[f"{spec.name}.ipynb"], as_version=4).cells[0].source
                assert "git clone" not in header and header.count("conda env create") == 1, r.name


def _spec_steps(spec: dict):
    for st in spec["steps"]:
        yield st
        yield from st.get("steps", [])


def test_readme_documents_biobb_spec(catalog):
    """The README explains biobb_spec.json with an excerpt that is really a step of that file."""
    import re
    specs = [(f"{r.name}/{fl}", sp, fl) for r in catalog.workflows.values() for fl, sp in r.templates.items()]
    scen = {"a": scenario_a(catalog), "b": scenario_b(catalog), "c": scenario_c()}
    specs += [(f"scenario_{k}/{fl}", sp, fl) for k, sp in scen.items() for fl in ("jupyter", "python")]
    for label, spec, flavour in specs:
        pr = render_project(spec, catalog, flavour)
        assert pr.ok, label
        readme = pr.files["README.md"]
        section = readme.split("## Modify this workflow", 1)[1].split("\n## ", 1)[0]
        m = re.search(r"(`{3,4})json\n(.*?)\n\1\n", section, re.S)
        assert m, label
        shown = json.loads(m.group(2))
        full = next(st for st in _spec_steps(json.loads(pr.files["biobb_spec.json"])) if st.get("name") == shown["name"])
        assert all(full[k] == v for k, v in shown.items()), label
        assert "give this file back" in section, label
