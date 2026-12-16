"""Small weighted keyword search over blocks and workflows (no embeddings: ~300 items, offline)."""

from __future__ import annotations

import re
from biobb_mcp.catalog.model import Block, Catalog, WorkflowRecipe

SYNONYMS: dict[str, list[str]] = {
    "water": ["solvate", "solvent", "water", "sol"], "solvate": ["solvate", "solvent", "water"],
    "solvation": ["solvate", "solvent", "water"], "solvent": ["solvate", "solvent", "water"],
    "ion": ["genion", "ions", "neutral", "concentration"], "neutral": ["genion", "ions", "neutral", "neutralize"],
    "neutralize": ["genion", "ions", "neutral"], "neutralise": ["genion", "ions", "neutral"], "salt": ["genion", "ions", "concentration"],
    "relax": ["minimization", "nvt", "npt", "equilibration"], "relaxed": ["minimization", "nvt", "npt", "equilibration"],
    "equilibrate": ["equilibration", "nvt", "npt"], "equilibration": ["equilibration", "nvt", "npt"],
    "minimize": ["minimization", "minimisation", "minimize"], "minimise": ["minimization", "minimisation"],
    "minimization": ["minimization", "minimisation"], "minimisation": ["minimization", "minimisation"],
    "simulate": ["md", "dynamics", "simulation", "mdrun"], "simulation": ["md", "dynamics", "simulation", "mdrun"],
    "dynamic": ["md", "dynamics", "simulation"], "md": ["md", "dynamics", "mdrun"],
    "topology": ["topology", "top", "pdb2gmx", "parameterization", "leap"], "parameterize": ["parameterization", "acpype", "parameters"],
    "ligand": ["ligand", "acpype", "small", "molecule", "heteroatoms"], "docking": ["docking", "vina", "haddock", "pocket", "fpocket"],
    "dock": ["docking", "vina", "haddock"], "trajectory": ["trajectory", "trr", "xtc", "dcd", "traj"],
    "mutation": ["mutation", "mutate", "mutations", "mutant"], "mutant": ["mutation", "mutate"],
    "membrane": ["membrane", "lipid", "bilayer", "mem"], "lipid": ["membrane", "lipid"],
    "fetch": ["pdb", "download", "fetch", "api"], "download": ["pdb", "download", "fetch"],
    "rmsd": ["rms", "rmsd"], "rmsf": ["rmsf", "fluctuation", "bfactor"], "gyration": ["rgyr", "gyration"],
    "radius": ["rgyr", "gyration"], "cluster": ["cluster", "clustering"], "clustering": ["cluster", "clustering"],
    "lysozyme": ["1aki", "lysozyme"], "electrostatic": ["cmip", "electrostatic", "potential"],
    "flexibility": ["flexserv", "nma", "flexdyn", "normal", "modes", "flexibility"], "amber": ["amber", "leap", "sander", "pmemd"],
    "gromacs": ["gromacs", "gmx"], "check": ["check", "checking", "structure_check", "fix"], "fix": ["fix", "repair", "model"],
    "alphafold": ["alphafold"], "energy": ["energy"], "free": ["free", "pmx"], "pocket": ["pocket", "fpocket", "cavity"],
    "dna": ["dna", "nucleic", "helical", "canal"], "centre": ["center", "image"], "center": ["center", "image"],
    "image": ["image", "center", "pbc"], "strip": ["strip", "dry", "remove"], "convert": ["convert", "conversion"],
}
STOP = {"the", "and", "for", "with", "from", "into", "using", "use", "a", "an", "of", "to", "in", "my", "it", "get",
        "ready", "want", "can", "you", "i", "me", "is", "on", "by", "be", "this", "that", "or", "at", "as", "file", "files"}


def tokens(text: str) -> list[str]:
    out = []
    for t in re.findall(r"[a-z0-9]+", text.lower().replace("_", " ")):
        if t in STOP or len(t) < 2:
            continue
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def expand(query: str) -> list[set[str]]:
    """One set of acceptable tokens per query token (the token itself + synonyms)."""
    groups = []
    for t in tokens(query):
        alts = {t} | {a for s in SYNONYMS.get(t, []) for a in tokens(s)}
        groups.append(alts)
    return groups


