"""The BioBB MCP server.

    biobb-mcp                                   # stdio (local clients)
    biobb-mcp --transport streamable-http --port 8000 --download-url https://host/biobb-mcp/downloads
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Literal

import yaml
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from biobb_mcp import __version__
from biobb_mcp.bundles import BundleStore
from biobb_mcp.catalog.load import load_catalog, resolve_template_refs, with_template_refs
from biobb_mcp.catalog.model import Block, Catalog
from biobb_mcp.catalog.search import search_blocks as _search_blocks
from biobb_mcp.catalog.search import search_workflows as _search_workflows
from biobb_mcp.codeinfo import analyze
from biobb_mcp.render.project import render_project
from biobb_mcp.spec import CodeStep, WorkflowSpec, input_var, output_var
from biobb_mcp.validate import validate

KNOWLEDGE = Path(__file__).parent / "knowledge"

INSTRUCTIONS = """\
Build runnable BioExcel Building Blocks (BioBB) workflows from a user's request: a Jupyter notebook, or a pure \
Python workflow (workflow.py + workflow.yml), always with environment.yml and README.md. The catalog covers every \
active BioBB package and the curated BioBB workflows (biobb_workflows).

How to work:
1. Clarify only what changes the workflow: the input (a PDB code to fetch, or a file the user has), the flavour \
(jupyter or python), and scientific choices the request leaves open (salt, force field, simulation length). \
biobb://protocol-hints says what common phrases mean ("neutral", "relaxed", "in water"...).
2. search_workflows. If a curated workflow fits closely, get_workflow(name, flavour) and adapt its spec: change \
parameters and properties, add, remove or replace steps. Keep "@template" in doc and code fields you do not change.
3. If none fits, compose a new spec from blocks: search_blocks (also with consumes/produces file formats), then \
get_block for each block's file arguments and properties. Curated workflows can still be partly reused.
4. validate_workflow and fix every error; the hints say how. Warnings are shown to the user.
5. generate_project, then give the user the download links and the install and run commands from the result.
Never invent block names, file arguments or properties: use only what get_block returns. Prefer blocks to code \
steps; use code steps only for glue (custom plots, combining loop results).\
"""

SPEC_GUIDE = """\
WorkflowSpec (JSON): {name, title, description, based_on?, parameters{}, inputs[], global_properties{}, steps[]}.
- parameters: values the user may change, e.g. {"pdbCode": "1AKI"}; lists can drive loops; booleans can gate steps.
- inputs: files the user provides: [{"name": "structure.pdb", "description": "..."}].
- steps: in execution order, each one of:
  * {"kind": "block", "name": "step3_pdb2gmx", "tool": "pdb2gmx", "paths": {port: value}, "properties": {...},
     "title"?, "doc"?, "when"?: <boolean parameter>, "viz"?: "auto"|"none"}
    Input port values: "file:<input name>", "dependency/<earlier step>/<output port>", or "var:<variable>".
    Output port values: a file name, e.g. "{pdbCode}_pdb2gmx.gro". {placeholders} may use parameters and the loop variable.
  * {"kind": "code", "name": ..., "code": "<python>", "flavours": ["jupyter","python"], "title"?, "doc"?}:
    glue only; it may read parameters, input variables and output variables (<step>_<port without output_/_path>,
    e.g. step3_pdb2gmx_gro) of earlier steps. No shell escapes.
  * {"kind": "foreach", "name": ..., "over": <list parameter>, "var": "item", "steps": [block/code steps]}:
    runs its steps once per item, one folder per item; after the loop, its output variables are dicts keyed by item.
