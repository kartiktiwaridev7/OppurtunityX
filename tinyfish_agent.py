import os
import json
import re
from typing import AsyncGenerator, Dict, List, Any
import httpx

TINYFISH_SEARCH_URL = "https://api.search.tinyfish.ai"
TINYFISH_AGENT_SSE_URL = "https://agent.tinyfish.ai/v1/automation/run-sse"

# Reliable fallback portals if a search query returns low-quality aggregator links
CURATED_PORTALS = {
    "hackathon": [
        "https://devpost.com/hackathons?status[]=open",
        "https://mlh.io/seasons/2026/events",
    ],
    "internship": [
        "https://internshala.com/internships/",
        "https://unstop.com/internships",
    ],
    "scholarship": [
        "https://www.scholarships.com/financial-aid/college-scholarships/scholarship-directory",
    ],
    "grant": [
        "https://www.grants.gov/search-grants",
    ],
    "startup_program": [
        "https://www.ycombinator.com/apply",
        "https://www.f6s.com/programs",
    ],
}

BLOCKED_DOMAINS = ["youtube.com", "reddit.com", "quora.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com/posts"]


def get_api_key() -> str:
    key = os.getenv("TINYFISH_API_KEY", "").strip()
    if not key:
        raise ValueError("TINYFISH_API_KEY is missing in .env")
    return key


async def discover_urls_via_tinysearch(
    categories: List[str],
    skills: List[str],
    interests: List[str],
    preferences: str,
    max_sites: int = 2,
) -> List[Dict[str, str]]:
    """Uses TinyFish TinySearch to autonomously find live opportunity pages."""
    api_key = get_api_key()
    headers = {"X-API-Key": api_key}
    discovered: List[Dict[str, str]] = []
    seen_urls = set()

    primary_focus = " ".join((interests[:2] + skills[:2])) or "tech AI software"

    async with httpx.AsyncClient(timeout=25.0) as client:
        for cat in categories:
            if len(discovered) >= max_sites:
                break
            cat_label = cat.replace("_", " ")
            query = f"apply {cat_label} {primary_focus} {preferences} open 2026"
            try:
                resp = await client.get(
                    TINYFISH_SEARCH_URL,
                    headers=headers,
                    params={"query": query},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    results = data.get("results", [])
                    for item in results:
                        url = item.get("url", "")
                        if not url or url in seen_urls:
                            continue
                        if any(bad in url.lower() for bad in BLOCKED_DOMAINS):
                            continue
                        seen_urls.add(url)
                        discovered.append({
                            "url": url,
                            "category": cat,
                            "source_title": item.get("title", url),
                        })
                        break
            except Exception:
                pass

            # Fallback to curated live portal for that category if search didn't find a clean target
            if not any(d["category"] == cat for d in discovered):
                fallback_list = CURATED_PORTALS.get(cat, [])
                for fb_url in fallback_list:
                    if fb_url not in seen_urls:
                        seen_urls.add(fb_url)
                        discovered.append({
                            "url": fb_url,
                            "category": cat,
                            "source_title": f"Live {cat_label.title()} Portal",
                        })
                        break

    return discovered[:max_sites]


def _extract_json_payload(raw_result: Any) -> List[Dict[str, Any]]:
    """Safely extracts opportunity objects regardless of how TinyAgent wraps the JSON."""
    if raw_result is None:
        return []

    if isinstance(raw_result, str):
        # Strip markdown fences if present
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_result.strip(), flags=re.MULTILINE)
        try:
            raw_result = json.loads(cleaned)
        except Exception:
            match = re.search(r"(\{.*\}|\[.*\])", cleaned, re.DOTALL)
            if match:
                try:
                    raw_result = json.loads(match.group(1))
                except Exception:
                    return []
            else:
                return []

    if isinstance(raw_result, list):
        return [x for x in raw_result if isinstance(x, dict)]

    if isinstance(raw_result, dict):
        for key in ("opportunities", "items", "results", "data", "result"):
            val = raw_result.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                nested = _extract_json_payload(val)
                if nested:
                    return nested
        # Single opportunity object returned directly
        if "title" in raw_result or "name" in raw_result:
            return [raw_result]

    return []


