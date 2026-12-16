#!/usr/bin/env python3
"""End-to-end test of scenarios A-C, through the real HTTP server.

    python tests/e2e/run_e2e.py --env /path/to/conda/env [--scenarios a,b,c] [--work DIR]

1. starts `biobb-mcp --transport streamable-http --serve-downloads` on a free port;
2. calls generate_project for each scenario and flavour through the MCP client, and downloads the zip from
   the returned link;
3. shortens the runs (nsteps) in the downloaded files, as biobb_workflows' tests/jupyter/run_test.sh does;
4. runs the notebooks (nbconvert --execute) and the python flavour (python workflow.py) with the conda env
   created from the generated environment.yml files;
5. fails if a cell raised, a command failed, or an expected output is missing.

Scenario C analyses the NPT trajectory written by scenario A (python flavour), so A runs first.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import anyio
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.scenarios import scenario_a, scenario_b, scenario_c  # noqa: E402

NSTEPS = 100

EXPECTED = {
    ("a", "jupyter"): ["1AKI_gppmd.tpr", "1AKI_npt.gro", "1AKI_npt_PD.xvg"],
    ("a", "python"): ["lysozyme_md_setup/step17_grompp/1AKI_gppmd.tpr", "lysozyme_md_setup/step15_mdrun/1AKI_npt.gro"],
    ("b", "jupyter"): ["1AKI/1AKI_min_ene.xvg", "2LZM/2LZM_min_ene.xvg"],
    ("b", "python"): ["lysozymes_compared/1AKI/step10_gmx_energy/min_ene.xvg", "lysozymes_compared/2LZM/step10_gmx_energy/min_ene.xvg"],
    ("c", "jupyter"): ["rmsd.xvg", "rmsf.xvg", "rgyr.xvg", "clusters.pdb"],
    ("c", "python"): ["trajectory_analysis/clusters/clusters.pdb", "trajectory_analysis/rmsf/rmsf.xvg"],
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(work: Path) -> tuple[subprocess.Popen, str]:
    port = free_port()
    cmd = [str(Path(sys.executable).parent / "biobb-mcp"), "--transport", "streamable-http", "--port", str(port),
           "--serve-downloads", "--bundles-dir", str(work / "bundles")]
    log = open(work / "server.log", "w")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            with urllib.request.urlopen(base + "/health", timeout=2) as r:
                if r.status == 200:
                    return proc, base
        except OSError:
            time.sleep(0.3)
    proc.kill()
    raise SystemExit("server did not start, see " + str(work / "server.log"))


async def generate(base: str, spec: dict, flavour: str) -> dict:
    from mcp import Client
    async with Client(base + "/mcp") as c:
        v = await c.call_tool("validate_workflow", {"spec": spec, "flavour": flavour})
        vd = v.structured_content or json.loads(v.content[0].text)
        if not vd["ok"]:
            raise SystemExit(f"validation failed: {vd['errors']}")
        r = await c.call_tool("generate_project", {"spec": spec, "flavour": flavour})
        d = r.structured_content or json.loads(r.content[0].text)
        if not d.get("ok"):
            raise SystemExit(f"generation failed: {d}")
        return d


def download(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=60) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            rel = n.split("/", 1)[1]
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_bytes(z.read(n))


def shorten_notebook(path: Path) -> int:
    nb = json.loads(path.read_text())
    n = 0
    pat = re.compile(r"""(['"]nsteps['"]\s*:\s*)(['"]?)\d+(['"]?)""")
    for c in nb["cells"]:
        if c["cell_type"] == "code":
            src = "".join(c["source"])
            new, k = pat.subn(lambda m: f"{m.group(1)}{m.group(2)}{NSTEPS}{m.group(3)}", src)
            if k:
                c["source"] = new
                n += k
    path.write_text(json.dumps(nb, indent=1))
    return n


def shorten_yml(path: Path) -> int:
    """nsteps -> NSTEPS; equilibration/production runs also save a frame every 10 steps (scenario C reads them)."""
    text = path.read_text()
    head = "".join(l for l in text.splitlines(keepends=True) if l.startswith("#"))
    conf = yaml.safe_load(text)
    n = 0
    for k, v in conf.items():
        props = ((v or {}).get("properties") or {}) if isinstance(v, dict) else {}
        mdp = props.get("mdp")
        if isinstance(mdp, dict) and "nsteps" in mdp:
            mdp["nsteps"] = NSTEPS
            n += 1
        if v.get("tool") == "grompp" and props.get("simulation_type") in ("nvt", "npt", "free") if isinstance(v, dict) else False:
            props.setdefault("mdp", {}).update({"nstxout": 10, "nstvout": 10})
    path.write_text(head + yaml.safe_dump(conf, sort_keys=False))
    return n


def env_vars(env: Path) -> dict[str, str]:
    e = dict(os.environ)
    e["PATH"] = f"{env / 'bin'}:{e.get('PATH', '')}"
    e["CONDA_PREFIX"] = str(env)
    e.pop("PYTHONPATH", None)
    return e


def check_notebook(path: Path) -> list[str]:
    nb = json.loads(path.read_text())
    problems = []
    bad = re.compile(r"[Ee]xit code:? *[1-9]|returned non-zero|command not found|Traceback")
    for i, c in enumerate(x for x in nb["cells"] if x["cell_type"] == "code"):
        for o in c.get("outputs", []):
            if o.get("output_type") == "error":
                problems.append(f"code cell {i}: {o.get('ename')}: {o.get('evalue', '')[:300]}")
            t = o.get("text") or ""
            t = "".join(t) if isinstance(t, list) else t
            for line in t.splitlines():
                if bad.search(line):
                    problems.append(f"code cell {i}: {line.strip()[:200]}")
    return problems


def run(cmd: list[str], cwd: Path, env: dict[str, str], log: Path, timeout: int = 3600) -> int:
    with open(log, "w") as f:
        return subprocess.run(cmd, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode


def prepare_c_inputs(dest: Path, env: Path, work: Path) -> None:
    """C analyses the NPT trajectory that scenario A (python flavour) produced: md.xtc + md.tpr."""
    a = work / "a_python" / "lysozyme_md_setup"
    trr, tpr = a / "step15_mdrun" / "1AKI_npt.trr", a / "step14_grompp" / "1AKI_gppnpt.tpr"
    if not trr.exists() or not tpr.exists():
        raise SystemExit("scenario C needs scenario A (python flavour) to run first")
    shutil.copy(tpr, dest / "md.tpr")
    p = subprocess.run([str(env / "bin" / "gmx"), "trjconv", "-f", str(trr), "-s", "md.tpr", "-o", "md.xtc"],
                       cwd=dest, input="0\n", text=True, capture_output=True, env=env_vars(env))
    if p.returncode != 0 or not (dest / "md.xtc").exists():
        raise SystemExit("gmx trjconv failed:\n" + p.stderr[-2000:])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", type=Path, required=True, help="conda env made from the generated environment.yml files")
    ap.add_argument("--scenarios", default="a,b,c")
    ap.add_argument("--flavours", default="jupyter,python")
    ap.add_argument("--work", type=Path, default=ROOT / "tests" / "e2e" / "work" / "runs")
    a = ap.parse_args()
    env = a.env.resolve()
    work = a.work.resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    from biobb_mcp.catalog.load import load_catalog
    cat = load_catalog()
    specs = {"a": scenario_a(cat), "b": scenario_b(cat), "c": scenario_c()}
    proc, base = start_server(work)
    failures: list[str] = []
    try:
        for sc in a.scenarios.split(","):
            for flavour in a.flavours.split(","):
                tag = f"{sc}_{flavour}"
                dest = work / tag
                dest.mkdir()
                t0 = time.time()
                res = anyio.run(generate, base, specs[sc], flavour)
                download(res["zip"]["url"], dest)
                if sc == "c":
                    prepare_c_inputs(dest, env, work)
                if flavour == "jupyter":
                    nb = dest / f"{res['project']}.ipynb"
                    k = shorten_notebook(nb)
                    rc = run([str(env / "bin" / "jupyter"), "nbconvert", "--to", "notebook", "--execute",
                              "--ExecutePreprocessor.timeout=3600", "--output", "executed.ipynb", nb.name],
                             dest, env_vars(env), dest / "run.log")
                    problems = check_notebook(dest / "executed.ipynb") if (dest / "executed.ipynb").exists() else ["not executed"]
                    if rc != 0:
                        problems.insert(0, f"nbconvert exit code {rc} (see {dest / 'run.log'})")
                else:
                    k = shorten_yml(dest / "workflow.yml")
                    rc = run([str(env / "bin" / "python"), "workflow.py", "--config", "workflow.yml"], dest, env_vars(env), dest / "run.log")
                    problems = [] if rc == 0 else [f"workflow.py exit code {rc} (see {dest / 'run.log'})"]
                missing = [e for e in EXPECTED.get((sc, flavour), []) if not (dest / e).is_file() or (dest / e).stat().st_size == 0]
                problems += [f"missing output {m}" for m in missing]
                status = "PASS" if not problems else "FAIL"
                print(f"{status} scenario {sc.upper()} {flavour:8s} ({time.time() - t0:.0f} s, nsteps shortened in {k} places)", flush=True)
                for p in problems[:10]:
                    print("     " + p, flush=True)
                if problems:
                    failures.append(tag)
    finally:
        proc.terminate()
    print("e2e:", "all passed" if not failures else f"FAILED: {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
