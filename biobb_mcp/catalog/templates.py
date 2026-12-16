"""Turn curated BioBB workflows into WorkflowSpec templates.

* ``parse_python_template``: biobb_workflows ``python/workflow.yml`` + ``workflow.py``. Block calls
  become block steps, ``if conf.properties['global_properties'][flag]`` becomes ``when``, the
  ``get_paths_dic(prefix=item)`` loops become ``foreach`` groups, anything else is kept verbatim as a
  (python-only) code step.
* ``parse_notebook_template``: a tutorial notebook. Each cell with block calls whose arguments can be
  followed (string templates, parameters, earlier outputs, literal property dicts) becomes block steps;
  every other code cell is kept verbatim as a (jupyter-only) curated code step. The markdown before a
  cell becomes the doc of its first step.
"""

from __future__ import annotations

import ast
import copy
import re
from dataclasses import dataclass
from typing import Any

import yaml

from biobb_mcp.catalog.model import Block
from biobb_mcp.spec import BlockStep, CodeStep, ForeachGroup, InputFile, WorkflowSpec

BOILERPLATE_CALLS = {"global_log.info", "global_log.warning", "global_log.error", "print"}


# ===================================================================================== python ==

def _src(node: ast.AST, source: str) -> str:
    return ast.get_source_segment(source, node) or ast.unparse(node)


def _dedent_block(nodes: list[ast.stmt], source: str) -> str:
    lines = source.splitlines()
    start = min(n.lineno for n in nodes) - 1
    end = max(n.end_lineno or n.lineno for n in nodes)
    chunk = lines[start:end]
    indent = min((len(l) - len(l.lstrip()) for l in chunk if l.strip()), default=0)
    return "\n".join(l[indent:] for l in chunk).strip("\n")


def _is_log_call(s: ast.stmt) -> str | None:
    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call):
        f = ast.unparse(s.value.func)
        if f in BOILERPLATE_CALLS:
            arg = s.value.args[0] if s.value.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return arg.value
            return ""
    return None


def _subscript_chain(node: ast.AST) -> list[str] | None:
    """global_paths["a"]["b"] -> ['global_paths', 'a', 'b']."""
    out: list[str] = []
    while isinstance(node, ast.Subscript):
        sl = node.slice
        if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
            out.insert(0, sl.value)
        else:
            return None
        node = node.value
    if isinstance(node, ast.Name):
        out.insert(0, node.id)
        return out
    return None


def _block_call(s: ast.stmt, blocks: set[str]) -> tuple[str, str, str] | None:
    """tool(**X["step"], properties=Y["step"]) -> (tool, X, step)."""
    if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name)):
        return None
    call = s.value
    if call.func.id not in blocks or call.args:
        return None
    star = [k for k in call.keywords if k.arg is None]
    props = [k for k in call.keywords if k.arg == "properties"]
    if len(star) != 1 or len(props) != 1 or len(call.keywords) != 2:
        return None
    a, b = _subscript_chain(star[0].value), _subscript_chain(props[0].value)
    if not a or not b or len(a) != 2 or len(b) != 2 or a[1] != b[1]:
        return None
    return call.func.id, a[0], a[1]


def _global_flag(test: ast.AST) -> str | None:
    """conf.properties['global_properties'][flag] -> flag."""
    if isinstance(test, ast.Subscript):
        inner = test.value
        if (isinstance(inner, ast.Subscript) and ast.unparse(inner.value) == "conf.properties"
                and isinstance(inner.slice, ast.Constant) and inner.slice.value == "global_properties"
                and isinstance(test.slice, ast.Constant)):
            return str(test.slice.value)
    return None


def _loop_list(it: ast.AST) -> str | None:
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "enumerate" and it.args:
        it = it.args[0]
    return _global_flag(it)


def _loop_var(target: ast.AST) -> str | None:
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Tuple) and len(target.elts) == 2 and isinstance(target.elts[1], ast.Name):
        return target.elts[1].id
    return None


@dataclass
class _PyCtx:
    source: str
    blocks: dict[str, str]  # function name -> tool
    yml: dict[str, Any]
    used_steps: set[str]


