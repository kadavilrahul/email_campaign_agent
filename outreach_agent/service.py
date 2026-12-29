from __future__ import annotations

import logging
from typing import Any

from outreach_agent.config import load_config, resolve_path
from outreach_agent.db import Store
from outreach_agent.drafts import initial_draft
from outreach_agent.jobs import EMAIL_RE, fetch_duckduckgo_jobs, fetch_jobicy, fetch_remotive
from outreach_agent.matching import score_job


def collect(config: dict[str, Any] | None = None, *, include_results: bool = False) -> dict[str, Any]:
    config = config or load_config()
    profile = config.get("profile", {})
    source = config.get("source", {})
    store = Store(resolve_path(config.get("database", "outreach-agent.sqlite3")))
    fetched = inserted = 0
    all_jobs: list[dict[str, Any]] = []
    source_errors: list[str] = []
    source_counts: dict[str, int] = {}
    try:
        fetchers = [("Remotive", lambda: fetch_remotive(
            source.get("remotive_url", "https://remotive.com/api/remote-jobs"),
            int(source.get("max_results", 100))))]
        if source.get("jobicy_enabled", False):
            fetchers.append(("Jobicy", lambda: fetch_jobicy(
                source.get("jobicy_url", "https://jobicy.com/api/jobs"),
                int(source.get("jobicy_count", 100)),
                source.get("jobicy_geo", "apac,anywhere"),
                source.get("jobicy_industry", "engineering"),
                source.get("jobicy_tag", "python,ai,backend"))))
        if source.get("duckduckgo_enabled", False):
            query = source.get("duckduckgo_query")
            if not query:
                roles = profile.get("roles", [])[:3] or ["Python Developer", "AI Engineer", "Backend Engineer"]
                locations = ["India", "remote"]
                # Short independent queries are more reliable than one long Boolean
                # expression and let DDG return company career pages it has indexed.
                query = [f'"{role}" {location} jobs' for role in roles for location in locations]
            fetchers.append(("DuckDuckGo", lambda: fetch_duckduckgo_jobs(
                source.get("duckduckgo_url", "https://html.duckduckgo.com/html/"),
                query, int(source.get("duckduckgo_max_results", 20)))))
        for source_name, fetch in fetchers:
            try:
                batch = fetch()
                source_counts[source_name] = len(batch)
                fetched += len(batch)
                all_jobs.extend(batch)
            except Exception as exc:
                source_counts[source_name] = 0
                source_errors.append(f"{source_name}: {exc}")
                logging.warning("%s search failed: %s", source_name, exc)
        for job in all_jobs:
            score, terms = score_job(job, profile)
            job["score"] = score
            job["matched_terms"] = terms
            if not EMAIL_RE.fullmatch(job.get("contact_email", "").strip()):
                continue
            job["subject"], job["body"] = initial_draft(job, profile)
            _, created = store.add_job(job)
            inserted += int(created)
        store.log_run(fetched, inserted, "; ".join(source_errors))
        summary: dict[str, Any] = {"fetched": fetched, "inserted": inserted}
        if include_results:
            summary["source_counts"] = source_counts
            summary["source_errors"] = source_errors
            summary["results"] = all_jobs
        return summary
    except Exception as exc:
        store.log_run(fetched, inserted, str(exc))
        raise
    finally:
        store.close()
