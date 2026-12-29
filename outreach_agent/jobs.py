from __future__ import annotations

import html
import hashlib
import ipaddress
import json
import re
import socket
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
TAG_RE = re.compile(r"<[^>]+>")


def plain_text(value: str) -> str:
    value = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", value or "")
    value = TAG_RE.sub(" ", value)
    value = html.unescape(value)
    return "\n".join(re.sub(r"\s+", " ", line).strip() for line in value.splitlines() if line.strip())


def fetch_remotive(url: str, max_results: int = 100) -> list[dict]:
    request_url = f"{url}?{urlencode({'category': 'software-dev', 'limit': max_results})}"
    request = Request(request_url, headers={"User-Agent": "SimpleOutreachAgent/0.1"})
    with urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))
    jobs = []
    for item in data.get("jobs", []):
        description = plain_text(item.get("description", ""))
        email_match = EMAIL_RE.search(description)
        jobs.append({
            "source_id": f"remotive:{item.get('id')}",
            "source": "Remotive",
            "title": plain_text(item.get("title", "Untitled role")),
            "company": plain_text(item.get("company_name", "Unknown company")),
            "location": plain_text(item.get("candidate_required_location", "Remote")),
            "url": item.get("url", ""),
            "description": description,
            "published_at": item.get("publication_date", ""),
            "contact_email": email_match.group(0) if email_match else "",
            "tags": item.get("tags", []),
        })
    return jobs


def fetch_jobicy(url: str, count: int = 100, geo: str = "apac,anywhere",
                 industry: str = "engineering", tag: str = "") -> list[dict]:
    params = {"count": max(1, min(100, count)), "geo": geo, "industry": industry}
    if tag.strip():
        params["tag"] = tag.strip()
    separator = "&" if "?" in url else "?"
    request = Request(url + separator + urlencode(params),
                      headers={"User-Agent": "SimpleOutreachAgent/0.1", "Accept": "application/json"})
    with urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))
    jobs = []
    for item in data.get("jobs", []):
        description = plain_text(item.get("jobDescription") or item.get("jobExcerpt") or "")
        email_match = EMAIL_RE.search(description)
        industries = item.get("jobIndustry", [])
        if isinstance(industries, str):
            industries = [industries]
        jobs.append({
            "source_id": f"jobicy:{item.get('id')}",
            "source": "Jobicy",
            "title": plain_text(item.get("jobTitle", "Untitled role")),
            "company": plain_text(item.get("companyName", "Unknown company")),
            "location": plain_text(item.get("jobGeo", "Remote")),
            "url": item.get("url", ""),
            "description": description,
            "published_at": item.get("pubDate", ""),
            "contact_email": email_match.group(0) if email_match else "",
            "tags": [plain_text(str(tag)) for tag in industries],
        })
    return jobs


class DuckDuckGoResultsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self.active_field = ""
        self.active_result: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if "result__a" in classes:
            self.active_result = {"url": values.get("href") or "", "title": "", "snippet": ""}
            self.results.append(self.active_result)
            self.active_field = "title"
        elif "result__snippet" in classes and self.results:
            self.active_result = self.results[-1]
            self.active_field = "snippet"

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self.active_field = ""
            self.active_result = None

    def handle_data(self, data: str) -> None:
        if self.active_result is not None and self.active_field:
            self.active_result[self.active_field] += data


def _ddg_target_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.hostname and parsed.hostname.endswith("duckduckgo.com"):
        query = parse_qs(parsed.query)
        target = (query.get("uddg") or query.get("u") or [""])[0]
        if target:
            return target
    return value


def _is_career_result(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    career_hosts = (
        "lever.co", "greenhouse.io", "ashbyhq.com", "myworkdayjobs.com",
        "workable.com", "smartrecruiters.com", "jobvite.com", "icims.com",
        "recruitee.com", "workday.com",
    )
    career_path = re.search(r"/(jobs?|careers?|openings?|positions?|vacancies)(/|$)", path) is not None
    return parsed.scheme in ("http", "https") and (
        any(host == domain or host.endswith("." + domain) for domain in career_hosts) or career_path
    )


def _company_from_job_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path_parts = [part for part in parsed.path.split("/") if part]
    if host.endswith("lever.co") or host.endswith("greenhouse.io") or host.endswith("ashbyhq.com"):
        if path_parts:
            return path_parts[0].replace("-", " ").title()
    labels = host.split(".")
    label = labels[0] if labels else "Company"
    if label in {"jobs", "careers", "career", "boards", "apply"} and len(labels) > 1:
        label = labels[1]
    return label.replace("-", " ").title() or "Company"


def _check_public_https_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("career page must use HTTPS")
    addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, parsed.port or 443)}
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("career page resolved to a non-public address")


