
from fastapi import APIRouter, Depends

from core.dependencies import current_user
from core.database import connect_tenant
from services import mission_service


router = APIRouter(prefix="/api/me", tags=["me"])


@router.get("")
def get_me(user=Depends(current_user)):
    tenant_id = user["TenantID"]
    company_id = user["CompanyID"]
    employee_id = user["EmployeeID"]
    c = connect_tenant(tenant_id)
    try:
        is_team_lead = c.execute(
            """SELECT 1 FROM CompanyTeam
               WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=? AND IsActive=1""",
            (tenant_id, company_id, employee_id),
        ).fetchone() is not None
        leader = c.execute(
            """SELECT e.EmployeeName
               FROM CompanyTeamMember ctm
               JOIN CompanyTeam ct ON ct.TeamID=ctm.TeamID
                    AND ct.TenantID=ctm.TenantID AND ct.CompanyID=ctm.CompanyID
               JOIN Employee e ON e.EmployeeID=ct.LeaderEmployeeID AND e.IsActive=1
               JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                    AND a.CompanyID=ct.CompanyID AND a.IsActive=1
               WHERE ctm.TenantID=? AND ctm.CompanyID=? AND ctm.EmployeeID=?
                 AND ct.IsActive=1""",
            (tenant_id, company_id, employee_id),
        ).fetchone()
    finally:
        c.close()

    return {
        "EmployeeName": user["EmployeeName"],
        "Username": user["Username"],
        "Classification": user.get("Classification", ""),
        "IsTeamLead": int(is_team_lead),
        "TeamLeader": leader["EmployeeName"] if leader else "",
        "TenantID": tenant_id,
        "CompanyName": user.get("CompanyName", ""),
        "CompanyCode": user.get("CompanyCode", ""),
        "CompanyID": company_id,
        "ActiveCompanyName": user.get("ActiveCompanyName", ""),
        "ActiveCompanyCode": user.get("ActiveCompanyCode", ""),
        "ActiveCompanyType": user.get("ActiveCompanyType", ""),
        "CompanyRole": user.get("CompanyRole", ""),
    }

@router.get("/summary")
def summary(user=Depends(current_user)):
    result = mission_service.summary(
        user["EmployeeID"],
        user["TenantID"],
        user["CompanyID"],
    )

    return {
        "EmployeeName": user["EmployeeName"],
        "Username": user["Username"],
        **result,
    }


@router.get("/missions")
def my_missions(user=Depends(current_user)):
    tenant_id = user["TenantID"]
    company_id = user["CompanyID"]
    employee_id = user["EmployeeID"]
    employee_ids = [employee_id]
    c = connect_tenant(tenant_id)
    try:
        is_team_leader = c.execute(
            "SELECT 1 FROM CompanyTeam WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=? AND IsActive=1",
            (tenant_id, company_id, employee_id),
        ).fetchone() is not None
        if is_team_leader:
            rows = c.execute(
                """SELECT DISTINCT m.EmployeeID
                   FROM CompanyTeam ct
                   JOIN CompanyTeamMember m ON m.TeamID = ct.TeamID
                        AND m.TenantID=ct.TenantID AND m.CompanyID=ct.CompanyID
                   JOIN EmployeeCompanyAccess a ON a.EmployeeID=m.EmployeeID
                        AND a.CompanyID=ct.CompanyID AND a.IsActive=1
                   JOIN Employee e ON e.EmployeeID=m.EmployeeID AND e.IsActive=1
                   WHERE ct.TenantID = ? AND ct.CompanyID = ?
                     AND ct.LeaderEmployeeID = ? AND ct.IsActive = 1""",
                (tenant_id, company_id, employee_id),
            ).fetchall()
            employee_ids.extend(row["EmployeeID"] for row in rows)
    finally:
        c.close()

    all_missions = []
    for eid in dict.fromkeys(employee_ids):
        all_missions.extend(mission_service.list_missions(eid, tenant_id, company_id))
    return list({mission["MissionID"]: mission for mission in all_missions}.values())

@router.get("/missions/{mid}/tasks")
def my_mission_tasks(mid: int, user=Depends(current_user)):
    return mission_service.tasks(
        user["EmployeeID"],
        mid,
        user["TenantID"],
        user["CompanyID"],
    )


@router.get("/missions/{mid}/team-tasks")
def team_mission_tasks(mid: int, user=Depends(current_user)):
    tenant_id = user["TenantID"]
    c = connect_tenant(tenant_id)

    try:
        is_team_leader = c.execute(
            "SELECT 1 FROM CompanyTeam WHERE TenantID=? AND CompanyID=? AND LeaderEmployeeID=? AND IsActive=1",
            (tenant_id, user["CompanyID"], user["EmployeeID"]),
        ).fetchone() is not None
        if not is_team_leader:
            return []
        rows = c.execute(
            """
            SELECT
                t.*,
                t.TeamMemberName AS EmployeeName,
                ts.Signindate,
                ts.Signintime,
                ts.Signoutdate,
                ts.Signouttime
            FROM MissionTask t
            JOIN Mission m
                ON m.MissionID = t.MissionID
            LEFT JOIN TaskSignTimes ts
                ON ts.TaskID = t.TaskID
               AND ts.CompanyID = t.CompanyID
            WHERE t.MissionID = ?
              AND m.TenantID = ?
              AND m.CompanyID = ?
              AND t.CompanyID = ?
              AND EXISTS (
                  SELECT 1 FROM CompanyTeam ct
                  JOIN CompanyTeamMember ctm ON ctm.TeamID = ct.TeamID
                       AND ctm.TenantID=ct.TenantID AND ctm.CompanyID=ct.CompanyID
                  JOIN EmployeeCompanyAccess a ON a.EmployeeID=ctm.EmployeeID
                       AND a.CompanyID=ct.CompanyID AND a.IsActive=1
                  WHERE ct.TenantID = ? AND ct.CompanyID = ?
                    AND ct.LeaderEmployeeID = ? AND ct.IsActive = 1
                    AND ctm.EmployeeID = t.EmployeeID
              )
            ORDER BY t.TaskID
            """,
            (mid, tenant_id, user["CompanyID"], user["CompanyID"], tenant_id, user["CompanyID"], user["EmployeeID"]),
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        c.close()