def _yml_step(ctx: _PyCtx, step: str, tool: str, title: str | None) -> BlockStep:
    conf = ctx.yml.get(step) or {}
    ctx.used_steps.add(step)
    return BlockStep(name=step, tool=tool, title=title or None, paths=dict(conf.get("paths") or {}),
                     properties=copy.deepcopy(conf.get("properties") or {}), viz="none")


def _parse_foreach(ctx: _PyCtx, node: ast.For) -> ForeachGroup | None:
    over, var = _loop_list(node.iter), _loop_var(node.target)
    if not over or not var:
        return None
    steps: list[BlockStep] = []
    overrides_prop: dict[str, dict[str, Any]] = {}
    overrides_path: dict[str, dict[str, str]] = {}
    title = None
    names = {"prop": None, "paths": None}
    for s in node.body:
        msg = _is_log_call(s)
        if msg is not None:
            m = re.match(r"\s*(\w+)\s*:\s*(.*)", msg)
            title = m.group(2) if m else None
            continue
        if isinstance(s, ast.Assign) and len(s.targets) == 1:
            t, v = s.targets[0], s.value
            if isinstance(t, ast.Name) and isinstance(v, ast.Call) and ast.unparse(v.func) in ("conf.get_prop_dic", "conf.get_paths_dic"):
                names["prop" if v.func.attr == "get_prop_dic" else "paths"] = t.id  # type: ignore[union-attr]
                continue
            ch = _subscript_chain(t)
            if ch and len(ch) == 3:
                if ch[0] == names["prop"] and isinstance(v, ast.Name) and v.id == var:
                    overrides_prop.setdefault(ch[1], {})[ch[2]] = "{" + var + "}"
                    continue
                vch = _subscript_chain(v)
                if ch[0] == names["paths"] and vch and len(vch) == 3 and vch[0] == "global_paths":
                    overrides_path.setdefault(ch[1], {})[ch[2]] = f"dependency/{vch[1]}/{vch[2]}"
                    continue
            return None
        bc = _block_call(s, set(ctx.blocks))
        if bc and bc[1] == names["paths"]:
            st = _yml_step(ctx, bc[2], ctx.blocks[bc[0]], title)
            title = None
            steps.append(st)
            continue
        if isinstance(s, ast.If) and not s.orelse and _global_flag(s.test):
            flag = _global_flag(s.test)
            t = None
            for x in s.body:
                lm = _is_log_call(x)
                if lm is not None:
                    m = re.match(r"\s*(\w+)\s*:\s*(.*)", lm)
                    t = m.group(2).strip() if m else None
                    continue
                c = _block_call(x, set(ctx.blocks))
                if not c or c[1] != names["paths"]:
                    return None
                st = _yml_step(ctx, c[2], ctx.blocks[c[0]], t)
                st.when = flag
                steps.append(st)
                t = None
            continue
        return None
    if not steps:
        return None
    for st in steps:
        st.properties.update(overrides_prop.get(st.name, {}))
        st.paths.update(overrides_path.get(st.name, {}))
    return ForeachGroup(name=f"foreach_{over}", over=over, var=var, steps=steps)


