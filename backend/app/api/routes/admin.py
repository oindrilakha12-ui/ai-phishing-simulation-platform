"""Admin: users & invites, API keys, webhooks, audit log, org settings, notifications."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, EmailStr, Field, HttpUrl
from sqlalchemy import func, or_, select, update

from app.api.deps import DB, ROLE_RANK, Admin, PlatformAdmin, Learner, Paging, UserOnly, repo_for
from app.core.errors import AppError, Conflict, Forbidden
from app.core.security import generate_api_key, sha256
from app.db.base import utcnow
from app.db.models import (
    ApiKey,
    AuditLog,
    Department,
    Invite,
    Notification,
    Organization,
    RefreshToken,
    Target,
    User,
    Webhook,
    WebhookDelivery,
    Campaign,
    TrainingModule,
)
from app.schemas.auth import UserOut
from app.schemas.common import Message
from app.services.audit import audit, audit_p
from app.services.exports import rows_to_csv
from app.workers import webhooks as wh

router = APIRouter(tags=["admin"])
API_SCOPES = ("analytics:read",)
WEBHOOK_EVENTS = ("campaign.activated", "campaign.completed", "report.submitted", "webhook.test")


def _assignable(principal, role: str) -> None:
    """Admins can't grant a role above their own (super_admin is never assignable via API)."""
    if role == "super_admin" or ROLE_RANK[role] > ROLE_RANK.get(principal.role, 0):
        raise Forbidden("You cannot assign this role")


# ---------------------------------------------------------------- users

@router.get("/admin/users")
def list_users(principal: Admin, db: DB, p: Paging,
               role: Annotated[str | None, Query(pattern="^(super_admin|org_admin|manager|learner)$")] = None):
    repo = repo_for(principal, db)
    # Platform administrators may share the seed tenant, but are not organization staff.
    user_stmt = repo.query(User).where(User.role != "super_admin")
    if role:
        user_stmt = user_stmt.where(User.role == role)
    target_stmt = repo.query(Target).where(Target.user_id.is_(None))
    if role and role != "learner":
        target_stmt = target_stmt.where(False)
    if p.q:
        like = f"%{p.q.lower()}%"
        user_stmt = user_stmt.where(or_(func.lower(User.full_name).like(like), func.lower(User.email).like(like)))
        target_stmt = target_stmt.where(or_(func.lower(Target.full_name).like(like), func.lower(Target.email).like(like)))

    rows = []
    for user in db.scalars(user_stmt).all():
        item = UserOut.model_validate(user).model_dump()
        department_id = item["department_id"]
        if not department_id and item["role"] == "learner":
            department_id = db.scalar(select(Target.department_id).where(
                Target.org_id == principal.org_id, Target.user_id == item["id"], Target.deleted_at.is_(None)))
            item["department_id"] = department_id
        item["department_name"] = db.scalar(select(Department.name).where(
            Department.org_id == principal.org_id, Department.id == department_id)) if department_id else None
        item["has_login"] = True
        item["is_synthetic_profile"] = False
        rows.append(item)

    for target in db.scalars(target_stmt).all():
        department_name = db.scalar(select(Department.name).where(
            Department.org_id == principal.org_id, Department.id == target.department_id))
        rows.append({
            "id": target.id, "email": target.email, "full_name": target.full_name, "role": "learner",
            "org_id": principal.org_id, "department_id": target.department_id, "department_name": department_name,
            "manager_id": None, "is_active": True, "totp_enabled": False, "leaderboard_opt_in": False,
            "last_login_at": None, "created_at": target.created_at, "has_login": False,
            "is_synthetic_profile": target.is_synthetic,
        })

    sort = p.sort or "full_name"
    sortable = ("full_name", "email", "role", "created_at", "last_login_at")
    if sort not in sortable:
        raise AppError(f"Cannot sort by '{sort}'. Allowed: {', '.join(sortable)}", code="invalid_sort")
    rows.sort(key=lambda item: (item.get(sort) is None, item.get(sort) or "", item["id"]),
              reverse=p.order == "desc" if p.sort else False)
    start = (p.page - 1) * p.page_size
    return {"items": rows[start:start + p.page_size], "total": len(rows), "page": p.page,
            "page_size": p.page_size}