- based_on "<workflow>/<flavour>": set by get_workflow; "@template" in doc/code means "keep the curated text".\
"""


class State:
    def __init__(self, catalog: Catalog, bundles: BundleStore, allow_local_write: bool):
        self.catalog = catalog
        self.bundles = bundles
        self.allow_local_write = allow_local_write


_state: State | None = None


def state() -> State:
    global _state
    if _state is None:
        bundles_dir = Path(os.environ.get("BIOBB_MCP_BUNDLES_DIR", Path.home() / ".cache" / "biobb_mcp" / "bundles"))
        _state = State(load_catalog(os.environ.get("BIOBB_MCP_DATA") or None),
                       BundleStore(bundles_dir, os.environ.get("BIOBB_MCP_DOWNLOAD_URL") or None,
                                   float(os.environ.get("BIOBB_MCP_BUNDLE_TTL_DAYS", "30"))),
                       os.environ.get("BIOBB_MCP_ALLOW_LOCAL_WRITE") == "1")
    return _state


def _short(text: str, n: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _block_summary(b: Block) -> dict[str, Any]:
    return {
        "name": b.name, "package": b.package, "description": _short(b.description, 220),
        "inputs": {p.name: p.exts for p in b.inputs}, "outputs": {p.name: p.exts for p in b.outputs},
    }


RO = ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True)

mcp = MCPServer(
    name="biobb",
    title="BioExcel Building Blocks",
    instructions=INSTRUCTIONS,
    version=__version__,
    website_url="https://github.com/bioexcel/biobb_mcp",
)


@mcp.tool(annotations=RO)
def list_packages() -> dict[str, Any]:
    """List the active BioBB packages (one line each), with their versions and how many blocks they have."""
    cat = state().catalog
    return {
        "release_set": cat.release_set, "catalog_built": cat.built_at,
        "packages": [{"name": p.name, "version": p.version, "blocks": len(p.blocks), "description": _short(p.description, 160)}
                     for p in cat.packages.values()],
        "not_included": cat.skipped,
    }


@mcp.tool(annotations=RO)
def search_blocks(query: str = "", consumes: str | None = None, produces: str | None = None,
                  package: str | None = None, limit: int = 10) -> dict[str, Any]:
    """Find building blocks by words and/or file formats.

    query: what the block should do ("build gromacs topology", "add ions", "rmsd").
    consumes / produces: a file extension the block must take as input / write as output ("xtc", "pdb", "tpr").
    package: restrict to one package (e.g. "biobb_analysis").
    Returns name, package, short description and the formats of its inputs and outputs; use get_block for details.
    """
    cat = state().catalog
    res = _search_blocks(cat, query, consumes, produces, package, max(1, min(limit, 50)))
    return {"results": [_block_summary(b) | {"score": round(s, 2)} for b, s in res],
            "hint": None if res else "No match: try other words, a file format with consumes/produces, or list_packages."}


@mcp.tool(annotations=RO)
def get_block(name: str, full_schema: bool = False) -> dict[str, Any]:
    """Everything needed to use one block: its file arguments (ports) with formats, its properties (type, default,
    allowed values), the Python import, examples, and how curated workflows chain it (which blocks usually come
    before and after it). full_schema=true also returns the raw JSON schema."""
    cat = state().catalog
    b = cat.blocks.get(name)
    if b is None:
        import difflib
        return {"error": f"unknown block {name!r}", "did_you_mean": difflib.get_close_matches(name, list(cat.blocks), n=5, cutoff=0.5)}
    u = cat.usage.get(name)
    out: dict[str, Any] = {
        "name": b.name, "package": b.package, "version": cat.packages[b.package].version if b.package in cat.packages else None,
        "import": b.import_line, "description": b.description, "wraps": b.wrapped_software, "docs": b.docs_url,
        "ports": [{"name": p.name, "io": p.io, "required": p.required, "formats": p.exts, "description": _short(p.description, 160)} for p in b.ports],
        "properties": [
            {k: v for k, v in {"name": p.name, "type": p.type, "default": p.default, "enum": p.enum, "min": p.min, "max": p.max,
                               "description": _short(p.description, 220)}.items() if v not in (None, [])}
            for p in b.properties if not p.common
        ],
        "common_properties": "restart, remove_tmp, sandbox_path, container_* and other biobb_common properties are also accepted.",
        "examples": [{"source": e.source, "text": e.text} for e in b.examples[:2]],
    }
    if u:
        out["usage"] = {"usually_after": u.after, "usually_before": u.before, "curated_workflows": u.workflows[:10],
                        "property_examples": [{"workflow": e.workflow, "properties": e.properties} for e in u.property_examples[:3]]}
    if full_schema:
        p = Path(os.environ.get("BIOBB_MCP_DATA") or (Path(__file__).parent / "data")) / "schemas" / b.package / f"{b.name}.json"
        if p.exists():
            out["schema"] = json.loads(p.read_text())
    return out


@mcp.tool(annotations=RO)
def search_workflows(query: str, limit: int = 5) -> dict[str, Any]:
    """Find curated BioBB workflows that match a request. Each result has a fit ("close", "partial", "weak"): with a
    close fit, adapt it (get_workflow); otherwise compose a new workflow from blocks, reusing parts if useful."""
    cat = state().catalog
    res = _search_workflows(cat, query, max(1, min(limit, 19)))
    out = []
    for r, score, matched, total in res:
        frac = matched / total if total else 0
        fit = "close" if frac >= 0.75 else ("partial" if frac >= 0.4 else "weak")
        out.append({"name": r.name, "title": r.title, "fit": fit, "summary": _short(r.summary, 300), "kind": r.kind,
                    "flavours": list(r.templates), "packages": r.packages, "steps": len(r.tools)})
    return {"results": out, "hint": "No curated workflow matched: compose one with search_blocks/get_block." if not out else None}


@mcp.tool(annotations=RO)
def get_workflow(name: str, flavour: Literal["jupyter", "python"] = "jupyter", include_docs: bool = False,
                 include_code: bool = False) -> dict[str, Any]:
    """A curated workflow as an editable WorkflowSpec template (for the given flavour), with its parameters, inputs
    and step list. Curated texts and code come back as "@template" unless include_docs / include_code are true:
    keep "@template" for steps you leave unchanged. Each code step lists the variables it reads and defines, so you
    know what removing a step breaks."""
    cat = state().catalog
    r = cat.workflows.get(name)
    if r is None:
        import difflib
        return {"error": f"unknown workflow {name!r}", "did_you_mean": difflib.get_close_matches(name, list(cat.workflows), n=5, cutoff=0.4)}
    sp = r.templates.get(flavour)
    if sp is None:
        return {"error": f"{name} has no {flavour} template", "flavours": list(r.templates),
                "hint": "use the other flavour's template: generate_project renders any spec in both flavours, skipping code steps of the other flavour"}
    out_spec = sp.model_copy(deep=True)
    if not include_docs or not include_code:
        refd = with_template_refs(out_spec)
        for (a, _), (b, _) in zip(out_spec.iter_steps(), refd.iter_steps()):
            if not include_docs:
                a.doc = b.doc
            if not include_code and isinstance(a, CodeStep):
                a.code = b.code
        if not include_docs:
            out_spec.parameters_doc = refd.parameters_doc
    steps = []
    for st, grp in sp.iter_steps():
        row: dict[str, Any] = {"name": st.name, "kind": st.kind, "in_loop": grp.name if grp else None}
        if isinstance(st, CodeStep):
            info = analyze(st.code, strip_shell=True)
            row.update({"title": st.title, "flavours": st.flavours, "reads": sorted(info.reads)[:20], "defines": sorted(info.defines)[:20]})
        else:
            row.update({"tool": st.tool, "title": st.title, "outputs": {k: output_var(st, k) for k, v in st.paths.items()
                                                                         if not v.startswith(("file:", "dependency/", "var:"))}})
        steps.append({k: v for k, v in row.items() if v is not None})
    return {
        "name": r.name, "title": r.title, "summary": r.summary, "kind": r.kind, "notebook": r.notebook_url,
        "parameters": sp.parameters, "inputs": [{"name": i.name, "variable": input_var(i), "sample_url": i.sample_url} for i in sp.inputs],
        "steps": steps, "notes": r.notes[:10],
        "spec": json.loads(out_spec.model_dump_json(exclude_none=True)),
        "spec_guide": SPEC_GUIDE,
    }


VALIDATE_DOC = """Check a WorkflowSpec against the catalog before generating it: blocks, file arguments and formats, wiring
between steps, properties and allowed values, loops, code steps. Fix every error; warnings go to the user.

