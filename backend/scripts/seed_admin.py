"""Admin-driven seed catalog CLI (plan 80 P2.9).

The same service + audit lane as the Sources UI / setup wizard, for an
operator who would rather not click. It is **never** run by the installer or
the container entrypoint: boot keeps writing no catalog rows.

Commands::

    python scripts/seed_admin.py status [--json]
    python scripts/seed_admin.py apply --default [--plan] [--dry-run] [--json]
    python scripts/seed_admin.py apply --pack <dir-or-zip> [--dry-run] [--json]

``status`` lists the sources and shows the synthesised *available* default
tile (and whether the catalog is empty). ``apply --default`` installs the
image-baked default through the normal sync → approve → apply lane;
``apply --default --plan`` instead prints the read-only plan (the pending
version is registered, nothing is approved or applied). ``apply --pack``
registers a local pack as a ``file`` source and follows the same lane.
``--dry-run`` prints the manifest/plan summary and writes no catalog; an
absent baked bundle is a typed error (nothing is fabricated).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import sys
import zipfile
from pathlib import Path

# Ensure backend path is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class _CliActor:
    """The synthetic SYSTEM_ADMIN actor (audit ``user_id`` is null)."""

    user_id = None
    tenant_id = None

    def __init__(self) -> None:
        from app.models.enums import Role

        self.role = Role.SYSTEM_ADMIN


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="list sources and the available default tile")
    status.add_argument("--json", action="store_true", help="machine-readable output")

    apply = sub.add_parser("apply", help="install/import a catalog through the normal lane")
    apply.add_argument(
        "--default", action="store_true", help="install the image-baked default catalog"
    )
    apply.add_argument(
        "--pack", metavar="PATH", help="a pack directory or zip to import (file source)"
    )
    apply.add_argument(
        "--dry-run", action="store_true", help="print the manifest/plan summary only"
    )
    apply.add_argument(
        "--plan",
        action="store_true",
        help="preview the default catalog plan (registers the pending version, installs nothing)",
    )
    apply.add_argument("--json", action="store_true", help="machine-readable output")
    return parser


def _mark_apply_failures(payload: dict) -> dict:
    """Surface a failed apply as a non-``ok`` CLI result.

    A stage error closes the run ``failed`` and carries its reason in the
    run stats; the command must not report ``installed``/``applied`` and exit
    zero on it. ``partial`` stays a success-with-warnings (the pointer
    advances and the explicit re-apply door retries the failed items).
    """
    stats = payload.get("stats") or {}
    failed = {
        str(version_id): entry
        for version_id, entry in stats.items()
        if isinstance(entry, dict) and entry.get("status") not in ("ok", "partial")
    }
    if failed:
        payload["status"] = "failed"
        payload["failed"] = True
        payload["stage_errors"] = {
            version_id: {
                "error": entry.get("error"),
                "stages": {
                    stage: detail
                    for stage, detail in (entry.get("stage_stats") or {}).items()
                    if isinstance(detail, dict) and detail.get("errors")
                },
            }
            for version_id, entry in failed.items()
        }
    return payload


def _print(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, default=str, sort_keys=True))
        return
    for key, value in payload.items():
        if isinstance(value, (dict, list)):
            print(f"{key}:")
            print(json.dumps(value, indent=2, default=str, sort_keys=True))
        else:
            print(f"{key}: {value}")


def _read_manifest(path: Path) -> dict:
    if path.is_dir():
        manifest_path = path / "manifest.json"
        if not manifest_path.is_file():
            raise SystemExit(f"not a pack directory (no manifest.json): {path}")
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    try:
        with zipfile.ZipFile(path) as archive:
            return json.loads(archive.read("manifest.json"))
    except (KeyError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"not a pack zip (missing manifest.json): {path}") from exc


def _pack_zip_bytes(path: Path) -> bytes:
    if path.is_file():
        return path.read_bytes()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for file_path in sorted(path.rglob("*")):
            if file_path.is_file():
                archive.write(file_path, file_path.relative_to(path).as_posix())
    return buffer.getvalue()


async def _status() -> dict:
    from app.core import tenant_context
    from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
    from app.services.seed import catalog_admin_service, sources_service

    if not DATABASE_AVAILABLE:
        raise SystemExit("database is not available")
    with tenant_context.system_scope("cli:seed-admin:status"):
        async with AsyncSessionLocal() as session:
            actor = _CliActor()
            sources = await sources_service.list_sources_for_actor(session, actor)
            return {
                "catalog_empty": await catalog_admin_service.catalog_is_empty(session),
                "available_default": catalog_admin_service.available_default_tile(),
                "sources": sources,
            }


async def _apply_default(dry_run: bool, plan: bool = False) -> dict:
    from app.core import tenant_context
    from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
    from app.services.seed import sources_service
    from app.services.seed.default_source import load_baked_pack

    if not DATABASE_AVAILABLE:
        raise SystemExit("database is not available")
    if dry_run:
        pack = load_baked_pack()
        return {
            "dry_run": True,
            "would_install": "default",
            "pack_id": pack.manifest.get("id"),
            "pack_version": pack.manifest.get("version"),
            "digest": pack.digest,
            "item_files": len(pack.manifest.get("item_files") or []),
        }
    with tenant_context.system_scope("cli:seed-admin:apply-default"):
        async with AsyncSessionLocal() as session:
            # ``--plan`` is the same preview the UI uses: the pending version
            # is registered and planned, but nothing is approved or applied.
            result = await sources_service.install_default(
                session, actor=_CliActor(), apply=not plan
            )
            await session.commit()
            return result if plan else _mark_apply_failures(result)


async def _apply_pack(path: Path, dry_run: bool) -> dict:
    from app.core import tenant_context
    from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
    from app.services.seed import sources_service

    if not DATABASE_AVAILABLE:
        raise SystemExit("database is not available")
    manifest = _read_manifest(path)
    if dry_run:
        return {
            "dry_run": True,
            "would_import": str(path),
            "pack_id": manifest.get("id"),
            "pack_version": manifest.get("version"),
            "priority": manifest.get("priority"),
            "item_files": len(manifest.get("item_files") or []),
        }

    pack_id = str(manifest.get("id") or "cli-pack")
    uri = f"cli://seed-admin/{pack_id}"
    content = _pack_zip_bytes(path)
    with tenant_context.system_scope("cli:seed-admin:apply-pack"):
        async with AsyncSessionLocal() as session:
            actor = _CliActor()
            from sqlalchemy import select

            from app.models.enums import SeedSourceKind
            from app.models.seed_source_model import SeedSource

            source = (
                await session.execute(
                    select(SeedSource).where(
                        SeedSource.kind == SeedSourceKind.FILE, SeedSource.uri == uri
                    )
                )
            ).scalar_one_or_none()
            if source is None:
                source = await sources_service.create_source(
                    session,
                    kind="file",
                    priority=int(manifest.get("priority") or 0),
                    scope="system",
                    actor=actor,
                    uri=uri,
                )
            elif int(source.priority or 0) != int(manifest.get("priority") or 0):
                raise SystemExit(
                    f"source {uri} has priority {source.priority}, pack declares "
                    f"{manifest.get('priority')} — register a matching source"
                )
            version = await sources_service.register_upload(
                session,
                source,
                content=content,
                filename=path.name,
                actor=actor,
                pack_id=pack_id,
                version_str=str(manifest.get("version") or "1.0.0"),
                license_id=str(manifest.get("license") or "CC0-1.0"),
            )
            await session.commit()
            await session.refresh(source)
            if version.status.value == "pending":
                await sources_service.approve_version(session, version, actor=actor)
                await session.commit()
            outcome = await sources_service.apply_version(session, source, version, actor=actor)
            await session.refresh(source)
            return _mark_apply_failures(
                {
                    "status": "applied",
                    "source_id": str(source.id),
                    "version_id": str(version.id),
                    "digest": version.digest,
                    "runs": {str(k): str(v) for k, v in outcome.runs.items()},
                    "statuses": {
                        str(k): s.value if s else None for k, s in outcome.statuses.items()
                    },
                    "stats": outcome.stats,
                    "source": await sources_service.source_view(session, source),
                }
            )


async def _main_async(args: argparse.Namespace) -> dict:
    if args.command == "status":
        payload = await _status()
    elif args.command == "apply":
        if bool(args.default) == bool(args.pack):
            raise SystemExit("choose exactly one of --default or --pack <path>")
        if args.default:
            payload = await _apply_default(bool(args.dry_run), bool(args.plan))
        else:
            payload = await _apply_pack(Path(args.pack).expanduser(), bool(args.dry_run))
    else:  # pragma: no cover - argparse enforces
        raise SystemExit(f"unknown command {args.command!r}")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    # The sub-parsers carry their own --json; fall back to the global one.
    if not getattr(args, "json", False):
        args.json = any(token == "--json" for token in sys.argv[1:])
    try:
        payload = asyncio.run(_main_async(args))
    except Exception as exc:  # surface the typed code, never a traceback for the operator
        code = getattr(exc, "code", None)
        message = str(exc)
        print(json.dumps({"error": code, "message": message}, sort_keys=True))
        return 1
    _print(payload, bool(getattr(args, "json", False)))
    return 1 if payload.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
