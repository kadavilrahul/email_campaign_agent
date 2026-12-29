from __future__ import annotations

import re


def score_job(job: dict, profile: dict) -> tuple[int, list[str]]:
    title = job.get("title", "").lower()
    text = " ".join([title, job.get("description", ""), " ".join(job.get("tags", []))]).lower()
    role_hits = [role for role in profile.get("roles", []) if role.lower() in title]
    skill_hits = [skill for skill in profile.get("skills", []) if re.search(r"(?<!\w)" + re.escape(skill.lower()) + r"(?!\w)", text)]
    location_text = job.get("location", "").lower()
    location_hits = [loc for loc in profile.get("locations", []) if loc.lower() in location_text]
    score = min(100, 25 * bool(role_hits) + min(60, 10 * len(skill_hits)) + 15 * bool(location_hits))
    return score, role_hits + skill_hits + location_hits
