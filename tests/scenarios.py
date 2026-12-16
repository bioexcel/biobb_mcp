"""The acceptance scenarios of the plan, built the way an LLM would build them through the MCP tools.

A. Template: lysozyme in water, neutral and relaxed (biobb_wf_md_setup, stopped after NPT).
B. Modified template: 1AKI and 2LZM prepared the same way in a foreach, plus a code step plotting both energies.
C. New workflow without template: analysis of a GROMACS trajectory (md.xtc + md.tpr).
"""

from __future__ import annotations

import copy
from typing import Any

from biobb_mcp.catalog.load import with_template_refs
from biobb_mcp.catalog.model import Catalog

A_DROP = {"step18_mdrun", "step19_gmx_rms", "step20_gmx_rms", "code11_plot", "step21_gmx_rgyr", "code12_plot",
          "step22_gmx_image", "step23_gmx_trjconv_str", "code13_viz"}


def _template(catalog: Catalog) -> dict[str, Any]:
    t = catalog.workflows["biobb_wf_md_setup"].templates["jupyter"]
    return with_template_refs(t).model_dump(mode="json", exclude_none=True)


def scenario_a(catalog: Catalog) -> dict[str, Any]:
    spec = _template(catalog)
    spec.update(
        name="lysozyme_md_setup",
        title="Lysozyme MD setup: in water, neutral and relaxed",
        description=("Setup of hen egg-white lysozyme (PDB 1AKI) for molecular dynamics with GROMACS: the structure "
                     "is fixed, solvated in a cubic water box, neutralised with counter-ions, energy-minimised and "
                     "equilibrated (NVT and NPT, heavy atoms restrained). The production run input (TPR) is prepared "
                     "at the end."),
    )
    spec["steps"] = [s for s in spec["steps"] if s["name"] not in A_DROP]
    return spec


def scenario_b(catalog: Catalog) -> dict[str, Any]:
    tmpl = _template(catalog)
    by_name = {s["name"]: s for s in tmpl["steps"]}
    keep = ["step1_pdb", "step2_fix_side_chain", "step3_pdb2gmx", "step4_editconf", "step5_solvate", "step6_grompp",
            "step7_genion", "step8_grompp", "step9_mdrun", "step10_gmx_energy"]
    inner = []
    for n in keep:
        st = copy.deepcopy(by_name[n])
        st["viz"] = "none"
        for k, v in st["paths"].items():
            if not v.startswith(("file:", "dependency/", "var:")):
                st["paths"][k] = v.replace("{pdbCode}", "{protein}")
        st["properties"] = {k: ("{protein}" if v == "{pdbCode}" else v) for k, v in st.get("properties", {}).items()}
        inner.append(st)
    # keep only the protein: crystal structures may hold ligands that pdb2gmx cannot handle
    inner.insert(1, {"kind": "block", "name": "protein_only", "tool": "extract_molecule", "title": "Keep only the protein",
                     "paths": {"input_structure_path": "dependency/step1_pdb/output_pdb_path", "output_molecule_path": "{protein}_protein.pdb"},
                     "properties": {"molecule_type": "protein"}, "viz": "none"})
    inner[2]["paths"]["input_pdb_path"] = "dependency/protein_only/output_molecule_path"
    plot = {
        "kind": "code", "name": "compare_energies", "title": "Compare the minimisation of both proteins",
        "doc": "## Comparing both proteins\nPotential energy along the energy minimisation of every structure.",
        "code": (
            "import plotly.graph_objs as go\n"
            "fig = go.Figure()\n"
            "for code, path in output_min_ene_xvg.items():\n"
            "    x, y = [], []\n"
            "    for line in open(path):\n"
            "        if line.startswith(('#', '@')) or not line.strip():\n"
            "            continue\n"
            "        t, e = line.split()[:2]\n"
            "        x.append(float(t)); y.append(float(e))\n"
            "    fig.add_trace(go.Scatter(x=x, y=y, mode='lines', name=code))\n"
            "fig.update_layout(title='Energy minimisation', xaxis_title='Step', yaxis_title='Potential energy (kJ/mol)')\n"
            "fig.show()\n"
        ),
        "flavours": ["jupyter"],
    }
    return {
        "name": "lysozymes_compared", "title": "Two lysozymes prepared the same way",
        "description": "Hen egg-white lysozyme (1AKI) and T4 lysozyme (2LZM): protein only, fixed, solvated, neutralised and minimised; then both energies are compared.",
        "based_on": "biobb_wf_md_setup/jupyter",
        "parameters": {"pdb_codes": ["1AKI", "2LZM"]},
        "steps": [
            {"kind": "foreach", "name": "each_protein", "over": "pdb_codes", "var": "protein", "steps": inner},
            plot,
        ],
    }


def scenario_c() -> dict[str, Any]:
    traj = "dependency/centre/output_traj_path"
    return {
        "name": "trajectory_analysis", "title": "Analysis of a GROMACS trajectory",
        "description": "Centre the protein, then RMSD, RMSF and radius of gyration of the backbone, and clustering of the conformations.",
        "inputs": [{"name": "md.xtc", "description": "the trajectory"}, {"name": "md.tpr", "description": "the GROMACS run input of the simulation"}],
        "steps": [
            {"kind": "block", "name": "centre", "tool": "gmx_image", "title": "Centre the protein and remove PBC jumps",
             "paths": {"input_traj_path": "file:md.xtc", "input_top_path": "file:md.tpr", "output_traj_path": "md_centred.xtc"},
             "properties": {"center_selection": "Protein", "output_selection": "Protein", "pbc": "mol", "center": True, "ur": "compact"}},
            {"kind": "block", "name": "rmsd", "tool": "gmx_rms", "title": "Backbone RMSD",
             "paths": {"input_structure_path": "file:md.tpr", "input_traj_path": traj, "output_xvg_path": "rmsd.xvg"},
             "properties": {"selection": "Backbone"}},
            {"kind": "block", "name": "rmsf", "tool": "gmx_rmsf", "title": "Backbone RMSF",
             "paths": {"input_structure_path": "file:md.tpr", "input_traj_path": traj, "output_xvg_path": "rmsf.xvg"},
             "properties": {"selection": "Backbone"}},
            {"kind": "block", "name": "rgyr", "tool": "gmx_rgyr", "title": "Radius of gyration",
             "paths": {"input_structure_path": "file:md.tpr", "input_traj_path": traj, "output_xvg_path": "rgyr.xvg"},
             "properties": {"selection": "Backbone"}},
            {"kind": "block", "name": "clusters", "tool": "gmx_cluster", "title": "Cluster the conformations",
             "paths": {"input_structure_path": "file:md.tpr", "input_traj_path": traj, "output_pdb_path": "clusters.pdb"},
             "properties": {"fit_selection": "Backbone", "output_selection": "Protein", "method": "linkage", "cutoff": 0.1}},
        ],
    }
