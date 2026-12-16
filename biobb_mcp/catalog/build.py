"""Build the catalog snapshot from bioexcel/biobb, the package repos and bioexcel/biobb_workflows.

    biobb-mcp-build-catalog [--out DIR] [--packages biobb_io,biobb_gromacs] [--offline]

Active packages are the ``biobb_*`` submodules of bioexcel/biobb minus the denylist and the packages
its README marks as discontinued. For each one the newest release tag whose version is on Bioconda
(label ``main``) is used, so generated environments never pin a version users can't install.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import datetime as _dt
import json
import re
import shutil
import sys
import textwrap
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from biobb_mcp import __version__
from biobb_mcp.catalog.model import (Block, BlockExample, BlockUsage, Catalog, FileFormat, Package, Port,
                                     Property, WorkflowRecipe)
from biobb_mcp.catalog.sources import SourceError, Sources, version_key
from biobb_mcp.catalog.templates import parse_notebook_template, parse_python_template
from biobb_mcp.spec import BlockStep, CodeStep, WorkflowSpec, parse_ref

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
REGISTRY_REPO = "biobb"
WORKFLOWS_REPO = "biobb_workflows"
DENYLIST = {
    "biobb_md": "discontinued (superseded by biobb_gromacs)",
    "biobb_ml": "discontinued (superseded by biobb_pytorch)",
    "biobb_common": "base library, no building blocks",
    "biobb_adapters": "infrastructure (workflow-manager adapters)",
    "biobb_template": "infrastructure (template for new packages)",
    "biobb_structure_checking": "library used by biobb_model, no building blocks",
    "utils_biobb": "infrastructure (generators)",
    "biobb_mcp": "this MCP server, no building blocks",
}
COMMON_PROPERTIES = {
    "restart", "remove_tmp", "sandbox_path", "disable_sandbox", "binary_path", "can_write_console_log",
    "can_write_file_log", "chdir_sandbox", "disable_logs", "timeout", "env_vars_dict", "shell_path",
    "check_extensions", "check_var_typing", "raise_error", "dev", "out_log_path", "err_log_path",
    "container_path", "container_image", "container_volume_path", "container_working_dir",
    "container_user_id", "container_shell_path", "container_generic_command", "container_memory_limit",
    "provenance", "provenance_author", "provenance_checksum", "provenance_license", "provenance_path",
    "provenance_user_host", "global_log", "prefix", "step", "path", "working_dir_path",
}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ===================================================================================== packages ==

def discover_packages(src: Sources) -> tuple[list[str], dict[str, str], str]:
    sha = src.commit_sha(REGISTRY_REPO, "master")
    gm = src.raw_text(REGISTRY_REPO, sha, ".gitmodules")
    readme = src.raw_text(REGISTRY_REPO, sha, "README.md")
    names = sorted({m.group(1) for m in re.finditer(r"path\s*=\s*biobb/(\S+)", gm)})
    skipped: dict[str, str] = {}
    active: list[str] = []
    discontinued = set(re.findall(r"\[\\?\[?GitHub\\?\]?\]\(https://github.com/bioexcel/(biobb_\w+)\)[^\n]*discontinued", readme, re.I))
    discontinued |= {m.group(1) for m in re.finditer(r"^- \[(biobb_\w+)\][^\n]*discontinued", readme, re.I | re.M)}
    for n in names:
        if not n.startswith("biobb_"):
            continue
        if n in DENYLIST:
            skipped[n] = DENYLIST[n]
        elif n in discontinued:
            skipped[n] = "marked discontinued in the bioexcel/biobb README"
        else:
            active.append(n)
    for n in discontinued - set(names):
        skipped.setdefault(n, "marked discontinued in the bioexcel/biobb README")
    return active, skipped, sha


def pick_release(src: Sources, pkg: str, max_version: str | None = None) -> tuple[str | None, str | None, str]:
    """(tag, version, reason) for the newest tag whose version is on Bioconda main (and <= max_version, if given)."""
    try:
        tags = src.tags(pkg)
    except SourceError as e:
        return None, None, f"cannot list tags: {e}"
    tagged = {}
    for t in tags:
        m = re.fullmatch(r"v?(\d+(?:\.\d+)+)", t)
        if m:
            tagged[m.group(1)] = t
    if not tagged:
        return None, None, "no release tag"
    on_conda = set(src.bioconda_main_versions(pkg))
    if not on_conda:
        return None, None, "not on Bioconda"
    allowed = [v for v in tagged if max_version is None or version_key(v) <= version_key(max_version)]
    ok = [v for v in allowed if v in on_conda]
    if not ok:
        return None, None, (f"newest tag {max(allowed, key=version_key)} not on Bioconda yet" if allowed
                            else f"no release up to {max_version}")
    v = max(ok, key=version_key)
    newest = max(allowed, key=version_key)
    reason = "" if v == newest else f"newest tag {newest} not on Bioconda yet; using {v}"
    return tagged[v], v, reason


def _ext_of(pattern: str) -> str:
    m = re.search(r"\\\.\(?([A-Za-z0-9_|]+)\)?\$", pattern)
    if m:
        return m.group(1).split("|")[0]
    m = re.search(r"\.([A-Za-z0-9_]+)\$?$", pattern)
    return m.group(1) if m else pattern


def entry_points(setup_py: str) -> dict[str, str]:
    """console_scripts of a setup.py: exec -> module."""
    out: dict[str, str] = {}
    for m in re.finditer(r"['\"]\s*([\w\-]+)\s*=\s*([\w.]+):(?:\w+\.)?main\s*['\"]", setup_py):
        out[m.group(1)] = m.group(2)
    return out


def docstring_example(module_src: str) -> str | None:
    try:
        tree = ast.parse(module_src)
    except SyntaxError:
        return None
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            doc = ast.get_docstring(node) or ""
            m = re.search(r"Examples:\s*\n(.*?)(?:\n\s*Info:|\Z)", doc, re.S)
            if m:
                text = m.group(1)
                text = re.sub(r"^.*?::\s*\n", "", text, count=1, flags=re.S)
                return textwrap.dedent(text).strip() or None
    return None


def config_example(text: str) -> dict[str, Any] | None:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if isinstance(data, dict):
        if isinstance(data.get("properties"), dict):
            return data["properties"]
        for v in data.values():
            if isinstance(v, dict) and isinstance(v.get("properties"), dict):
                return v["properties"]
    return None


def block_from_schema(schema: dict, pkg: str, exec_name: str, module: str, docs_url: str | None) -> Block:
    props_root = schema.get("properties", {})
    required = set(schema.get("required", []))
    ports: list[Port] = []
    for name, p in props_root.items():
        if name == "properties":
            continue
        fmts = [FileFormat(ext=_ext_of(f.get("extension", "")), pattern=f.get("extension", ""), edam=f.get("edam"),
                           description=f.get("description")) for f in p.get("file_formats", [])]
        if not fmts:
            fmts = [FileFormat(ext=_ext_of(e), pattern=e) for e in p.get("enum", []) if isinstance(e, str)]
        ports.append(Port(name=name, io="output" if p.get("filetype") == "output" else "input",
                          required=name in required, description=p.get("description", "") or "",
                          formats=fmts, sample=p.get("sample")))
    properties: list[Property] = []
    for name, p in (props_root.get("properties", {}) or {}).get("properties", {}).items():
        properties.append(Property(
            name=name, type=str(p.get("type", "string")), default=p.get("default"),
            description=(p.get("description") or "").strip(), enum=p.get("enum"),
            min=p.get("min"), max=p.get("max"), common=name in COMMON_PROPERTIES,
        ))
    cls = (schema.get("name") or "").split(" ")[-1]
    return Block(name=exec_name, class_name=cls, package=pkg, module=module, title=schema.get("title", ""),
                 description=schema.get("description", ""), wrapped_software=(schema.get("info") or {}).get("wrapped_software", {}),
                 docs_url=docs_url, schema_id=schema.get("$id"), ports=ports, properties=properties)


def build_package(src: Sources, pkg: str, tag: str, version: str) -> tuple[Package, list[Block], dict[str, bytes]]:
    tree = src.tree(pkg, tag)
    paths = {e["path"] for e in tree if e["type"] == "blob"}
    schema_dir = f"{pkg}/json_schemas/"
    schema_files = sorted(p for p in paths if p.startswith(schema_dir) and p.endswith(".json") and "/" not in p[len(schema_dir):])
    index_path = f"{schema_dir}{pkg}.json"
    files = src.raw_many(pkg, tag, schema_files + ["setup.py"])
    index = json.loads(files[index_path] or b"{}")
    eps = entry_points((files.get("setup.py") or b"").decode())
    tools = {t["exec"]: t for t in index.get("tools", [])}

    modules: dict[str, str] = {}
    for ex, t in tools.items():
        mod = eps.get(ex)
        if not mod:
            m = re.search(r"#module-([\w.]+)", t.get("docs", ""))
            mod = f"{pkg}.{m.group(1)}" if m else None
        if mod:
            modules[ex] = mod
    mod_files = {ex: mod.replace(".", "/") + ".py" for ex, mod in modules.items()}
    cfg_files = {ex: f"{pkg}/test/data/config/config_{ex}.yml" for ex in tools}
    extra = src.raw_many(pkg, tag, [p for p in list(mod_files.values()) + list(cfg_files.values()) if p in paths])

    blocks: list[Block] = []
    raw_schemas: dict[str, bytes] = {}
    for ex, t in tools.items():
        sp = f"{schema_dir}{ex}.json"
        if sp not in files or files[sp] is None or ex not in modules:
            log(f"  ! {pkg}.{ex}: no schema or module, skipped")
            continue
        schema = json.loads(files[sp])
        b = block_from_schema(schema, pkg, ex, modules[ex], t.get("docs"))
        b.summary = (t.get("desc") or "").strip()
        if not b.description:
            b.description = b.summary
        ex_py = extra.get(mod_files[ex])
        if ex_py:
            d = docstring_example(ex_py.decode(errors="replace"))
            if d:
                b.examples.append(BlockExample(source="docstring", text=d))
        ex_cfg = extra.get(cfg_files[ex])
        if ex_cfg:
            props = config_example(ex_cfg.decode(errors="replace"))
            if props:
                b.examples.append(BlockExample(source="test_config", properties=props,
                                               text=yaml.safe_dump({"properties": props}, sort_keys=False).strip()))
        blocks.append(b)
        raw_schemas[ex] = files[sp]  # type: ignore[assignment]
    package = Package(name=pkg, description=index.get("desc", ""), version=version, tag=tag,
                      github=index.get("github") or f"https://github.com/bioexcel/{pkg}",
                      docs_url=index.get("readthedocs"), conda=f"https://anaconda.org/bioconda/{pkg}",
                      keywords=list(index.get("keywords") or []), blocks=[b.name for b in blocks])
    return package, blocks, raw_schemas


# ==================================================================================== workflows ==

def _readme_summary(text: str) -> tuple[str | None, str]:
    title = None
    m = re.search(r"^#\s+(.+)$", text, re.M)
    body = text
    if m:
        title = m.group(1).strip()
        body = text[m.end():]
    body = re.split(r"^##\s", body, maxsplit=1, flags=re.M)[0]
    lines = [l for l in body.splitlines() if l.strip() and not l.strip().startswith(("[![", "***", "<"))]
    return title, "\n".join(lines).strip()


def _conda_deps(text: str) -> list[str]:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        return []
    return [str(d) for d in data.get("dependencies", []) if isinstance(d, str)]


def build_workflows(src: Sources, blocks: dict[str, Block], ref: str = "main") -> tuple[list[WorkflowRecipe], dict[str, bytes], dict[str, str], str | None]:
    sha = src.commit_sha(WORKFLOWS_REPO, ref)
    tree = src.tree(WORKFLOWS_REPO, sha)
    blobs = {e["path"] for e in tree if e["type"] == "blob"}
    submodules = {e["path"]: e["sha"] for e in tree if e["type"] == "commit"}
    gm = configparser.ConfigParser()
    gm.read_string(src.raw_text(WORKFLOWS_REPO, sha, ".gitmodules"))
    sub_url = {gm[s]["path"]: gm[s]["url"] for s in gm.sections() if "path" in gm[s]}
    wf_names = sorted({p.split("/")[0] for p in blobs if p.startswith("biobb_wf_") and p.endswith("/python/workflow.yml")})
    recipes: list[WorkflowRecipe] = []
    raw: dict[str, bytes] = {}
    sources = {WORKFLOWS_REPO: sha}
    release_set = None
    for wf in wf_names:
        log(f"  workflow {wf}")
        want = [f"{wf}/README.md", f"{wf}/python/workflow.yml", f"{wf}/python/workflow.py", f"{wf}/python/workflow.env.yml",
                f"{wf}/tests/jupyter/run_test.sh"]
        got = src.raw_many(WORKFLOWS_REPO, sha, [p for p in want if p in blobs])
        readme = (got.get(f"{wf}/README.md") or b"").decode(errors="replace")
        title, summary = _readme_summary(readme)
        yml_text = (got.get(f"{wf}/python/workflow.yml") or b"").decode()
        py_text = (got.get(f"{wf}/python/workflow.py") or b"").decode()
        recipe = WorkflowRecipe(name=wf, title=title or wf, summary=summary, readme=readme,
                                repo_url=f"https://github.com/bioexcel/biobb_workflows/tree/{sha}/{wf}")
        for k in ("README.md", "python/workflow.yml", "python/workflow.py", "python/workflow.env.yml"):
            if got.get(f"{wf}/{k}"):
                raw[f"{wf}/{k.split('/')[-1]}"] = got[f"{wf}/{k}"]  # type: ignore[assignment]

        def sample(fname: str, _wf: str = wf) -> str:
            return src.raw_url(WORKFLOWS_REPO, sha, f"{_wf}/python/{fname}")

        try:
            pspec, pnotes = parse_python_template(wf, yml_text, py_text, blocks, sample_url=sample)
            pspec.title = recipe.title
            pspec.description = summary
            recipe.templates["python"] = pspec
            recipe.notes += [f"python: {n}" for n in pnotes]
        except Exception as e:  # noqa: BLE001
            recipe.notes.append(f"python template failed: {e}")
            log(f"    ! python template failed: {e}")

        # jupyter submodule
        jpath = f"{wf}/jupyter"
        if jpath in submodules and jpath in sub_url:
            repo = sub_url[jpath].rstrip("/").split("/")[-1].removesuffix(".git")
            jsha = submodules[jpath]
            sources[repo] = jsha
            rt = (got.get(f"{wf}/tests/jupyter/run_test.sh") or b"").decode()
            m = re.search(r'^NOTEBOOK="([^"]+)"', rt, re.M)
            jtree = src.tree(repo, jsha)
            jblobs = [e["path"] for e in jtree if e["type"] == "blob"]
            nb_path = m.group(1) if m else next((p for p in jblobs if p.endswith(".ipynb") and "/notebooks/" in p), None)
            jgot = src.raw_many(repo, jsha, [p for p in [nb_path, "conda_env/environment.yml", "README.md"] if p and p in jblobs])
            if nb_path and jgot.get(nb_path):
                recipe.notebook_url = f"https://github.com/bioexcel/{repo}/blob/{jsha}/{nb_path}"
                raw[f"{wf}/notebook.ipynb"] = jgot[nb_path]  # type: ignore[assignment]
                try:
                    nb = json.loads(jgot[nb_path])
                    jspec, jnotes = parse_notebook_template(wf, nb, blocks)
                    recipe.templates["jupyter"] = jspec
                    recipe.notes += [f"jupyter: {n}" for n in jnotes]
                except Exception as e:  # noqa: BLE001
                    recipe.notes.append(f"jupyter template failed: {e}")
                    log(f"    ! jupyter template failed: {e}")
            env_text = (jgot.get("conda_env/environment.yml") or b"").decode()
            if env_text:
                raw[f"{wf}/environment.yml"] = env_text.encode()
                recipe.conda_extras = [d for d in _conda_deps(env_text) if not d.startswith(("biobb_", "jupyter", "python"))]
            jreadme = (jgot.get("README.md") or b"").decode(errors="replace")
            mv = re.search(r"##\s*Version\s*\n+\s*(\d{4}\.\d+)", jreadme)
            if mv and (release_set is None or version_key(mv.group(1)) > version_key(release_set)):
                release_set = mv.group(1)

        # derived facts
        tools: list[str] = []
        for spec in recipe.templates.values():
            for t in spec.tools():
                if t not in tools:
                    tools.append(t)
        recipe.tools = tools
        recipe.packages = sorted({blocks[t].package for t in tools if t in blocks})
        logic = False
        for flavour, spec in recipe.templates.items():
            for s, _ in spec.iter_steps():
                if isinstance(s, CodeStep) and s.scope == "main" and (flavour == "python" or any(f"{t}(" in s.code for t in tools)):
                    logic = True
        recipe.kind = "logic" if logic else "linear"
        # keywords: the step titles and the headings of the curated step texts say what each part does
        heads: list[str] = []
        for spec in recipe.templates.values():
            for st_, _ in spec.iter_steps():
                if st_.title:
                    heads.append(st_.title)
                for h in re.findall(r"^#{2,4}\s*(.+)$", st_.doc or "", re.M):
                    heads.append(h)
        words = re.findall(r"[A-Za-z][A-Za-z0-9\-]+", " ".join(heads))
        recipe.keywords = sorted({w.lower() for w in words if len(w) > 2})
        recipes.append(recipe)
    return recipes, raw, sources, release_set


def build_usage(recipes: list[WorkflowRecipe]) -> dict[str, BlockUsage]:
    usage: dict[str, BlockUsage] = defaultdict(BlockUsage)
    for r in recipes:
        for flavour, spec in r.templates.items():
            smap = {s.name: s for s in spec.block_steps()}
            for st in spec.block_steps():
                u = usage[st.tool]
                if r.name not in u.workflows:
                    u.workflows.append(r.name)
                props = {k: v for k, v in st.properties.items()}
                if props and len(u.property_examples) < 6 and not any(e.properties == props for e in u.property_examples):
                    u.property_examples.append(BlockExample(source="workflow", workflow=f"{r.name}/{flavour}", properties=props))
                for v in st.paths.values():
                    kind, a, _ = parse_ref(v)
                    if kind == "dependency" and a in smap:
                        prod = smap[a].tool
                        u.after[prod] = u.after.get(prod, 0) + 1
                        pu = usage[prod]
                        pu.before[st.tool] = pu.before.get(st.tool, 0) + 1
    for u in usage.values():
        u.after = dict(Counter(u.after).most_common(8))
        u.before = dict(Counter(u.before).most_common(8))
    return dict(usage)


# ======================================================================================== main ==

def build(out: Path, only: list[str] | None = None, offline: bool = False, workflows_ref: str = "main",
          skip_workflows: bool = False, max_version: str | None = None) -> Catalog:
    src = Sources(offline=offline)
    active, skipped, reg_sha = discover_packages(src)
    log(f"registry bioexcel/biobb@{reg_sha[:8]}: {len(active)} candidate packages")
    sources = {REGISTRY_REPO: reg_sha}
    packages: dict[str, Package] = {}
    blocks: dict[str, Block] = {}
    raw_schemas: dict[str, dict[str, bytes]] = {}
    for pkg in active:
        if only and pkg not in only:
            continue
        tag, version, reason = pick_release(src, pkg, max_version)
        if not tag:
            skipped[pkg] = reason
            log(f"  - {pkg}: skipped ({reason})")
            continue
        log(f"  + {pkg} {version}" + (f" ({reason})" if reason else ""))
        p, bl, rs = build_package(src, pkg, tag, version)  # type: ignore[arg-type]
        packages[pkg] = p
        sources[pkg] = tag
        raw_schemas[pkg] = rs
        for b in bl:
            if b.name in blocks:
                log(f"  ! duplicate block name {b.name} in {pkg} and {blocks[b.name].package}")
                continue
            blocks[b.name] = b
    recipes: list[WorkflowRecipe] = []
    raw_wf: dict[str, bytes] = {}
    release_set = None
    if not skip_workflows:
        recipes, raw_wf, wsrc, release_set = build_workflows(src, blocks, workflows_ref)
        sources.update(wsrc)
    usage = build_usage(recipes)
    cat = Catalog(built_at=_dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), builder_version=__version__,
                  release_set=release_set, sources=sources, packages=packages, blocks=dict(sorted(blocks.items())),
                  workflows={r.name: r for r in recipes}, usage=usage, skipped=skipped)
    write_snapshot(cat, raw_schemas, raw_wf, out)
    return cat


def write_snapshot(cat: Catalog, raw_schemas: dict[str, dict[str, bytes]], raw_wf: dict[str, bytes], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for sub in ("schemas", "workflows"):
        if (out / sub).exists():
            shutil.rmtree(out / sub)
    for pkg, schemas in raw_schemas.items():
        d = out / "schemas" / pkg
        d.mkdir(parents=True, exist_ok=True)
        for name, data in schemas.items():
            (d / f"{name}.json").write_bytes(data)
    for rel, data in raw_wf.items():
        p = out / "workflows" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (out / "catalog.json").write_text(cat.model_dump_json(exclude_none=True, indent=None))
    manifest = {
        "built_at": cat.built_at, "builder_version": cat.builder_version, "release_set": cat.release_set,
        "sources": cat.sources, "packages": {k: v.version for k, v in cat.packages.items()},
        "skipped": cat.skipped, "counts": {"packages": len(cat.packages), "blocks": len(cat.blocks), "workflows": len(cat.workflows)},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=DATA_DIR)
    ap.add_argument("--packages", help="comma-separated subset of packages (for development)")
    ap.add_argument("--workflows-ref", default="main")
    ap.add_argument("--skip-workflows", action="store_true")
    ap.add_argument("--offline", action="store_true", help="use only the local cache")
    ap.add_argument("--max-version", help="ignore releases newer than this (e.g. 5.3.99), for tests and drills")
    a = ap.parse_args(argv)
    cat = build(a.out, only=a.packages.split(",") if a.packages else None, offline=a.offline,
                workflows_ref=a.workflows_ref, skip_workflows=a.skip_workflows, max_version=a.max_version)
    log(f"catalog: {len(cat.packages)} packages, {len(cat.blocks)} blocks, {len(cat.workflows)} workflows -> {a.out}")


if __name__ == "__main__":
    main()