""" + SPEC_GUIDE


@mcp.tool(annotations=RO, description=VALIDATE_DOC)
def validate_workflow(spec: WorkflowSpec, flavour: Literal["jupyter", "python", "both"] = "both") -> dict[str, Any]:
    flavours = ["jupyter", "python"] if flavour == "both" else [flavour]
    return validate(spec, state().catalog, flavours).as_dict()


GENERATE_DOC = """Validate and render a project, and store it for download: the notebook (jupyter) or workflow.py + workflow.yml
(python), plus environment.yml, README.md and biobb_spec.json. Returns download links (each file and a zip).

Give either a spec, or a curated template name (with optional parameters) to get that workflow as it is.
return_contents=true also returns the file texts (large). output_dir writes the files locally (only when the
server runs locally with writing enabled).

""" + SPEC_GUIDE


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
          description=GENERATE_DOC)
def generate_project(flavour: Literal["jupyter", "python"] = "jupyter", spec: WorkflowSpec | None = None,
                     template: str | None = None, parameters: dict[str, Any] | None = None,
                     return_contents: bool = False, output_dir: str | None = None) -> dict[str, Any]:
    st = state()
    cat = st.catalog
    if spec is None:
        if not template:
            return {"ok": False, "errors": [{"where": "spec", "message": "give a spec or a template name"}]}
        r = cat.workflows.get(template)
        if r is None or not r.templates:
            return {"ok": False, "errors": [{"where": "template", "message": f"unknown workflow {template!r}"}]}
        base = r.templates.get(flavour) or next(iter(r.templates.values()))
        spec = base.model_copy(deep=True)
        for k, v in (parameters or {}).items():
            if k not in spec.parameters:
                return {"ok": False, "errors": [{"where": f"parameters.{k}", "message": f"{template} has no parameter {k!r}",
                                                 "hint": f"parameters: {', '.join(spec.parameters) or 'none'}"}]}
            spec.parameters[k] = v
    project = render_project(spec, cat, flavour)
    rep = project.report.as_dict()
    if not project.ok:
        return {"ok": False, "errors": rep["errors"], "warnings": rep["warnings"]}
    name = project.report.spec.name if project.report.spec else "biobb_project"
    result: dict[str, Any] = {"ok": True, "project": name, "flavour": flavour, "warnings": rep["warnings"], "summary": rep["summary"]}
    if output_dir:
        if not st.allow_local_write:
            return {"ok": False, "errors": [{"where": "output_dir", "message": "this server does not write local files; use the download links"}]}
        d = Path(output_dir).expanduser().resolve()
        d.mkdir(parents=True, exist_ok=True)
        existing = [f for f in project.files if (d / f).exists()]
        if existing:
            return {"ok": False, "errors": [{"where": "output_dir", "message": f"would overwrite {', '.join(existing)}", "hint": "use another folder"}]}
        for f, text in project.files.items():
            (d / f).write_text(text)
        result["written_to"] = str(d)
        result["files"] = sorted(project.files)
    else:
        bid, files, expires = st.bundles.create(project.files, name)
        zipf = files[-1]
        result.update({
            "bundle_id": bid,
            "files": [{"name": f.name, "size": f.size, "url": f.url, "resource": f.uri} for f in files[:-1]],
            "zip": {"name": zipf.name, "url": zipf.url, "resource": zipf.uri},
            "expires": time.strftime("%Y-%m-%d", time.gmtime(expires)),
        })
    env = "environment.yml"
    result["how_to_run"] = (
        f"conda env create -f {env} && conda activate {name} && "
        + (f"jupyter-notebook {name}.ipynb" if flavour == "jupyter" else "python workflow.py --config workflow.yml")
    )
    if return_contents:
        result["contents"] = project.files
    return result


# -- resources -------------------------------------------------------------------------------

@mcp.resource("biobb://packages", mime_type="application/json", description="Active BioBB packages and versions")
def res_packages() -> str:
    return json.dumps(list_packages(), indent=1)


@mcp.resource("biobb://blocks/{name}", mime_type="application/json", description="Summary of a building block (as get_block)")
def res_block(name: str) -> str:
    return json.dumps(get_block(name), indent=1)


@mcp.resource("biobb://workflows/{name}/{file}", description="Files of a curated workflow: README.md, workflow.yml, workflow.py, notebook.ipynb, environment.yml")
def res_workflow_file(name: str, file: str) -> str:
    if file not in ("README.md", "workflow.yml", "workflow.py", "workflow.env.yml", "notebook.ipynb", "environment.yml"):
        raise ValueError("unknown file")
    if name not in state().catalog.workflows:
        raise ValueError("unknown workflow")
    p = Path(os.environ.get("BIOBB_MCP_DATA") or (Path(__file__).parent / "data")) / "workflows" / name / file
    return p.read_text()


@mcp.resource("biobb://protocol-hints", mime_type="application/yaml", description="What common requests mean in BioBB terms (neutral, relaxed, in water...)")
def res_hints() -> str:
    return (KNOWLEDGE / "protocol_hints.yml").read_text()


@mcp.resource("biobb://spec-schema", mime_type="application/json", description="JSON schema of the WorkflowSpec")
def res_spec_schema() -> str:
    return json.dumps(WorkflowSpec.model_json_schema(), indent=1)


@mcp.resource("biobb://bundles/{bundle_id}/{name}", description="A file of a generated project")
def res_bundle(bundle_id: str, name: str) -> str:
    p = state().bundles.path(bundle_id, name)
    if p is None or name.endswith(".zip"):
        raise ValueError("unknown or expired file")
    return p.read_text()


# -- prompt ----------------------------------------------------------------------------------

@mcp.prompt(title="Build a BioBB workflow")
def build_workflow(request: str, flavour: str = "jupyter") -> str:
    """Turn a plain-language request into a runnable BioBB project."""
    hints = (KNOWLEDGE / "protocol_hints.yml").read_text()
    return (f"Build a BioBB {flavour} project for this request:\n\n{request}\n\n{INSTRUCTIONS}\n\n"
            f"What common phrases mean:\n{hints}\n\n{SPEC_GUIDE}")


# -- HTTP extras -----------------------------------------------------------------------------

@mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
async def health(request):  # type: ignore[no-untyped-def]
    from starlette.responses import JSONResponse
    cat = state().catalog
    return JSONResponse({"status": "ok", "version": __version__, "catalog": cat.built_at, "release_set": cat.release_set,
                         "packages": len(cat.packages), "blocks": len(cat.blocks), "workflows": len(cat.workflows)})


LANDING = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>BioBB MCP server</title>
<link rel="icon" type="image/png" href="static/biobb_icon.png">
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#1f2933}}
code,pre{{background:#f3f4f6;border-radius:4px}}pre{{padding:.75rem;overflow:auto}}code{{padding:.1rem .3rem}}h2{{margin-top:2rem}}header img{{display:block;height:75px;width:auto;margin-bottom:.5rem}}</style>
</head><body>
<header><a href="https://mmb.irbbarcelona.org/biobb/"><img src="static/biobb_logo.png" alt="BioExcel Building Blocks (biobb)" width="241" height="75"></a></header>
<h1>BioExcel Building Blocks: MCP server</h1>
<p>Ask an AI assistant for a BioBB workflow in plain words ("I have the lysozyme structure and I want it in water,
neutral and relaxed, as a Jupyter notebook") and get a ready-to-run project: the notebook (or a Python workflow),
<code>environment.yml</code> and <code>README.md</code>. Catalog: BioBB {release_set}, {packages} packages, {blocks} blocks,
{workflows} curated workflows (built {built}).</p>
<h2>Connect</h2>
<p>MCP endpoint: <code>{mcp_url}</code></p>
<p>Each client keeps its own list: a server added to Claude Code does not appear among the claude.ai or Claude
Desktop connectors.</p>
<ul>
<li><b>Claude Code</b>: <code>claude mcp add --scope user --transport http biobb {mcp_url}</code>, then start a new session.</li>
<li><b>claude.ai / Claude Desktop</b>, Pro or Max: Settings &rarr; Connectors &rarr; <i>Add custom connector</i>, and paste the endpoint.
On <b>Team or Enterprise</b> plans the button is disabled for members. An organization owner adds the connector once
(Organization settings &rarr; Connectors &rarr; Add &rarr; Custom &rarr; Web, no authentication), and each member
then connects it from their own Settings &rarr; Connectors
(<a href="https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp">help</a>).</li>
<li><b>VS Code</b>: Command Palette &rarr; <i>MCP: Add Server</i> &rarr; HTTP, and paste the endpoint. By hand, create
<code>.vscode/mcp.json</code> in your project with <code>{{"servers": {{"biobb": {{"type": "http", "url": "{mcp_url}"}}}}}}</code>.</li>
<li><b>ChatGPT</b>: developer mode &rarr; add a connector with the endpoint.</li>
</ul>
<h2>Privacy</h2>
<p>The server never receives your structures or data: projects reference your files by name. It keeps the generated
projects for {ttl} days so you can download them, and logs only which tool was called, when, and how long it took.
It never runs the generated code.</p>
<p><a href="https://github.com/bioexcel/biobb_mcp">Source code and documentation</a> &middot;
<a href="https://mmb.irbbarcelona.org/biobb/">BioExcel Building Blocks</a></p>
</body></html>
"""


