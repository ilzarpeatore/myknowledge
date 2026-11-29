"""Administrative commands.

kos migrate                 apply database migrations
kos create-user <username>  create the single account (password asked interactively)
kos reset-password <user>   change the password and close all sessions
kos verify-quotes           check every stored quote against its source fragment
kos scan-references         look for bibliographic references again in every source
kos download-whisper        download the speech-to-text model (worker, needs internet)
kos create-token <name> [--propose] [--decide]  token for an MCP client (shown once)
kos monitor                 run health checks; alert on changes (exit 1 if something failed)
kos remind                  send the daily study reminder (cards due)
kos record-event <kind> [k=v ...]  record an operational event (backup.sh uses it)
kos notify <title> <text>   send an alert to KOS_ALERT_URL (auto-update.sh uses it)
kos backup-excludes         uploaded originals the backup leaves out (TSV; backup.sh uses it)
kos missing-originals       originals missing from the store (re-upload them to restore them)
"""

import argparse
import asyncio
import getpass
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from kos.auth import service
from kos.db import get_sessionmaker

BACKEND_DIR = Path(__file__).resolve().parent.parent


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return cfg


def _ask_password() -> str:
    pw = getpass.getpass("Password: ")
    if pw != getpass.getpass("Repeat password: "):
        sys.exit("passwords do not match")
    return pw


async def _create_user(username: str) -> None:
    async with get_sessionmaker()() as db:
        await service.create_single_user(db, username, _ask_password())
    print(f"user {username!r} created")


async def _reset_password(username: str) -> None:
    async with get_sessionmaker()() as db:
        await service.reset_password(db, username, _ask_password())
    print("password changed; all sessions closed")


async def _ai_check() -> None:
    from pydantic import BaseModel

    from kos.ai import service

    class Pong(BaseModel):
        ok: bool
        language: str

    async with get_sessionmaker()() as db:
        try:
            out = await service.run_structured(
                db,
                task="check",
                prompt_key="connection_check",
                schema=Pong,
                instructions=(
                    "Return ok=true and the ISO code of the language of: «Hola, ¿qué tal?»"
                ),
            )
        except service.AIError as exc:
            sys.exit(f"AI check failed: {type(exc).__name__}: {exc}")
        run = await db.scalar(select_last_run())
    print(f"AI check ok: {out.model_dump()} | model {run.model_served} | cost {run.cost_usd} USD")


def select_last_run():
    from sqlalchemy import select

    from kos.models import AIRun

    return select(AIRun).order_by(AIRun.created_at.desc()).limit(1)


async def _scan_references() -> None:
    from kos.references.service import rescan_all

    async with get_sessionmaker()() as db:
        n = await rescan_all(db)
    print(f"queued {n} reference scans (the worker runs them)")


async def _reembed() -> None:
    from sqlalchemy import select

    from kos.ingestion.pipeline import embed_job
    from kos.models import SourceVersion

    async with get_sessionmaker()() as db:
        ids = (await db.scalars(select(SourceVersion.id))).all()
        db.add_all(embed_job(i) for i in ids)
        await db.commit()
    print(f"queued {len(ids)} embedding jobs")


async def _verify_quotes() -> None:
    from kos.evidence.service import audit_quotes

    async with get_sessionmaker()() as db:
        r = await audit_quotes(db)
    print(f"quotes checked: {r['checked']}; mismatches: {len(r['mismatches'])}")
    for m in r["mismatches"]:
        print(f"  evidence {m['evidence_id']} (claim {m['claim_id']})")
    if not r["ok"]:
        sys.exit(1)


async def _monitor() -> None:
    from kos import monitor

    async with get_sessionmaker()() as db:
        r = await monitor.monitor(db)
    for c in r["checks"]:
        mark = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}[c["status"]]
        print(f"{mark} {c['label']}: {c['detail']}")
    print("alert sent" if r["alerted"] else "no alert sent")
    if any(c["status"] == "fail" for c in r["checks"]):
        sys.exit(1)


async def _ops(what: str, *args) -> None:
    from kos import monitor

    async with get_sessionmaker()() as db:
        if what == "remind":
            print(await monitor.remind(db))
        else:
            await monitor.record(db, *args)
            print("recorded")


async def _originals(what: str) -> None:
    from kos.library import originals
    from kos.library.blobstore import get_store

    async with get_sessionmaker()() as db:
        if what == "excluded":
            sys.stdout.write(originals.tsv(await originals.excluded(db)))
            return
        rows = await originals.missing(db, get_store())
    for r in rows:
        print(f"{r['origin']:8} {r['size_bytes'] / 1e6:9.1f} MB  {r['filename']}  «{r['title']}»")
    print(f"{len(rows)} original(es) faltan" if rows else "no falta ningún original")
    if any(r["origin"] != "upload" for r in rows):
        sys.exit(1)  # those were in the backup: something went wrong


async def _disable_2fa(username: str) -> None:
    async with get_sessionmaker()() as db:
        await service.disable_second_factor(db, username)
    print(f"segundo factor desactivado para {username}; todas sus sesiones cerradas")


