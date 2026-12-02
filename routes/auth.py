
"""Authentication routes for employees and Super Admin."""

from fastapi import APIRouter, Depends

from core.dependencies import current_holding_admin, current_session_user, current_user
from models.auth import (CompanySelectionIn, HoldingSelectionIn, LoginIn, SubsidiarySelectionIn, SuperAdminLoginIn)
from services import auth_service


router = APIRouter(prefix="/api/auth", tags=["authentication"])


@router.get("/company-options")
def company_options(user=Depends(current_session_user)):
    from fastapi import HTTPException

    if user.get("UserType") != "employee":
        raise HTTPException(
            status_code=403,
            detail="Employee access required",
        )

    if not user.get("_CompanySelectionPending"):
        raise HTTPException(
            status_code=409,
            detail="This session does not require company selection",
        )

    companies = auth_service.get_pending_company_options(
        tenant_id=int(user["TenantID"]),
        employee_id=int(user["EmployeeID"]),
    )

    return {"companies": companies}


@router.post("/login")
def employee_login(body: LoginIn):
    return auth_service.login_employee(
        username=body.username,
        password=body.password,
    )


@router.post("/select-company")
def select_company(
    body: CompanySelectionIn,
    user=Depends(current_session_user),
):
    if user.get("UserType") != "employee":
        from fastapi import HTTPException
        raise HTTPException(
            status_code=403,
            detail="Employee access required",
        )

    if not user.get("_CompanySelectionPending"):
        from fastapi import HTTPException
        raise HTTPException(
            status_code=409,
            detail="This session does not require company selection",
        )

    selected = auth_service.select_company(
        token=user["_AuthToken"],
        company_id=body.company_id,
    )

    return {
        "ok": True,
        "selected_company": selected,
    }


@router.post("/super-admin/login")
def super_admin_login(body: SuperAdminLoginIn):
    token, super_admin = auth_service.login_super_admin(
        username=body.username,
        password=body.password,
    )

    return {
        "token": token,
        "super_admin": super_admin,
    }


@router.post("/enter-holding")
def enter_holding(
    body: HoldingSelectionIn,
    user=Depends(current_user),
):
    holding = auth_service.enter_holding(
        token=user["_AuthToken"],
        holding_company_id=body.holding_company_id,
    )
    return {
        "ok": True,
        "holding_company": holding,
    }


@router.post("/enter-subsidiary")
def enter_subsidiary(
    body: SubsidiarySelectionIn,
    user=Depends(current_holding_admin),
):
    subsidiary = auth_service.enter_subsidiary(
        token=user["_AuthToken"],
        company_id=body.company_id,
    )
    return {
        "ok": True,
        "selected_company": subsidiary,
    }


@router.post("/return-to-holding")
def return_to_holding(user=Depends(current_user)):
    holding = auth_service.return_to_holding(token=user["_AuthToken"])
    return {
        "ok": True,
        "holding_company": holding,
    }



@router.post("/logout")
def logout(user=Depends(current_session_user)):
    token = user["_AuthToken"]

    auth_service.logout(token, user)

    return {"ok": True}
