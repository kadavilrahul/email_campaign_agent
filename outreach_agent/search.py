from __future__ import annotations

from urllib.parse import urlencode


def recruiter_search_url(company: str, role: str) -> str:
    query = f'"{company.strip()}" "{role.strip()}" recruiter OR "talent acquisition" contact email'
    return "https://duckduckgo.com/?" + urlencode({"q": query})


def company_careers_search_url(company: str, role: str = "") -> str:
    parts = [f'"{company.strip()}"', "careers jobs vacancies India"]
    if role.strip():
        parts.append(f'"{role.strip()}"')
    return "https://duckduckgo.com/?" + urlencode({"q": " ".join(parts)})
