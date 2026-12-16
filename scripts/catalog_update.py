#!/usr/bin/env python3
"""Rebuild the catalog and compare it with the committed snapshot (used by .github/workflows/catalog-update.yml).

    python scripts/catalog_update.py [--dry-run] [--out biobb_mcp/data]

Writes the new snapshot (unless --dry-run), prints the changelog, and, on GitHub Actions, sets the outputs
`classification` (none | additive | breaking) and `changelog` (path to the markdown file).
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from biobb_mcp.catalog.build import DATA_DIR, build  # noqa: E402
from biobb_mcp.catalog.diff import diff_catalogs  # noqa: E402
from biobb_mcp.catalog.model import Catalog  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=DATA_DIR)
    ap.add_argument("--dry-run", action="store_true", help="report the diff without touching the snapshot")
    a = ap.parse_args()
    old = Catalog.model_validate_json((a.out / "catalog.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        new = build(Path(tmp))
        d = diff_catalogs(old, new)
        md = d.markdown(old, new)
        print(md)
        changelog = Path(tempfile.gettempdir()) / "biobb_mcp_catalog_changelog.md"
        changelog.write_text(md + "\n")
        if not a.dry_run and d.classification != "none":
            for item in Path(tmp).iterdir():
                dest = a.out / item.name
                if dest.is_dir():
                    shutil.rmtree(dest)
                elif dest.exists():
                    dest.unlink()
                shutil.move(str(item), dest)
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a") as f:
            f.write(f"classification={d.classification}\nchangelog={changelog}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
