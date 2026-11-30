"""Provision an in-app learner profile for a learner account when needed."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Department, Target, User


def ensure_learner_target(db: Session, user: User) -> Target:
    target = db.scalar(select(Target).where(
        Target.org_id == user.org_id,
        Target.user_id == user.id,
        Target.deleted_at.is_(None),
    ))
    if target:
        return target

    department = db.scalar(select(Department).where(
        Department.org_id == user.org_id,
        Department.id == user.department_id,
        Department.deleted_at.is_(None),
    )) if user.department_id else None
    if not department:
        department = db.scalar(select(Department).where(
            Department.org_id == user.org_id,
            Department.deleted_at.is_(None),
        ).order_by(Department.created_at, Department.id))
    if not department:
        department = Department(org_id=user.org_id, name="General")
        db.add(department)
        db.flush()

    target = Target(
        org_id=user.org_id,
        full_name=user.full_name,
        email=user.email,
        department_id=department.id,
        user_id=user.id,
        is_synthetic=False,
    )
    user.department_id = department.id
    db.add(target)
    db.flush()
    return target