@mcp.custom_route("/", methods=["GET"], include_in_schema=False)
async def landing(request):  # type: ignore[no-untyped-def]
    from starlette.responses import HTMLResponse
    cat = state().catalog
    public = os.environ.get("BIOBB_MCP_PUBLIC_URL") or str(request.base_url).rstrip("/")
    ttl = os.environ.get("BIOBB_MCP_BUNDLE_TTL_DAYS", "30")
    return HTMLResponse(LANDING.format(release_set=cat.release_set or "", packages=len(cat.packages), blocks=len(cat.blocks),
                                       workflows=len(cat.workflows), built=cat.built_at[:10], mcp_url=public + "/mcp", ttl=ttl))


STATIC = Path(__file__).parent / "static"
STATIC_FILES = {"biobb_logo.png": "image/png", "biobb_icon.png": "image/png"}


@mcp.custom_route("/static/{name}", methods=["GET"], include_in_schema=False)
async def static_file(request):  # type: ignore[no-untyped-def]
    from starlette.responses import FileResponse, PlainTextResponse
    name = request.path_params["name"]
    if name not in STATIC_FILES:  # fixed list: no path handling at all
        return PlainTextResponse("Not found", status_code=404)
    return FileResponse(STATIC / name, media_type=STATIC_FILES[name], headers={"Cache-Control": "public, max-age=86400"})


