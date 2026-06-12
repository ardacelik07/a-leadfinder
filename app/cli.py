"""Command-line interface for managing the lead agent.

Examples:
  python -m app.cli init-db
  python -m app.cli create-campaign --name "SaaS DACH" --icp "B2B SaaS founders..."
  python -m app.cli run --campaign 1 --limit 20
  python -m app.cli send
  python -m app.cli list-campaigns
"""
from __future__ import annotations

import argparse
import logging

from sqlalchemy import select

from app.agent import pipeline
from app.db import init_db, session_scope
from app.models import Campaign
from app.outreach import sequences

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


def cmd_init_db(_args) -> None:
    init_db()
    print("Database initialized.")


def cmd_create_campaign(args) -> None:
    init_db()
    with session_scope() as s:
        c = Campaign(
            name=args.name,
            icp_description=args.icp,
            sender_company=args.sender_company or "",
            sender_website=args.sender_website or "",
            sender_name=args.sender_name or "",
            sender_email=args.sender_email or "",
            product_pitch=args.product_pitch or "",
        )
        s.add(c)
        s.flush()
        print(f"Created campaign #{c.id}: {c.name}")


def cmd_list_campaigns(_args) -> None:
    with session_scope() as s:
        for c in s.scalars(select(Campaign)):
            flag = "active" if c.active else "inactive"
            print(f"#{c.id} [{flag}] {c.name}")


def cmd_run(args) -> None:
    summary = pipeline.run_for_campaign(args.campaign, limit=args.limit)
    print("Pipeline summary:", summary)


def cmd_send(args) -> None:
    result = sequences.send_approved(limit=args.limit, campaign_id=args.campaign)
    print("Send result:", result)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="B2B Lead AI Agent CLI")
    sub = p.add_subparsers(required=True)

    sub.add_parser("init-db").set_defaults(func=cmd_init_db)

    cc = sub.add_parser("create-campaign")
    cc.add_argument("--name", required=True)
    cc.add_argument("--icp", required=True, help="Ideal Customer Profile description")
    cc.add_argument("--sender-company", default="")
    cc.add_argument("--sender-website", default="")
    cc.add_argument("--sender-name", default="")
    cc.add_argument("--sender-email", default="")
    cc.add_argument("--product-pitch", default="")
    cc.set_defaults(func=cmd_create_campaign)

    sub.add_parser("list-campaigns").set_defaults(func=cmd_list_campaigns)

    run = sub.add_parser("run")
    run.add_argument("--campaign", type=int, required=True)
    run.add_argument("--limit", type=int, default=None)
    run.set_defaults(func=cmd_run)

    send = sub.add_parser("send")
    send.add_argument("--limit", type=int, default=None)
    send.add_argument("--campaign", type=int, default=None)
    send.set_defaults(func=cmd_send)

    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
