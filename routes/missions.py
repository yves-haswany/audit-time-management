from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.database import connect_tenant
from core.dependencies import current_user
from services import mission_service


router = APIRouter(prefix="/api", tags=["missions"])


class StopMissionIn(BaseModel):
    JobDesc: str


@router.post("/me/missions/{mission_id}/start")
def start_mission(
    mission_id: int,
    force: bool = False,
    user=Depends(current_user),
):
    return mission_service.start(
        user["EmployeeID"],
        mission_id,
        user["TenantID"],
        user["CompanyID"],
        force,
    )


@router.post("/me/missions/{mission_id}/stop")
def stop_mission(
    mission_id: int,
    body: StopMissionIn,
    user=Depends(current_user),
):
    tenant_id = user["TenantID"]
    employee_id = user["EmployeeID"]

    c = connect_tenant(tenant_id)

    try:
        c.execute("BEGIN IMMEDIATE")

        session = c.execute(
            """
            SELECT ws.SessionID
            FROM WorkSession ws
            JOIN Mission m
                ON m.MissionID = ws.MissionID
            WHERE ws.EmployeeID = ?
              AND ws.MissionID = ?
              AND ws.TaskID IS NULL
              AND ws.LogoutTime IS NULL
              AND m.TenantID = ?
              AND m.CompanyID = ?
              AND ws.CompanyID = ?
            LIMIT 1
            """,
            (employee_id, mission_id, tenant_id, user["CompanyID"], user["CompanyID"]),
        ).fetchone()

        if not session:
            raise HTTPException(
                status_code=404,
                detail="No active mission-level work session was found.",
            )

        from datetime import timezone
        logout_time = datetime.now(timezone.utc).replace(
            tzinfo=None,
            microsecond=0,
        ).isoformat()

        result = c.execute(
            """
            UPDATE WorkSession
            SET LogoutTime = ?,
                JobDesc = ?
            WHERE SessionID = ?
              AND EmployeeID = ?
              AND MissionID = ?
              AND TaskID IS NULL
              AND LogoutTime IS NULL
              AND CompanyID = ?
            """,
            (
                logout_time,
                body.JobDesc,
                session["SessionID"],
                employee_id,
                mission_id,
                user["CompanyID"],
            ),
        )

        if result.rowcount != 1:
            raise HTTPException(
                status_code=409,
                detail="The mission session could not be stopped. Please refresh and try again.",
            )

        c.commit()

        return {
            "success": True,
            "SessionID": session["SessionID"],
            "LogoutTime": logout_time,
        }

    except Exception:
        c.rollback()
        raise

    finally:
        c.close()


@router.get("/missions/{mission_id}/tasks")
def mission_tasks(
    mission_id: int,
    user=Depends(current_user),
):
    return mission_service.tasks(
        user["EmployeeID"],
        mission_id,
        user["TenantID"],
        user["CompanyID"],
    )