async def _calibrate(as_json: bool) -> None:
    import json

    from kos.ai import calibration

    async with get_sessionmaker()() as db:
        r = await calibration.report(db)
    if as_json:
        print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
        return
    print("UMBRALES")
    for t in r["thresholds"]:
        extra = f" ({t['decisions']} decisiones tuyas)" if "decisions" in t else ""
        print(f"- {t['name']}: {t['threshold']}{extra}: {t['verdict']}")
        if t.get("suggestion") is not None:
            print(f"    sugerencia: {t['suggestion']}  [{t['where']}]")
        for b in t.get("buckets", []):
            print(f"    {b['from']:.2f}-{b['to']:.2f}  sí {b['accepted']:3}  no {b['rejected']:3}")
    print("\nCOSTE (real frente a estimado)")
    for c in r["costs"]:
        print(
            f"- {c['task']}: {c['runs']} llamadas, {c['cost_usd']:.4f} USD; "
            f"{c['jobs_with_estimate']} con estimación ({c['estimated_usd']:.4f} estimado, "
            f"{c['real_usd']:.4f} real): {c['verdict']}"
        )


async def _notify(title: str, text: str) -> None:
    from kos import monitor

    print("alert sent" if await monitor.notify(title, text) else "no alert sent (KOS_ALERT_URL)")


async def _create_token(name: str, propose: bool, decide: bool = False) -> None:
    from kos.mcp_server import tokens

    async with get_sessionmaker()() as db:
        tok, raw = await tokens.create(db, name, propose or decide, decide)
    print(f"token «{tok.name}» ({tok.scopes}); copy it now, it is not shown again:\n{raw}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="kos")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    wk = sub.add_parser("worker")
    wk.add_argument(
        "--lanes",
        default="",
        help="carriles de trabajos que atiende: «ai» para el worker ligero de IA;"
        " vacío (por defecto) para todos",
    )
    sub.add_parser("download-models")
    sub.add_parser("download-whisper")
    sub.add_parser("monitor")
    sub.add_parser("remind")
    nt = sub.add_parser("notify")
    nt.add_argument("title")
    nt.add_argument("text")
    ev = sub.add_parser("record-event")
    ev.add_argument("kind")
    ev.add_argument("detail", nargs="*")
    tok = sub.add_parser("create-token")
    tok.add_argument("name")
    tok.add_argument("--propose", action="store_true", help="also allow proposing changes")
    tok.add_argument("--decide", action="store_true", help="also allow accepting/rejecting")
    sub.add_parser("reembed")
    sub.add_parser("calibrate").add_argument("--json", action="store_true")
    sub.add_parser("ai-check")
    sub.add_parser("verify-quotes")
    sub.add_parser("scan-references")
    sub.add_parser("backup-excludes")
    sub.add_parser("missing-originals")
    sub.add_parser("create-user").add_argument("username")
    sub.add_parser("reset-password").add_argument("username")
    sub.add_parser("disable-2fa").add_argument("username")
    args = parser.parse_args()

    try:
        if args.cmd == "migrate":
            command.upgrade(alembic_config(), "head")
        elif args.cmd == "download-models":
            from kos.config import get_settings
            from kos.embeddings import download_model

            s = get_settings()
            download_model(Path(s.embedding_model_dir), s.embedding_onnx_file)
            print(f"embedding model ready in {s.embedding_model_dir}")
        elif args.cmd == "calibrate":
            asyncio.run(_calibrate(args.json))
        elif args.cmd == "monitor":
            asyncio.run(_monitor())
        elif args.cmd == "remind":
            asyncio.run(_ops("remind"))
        elif args.cmd == "record-event":
            asyncio.run(
                _ops("record", args.kind, dict(x.split("=", 1) for x in args.detail if "=" in x))
            )
        elif args.cmd == "notify":
            asyncio.run(_notify(args.title, args.text))
        elif args.cmd == "create-token":
            asyncio.run(_create_token(args.name, args.propose, args.decide))
        elif args.cmd == "download-whisper":
            from kos.media.transcribe import download_model as whisper_download

            print(f"speech-to-text model ready in {whisper_download()}")
        elif args.cmd == "ai-check":
            asyncio.run(_ai_check())
        elif args.cmd == "verify-quotes":
            asyncio.run(_verify_quotes())
        elif args.cmd == "scan-references":
            asyncio.run(_scan_references())
        elif args.cmd == "backup-excludes":
            asyncio.run(_originals("excluded"))
        elif args.cmd == "missing-originals":
            asyncio.run(_originals("missing"))
        elif args.cmd == "reembed":
            asyncio.run(_reembed())
        elif args.cmd == "worker":
            from kos.jobs.worker import LANES
            from kos.jobs.worker import main as worker_main

            lanes = [x.strip() for x in (args.lanes or "").split(",") if x.strip()]
            unknown = [x for x in lanes if x not in LANES]
            if unknown:
                sys.exit(f"error: carril desconocido {unknown[0]!r} (hay: {', '.join(LANES)})")
            worker_main(lanes or None)
        elif args.cmd == "create-user":
            asyncio.run(_create_user(args.username))
        elif args.cmd == "reset-password":
            asyncio.run(_reset_password(args.username))
        elif args.cmd == "disable-2fa":
            asyncio.run(_disable_2fa(args.username))
    except (service.AuthError, ValueError) as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()
