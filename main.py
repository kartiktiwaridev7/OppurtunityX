import json
from typing import List, Optional, Dict, Any
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from tinyfish_agent import discover_urls_via_tinysearch, stream_extract_site
from planner import rank_opportunities, generate_action_plan

load_dotenv()

app = FastAPI(title="OpportunityX — Autonomous Opportunity Discovery Agent")
app.mount("/static", StaticFiles(directory="static"), name="static")


class DiscoverRequest(BaseModel):
    skills: List[str]
    interests: List[str]
    preferences: str = "Remote or India, high impact"
    categories: List[str] = ["hackathon", "internship"]
    custom_urls: Optional[List[str]] = None
    max_sites: int = 2
    stealth: bool = False


class PlanRequest(BaseModel):
    opportunity: Dict[str, Any]
    skills: List[str]
    interests: List[str]
    preferences: str = ""


def sse_format(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@app.get("/", response_class=HTMLResponse)
async def serve_home():
    with open("static/index.html", "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.post("/api/discover")
async def discover_opportunities(req: DiscoverRequest):
    async def event_generator():
        try:
            yield sse_format({
                "event": "stage",
                "stage": "DISCOVERY",
                "message": "TinyFish TinySearch is scanning the live web for target portals...",
            })

            # Step 1: Discover live URLs (or use user-supplied URLs)
            if req.custom_urls and len(req.custom_urls) > 0:
                targets = [
                    {
                        "url": u.strip(),
                        "category": req.categories[0] if req.categories else "opportunity",
                        "source_title": u.strip(),
                    }
                    for u in req.custom_urls
                    if u.strip().startswith("http")
                ][: req.max_sites]
            else:
                targets = await discover_urls_via_tinysearch(
                    categories=req.categories,
                    skills=req.skills,
                    interests=req.interests,
                    preferences=req.preferences,
                    max_sites=req.max_sites,
                )

            yield sse_format({
                "event": "targets",
                "targets": targets,
                "message": f"Discovered {len(targets)} live target site(s). Launching TinyFish Web Agent...",
            })

            all_extracted: List[Dict[str, Any]] = []

            # Step 2: Navigate each live site via TinyFish TinyAgent SSE
            for idx, target in enumerate(targets, start=1):
                url = target["url"]
                cat = target["category"]
                yield sse_format({
                    "event": "stage",
                    "stage": "NAVIGATING",
                    "message": f"[{idx}/{len(targets)}] Deploying TinyFish browser to {url}",
                })

                async for update in stream_extract_site(
                    url=url,
                    category=cat,
                    skills=req.skills,
                    interests=req.interests,
                    preferences=req.preferences,
                    stealth=req.stealth,
                ):
                    if update["event"] == "extracted":
                        items = update["opportunities"]
                        all_extracted.extend(items)
                        yield sse_format({
                            "event": "log",
                            "message": f"Extracted {len(items)} live opportunity(s) from {url}",
                        })
                        # Live-rank intermediate results so cards appear immediately
                        ranked_so_far = rank_opportunities(
                            all_extracted,
                            req.skills,
                            req.interests,
                            req.preferences,
                            req.categories,
                        )
                        yield sse_format({
                            "event": "results",
                            "opportunities": ranked_so_far,
                        })
                    else:
                        yield sse_format(update)

            # Step 3: Final Ranking + Auto-Plan for Top #1 Match
            final_ranked = rank_opportunities(
                all_extracted,
                req.skills,
                req.interests,
                req.preferences,
                req.categories,
            )

            if final_ranked:
                yield sse_format({
                    "event": "stage",
                    "stage": "PLANNING",
                    "message": f"Generating personalized action plan for #1 match: {final_ranked[0]['title']}...",
                })
                top_plan = await generate_action_plan(
                    final_ranked[0], req.skills, req.interests, req.preferences
                )
                final_ranked[0]["action_plan"] = top_plan

            yield sse_format({
                "event": "done",
                "opportunities": final_ranked,
                "message": f"Mission complete! Ranked {len(final_ranked)} live opportunities.",
            })

        except Exception as e:
            yield sse_format({
                "event": "error",
                "message": f"Agent error: {str(e)}",
            })

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/plan")
async def create_plan(req: PlanRequest):
    plan = await generate_action_plan(
        req.opportunity, req.skills, req.interests, req.preferences
    )
    return {"plan": plan}