def _score(groups: list[set[str]], fields: list[tuple[set[str], float]]) -> tuple[float, int]:
    total, matched = 0.0, 0
    for alts in groups:
        best = 0.0
        for toks, w in fields:
            if alts & toks:
                best = max(best, w)
            elif any(len(a) >= 4 and any(t.startswith(a) for t in toks) for a in alts):
                best = max(best, w * 0.5)
        if best:
            matched += 1
        total += best
    return total, matched


_FIELDS_CACHE: dict[int, dict[str, list[tuple[set[str], float]]]] = {}


def _block_fields(catalog_id: int, catalog: Catalog) -> dict[str, list[tuple[set[str], float]]]:
    if catalog_id in _FIELDS_CACHE:
        return _FIELDS_CACHE[catalog_id]
    out = {}
    for b in catalog.blocks.values():
        pkg = catalog.packages.get(b.package)
        out[b.name] = [
            (set(tokens(b.name)) | {b.name.lower()}, 6.0),
            (set(tokens(b.class_name)) | set(tokens(str(b.wrapped_software.get("name", "")))), 4.0),
            (set(tokens(b.title)), 3.0),
            (set(tokens(b.description)), 2.0),
            ({f.ext.lower() for p in b.ports for f in p.formats}, 2.0),
            (set(tokens(b.package)) | set(tokens(pkg.description if pkg else "")), 1.0),
            (set(tokens(" ".join(p.description for p in b.ports))) | set(tokens(" ".join(p.name for p in b.properties))), 1.0),
        ]
    _FIELDS_CACHE.clear()
    _FIELDS_CACHE[catalog_id] = out
    return out


def search_blocks(catalog: Catalog, query: str = "", consumes: str | None = None, produces: str | None = None,
                  package: str | None = None, limit: int = 10) -> list[tuple[Block, float]]:
    groups = expand(query) if query else []
    fields = _block_fields(id(catalog), catalog)
    want_in = consumes.lower().lstrip(".") if consumes else None
    want_out = produces.lower().lstrip(".") if produces else None
    results: list[tuple[Block, float]] = []
    for b in catalog.blocks.values():
        if package and b.package != package:
            continue
        if want_in and not any(want_in == f.ext.lower() for p in b.inputs for f in p.formats):
            continue
        if want_out and not any(want_out == f.ext.lower() for p in b.outputs for f in p.formats):
            continue
        if groups:
            s, matched = _score(groups, fields[b.name])
            if matched == 0:
                continue
            s += matched  # prefer covering more of the query
        else:
            s = 1.0
        results.append((b, s))
    results.sort(key=lambda x: (-x[1], x[0].name))
    return results[:limit]


def search_workflows(catalog: Catalog, query: str, limit: int = 5) -> list[tuple[WorkflowRecipe, float, int, int]]:
    """(recipe, score, matched query tokens, total query tokens). Rare words count more (idf); GROMACS is the
    default engine, so AMBER workflows rank slightly lower unless the query names AMBER."""
    import math
    groups = expand(query)
    qtoks = set(tokens(query))
    docs: dict[str, set[str]] = {}
    for r in catalog.workflows.values():
        toks = set(tokens(r.title)) | set(tokens(r.name)) | set(tokens(" ".join(r.keywords))) | set(tokens(r.summary))
        for t in r.tools:
            toks |= set(tokens(t)) | {t}
        docs[r.name] = toks
    n = max(1, len(docs))

    def idf(alts: set[str]) -> float:
        df = max(1, min(sum(1 for d in docs.values() if alts & d), n))
        return 0.5 + math.log(1 + n / df)

    out = []
    for r in catalog.workflows.values():
        tool_toks: set[str] = set()
        for t in r.tools:
            tool_toks |= set(tokens(t)) | {t}
        fields = [
            (set(tokens(r.title)), 4.0),
            (set(tokens(r.name)), 3.0),
            (set(tokens(" ".join(r.keywords))), 3.0),
            (tool_toks, 2.0),
            (set(tokens(r.summary)), 2.0),
            (set(tokens(" ".join(r.packages))), 1.0),
        ]
        total, matched = 0.0, 0
        for alts in groups:
            sc, m = _score([alts], fields)
            total += sc * idf(alts)
            matched += m
        if matched:
            score = total + matched
            if "amber" in r.name and not ({"amber", "leap", "sander", "pmemd"} & qtoks):
                score *= 0.9
            out.append((r, score, matched, len(groups)))
    out.sort(key=lambda x: (-x[1], x[0].name))
    return out[:limit]
