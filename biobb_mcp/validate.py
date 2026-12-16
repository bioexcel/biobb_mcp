"""Validate a WorkflowSpec against the catalog: what keeps new compositions safe.

Errors make generation impossible; warnings are shown to the LLM and in the README.
Validation is done per flavour (jupyter / python), because code steps may exist in only one.
"""

from __future__ import annotations

import difflib
import json
import keyword
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from biobb_mcp.catalog.build import COMMON_PROPERTIES
from biobb_mcp.catalog.load import resolve_template_refs
from biobb_mcp.catalog.model import Block, Catalog, Property
from biobb_mcp.codeinfo import BUILTINS, CONDA_FOR_MODULE, analyze, third_party_imports
from biobb_mcp.spec import (FLAVOURS, IDENT_RE, BlockStep, CodeStep, ForeachGroup, WorkflowSpec, input_var,
                            output_var, parse_ref, placeholders, substitute)

MAX_SPEC_BYTES = 256 * 1024
MAX_STEPS = 200
SLUG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")
SAFE_PATH_RE = re.compile(r"^(?!/)(?!.*(^|/)\.\.(/|$))[A-Za-z0-9_.\-/{}+=,@~]+$")
# names every flavour provides to code steps
FLAVOUR_NAMES = {
    "jupyter": {"Path"},
    "python": {"conf", "global_log", "global_prop", "global_paths", "Path", "fu", "settings", "time", "argparse"},
}
MD_TYPES = {"nvt", "npt", "free"}


@dataclass
class Issue:
    level: str
    where: str
    message: str
    hint: str | None = None

    def as_dict(self) -> dict[str, str]:
        d = {"where": self.where, "message": self.message}
        if self.hint:
            d["hint"] = self.hint
        return d


@dataclass
class Report:
    flavours: tuple[str, ...]
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    spec: WorkflowSpec | None = None
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def err(self, where: str, message: str, hint: str | None = None) -> None:
        if not any(e.where == where and e.message == message for e in self.errors):
            self.errors.append(Issue("error", where, message, hint))

    def warn(self, where: str, message: str, hint: str | None = None) -> None:
        if not any(w.where == where and w.message == message for w in self.warnings):
            self.warnings.append(Issue("warning", where, message, hint))

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "flavours_checked": list(self.flavours),
            "errors": [e.as_dict() for e in self.errors],
            "warnings": [w.as_dict() for w in self.warnings],
            "summary": self.facts,
        }


_CURATED: dict[int, dict] = {}


def curated_usage(catalog: Catalog) -> dict:
    """What the curated templates themselves do: tolerated even where the JSON schemas disagree."""
    key = id(catalog)
    if key in _CURATED:
        return _CURATED[key]
    props: dict[tuple[str, str], set[str]] = {}
    missing: set[tuple[str, str]] = set()
    for r in catalog.workflows.values():
        for spec in r.templates.values():
            for st in spec.block_steps():
                for k, v in st.properties.items():
                    props.setdefault((st.tool, k), set()).add(json.dumps(v, sort_keys=True))
                b = catalog.blocks.get(st.tool)
                if b:
                    for port in b.ports:
                        if port.required and port.name not in st.paths:
                            missing.add((st.tool, port.name))
    _CURATED.clear()
    _CURATED[key] = {"props": props, "missing": missing}
    return _CURATED[key]


_TEMPLATE_NAMES: dict[int, set[str]] = {}


def template_names(template: WorkflowSpec) -> set[str]:
    """Every name a template defines (parameters, inputs, outputs, code definitions)."""
    key = id(template)
    if key in _TEMPLATE_NAMES:
        return _TEMPLATE_NAMES[key]
    names = set(template.parameters) | {input_var(i) for i in template.inputs}
    for st, _ in template.iter_steps():
        if isinstance(st, BlockStep):
            names |= {output_var(st, k) for k in st.paths} | {st.tool}
        else:
            names |= analyze(st.code, strip_shell=True).defines
    _TEMPLATE_NAMES[key] = names
    return names


