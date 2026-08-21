"""
Try-on feedback / reviews — submitted from the try-on flow, read from the
admin Reviews page. Field names mirror the frontend's FeedbackReview type
(src/lib/api.ts) exactly so the existing admin UI needs no changes.
"""
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from database import get_database
from routers.admin import require_staff

router = APIRouter(tags=["Feedback"])


class FeedbackSubmission(BaseModel):
    experience: Optional[int] = None
    realism: Optional[int] = None
    ease: Optional[int] = None
    hadIssues: Optional[str] = None
    issueText: Optional[str] = None
    likedMost: Optional[str] = None
    improve: Optional[str] = None
    useAgain: Optional[str] = None
    recommend: Optional[int] = None
    anythingElse: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


@router.post("/api/feedback")
async def submit_feedback(data: FeedbackSubmission, request: Request):
    db = get_database()
    now = datetime.utcnow()

    doc = data.model_dump()
    doc["created_at"] = now
    doc["metadata"] = {
        **(doc.get("metadata") or {}),
        "ip": request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else None),
        "user_agent": request.headers.get("user-agent"),
        "received_at": now.isoformat(),
    }

    result = await db.feedback_reviews.insert_one(doc)
    return {"success": True, "id": str(result.inserted_id)}


@router.get("/api/admin/feedback")
async def list_feedback(current_user: dict = Depends(require_staff)):
    db = get_database()
    cursor = db.feedback_reviews.find({}).sort("created_at", -1).limit(2000)

    reviews = []
    async for doc in cursor:
        doc["id"] = str(doc.pop("_id"))
        if isinstance(doc.get("created_at"), datetime):
            doc["created_at"] = doc["created_at"].isoformat()
        reviews.append(doc)

    return {"reviews": reviews, "total": len(reviews)}
