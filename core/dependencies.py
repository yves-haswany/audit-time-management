"""Authentication dependencies and tenant-aware session resolution."""

from datetime import datetime

from fastapi import Header, HTTPException

from core.database import connect_master, connect_tenant
from services.auth_service import _eligible_companies


INVALID_TOKEN = "Invalid or expired token"


def _get_bearer_token(authorization: str) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing token")

    token = authorization.split(" ", 1)[1].strip()

    if not token:
        raise HTTPException(status_code=401, detail="Missing token")

    return token


def _delete_expired_session(master, token: str) -> None:
    master.execute(
        "DELETE FROM AuthSession WHERE Token = ?",
        (token,),
    )
    master.commit()


def _load_authenticated_user(token: str) -> dict:
    """Resolve a central session and load its account from the correct database."""

    master = connect_master()

    try:
        session = master.execute(
            """
            SELECT Token, UserType, SuperAdminID,
                   TenantID, EmployeeID, CreatedAt, ExpiresAt, CompanyID,
                   ContextType, HoldingCompanyID
            FROM AuthSession
            WHERE Token = ?
            """,
            (token,),
        ).fetchone()

        if not session:
            raise HTTPException(status_code=401, detail=INVALID_TOKEN)

        session = dict(session)

        try:
            expires_at = datetime.fromisoformat(session["ExpiresAt"])
        except (TypeError, ValueError):
            _delete_expired_session(master, token)
            raise HTTPException(status_code=401, detail=INVALID_TOKEN)

        if datetime.utcnow() >= expires_at:
            _delete_expired_session(master, token)
            raise HTTPException(status_code=401, detail=INVALID_TOKEN)

        user_type = session["UserType"]

        if user_type == "employee":
            tenant_id = session["TenantID"]
            employee_id = session["EmployeeID"]

            if tenant_id is None or employee_id is None:
                raise HTTPException(status_code=401, detail=INVALID_TOKEN)

            tenant = master.execute(
                """
                SELECT TenantID, CompanyName, CompanyCode,
                       Industry, IsActive
                FROM TenantDirectory
                WHERE TenantID = ?
                """,
                (tenant_id,),
            ).fetchone()

            if not tenant or not tenant["IsActive"]:
                raise HTTPException(
                    status_code=401,
                    detail="Company account is inactive",
                )

            tenant_data = dict(tenant)

            # The tenant ID comes from the trusted master session,
            # never from a request parameter or browser-supplied value.
            tenant_db = connect_tenant(int(tenant_id))

            try:
                identity = tenant_db.execute(
                    """
                    SELECT TenantID
                    FROM Tenant
                    LIMIT 1
                    """
                ).fetchone()

                if not identity or int(identity["TenantID"]) != int(tenant_id):
                    raise HTTPException(
                        status_code=403,
                        detail="Tenant database identity verification failed",
                    )

                employee = tenant_db.execute(
                    """
                    SELECT *
                    FROM Employee
                    WHERE EmployeeID = ?
                      AND IsActive = 1
                    LIMIT 1
                    """,
                    (employee_id,),
                ).fetchone()

                if not employee:
                    raise HTTPException(
                        status_code=401,
                        detail="Employee account is inactive or unavailable",
                    )

                user = dict(employee)

            finally:
                tenant_db.close()

            company_id = session["CompanyID"]

            user.pop("PasswordHash", None)

            # Employee.CompanyID identifies the employer, not the
            # currently selected working company.
            user["EmployerCompanyID"] = user.pop("CompanyID", None)

            user["TenantID"] = int(tenant_id)
            user["CompanyName"] = tenant_data["CompanyName"]
            user["CompanyCode"] = tenant_data["CompanyCode"]
            user["UserType"] = "employee"
            user["_AuthToken"] = token

            context_type = str(session.get("ContextType") or "operational").strip().lower()
            holding_company_id = session.get("HoldingCompanyID")
            user["ContextType"] = context_type
            user["HoldingCompanyID"] = (
                int(holding_company_id) if holding_company_id is not None else None
            )

            if context_type not in ("operational", "holding_admin"):
                raise HTTPException(status_code=401, detail=INVALID_TOKEN)

            # Holding dashboard sessions have no operational CompanyID.
            if context_type == "holding_admin":
                if company_id is not None or holding_company_id is None:
                    raise HTTPException(status_code=401, detail=INVALID_TOKEN)

                validation_db = connect_tenant(int(tenant_id))
                try:
                    holding = validation_db.execute(
                        '''
                        SELECT CompanyID, CompanyName, CompanyCode, CompanyType,
                               ParentCompanyID, IsActive
                        FROM Company
                        WHERE CompanyID = ?
                          AND TenantID = ?
                        LIMIT 1
                        ''',
                        (int(holding_company_id), int(tenant_id)),
                    ).fetchone()

                    assignment = validation_db.execute(
                        '''
                        SELECT RoleCode
                        FROM CompanyRoleAssignment
                        WHERE EmployeeID = ?
                          AND CompanyID = ?
                          AND RoleCode IN (
                              'holding_administrator',
                              'holding_managing_partner'
                          )
                        LIMIT 1
                        ''',
                        (int(employee_id), int(holding_company_id)),
                    ).fetchone()
                finally:
                    validation_db.close()

                if (
                    not holding
                    or not holding["IsActive"]
                    or str(holding["CompanyType"] or "").lower() != "holding"
                    or holding["ParentCompanyID"] is not None
                    or not assignment
                ):
                    raise HTTPException(
                        status_code=403,
                        detail="Your holding-company access is no longer active.",
                    )

                user["HoldingCompanyName"] = holding["CompanyName"]
                user["HoldingCompanyCode"] = holding["CompanyCode"]
                user["HoldingCompanyRole"] = assignment["RoleCode"]
                user["_CompanySelectionPending"] = False
                return user

            if holding_company_id is not None:
                # A subsidiary session entered from a holding dashboard must
                # remain inside that exact holding company's active children.
                validation_db = connect_tenant(int(tenant_id))
                try:
                    holding = validation_db.execute(
                        '''
                        SELECT CompanyID
                        FROM Company
                        WHERE CompanyID = ?
                          AND TenantID = ?
                          AND CompanyType = 'holding'
                          AND ParentCompanyID IS NULL
                          AND IsActive = 1
                        LIMIT 1
                        ''',
                        (int(holding_company_id), int(tenant_id)),
                    ).fetchone()

                    holding_assignment = validation_db.execute(
                        '''
                        SELECT RoleCode
                        FROM CompanyRoleAssignment
                        WHERE EmployeeID = ?
                          AND CompanyID = ?
                          AND RoleCode IN (
                              'holding_administrator',
                              'holding_managing_partner'
                          )
                        LIMIT 1
                        ''',
                        (int(employee_id), int(holding_company_id)),
                    ).fetchone()
                finally:
                    validation_db.close()

                if not holding or not holding_assignment:
                    raise HTTPException(
                        status_code=403,
                        detail="Your originating holding-company access is no longer active.",
                    )

            # Pending company selection is valid only in operational context.
            if company_id is None:
                if holding_company_id is not None:
                    raise HTTPException(status_code=401, detail=INVALID_TOKEN)
                user["_CompanySelectionPending"] = True
                return user

            company_id = int(company_id)

            # Reopen the tenant database: the earlier connection was
            # closed after loading the employee record.
            eligibility_db = connect_tenant(int(tenant_id))

            try:
                eligible = _eligible_companies(
                    eligibility_db,
                    int(tenant_id),
                    int(employee_id),
                )
            finally:
                eligibility_db.close()

            selected = next(
                (
                    item for item in eligible
                    if int(item["CompanyID"]) == company_id
                ),
                None,
            )

            if selected is None:
                raise HTTPException(
                    status_code=403,
                    detail="Your access to the selected company is no longer active.",
                )

            if holding_company_id is not None:
                selected_db = connect_tenant(int(tenant_id))
                try:
                    child = selected_db.execute(
                        '''
                        SELECT CompanyID
                        FROM Company
                        WHERE CompanyID = ?
                          AND TenantID = ?
                          AND ParentCompanyID = ?
                          AND CompanyType = 'subsidiary'
                          AND IsActive = 1
                        LIMIT 1
                        ''',
                        (
                            int(company_id),
                            int(tenant_id),
                            int(holding_company_id),
                        ),
                    ).fetchone()
                finally:
                    selected_db.close()

                if not child:
                    raise HTTPException(
                        status_code=403,
                        detail="This company is not an active subsidiary of your holding company.",
                    )

            user["_CompanySelectionPending"] = False
            user["CompanyID"] = company_id
            user["ActiveCompanyName"] = selected["CompanyName"]
            user["ActiveCompanyCode"] = selected["CompanyCode"]
            user["ActiveCompanyType"] = selected["CompanyType"]
            user["CompanyRole"] = selected["AccessRole"]

            return user

        if user_type == "superadmin":
            super_admin_id = session["SuperAdminID"]

            if super_admin_id is None:
                raise HTTPException(status_code=401, detail=INVALID_TOKEN)

            row = master.execute(
                """
                SELECT SuperAdminID, FullName, Username, IsActive
                FROM SuperAdmin
                WHERE SuperAdminID = ?
                  AND IsActive = 1
                LIMIT 1
                """,
                (super_admin_id,),
            ).fetchone()

            if not row:
                raise HTTPException(
                    status_code=401,
                    detail="Super Admin account is inactive or unavailable",
                )

            user = dict(row)
            user["UserType"] = "superadmin"
            user["_AuthToken"] = token

            return user

        raise HTTPException(status_code=401, detail=INVALID_TOKEN)

    finally:
        master.close()


