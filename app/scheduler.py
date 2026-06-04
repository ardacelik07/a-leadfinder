"""Background scheduler that runs the agent throughout the day.

Jobs:
  - discovery: run the discover->enrich->score->draft pipeline for active campaigns
  - followups: create follow-up drafts for non-responders
  - send: dispatch approved messages (respecting the daily cap)

When REQUIRE_APPROVAL is true, the send job only ships messages a human has
approved in the dashboard.
"""
from __future__ import annotations

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import select

from app.agent import pipeline
from app.db import init_db, session_scope
from app.models import Campaign
from app.outreach import sequences

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("scheduler")


def job_discovery() -> None:
    with session_scope() as s:
        campaign_ids = list(
            s.scalars(select(Campaign.id).where(Campaign.active.is_(True)))
        )
    for cid in campaign_ids:
        try:
            pipeline.run_for_campaign(cid)
        except Exception:  # noqa: BLE001
            logger.exception("Discovery job failed for campaign %s", cid)


def job_followups() -> None:
    try:
        created = sequences.schedule_followups()
        logger.info("Created %s follow-up drafts", created)
    except Exception:  # noqa: BLE001
        logger.exception("Follow-up job failed")


def job_send() -> None:
    try:
        sequences.send_approved()
    except Exception:  # noqa: BLE001
        logger.exception("Send job failed")


def build_scheduler() -> BlockingScheduler:
    sched = BlockingScheduler(timezone="Europe/Istanbul")
    # Discover a few times per business day
    sched.add_job(job_discovery, "cron", hour="9,13,17", id="discovery")
    # Follow-ups once a day
    sched.add_job(job_followups, "cron", hour=10, id="followups")
    # Drip-send every 30 minutes during business hours
    sched.add_job(job_send, "cron", day_of_week="mon-fri", hour="9-18", minute="*/30", id="send")
    return sched


def main() -> None:
    init_db()
    sched = build_scheduler()
    logger.info("Scheduler started. Jobs: %s", [j.id for j in sched.get_jobs()])
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
