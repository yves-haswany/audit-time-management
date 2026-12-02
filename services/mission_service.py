"""Company-scoped mission listing, selection, timers and summaries."""

import sqlite3
from datetime import date, datetime

from fastapi import HTTPException

from core.database import connect_tenant


def _now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat()


def _status(win_start: str, win_end: str) -> str:
    today = date.today().isoformat()
    if today < win_start:
        return "not_started"
    if today > win_end:
        return "overdue"
    return "open"


def _require_company_access(c, employee_id: int, tenant_id: int, company_id: int):
    """Require direct subsidiary access or an authorized parent-holding role."""

    row = c.execute(
        """
        SELECT e.EmployeeID
        FROM Employee e
        JOIN Company co
          ON co.CompanyID = ?
         AND co.TenantID = e.TenantID
        WHERE e.EmployeeID = ?
          AND e.TenantID = ?
          AND e.IsActive = 1
          AND co.IsActive = 1
          AND (
              EXISTS (
                  SELECT 1
                  FROM EmployeeCompanyAccess a
                  WHERE a.EmployeeID = e.EmployeeID
                    AND a.CompanyID = co.CompanyID
                    AND a.IsActive = 1
              )
              OR (
                  co.CompanyType = 'subsidiary'
                  AND EXISTS (
                      SELECT 1
                      FROM Company holding
                      JOIN CompanyRoleAssignment cra
                        ON cra.CompanyID = holding.CompanyID
                      WHERE holding.CompanyID = co.ParentCompanyID
                        AND holding.TenantID = co.TenantID
                        AND holding.CompanyType = 'holding'
                        AND holding.ParentCompanyID IS NULL
                        AND holding.IsActive = 1
                        AND cra.EmployeeID = e.EmployeeID
                        AND cra.RoleCode IN (
                            'holding_administrator',
                            'holding_managing_partner'
                        )
                  )
              )
          )
        """,
        (company_id, employee_id, tenant_id),
    ).fetchone()

    if not row:
        raise HTTPException(
            403,
            "You do not have active access to this subsidiary."
        )


def summary(employee_id: int, tenant_id: int, company_id: int) -> dict:
    c = connect_tenant(tenant_id)
    try:
        _require_company_access(c, employee_id, tenant_id, company_id)
        tasks = c.execute(
            "SELECT COUNT(*) FROM MissionTask WHERE EmployeeID = ? AND CompanyID = ?",
            (employee_id, company_id),
        ).fetchone()[0]
        missions = c.execute(
            """
            SELECT COUNT(DISTINCT MissionID) FROM MissionTask
            WHERE EmployeeID = ? AND CompanyID = ?
            """,
            (employee_id, company_id),
        ).fetchone()[0]
        return {"MissionCount": missions, "TaskCount": tasks, "HasWork": tasks > 0}
    finally:
        c.close()


def list_missions(employee_id: int, tenant_id: int, company_id: int) -> list[dict]:
    c = connect_tenant(tenant_id)
    try:
        try:
            _require_company_access(c, employee_id, tenant_id, company_id)
        except HTTPException:
            return []
        rows = c.execute(
            """
            SELECT m.MissionID, m.CustomerName, m.IDHonorary, m.FiscalYear,
                   m.WindowStart, m.WindowEnd, s.ServiceName AS Service,
                   COUNT(t.TaskID) AS TasksTotal,
                   COALESCE(SUM(t.AllocatedHours), 0) AS AllocatedHours,
                   COALESCE(SUM(t.Accomplished), 0) AS TasksDone,
                   0.0 AS ConsumedHours, 0.0 AS PctConsumed
            FROM Mission m
            JOIN MissionTask t ON t.MissionID = m.MissionID
                              AND t.CompanyID = m.CompanyID
            LEFT JOIN Service s ON s.ServiceID = m.ServiceID
                               AND s.TenantID = m.TenantID
                               AND s.CompanyID = m.CompanyID
            WHERE m.TenantID = ? AND m.CompanyID = ? AND t.EmployeeID = ?
            GROUP BY m.MissionID
            ORDER BY m.WindowStart
            """,
            (tenant_id, company_id, employee_id),
        ).fetchall()
        output = []
        for row in rows:
            item = dict(row)
            item["WindowStatus"] = _status(item["WindowStart"], item["WindowEnd"])
            item["DaysRemaining"] = (date.fromisoformat(item["WindowEnd"]) - date.today()).days
            output.append(item)
        return output
    finally:
        c.close()