def _start_cleanup(every_hours: float = 6) -> None:
    import threading

    def loop() -> None:
        while True:
            try:
                state().bundles.cleanup()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(every_hours * 3600)

    threading.Thread(target=loop, name="bundle-cleanup", daemon=True).start()


def _add_download_route() -> None:
    @mcp.custom_route("/downloads/{bundle_id}/{name}", methods=["GET"], include_in_schema=False)
    async def download(request):  # type: ignore[no-untyped-def]
        from starlette.responses import FileResponse, PlainTextResponse
        p = state().bundles.path(request.path_params["bundle_id"], request.path_params["name"])
        if p is None:
            return PlainTextResponse("Not found or expired", status_code=404)
        from biobb_mcp.bundles import MIME
        return FileResponse(p, media_type=MIME.get(p.suffix, "text/plain"), filename=p.name)


class NoEventStream:
    """Answer GET (and HEAD) on the MCP endpoint with 405 Method Not Allowed.

    The server is stateless (stateless_http=True): it never pushes messages, so it has no event stream to offer. The
    MCP specification says such a server answers a GET on the endpoint with 405; the MCP library would instead open an
    event stream that never carries anything and stays open as long as the client waits. Behind a proxy that holds
    back responses until it has some data (compression, buffering), the client doesn't even get the headers.
    Everything else goes to the MCP app unchanged.
    """

    def __init__(self, app, path: str = "/mcp"):  # type: ignore[no-untyped-def]
        self.app = app
        self.path = path.rstrip("/") or "/"

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD") and (scope["path"].rstrip("/") or "/") == self.path:
            from starlette.responses import JSONResponse
            response = JSONResponse(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32000, "message": "Method Not Allowed: this server has no event stream; send requests with POST"}},
                status_code=405, headers={"Allow": "POST"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="BioBB MCP server")
    ap.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--path", default="/mcp", help="MCP endpoint path (HTTP)")
    ap.add_argument("--data", help="catalog folder (default: the snapshot shipped with the package)")
    ap.add_argument("--bundles-dir", help="where generated projects are stored")
    ap.add_argument("--download-url", help="public base URL of the bundles folder, e.g. https://host/biobb-mcp/downloads")
    ap.add_argument("--serve-downloads", action="store_true", help="serve the bundles at /downloads (HTTP; for development and CI)")
    ap.add_argument("--allow-local-write", action="store_true", help="let generate_project write to output_dir (local use)")
    a = ap.parse_args(argv)
    if a.data:
        os.environ["BIOBB_MCP_DATA"] = a.data
    if a.bundles_dir:
        os.environ["BIOBB_MCP_BUNDLES_DIR"] = a.bundles_dir
    if a.serve_downloads and not a.download_url:
        a.download_url = f"http://{a.host}:{a.port}/downloads"
    if a.download_url:
        os.environ["BIOBB_MCP_DOWNLOAD_URL"] = a.download_url
    if a.allow_local_write:
        os.environ["BIOBB_MCP_ALLOW_LOCAL_WRITE"] = "1"
    state()  # load the catalog now: fail fast
    if a.transport == "stdio":
        mcp.run("stdio")
    else:
        if a.serve_downloads:
            _add_download_route()
        _start_cleanup()
        # what mcp.run("streamable-http", ...) does, with NoEventStream in front of the app
        import uvicorn
        app = mcp.streamable_http_app(streamable_http_path=a.path, stateless_http=True, json_response=True, host=a.host)
        uvicorn.run(NoEventStream(app, a.path), host=a.host, port=a.port, log_level=mcp.settings.log_level.lower())


if __name__ == "__main__":
    main()
