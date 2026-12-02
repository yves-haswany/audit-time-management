"""Company-scoped task timers and status updates."""

import sqlite3
from datetime import datetime
from fastapi import HTTPException
from core.database import connect_tenant
from services.mission_service import _require_company_access


def _now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat()


def start(employee_id: int, task_id: int, tenant_id: int, company_id: int) -> dict:
    if not tenant_id or tenant_id <= 0 or not company_id or company_id <= 0:
        raise HTTPException(403, "Invalid tenant or active subsidiary.")
    c = connect_tenant(tenant_id)
    try:
        c.execute("BEGIN IMMEDIATE")
        _require_company_access(c, employee_id, tenant_id, company_id)
        task = c.execute(
            """
            SELECT t.TaskID, t.MissionID
            FROM MissionTask t JOIN Mission m ON m.MissionID = t.MissionID
            WHERE t.TaskID = ? AND t.EmployeeID = ?
              AND t.CompanyID = ? AND m.CompanyID = ? AND m.TenantID = ?
            """,
            (task_id, employee_id, company_id, company_id, tenant_id),
        ).fetchone()
        if not task:
            raise HTTPException(404, "Task not found in the active subsidiary or not assigned to you.")
        active = c.execute(
            "SELECT SessionID FROM WorkSession WHERE EmployeeID = ? AND LogoutTime IS NULL LIMIT 1",
            (employee_id,),
        ).fetchone()
        if active:
            raise HTTPException(409, "You already have an active work session. Stop it before starting another.")
        c.execute(
            "INSERT INTO WorkSession (EmployeeID, MissionID, TaskID, LoginTime, CompanyID) VALUES (?, ?, ?, ?, ?)",
            (employee_id, task["MissionID"], task_id, _now_iso(), company_id),
        )
        c.commit()
        return {"ok": True}
    except sqlite3.IntegrityError as exc:
        c.rollback()
        if "WorkSession.EmployeeID" in str(exc):
            raise HTTPException(409, "You already have an active work session. Stop it before starting another.") from exc
        raise
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def update(employee_id: int, task_id: int, tenant_id: int, company_id: int, changes: dict) -> dict:
    if not tenant_id or tenant_id <= 0 or not company_id or company_id <= 0:
        raise HTTPException(403, "Invalid tenant or active subsidiary.")
    allowed = {"Launched", "Suspended", "Accomplished", "Adopted"}
    updates = {key: int(bool(value)) for key, value in changes.items() if key in allowed}
    if not updates:
        raise HTTPException(400, "No valid fields to update.")
    c = connect_tenant(tenant_id)
    try:
        _require_company_access(c, employee_id, tenant_id, company_id)
        task = c.execute(
            """SELECT t.TaskID FROM MissionTask t JOIN Mission m ON m.MissionID=t.MissionID
               WHERE t.TaskID=? AND t.EmployeeID=? AND t.CompanyID=?
                 AND m.TenantID=? AND m.CompanyID=?""",
            (task_id, employee_id, company_id, tenant_id, company_id),
        ).fetchone()
        if not task:
            raise HTTPException(404, "Task not found in the active subsidiary or not assigned to you.")
        columns = ", ".join(f"{column} = ?" for column in updates)
        result = c.execute(
            f"UPDATE MissionTask SET {columns} WHERE TaskID = ? AND EmployeeID = ? AND CompanyID = ?",
            (*updates.values(), task_id, employee_id, company_id),
        )
        if result.rowcount != 1:
            raise HTTPException(404, "Task not found in the active subsidiary.")
        c.commit()
        return {"ok": True}
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
