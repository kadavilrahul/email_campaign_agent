from __future__ import annotations

def initial_draft(job: dict, profile: dict) -> tuple[str, str]:
    subject = f"Application: {job['title']} — {profile.get('name') or 'Candidate'}"
    matched = [term for term in (job.get("matched_terms") or []) if term]
    relevant = ", ".join(matched[:4]) if matched else "my software and engineering background"
    name = profile.get("name") or "Your Name"
    role = job.get("title") or "the open role"
    body = (
        "Hello Hiring Team,\n\n"
        f"I’m interested in the {role} position. My background includes {relevant}, along with "
        "building software and automation solutions. I’d welcome the opportunity to discuss how my experience could fit your team.\n\n"
        f"Regards,\n{name}\n"
    )
    if job.get("url"):
        body += f"\nRole details: {job['url']}\n"
    return subject, body