def parse_python_template(workflow_name: str, yml_text: str, py_text: str, blocks: dict[str, Block],
                          sample_url: Any = None) -> tuple[WorkflowSpec, list[str]]:
    """Returns the spec and a list of notes about what was kept verbatim."""
    notes: list[str] = []
    yml = yaml.safe_load(yml_text) or {}
    tree = ast.parse(py_text)
    fn_to_tool: dict[str, str] = {}
    biobb_imports: dict[str, ast.stmt] = {}
    module_code: list[ast.stmt] = []
    main: ast.FunctionDef | None = None
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("biobb_") and not node.module.startswith("biobb_common"):
            for a in node.names:
                biobb_imports[a.asname or a.name] = node
                if a.name in blocks and node.module.endswith("." + a.name):
                    fn_to_tool[a.asname or a.name] = a.name
            continue
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            main = node
            continue
        if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mod = getattr(node, "module", None) or ""
            names = [a.name for a in node.names]
            if mod.startswith("biobb_common") or names in (["time"], ["argparse"]) or mod in ("time", "argparse"):
                continue
            if isinstance(node, ast.Import) and all(n in ("time", "argparse") for n in names):
                continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        module_code.append(node)
    if main is None:
        raise ValueError("workflow.py has no main()")

    ctx = _PyCtx(py_text, fn_to_tool, yml, set())
    steps: list[Any] = []
    pending_code: list[ast.stmt] = []
    title: str | None = None
    n_code = 0

    def flush() -> None:
        nonlocal n_code
        if pending_code:
            n_code += 1
            steps.append(CodeStep(name=f"code{n_code}", code=_dedent_block(pending_code, py_text),
                                  flavours=["python"], origin="curated"))
            pending_code.clear()

    skip_assign = re.compile(r"^(start_time|conf|global_log|global_prop|global_paths|elapsed_time)\b")
    for s in main.body:
        msg = _is_log_call(s)
        if msg is not None:
            m = re.match(r"\s*(\w+)\s*:\s*(.*)", msg)
            title = m.group(2).strip() if m else None
            continue
        if isinstance(s, (ast.Assign, ast.AnnAssign)) and skip_assign.match(ast.unparse(s)):
            continue
        if isinstance(s, ast.If) and ast.unparse(s.test) == "system":
            continue
        bc = _block_call(s, set(fn_to_tool))
        if bc and bc[1] == "global_paths":
            flush()
            steps.append(_yml_step(ctx, bc[2], fn_to_tool[bc[0]], title))
            title = None
            continue
        if isinstance(s, ast.If) and not s.orelse:
            flag = _global_flag(s.test)
            inner_calls = [_block_call(x, set(fn_to_tool)) for x in s.body if _is_log_call(x) is None]
            if flag and inner_calls and all(c and c[1] == "global_paths" for c in inner_calls):
                flush()
                t = None
                for x in s.body:
                    lm = _is_log_call(x)
                    if lm is not None:
                        m = re.match(r"\s*(\w+)\s*:\s*(.*)", lm)
                        t = m.group(2).strip() if m else None
                        continue
                    c = _block_call(x, set(fn_to_tool))
                    st = _yml_step(ctx, c[2], fn_to_tool[c[0]], t)  # type: ignore[index]
                    st.when = flag
                    steps.append(st)
                    t = None
                continue
        if isinstance(s, ast.For):
            g = _parse_foreach(ctx, s)
            if g:
                flush()
                steps.append(g)
                continue
        pending_code.append(s)
        title = None
    flush()
    # module-level code: helpers, plus the biobb imports that verbatim code uses by name
    from biobb_mcp.codeinfo import analyze
    used_names: set[str] = set()
    for st in steps:
        if isinstance(st, CodeStep):
            used_names |= analyze(st.code).reads
    for mc in module_code:
        used_names |= analyze(ast.unparse(mc)).reads
    import_src: list[str] = []
    for name in sorted(used_names & set(biobb_imports)):
        line = ast.unparse(biobb_imports[name])
        if line not in import_src:
            import_src.append(line)
    module_src = "\n".join(import_src)
    if module_code:
        module_src = (module_src + "\n\n" if module_src else "") + _dedent_block(module_code, py_text)
    if module_src:
        steps.insert(0, CodeStep(name="module_code", title="Helpers", code=module_src,
                                 flavours=["python"], scope="module", origin="curated"))

    # inputs, parameters and global properties
    gp = dict(yml.get("global_properties") or {})
    parameters: dict[str, Any] = {}
    for s, g in WorkflowSpec(name="x", title="x", steps=steps).iter_steps():
        if getattr(s, "when", None) and s.when in gp:
            parameters[s.when] = gp.pop(s.when)
    for g in steps:
        if isinstance(g, ForeachGroup) and g.over in gp:
            parameters[g.over] = gp.pop(g.over)
    inputs: dict[str, InputFile] = {}
    for st in [s for s, _ in WorkflowSpec(name="x", title="x", steps=steps).iter_steps() if isinstance(s, BlockStep)]:
        for v in st.paths.values():
            if v.startswith("file:"):
                fname = v[5:]
                if fname not in inputs:
                    inputs[fname] = InputFile(name=fname, sample_url=sample_url(fname) if callable(sample_url) else None)
    unused = [k for k in yml if k != "global_properties" and k not in ctx.used_steps]
    if unused:
        notes.append(f"workflow.yml steps not called directly by workflow.py (kept inside code): {', '.join(unused)}")
    spec = WorkflowSpec(
        name=workflow_name, title=workflow_name, based_on=f"{workflow_name}/python", parameters=parameters,
        inputs=list(inputs.values()), global_properties=gp, steps=steps,
    )
    # steps only used inside verbatim code still need their workflow.yml entries
    if unused:
        spec.extra_config = {k: yml[k] for k in unused}
    return spec, notes


