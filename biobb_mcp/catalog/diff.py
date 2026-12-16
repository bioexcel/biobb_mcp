"""Compare two catalog snapshots: a readable changelog and an additive/breaking classification.

additive  -> safe to ship automatically once the checks pass (version bumps, new blocks/packages/workflows,
             new optional arguments or properties, new allowed values).
breaking  -> needs a maintainer: removed or renamed blocks, arguments or properties, a new required argument,
             removed formats or allowed values, changed defaults of blocks that curated workflows use,
             a retired package or workflow.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from biobb_mcp.catalog.model import Block, Catalog


@dataclass
class Change:
    kind: str  # additive | breaking
    what: str


@dataclass
class Diff:
    changes: list[Change] = field(default_factory=list)

    def add(self, kind: str, what: str) -> None:
        self.changes.append(Change(kind, what))

    @property
    def classification(self) -> str:
        if not self.changes:
            return "none"
        return "breaking" if any(c.kind == "breaking" for c in self.changes) else "additive"

    def markdown(self, old: Catalog, new: Catalog) -> str:
        lines = [f"## Catalog update: {self.classification}", "",
                 f"From the build of {old.built_at} to {new.built_at} (release set {new.release_set}).", ""]
        for kind in ("breaking", "additive"):
            items = [c.what for c in self.changes if c.kind == kind]
            if items:
                lines += [f"### {kind.capitalize()} ({len(items)})", ""] + [f"- {i}" for i in items] + [""]
        if not self.changes:
            lines.append("No changes.")
        return "\n".join(lines)


def _blocks_used_by_templates(cat: Catalog) -> set[str]:
    used = set()
    for r in cat.workflows.values():
        for spec in r.templates.values():
            used |= {s.tool for s in spec.block_steps()}
    return used


def _values_used(cat: Catalog, block: str, prop: str) -> set[str]:
    vals = set()
    for r in cat.workflows.values():
        for spec in r.templates.values():
            for s in spec.block_steps():
                if s.tool == block and prop in s.properties:
                    v = s.properties[prop]
                    for x in (v if isinstance(v, list) else [v]):
                        vals.add(str(x))
    return vals


def _diff_block(d: Diff, old: Block, new: Block, used: set[str], new_cat: Catalog) -> None:
    n = new.name
    if old.module != new.module:
        d.add("breaking", f"`{n}`: module moved from {old.module} to {new.module}")
    op, np_ = {p.name: p for p in old.ports}, {p.name: p for p in new.ports}
    for k in op.keys() - np_.keys():
        d.add("breaking", f"`{n}`: file argument `{k}` removed")
    for k in np_.keys() - op.keys():
        d.add("breaking" if np_[k].required else "additive", f"`{n}`: new {'required' if np_[k].required else 'optional'} file argument `{k}`")
    for k in op.keys() & np_.keys():
        a, b = op[k], np_[k]
        if b.required and not a.required:
            d.add("breaking", f"`{n}`: file argument `{k}` is now required")
        gone = set(a.exts) - set(b.exts)
        added = set(b.exts) - set(a.exts)
        if gone:
            d.add("breaking", f"`{n}.{k}`: formats removed: {', '.join(sorted(gone))}")
        if added:
            d.add("additive", f"`{n}.{k}`: new formats: {', '.join(sorted(added))}")
    oq, nq = {p.name: p for p in old.properties}, {p.name: p for p in new.properties}
    for k in oq.keys() - nq.keys():
        if oq[k].common:
            # biobb_common properties are accepted by every block whatever its schema says
            d.add("additive", f"`{n}`: common property `{k}` no longer documented in its schema")
        else:
            d.add("breaking", f"`{n}`: property `{k}` removed")
    for k in nq.keys() - oq.keys():
        d.add("additive", f"`{n}`: new property `{k}`")
    for k in oq.keys() & nq.keys():
        a, b = oq[k], nq[k]
        if a.type != b.type:
            d.add("breaking", f"`{n}.{k}`: type changed from {a.type} to {b.type}")
        if a.enum and b.enum:
            gone = {str(x) for x in a.enum} - {str(x) for x in b.enum}
            added = {str(x) for x in b.enum} - {str(x) for x in a.enum}
            if gone:
                hit = gone & _values_used(new_cat, n, k)
                d.add("breaking" if hit else "additive", f"`{n}.{k}`: allowed values removed: {', '.join(sorted(gone))}"
                      + (f" (used by curated workflows: {', '.join(sorted(hit))})" if hit else ""))
            if added:
                d.add("additive", f"`{n}.{k}`: new allowed values: {', '.join(sorted(added))}")
        if a.default != b.default and not a.common:
            d.add("breaking" if n in used else "additive", f"`{n}.{k}`: default changed from {a.default!r} to {b.default!r}")


def diff_catalogs(old: Catalog, new: Catalog) -> Diff:
    d = Diff()
    for p in old.packages.keys() - new.packages.keys():
        d.add("breaking", f"package **{p}** retired ({new.skipped.get(p, 'not in the registry any more')})")
    for p in new.packages.keys() - old.packages.keys():
        d.add("additive", f"new package **{p}** {new.packages[p].version} ({len(new.packages[p].blocks)} blocks)")
    for p in old.packages.keys() & new.packages.keys():
        if old.packages[p].version != new.packages[p].version:
            d.add("additive", f"**{p}** {old.packages[p].version} → {new.packages[p].version}")
    used = _blocks_used_by_templates(new)
    for b in old.blocks.keys() - new.blocks.keys():
        if old.blocks[b].package in new.packages:
            d.add("breaking", f"block `{b}` removed from {old.blocks[b].package}")
    for b in new.blocks.keys() - old.blocks.keys():
        if new.blocks[b].package in old.packages:
            d.add("additive", f"new block `{b}` in {new.blocks[b].package}")
    for b in old.blocks.keys() & new.blocks.keys():
        _diff_block(d, old.blocks[b], new.blocks[b], used, new)
    for w in old.workflows.keys() - new.workflows.keys():
        d.add("breaking", f"workflow **{w}** removed")
    for w in new.workflows.keys() - old.workflows.keys():
        d.add("additive", f"new workflow **{w}**")
    for w in old.workflows.keys() & new.workflows.keys():
        a, b = old.workflows[w], new.workflows[w]
        for fl in set(a.templates) | set(b.templates):
            ta, tb = a.templates.get(fl), b.templates.get(fl)
            if ta is None or tb is None:
                d.add("additive" if tb else "breaking", f"workflow **{w}**: {fl} template {'added' if tb else 'removed'}")
            elif ta.model_dump() != tb.model_dump():
                d.add("additive", f"workflow **{w}**: {fl} template updated")
    return d