async def stream_extract_site(
    url: str,
    category: str,
    skills: List[str],
    interests: List[str],
    preferences: str,
    stealth: bool = False,
) -> AsyncGenerator[Dict[str, Any], None]:
    """
    Calls TinyFish TinyAgent /v1/automation/run-sse on a live URL.
    Yields real-time STREAMING_URL, PROGRESS, and extracted opportunities.
    """
    api_key = get_api_key()
    cat_label = category.replace("_", " ")
    user_context = f"Skills: {', '.join(skills)}. Interests: {', '.join(interests)}. Preferences: {preferences}."

    goal = (
        f"You are navigating a live website to discover real {cat_label} opportunities for a user ({user_context}). "
        f"1. Dismiss any cookie consent or popup banner if one appears. "
        f"2. Look at the live listings on this page (scroll down if needed to load listings). "
        f"3. Extract up to 4 real, currently visible {cat_label} opportunities. "
        f"For each opportunity, extract: title, organization, category ('{cat_label}'), deadline (exact date or 'Rolling' / 'Not specified'), "
        f"eligibility (who can apply, location/remote), rewards (prize pool, stipend, funding, or benefits), "
        f"application_link (exact URL to apply or view details — default to '{url}' if link is on this page), "
        f"required_skills (array of 2-5 keywords), and summary (1-2 crisp sentences). "
        f"Return STRICT JSON only in this exact format: "
        f'{{"opportunities": [{{"title": "...", "organization": "...", "category": "{cat_label}", '
        f'"deadline": "...", "eligibility": "...", "rewards": "...", "application_link": "...", '
        f'"required_skills": ["..."], "summary": "..."}}]}}'
    )

    payload = {
        "url": url,
        "goal": goal,
        "browser_profile": "stealth" if stealth else "lite",
    }

    headers = {
        "X-API-Key": api_key,
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }

    timeout = httpx.Timeout(connect=20.0, read=180.0, write=20.0, pool=20.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream(
            "POST", TINYFISH_AGENT_SSE_URL, headers=headers, json=payload
        ) as response:
            if response.status_code != 200:
                body = await response.aread()
                yield {
                    "event": "error",
                    "message": f"TinyFish API returned {response.status_code}: {body.decode('utf-8', errors='ignore')[:200]}",
                }
                return

            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue

                try:
                    evt = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                evt_type = str(evt.get("type", "")).upper()

                if evt_type == "STARTED":
                    yield {
                        "event": "log",
                        "message": f"TinyFish browser launched for {url}",
                    }

                elif evt_type == "STREAMING_URL":
                    stream_url = evt.get("streaming_url") or evt.get("streamingUrl")
                    if stream_url:
                        yield {
                            "event": "streaming_url",
                            "url": stream_url,
                            "target_site": url,
                        }

                elif evt_type == "PROGRESS":
                    purpose = evt.get("purpose") or evt.get("message") or "Navigating live page..."
                    yield {
                        "event": "log",
                        "message": f"[TinyFish] {purpose}",
                    }

                elif evt_type == "COMPLETE":
                    status = str(evt.get("status", "")).upper()
                    raw = (
                        evt.get("resultJson")
                        or evt.get("result_json")
                        or evt.get("result")
                    )
                    items = _extract_json_payload(raw)
                    # Normalize every extracted item so frontend never breaks
                    normalized = []
                    for item in items:
                        title = item.get("title") or item.get("name")
                        if not title:
                            continue
                        link = item.get("application_link") or item.get("url") or item.get("link") or url
                        if isinstance(link, str) and link.startswith("/"):
                            # Resolve relative link
                            from urllib.parse import urljoin
                            link = urljoin(url, link)
                        req_skills = item.get("required_skills") or item.get("skills") or []
                        if isinstance(req_skills, str):
                            req_skills = [s.strip() for s in req_skills.split(",") if s.strip()]

                        normalized.append({
                            "title": str(title).strip(),
                            "organization": str(item.get("organization") or item.get("host") or "Verified Listing").strip(),
                            "category": str(item.get("category") or cat_label).strip().title(),
                            "deadline": str(item.get("deadline") or "Check link").strip(),
                            "eligibility": str(item.get("eligibility") or "Open — check details").strip(),
                            "rewards": str(item.get("rewards") or item.get("prize") or item.get("stipend") or "See listing").strip(),
                            "application_link": str(link).strip(),
                            "required_skills": req_skills,
                            "summary": str(item.get("summary") or item.get("description") or "").strip(),
                            "source_url": url,
                        })

                    yield {
                        "event": "extracted",
                        "status": status,
                        "site": url,
                        "opportunities": normalized,
                    }