class _PublicRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_career_page(url: str) -> str:
    _check_public_https_url(url)
    opener = build_opener(_PublicRedirectHandler())
    request = Request(url, headers={"User-Agent": "SimpleOutreachAgent/0.1", "Accept": "text/html"})
    with opener.open(request, timeout=10) as response:
        content_type = response.headers.get("Content-Type", "").lower()
        if "text/html" not in content_type:
            return ""
        return response.read(1_000_000).decode("utf-8", errors="replace")


def fetch_duckduckgo_jobs(url: str, query: str | list[str], max_results: int = 20) -> list[dict]:
    """Search public DuckDuckGo HTML results for company career and ATS job pages.

    DuckDuckGo documents HTML as a non-JavaScript search interface, not a JSON API;
    this deliberately makes a small set of role/location queries per collection
    and reports access or page-format failures to the caller.
    """
    queries = [query] if isinstance(query, str) else query
    jobs = []
    seen_urls: set[str] = set()
    fetched_pages = 0
    parsed_links = career_links = 0
    errors: list[str] = []
    separator = "&" if "?" in url else "?"
    for search_query in queries:
        request = Request(url + separator + urlencode({"q": search_query}),
                          headers={"User-Agent": "Mozilla/5.0 (compatible; SimpleOutreachAgent/0.1)",
                                   "Accept": "text/html"})
        try:
            with urlopen(request, timeout=30) as response:
                document = response.read(2_000_000).decode("utf-8", errors="replace")
        except Exception as exc:
            errors.append(f"{search_query}: {exc}")
            continue
        parser = DuckDuckGoResultsParser()
        parser.feed(document)
        if not parser.results:
            if "no results" not in document.lower():
                errors.append(f"{search_query}: no parseable result links (page markup may have changed or access may be blocked)")
            continue
        parsed_links += len(parser.results)
        for item in parser.results:
            target_url = _ddg_target_url(urljoin("https://html.duckduckgo.com", item["url"]))
            if not _is_career_result(target_url):
                continue
            career_links += 1
            canonical = target_url.split("#", 1)[0].rstrip("/")
            if canonical in seen_urls:
                continue
            seen_urls.add(canonical)
            title = plain_text(item["title"])
            description = plain_text(item["snippet"])
            email_match = EMAIL_RE.search(title + " " + description)
            eligible_text = (title + " " + description).lower()
            if "india" in eligible_text:
                location = "India (verify on posting)"
            elif "apac" in eligible_text:
                location = "APAC (verify on posting)"
            elif "worldwide" in eligible_text or "anywhere" in eligible_text:
                location = "Worldwide (verify on posting)"
            elif "remote" in eligible_text:
                location = "Remote (verify eligibility on posting)"
            else:
                location = "Eligibility not verified"
            if not email_match and fetched_pages < 10:
                fetched_pages += 1
                try:
                    page_html = _fetch_career_page(canonical)
                    email_match = EMAIL_RE.search(page_html)
                except Exception:
                    # Search snippets remain useful even when an employer page blocks fetching.
                    pass
            parsed = urlparse(canonical)
            host_id = (parsed.netloc + parsed.path).lower()
            source_id = "duckduckgo:" + hashlib.sha256(host_id.encode("utf-8")).hexdigest()[:20]
            jobs.append({
                "source_id": source_id,
                "source": "DuckDuckGo career search",
                "title": title or "Career listing",
                "company": _company_from_job_url(canonical),
                "location": location,
                "url": canonical,
                "description": description,
                "published_at": "",
                "contact_email": email_match.group(0) if email_match else "",
                "tags": [],
            })
            if len(jobs) >= max(1, max_results):
                return jobs
    if jobs:
        return jobs
    if errors and not parsed_links:
        raise RuntimeError("all DuckDuckGo searches failed: " + " | ".join(errors))
    if parsed_links and not career_links:
        raise RuntimeError(
            f"DuckDuckGo returned {parsed_links} links, but none matched a recognized job or careers URL"
        )
    if errors:
        raise RuntimeError("DuckDuckGo searches had errors: " + " | ".join(errors))
    return jobs
