"""Render a validated WorkflowSpec as a Jupyter notebook in the BioBB tutorial style."""

from __future__ import annotations

import nbformat
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

from biobb_mcp import __version__
from biobb_mcp.catalog.model import Catalog
from biobb_mcp.render import snippets
from biobb_mcp.render.common import (PLOT_EXTS, STRUCTURE_EXTS, ext_of, final_outputs, indent, packages_used,
                                     pyexpr, step_title, str_expr, string_params)
from biobb_mcp.spec import (BlockStep, CodeStep, ForeachGroup, WorkflowSpec, input_var, output_var, parse_ref)

AUX = {
    "jupyter": ("https://jupyter.org/", "Free software, open standards, and web services for interactive computing."),
    "molviewspec": ("https://molstar.org/mol-view-spec/", "Python toolkit to describe molecular scenes and display them with the Mol* viewer in notebooks."),
    "plotly": ("https://plot.ly/python/offline/", "Python interactive graphing library integrated in Jupyter notebooks."),
}
CITATION = ("Andrio, P., Hospital, A., Conejero, J. et al. BioExcel Building Blocks, a software library for "
            "interoperable biomolecular simulation workflows. *Sci Data* **6**, 169 (2019). "
            "https://doi.org/10.1038/s41597-019-0177-4")


class _Ctx:
    def __init__(self, spec: WorkflowSpec, catalog: Catalog):
        self.spec = spec
        self.catalog = catalog
        self.smap = spec.step_map()
        self.strings = string_params(spec) | {input_var(i) for i in spec.inputs}
        self.uses_viz = False
        self.uses_plot = False

    def ref(self, value: str, group: ForeachGroup | None) -> str:
        kind, a, b = parse_ref(value)
        if kind == "file":
            inp = next((i for i in self.spec.inputs if i.name == a), None)
            return input_var(inp) if inp else repr(a)
        if kind == "var":
            return a
        if kind == "dependency":
            prod, pgrp, _ = self.smap[a]
            var = output_var(prod, b)  # type: ignore[arg-type]
            return f"{var}[{group.var}]" if (pgrp is not None and group is not None) else var
        return repr(a)


def _block_code(ctx: _Ctx, st: BlockStep, group: ForeachGroup | None) -> str:
    b = ctx.catalog.blocks[st.tool]
    title = step_title(st, ctx.catalog)
    body: list[str] = []
    outs = [(k, v) for k, v in st.paths.items() if b.port(k) and b.port(k).io == "output"]
    ins = [(k, v) for k, v in st.paths.items() if b.port(k) and b.port(k).io == "input"]
    strings = ctx.strings | ({group.var} if group else set())
    if outs:
        body.append("# Create inputs/outputs")
        for k, v in outs:
            var = output_var(st, k)
            expr = str_expr(v, strings) if "{" in v else repr(v)
            if group:
                body.append(f"{var}[{group.var}] = str(Path(str({group.var})) / ({expr}))")
            else:
                if "/" in v:
                    body.append(f"Path({expr}).parent.mkdir(parents=True, exist_ok=True)")
                body.append(f"{var} = {expr}")
    if st.properties:
        body.append("# Create properties dict")
        body.append(f"prop = {pyexpr(st.properties, strings, indent=0)}")
    body.append("")
    body.append("# Create and launch bb")
    args = [f"{k}={ctx.ref(v, group)}" for k, v in ins]
    args += [f"{k}={output_var(st, k)}[{group.var}]" if group else f"{k}={output_var(st, k)}" for k, _ in outs]
    if st.properties:
        args.append("properties=prop")
    pad = " " * (len(st.tool) + 1)
    body.append(f"{st.tool}(" + (",\n" + pad).join(args) + ")")
    code = "\n".join(body)
    if group:
        loop = [f"for {group.var} in {group.over}:", f"    Path(str({group.var})).mkdir(exist_ok=True)", indent(code, 4)]
        decl = [f"{output_var(st, k)} = {{}}" for k, _ in outs]
        code = "\n".join(decl + loop)
    if st.when:
        code = f"if {st.when}:\n" + indent(code, 4)
    head = [f"# {title}", b.import_line]
    if group or any("/" in v for _, v in outs):
        head.append("from pathlib import Path")
    return "\n".join(head) + "\n\n" + code


