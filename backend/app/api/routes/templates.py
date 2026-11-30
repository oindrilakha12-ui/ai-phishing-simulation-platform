"""Lure templates (fictional brands, watermarked, always with red flags) + preview sandbox."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request
import httpx
from pydantic import BaseModel, Field

from app.api.deps import DB, Learner, Manager, Paging, repo_for
from app.ai.prompts import TREND_THEMES_PROMPT
from app.ai.providers import get_provider, parse_json
from app.db.base import utcnow
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import Campaign, Department, Target, Template, TemplateVersion, User
from app.schemas.common import Message, Page
from app.schemas.domain import (
    RED_FLAG_CATEGORIES,
    PreviewOut,
    TemplateIn,
    TemplateOut,
    TemplateUpdate,
    TemplateVersionOut,
)
from app.services.audit import audit_p
from app.services.safety import (
    FICTIONAL_BRANDS,
    PREVIEW_CSP,
    WATERMARK,
    build_landing_page,
    build_preview_document,
    ensure_watermark,
    validate_lure,
)

router = APIRouter(prefix="/templates", tags=["templates"])
log = get_logger("templates")

SNAPSHOT_FIELDS = ("name", "brand", "category", "difficulty", "subject", "sender_name", "sender_email",
                   "body_html", "red_flags")


def _check_safe(data: dict) -> None:
    problems = validate_lure(data)
    if problems:
        raise AppError("Template violates the safety scope", code="unsafe_template", status_code=422,
                       details=problems)


@router.get("/meta")
def template_meta(_: Learner):
    return {"fictional_brands": sorted(FICTIONAL_BRANDS), "red_flag_categories": RED_FLAG_CATEGORIES,
            "watermark": WATERMARK, "difficulties": ["easy", "medium", "hard"]}


@router.get("/ai-themes")
def ai_template_themes(request: Request, principal: Manager, db: DB):
    """Return seven trend-inspired ideas only when a live AI provider is available."""
    provider = get_provider()
    if provider is None:
        return {"available": False, "demo_mode": True, "reason": "no_live_provider", "themes": []}
    try:
        response = provider.complete(TREND_THEMES_PROMPT, "Suggest the seven best timely themes now.", max_tokens=1400)
        themes = parse_json(response.text).get("themes", [])
        if not isinstance(themes, list) or len(themes) < 7:
            raise ValueError("AI returned fewer than seven themes")
        cleaned = []
        for theme in themes[:7]:
            if not isinstance(theme, dict):
                raise ValueError("AI returned an invalid theme")
            title, topic, reason = (str(theme.get(k, "")).strip() for k in ("title", "topic", "reason"))
            if not title or not topic or not reason:
                raise ValueError("AI returned an incomplete theme")
            cleaned.append({"title": title[:100], "topic": topic[:200], "reason": reason[:300]})
        audit_p(db, principal, request, "template.ai_themes", "template", None, count=len(cleaned))
        db.commit()
        return {"available": True, "demo_mode": False, "themes": cleaned}
    except httpx.ConnectError as exc:
        db.rollback()
        log.warning("ai_theme_provider_unreachable", extra={"error_type": type(exc).__name__})
        return {"available": False, "demo_mode": False, "reason": "network_unreachable", "themes": []}
    except httpx.TimeoutException as exc:
        db.rollback()
        log.warning("ai_theme_provider_timeout", extra={"error_type": type(exc).__name__})
        return {"available": False, "demo_mode": False, "reason": "provider_timeout", "themes": []}
    except httpx.HTTPStatusError as exc:
        db.rollback()
        status = exc.response.status_code
        log.warning("ai_theme_provider_http_error", extra={"status": status})
        reason = "provider_auth_error" if status in (401, 403) else "provider_rate_limited" if status == 429 else "provider_error"
        return {"available": False, "demo_mode": False, "reason": reason, "themes": []}
    except Exception as exc:
        db.rollback()
        log.warning("ai_theme_generation_error", extra={"error_type": type(exc).__name__})
        return {"available": False, "demo_mode": False, "reason": "invalid_provider_response", "themes": []}


@router.get("", response_model=Page[TemplateOut])
def list_templates(principal: Manager, db: DB, p: Paging,
                   difficulty: Annotated[str | None, Query(pattern="^(easy|medium|hard)$")] = None,
                   category: Annotated[str | None, Query(max_length=40)] = None):
    repo = repo_for(principal, db)
    stmt = repo.query(Template)
    if difficulty:
        stmt = stmt.where(Template.difficulty == difficulty)
    if category:
        stmt = stmt.where(Template.category == category)
    return repo.paginate(stmt, Template, page=p.page, page_size=p.page_size, sort=p.sort, order=p.order,
                         search=p.q, search_fields=("name", "subject", "brand"),
                         sortable=("created_at", "name", "difficulty", "updated_at"))


@router.post("", response_model=TemplateOut, status_code=201)
def create_template(body: TemplateIn, request: Request, principal: Manager, db: DB):
    data = body.model_dump()
    data["body_html"] = ensure_watermark(data["body_html"])
    _check_safe(data)
    repo = repo_for(principal, db)
    t = repo.add(Template, **data, version=1, source="manual",
                 approval_status="approved", approved_by=principal.id, approved_at=utcnow())
    repo.add(TemplateVersion, template_id=t.id, version=1, snapshot=data, changed_by=principal.id)
    audit_p(db, principal, request, "template.created", "template", t.id, name=t.name, source=t.source)
    db.commit()
    return t


class TemplateReviewIn(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")
    note: str | None = Field(default=None, max_length=1000)


@router.post("/{template_id}/review")
def review_template(template_id: str, body: TemplateReviewIn, request: Request,
                    principal: Manager, db: DB):
    repo = repo_for(principal, db)
    t = repo.get(Template, template_id)
    if t.source not in ("ai", "ai_demo"):
        raise AppError("Only AI generated templates need review", code="review_not_required", status_code=409)
    t.approval_status = body.status
    t.approved_by = principal.id if body.status == "approved" else None
    t.approved_at = utcnow() if body.status == "approved" else None
    t.review_note = body.note
    campaign_id = t.generated_campaign_id if body.status == "approved" else None
    if body.status == "approved" and t.generated_campaign_target_ids and not t.generated_campaign_id:
        targets = []
        for target_id in dict.fromkeys(t.generated_campaign_target_ids):
            target = repo.get(Target, target_id)
            employee = repo.get(User, target.user_id) if target.user_id else None
            if (not employee or not employee.is_active or employee.role != "learner"
                    or (principal.role == "manager" and target.department_id != principal.department_id)):
                raise AppError("A selected employee is no longer eligible for this campaign", code="invalid_campaign_targets",
                               status_code=422)
            targets.append(target)
        if not targets:
            raise AppError("Select at least one employee before approving this AI campaign", code="campaign_targets_required",
                           status_code=422)
        campaign = repo.add(
            Campaign,
            name=(t.generated_campaign_name or f"{t.name} Campaign")[:120],
            description=t.generated_campaign_description or "AI-generated awareness campaign",
            template_id=t.id,
            status="draft",
            created_by=principal.id,
            target_ids=[target.id for target in targets],
        )
        departments = {target.department_id for target in targets}
        campaign.departments = [repo.get(Department, department_id) for department_id in departments]
        t.generated_campaign_id = campaign.id
        campaign_id = campaign.id
        audit_p(db, principal, request, "campaign.created_from_ai", "campaign", campaign.id,
                template_id=t.id, target_count=len(targets))
    audit_p(db, principal, request, f"template.{body.status}", "template", t.id, note=body.note)
    db.commit()
    return {"template": TemplateOut.model_validate(t), "campaign_id": campaign_id}


@router.get("/{template_id}", response_model=TemplateOut)
def get_template(template_id: str, principal: Manager, db: DB):
    return repo_for(principal, db).get(Template, template_id)


@router.patch("/{template_id}", response_model=TemplateOut)
def update_template(template_id: str, body: TemplateUpdate, request: Request, principal: Manager, db: DB):
    repo = repo_for(principal, db)
    t = repo.get(Template, template_id)
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return t
    merged = {f: getattr(t, f) for f in SNAPSHOT_FIELDS} | changes
    merged["body_html"] = ensure_watermark(merged["body_html"])
    _check_safe(merged)
    for k, v in merged.items():
        setattr(t, k, v)
    if t.source in ("ai", "ai_demo"):
        t.approval_status = "pending"
        t.approved_by = None
        t.approved_at = None
        t.review_note = None
    t.version += 1
    repo.add(TemplateVersion, template_id=t.id, version=t.version, snapshot=merged, changed_by=principal.id)
    audit_p(db, principal, request, "template.updated", "template", t.id, fields=sorted(changes), version=t.version)
    db.commit()
    return t


@router.delete("/{template_id}", response_model=Message)
def delete_template(template_id: str, request: Request, principal: Manager, db: DB):
    repo = repo_for(principal, db)
    t = repo.get(Template, template_id)
    repo.soft_delete(t)
    audit_p(db, principal, request, "template.deleted", "template", t.id)
    db.commit()
    return {"message": "Template deleted"}


@router.get("/{template_id}/versions", response_model=list[TemplateVersionOut])
def template_versions(template_id: str, principal: Manager, db: DB):
    repo = repo_for(principal, db)
    repo.get(Template, template_id)
    return db.scalars(repo.query(TemplateVersion).where(TemplateVersion.template_id == template_id)
                      .order_by(TemplateVersion.version.desc())).all()


@router.get("/{template_id}/preview", response_model=PreviewOut)
def preview_template(template_id: str, principal: Manager, db: DB):
    t = repo_for(principal, db).get(Template, template_id)
    return render_preview(t)


def render_preview(t: Template) -> dict:
    doc, links = build_preview_document(t.subject, t.sender_name, t.sender_email, t.body_html, t.red_flags)
    return {"template_id": t.id, "document": doc, "red_flags": t.red_flags, "links": links,
            "landing_page": build_landing_page(t.name, t.red_flags), "watermark": WATERMARK, "csp": PREVIEW_CSP}
