import os
import re
import json
from typing import List, Dict, Any
import httpx


def _tokenize(text: str) -> set:
    return set(re.findall(r"[a-z0-9+#\.]+", text.lower()))


def rank_opportunities(
    opportunities: List[Dict[str, Any]],
    skills: List[str],
    interests: List[str],
    preferences: str,
    selected_categories: List[str],
) -> List[Dict[str, Any]]:
    """Scores and ranks extracted opportunities by skills, interests, preferences, and urgency."""
    user_skills = {s.strip().lower() for s in skills if s.strip()}
    user_interests = {i.strip().lower() for i in interests if i.strip()}
    pref_tokens = _tokenize(preferences)
    cat_set = {c.replace("_", " ").lower() for c in selected_categories}

    ranked = []
    for opp in opportunities:
        blob = " ".join([
            opp.get("title", ""),
            opp.get("organization", ""),
            opp.get("category", ""),
            opp.get("eligibility", ""),
            opp.get("rewards", ""),
            opp.get("summary", ""),
            " ".join(opp.get("required_skills", [])),
        ]).lower()
        opp_tokens = _tokenize(blob)

        # 1. Skill Match (up to 45 pts)
        matched_skills = [s for s in user_skills if s in blob or bool(_tokenize(s) & opp_tokens)]
        missing_skills = [
            rs for rs in opp.get("required_skills", [])
            if rs.lower() not in user_skills and not (_tokenize(rs) & user_skills)
        ]
        skill_ratio = len(matched_skills) / max(len(user_skills), 1)
        skill_score = round(18 + (skill_ratio * 27))  # base 18 + up to 27

        # 2. Interest & Category Alignment (up to 30 pts)
        matched_interests = [i for i in user_interests if i in blob or bool(_tokenize(i) & opp_tokens)]
        cat_match = 10 if opp.get("category", "").lower() in cat_set else 5
        interest_score = min(30, cat_match + round((len(matched_interests) / max(len(user_interests), 1)) * 20))

        # 3. Preference Fit (up to 15 pts)
        pref_hits = len(pref_tokens & opp_tokens) if pref_tokens else 1
        pref_score = min(15, 7 + pref_hits * 3)

        # 4. Completeness & Urgency Signal (up to 10 pts)
        deadline_txt = opp.get("deadline", "").lower()
        has_real_deadline = deadline_txt not in ("", "not specified", "check link")
        urgency_score = 10 if has_real_deadline else 6

        total_score = min(99, max(45, skill_score + interest_score + pref_score + urgency_score))

        enriched = dict(opp)
        enriched["match_score"] = total_score
        enriched["score_breakdown"] = {
            "skills": skill_score,
            "interests": interest_score,
            "preferences": pref_score,
            "urgency": urgency_score,
        }
        enriched["matched_skills"] = [s.title() for s in matched_skills][:5]
        enriched["skill_gaps"] = missing_skills[:3]
        ranked.append(enriched)

    ranked.sort(key=lambda x: x["match_score"], reverse=True)
    return ranked


def _deterministic_plan(opp: Dict[str, Any], skills: List[str], interests: List[str], preferences: str) -> Dict[str, Any]:
    """Zero-failure personalized plan generator if no LLM key is provided."""
    matched = opp.get("matched_skills") or skills[:3]
    gaps = opp.get("skill_gaps", [])
    title = opp.get("title", "this opportunity")
    deadline = opp.get("deadline", "the listed deadline")
    rewards = opp.get("rewards", "high career upside")

    why_fit = (
        f"Strong {opp.get('match_score', 80)}% match for your {', '.join(matched) or 'core technical'} profile "
        f"in {opp.get('category', 'Tech')}. High upside ({rewards}) with eligibility matching '{opp.get('eligibility', 'open applicants')}'."
    )

    gap_action = (
        f"Spend 2 focused hours reviewing {', '.join(gaps)} docs/examples so you can speak confidently about them."
        if gaps
        else "You already cover the core stack—focus on showcasing 1–2 deployed projects with measurable results."
    )

    return {
        "why_it_fits": why_fit,
        "positioning_angle": f"Lead your application with a live project combining {', '.join(matched[:2] or ['your strongest skills'])} tailored directly to {opp.get('organization', 'the organizers')}.",
        "action_steps": [
            {
                "phase": "Step 1 — Verify & Lock Eligibility (Today)",
                "task": f"Open the official link, verify '{opp.get('eligibility', 'eligibility criteria')}', and calendar a hard buffer 48 hours before {deadline}.",
            },
            {
                "phase": "Step 2 — Close Gaps & Prep Proof (Days 1–2)",
                "task": gap_action,
            },
            {
                "phase": "Step 3 — Tailor Application Assets (Days 3–4)",
                "task": f"Customize your resume/pitch for {title}, highlighting metrics, live GitHub/demo URLs, and alignment with {', '.join(interests[:2] or ['the theme'])}.",
            },
            {
                "phase": "Step 4 — Submit & Follow Up (48 hrs before deadline)",
                "task": f"Submit via the official portal, save confirmation proof, and message an organizer or past winner on LinkedIn for insider tips.",
            },
        ],
        "checklist": [
            f"Verified eligibility: {opp.get('eligibility', 'Open')}",
            "Updated resume / portfolio links tested live",
            "Drafted 3-sentence personalized pitch",
            f"Submitted before {deadline}",
        ],
    }


async def generate_action_plan(
    opp: Dict[str, Any],
    skills: List[str],
    interests: List[str],
    preferences: str,
) -> Dict[str, Any]:
    """Generates a personalized recommendation + actionable plan (Gemini API with automatic fallback)."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        return _deterministic_plan(opp, skills, interests, preferences)

    prompt = f"""
You are an elite career & opportunity strategist. Generate a crisp, actionable opportunity plan in STRICT JSON.
User Skills: {', '.join(skills)}
User Interests: {', '.join(interests)}
User Preferences: {preferences}

Opportunity:
- Title: {opp.get('title')}
- Organization: {opp.get('organization')}
- Category: {opp.get('category')}
- Deadline: {opp.get('deadline')}
- Eligibility: {opp.get('eligibility')}
- Rewards: {opp.get('rewards')}
- Summary: {opp.get('summary')}

Return ONLY valid JSON with this exact schema:
{{
  "why_it_fits": "2 crisp sentences explaining personalized fit",
  "positioning_angle": "1 concrete winning angle for the user's application",
  "action_steps": [
    {{"phase": "Step 1 — ...", "task": "..."}},
    {{"phase": "Step 2 — ...", "task": "..."}},
    {{"phase": "Step 3 — ...", "task": "..."}},
    {{"phase": "Step 4 — ...", "task": "..."}}
  ],
  "checklist": ["item 1", "item 2", "item 3", "item 4"]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
            )
            if resp.status_code == 200:
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(text)
                if "action_steps" in parsed:
                    return parsed
    except Exception:
        pass

    return _deterministic_plan(opp, skills, interests, preferences)