def _block_md(ctx: _Ctx, st: BlockStep) -> str:
    if st.doc:
        return st.doc
    b = ctx.catalog.blocks[st.tool]
    title = step_title(st, ctx.catalog)
    docs = f"[{b.class_name or b.name}]({b.docs_url})" if b.docs_url else f"**{b.class_name or b.name}**"
    lines = [f'<a id="{st.name}"></a>', "***", f"## {title}", b.description.strip(), "***", "**Building Blocks** used:",
             f" - {docs} from **{b.module}**", "***"]
    if st.when:
        lines.insert(3, f"*Runs only when `{st.when}` is `True` (see the input parameters).*")
    return "\n".join(l for l in lines if l is not None)


def _viz_cells(ctx: _Ctx, st: BlockStep, group: ForeachGroup | None) -> list:
    if st.viz != "auto":
        return []
    b = ctx.catalog.blocks[st.tool]
    cells = []
    structs = [(k, v) for k, v in st.paths.items() if b.port(k) and b.port(k).io == "output" and ext_of(v) in STRUCTURE_EXTS]
    plots = [(k, v) for k, v in st.paths.items() if b.port(k) and b.port(k).io == "output" and ext_of(v) in PLOT_EXTS]
    for k, v in structs[:1]:
        var = output_var(st, k)
        target = f"{var}[{group.over}[0]]" if group else var
        code = snippets.structure_viewer(target, STRUCTURE_EXTS[ext_of(v)])
        if st.when:
            code = f"if {st.when}:\n" + indent(code, 4)
        cells.append(new_markdown_cell(f"### Visualizing the structure\nThe **{k}** of *{step_title(st, ctx.catalog)}*, with the **Mol\\*** viewer."))
        cells.append(new_code_cell(code))
        ctx.uses_viz = True
    for k, v in plots:
        var = output_var(st, k)
        code = snippets.xvg_plot(var, step_title(st, ctx.catalog), per_item=group is not None)
        if st.when:
            code = f"if {st.when}:\n" + indent(code, 4)
        cells.append(new_code_cell(code))
        ctx.uses_plot = True
    return cells


def _code_cell(ctx: _Ctx, st: CodeStep, group: ForeachGroup | None) -> str:
    code = st.code
    if st.origin != "curated":
        code = "# Custom code written for this workflow: review it before running.\n" + code
    if group:
        code = f"for {group.var} in {group.over}:\n" + indent(code, 4)
    if st.when:
        code = f"if {st.when}:\n" + indent(code, 4)
    return code