class UserPatch(BaseModel):
    role: Literal["org_admin", "manager", "learner"] | None = None
    is_active: bool | None = None
    unlock: bool | None = None
    department_id: str | None = Field(default=None, max_length=32)
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    email: EmailStr | None = None


def _manager_department_taken(db: DB, org_id: str, department_id: str, *, except_user_id: str | None = None,
                              except_invite_id: str | None = None) -> bool:
    users = select(User.id).where(User.org_id == org_id, User.role == "manager",
                                  User.department_id == department_id, User.deleted_at.is_(None))
    if except_user_id:
        users = users.where(User.id != except_user_id)
    invites = select(Invite.id).where(Invite.org_id == org_id, Invite.role == "manager",
                                      Invite.department_id == department_id, Invite.used_at.is_(None),
                                      Invite.deleted_at.is_(None), Invite.expires_at > utcnow())
    if except_invite_id:
        invites = invites.where(Invite.id != except_invite_id)
    return db.scalar(users.limit(1)) is not None or db.scalar(invites.limit(1)) is not None


@router.patch("/admin/users/{user_id}", response_model=UserOut)
def patch_user(user_id: str, body: UserPatch, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    u = repo.get(User, user_id)
    if u.id == principal.id and (body.role or body.is_active is False):
        raise AppError("You cannot change your own role or deactivate yourself", code="self_change")
    if ROLE_RANK[u.role] > ROLE_RANK[principal.role]:
        raise Forbidden("Cannot modify a user with a higher role")
    if body.role:
        _assignable(principal, body.role)
        if body.role in ("manager", "learner"):
            target_department_id = body.department_id if "department_id" in body.model_fields_set else u.department_id
            if not target_department_id:
                raise AppError("Choose a department before assigning this role", code="department_required")
            repo.get(Department, target_department_id)
        if body.role == "manager":
            target_department_id = body.department_id if "department_id" in body.model_fields_set else u.department_id
            if _manager_department_taken(db, principal.org_id, target_department_id, except_user_id=u.id):
                raise Conflict("This department already has a manager")
        u.role = body.role
        if body.role == "org_admin":
            u.department_id = None
    if "department_id" in body.model_fields_set:
        if u.role in ("manager", "learner") and body.department_id is None:
            raise AppError("Employees and managers must belong to one department", code="department_required")
        if body.department_id is not None:
            repo.get(Department, body.department_id)
        if u.role == "manager":
            if body.department_id and _manager_department_taken(db, principal.org_id, body.department_id,
                                                                except_user_id=u.id):
                raise Conflict("This department already has a manager")
        u.department_id = body.department_id
        if u.role == "learner":
            target = db.scalar(select(Target).where(Target.org_id == principal.org_id,
                Target.user_id == u.id, Target.deleted_at.is_(None)))
            if target:
                target.department_id = body.department_id
    if body.full_name is not None:
        u.full_name = body.full_name
    if body.email is not None:
        email = body.email.lower()
        if db.scalar(select(User.id).where(User.email == email, User.id != u.id)):
            raise Conflict("A user with this email already exists")
        if db.scalar(select(Target.id).where(Target.org_id == principal.org_id, Target.user_id.is_(None),
                                             func.lower(Target.email) == email)):
            raise Conflict("A learner profile with this email already exists")
        u.email = email
    if body.full_name is not None or body.email is not None:
        target = db.scalar(select(Target).where(Target.org_id == principal.org_id,
            Target.user_id == u.id, Target.deleted_at.is_(None)))
        if target:
            if body.full_name is not None:
                target.full_name = body.full_name
            if body.email is not None:
                target.email = u.email
    if body.is_active is not None:
        u.is_active = body.is_active
        if not body.is_active:  # kill their sessions
            db.execute(update(RefreshToken).where(RefreshToken.user_id == u.id).values(revoked_at=utcnow()))
    if body.unlock:
        u.locked_until, u.failed_logins = None, 0
    audit_p(db, principal, request, "user.updated", "user", u.id, **body.model_dump(exclude_unset=True))
    db.commit()
    return u


@router.delete("/admin/users/{user_id}", response_model=Message)
def delete_user(user_id: str, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    u = repo.get(User, user_id)
    if u.id == principal.id:
        raise AppError("You cannot delete yourself", code="self_change")
    if ROLE_RANK[u.role] > ROLE_RANK[principal.role]:
        raise Forbidden("Cannot delete a user with a higher role")
    repo.soft_delete(u)
    u.is_active = False
    db.execute(update(RefreshToken).where(RefreshToken.user_id == u.id).values(revoked_at=utcnow()))
    audit_p(db, principal, request, "user.deleted", "user", u.id)
    db.commit()
    return {"message": "User deleted"}


class InviteIn(BaseModel):
    email: EmailStr
    role: Literal["manager", "learner"] = "learner"
    department_id: str | None = Field(default=None, max_length=32)


@router.post("/admin/invites", status_code=201)
def create_invite(body: InviteIn, request: Request, principal: Admin, db: DB):
    """Creates an in-app invite CODE shown once to the admin. No email is sent."""
    _assignable(principal, body.role)
    if not body.department_id:
        raise AppError("Choose a department for this invite", code="department_required")
    repo = repo_for(principal, db)
    repo.get(Department, body.department_id)
    if body.role == "manager" and _manager_department_taken(db, principal.org_id, body.department_id):
        raise Conflict("This department already has a manager or a pending manager invite")
    if db.scalar(select(User.id).where(User.email == body.email.lower())):
        raise Conflict("A user with this email already exists")
    code = secrets.token_urlsafe(18)
    inv = repo.add(Invite, code_hash=sha256(code), email=body.email.lower(), role=body.role,
                   department_id=body.department_id, expires_at=utcnow() + timedelta(days=7))
    audit_p(db, principal, request, "invite.created", "invite", inv.id, email=inv.email, role=inv.role,
            department_id=inv.department_id)
    db.commit()
    return {"id": inv.id, "code": code, "email": inv.email, "role": inv.role,
            "department_id": inv.department_id, "expires_at": inv.expires_at,
            "note": "Share this code in person or via your own channel. It is shown only once."}


@router.get("/admin/invites")
def list_invites(principal: Admin, db: DB, p: Paging):
    repo = repo_for(principal, db)
    page = repo.paginate(repo.query(Invite), Invite, page=p.page, page_size=p.page_size, sort=p.sort,
                         order=p.order, search=p.q, search_fields=("email",), sortable=("created_at", "email"))
    page["items"] = [{"id": i.id, "email": i.email, "role": i.role, "department_id": i.department_id,
                      "expires_at": i.expires_at,
                      "used_at": i.used_at, "created_at": i.created_at} for i in page["items"]]
    return page


@router.delete("/admin/invites/{invite_id}", response_model=Message)
def revoke_invite(invite_id: str, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    inv = repo.get(Invite, invite_id)
    repo.soft_delete(inv)
    audit_p(db, principal, request, "invite.revoked", "invite", inv.id)
    db.commit()
    return {"message": "Invite revoked"}


# ---------------------------------------------------------------- API keys

class ApiKeyIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    scopes: list[Literal["analytics:read"]] = Field(min_length=1)


def key_out(k: ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "scopes": k.scopes, "created_at": k.created_at,
            "last_used_at": k.last_used_at, "revoked_at": k.revoked_at}


@router.get("/admin/api-keys")
def list_keys(principal: Admin, db: DB, p: Paging):
    repo = repo_for(principal, db)
    page = repo.paginate(repo.query(ApiKey), ApiKey, page=p.page, page_size=p.page_size, sort=p.sort,
                         order=p.order, search=p.q, search_fields=("name",), sortable=("created_at", "name"))
    page["items"] = [key_out(k) for k in page["items"]]
    return page


@router.post("/admin/api-keys", status_code=201)
def create_key(body: ApiKeyIn, request: Request, principal: Admin, db: DB, _u: UserOnly):
    raw, prefix, digest = generate_api_key()
    k = repo_for(principal, db).add(ApiKey, name=body.name, prefix=prefix, key_hash=digest,
                                    scopes=list(dict.fromkeys(body.scopes)), created_by=principal.id)
    audit_p(db, principal, request, "api_key.created", "api_key", k.id, scopes=k.scopes)
    db.commit()
    return {**key_out(k), "key": raw, "note": "Copy this key now. Only its SHA-256 hash is stored."}


@router.delete("/admin/api-keys/{key_id}", response_model=Message)
def revoke_key(key_id: str, request: Request, principal: Admin, db: DB):
    k = repo_for(principal, db).get(ApiKey, key_id)
    k.revoked_at = utcnow()
    audit_p(db, principal, request, "api_key.revoked", "api_key", k.id)
    db.commit()
    return {"message": "API key revoked"}


# ---------------------------------------------------------------- webhooks

class WebhookIn(BaseModel):
    url: HttpUrl
    events: list[Literal["campaign.activated", "campaign.completed", "report.submitted", "webhook.test", "*"]] = \
        Field(default_factory=lambda: ["*"], min_length=1)


def hook_out(h: Webhook) -> dict:
    return {"id": h.id, "url": h.url, "events": h.events, "is_active": h.is_active, "created_at": h.created_at,
            "secret_preview": h.secret[:6] + "…"}


@router.get("/admin/webhooks")
def list_webhooks(principal: Admin, db: DB, p: Paging):
    repo = repo_for(principal, db)
    page = repo.paginate(repo.query(Webhook), Webhook, page=p.page, page_size=p.page_size, sort=p.sort,
                         order=p.order, search=p.q, search_fields=("url",), sortable=("created_at", "url"))
    page["items"] = [hook_out(h) for h in page["items"]]
    return page


@router.post("/admin/webhooks", status_code=201)
def create_webhook(body: WebhookIn, request: Request, principal: Admin, db: DB):
    err = wh.validate_webhook_url(str(body.url))
    if err:
        raise AppError(err, code="invalid_webhook_url", status_code=422)
    secret = "whsec_" + secrets.token_urlsafe(24)
    h = repo_for(principal, db).add(Webhook, url=str(body.url), secret=secret, events=body.events)
    audit_p(db, principal, request, "webhook.created", "webhook", h.id, url=h.url)
    db.commit()
    return {**hook_out(h), "secret": secret, "note": "Store this signing secret now; it is shown once."}


@router.patch("/admin/webhooks/{hook_id}")
def toggle_webhook(hook_id: str, request: Request, principal: Admin, db: DB,
                   is_active: Annotated[bool, Query()]):
    h = repo_for(principal, db).get(Webhook, hook_id)
    h.is_active = is_active
    audit_p(db, principal, request, "webhook.updated", "webhook", h.id, is_active=is_active)
    db.commit()
    return hook_out(h)


@router.delete("/admin/webhooks/{hook_id}", response_model=Message)
def delete_webhook(hook_id: str, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    h = repo.get(Webhook, hook_id)
    repo.soft_delete(h)
    audit_p(db, principal, request, "webhook.deleted", "webhook", h.id)
    db.commit()
    return {"message": "Webhook deleted"}


@router.post("/admin/webhooks/{hook_id}/test")
def test_webhook(hook_id: str, request: Request, principal: Admin, db: DB, background: BackgroundTasks):
    h = repo_for(principal, db).get(Webhook, hook_id)
    d = WebhookDelivery(org_id=principal.org_id, webhook_id=h.id, event="webhook.test",
                        payload={"message": "Test delivery from PhishGuard"})
    db.add(d)
    audit_p(db, principal, request, "webhook.test", "webhook", h.id)
    db.commit()
    background.add_task(wh.deliver, [d.id])
    return {"delivery_id": d.id, "message": "Test delivery queued"}


@router.get("/admin/webhooks/{hook_id}/deliveries")
def webhook_deliveries(hook_id: str, principal: Admin, db: DB, p: Paging):
    repo = repo_for(principal, db)
    repo.get(Webhook, hook_id)
    page = repo.paginate(repo.query(WebhookDelivery).where(WebhookDelivery.webhook_id == hook_id),
                         WebhookDelivery, page=p.page, page_size=p.page_size, sort=p.sort, order=p.order,
                         sortable=("created_at", "status"))
    page["items"] = [{"id": d.id, "event": d.event, "status": d.status, "attempts": d.attempts,
                      "response_code": d.response_code, "last_error": d.last_error, "created_at": d.created_at}
                     for d in page["items"]]
    return page


# ---------------------------------------------------------------- audit log

def _audit_stmt(repo, action, actor, date_from, date_to):
    stmt = repo.query(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action.like(f"{action}%"))
    if actor:
        stmt = stmt.where(func.lower(AuditLog.actor_email).like(f"%{actor.lower()}%"))
    if date_from:
        stmt = stmt.where(AuditLog.created_at >= date_from)
    if date_to:
        stmt = stmt.where(AuditLog.created_at <= date_to)
    return stmt


def audit_row(a: AuditLog) -> dict:
    return {"id": a.id, "created_at": a.created_at, "actor_email": a.actor_email, "action": a.action,
            "entity_type": a.entity_type, "entity_id": a.entity_id, "ip": a.ip, "request_id": a.request_id,
            "details": a.details}


@router.get("/admin/audit")
def audit_log(principal: Admin, db: DB, p: Paging, action: Annotated[str | None, Query(max_length=60)] = None,
              actor: Annotated[str | None, Query(max_length=120)] = None, date_from: datetime | None = None,
              date_to: datetime | None = None):
    repo = repo_for(principal, db)
    page = repo.paginate(_audit_stmt(repo, action, actor, date_from, date_to), AuditLog, page=p.page,
                         page_size=p.page_size, sort=p.sort, order=p.order, sortable=("created_at", "action"))
    page["items"] = [audit_row(a) for a in page["items"]]
    return page


@router.get("/admin/audit/export.csv")
def audit_export(request: Request, principal: Admin, db: DB,
                 action: Annotated[str | None, Query(max_length=60)] = None,
                 actor: Annotated[str | None, Query(max_length=120)] = None,
                 date_from: datetime | None = None, date_to: datetime | None = None):
    repo = repo_for(principal, db)
    rows = db.scalars(_audit_stmt(repo, action, actor, date_from, date_to)
                      .order_by(AuditLog.created_at.desc()).limit(10_000)).all()
    audit_p(db, principal, request, "audit.exported", "audit_log", None, rows=len(rows))
    db.commit()
    csv_rows = [{**audit_row(a), "details": str(a.details)} for a in rows]
    return Response(rows_to_csv(csv_rows, ["created_at", "actor_email", "action", "entity_type", "entity_id",
                                           "ip", "request_id", "details"]), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="phishguard-audit.csv"'})


# ---------------------------------------------------------------- org settings

class OrgSettingsIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    leaderboard_individuals_enabled: bool | None = None
    risk_high_threshold: int | None = Field(default=None, ge=30, le=95)
    training_pass_mark_default: int | None = Field(default=None, ge=1, le=100)


@router.get("/admin/settings")
def get_settings_ep(principal: Admin, db: DB):
    org = db.get(Organization, principal.org_id)
    return {"id": org.id, "name": org.name, "slug": org.slug, "settings": org.settings or {}}


@router.patch("/admin/settings")
def patch_settings(body: OrgSettingsIn, request: Request, principal: Admin, db: DB):
    org = db.get(Organization, principal.org_id)
    changes = body.model_dump(exclude_none=True)
    if "name" in changes:
        org.name = changes.pop("name")
    org.settings = {**(org.settings or {}), **changes}
    audit_p(db, principal, request, "org.settings_updated", "organization", org.id, **body.model_dump(exclude_none=True))
    db.commit()
    return {"id": org.id, "name": org.name, "slug": org.slug, "settings": org.settings}


@router.get("/admin/organizations")
def list_orgs(principal: PlatformAdmin, db: DB):
    """Super admins get platform totals and organization activity metadata."""
    if principal.role != "super_admin":
        raise Forbidden("Requires role super_admin")
    orgs = db.scalars(select(Organization).order_by(Organization.created_at.desc())).all()
    return [
        {"id": o.id, "name": o.name, "slug": o.slug, "is_active": o.is_active, "created_at": o.created_at,
         "users": db.scalar(select(func.count()).select_from(User).where(User.org_id == o.id, User.deleted_at.is_(None))) or 0,
         "campaigns": db.scalar(select(func.count()).select_from(Campaign).where(Campaign.org_id == o.id, Campaign.deleted_at.is_(None))) or 0,
         "training_modules": db.scalar(select(func.count()).select_from(TrainingModule).where(TrainingModule.org_id == o.id, TrainingModule.deleted_at.is_(None))) or 0}
        for o in orgs]


class OrganizationIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str = Field(min_length=2, max_length=60, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
    admin_email: EmailStr | None = None


def _super_admin(principal):
    if principal.role != "super_admin":
        raise Forbidden("Requires role super_admin")


@router.post("/admin/organizations", status_code=201)
def create_org(body: OrganizationIn, request: Request, principal: PlatformAdmin, db: DB):
    _super_admin(principal)
    if db.scalar(select(Organization.id).where((Organization.name == body.name) | (Organization.slug == body.slug))):
        raise Conflict("An organization with this name or slug already exists")
    org = Organization(name=body.name, slug=body.slug, settings={}, is_active=True)
    db.add(org)
    db.flush()
    code = None
    if body.admin_email:
        email = body.admin_email.lower()
        if db.scalar(select(User.id).where(User.email == email)):
            raise Conflict("A user with this email already exists")
        code = secrets.token_urlsafe(18)
        inv = Invite(org_id=org.id, code_hash=sha256(code), email=email, role="org_admin",
                     expires_at=utcnow() + timedelta(days=7))
        db.add(inv)
        db.flush()
        audit(db, org_id=org.id, actor_id=principal.id, actor_email=principal.email, request=request,
              action="organization.invited", entity_type="invite", entity_id=inv.id, details={"email": email})
    audit(db, org_id=org.id, actor_id=principal.id, actor_email=principal.email, request=request,
          action="organization.created", entity_type="organization", entity_id=org.id,
          details={"name": org.name, "slug": org.slug})
    db.commit()
    return {"id": org.id, "name": org.name, "slug": org.slug, "is_active": org.is_active,
            "created_at": org.created_at, "invite_code": code}


class OrganizationAccessIn(BaseModel):
    is_active: bool


@router.patch("/admin/organizations/{org_id}/access")
def set_org_access(org_id: str, body: OrganizationAccessIn, request: Request, principal: PlatformAdmin, db: DB):
    _super_admin(principal)
    org = db.get(Organization, org_id)
    if not org:
        raise AppError("Organization not found", code="not_found", status_code=404)
    if org.id == principal.org_id and not body.is_active:
        raise AppError("You cannot disable your own organization", code="self_change")
    org.is_active = body.is_active
    if not body.is_active:
        db.execute(update(RefreshToken).where(RefreshToken.user_id.in_(select(User.id).where(User.org_id == org.id)))
                   .values(revoked_at=utcnow()))
    audit(db, org_id=org.id, actor_id=principal.id, actor_email=principal.email, request=request,
          action="organization.access_updated", entity_type="organization", entity_id=org.id,
          details={"is_active": body.is_active})
    db.commit()
    return {"id": org.id, "is_active": org.is_active}


@router.get("/admin/organizations/{org_id}/audit")
def organization_audit(org_id: str, principal: PlatformAdmin, db: DB, p: Paging):
    _super_admin(principal)
    if not db.get(Organization, org_id):
        raise AppError("Organization not found", code="not_found", status_code=404)
    stmt = select(AuditLog).where(AuditLog.org_id == org_id)
    page = repo_for(principal, db).paginate(stmt, AuditLog, page=p.page, page_size=p.page_size,
        sort=p.sort, order=p.order, sortable=("created_at", "action"))
    page["items"] = [audit_row(a) for a in page["items"]]
    return page


# ---------------------------------------------------------------- notifications (every user)

@router.get("/notifications")
def notifications(principal: Learner, db: DB, _u: UserOnly, p: Paging,
                  unread: Annotated[bool, Query()] = False):
    repo = repo_for(principal, db)
    stmt = repo.query(Notification).where(Notification.user_id == principal.id)
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    page = repo.paginate(stmt, Notification, page=p.page, page_size=p.page_size, sort=p.sort, order=p.order,
                         sortable=("created_at",))
    page["items"] = [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
                      "read_at": n.read_at, "created_at": n.created_at} for n in page["items"]]
    page["unread"] = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == principal.id, Notification.read_at.is_(None))) or 0
    return page


@router.post("/notifications/read-all", response_model=Message)
def read_all(principal: Learner, db: DB, _u: UserOnly):
    db.execute(update(Notification).where(Notification.user_id == principal.id, Notification.read_at.is_(None))
               .values(read_at=utcnow()))
    db.commit()
    return {"message": "All notifications marked read"}


@router.post("/notifications/{notification_id}/read", response_model=Message)
def read_one(notification_id: str, principal: Learner, db: DB, _u: UserOnly):
    n = repo_for(principal, db).get(Notification, notification_id)
    if n.user_id != principal.id:
        raise AppError("Notification not found", code="not_found", status_code=404)
    n.read_at = utcnow()
    db.commit()
    return {"message": "Marked read"}


_ = (API_SCOPES, WEBHOOK_EVENTS)