def current_session_user(authorization: str = Header(default="")):
    """Accept either an employee or a Super Admin session."""

    token = _get_bearer_token(authorization)
    return _load_authenticated_user(token)


def current_user(authorization: str = Header(default="")):
    """Employee-only dependency for operational company endpoints."""

    user = current_session_user(authorization)

    if user.get("UserType") != "employee":
        raise HTTPException(
            status_code=403,
            detail="Employee access required",
        )

    if str(user.get("ContextType") or "operational").lower() != "operational":
        raise HTTPException(
            status_code=403,
            detail="An operational company context is required.",
        )

    if user.get("_CompanySelectionPending"):
        raise HTTPException(
            status_code=403,
            detail="Select a company before accessing the application.",
        )

    if user.get("CompanyID") is None:
        raise HTTPException(
            status_code=403,
            detail="An active company context is required.",
        )

    return user


def current_holding_admin(authorization: str = Header(default="")):
    """Employee-only dependency for validated holding-company dashboard endpoints."""

    user = current_session_user(authorization)

    if user.get("UserType") != "employee":
        raise HTTPException(
            status_code=403,
            detail="Employee access required",
        )

    if str(user.get("ContextType") or "").lower() != "holding_admin":
        raise HTTPException(
            status_code=403,
            detail="A holding-company administration context is required.",
        )

    if user.get("CompanyID") is not None or not user.get("HoldingCompanyID"):
        raise HTTPException(
            status_code=403,
            detail="A valid holding-company context is required.",
        )

    if user.get("_CompanySelectionPending"):
        raise HTTPException(
            status_code=403,
            detail="A holding-company context is required.",
        )

    return user


def current_super_admin(authorization: str = Header(default="")):
    """Super-Admin-only dependency for central administration endpoints."""

    user = current_session_user(authorization)

    if user.get("UserType") != "superadmin":
        raise HTTPException(
            status_code=403,
            detail="Super Admin access required",
        )

    return user