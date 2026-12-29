from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from outreach_agent.automation import send_all_contactable_jobs, send_queued
from outreach_agent.config import load_config, resolve_path
from outreach_agent.db import Store
from outreach_agent.service import collect


def view_database(config: dict) -> None:
    db_path = resolve_path(config.get("database", "outreach-agent.sqlite3"))
    store = Store(db_path)
    try:
        print(f"SQLite database: {db_path}")
        for table in ("jobs", "drafts", "runs", "suppressions"):
            count = store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"{table}: {count} row(s)")

        jobs = store.db.execute(
            "SELECT j.*, d.recipient AS draft_recipient, d.subject AS draft_subject, "
            "d.body AS draft_body, d.updated_at AS draft_updated_at "
            "FROM jobs j LEFT JOIN drafts d ON d.job_id=j.id ORDER BY j.id"
        ).fetchall()
        if jobs:
            print("\nStored job listings and drafts:")
            for job in jobs:
                print(f"\n[{job['id']}] {job['title']} — {job['company']}")
                print(f"  Source: {job['source']} ({job['source_id']})")
                print(f"  Location: {job['location'] or 'Not specified'}")
                print(f"  Email: {job['draft_recipient'] or job['contact_email'] or 'None'}")
                print(f"  Fit: {job['score']}/100 | State: {job['send_state']}")
                print(f"  Collected: {job['collected_at']} | Posted: {job['published_at'] or 'Unknown'}")
                print(f"  URL: {job['url']}")
                print(f"  Matched terms: {job['matched_terms'] or 'None'}")
                if job["draft_subject"] is not None:
                    print(f"  Draft subject: {job['draft_subject']}")
                    print(f"  Draft body: {job['draft_body']}")
        else:
            print("\nNo job listings are stored.")

        runs = store.db.execute(
            "SELECT id, started_at, fetched, inserted, error FROM runs ORDER BY id DESC LIMIT 20"
        ).fetchall()
        if runs:
            print("\nRecent collection runs (up to 20):")
            for run in runs:
                print(f"  #{run['id']} {run['started_at']}: fetched={run['fetched']}, "
                      f"inserted={run['inserted']}, error={run['error'] or 'none'}")

        suppressions = store.db.execute(
            "SELECT email, reason, created_at FROM suppressions ORDER BY created_at DESC"
        ).fetchall()
        if suppressions:
            print("\nSuppressed addresses:")
            for item in suppressions:
                print(f"  {item['email']} — {item['reason'] or 'no reason'} ({item['created_at']})")
    finally:
        store.close()


def clear_saved_data(config: dict) -> None:
    if not sys.stdin.isatty():
        print("Refusing to delete data without an interactive confirmation.")
        return
    print("This deletes every local job listing and its SQLite draft/send history, plus generated search-results-*.txt files.")
    print("It does not delete Gmail drafts, sent mail, collection run logs, or suppression records.")
    if input("Type DELETE to confirm: ").strip() != "DELETE":
        print("Deletion cancelled.")
        return

    db_path = resolve_path(config.get("database", "outreach-agent.sqlite3"))
    store = Store(db_path)
    try:
        jobs_count = store.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        store.db.execute("DELETE FROM jobs")
        store.db.commit()
    finally:
        store.close()

    results_dir = resolve_path(config.get("results_dir", "search-results"))
    files = list(results_dir.glob("search-results-*.txt")) if results_dir.exists() else []
    removed = 0
    for path in files:
        path.unlink()
        removed += 1
    print(f"Deleted {jobs_count} SQLite listing(s) and {removed} search result file(s).")