# =================================================================================== notebook ==

@dataclass
class _V:
    kind: str  # str | param | out | in | lit | obj | code
    value: Any = None
    step: str | None = None
    port: str | None = None


def _template_of(v: _V) -> str | None:
    if v.kind == "str":
        return v.value
    if v.kind == "param":
        return "{" + v.value + "}"
    if v.kind in ("out", "in"):
        return v.value
    if v.kind == "lit" and isinstance(v.value, (int, float)) and not isinstance(v.value, bool):
        return str(v.value)
    return None


class _NbResolver:
    def __init__(self, params: dict[str, Any]):
        self.params = params
        self.env: dict[str, _V] = {}

    def resolve(self, node: ast.AST) -> _V | None:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                if "{" in node.value or "}" in node.value:
                    return None
                return _V("str", node.value)
            return _V("lit", node.value)
        if isinstance(node, ast.Name):
            if node.id in self.env:
                return self.env[node.id]
            if node.id in self.params:
                return _V("param", node.id)
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            a, b = self.resolve(node.left), self.resolve(node.right)
            if a is None or b is None:
                return None
            ta, tb = _template_of(a), _template_of(b)
            if ta is None or tb is None:
                return None
            return _V("str", ta + tb)
        if isinstance(node, ast.JoinedStr):
            out = ""
            for part in node.values:
                if isinstance(part, ast.Constant):
                    if "{" in str(part.value) or "}" in str(part.value):
                        return None
                    out += str(part.value)
                elif isinstance(part, ast.FormattedValue) and part.format_spec is None and part.conversion in (-1, 115):
                    v = self.resolve(part.value)
                    t = _template_of(v) if v else None
                    if t is None:
                        return None
                    out += t
                else:
                    return None
            return _V("str", out)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1:
            v = self.resolve(node.args[0])
            t = _template_of(v) if v else None
            return _V("str", t) if t is not None else None
        if isinstance(node, (ast.Dict, ast.List, ast.Tuple, ast.UnaryOp)):
            val = self.value(node)
            return None if val is _FAIL else _V("obj", val)
        return None

    def value(self, node: ast.AST) -> Any:
        """A JSON-like value for properties; parameters become '{name}', string templates stay templates."""
        if isinstance(node, ast.Dict):
            out = {}
            for k, v in zip(node.keys, node.values):
                if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                    return _FAIL
                vv = self.value(v)
                if vv is _FAIL:
                    return _FAIL
                out[k.value] = vv
            return out
        if isinstance(node, (ast.List, ast.Tuple)):
            vals = [self.value(e) for e in node.elts]
            return _FAIL if any(v is _FAIL for v in vals) else vals
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            return -node.operand.value
        if isinstance(node, ast.Constant):
            return node.value
        v = self.resolve(node)
        if v is None:
            return _FAIL
        if v.kind == "lit":
            return v.value
        if v.kind == "obj":
            return copy.deepcopy(v.value)
        t = _template_of(v)
        return _FAIL if t is None else t


_FAIL = object()


def _md(cell: dict) -> str:
    return "".join(cell.get("source", []))