def start(employee_id: int, mission_id: int, tenant_id: int, company_id: int, force: bool = False) -> dict:
    c = connect_tenant(tenant_id)
    try:
        c.execute("BEGIN IMMEDIATE")
        _require_company_access(c, employee_id, tenant_id, company_id)
        mission = c.execute(
            "SELECT * FROM Mission WHERE MissionID = ? AND TenantID = ? AND CompanyID = ?",
            (mission_id, tenant_id, company_id),
        ).fetchone()
        if not mission:
            raise HTTPException(404, "Mission not found in the active subsidiary.")
        assigned = c.execute(
            """SELECT 1 FROM MissionTask WHERE MissionID=? AND CompanyID=? AND EmployeeID=?
               UNION ALL
               SELECT 1 FROM CompanyTeam ct
               JOIN CompanyTeamMember ctm ON ctm.TeamID=ct.TeamID
                    AND ctm.CompanyID=ct.CompanyID AND ctm.TenantID=ct.TenantID
               JOIN EmployeeCompanyAccess a ON a.EmployeeID=ctm.EmployeeID
                    AND a.CompanyID=ct.CompanyID AND a.IsActive=1
               JOIN Employee e ON e.EmployeeID=ctm.EmployeeID AND e.IsActive=1
               JOIN MissionTask mt ON mt.EmployeeID=ctm.EmployeeID
                    AND mt.CompanyID=ct.CompanyID
               WHERE mt.MissionID=? AND mt.CompanyID=? AND ct.TenantID=?
                 AND ct.CompanyID=? AND ct.LeaderEmployeeID=? AND ct.IsActive=1
               LIMIT 1""",
            (mission_id, company_id, employee_id, mission_id, company_id,
             tenant_id, company_id, employee_id),
        ).fetchone()
        if not assigned:
            raise HTTPException(404, "Mission is not assigned to you or your team in the active subsidiary.")
        today = date.today().isoformat()
        window_start, window_end = mission["WindowStart"], mission["WindowEnd"]
        outside = not (window_start <= today <= window_end)
        if outside and not force:
            raise HTTPException(409, f"Outside mission window ({window_start} -> {window_end}). Retry with ?force=true.")
        active = c.execute(
            "SELECT SessionID FROM WorkSession WHERE EmployeeID = ? AND LogoutTime IS NULL LIMIT 1",
            (employee_id,),
        ).fetchone()
        if active:
            raise HTTPException(409, "You already have an active work session. Stop it before starting another.")
        c.execute(
            "INSERT INTO WorkSession (EmployeeID, MissionID, LoginTime, CompanyID) VALUES (?, ?, ?, ?)",
            (employee_id, mission_id, _now_iso(), company_id),
        )
        c.commit()
        return {"ok": True, "outside_window": outside}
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


def tasks(employee_id: int, mission_id: int, tenant_id: int, company_id: int) -> list[dict]:
    c = connect_tenant(tenant_id)
    try:
        rows = c.execute(
            """
            SELECT t.*, ts.Signindate, ts.Signintime, ts.Signoutdate, ts.Signouttime
            FROM MissionTask t
            JOIN Mission m ON m.MissionID = t.MissionID
            LEFT JOIN TaskSignTimes ts ON ts.TaskID = t.TaskID
            JOIN EmployeeCompanyAccess a ON a.EmployeeID = ?
                 AND a.CompanyID = m.CompanyID AND a.IsActive = 1
            WHERE t.MissionID = ? AND t.EmployeeID = ?
              AND m.TenantID = ? AND m.CompanyID = ? AND t.CompanyID = ?
            ORDER BY t.TaskID
            """,
            (employee_id, mission_id, employee_id, tenant_id, company_id, company_id),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        c.close()