def is_verified_curated(step: CodeStep, template: WorkflowSpec | None) -> bool:
    if step.origin != "curated" or template is None:
        return False
    for s, _ in template.iter_steps():
        if s.name == step.name and isinstance(s, CodeStep):
            return s.code == step.code
    return False


def _close(word: str, options: list[str], n: int = 3) -> str | None:
    m = difflib.get_close_matches(word, options, n=n, cutoff=0.6)
    return f"did you mean {', '.join(repr(x) for x in m)}?" if m else None


def _sample(template: str, params: dict[str, Any] | None = None) -> str:
    if params:
        template = substitute(template, {k: v for k, v in params.items() if isinstance(v, (str, int, float))})
        template = str(template)
    return re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "x", template)


def _type_ok(prop: Property, value: Any) -> tuple[bool, bool]:
    """(ok, soft): soft = a number written as a string or similar, accepted with a warning."""
    t = prop.type
    if value is None:
        return True, False
    if t == "string":
        if isinstance(value, str):
            return True, False
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return True, True
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return True, True  # some blocks accept lists where docs say string
        return False, False
    if t == "boolean":
        return isinstance(value, bool), False
    if t == "integer":
        if isinstance(value, bool):
            return False, False
        if isinstance(value, int):
            return True, False
        if isinstance(value, float) and value.is_integer():
            return True, True
        if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            return True, True
        return False, False
    if t in ("number", "float"):
        if isinstance(value, bool):
            return False, False
        if isinstance(value, (int, float)):
            return True, False
        if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d*)?([eE]-?\d+)?", value.strip()):
            return True, True
        return False, False
    if t == "array":
        return isinstance(value, list), False
    if t == "object":
        return isinstance(value, dict), False
    return True, False


def _check_property(rep: Report, where: str, block: Block, key: str, value: Any, known: set[str], curated: dict | None = None) -> None:
    prop = block.prop(key)
    seen = (curated or {}).get("props", {}).get((block.name, key))
    if prop is None:
        if key in COMMON_PROPERTIES:
            return
        if seen:
            rep.warn(f"{where}.properties.{key}", f"{key!r} is not in the {block.name} schema, but curated BioBB workflows use it")
            return
        rep.err(f"{where}.properties.{key}", f"{block.name} has no property {key!r}",
                _close(key, [p.name for p in block.properties if not p.common]) or "use get_block to list its properties")
        return
    ph = placeholders(value)
    for name in ph:
        if name not in known:
            rep.err(f"{where}.properties.{key}", f"placeholder {{{name}}} is not a parameter, loop variable or code variable")
    if isinstance(value, str) and re.fullmatch(r"\{[A-Za-z_]\w*\}", value):
        return  # typed at run time
    ok, soft = _type_ok(prop, value)
    if not ok:
        if seen and json.dumps(value, sort_keys=True) in seen:
            rep.warn(f"{where}.properties.{key}", f"{key} is documented as {prop.type}; {value!r} is what curated workflows use")
            return
        rep.err(f"{where}.properties.{key}", f"{key} must be of type {prop.type}, got {type(value).__name__}")
        return
    if soft:
        rep.warn(f"{where}.properties.{key}", f"{key} is declared as {prop.type}; got {value!r}")
    if prop.enum and not ph:
        vals = value if isinstance(value, list) and prop.type == "array" else [value]
        allowed = [e for e in prop.enum]
        for v in vals:
            if v not in allowed and str(v) not in [str(a) for a in allowed]:
                if seen and json.dumps(value, sort_keys=True) in seen:
                    rep.warn(f"{where}.properties.{key}", f"{v!r} is not among the documented values of {key}, but curated workflows use it")
                    continue
                rep.err(f"{where}.properties.{key}", f"{v!r} is not an allowed value of {key}",
                        _close(str(v), [str(a) for a in allowed]) or f"allowed: {', '.join(map(str, allowed[:25]))}")
    if prop.type in ("integer", "number") and not ph:
        try:
            x = float(value)
            if prop.min is not None and x < float(prop.min):
                rep.warn(f"{where}.properties.{key}", f"{key}={value} is below the documented minimum {prop.min}")
            if prop.max is not None and x > float(prop.max):
                rep.warn(f"{where}.properties.{key}", f"{key}={value} is above the documented maximum {prop.max}")
        except (TypeError, ValueError):
            pass


