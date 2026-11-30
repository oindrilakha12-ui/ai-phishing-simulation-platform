"""Departments and synthetic targets (learners)."""
from __future__ import annotations

from typing import Annotated

from faker import Faker
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app.api.deps import DB, Admin, Manager, Paging, repo_for
from app.core.errors import AppError, Conflict
from app.db.models import Department, Enrollment, SimulationEvent, Target, User
from app.schemas.common import Message, Page
from app.schemas.domain import DepartmentIn, DepartmentOut, TargetOut
from app.services.audit import audit_p
from app.services.risk import compute_target_scores

router = APIRouter(tags=["people"])


@router.get("/departments", response_model=Page[DepartmentOut])
def list_departments(principal: Manager, db: DB, p: Paging):
    repo = repo_for(principal, db)
    stmt = repo.query(Department)
    if principal.role == "manager":
        stmt = stmt.where(Department.id == principal.department_id) if principal.department_id else stmt.where(False)
    return repo.paginate(stmt, Department, page=p.page, page_size=p.page_size,
                         sort=p.sort or "name", order=p.order if p.sort else "asc", search=p.q,
                         search_fields=("name",), sortable=("name", "created_at"))


@router.post("/departments", response_model=DepartmentOut, status_code=201)
def create_department(body: DepartmentIn, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    if db.scalar(repo.query(Department).where(func.lower(Department.name) == body.name.lower())):
        raise Conflict("A department with this name already exists")
    d = repo.add(Department, name=body.name)
    audit_p(db, principal, request, "department.created", "department", d.id, name=d.name)
    db.commit()
    return d


@router.patch("/departments/{dept_id}", response_model=DepartmentOut)
def rename_department(dept_id: str, body: DepartmentIn, request: Request, principal: Admin, db: DB):
    d = repo_for(principal, db).get(Department, dept_id)
    old = d.name
    d.name = body.name
    audit_p(db, principal, request, "department.renamed", "department", d.id, old=old, new=body.name)
    db.commit()
    return d


@router.delete("/departments/{dept_id}", response_model=Message)
def delete_department(dept_id: str, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    d = repo.get(Department, dept_id)
    if db.scalar(select(func.count()).select_from(Target).where(Target.department_id == d.id,
                                                                Target.deleted_at.is_(None))):
        raise Conflict("Department still has people; move them first")
    repo.soft_delete(d)
    audit_p(db, principal, request, "department.deleted", "department", d.id)
    db.commit()
    return {"message": "Department deleted"}


def _target_out(t: Target) -> dict:
    data = TargetOut.model_validate(t).model_dump()
    data["department_name"] = t.department.name if t.department else None
    return data


@router.get("/targets", response_model=Page[TargetOut])
def list_targets(principal: Manager, db: DB, p: Paging,
                 department_id: Annotated[str | None, Query(max_length=32)] = None,
                 employee_only: bool = False):
    repo = repo_for(principal, db)
    stmt = repo.query(Target)
    if principal.role == "manager" or employee_only:
        stmt = stmt.join(User, User.id == Target.user_id).where(User.role == "learner", User.is_active.is_(True))
    if principal.role == "manager":
        stmt = stmt.where(Target.department_id == principal.department_id)
    if department_id:
        stmt = stmt.where(Target.department_id == department_id)
    page = repo.paginate(stmt, Target, page=p.page, page_size=p.page_size, sort=p.sort or "full_name",
                         order=p.order if p.sort else "asc", search=p.q, search_fields=("full_name", "email"),
                         sortable=("full_name", "email", "created_at"))
    page["items"] = [_target_out(t) for t in page["items"]]
    return page


@router.get("/targets/{target_id}")
def get_target(target_id: str, principal: Manager, db: DB):
    repo = repo_for(principal, db)
    t = repo.get(Target, target_id)
    if principal.role == "manager" and (t.department_id != principal.department_id or not t.user_id
            or not db.scalar(select(User.id).where(User.id == t.user_id, User.org_id == principal.org_id,
                                                    User.role == "learner", User.is_active.is_(True)))):
        raise NotFound("Target not found")
    counts = dict(db.execute(select(SimulationEvent.event_type, func.count()).where(
        SimulationEvent.org_id == principal.org_id, SimulationEvent.target_id == t.id)
        .group_by(SimulationEvent.event_type)).all())
    enrollments = db.scalars(repo.query(Enrollment).where(Enrollment.target_id == t.id)).all()
    risk = compute_target_scores(db, principal.org_id).get(t.id)
    return {**_target_out(t), "event_counts": counts, "risk": risk,
            "enrollments": [{"id": e.id, "module": e.module.title, "status": e.status, "source": e.source}
                            for e in enrollments]}


class TargetPatch(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    department_id: str = Field(max_length=32)


@router.patch("/targets/{target_id}", response_model=TargetOut)
def update_synthetic_target(target_id: str, body: TargetPatch, request: Request, principal: Admin, db: DB):
    repo = repo_for(principal, db)
    target = repo.get(Target, target_id)
    if target.user_id is not None or not target.is_synthetic:
        raise AppError("Only synthetic learner profiles can be edited here", code="profile_not_editable", status_code=403)
    department = repo.get(Department, body.department_id)
    email = body.email.lower()
    if db.scalar(select(User.id).where(User.org_id == principal.org_id, func.lower(User.email) == email)):
        raise Conflict("A user account with this email already exists")
    if db.scalar(repo.query(Target).where(Target.id != target.id, func.lower(Target.email) == email)):
        raise Conflict("A learner profile with this email already exists")
    target.full_name, target.email, target.department_id = body.full_name, email, department.id
    target.department = department
    audit_p(db, principal, request, "learner_profile.updated", "target", target.id,
            full_name=target.full_name, email=target.email, department_id=target.department_id)
    db.commit()
    db.refresh(target)
    return _target_out(target)


class SyntheticIn(BaseModel):
    department_id: str = Field(max_length=32)
    count: int = Field(ge=1, le=100)


@router.post("/targets/generate-synthetic", response_model=Message, status_code=201)
def generate_synthetic(body: SyntheticIn, request: Request, principal: Admin, db: DB):
    """Add SYNTHETIC people (Faker). There is deliberately no real-contact import."""
    repo = repo_for(principal, db)
    dept = repo.get(Department, body.department_id)
    fake = Faker()
    for _ in range(body.count):
        name = fake.name()
        handle = name.lower().replace(" ", ".").replace("'", "")
        repo.add(Target, full_name=name, email=f"{handle}.{fake.random_int(100, 999)}@people.example",
                 department_id=dept.id, is_synthetic=True)
    audit_p(db, principal, request, "targets.synthetic_generated", "department", dept.id, count=body.count)
    db.commit()
    return {"message": f"Created {body.count} synthetic people in {dept.name}"}
