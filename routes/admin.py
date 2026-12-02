
"""Admin endpoints — tenant-isolated missions, time logs, and admin CRUD."""
from __future__ import annotations

from datetime import date
import sqlite3
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from core.dependencies import current_user
from core.database import connect_master, connect_tenant
from core.security import hash_password

from scripts.export_mission import export_mission_to_bytes
from scripts.export_timelog import (
    get_filtered_logs_as_list,
    export_user_logs_to_bytes,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

# ============================================================
# HELPERS
# ============================================================

def _require_admin(user=Depends(current_user)):
    """Allow legacy administration routes only for standalone company admins."""

    company_type = str(user.get("ActiveCompanyType") or "").strip().lower()
    company_role = str(user.get("CompanyRole") or "").strip().lower()
    tenant_id = user.get("TenantID")

    if company_type != "standalone":
        raise HTTPException(
            status_code=403,
            detail="These administration features are available only in standalone companies."
        )

    if company_role not in (
        "standalone_company_admin",
        "standalone_company_managing_partner",
    ):
        raise HTTPException(
            status_code=403,
            detail="Standalone company administrator privileges are required."
        )

    if tenant_id is None or int(tenant_id) <= 0:
        raise HTTPException(
            status_code=403,
            detail="A valid company account is required."
        )

    return user


def _validate_company_admin(user):
    """Authorize admin actions only inside the active standalone/subsidiary."""
    company_type = str(user.get("ActiveCompanyType") or "").strip().lower()
    role = str(user.get("CompanyRole") or "").strip().lower()
    tenant_id = user.get("TenantID")
    company_id = user.get("CompanyID")
    employee_id = user.get("EmployeeID")
    if not tenant_id or int(tenant_id) <= 0 or not company_id or int(company_id) <= 0:
        raise HTTPException(403, "An active company context is required.")

    allowed = (
        company_type == "standalone" and role in (
            "standalone_company_admin", "standalone_company_managing_partner"
        )
    ) or (
        company_type == "subsidiary" and role in (
            "subsidiary_administrator", "holding_administrator",
            "holding_managing_partner"
        )
    )
    if not allowed:
        raise HTTPException(403, "Company administrator privileges are required.")

    c = connect_tenant(int(tenant_id))
    try:
        company = c.execute(
            "SELECT CompanyID, CompanyType, ParentCompanyID, IsActive FROM Company WHERE CompanyID=? AND TenantID=?",
            (int(company_id), int(tenant_id)),
        ).fetchone()
        if not company or not company["IsActive"]:
            raise HTTPException(403, "The active company is unavailable.")
        if company_type == "standalone":
            access = c.execute(
                "SELECT IsActive FROM EmployeeCompanyAccess WHERE EmployeeID=? AND CompanyID=?",
                (int(employee_id), int(company_id)),
            ).fetchone()
            if not access or not access["IsActive"]:
                raise HTTPException(403, "Active access to this company is required.")
            assignment = c.execute(
                "SELECT 1 FROM CompanyRoleAssignment WHERE EmployeeID=? AND CompanyID=? AND RoleCode IN ('standalone_company_admin','standalone_company_managing_partner')",
                (int(employee_id), int(company_id)),
            ).fetchone()
            if company["CompanyType"] != "standalone" or not assignment:
                raise HTTPException(403, "Standalone administrator privileges are required.")
        else:
            if company["CompanyType"] != "subsidiary" or not company["ParentCompanyID"]:
                raise HTTPException(403, "An active subsidiary context is required.")
            if role == "subsidiary_administrator":
                access = c.execute(
                    "SELECT IsActive FROM EmployeeCompanyAccess WHERE EmployeeID=? AND CompanyID=?",
                    (int(employee_id), int(company_id)),
                ).fetchone()
                if not access or not access["IsActive"]:
                    raise HTTPException(403, "Active subsidiary access is required.")
                assignment = c.execute(
                    "SELECT 1 FROM CompanyRoleAssignment WHERE EmployeeID=? AND CompanyID=? AND RoleCode='subsidiary_administrator'",
                    (int(employee_id), int(company_id)),
                ).fetchone()
            else:
                holding_id = int(company["ParentCompanyID"])
                if user.get("HoldingCompanyID") is None or int(user["HoldingCompanyID"]) != holding_id:
                    raise HTTPException(403, "A matching originating holding-company context is required.")
                assignment = c.execute(
                    "SELECT 1 FROM CompanyRoleAssignment WHERE EmployeeID=? AND CompanyID=? AND RoleCode IN ('holding_administrator','holding_managing_partner')",
                    (int(employee_id), holding_id),
                ).fetchone()
            if not assignment:
                raise HTTPException(403, "Subsidiary administrator privileges are required.")
    finally:
        c.close()
    return user


def _require_company_admin(user=Depends(current_user)):
    return _validate_company_admin(user)

def _tenant_id(user) -> int:
    tenant_id = user.get("TenantID")

    if tenant_id is None or int(tenant_id) <= 0:
        raise HTTPException(403, "Invalid company account.")

    return int(tenant_id)


def _company_id(user) -> int:
    company_id = user.get("CompanyID")
    if company_id is None or int(company_id) <= 0:
        raise HTTPException(403, "An active company context is required.")
    return int(company_id)

def _clean(value):
    if value is None:
        return None
    value = str(value).strip()
    return value or None

def _get_employee(c, employee_id: int, tenant_id: int):
    return c.execute(
        """
        SELECT EmployeeID, EmployeeName, Username, LoginCode,
               Classification, TeamLeader, IsActive
        FROM Employee
        WHERE EmployeeID = ?
          AND TenantID = ?
        """,
        (employee_id, tenant_id)
    ).fetchone()

def _validate_team_leader(c, leader_name, tenant_id, company_id=None):
    if not leader_name:
        return
    if company_id is None:
        raise HTTPException(400, "An active company is required to validate the Team Leader.")
    leader = c.execute(
        """SELECT e.EmployeeID FROM Employee e
           JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
           JOIN CompanyTeam ct ON ct.LeaderEmployeeID=e.EmployeeID
           WHERE e.EmployeeName=? AND e.TenantID=? AND e.IsActive=1
             AND a.CompanyID=? AND a.IsActive=1
             AND ct.CompanyID=? AND ct.TenantID=? AND ct.IsActive=1""",
        (leader_name, tenant_id, company_id, company_id, tenant_id),
    ).fetchone()
    if not leader:
        raise HTTPException(400, "The selected Team Leader does not lead a team in the active company.")

def _directory_insert(master, values):
    info = master.execute("PRAGMA table_info(EmployeeDirectory)").fetchall()
    if not info:
        raise HTTPException(500, "EmployeeDirectory table was not found.")
    available = {row["name"] for row in info}
    payload = {
        "TenantID": int(values["TenantID"]),
        "EmployeeID": int(values["EmployeeID"]),
        "NormalizedUsername": str(values["NormalizedUsername"]).strip().lower(),
        "Username": str(values["NormalizedUsername"]).strip().lower(),
    }
    columns = [name for name in payload if name in available]
    if not {"TenantID", "EmployeeID", "NormalizedUsername"}.issubset(columns):
        raise HTTPException(500, "EmployeeDirectory is missing required identity columns.")
    for row in info:
        if row["notnull"] and not row["pk"] and row["dflt_value"] is None and row["name"] not in columns:
            raise HTTPException(500, f"EmployeeDirectory has an unsupported required column: {row['name']}")
    sql_columns = ", ".join(f'"{name}"' for name in columns)
    placeholders = ", ".join("?" for _ in columns)
    master.execute(
        f"INSERT INTO EmployeeDirectory ({sql_columns}) VALUES ({placeholders})",
        [payload[name] for name in columns],
    )


def _validate_industry(c, industry_id, tenant_id):
    if industry_id is None:
        return

    industry = c.execute(
        """
        SELECT IndustryID
        FROM Industry
        WHERE IndustryID = ?
          AND TenantID = ?
        """,
        (industry_id, tenant_id)
    ).fetchone()

    if not industry:
        raise HTTPException(
            400,
            "The selected industry does not belong to your company."
        )

# ============================================================
# MISSIONS
# ============================================================

@router.get("/missions")
def all_missions(user=Depends(_require_company_admin)):
    """Return missions belonging only to the current tenant."""

    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        rows = c.execute(
            """
            SELECT
                m.MissionID,
                m.IDHonorary,
                m.CustomerName,
                s.ServiceName AS Service,
                m.FiscalYear,
                m.WindowStart,
                m.WindowEnd,
                COUNT(t.TaskID) AS TasksTotal,
                ROUND(COALESCE(SUM(t.AllocatedHours), 0), 1)
                    AS AllocatedHours
            FROM Mission m
            LEFT JOIN MissionTask t
                ON t.MissionID = m.MissionID
            LEFT JOIN Service s
                ON s.ServiceID = m.ServiceID
               AND s.TenantID = m.TenantID
               AND s.CompanyID = m.CompanyID
            WHERE m.TenantID = ?
              AND m.CompanyID = ?
              AND (t.CompanyID = m.CompanyID OR t.TaskID IS NULL)
            GROUP BY
                m.MissionID,
                m.IDHonorary,
                m.CustomerName,
                s.ServiceName,
                m.FiscalYear,
                m.WindowStart,
                m.WindowEnd
            ORDER BY m.WindowStart
            """,
            (tenant_id, _company_id(user))
        ).fetchall()

        today = date.today().isoformat()
        output = []

        for row in rows:
            item = dict(row)
            start = item.get("WindowStart")
            end = item.get("WindowEnd")

            if start and today < start:
                item["WindowStatus"] = "not_started"
            elif end and today > end:
                item["WindowStatus"] = "overdue"
            else:
                item["WindowStatus"] = "open"

            output.append(item)

        return output

    finally:
        c.close()

@router.get("/export/{mission_id}")
def export_mission(mission_id: int, user=Depends(_require_company_admin)):
    """Export a mission only if it belongs to the current tenant."""

    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        mission = c.execute(
            """
            SELECT MissionID, CustomerName, IDHonorary
            FROM Mission
            WHERE MissionID = ?
              AND TenantID = ?
              AND CompanyID = ?
            """,
            (mission_id, tenant_id, _company_id(user))
        ).fetchone()

    finally:
        c.close()

    if not mission:
        raise HTTPException(404, "Mission not found.")

    try:
        # export_mission_to_bytes must also enforce TenantID internally.
        data = export_mission_to_bytes(
            mission_id,
            tenant_id=tenant_id,
            company_id=_company_id(user),
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except TypeError:
        # Do not silently fall back to an unscoped export.
        raise HTTPException(
            500,
            "The mission export script must be updated to accept tenant_id."
        )

    safe_customer = "".join(
        ch if ch.isalnum() else "_"
        for ch in (mission["CustomerName"] or "Customer")
    ).strip("_")

    filename = (
        f"{safe_customer}_{mission['IDHonorary'] or mission_id}_mission.xlsx"
    )

    return Response(
        content=data,
        media_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )

# ============================================================
# TIME LOGS
# ============================================================

def _get_team_employee_names(c, user, tenant_id):
    """Return only active members of this leader's team in this company."""
    rows = c.execute(
        """SELECT e.EmployeeName
           FROM CompanyTeam ct
           JOIN CompanyTeamMember ctm ON ctm.TeamID = ct.TeamID
           JOIN Employee e ON e.EmployeeID = ctm.EmployeeID
           JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                AND a.CompanyID=ct.CompanyID AND a.IsActive=1
           WHERE ct.TenantID = ? AND ct.CompanyID = ?
             AND ct.LeaderEmployeeID = ? AND ct.IsActive = 1
             AND ctm.CompanyID = ? AND ctm.TenantID = ?
             AND e.IsActive = 1
           ORDER BY e.EmployeeName""",
        (tenant_id, _company_id(user), user["EmployeeID"], _company_id(user), tenant_id),
    ).fetchall()
    names = [row["EmployeeName"] for row in rows]
    names.append(user["EmployeeName"])
    return list(dict.fromkeys(names))


def _get_logs_for_user(user, tenant_id):
    company_id = _company_id(user)
    company_role = str(user.get("CompanyRole") or "").strip().lower()
    admin_roles = {
        "standalone_company_admin", "standalone_company_managing_partner",
        "subsidiary_administrator", "holding_administrator", "holding_managing_partner",
    }
    if company_role in admin_roles:
        return get_filtered_logs_as_list(all_logs=True, tenant_id=tenant_id, company_id=company_id)

    c = connect_tenant(tenant_id)
    try:
        is_team_leader = c.execute(
            "SELECT 1 FROM CompanyTeam WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=? AND IsActive=1",
            (tenant_id, company_id, user["EmployeeID"]),
        ).fetchone() is not None
        if is_team_leader:
            employees = _get_team_employee_names(c, user, tenant_id)
        else:
            employees = [user["EmployeeName"]]
    finally:
        c.close()
    return get_filtered_logs_as_list(employees=employees, tenant_id=tenant_id, company_id=company_id)

@router.get("/time-logs")
def view_time_logs(user=Depends(current_user)):
    """Return time logs restricted by tenant and user role."""

    tenant_id = _tenant_id(user)

    try:
        logs = _get_logs_for_user(user, tenant_id)
    except TypeError:
        raise HTTPException(
            500,
            "The time-log script must be updated to accept tenant_id."
        )

    formatted_logs = []

    for log in logs:
        section = log.get("SectionName") or ""
        subsection = log.get("SubSectionName") or ""
        taskname = log.get("SubSubSectionName") or ""

        if section or subsection:
            display_task = f"{section} / {subsection} - {taskname}"
        else:
            display_task = taskname or "-"

        signout = log.get("Sign Out Time")

        formatted_logs.append({
            "Date": log.get("Date"),
            "Employee": log.get("Employee"),
            "TaskName": display_task,
            "SignIn": log.get("Sign In Time") or "-",
            "SignOut": signout or "-",
            "Hours": (
                str(log.get("Hours Logged"))
                if log.get("Hours Logged") is not None
                else "-"
            ),
            "Description": log.get("Job Description") or "-",
            "Status": "Signed Out" if signout else "Signed In",
        })

    return formatted_logs

@router.get("/download-timelogs")
def download_timelogs(user=Depends(current_user)):
    """Download only the current tenant's time logs."""

    tenant_id = _tenant_id(user)
    company_role = str(user.get("CompanyRole") or "").strip().lower()
    admin_roles = {
        "standalone_company_admin", "standalone_company_managing_partner",
        "subsidiary_administrator", "holding_administrator", "holding_managing_partner",
    }

    c = connect_tenant(tenant_id)

    try:
        is_team_leader = c.execute(
            "SELECT 1 FROM CompanyTeam WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=? AND IsActive=1",
            (tenant_id, _company_id(user), user["EmployeeID"]),
        ).fetchone() is not None
        if company_role not in admin_roles and not is_team_leader:
            raise HTTPException(
                403,
                "Only company administrators and active Team Leaders can download time logs."
            )

        if company_role in admin_roles:
            employees = [
                row["EmployeeName"]
                for row in c.execute(
                    """
                    SELECT e.EmployeeName
                    FROM Employee e
                    JOIN EmployeeCompanyAccess a ON a.EmployeeID = e.EmployeeID
                    WHERE e.TenantID = ? AND a.CompanyID = ? AND a.IsActive = 1
                    ORDER BY e.EmployeeName
                    """,
                    (tenant_id, _company_id(user))
                ).fetchall()
            ]
            filename = "Company_TimeLogs.xlsx"

        else:
            employees = _get_team_employee_names(
                c, user, tenant_id
            )
            filename = "My_Team_TimeLogs.xlsx"

    finally:
        c.close()

    try:
        data = export_user_logs_to_bytes(
            employees,
            tenant_id=tenant_id,
            company_id=_company_id(user),
        )
    except TypeError:
        raise HTTPException(
            500,
            "The time-log export script must be updated to accept tenant_id."
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc))

    return Response(
        content=data,
        media_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )

# ============================================================
# TEAMS
# ============================================================

class TeamIn(BaseModel):
    TeamName: Optional[str] = None
    LeaderEmployeeID: Optional[int] = None
    MemberIDs: List[int] = Field(default_factory=list)

def _save_team(payload: TeamIn, user):
    tenant_id = _tenant_id(user)
    company_id = _company_id(user)
    if not payload.LeaderEmployeeID:
        raise HTTPException(400, "LeaderEmployeeID is required.")
    member_ids = list(dict.fromkeys(payload.MemberIDs))
    if payload.LeaderEmployeeID in member_ids:
        raise HTTPException(400, "The team leader cannot also be a team member.")
    c = connect_tenant(tenant_id)
    try:
        def accessible(employee_id):
            return c.execute(
                """SELECT e.EmployeeID FROM Employee e
                   JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                   WHERE e.EmployeeID=? AND e.TenantID=? AND e.IsActive=1
                     AND a.CompanyID=? AND a.IsActive=1""",
                (employee_id, tenant_id, company_id),
            ).fetchone()
        if not accessible(payload.LeaderEmployeeID):
            raise HTTPException(404, "Team leader does not have active access to this company.")
        for employee_id in member_ids:
            if not accessible(employee_id):
                raise HTTPException(400, f"Employee {employee_id} does not have active access to this company.")
        c.execute("BEGIN IMMEDIATE")
        # One employee may belong to only one team in this subsidiary,
        # including the team-leader position.
        c.execute(
            "DELETE FROM CompanyTeamMember WHERE TenantID=? AND CompanyID=? AND EmployeeID=?",
            (tenant_id, company_id, payload.LeaderEmployeeID),
        )
        team = c.execute(
            "SELECT TeamID FROM CompanyTeam WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=?",
            (tenant_id, company_id, payload.LeaderEmployeeID),
        ).fetchone()
        team_name = _clean(payload.TeamName) or f"Team {payload.LeaderEmployeeID}"
        if team:
            team_id = team["TeamID"]
            c.execute("UPDATE CompanyTeam SET TeamName=?, IsActive=1 WHERE TeamID=? AND TenantID=? AND CompanyID=?",
                      (team_name, team_id, tenant_id, company_id))
            c.execute("DELETE FROM CompanyTeamMember WHERE TeamID=? AND TenantID=? AND CompanyID=?",
                      (team_id, tenant_id, company_id))
        else:
            cur = c.execute(
                "INSERT INTO CompanyTeam (TenantID, CompanyID, TeamName, LeaderEmployeeID) VALUES (?, ?, ?, ?)",
                (tenant_id, company_id, team_name, payload.LeaderEmployeeID),
            )
            team_id = cur.lastrowid
        for employee_id in member_ids:
            c.execute(
                "DELETE FROM CompanyTeamMember WHERE TenantID=? AND CompanyID=? AND EmployeeID=?",
                (tenant_id, company_id, employee_id),
            )
            c.execute(
                "INSERT INTO CompanyTeamMember (TeamID, TenantID, CompanyID, EmployeeID) VALUES (?, ?, ?, ?)",
                (team_id, tenant_id, company_id, employee_id),
            )
        c.commit()
        return {"ok": True, "TeamID": team_id, "TeamName": team_name}
    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.get("/teams")
def list_teams(user=Depends(_require_company_admin)):
    tenant_id = _tenant_id(user)
    company_id = _company_id(user)
    c = connect_tenant(tenant_id)
    try:
        teams = c.execute(
            """SELECT ct.TeamID, ct.TeamName, ct.LeaderEmployeeID AS LeaderID,
                      e.EmployeeName AS LeaderName
               FROM CompanyTeam ct JOIN Employee e ON e.EmployeeID=ct.LeaderEmployeeID
               WHERE ct.TenantID=? AND ct.CompanyID=? AND ct.IsActive=1
               ORDER BY ct.TeamName""",
            (tenant_id, company_id),
        ).fetchall()
        output = []
        for team in teams:
            members = c.execute(
                """SELECT e.EmployeeID, e.EmployeeName FROM CompanyTeamMember ctm
                   JOIN Employee e ON e.EmployeeID=ctm.EmployeeID
                   JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                        AND a.CompanyID=ctm.CompanyID AND a.IsActive=1
                   WHERE ctm.TeamID=? AND ctm.TenantID=? AND ctm.CompanyID=?
                   ORDER BY e.EmployeeName""",
                (team["TeamID"], tenant_id, company_id),
            ).fetchall()
            output.append({**dict(team), "MemberCount": len(members),
                           "member_ids": [m["EmployeeID"] for m in members],
                           "members": [dict(m) for m in members]})
        return output
    finally:
        c.close()

@router.post("/teams")
def create_team(payload: TeamIn, user=Depends(_require_company_admin)):
    return _save_team(payload, user)

@router.patch("/teams/{leader_employee_id}")
def update_team(
    leader_employee_id: int,
    payload: TeamIn,
    user=Depends(_require_company_admin)
):
    if payload.LeaderEmployeeID != leader_employee_id:
        raise HTTPException(
            400,
            "The URL leader ID and payload LeaderEmployeeID must match."
        )

    return _save_team(payload, user)

@router.delete("/teams/{leader_employee_id}")
def delete_team(leader_employee_id: int, user=Depends(_require_company_admin)):
    tenant_id = _tenant_id(user)
    company_id = _company_id(user)
    c = connect_tenant(tenant_id)
    try:
        result = c.execute(
            "UPDATE CompanyTeam SET IsActive=0 WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=? AND IsActive=1",
            (tenant_id, company_id, leader_employee_id),
        )
        if result.rowcount != 1:
            raise HTTPException(404, "Team not found in the active company.")
        c.execute("DELETE FROM CompanyTeamMember WHERE TenantID=? AND CompanyID=? AND TeamID IN (SELECT TeamID FROM CompanyTeam WHERE LeaderEmployeeID=? AND CompanyID=?)",
                  (tenant_id, company_id, leader_employee_id, company_id))
        c.commit()
        return {"ok": True}
    except HTTPException:
        c.rollback(); raise
    except Exception as exc:
        c.rollback(); raise HTTPException(400, str(exc))
    finally:
        c.close()

# ============================================================
# EMPLOYEES
# ============================================================

class EmployeeIn(BaseModel):
    EmployeeName: str
    Username: str
    Password: Optional[str] = None
    Classification: str = "Member"
    TeamID: Optional[int] = None
    Role: str = "member"
    TeamLeader: Optional[str] = None

@router.get("/employees")
def list_employees(user=Depends(_require_company_admin)):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        rows = c.execute(
            """
            SELECT
                e.EmployeeID,
                e.EmployeeName,
                e.LoginCode,
                e.Username,
                CASE WHEN EXISTS (
                    SELECT 1 FROM CompanyTeam ct
                    WHERE ct.TenantID=e.TenantID AND ct.CompanyID=a.CompanyID
                      AND ct.LeaderEmployeeID=e.EmployeeID AND ct.IsActive=1
                ) THEN 'Team Leader' ELSE e.Classification END AS Classification,
                COALESCE((
                    SELECT leader.EmployeeName
                    FROM CompanyTeamMember ctm
                    JOIN CompanyTeam ct ON ct.TeamID=ctm.TeamID
                    JOIN Employee leader ON leader.EmployeeID=ct.LeaderEmployeeID
                    WHERE ctm.TenantID=e.TenantID AND ctm.CompanyID=a.CompanyID
                      AND ctm.EmployeeID=e.EmployeeID AND ct.IsActive=1
                ), '') AS TeamLeader,
                e.IsActive,
                CASE WHEN EXISTS (
                    SELECT 1 FROM CompanyTeam ct
                    WHERE ct.TenantID=e.TenantID AND ct.CompanyID=a.CompanyID
                      AND ct.LeaderEmployeeID=e.EmployeeID AND ct.IsActive=1
                ) THEN 1 ELSE 0 END AS IsTeamLead
            FROM Employee e
            JOIN EmployeeCompanyAccess a ON a.EmployeeID = e.EmployeeID
            WHERE e.TenantID = ?
              AND a.CompanyID = ? AND a.IsActive = 1
            ORDER BY e.EmployeeName
            """,
            (tenant_id, _company_id(user))
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        c.close()

@router.post("/employees")
def create_employee(
    payload: EmployeeIn,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)

    employee_name = _clean(payload.EmployeeName)
    username = (_clean(payload.Username) or "").lower()
    team_leader = _clean(payload.TeamLeader)

    if not employee_name or not username:
        raise HTTPException(
            400,
            "EmployeeName and Username are required."
        )

    if not payload.Password:
        raise HTTPException(
            400,
            "Password is required for a new employee."
        )

    c = connect_tenant(tenant_id)
    master = None

    try:
        master = connect_master()
        _validate_team_leader(c, team_leader, tenant_id, _company_id(user))
        if c.execute("SELECT 1 FROM Employee WHERE LOWER(Username)=?", (username,)).fetchone():
            raise HTTPException(409, "That username is already in use in this tenant.")
        if master.execute("SELECT 1 FROM EmployeeDirectory WHERE NormalizedUsername=?", (username,)).fetchone():
            raise HTTPException(409, "That username is already registered.")

        password_hash = hash_password(payload.Password)

        cur = c.execute(
            """
            INSERT INTO Employee (
                TenantID,
                EmployeeName,
                LoginCode,
                Username,
                PasswordHash,
                Classification,
                TeamLeader,
                IsActive,
                CompanyID
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                tenant_id,
                employee_name,
                username,
                username,
                password_hash,
                payload.Classification.strip() or "Member",
                team_leader,
                _company_id(user),
            )
        )

        employee_id = cur.lastrowid
        c.execute(
            "INSERT INTO EmployeeCompanyAccess (EmployeeID, CompanyID, IsActive) VALUES (?, ?, 1)",
            (employee_id, _company_id(user)),
        )
        c.execute(
            "INSERT INTO CompanyRoleAssignment (EmployeeID, CompanyID, RoleCode) VALUES (?, ?, 'employee')",
            (employee_id, _company_id(user)),
        )
        _directory_insert(master, {
            "TenantID": tenant_id,
            "EmployeeID": employee_id,
            "NormalizedUsername": username,
        })
        c.commit()
        try:
            master.commit()
        except Exception:
            c.execute("DELETE FROM CompanyRoleAssignment WHERE EmployeeID=?", (employee_id,))
            c.execute("DELETE FROM EmployeeCompanyAccess WHERE EmployeeID=?", (employee_id,))
            c.execute("DELETE FROM Employee WHERE EmployeeID=?", (employee_id,))
            c.commit()
            raise

        return {"EmployeeID": employee_id}

    except HTTPException:
        c.rollback()
        if master is not None:
            master.rollback()
        raise
    except sqlite3.IntegrityError:
        c.rollback()
        if master is not None:
            master.rollback()
        raise HTTPException(409, "The employee, username, or company assignment conflicts with an existing record.")
    except Exception as exc:
        c.rollback()
        if master is not None:
            master.rollback()
        raise HTTPException(400, str(exc))
    finally:
        if master is not None:
            master.close()
        c.close()

@router.patch("/employees/{emp_id}")
def update_employee(
    emp_id: int,
    payload: EmployeeIn,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)

    employee_name = _clean(payload.EmployeeName)
    username = (_clean(payload.Username) or "").lower()
    team_leader = _clean(payload.TeamLeader)

    if not employee_name or not username:
        raise HTTPException(
            400,
            "EmployeeName and Username are required."
        )

    c = connect_tenant(tenant_id)

    try:
        existing = c.execute(
            """SELECT e.EmployeeID, e.EmployeeName, e.Username, e.LoginCode,
                      e.Classification, e.TeamLeader, e.IsActive, e.CompanyID
               FROM Employee e JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
               WHERE e.EmployeeID=? AND e.TenantID=?
                 AND a.CompanyID=? AND a.IsActive=1""",
            (emp_id, tenant_id, _company_id(user)),
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Employee not found.")
        other_access = c.execute(
            "SELECT COUNT(*) FROM EmployeeCompanyAccess WHERE EmployeeID=? AND IsActive=1 AND CompanyID!=?",
            (emp_id, _company_id(user)),
        ).fetchone()[0]
        if int(existing["CompanyID"] or 0) != _company_id(user) or other_access:
            raise HTTPException(
                409,
                "This employee's account is managed at holding level because their employer or access spans companies."
            )

        _validate_team_leader(c, team_leader, tenant_id, _company_id(user))

        if team_leader == employee_name:
            raise HTTPException(
                400,
                "An employee cannot be their own Team Leader."
            )

        classification = payload.Classification.strip() or "Member"

        if payload.Password:
            c.execute(
                """
                UPDATE Employee
                SET EmployeeName = ?,
                    LoginCode = ?,
                    Username = ?,
                    PasswordHash = ?,
                    Classification = ?,
                    TeamLeader = ?
                WHERE EmployeeID = ?
                  AND TenantID = ?
                  AND EXISTS (SELECT 1 FROM EmployeeCompanyAccess a
                              WHERE a.EmployeeID = Employee.EmployeeID
                                AND a.CompanyID = ? AND a.IsActive = 1)
                """,
                (
                    employee_name,
                    username,
                    username,
                    hash_password(payload.Password),
                    classification,
                    team_leader,
                    emp_id,
                    tenant_id,
                    _company_id(user),
                )
            )
        else:
            c.execute(
                """
                UPDATE Employee
                SET EmployeeName = ?,
                    LoginCode = ?,
                    Username = ?,
                    Classification = ?,
                    TeamLeader = ?
                WHERE EmployeeID = ?
                  AND TenantID = ?
                  AND EXISTS (SELECT 1 FROM EmployeeCompanyAccess a
                              WHERE a.EmployeeID = Employee.EmployeeID
                                AND a.CompanyID = ? AND a.IsActive = 1)
                """,
                (
                    employee_name,
                    username,
                    username,
                    classification,
                    team_leader,
                    emp_id,
                    tenant_id,
                    _company_id(user),
                )
            )

        # If the employee is no longer a Team Leader, detach their members.
        if classification.lower() != "team leader":
            c.execute(
                """
                UPDATE Employee
                SET TeamLeader = NULL
                WHERE TenantID = ?
                  AND TeamLeader = ?
                  AND EXISTS (SELECT 1 FROM EmployeeCompanyAccess a
                              WHERE a.EmployeeID = Employee.EmployeeID
                                AND a.CompanyID = ? AND a.IsActive = 1)
                """,
                (tenant_id, existing["EmployeeName"], _company_id(user))
            )

        c.commit()
        old_username = str(existing["Username"] or "").strip().lower()
        if username != old_username:
            master = None
            try:
                master = connect_master()
                collision = master.execute(
                    "SELECT TenantID, EmployeeID FROM EmployeeDirectory WHERE NormalizedUsername=?",
                    (username,),
                ).fetchone()
                if collision and (int(collision["TenantID"]), int(collision["EmployeeID"])) != (tenant_id, emp_id):
                    raise HTTPException(409, "That username is already registered.")
                updated = master.execute(
                    "UPDATE EmployeeDirectory SET NormalizedUsername=? WHERE TenantID=? AND EmployeeID=?",
                    (username, tenant_id, emp_id),
                )
                if updated.rowcount != 1:
                    raise HTTPException(500, "The central employee directory entry could not be updated.")
                master.commit()
            except Exception:
                if master is not None:
                    master.rollback()
                c.execute(
                    "UPDATE Employee SET Username=?, LoginCode=? WHERE EmployeeID=? AND TenantID=?",
                    (old_username, old_username, emp_id, tenant_id),
                )
                c.commit()
                raise
            finally:
                if master is not None:
                    master.close()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.delete("/employees/{emp_id}")
def delete_employee(emp_id: int, user=Depends(_require_company_admin)):
    tenant_id = _tenant_id(user)
    company_id = _company_id(user)
    c = connect_tenant(tenant_id)
    try:
        employee = c.execute(
            """SELECT e.EmployeeID, e.EmployeeName, e.CompanyID FROM Employee e
               JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
               WHERE e.EmployeeID=? AND e.TenantID=?
                 AND a.CompanyID=? AND a.IsActive=1""",
            (emp_id, tenant_id, company_id),
        ).fetchone()
        if not employee:
            raise HTTPException(404, "Employee not found in the active company.")
        if employee["EmployeeID"] == user["EmployeeID"]:
            raise HTTPException(400, "You cannot remove your own company access.")
        active_session = c.execute(
            "SELECT 1 FROM WorkSession WHERE EmployeeID=? AND CompanyID=? AND LogoutTime IS NULL LIMIT 1",
            (emp_id, company_id),
        ).fetchone()
        if active_session:
            raise HTTPException(409, "Stop this employee's active work session before removing company access.")
        c.execute(
            "UPDATE CompanyTeam SET IsActive=0 WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=?",
            (tenant_id, company_id, emp_id),
        )
        c.execute(
            "DELETE FROM CompanyTeamMember WHERE TenantID=? AND CompanyID=? AND TeamID IN (SELECT TeamID FROM CompanyTeam WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=?)",
            (tenant_id, company_id, tenant_id, company_id, emp_id),
        )
        c.execute("DELETE FROM CompanyTeamMember WHERE TenantID=? AND CompanyID=? AND EmployeeID=?",
                  (tenant_id, company_id, emp_id))
        c.execute("UPDATE EmployeeCompanyAccess SET IsActive=0 WHERE EmployeeID=? AND CompanyID=?",
                  (emp_id, company_id))
        c.execute("DELETE FROM CompanyRoleAssignment WHERE EmployeeID=? AND CompanyID=?",
                  (emp_id, company_id))
        remaining = c.execute(
            "SELECT COUNT(*) FROM EmployeeCompanyAccess WHERE EmployeeID=? AND IsActive=1",
            (emp_id,),
        ).fetchone()[0]
        if not remaining and int(employee["CompanyID"] or 0) == company_id:
            c.execute("UPDATE Employee SET IsActive=0 WHERE EmployeeID=? AND TenantID=?", (emp_id, tenant_id))
        c.commit()
        return {"ok": True}
    except HTTPException:
        c.rollback(); raise
    except Exception as exc:
        c.rollback(); raise HTTPException(400, str(exc))
    finally:
        c.close()

# ============================================================
# CLIENTS
# ============================================================

def _require_client_admin(user=Depends(current_user)):
    """Client CRUD uses the same active-company authorization as other CRUD."""
    return _validate_company_admin(user)

def _client_scope(user):
    """Return SQL predicate and params: standalone all tenant clients; subsidiary shared+own."""
    company_type = str(user.get("ActiveCompanyType") or "").strip().lower()
    if company_type == "standalone":
        return "cl.TenantID = ? AND cl.CompanyID = ?", [_tenant_id(user), int(user["CompanyID"])]
    return "cl.TenantID = ? AND (cl.CompanyID IS NULL OR cl.CompanyID = ?)", [
        _tenant_id(user), int(user["CompanyID"])
    ]

def _require_owned_client(c, client_id, user):
    tenant_id = _tenant_id(user)
    row = c.execute(
        "SELECT ClientID, CompanyID FROM Client WHERE ClientID=? AND TenantID=? AND CompanyID=?",
        (client_id, tenant_id, _company_id(user)),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Client not found or not owned by the active company.")
    return row


class ClientIn(BaseModel):
    CustomerName: str
    IDHonorary: Optional[str] = None
    Contact: Optional[str] = None
    Email: Optional[str] = None
    Phone: Optional[str] = None
    Phone2: Optional[str] = None
    Address: Optional[str] = None
    Building: Optional[str] = None
    Street: Optional[str] = None
    City: Optional[str] = None
    Region: Optional[str] = None
    Country: Optional[str] = None
    Nationality: Optional[str] = None
    ClientType: Optional[str] = None
    TeamLeader: Optional[str] = None
    IndustryID: Optional[int] = None

@router.get("/clients")
def list_clients(user=Depends(_require_client_admin)):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        rows = c.execute(
            """
            SELECT
                cl.ClientID,
                cl.CustomerName,
                cl.IDHonorary,
                cl.Contact,
                cl.Email,
                cl.Phone,
                cl.Phone2,
                cl.Address,
                cl.Building,
                cl.Street,
                cl.City,
                cl.Region,
                cl.Country,
                cl.Nationality,
                cl.ClientType,
                cl.TeamLeader,
                cl.IndustryID,
                i.Industry AS IndustryName,
                i.ClientType AS IndustryGroup
            FROM Client cl
            LEFT JOIN Industry i
                ON i.IndustryID = cl.IndustryID
               AND i.TenantID = cl.TenantID
            WHERE {scope_sql}
            ORDER BY cl.CustomerName
            """.format(scope_sql=_client_scope(user)[0]),
            _client_scope(user)[1]
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        c.close()

@router.post("/clients")
def create_client(
    payload: ClientIn,
    user=Depends(_require_client_admin)
):
    tenant_id = _tenant_id(user)
    customer_name = _clean(payload.CustomerName)

    if not customer_name:
        raise HTTPException(400, "CustomerName is required.")

    c = connect_tenant(tenant_id)

    try:
        _validate_industry(c, payload.IndustryID, tenant_id)
        _validate_team_leader(c, _clean(payload.TeamLeader), tenant_id, _company_id(user))

        cur = c.execute(
            """
            INSERT INTO Client (
                TenantID,
                CustomerName,
                IDHonorary,
                Contact,
                Email,
                Phone,
                Phone2,
                Address,
                Building,
                Street,
                City,
                Region,
                Country,
                Nationality,
                ClientType,
                TeamLeader,
                IndustryID,
                CompanyID
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tenant_id,
                customer_name,
                payload.IDHonorary,
                payload.Contact,
                payload.Email,
                payload.Phone,
                payload.Phone2,
                payload.Address,
                payload.Building,
                payload.Street,
                payload.City,
                payload.Region,
                payload.Country,
                payload.Nationality,
                payload.ClientType,
                _clean(payload.TeamLeader),
                payload.IndustryID,
                _company_id(user)
            )
        )

        client_id = cur.lastrowid
        c.commit()

        return {"ClientID": client_id}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.patch("/clients/{client_id}")
def update_client(
    client_id: int,
    payload: ClientIn,
    user=Depends(_require_client_admin)
):
    tenant_id = _tenant_id(user)
    customer_name = _clean(payload.CustomerName)

    if not customer_name:
        raise HTTPException(400, "CustomerName is required.")

    c = connect_tenant(tenant_id)

    try:
        existing = _require_owned_client(c, client_id, user)

        _validate_industry(c, payload.IndustryID, tenant_id)
        _validate_team_leader(c, _clean(payload.TeamLeader), tenant_id, _company_id(user))

        company_scope_sql = "AND CompanyID = ?"
        company_scope_params = [_company_id(user)]

        cursor = c.execute(
            f"""
            UPDATE Client
            SET CustomerName = ?,
                IDHonorary = ?,
                Contact = ?,
                Email = ?,
                Phone = ?,
                Phone2 = ?,
                Address = ?,
                Building = ?,
                Street = ?,
                City = ?,
                Region = ?,
                Country = ?,
                Nationality = ?,
                ClientType = ?,
                TeamLeader = ?,
                IndustryID = ?
            WHERE ClientID = ?
              AND TenantID = ?
              {company_scope_sql}
            """,
            (
                customer_name,
                payload.IDHonorary,
                payload.Contact,
                payload.Email,
                payload.Phone,
                payload.Phone2,
                payload.Address,
                payload.Building,
                payload.Street,
                payload.City,
                payload.Region,
                payload.Country,
                payload.Nationality,
                payload.ClientType,
                _clean(payload.TeamLeader),
                payload.IndustryID,
                client_id,
                tenant_id,
                *company_scope_params
            )
        )

        if cursor.rowcount == 0:
            raise HTTPException(404, "Client not found or not owned by the active company.")

        c.commit()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.delete("/clients/{client_id}")
def delete_client(
    client_id: int,
    user=Depends(_require_client_admin)
):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        _require_owned_client(c, client_id, user)
        cursor = c.execute(
            "DELETE FROM Client WHERE ClientID=? AND TenantID=? AND CompanyID=?",
            (client_id, tenant_id, _company_id(user)),
        )

        if cursor.rowcount == 0:
            raise HTTPException(404, "Client not found.")

        c.commit()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

# ============================================================
# SERVICES
# ============================================================

class ServiceIn(BaseModel):
    ServiceName: str
    Letter: Optional[str] = ""

@router.get("/services")
def list_services(user=Depends(_require_company_admin)):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        rows = c.execute(
            """
            SELECT ServiceID, ServiceName, COALESCE(Letter, '') AS Letter
            FROM Service
            WHERE TenantID = ? AND CompanyID = ?
            ORDER BY ServiceName
            """,
            (tenant_id, _company_id(user))
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        c.close()

@router.post("/services")
def create_service(
    payload: ServiceIn,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    service_name = _clean(payload.ServiceName)

    if not service_name:
        raise HTTPException(400, "ServiceName is required.")

    c = connect_tenant(tenant_id)

    try:
        cur = c.execute(
            """
            INSERT INTO Service (TenantID, ServiceName, Letter, CompanyID)
            VALUES (?, ?, ?, ?)
            """,
            (tenant_id, service_name, payload.Letter or "", _company_id(user))
        )

        service_id = cur.lastrowid
        c.commit()

        return {"ServiceID": service_id}

    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.patch("/services/{service_id}")
def update_service(
    service_id: int,
    payload: ServiceIn,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    service_name = _clean(payload.ServiceName)

    if not service_name:
        raise HTTPException(400, "ServiceName is required.")

    c = connect_tenant(tenant_id)

    try:
        cursor = c.execute(
            """
            UPDATE Service
            SET ServiceName = ?,
                Letter = ?
            WHERE ServiceID = ?
              AND TenantID = ?
              AND CompanyID = ?
            """,
            (
                service_name,
                payload.Letter or "",
                service_id,
                tenant_id,
                _company_id(user)
            )
        )

        if cursor.rowcount == 0:
            raise HTTPException(404, "Service not found.")

        c.commit()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.delete("/services/{service_id}")
def delete_service(
    service_id: int,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        service = c.execute(
            """
            SELECT ServiceID
            FROM Service
            WHERE ServiceID = ?
              AND TenantID = ?
              AND CompanyID = ?
            """,
            (service_id, tenant_id, _company_id(user))
        ).fetchone()

        if not service:
            raise HTTPException(404, "Service not found.")

        used = c.execute(
            """
            SELECT COUNT(*) AS n
            FROM Mission
            WHERE ServiceID = ?
              AND TenantID = ?
              AND CompanyID = ?
            """,
            (service_id, tenant_id, _company_id(user))
        ).fetchone()

        if used and used["n"] > 0:
            raise HTTPException(
                400,
                "Cannot delete: this service is used by existing missions."
            )

        c.execute(
            """
            DELETE FROM Service
            WHERE ServiceID = ?
              AND TenantID = ?
              AND CompanyID = ?
            """,
            (service_id, tenant_id, _company_id(user))
        )

        c.commit()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

# ============================================================
# INDUSTRIES — TENANT-SPECIFIC
# ============================================================

class IndustryIn(BaseModel):
    ClientType: str
    Industry: str

@router.get("/industries")
def list_industries(user=Depends(current_user)):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        rows = c.execute(
            """
            SELECT IndustryID, ClientType, Industry
            FROM Industry
            WHERE TenantID = ?
            ORDER BY ClientType, Industry
            """,
            (tenant_id,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        c.close()

@router.post("/industries")
def create_industry(
    payload: IndustryIn,
    user=Depends(_require_admin)
):
    tenant_id = _tenant_id(user)
    client_type = _clean(payload.ClientType)
    industry = _clean(payload.Industry)

    if not client_type or not industry:
        raise HTTPException(
            400,
            "ClientType and Industry are required."
        )

    c = connect_tenant(tenant_id)

    try:
        existing = c.execute(
            """
            SELECT IndustryID
            FROM Industry
            WHERE TenantID = ?
              AND ClientType = ?
              AND Industry = ?
            """,
            (tenant_id, client_type, industry)
        ).fetchone()

        if existing:
            raise HTTPException(
                409,
                "This industry already exists in your company."
            )

        cur = c.execute(
            """
            INSERT INTO Industry (TenantID, ClientType, Industry)
            VALUES (?, ?, ?)
            """,
            (tenant_id, client_type, industry)
        )

        industry_id = cur.lastrowid
        c.commit()

        return {"IndustryID": industry_id}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.patch("/industries/{industry_id}")
def update_industry(
    industry_id: int,
    payload: IndustryIn,
    user=Depends(_require_admin)
):
    tenant_id = _tenant_id(user)
    client_type = _clean(payload.ClientType)
    industry = _clean(payload.Industry)

    if not client_type or not industry:
        raise HTTPException(
            400,
            "ClientType and Industry are required."
        )

    c = connect_tenant(tenant_id)

    try:
        existing = c.execute(
            """
            SELECT IndustryID
            FROM Industry
            WHERE IndustryID = ?
              AND TenantID = ?
            """,
            (industry_id, tenant_id)
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Industry not found.")

        duplicate = c.execute(
            """
            SELECT IndustryID
            FROM Industry
            WHERE TenantID = ?
              AND ClientType = ?
              AND Industry = ?
              AND IndustryID != ?
            """,
            (tenant_id, client_type, industry, industry_id)
        ).fetchone()

        if duplicate:
            raise HTTPException(
                409,
                "Another industry with these values already exists."
            )

        c.execute(
            """
            UPDATE Industry
            SET ClientType = ?,
                Industry = ?
            WHERE IndustryID = ?
              AND TenantID = ?
            """,
            (client_type, industry, industry_id, tenant_id)
        )

        c.commit()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.delete("/industries/{industry_id}")
def delete_industry(
    industry_id: int,
    user=Depends(_require_admin)
):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        existing = c.execute(
            """
            SELECT IndustryID
            FROM Industry
            WHERE IndustryID = ?
              AND TenantID = ?
            """,
            (industry_id, tenant_id)
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Industry not found.")

        used = c.execute(
            """
            SELECT COUNT(*) AS n
            FROM Client
            WHERE IndustryID = ?
              AND TenantID = ?
            """,
            (industry_id, tenant_id)
        ).fetchone()

        if used and used["n"] > 0:
            raise HTTPException(
                400,
                "Cannot delete: this industry is assigned to existing clients."
            )

        c.execute(
            """
            DELETE FROM Industry
            WHERE IndustryID = ?
              AND TenantID = ?
            """,
            (industry_id, tenant_id)
        )

        c.commit()
        return {"ok": True}

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

# ============================================================
# SECTION CATALOG — TENANT-SPECIFIC
# ============================================================

class SectionIn(BaseModel):
    Industry: str
    Service: str
    SectionName: Optional[str] = None
    SubSectionName: Optional[str] = None
    SubSubSectionName: Optional[str] = None
    Remarks: Optional[str] = None
    DefaultHours: float = 1.0

def _section_values(data):
    industry = _clean(data.Industry)
    service = _clean(data.Service)
    section = _clean(data.SectionName)
    subsection = _clean(data.SubSectionName)
    subsubsection = _clean(data.SubSubSectionName)
    remarks = _clean(data.Remarks)

    if not industry or not service:
        raise HTTPException(
            400,
            "Industry and Service are required."
        )

    if not (section or subsection or subsubsection):
        raise HTTPException(
            400,
            "At least one section name is required."
        )

    if data.DefaultHours < 0:
        raise HTTPException(
            400,
            "DefaultHours cannot be negative."
        )

    return (
        industry,
        service,
        section,
        subsection,
        subsubsection,
        remarks,
        data.DefaultHours
    )

def _validate_section_catalog_values(c, tenant_id, company_id, values):
    industry, service = values[0], values[1]

    industry_exists = c.execute(
        """
        SELECT IndustryID
        FROM Industry
        WHERE TenantID = ?
          AND Industry = ?
        LIMIT 1
        """,
        (tenant_id, industry)
    ).fetchone()

    if not industry_exists:
        raise HTTPException(
            400,
            "The selected industry does not belong to your company."
        )

    service_exists = c.execute(
        """
        SELECT ServiceID
        FROM Service
        WHERE TenantID = ?
          AND CompanyID = ?
          AND ServiceName = ?
        LIMIT 1
        """,
        (tenant_id, company_id, service)
    ).fetchone()

    if not service_exists:
        raise HTTPException(
            400,
            "The selected service does not belong to your company."
        )

def _check_section_duplicate(
    c,
    tenant_id,
    company_id,
    values,
    exclude_id=None
):
    sql = """
        SELECT SectionID
        FROM SectionCatalog
        WHERE TenantID = ?
          AND CompanyID = ?
          AND Industry = ?
          AND Service = ?
          AND COALESCE(SectionName, '') = COALESCE(?, '')
          AND COALESCE(SubSectionName, '') = COALESCE(?, '')
          AND COALESCE(SubSubSectionName, '') = COALESCE(?, '')
          AND IsDeleted = 0
    """

    params = [tenant_id, company_id, *values[:5]]

    if exclude_id is not None:
        sql += " AND SectionID != ?"
        params.append(exclude_id)

    return c.execute(sql, params).fetchone()

@router.get("/sections")
def get_admin_sections(
    industry: Optional[str] = None,
    service: Optional[str] = None,
    search: Optional[str] = None,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        sql = """
            SELECT
                SectionID,
                Industry,
                Service,
                SectionName,
                SubSectionName,
                SubSubSectionName,
                Remarks,
                DefaultHours
            FROM SectionCatalog
            WHERE TenantID = ?
              AND CompanyID = ?
              AND IsDeleted = 0
        """

        params = [tenant_id, _company_id(user)]

        if industry:
            sql += " AND Industry = ?"
            params.append(industry)

        if service:
            sql += " AND Service = ?"
            params.append(service)

        if search:
            term = f"%{search.strip()}%"
            sql += """
                AND (
                    Industry LIKE ?
                    OR Service LIKE ?
                    OR SectionName LIKE ?
                    OR SubSectionName LIKE ?
                    OR SubSubSectionName LIKE ?
                    OR Remarks LIKE ?
                )
            """
            params.extend([term] * 6)

        sql += """
            ORDER BY Industry, Service,
                     SectionName, SubSectionName,
                     SubSubSectionName
        """

        rows = c.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    finally:
        c.close()

@router.post("/sections")
def create_admin_section(
    data: SectionIn,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    values = _section_values(data)
    c = connect_tenant(tenant_id)

    try:
        _validate_section_catalog_values(c, tenant_id, _company_id(user), values)

        if _check_section_duplicate(c, tenant_id, _company_id(user), values):
            raise HTTPException(
                409,
                "This Section Catalog entry already exists."
            )

        cur = c.execute(
            """
            INSERT INTO SectionCatalog (
                TenantID,
                Industry,
                Service,
                SectionName,
                SubSectionName,
                SubSubSectionName,
                Remarks,
                DefaultHours,
                IsDeleted,
                CompanyID
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (tenant_id, *values, _company_id(user))
        )

        section_id = cur.lastrowid
        c.commit()

        return {
            "ok": True,
            "SectionID": section_id,
            "message": "Section created successfully."
        }

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.patch("/sections/{section_id}")
def update_admin_section(
    section_id: int,
    data: SectionIn,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    values = _section_values(data)
    c = connect_tenant(tenant_id)

    try:
        existing = c.execute(
            """
            SELECT SectionID
            FROM SectionCatalog
            WHERE SectionID = ?
              AND TenantID = ?
              AND CompanyID = ?
              AND IsDeleted = 0
            """,
            (section_id, tenant_id, _company_id(user))
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Section not found.")

        _validate_section_catalog_values(c, tenant_id, _company_id(user), values)

        if _check_section_duplicate(
            c,
            tenant_id,
            _company_id(user),
            values,
            exclude_id=section_id
        ):
            raise HTTPException(
                409,
                "Another Section Catalog entry already has these values."
            )

        c.execute(
            """
            UPDATE SectionCatalog
            SET Industry = ?,
                Service = ?,
                SectionName = ?,
                SubSectionName = ?,
                SubSubSectionName = ?,
                Remarks = ?,
                DefaultHours = ?
            WHERE SectionID = ?
              AND TenantID = ?
              AND CompanyID = ?
              AND IsDeleted = 0
            """,
            (*values, section_id, tenant_id, _company_id(user))
        )

        c.commit()

        return {
            "ok": True,
            "message": "Section updated successfully."
        }

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()

@router.delete("/sections/{section_id}")
def delete_admin_section(
    section_id: int,
    user=Depends(_require_company_admin)
):
    tenant_id = _tenant_id(user)
    c = connect_tenant(tenant_id)

    try:
        cursor = c.execute(
            """
            UPDATE SectionCatalog
            SET IsDeleted = 1
            WHERE SectionID = ?
              AND TenantID = ?
              AND CompanyID = ?
              AND IsDeleted = 0
            """,
            (section_id, tenant_id, _company_id(user))
        )

        if cursor.rowcount == 0:
            raise HTTPException(404, "Section not found.")

        c.commit()

        return {
            "ok": True,
            "message": "Section deleted successfully."
        }

    except HTTPException:
        c.rollback()
        raise
    except Exception as exc:
        c.rollback()
        raise HTTPException(400, str(exc))
    finally:
        c.close()