def save_search_results(config: dict, collection: dict) -> str:
    """Write every listing fetched during this collection to a timestamped text file."""
    automation = config.get("automation", {})
    timezone_name = automation.get("timezone", "Asia/Kolkata")
    now = datetime.now(ZoneInfo(timezone_name))
    output_dir = resolve_path(config.get("results_dir", "search-results"))
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"search-results-{now.strftime('%Y%m%d-%H%M%S-%f')}.txt"

    jobs = collection.get("results", [])
    source_counts = collection.get("source_counts", {})
    source_errors = collection.get("source_errors", [])

    lines = [
        "Job Search Results",
        f"Generated: {now.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"Listings fetched this run: {len(jobs)}",
        f"New email-address leads saved: {collection.get('inserted', 0)}",
        "",
        "Results by source:",
    ]
    for source_name, count in source_counts.items():
        lines.append(f"   {source_name}: {count}")
    if source_errors:
        lines.extend(["", "Source errors:"])
        lines.extend(f"   {error}" for error in source_errors)
    lines.extend([
        "",
    ])
    for index, job in enumerate(jobs, 1):
        contact_email = (job.get("contact_email") or "").strip()
        lines.extend([
            f"{index}. {job['title']} — {job['company']}",
            f"   Source: {job['source']}",
            f"   Location: {job['location'] or 'Not specified'}",
            f"   Fit score: {job['score']}/100",
            f"   Matched terms: {job['matched_terms'] or 'None'}",
            f"   Posted: {job['published_at'] or 'Unknown'}",
            f"   Email found: {contact_email or 'No email found'}",
            f"   Outreach eligible: {'Yes' if contact_email else 'No'}",
            f"   URL: {job['url']}",
            "",
        ])
    if not jobs:
        lines.append("No listings were returned by the enabled sources in this run.")
    output_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return str(output_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect job leads and send generated or queued Gmail drafts.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("collect", help="collect and rank current remote software jobs")
    sub.add_parser("list", help="show collected job listings in the terminal")
    sub.add_parser("send", help="send all eligible unsent posting emails without per-email review")
    sub.add_parser("send-all", help="send generated outreach to all unsent posting email addresses")
    sub.add_parser("daily", help="collect daily and send queued emails within the daily cap")
    sub.add_parser("run", help="alias for daily")
    sub.add_parser("web", help="start the local review page")
    sub.add_parser("view-db", help="show stored SQLite listings, drafts, runs, and suppressions")
    sub.add_parser("clear-data", help="delete local listings and generated search result files")
    args = parser.parse_args()
    config = load_config()

    if args.command == "collect":
        summary = collect(config, include_results=True)
        results_file = save_search_results(config, summary)
        summary = {key: value for key, value in summary.items() if key != "results"}
        print(f"Collection: {summary}")
        print(f"Search results saved to: {results_file}")
    elif args.command == "list":
        store = Store(config.get("database", "outreach-agent.sqlite3"))
        try:
            jobs = store.jobs(limit=100)
            if not jobs:
                print("No collected jobs yet. Choose Collect jobs first.")
            else:
                print(f"Collected jobs ({len(jobs)} shown):\n")
                for index, job in enumerate(jobs, 1):
                    location = job["location"] or "Location not specified"
                    contact_email = job["recipient"].strip()
                    print(f"{index}. {job['title']} — {job['company']}")
                    print(f"   Source: {job['source']}")
                    print(f"   {location} | Fit score: {job['score']}")
                    print(f"   Send-to email: {contact_email}")
                    print(f"   {job['url']}\n")
        finally:
            store.close()
    elif args.command == "view-db":
        view_database(config)
    elif args.command == "clear-data":
        clear_saved_data(config)
    elif args.command == "send":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        logging.info("Bulk email result: %s", send_all_contactable_jobs(config))
    elif args.command == "send-all":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        logging.info("Bulk email result: %s", send_all_contactable_jobs(config))
    elif args.command in ("daily", "run"):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        store = Store(config.get("database", "outreach-agent.sqlite3"))
        recovered = store.mark_stuck_sends_uncertain()
        store.close()
        if recovered:
            logging.error("Marked %d interrupted send(s) uncertain; check Gmail before retrying", recovered)
        automation = config.get("automation", {})
        collect_interval = max(1, int(automation.get("collect_interval_hours", 24))) * 60 * 60
        poll_interval = max(1, int(automation.get("poll_interval_minutes", 15))) * 60
        last_collect = time.monotonic() - collect_interval
        while True:
            now = time.monotonic()
            if now - last_collect >= collect_interval:
                try:
                    logging.info("Collection complete: %s", collect(config))
                except Exception:
                    logging.exception("Job collection failed")
                last_collect = time.monotonic()
            try:
                logging.info("Auto-send tick: %s", send_queued(config))
            except Exception:
                logging.exception("Auto-send tick failed")
            time.sleep(poll_interval)
    elif args.command == "web":
        import uvicorn
        from outreach_agent.web import create_app
        web_config = config.get("web", {})
        host = web_config.get("host", "127.0.0.1")
        port = int(web_config.get("port", 8765))
        print(f"Review page: http://{host}:{port}", flush=True)
        uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
