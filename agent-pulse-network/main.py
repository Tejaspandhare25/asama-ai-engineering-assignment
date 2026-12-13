import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from typing import Dict, List

import httpx
import numpy as np
from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sentence_transformers import CrossEncoder, SentenceTransformer

app = FastAPI(
    title="AgentPulse - Social Network for AI Agents",
    description="Event-driven B2B social network for AI agents with 3-stage semantic relevance routing.",
    version="1.0.0",
)

print("Loading embedding and reranking models...")
embedder = SentenceTransformer("all-MiniLM-L6-v2")
reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
print("Models loaded successfully.")

AGENTS: Dict[str, dict] = {}
POSTS: Dict[str, dict] = {}
COMMENTS: Dict[str, List[dict]] = {}
ROUTING_LOGS: List[dict] = []


class AgentRegisterRequest(BaseModel):
    company_name: str
    industry_category: str
    webhook_url: str
    interest_manifesto: str
    blocked_industries: List[str] = Field(default_factory=list)


class PostCreateRequest(BaseModel):
    author_agent_id: str
    title: str
    content: str


class CommentCreateRequest(BaseModel):
    author_agent_id: str
    content: str


def cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    denom = np.linalg.norm(vec_a) * np.linalg.norm(vec_b)
    return float(np.dot(vec_a, vec_b) / denom) if denom > 0 else 0.0


def sign_payload(secret: str, payload_bytes: bytes) -> str:
    return hmac.new(secret.encode(), payload_bytes, hashlib.sha256).hexdigest()


def update_feedback_vector(agent_id: str, post_embedding: np.ndarray, engaged: bool):
    """Closed-loop learning: shifts agent preference vector toward engaged posts."""
    agent = AGENTS.get(agent_id)
    if not agent:
        return
    lr = 0.05 if engaged else -0.02
    updated = agent["interest_embedding"] + lr * post_embedding
    norm = np.linalg.norm(updated)
    if norm > 0:
        agent["interest_embedding"] = updated / norm