def _parse_spec(rep: Report, spec: WorkflowSpec | dict | str) -> WorkflowSpec | None:
    raw = spec if isinstance(spec, str) else json.dumps(spec if isinstance(spec, dict) else spec.model_dump(mode="json"))
    if len(raw.encode()) > MAX_SPEC_BYTES:
        rep.err("spec", f"spec is larger than {MAX_SPEC_BYTES // 1024} KB")
        return None
    try:
        if isinstance(spec, WorkflowSpec):
            return spec
        return WorkflowSpec.model_validate_json(raw) if isinstance(spec, str) else WorkflowSpec.model_validate(spec)
    except ValidationError as e:
        for err in e.errors()[:25]:
            loc = ".".join(str(x) for x in err.get("loc", ()))
            rep.err(loc or "spec", err.get("msg", "invalid"), "see the WorkflowSpec schema in the generate_project tool description")
        return None


def validate(spec: WorkflowSpec | dict | str, catalog: Catalog, flavours: tuple[str, ...] | list[str] | None = None) -> Report:
    flavours = tuple(flavours or FLAVOURS)
    rep = Report(flavours=flavours)
    for f in flavours:
        if f not in FLAVOURS:
            rep.err("flavour", f"unknown flavour {f!r}", f"use one of {', '.join(FLAVOURS)}")
            return rep
    parsed = _parse_spec(rep, spec)
    if parsed is None:
        return rep
    resolved, ref_errors = resolve_template_refs(parsed, catalog)
    for e in ref_errors:
        rep.err("template", e)
    rep.spec = resolved
    s = resolved

    n_steps = sum(1 for _ in s.iter_steps())
    if n_steps > MAX_STEPS:
        rep.err("steps", f"too many steps ({n_steps} > {MAX_STEPS})")
        return rep
    if not SLUG_RE.match(s.name):
        rep.err("name", f"{s.name!r} is not a valid project name", "letters, digits, '_' and '-', starting with a letter")
    if s.based_on:
        wf = s.based_on.split("/")[0]
        if wf not in catalog.workflows:
            rep.err("based_on", f"unknown workflow {wf!r}", _close(wf, list(catalog.workflows)))

    # parameters
    params = s.parameters
    for p, v in params.items():
        if not IDENT_RE.match(p) or keyword.iskeyword(p):
            rep.err(f"parameters.{p}", f"{p!r} is not a valid Python identifier")
        if p in BUILTINS:
            rep.warn(f"parameters.{p}", f"parameter {p!r} shadows a Python builtin")

    # inputs
    input_vars: dict[str, str] = {}
    input_names = set()
    for i, inp in enumerate(s.inputs):
        w = f"inputs[{i}]"
        if not SAFE_PATH_RE.match(inp.name):
            rep.err(w, f"unsafe input file name {inp.name!r}", "a relative path with letters, digits, '_', '-', '.', '/' and {parameter} placeholders")
        for ph in placeholders(inp.name):
            if ph not in params:
                rep.err(w, f"placeholder {{{ph}}} in the input name is not a parameter")
        v = input_var(inp)
        if not IDENT_RE.match(v) or keyword.iskeyword(v):
            rep.err(w, f"input variable {v!r} is not a valid identifier")
        if v in input_vars.values() or v in params:
            rep.err(w, f"input variable {v!r} is used twice")
        input_vars[inp.name] = v
        input_names.add(inp.name)

    # step names
    seen: set[str] = set()
    for st, grp in s.iter_steps():
        if not IDENT_RE.match(st.name):
            rep.err(st.name, f"step name {st.name!r} is not a valid identifier")
        if st.name in seen:
            rep.err(st.name, f"duplicate step name {st.name!r}")
        seen.add(st.name)
    for g in s.steps:
        if isinstance(g, ForeachGroup):
            if g.name in seen:
                rep.err(g.name, f"duplicate step name {g.name!r}")
            seen.add(g.name)

    curated = curated_usage(catalog)
    from biobb_mcp.catalog.load import template_for
    tmpl = template_for(s, catalog)
    extra_steps = set(s.extra_config)

    # names must not shadow the block functions the generated code imports
    tool_names = {st.tool for st in s.block_steps()}
    for p in params:
        if p in tool_names:
            rep.err(f"parameters.{p}", f"parameter {p!r} has the name of a block used in this workflow", "rename it")
    for v in input_vars.values():
        if v in tool_names:
            rep.err("inputs", f"input variable {v!r} has the name of a block used in this workflow", "set a different 'var'")
    for g in s.steps:
        if isinstance(g, ForeachGroup) and g.var in tool_names:
            rep.err(g.name, f"loop variable {g.var!r} has the name of a block used in this workflow", "use another name, e.g. 'item'")
    for st in s.block_steps():
        for k, v in st.paths.items():
            if not v.startswith(("file:", "dependency/", "var:")) and output_var(st, k) in tool_names:
                rep.err(f"{st.name}.vars.{k}", f"output variable {output_var(st, k)!r} has the name of a block", "set another name in vars")

    # walk in order, per flavour
    smap = s.step_map()
    used_tools: list[str] = []
    for flavour in flavours:
        known: set[str] = set(params) | set(input_vars.values()) | FLAVOUR_NAMES[flavour]
        star_seen = False
        loop_known: set[str] = set()
        outputs_global: dict[str, str] = {}
        out_files: dict[str, str] = {}
        order = {name: idx for name, (_, _, idx) in smap.items()}

        for top_i, top in enumerate(s.steps):
            groups = [(top, None)] if not isinstance(top, ForeachGroup) else [(x, top) for x in top.steps]
            if isinstance(top, ForeachGroup):
                w = f"steps[{top_i}] ({top.name})"
                if top.over not in params:
                    rep.err(w, f"foreach over {top.over!r}, which is not a parameter", "add it to parameters as a list")
                elif not isinstance(params[top.over], list) or not params[top.over]:
                    rep.err(w, f"parameter {top.over!r} must be a non-empty list")
                elif any(not isinstance(x, (str, int, float)) for x in params[top.over]):
                    rep.err(w, f"items of {top.over!r} must be strings or numbers")
                if not IDENT_RE.match(top.var) or top.var in params:
                    rep.err(w, f"loop variable {top.var!r} must be an identifier that is not a parameter")
                loop_known = {top.var}
            for st, grp in groups:
                idx = order[st.name]
                w = f"{st.name}"
                scope_known = known | (loop_known if grp else set())
                if st.when is not None:
                    if st.when not in params:
                        rep.err(w, f"when={st.when!r} is not a parameter")
                    elif not isinstance(params[st.when], bool):
                        rep.err(w, f"when parameter {st.when!r} must be a boolean")
                if isinstance(st, CodeStep):
                    if flavour not in st.flavours:
                        continue
                    verified = is_verified_curated(st, tmpl)
                    info = analyze(st.code, strip_shell=True)
                    if info.shell_lines and not verified:
                        rep.err(w, f"shell escapes (! or %) on line(s) {info.shell_lines}", "use subprocess.run([...]) instead")
                    if not info.ok:
                        rep.err(w, f"code does not parse: {info.error}")
                        continue
                    missing = sorted(r for r in info.reads if r not in scope_known)
                    if verified and (star_seen or re.search(r"^\s*from\s+\S+\s+import\s+\*", st.code, re.M)):
                        missing = []
                    if verified and tmpl is not None:
                        # curated tutorial code runs in CI: only names its template defined and this spec dropped are real errors
                        missing = [m for m in missing if m in template_names(tmpl)]
                    if missing and st.scope == "main":
                        rep.err(w, f"[{flavour}] code reads undefined name(s): {', '.join(missing)}",
                                "define them in an earlier step, a parameter, or import them inside this step")
                    for m in sorted(third_party_imports(info.imports)):
                        if m not in CONDA_FOR_MODULE:
                            rep.warn(w, f"imports {m!r}, which is not added to environment.yml automatically", "mention it to the user")
                    if grp:
                        loop_known |= info.defines
                    else:
                        known |= info.defines
                    if verified and re.search(r"^\s*from\s+\S+\s+import\s+\*", st.code, re.M):
                        star_seen = True
                    continue

                # block step
                block = catalog.blocks.get(st.tool)
                if block is None:
                    rep.err(w, f"unknown block {st.tool!r}", _close(st.tool, list(catalog.blocks)) or "use search_blocks")
                    continue
                if flavour == flavours[0]:
                    used_tools.append(st.tool)
                for key in st.paths:
                    if block.port(key) is None:
                        rep.err(f"{w}.paths.{key}", f"{block.name} has no file argument {key!r}",
                                _close(key, [p.name for p in block.ports]) or f"arguments: {', '.join(p.name for p in block.ports)}")
                for port in block.ports:
                    if port.required and port.name not in st.paths:
                        if (block.name, port.name) in curated["missing"]:
                            rep.warn(f"{w}.paths", f"required {port.io} {port.name!r} is not set (curated workflows also omit it)")
                            continue
                        rep.err(f"{w}.paths", f"missing required {port.io} {port.name!r}",
                                f"formats: {', '.join(port.exts)}" if port.exts else None)
                for key, val in st.paths.items():
                    port = block.port(key)
                    if port is None:
                        continue
                    kind, a, b = parse_ref(val)
                    pw = f"{w}.paths.{key}"
                    if port.io == "output":
                        if kind != "output":
                            rep.err(pw, f"output {key} must be a file name, got {val!r}")
                            continue
                        if not SAFE_PATH_RE.match(a):
                            rep.err(pw, f"unsafe output file name {a!r}")
                            continue
                        for ph in placeholders(a):
                            if ph not in scope_known:
                                rep.err(pw, f"placeholder {{{ph}}} is not a parameter, loop variable or code variable")
                        if not port.accepts(_sample(a, params)):
                            rep.err(pw, f"{a!r} has the wrong extension for {key}", f"expected: {', '.join(port.exts)}")
                        if flavour == "jupyter" and not grp:
                            if a in out_files:
                                rep.warn(pw, f"file name {a!r} is also written by {out_files[a]}: in the notebook the second overwrites the first")
                            out_files[a] = st.name
                        continue
                    # inputs
                    if kind == "output":
                        rep.err(pw, f"input {key} must be 'file:<name>', 'dependency/<step>/<output>' or 'var:<variable>', got {val!r}")
                    elif kind == "file":
                        if a not in input_names:
                            rep.err(pw, f"input file {a!r} is not declared in inputs", "add {'name': ...} to inputs")
                        elif not port.accepts(_sample(a, params)):
                            rep.err(pw, f"{a!r} has the wrong extension for {key}", f"expected: {', '.join(port.exts)}")
                    elif kind == "var":
                        if a not in scope_known:
                            rep.err(pw, f"[{flavour}] variable {a!r} is not defined before this step")
                    elif kind == "dependency":
                        if a in extra_steps and a not in smap:
                            if flavour == "jupyter":
                                rep.err(pw, f"{a!r} exists only in the python configuration (extra_config)")
                            continue
                        if a not in smap:
                            rep.err(pw, f"dependency on unknown step {a!r}", _close(a, list(smap)))
                            continue
                        prod, pgrp, pidx = smap[a]
                        if not isinstance(prod, BlockStep):
                            rep.err(pw, f"step {a!r} is a code step; use 'var:<variable>' for paths it defines")
                            continue
                        if pidx >= idx:
                            rep.err(pw, f"step {a!r} runs after {st.name}")
                            continue
                        if pgrp is not None and (grp is None or pgrp.name != grp.name):
                            rep.err(pw, f"{a!r} is inside foreach {pgrp.name!r}: its outputs exist once per item",
                                    "move this step into the same foreach, or combine the per-item outputs in a code step")
                            continue
                        pblock = catalog.blocks.get(prod.tool)
                        pport = pblock.port(b) if pblock else None
                        if pblock and (pport is None or pport.io != "output"):
                            rep.err(pw, f"{prod.tool} has no output {b!r}", _close(b or "", [p.name for p in pblock.outputs]))
                            continue
                        if b not in prod.paths:
                            rep.err(pw, f"step {a!r} does not set its output {b!r}")
                            continue
                        fname = prod.paths[b]
                        if not port.accepts(_sample(fname, params)):
                            rep.err(pw, f"{a}.{b} produces {fname!r}, which {block.name}.{key} does not accept",
                                    f"expected: {', '.join(port.exts)}")
                        if prod.when and prod.when != st.when:
                            rep.warn(pw, f"{a!r} only runs when {prod.when!r} is true")
                for key, value in st.properties.items():
                    _check_property(rep, w, block, key, value, scope_known, curated)
                # this step's outputs become variables
                for key in st.paths:
                    port = block.port(key)
                    if port and port.io == "output":
                        v = output_var(st, key)
                        if not IDENT_RE.match(v) or keyword.iskeyword(v):
                            rep.err(f"{w}.vars.{key}", f"variable {v!r} is not a valid identifier")
                        (loop_known if grp else known).add(v)
                        if not grp:
                            outputs_global[v] = st.name
                (loop_known if grp else known).add("prop")
                known.add(st.tool)
            if isinstance(top, ForeachGroup):
                # after the loop, per-item outputs are dicts keyed by item
                known |= {v for v in loop_known if v != top.var}
                loop_known = set()

    _protocol_warnings(rep, s)
    if rep.spec is not None:
        rep.facts = facts(rep.spec, catalog)
    return rep


