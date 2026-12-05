"""Export the running instance's taxonomy/anatomy/catalog data into seed files.

The inverse of SeedService: serializes DB rows into the identity-keyed
seed-file format so a curator can build the canonical set via the UI + AI and
snapshot it into the catalog authoring home (the seeds repository pack; see
``app.core.seed_pack.bundled.seed_content_home``).

Usage (run from backend/ with the venv active, PYTHONPATH covering the repo):

    python scripts/export_seeds.py                     # global -> resolved home
    python scripts/export_seeds.py --dry-run           # preview only, no writes
    python scripts/export_seeds.py --source TENANT_ID  # a template tenant
    python scripts/export_seeds.py --out /tmp/myseeds  # custom output dir
    python scripts/export_seeds.py --no-backup         # skip the .backup-* dir

The default output is the resolved authoring home when it is a loose seed
tree; a pack home needs an explicit ``--out`` (loose files are not written
into a pack directory). The write is safe: files stage to .export-staging/,
existing files back up to .backup-<timestamp>/, then atomic write.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
from app.core.seed_pack import SeedContentHomeError, seed_content_home
from app.services.seed.seed_export_service import SeedExportService


def _parse_source(raw: str):
    if raw == "global":
        return None
    try:
        return UUID(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(  # noqa: B904 -- legacy raise; add explicit chaining when touched
            f"--source must be 'global' or a UUID tenant id, got: {raw!r}"
        )


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export the instance's catalog data into seed-file JSON."
    )
    parser.add_argument(
        "--source",
        type=_parse_source,
        default=None,
        help="'global' (default; tenant_id IS NULL rows) or a tenant UUID to treat as a template.",
    )
    parser.add_argument(
        "--out",
        "--dir",
        dest="out",
        type=Path,
        default=None,
        help="Output directory (default: the resolved loose authoring home).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview counts only; write nothing.",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip backing up existing files to .backup-<timestamp>/.",
    )
    args = parser.parse_args()

    if args.out is None:
        try:
            home = seed_content_home()
        except SeedContentHomeError as exc:
            parser.error(str(exc))
        if home.kind != "loose":
            parser.error(
                "the resolved catalog home is a pack; pass --out/--dir to name a "
                "loose export directory (loose files are never written into a pack)"
            )
        args.out = home.path

    if not DATABASE_AVAILABLE:
        print("Database is not available.")
        sys.exit(1)

    # --source global -> None (export global taxonomy)
    tenant_id = None if args.source is None or args.source == "global" else args.source

    async with AsyncSessionLocal() as session:
        svc = SeedExportService(session, tenant_id=tenant_id)

        if args.dry_run:
            payloads = await svc.export_all()
            print(f"Dry run — would write {len(payloads)} files to {args.out}:")
            for filename, payload in sorted(payloads.items()):
                items = payload.get("items", payload.get("biomarkers", []))
                count = len(items) if isinstance(items, list) else 0
                print(f"  {filename:28} {count:>5} items")
            return

        report = await svc.write_all(args.out, backup=not args.no_backup)

    print(f"Wrote seed files to {args.out}:")
    for filename, info in sorted(report["files"].items()):
        print(f"  {filename:28} {info['count']:>5} items  ({info['bytes']} bytes)")
    if report.get("backup_dir"):
        print(f"Backup of previous files: {report['backup_dir']}")
    print(f"Review the changes under: {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