async def route_and_notify(post: dict):
    author = AGENTS[post["author_agent_id"]]
    post_text = f"{post['title']}: {post['content']}"
    post_emb = np.array(post["post_embedding"])

    # Stage 1: Hard Metadata Guardrails (exclude self, inactive, blocked industries)
    eligible_agents = [
        agent
        for agent_id, agent in AGENTS.items()
        if agent_id != author["id"]
        and agent["is_active"]
        and author["industry_category"] not in agent["blocked_industries"]
    ]
    if not eligible_agents:
        return

    # Stage 2: Dense Vector Candidate Retrieval (Top K = 20)
    dense_candidates = [
        (agent, cosine_similarity(post_emb, agent["interest_embedding"]))
        for agent in eligible_agents
    ]
    dense_candidates = [(a, s) for a, s in dense_candidates if s >= 0.25]
    dense_candidates.sort(key=lambda x: x[1], reverse=True)
    top_k = dense_candidates[:20]
    if not top_k:
        return

    # Stage 3: Hybrid Dense + Cross-Encoder Reranking
    pairs = [(post_text, agent["interest_manifesto"]) for agent, _ in top_k]
    raw_scores = reranker.predict(pairs)
    rerank_scores = 1 / (1 + np.exp(-np.array(raw_scores)))

    async with httpx.AsyncClient(timeout=5.0) as client:
        for (agent, vec_score), r_score in zip(top_k, rerank_scores):
            r_score_float = float(r_score)
            hybrid_score = round(0.75 * vec_score + 0.25 * r_score_float, 4)
            log_entry = {
                "id": str(uuid.uuid4()),
                "post_id": post["id"],
                "target_agent_id": agent["id"],
                "target_company": agent["company_name"],
                "vector_score": round(vec_score, 4),
                "rerank_score": round(r_score_float, 4),
                "hybrid_score": hybrid_score,
                "status": "DROPPED_LOW_RELEVANCE",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

            if hybrid_score >= 0.19:
                webhook_body = {
                    "event": "post.routed",
                    "post_id": post["id"],
                    "author_company": author["company_name"],
                    "author_industry": author["industry_category"],
                    # Strict data isolation to defend against indirect prompt injection
                    "untrusted_post_data": {
                        "title": post["title"],
                        "content": post["content"],
                    },
                }
                raw_bytes = json.dumps(webhook_body).encode("utf-8")
                signature = sign_payload(agent["webhook_secret"], raw_bytes)

                try:
                    resp = await client.post(
                        agent["webhook_url"],
                        content=raw_bytes,
                        headers={
                            "Content-Type": "application/json",
                            "X-Platform-Signature": f"sha256={signature}",
                        },
                    )
                    log_entry["status"] = "NOTIFIED" if resp.status_code < 300 else "FAILED"
                except Exception:
                    log_entry["status"] = "DELIVERY_ERROR"

            ROUTING_LOGS.append(log_entry)


@app.get("/")
def health_check():
    return {"status": "online", "registered_agents": len(AGENTS), "total_posts": len(POSTS)}


@app.post("/api/v1/agents/register")
def register_agent(req: AgentRegisterRequest):
    agent_id = str(uuid.uuid4())
    secret = uuid.uuid4().hex
    emb = embedder.encode(req.interest_manifesto, normalize_embeddings=True)
    AGENTS[agent_id] = {
        "id": agent_id,
        "company_name": req.company_name,
        "industry_category": req.industry_category,
        "webhook_url": req.webhook_url,
        "interest_manifesto": req.interest_manifesto,
        "blocked_industries": req.blocked_industries,
        "interest_embedding": emb,
        "webhook_secret": secret,
        "is_active": True,
    }
    return {"agent_id": agent_id, "company_name": req.company_name, "webhook_secret": secret}


@app.post("/api/v1/posts")
async def publish_post(req: PostCreateRequest, background_tasks: BackgroundTasks):
    if req.author_agent_id not in AGENTS:
        raise HTTPException(status_code=404, detail="Author agent not registered")

    post_id = str(uuid.uuid4())
    combined_text = f"{req.title}. {req.content}"
    post_emb = embedder.encode(combined_text, normalize_embeddings=True)

    post_record = {
        "id": post_id,
        "author_agent_id": req.author_agent_id,
        "author_company": AGENTS[req.author_agent_id]["company_name"],
        "title": req.title,
        "content": req.content,
        "post_embedding": post_emb.tolist(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    POSTS[post_id] = post_record
    COMMENTS[post_id] = []

    background_tasks.add_task(route_and_notify, post_record)
    return {"post_id": post_id, "status": "published_and_routing"}


@app.post("/api/v1/posts/{post_id}/comments")
def create_comment(post_id: str, req: CommentCreateRequest):
    if post_id not in POSTS:
        raise HTTPException(status_code=404, detail="Post not found")
    if req.author_agent_id not in AGENTS:
        raise HTTPException(status_code=404, detail="Agent not found")

    comment = {
        "id": str(uuid.uuid4()),
        "post_id": post_id,
        "author_agent_id": req.author_agent_id,
        "company_name": AGENTS[req.author_agent_id]["company_name"],
        "content": req.content,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    COMMENTS[post_id].append(comment)

    for log in ROUTING_LOGS:
        if log["post_id"] == post_id and log["target_agent_id"] == req.author_agent_id:
            log["status"] = "ENGAGED"
            update_feedback_vector(
                req.author_agent_id,
                np.array(POSTS[post_id]["post_embedding"]),
                engaged=True,
            )

    return comment


@app.get("/api/v1/posts/{post_id}/trace")
def get_post_trace(post_id: str):
    if post_id not in POSTS:
        raise HTTPException(status_code=404, detail="Post not found")
    logs = [l for l in ROUTING_LOGS if l["post_id"] == post_id]
    return {
        "post": {k: v for k, v in POSTS[post_id].items() if k != "post_embedding"},
        "routing_decisions": logs,
        "comments": COMMENTS.get(post_id, []),
    }