def render_notebook(spec: WorkflowSpec, catalog: Catalog, env_name: str, nb_file: str, warnings: list[str] | None = None) -> nbformat.NotebookNode:
    ctx = _Ctx(spec, catalog)
    body_cells: list = []
    toc: list[str] = []

    def add_step(st: BlockStep | CodeStep, group: ForeachGroup | None) -> None:
        if isinstance(st, CodeStep):
            if "jupyter" not in st.flavours:
                return
            if st.doc:
                body_cells.append(new_markdown_cell(st.doc))
            body_cells.append(new_code_cell(_code_cell(ctx, st, group)))
            src = st.code
            ctx.uses_viz |= "molviewspec" in src or "mvs." in src
            ctx.uses_plot |= "plotly" in src
            return
        body_cells.append(new_markdown_cell(_block_md(ctx, st)))
        body_cells.append(new_code_cell(_block_code(ctx, st, group)))
        body_cells.extend(_viz_cells(ctx, st, group))
        toc.append(f"[{step_title(st, catalog)}](#{st.name})" if not st.doc else step_title(st, catalog))

    for s in spec.steps:
        if isinstance(s, ForeachGroup):
            md = s.doc or "\n".join([f'<a id="{s.name}"></a>', "***", f"## {s.title or 'For each item of ' + s.over}",
                                     f"The next steps run once for every item of **{s.over}**, each in its own folder.",
                                     "Their outputs are dictionaries keyed by item."])
            body_cells.append(new_markdown_cell(md))
            for inner in s.steps:
                add_step(inner, s)
        else:
            add_step(s, None)

    # header
    pkgs = packages_used(spec, catalog, "jupyter")
    lines = [f"# {spec.title}", ""]
    if spec.description:
        lines += [spec.description.strip(), ""]
    lines += ["***", "## Settings", "", "### Biobb modules used", ""]
    for p in pkgs:
        pk = catalog.packages.get(p)
        lines.append(f" - [{p}]({pk.github if pk else ''}): {(pk.description if pk else '').strip()}")
    lines += ["", "### Auxiliary libraries used", ""]
    aux = ["jupyter"] + (["molviewspec"] if ctx.uses_viz else []) + (["plotly"] if ctx.uses_plot else [])
    for a in aux:
        url, desc = AUX[a]
        lines.append(f" - [{a}]({url}): {desc}")
    lines += ["", "### Conda Installation and Launch", "", "```console", "conda env create -f environment.yml",
              f"conda activate {env_name}", f"jupyter-notebook {nb_file}", "```", "", "***"]
    if toc:
        lines += ["## Pipeline steps", ""] + [f"{i}. {t}" for i, t in enumerate(toc, 1)] + ["", "***"]
    lines.append(f"*Generated by [biobb_mcp](https://github.com/bioexcel/biobb_mcp) {__version__} "
                 f"from the BioBB {catalog.release_set or ''} catalog ({catalog.built_at[:10]}).*")
    if warnings:
        lines += ["", "> **Notes from the generator**", ">"] + [f"> - {w}" for w in warnings[:15]]
    header = new_markdown_cell("\n".join(lines))

    # input parameters
    pcode = ["# Input parameters"] if spec.parameters else []
    for k, v in spec.parameters.items():
        pcode.append(f"{k} = {pyexpr(v, indent=len(k) + 3)}")
    if spec.inputs:
        pcode.append("")
        pcode.append("# Input files: put them next to this notebook (or change the paths)")
        for inp in spec.inputs:
            expr = str_expr(inp.name, string_params(spec)) if "{" in inp.name else repr(inp.name)
            note = f"  # {inp.description}" if inp.description else ""
            pcode.append(f"{input_var(inp)} = {expr}{note}")
    if not pcode:
        pcode = ["# This workflow has no input parameters"]
    pdoc = spec.parameters_doc or "\n".join(
        ['<a id="input"></a>', "## Input parameters", "**Input parameters** needed:"]
        + [f" - **{k}**: `{v!r}`" for k, v in spec.parameters.items()]
        + [f" - **{input_var(i)}**: path to *{i.name}*{(' (' + i.description + ')') if i.description else ''}"
           + (f", [example]({i.sample_url})" if i.sample_url else "") for i in spec.inputs])

    # outputs + citations
    outs = final_outputs(spec, catalog)
    olines = ['<a id="output"></a>', "## Output files", "", "Important **output files** generated:"]
    for st, port, var in outs[:30]:
        b = catalog.blocks[st.tool]
        p = b.port(port)
        olines.append(f" - **{var}** ({st.paths[port]}): {p.description if p else ''}")
    wrapped = []
    for st in spec.block_steps():
        ws = catalog.blocks[st.tool].wrapped_software
        name = ws.get("name")
        if name and name not in [w[0] for w in wrapped]:
            wrapped.append((name, ws.get("version", ""), ws.get("license", "")))
    clines = ["***", "## Citation", "", f"If you use this workflow, please cite: {CITATION}", ""]
    if wrapped:
        clines += ["Software wrapped by the building blocks used here (please cite them too):", ""]
        clines += [f" - {n} {v} ({l})" for n, v, l in wrapped]
    clines += ["", "## Questions & Comments", "",
               " - GitHub issues: [https://github.com/bioexcel/biobb](https://github.com/bioexcel/biobb)",
               " - BioExcel forum: [https://ask.bioexcel.eu/c/BioExcel-Building-Blocks-library](https://ask.bioexcel.eu/c/BioExcel-Building-Blocks-library)"]

    nb = new_notebook()
    nb.metadata["kernelspec"] = {"display_name": "Python 3 (ipykernel)", "language": "python", "name": "python3"}
    nb.metadata["language_info"] = {"name": "python"}
    nb.metadata["biobb_mcp"] = {"version": __version__, "catalog": catalog.built_at, "based_on": spec.based_on}
    nb.cells = [header, new_markdown_cell(pdoc), new_code_cell("\n".join(pcode))] + body_cells + \
        [new_markdown_cell("\n".join(olines)), new_markdown_cell("\n".join(clines))]
    return nb