def _is_colab_cell(src: str) -> bool:
    """The 'Initializing colab' cell: installs miniforge with shell escapes; dropped from templates."""
    return "google.colab" in src and bool(re.search(r"^\s*!\s*(git|wget|curl|bash|sh|conda|mamba|micromamba|pip|apt|apt-get)\b", src, re.M))


_BOILER = re.compile(r"^(import( module)?|create (prop|properties|inputs|and launch)|only executed|set prefix)\b", re.I)


def _title_from_code(src: str) -> str | None:
    for line in src.splitlines():
        s = line.strip()
        if s.startswith("#"):
            t = s.lstrip("#").strip()
            if t and not _BOILER.match(t):
                return t
        elif s:
            break
    return None


def _code_role(src: str) -> str:
    if "mvs." in src or "molstar" in src or "nglview" in src:
        return "viz"
    if "plotly" in src or "go.Figure" in src or "matplotlib" in src or "plt." in src:
        return "plot"
    return "code"


def parse_notebook_template(workflow_name: str, nb: dict, blocks: dict[str, Block]) -> tuple[WorkflowSpec, list[str]]:
    import warnings
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    notes: list[str] = []
    cells = nb.get("cells", [])
    # title / description from the first markdown cell
    title, description = workflow_name, ""
    first_md = next((c for c in cells if c.get("cell_type") == "markdown"), None)
    if first_md:
        text = _md(first_md)
        m = re.search(r"^#\s+(.+)$", text, re.M)
        if m:
            title = m.group(1).strip()
            description = (text[: m.start()] + text[m.end():]).strip()
        else:
            description = text.strip()
        # only the intro: the tutorial's "## Settings" (modules, conda installation and launch with git clone...)
        # and "## Pipeline steps" sections describe the tutorial repository; the renderers write their own
        description = re.split(r"^#{2,6}\s", description, maxsplit=1, flags=re.M)[0]
        description = re.sub(r"(\s*\*{3,}\s*)+$", "", description).strip()

    # the "Input parameters" code cell
    param_idx = None
    params_doc = ""
    for i, c in enumerate(cells):
        if c.get("cell_type") == "markdown" and re.search(r"^#+\s*Input parameters", _md(c), re.I | re.M):
            params_doc = _md(c).strip()
            for j in range(i + 1, len(cells)):
                if cells[j].get("cell_type") == "code":
                    param_idx = j
                    break
            break

    parameters: dict[str, Any] = {}
    resolver = _NbResolver(parameters)

    # pre-scan: where is the first block call, and how often is each name assigned?
    import collections as _c
    assign_counts: _c.Counter = _c.Counter()
    first_block_idx: int | None = None
    seen_fns: set[str] = set()
    for idx, c in enumerate(cells):
        if c.get("cell_type") != "code" or _is_colab_cell(_md(c)):
            continue
        try:
            t = ast.parse(_md(c))
        except SyntaxError:
            continue
        for n in ast.walk(t):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                assign_counts[n.id] += 1
            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("biobb_") and not n.module.startswith("biobb_common"):
                seen_fns |= {a.asname or a.name for a in n.names if a.name in blocks}
        if first_block_idx is None and any(isinstance(x, ast.Expr) and isinstance(x.value, ast.Call) and isinstance(x.value.func, ast.Name)
                                           and x.value.func.id in seen_fns for x in t.body):
            first_block_idx = idx
    steps: list[Any] = []
    inputs: dict[str, InputFile] = {}
    fn_to_tool: dict[str, str] = {}
    pending_md: list[str] = []
    n_block = 0
    n_code = 0
    started = False

    def add_code(src: str, doc: str | None, role: str, info_defs: set[str]) -> None:
        nonlocal n_code
        n_code += 1
        steps.append(CodeStep(name=f"code{n_code}_{role}", title=_title_from_code(src), doc=doc, code=src.strip("\n"),
                              flavours=["jupyter"], origin="curated"))
        for d in info_defs:
            resolver.env[d] = _V("code", d)
        # literal top-level assignments keep their value, so later block cells can still be followed
        try:
            tree_ = ast.parse(src)
        except SyntaxError:
            return
        for st_ in tree_.body:
            if isinstance(st_, ast.Assign) and len(st_.targets) == 1 and isinstance(st_.targets[0], ast.Name):
                v_ = resolver.resolve(st_.value)
                if v_ is not None and v_.kind in ("str", "lit", "param"):
                    resolver.env[st_.targets[0].id] = v_

    for idx, c in enumerate(cells):
        if c.get("cell_type") == "markdown":
            if c is first_md:
                continue
            if param_idx is not None and idx < param_idx and re.search(r"^#+\s*Input parameters", _md(c), re.I | re.M):
                continue
            pending_md.append(_md(c).strip())
            continue
        if c.get("cell_type") != "code":
            continue
        src = _md(c)
        if _is_colab_cell(src):
            pending_md = []
            try:
                ctree = ast.parse("\n".join((l[: len(l) - len(l.lstrip())] + "pass") if l.lstrip().startswith(("!", "%")) else l
                                            for l in src.splitlines()))
                imps = [x for x in ctree.body if isinstance(x, (ast.Import, ast.ImportFrom))]
            except SyntaxError:
                imps = []
            if imps:
                code_ = "\n".join(ast.unparse(x) for x in imps)
                from biobb_mcp.codeinfo import analyze
                add_code(code_, None, "imports", analyze(code_).defines)
                steps[-1].title = "Imports"
            continue
        if not src.strip():
            continue
        doc = "\n\n".join(p for p in pending_md if p) or None
        pending_md = []
        try:
            tree = ast.parse(src)
        except SyntaxError:
            from biobb_mcp.codeinfo import analyze
            add_code(src, doc, _code_role(src), analyze(src, strip_shell=True).defines)
            notes.append(f"cell {idx}: IPython magics, kept verbatim")
            continue

        if idx == param_idx or (first_block_idx is not None and idx < first_block_idx):
            keep_lines = set(range(1, len(src.splitlines()) + 1))
            found = False
            for s in tree.body:
                if (isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)
                        and assign_counts[s.targets[0].id] == 1):
                    try:
                        val = ast.literal_eval(s.value)
                    except Exception:
                        continue
                    if not isinstance(val, (str, int, float, bool, list)):
                        continue
                    parameters[s.targets[0].id] = val
                    found = True
                    for ln in range(s.lineno, (s.end_lineno or s.lineno) + 1):
                        keep_lines.discard(ln)
            if idx == param_idx or found:
                rest = "\n".join(l for i, l in enumerate(src.splitlines(), 1) if i in keep_lines).strip("\n")
                if rest.strip() and not re.fullmatch(r"(\s*#.*\n?)*", rest):
                    from biobb_mcp.codeinfo import analyze
                    add_code(rest, doc if idx != param_idx else None, "setup" if idx == param_idx else _code_role(rest), analyze(rest).defines)
                    if idx == param_idx:
                        steps[-1].title = "Setup"
                started = True
                continue

        # collect biobb imports of this cell
        cell_blocks: dict[str, str] = {}
        other_imports = False
        for s in ast.walk(tree):
            if isinstance(s, ast.ImportFrom) and (s.module or "").startswith("biobb_") and not s.module.startswith("biobb_common"):
                for a in s.names:
                    if a.name in blocks:
                        cell_blocks[a.asname or a.name] = a.name
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                other_imports = True
        fn_to_tool.update(cell_blocks)

        new_steps = _try_block_cell(tree, src, fn_to_tool, blocks, resolver, inputs, n_block)
        if new_steps is None or other_imports:
            from biobb_mcp.codeinfo import analyze
            info = analyze(src, strip_shell=True)
            add_code(src, doc, _code_role(src), info.defines)
            if any(fn in info.called for fn in fn_to_tool):
                notes.append(f"cell {idx}: block calls inside logic kept verbatim")
            continue
        n_block += len(new_steps)
        # assignments that are not just the call's arguments (later cells may read them): keep them
        kw_names: set[str] = set()
        for x in tree.body:
            if isinstance(x, ast.Expr) and isinstance(x.value, ast.Call):
                kw_names |= {k.value.id for k in x.value.keywords if isinstance(k.value, ast.Name)}
        extra = [x for x in tree.body if isinstance(x, ast.Assign) and len(x.targets) == 1
                 and isinstance(x.targets[0], ast.Name) and x.targets[0].id not in kw_names]
        if extra:
            code_ = "\n".join(ast.unparse(x) for x in extra)
            from biobb_mcp.codeinfo import analyze
            add_code(code_, None, "variables", analyze(code_).defines)
            steps[-1].title = "Variables"
        used_fns = {st.tool for st in new_steps}
        spare = [x for x in tree.body if isinstance(x, ast.ImportFrom) and (x.module or "").startswith("biobb_")
                 and any((a.asname or a.name) not in used_fns for a in x.names)]
        if spare:
            code_ = "\n".join(ast.unparse(x) for x in spare)
            from biobb_mcp.codeinfo import analyze
            add_code(code_, None, "imports", analyze(code_).defines)
            steps[-1].title = "Imports"
        if new_steps:
            new_steps[0].doc = doc
            t = _title_from_code(src)
            if t:
                new_steps[0].title = t
        steps.extend(new_steps)
        started = True

    _ = started
    spec = WorkflowSpec(name=workflow_name, title=title, description=description, based_on=f"{workflow_name}/jupyter",
                        parameters=parameters, parameters_doc=params_doc, inputs=list(inputs.values()), steps=steps)
    return spec, notes