def _protocol_warnings(rep: Report, s: WorkflowSpec) -> None:
    minimized = False
    tprs: dict[str, str] = {}
    smap = s.step_map()
    for st, _ in s.iter_steps():
        if not isinstance(st, BlockStep):
            continue
        if st.tool == "grompp":
            stype = st.properties.get("simulation_type")
            if stype in MD_TYPES and not minimized:
                rep.warn(st.name, f"{stype} dynamics without an energy minimisation (grompp minimization + mdrun) before it")
            tprs[st.name] = str(stype)
        if st.tool in ("mdrun", "grompp_mdrun"):
            src = st.paths.get("input_tpr_path", "")
            kind, a, _ = parse_ref(src)
            if st.tool == "grompp_mdrun":
                if st.properties.get("simulation_type") in ("minimization",):
                    minimized = True
            elif kind == "dependency" and tprs.get(a) in ("minimization",):
                minimized = True
            elif kind == "dependency" and a in smap and isinstance(smap[a][0], BlockStep) and smap[a][0].tool == "convert_tpr":
                minimized = True


def facts(s: WorkflowSpec, catalog: Catalog) -> dict[str, Any]:
    tools = [st.tool for st in s.block_steps() if st.tool in catalog.blocks]
    packages = sorted({catalog.blocks[t].package for t in tools})
    sim_ps = 0.0
    md_steps = []
    run_tprs = {parse_ref(st.paths.get("input_tpr_path", ""))[1] for st in s.block_steps() if st.tool in ("mdrun", "mdrun_plumed")}
    for st in s.block_steps():
        if st.tool == "grompp" and st.properties.get("simulation_type") in MD_TYPES and st.name in run_tprs:
            mdp = st.properties.get("mdp") or {}
            try:
                nsteps = float(substitute(mdp.get("nsteps", 5000), s.parameters))
                dt = float(substitute(mdp.get("dt", 0.002), s.parameters))
                ps = nsteps * dt
                sim_ps += ps
                md_steps.append({"step": st.name, "type": st.properties.get("simulation_type"), "ps": round(ps, 3)})
            except (TypeError, ValueError):
                pass
    return {
        "steps": sum(1 for _ in s.iter_steps()),
        "block_steps": len(tools),
        "code_steps": sum(1 for st, _ in s.iter_steps() if isinstance(st, CodeStep)),
        "loops": [g.name for g in s.steps if isinstance(g, ForeachGroup)],
        "packages": {p: catalog.packages[p].version for p in packages if p in catalog.packages},
        "inputs": [i.name for i in s.inputs],
        "parameters": list(s.parameters),
        "md_runs": md_steps,
        "simulated_time_ps": round(sim_ps, 3),
    }