def _try_block_cell(tree: ast.Module, src: str, fn_to_tool: dict[str, str], blocks: dict[str, Block],
                    resolver: _NbResolver, inputs: dict[str, InputFile], n_block: int) -> list[BlockStep] | None:
    """Block steps for a cell of the form [imports] [assignments] block_call(...) [...], or None."""
    saved_env = dict(resolver.env)
    steps: list[BlockStep] = []
    has_call = False
    for s in tree.body:
        if isinstance(s, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
            continue
        if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name):
            v = resolver.resolve(s.value)
            if v is None:
                resolver.env = saved_env
                return None
            resolver.env[s.targets[0].id] = v
            continue
        if (isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name)
                and s.value.func.id in fn_to_tool and not s.value.args):
            tool = fn_to_tool[s.value.func.id]
            block = blocks[tool]
            name = f"step{n_block + len(steps) + 1}_{tool}"
            st = BlockStep(name=name, tool=tool, viz="none")
            for kw in s.value.keywords:
                if kw.arg is None:
                    resolver.env = saved_env
                    return None
                if kw.arg == "properties":
                    val = resolver.value(kw.value)
                    if val is _FAIL or not isinstance(val, dict):
                        resolver.env = saved_env
                        return None
                    st.properties = val
                    continue
                port = block.port(kw.arg)
                if port is None:
                    resolver.env = saved_env
                    return None
                v = resolver.resolve(kw.value)
                if v is None:
                    resolver.env = saved_env
                    return None
                varname = kw.value.id if isinstance(kw.value, ast.Name) else None
                if port.io == "output":
                    t = _template_of(v)
                    if t is None:
                        resolver.env = saved_env
                        return None
                    st.paths[port.name] = t
                    if varname:
                        st.vars[port.name] = varname
                        resolver.env[varname] = _V("out", t, step=name, port=port.name)
                    continue
                # input port
                if v.kind == "out":
                    st.paths[port.name] = f"dependency/{v.step}/{v.port}"
                elif v.kind == "code":
                    st.paths[port.name] = f"var:{v.value}"
                elif v.kind == "in":
                    st.paths[port.name] = f"file:{v.value}"
                else:
                    t = _template_of(v)
                    if t is None:
                        resolver.env = saved_env
                        return None
                    if t not in inputs:
                        used = {i.var for i in inputs.values() if i.var} | set(resolver.params)
                        iv = varname if varname and varname not in used else None
                        inputs[t] = InputFile(name=t, var=iv)
                    st.paths[port.name] = f"file:{t}"
                    if varname:
                        resolver.env[varname] = _V("in", t)
            steps.append(st)
            has_call = True
            continue
        resolver.env = saved_env
        return None
    if not has_call:
        resolver.env = saved_env
        return None
    return steps
