"""Centralized authentication for TymeNaro."""

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from config import TOKEN_TTL_HOURS
from core.database import connect_master, connect_tenant
from core.security import generate_token, verify_password


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _now_iso() -> str:
    return _now().isoformat()


def _expiry_iso() -> str:
    return (_now() + timedelta(hours=TOKEN_TTL_HOURS)).isoformat()


def _create_session(
    *,
    user_type: str,
    super_admin_id: int | None = None,
    tenant_id: int | None = None,
    employee_id: int | None = None,
    company_id: int | None = None,
    context_type: str = "operational",
    holding_company_id: int | None = None,
) -> str:
    """Create a central session with an explicit, server-controlled context."""

    if context_type not in ("operational", "holding_admin"):
        raise ValueError("Invalid authentication context type")

    if context_type == "holding_admin":
        if user_type != "employee" or not tenant_id or not employee_id:
            raise ValueError("Holding context requires an employee session")
        if company_id is not None or not holding_company_id:
            raise ValueError("Holding context requires a holding company and no operational company")
    elif holding_company_id is not None:
        raise ValueError("Operational sessions cannot start with a holding company context")

    token = generate_token()

    db = connect_master()
    try:
        db.execute(
            """
            INSERT INTO AuthSession (
                Token,
                UserType,
                SuperAdminID,
                TenantID,
                EmployeeID,
                CreatedAt,
                ExpiresAt,
                CompanyID,
                ContextType,
                HoldingCompanyID
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token,
                user_type,
                super_admin_id,
                tenant_id,
                employee_id,
                _now_iso(),
                _expiry_iso(),
                company_id,
                context_type,
                holding_company_id,
            ),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    return token


def _eligible_companies(tenant_db, tenant_id: int, employee_id: int) -> list[dict]:
    """Return active operational companies the employee may enter."""

    rows = tenant_db.execute(
        """
        SELECT
            eligible.CompanyID,
            eligible.CompanyName,
            eligible.CompanyCode,
            eligible.CompanyType,
            eligible.AccessRole
        FROM (
            SELECT
                c.CompanyID,
                c.CompanyName,
                c.CompanyCode,
                c.CompanyType,
                cra.RoleCode AS AccessRole
            FROM EmployeeCompanyAccess eca
            JOIN Company c
              ON c.CompanyID = eca.CompanyID
            JOIN CompanyRoleAssignment cra
              ON cra.EmployeeID = eca.EmployeeID
             AND cra.CompanyID = eca.CompanyID
            WHERE eca.EmployeeID = ?
              AND eca.IsActive = 1
              AND c.IsActive = 1
              AND (
                    (
                        c.CompanyType = 'standalone'
                        AND cra.RoleCode IN (
                            'employee',
                            'standalone_company_admin',
                            'standalone_company_managing_partner'
                        )
                    )
                    OR
                    (
                        c.CompanyType = 'subsidiary'
                        AND cra.RoleCode IN (
                            'employee',
                            'subsidiary_administrator'
                        )
                    )
              )

            UNION ALL

            SELECT
                subsidiary.CompanyID,
                subsidiary.CompanyName,
                subsidiary.CompanyCode,
                subsidiary.CompanyType,
                holding_role.RoleCode AS AccessRole
            FROM CompanyRoleAssignment holding_role
            JOIN Company holding
              ON holding.CompanyID = holding_role.CompanyID
             AND holding.TenantID = ?
             AND holding.CompanyType = 'holding'
             AND holding.IsActive = 1
            JOIN Company subsidiary
              ON subsidiary.ParentCompanyID = holding.CompanyID
             AND subsidiary.TenantID = holding.TenantID
             AND subsidiary.CompanyType = 'subsidiary'
             AND subsidiary.IsActive = 1
            WHERE holding_role.EmployeeID = ?
              AND holding_role.RoleCode IN (
                    'holding_managing_partner',
                    'holding_administrator'
              )
        ) eligible
        ORDER BY eligible.CompanyName COLLATE NOCASE,
                 eligible.CompanyID
        """,
        (employee_id, tenant_id, employee_id),
    ).fetchall()

    # Deduplicate by CompanyID defensively.
    companies = {}
    for row in rows:
        item = dict(row)
        companies[item["CompanyID"]] = item

    return list(companies.values())


def get_pending_company_options(tenant_id: int, employee_id: int) -> list[dict]:
    """Recalculate eligible companies for an authenticated pending session."""

    if tenant_id <= 0 or employee_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid employee or tenant")

    tenant_db = connect_tenant(tenant_id)

    try:
        identity = tenant_db.execute(
            "SELECT TenantID FROM Tenant LIMIT 1"
        ).fetchone()

        if not identity or int(identity["TenantID"]) != tenant_id:
            raise HTTPException(
                status_code=403,
                detail="Tenant database identity verification failed",
            )

        employee = tenant_db.execute(
            """
            SELECT EmployeeID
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

        return _eligible_companies(tenant_db, tenant_id, employee_id)

    finally:
        tenant_db.close()


def login_employee(username: str, password: str) -> dict:
    """Authenticate an employee and establish or begin company selection."""

    normalized_username = username.strip().lower()

    if not normalized_username or not password:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    master = connect_master()

    try:
        directory_entry = master.execute(
            """
            SELECT
                d.TenantID,
                d.EmployeeID,
                t.CompanyName,
                t.CompanyCode,
                t.Industry,
                t.IsActive,
                t.DatabaseFile
            FROM EmployeeDirectory d
            JOIN TenantDirectory t
              ON t.TenantID = d.TenantID
            WHERE d.NormalizedUsername = ?
              AND t.IsActive = 1
            """,
            (normalized_username,),
        ).fetchone()
    finally:
        master.close()

    if not directory_entry:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    tenant_id = int(directory_entry["TenantID"])
    employee_id = int(directory_entry["EmployeeID"])

    tenant_db = connect_tenant(tenant_id)

    try:
        identity = tenant_db.execute(
            """
            SELECT TenantID
            FROM Tenant
            LIMIT 1
            """
        ).fetchone()

        if not identity or int(identity["TenantID"]) != tenant_id:
            raise HTTPException(
                status_code=403,
                detail="Tenant database identity verification failed",
            )

        employee = tenant_db.execute(
            """
            SELECT *
            FROM Employee
            WHERE EmployeeID = ?
              AND LOWER(TRIM(Username)) = ?
              AND IsActive = 1
            LIMIT 1
            """,
            (employee_id, normalized_username),
        ).fetchone()

        if not employee:
            raise HTTPException(status_code=401, detail="Invalid credentials")

        if not verify_password(password, employee["PasswordHash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials")

        eligible = _eligible_companies(tenant_db, tenant_id, employee_id)

        # Check holding-level authorization independently of subsidiary access.
        # Holding administrators always enter the holding workspace first,
        # even when they already have access to one or more subsidiaries.
        holding_access = None
        holding_candidate = tenant_db.execute(
            """
            SELECT c.CompanyID
            FROM Company AS c
            JOIN CompanyRoleAssignment AS a
              ON a.CompanyID = c.CompanyID
            WHERE c.TenantID = ?
              AND c.CompanyType = 'holding'
              AND c.ParentCompanyID IS NULL
              AND c.IsActive = 1
              AND a.EmployeeID = ?
              AND a.RoleCode IN (
                  'holding_administrator',
                  'holding_managing_partner'
              )
            ORDER BY c.CompanyID
            LIMIT 1
            """,
            (tenant_id, employee_id),
        ).fetchone()

        if holding_candidate:
            holding_access = _get_active_holding_access(
                tenant_db,
                tenant_id,
                employee_id,
                int(holding_candidate["CompanyID"]),
            )

        employee_data = dict(employee)

    finally:
        tenant_db.close()

    if not eligible and not holding_access:
        raise HTTPException(
            status_code=403,
            detail="Your account has no active company access. Contact your administrator.",
        )

    selected_company = (
        eligible[0]
        if not holding_access and len(eligible) == 1
        else None
    )

    if holding_access:
        context_type = "holding_admin"
        holding_company_id = int(holding_access["CompanyID"])
        selected_company = None
        # Do not expose the employer's holding ID as an operational CompanyID.
        employee_data.pop("CompanyID", None)
    else:
        context_type = "operational"
        holding_company_id = None

    # One operational company is selected automatically. Multiple companies
    # require explicit selection. A holding-only administrator enters holding
    # administration with no operational CompanyID.
    token = _create_session(
        user_type="employee",
        tenant_id=tenant_id,
        employee_id=employee_id,
        company_id=(
            int(selected_company["CompanyID"])
            if selected_company is not None
            else None
        ),
        context_type=context_type,
        holding_company_id=holding_company_id,
    )

    employee_data.pop("PasswordHash", None)
    employee_data["TenantID"] = tenant_id
    employee_data["CompanyName"] = directory_entry["CompanyName"]
    employee_data["CompanyCode"] = directory_entry["CompanyCode"]
    employee_data["UserType"] = "employee"

    if selected_company is not None:
        employee_data["CompanyID"] = int(selected_company["CompanyID"])

    tenant_data = {
        "TenantID": tenant_id,
        "CompanyName": directory_entry["CompanyName"],
        "CompanyCode": directory_entry["CompanyCode"],
        "Industry": directory_entry["Industry"],
    }

    return {
        "token": token,
        "employee": employee_data,
        "tenant": tenant_data,
        "requires_company_selection": bool(not holding_access and len(eligible) > 1),
        "companies": eligible,
        "selected_company": selected_company,
    }



def _load_transition_session(token: str, expected_context: str):
    """Load and validate an employee session for a context transition."""

    if not token:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    master = connect_master()
    tenant_db = None

    try:
        row = master.execute(
            """
            SELECT Token, UserType, TenantID, EmployeeID, CompanyID,
                   ContextType, HoldingCompanyID, ExpiresAt
            FROM AuthSession
            WHERE Token = ?
            """,
            (token,),
        ).fetchone()

        if not row:
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        session = dict(row)

        if session["UserType"] != "employee":
            raise HTTPException(status_code=403, detail="Employee access required")

        context = str(session.get("ContextType") or "operational").strip().lower()
        if context != expected_context:
            raise HTTPException(status_code=409, detail="The session is in a different company context")

        try:
            expires_at = datetime.fromisoformat(session["ExpiresAt"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        if _now() >= expires_at:
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        tenant_id = session.get("TenantID")
        employee_id = session.get("EmployeeID")
        if tenant_id is None or employee_id is None:
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        tenant = master.execute(
            """
            SELECT TenantID, IsActive
            FROM TenantDirectory
            WHERE TenantID = ?
            """,
            (int(tenant_id),),
        ).fetchone()

        if not tenant or not tenant["IsActive"]:
            raise HTTPException(status_code=403, detail="Company account is inactive")

        tenant_db = connect_tenant(int(tenant_id))

        identity = tenant_db.execute(
            "SELECT TenantID FROM Tenant LIMIT 1"
        ).fetchone()

        if not identity or int(identity["TenantID"]) != int(tenant_id):
            raise HTTPException(
                status_code=403,
                detail="Tenant database identity verification failed",
            )

        employee = tenant_db.execute(
            """
            SELECT 1
            FROM Employee
            WHERE EmployeeID = ?
              AND IsActive = 1
            LIMIT 1
            """,
            (int(employee_id),),
        ).fetchone()

        if not employee:
            raise HTTPException(
                status_code=403,
                detail="Employee account is inactive or unavailable",
            )

        return master, tenant_db, session

    except Exception:
        if tenant_db is not None:
            tenant_db.close()
        master.close()
        raise


def _get_active_holding_access(
    tenant_db,
    tenant_id: int,
    employee_id: int,
    holding_company_id: int,
) -> dict:
    """Require an active root holding and a current holding-level role."""

    row = tenant_db.execute(
        """
        SELECT c.CompanyID, c.TenantID, c.CompanyName, c.CompanyCode,
               c.CompanyType, c.ParentCompanyID, c.IsActive, a.RoleCode
        FROM Company AS c
        JOIN CompanyRoleAssignment AS a
          ON a.CompanyID = c.CompanyID
        WHERE c.CompanyID = ?
          AND c.TenantID = ?
          AND c.CompanyType = 'holding'
          AND c.ParentCompanyID IS NULL
          AND c.IsActive = 1
          AND a.EmployeeID = ?
          AND a.RoleCode IN (
              'holding_administrator',
              'holding_managing_partner'
          )
        LIMIT 1
        """,
        (holding_company_id, tenant_id, employee_id),
    ).fetchone()

    if not row:
        raise HTTPException(
            status_code=403,
            detail="Your holding-company access is no longer active.",
        )

    return dict(row)


def enter_holding(token: str, holding_company_id: int) -> dict:
    """Switch an authorized operational employee session into a holding dashboard."""

    if not token or holding_company_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid holding-company selection")

    master, tenant_db, session = _load_transition_session(token, "operational")

    try:
        if session["CompanyID"] is None or session["HoldingCompanyID"] is not None:
            raise HTTPException(
                status_code=409,
                detail="A selected operational company context is required.",
            )

        tenant_id = int(session["TenantID"])
        employee_id = int(session["EmployeeID"])
        current_company_id = int(session["CompanyID"])

        eligible = _eligible_companies(tenant_db, tenant_id, employee_id)
        if not any(int(item["CompanyID"]) == current_company_id for item in eligible):
            raise HTTPException(
                status_code=403,
                detail="Your access to the current company is no longer active.",
            )

        holding = _get_active_holding_access(
            tenant_db, tenant_id, employee_id, int(holding_company_id)
        )

        cursor = master.execute(
            """
            UPDATE AuthSession
            SET ContextType = 'holding_admin',
                HoldingCompanyID = ?,
                CompanyID = NULL
            WHERE Token = ?
              AND UserType = 'employee'
              AND TenantID = ?
              AND EmployeeID = ?
              AND ContextType = 'operational'
              AND HoldingCompanyID IS NULL
              AND CompanyID = ?
              AND ExpiresAt > ?
            """,
            (
                int(holding_company_id),
                token,
                tenant_id,
                employee_id,
                current_company_id,
                _now_iso(),
            ),
        )

        if cursor.rowcount != 1:
            master.rollback()
            raise HTTPException(
                status_code=409,
                detail="The session changed before entering the holding dashboard.",
            )

        master.commit()
        return {
            "CompanyID": holding["CompanyID"],
            "CompanyName": holding["CompanyName"],
            "CompanyCode": holding["CompanyCode"],
            "CompanyType": holding["CompanyType"],
            "RoleCode": holding["RoleCode"],
        }

    except Exception:
        if master.in_transaction:
            master.rollback()
        raise
    finally:
        tenant_db.close()
        master.close()


def enter_subsidiary(token: str, company_id: int) -> dict:
    """Enter an active subsidiary belonging to the session's holding company."""

    if not token or company_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid subsidiary selection")

    master, tenant_db, session = _load_transition_session(token, "holding_admin")

    try:
        if session["CompanyID"] is not None or session["HoldingCompanyID"] is None:
            raise HTTPException(
                status_code=409,
                detail="A valid holding-company context is required.",
            )

        tenant_id = int(session["TenantID"])
        employee_id = int(session["EmployeeID"])
        holding_company_id = int(session["HoldingCompanyID"])

        _get_active_holding_access(
            tenant_db, tenant_id, employee_id, holding_company_id
        )

        child = tenant_db.execute(
            """
            SELECT CompanyID, CompanyName, CompanyCode, CompanyType
            FROM Company
            WHERE CompanyID = ?
              AND TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
              AND IsActive = 1
            LIMIT 1
            """,
            (company_id, tenant_id, holding_company_id),
        ).fetchone()

        if not child:
            raise HTTPException(
                status_code=403,
                detail="This is not an active subsidiary of your holding company.",
            )

        eligible = _eligible_companies(tenant_db, tenant_id, employee_id)
        if not any(int(item["CompanyID"]) == company_id for item in eligible):
            raise HTTPException(
                status_code=403,
                detail="You are not authorized to access this subsidiary.",
            )

        cursor = master.execute(
            """
            UPDATE AuthSession
            SET ContextType = 'operational',
                CompanyID = ?
            WHERE Token = ?
              AND UserType = 'employee'
              AND TenantID = ?
              AND EmployeeID = ?
              AND ContextType = 'holding_admin'
              AND HoldingCompanyID = ?
              AND CompanyID IS NULL
              AND ExpiresAt > ?
            """,
            (
                company_id,
                token,
                tenant_id,
                employee_id,
                holding_company_id,
                _now_iso(),
            ),
        )

        if cursor.rowcount != 1:
            master.rollback()
            raise HTTPException(
                status_code=409,
                detail="The session changed before entering the subsidiary.",
            )

        master.commit()
        return {
            "CompanyID": int(child["CompanyID"]),
            "CompanyName": child["CompanyName"],
            "CompanyCode": child["CompanyCode"],
            "CompanyType": child["CompanyType"],
        }

    except Exception:
        if master.in_transaction:
            master.rollback()
        raise
    finally:
        tenant_db.close()
        master.close()


def return_to_holding(token: str) -> dict:
    """Return from a subsidiary operational context to its holding dashboard."""

    if not token:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    master, tenant_db, session = _load_transition_session(token, "operational")

    try:
        if session["CompanyID"] is None or session["HoldingCompanyID"] is None:
            raise HTTPException(
                status_code=409,
                detail="This session did not enter an operational company from a holding dashboard.",
            )

        tenant_id = int(session["TenantID"])
        employee_id = int(session["EmployeeID"])
        holding_company_id = int(session["HoldingCompanyID"])
        company_id = int(session["CompanyID"])

        holding = _get_active_holding_access(
            tenant_db, tenant_id, employee_id, holding_company_id
        )

        child = tenant_db.execute(
            """
            SELECT 1
            FROM Company
            WHERE CompanyID = ?
              AND TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
              AND IsActive = 1
            LIMIT 1
            """,
            (company_id, tenant_id, holding_company_id),
        ).fetchone()

        if not child:
            raise HTTPException(
                status_code=403,
                detail="The active company is no longer a subsidiary of this holding company.",
            )

        cursor = master.execute(
            """
            UPDATE AuthSession
            SET ContextType = 'holding_admin',
                CompanyID = NULL
            WHERE Token = ?
              AND UserType = 'employee'
              AND TenantID = ?
              AND EmployeeID = ?
              AND ContextType = 'operational'
              AND HoldingCompanyID = ?
              AND CompanyID = ?
              AND ExpiresAt > ?
            """,
            (
                token,
                tenant_id,
                employee_id,
                holding_company_id,
                company_id,
                _now_iso(),
            ),
        )

        if cursor.rowcount != 1:
            master.rollback()
            raise HTTPException(
                status_code=409,
                detail="The session changed before returning to the holding dashboard.",
            )

        master.commit()
        return {
            "CompanyID": holding["CompanyID"],
            "CompanyName": holding["CompanyName"],
            "CompanyCode": holding["CompanyCode"],
            "CompanyType": holding["CompanyType"],
            "RoleCode": holding["RoleCode"],
        }

    except Exception:
        if master.in_transaction:
            master.rollback()
        raise
    finally:
        tenant_db.close()
        master.close()


def select_company(token: str, company_id: int) -> dict:
    """Complete a pending employee session after rechecking eligibility."""

    if not token or company_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid company selection")

    master = connect_master()

    try:
        session = master.execute(
            """
            SELECT TenantID, EmployeeID, CompanyID, ExpiresAt,
                   ContextType, HoldingCompanyID
            FROM AuthSession
            WHERE Token = ?
              AND UserType = 'employee'
              AND ContextType = 'operational'
              AND HoldingCompanyID IS NULL
            """,
            (token,),
        ).fetchone()

        if not session:
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        if session["CompanyID"] is not None:
            raise HTTPException(
                status_code=409,
                detail="A company has already been selected for this session",
            )

        try:
            expires_at = datetime.fromisoformat(session["ExpiresAt"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        if _now() >= expires_at:
            master.execute("DELETE FROM AuthSession WHERE Token = ?", (token,))
            master.commit()
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        tenant_id = int(session["TenantID"])
        employee_id = int(session["EmployeeID"])

        tenant_status = master.execute(
            """
            SELECT IsActive
            FROM TenantDirectory
            WHERE TenantID = ?
            """,
            (tenant_id,),
        ).fetchone()

        if not tenant_status or not tenant_status["IsActive"]:
            raise HTTPException(status_code=403, detail="Company account is inactive")

        tenant_db = connect_tenant(tenant_id)

        try:
            identity = tenant_db.execute(
                "SELECT TenantID FROM Tenant LIMIT 1"
            ).fetchone()

            if not identity or int(identity["TenantID"]) != tenant_id:
                raise HTTPException(
                    status_code=403,
                    detail="Tenant database identity verification failed",
                )

            employee = tenant_db.execute(
                """
                SELECT 1
                FROM Employee
                WHERE EmployeeID = ?
                  AND IsActive = 1
                """,
                (employee_id,),
            ).fetchone()

            if not employee:
                raise HTTPException(
                    status_code=403,
                    detail="Employee account is inactive or unavailable",
                )

            eligible = _eligible_companies(tenant_db, tenant_id, employee_id)

        finally:
            tenant_db.close()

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
                detail="You are not authorized to access this company",
            )

        cursor = master.execute(
            """
            UPDATE AuthSession
            SET CompanyID = ?
            WHERE Token = ?
              AND UserType = 'employee'
              AND TenantID = ?
              AND EmployeeID = ?
              AND ContextType = 'operational'
              AND HoldingCompanyID IS NULL
              AND CompanyID IS NULL
              AND ExpiresAt > ?
            """,
            (
                company_id,
                token,
                tenant_id,
                employee_id,
                _now_iso(),
            ),
        )

        if cursor.rowcount != 1:
            master.rollback()
            raise HTTPException(
                status_code=409,
                detail="The session changed before company selection completed",
            )

        master.commit()
        return selected

    except Exception:
        if master.in_transaction:
            master.rollback()
        raise
    finally:
        master.close()


def login_super_admin(
    username: str,
    password: str,
) -> tuple[str, dict]:
    """Authenticate a Super Admin against the central master database."""

    username = username.strip()

    if not username or not password:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    master = connect_master()

    try:
        row = master.execute(
            """
            SELECT SuperAdminID, FullName, Username,
                   PasswordHash, IsActive
            FROM SuperAdmin
            WHERE Username = ? COLLATE NOCASE
              AND IsActive = 1
            LIMIT 1
            """,
            (username,),
        ).fetchone()
    finally:
        master.close()

    if not row or not verify_password(password, row["PasswordHash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    super_admin = dict(row)

    token = _create_session(
        user_type="superadmin",
        super_admin_id=int(super_admin["SuperAdminID"]),
    )

    super_admin.pop("PasswordHash", None)
    super_admin["UserType"] = "superadmin"

    return token, super_admin


def logout(token: str, user: dict) -> None:
    """Log out only when the employee has no active work session.

    An active WorkSession must be stopped explicitly. Logging out must
    never invent or record a task end time.
    """

    if user.get("UserType") == "employee":
        tenant_id = user.get("TenantID")
        employee_id = user.get("EmployeeID")

        if tenant_id is not None and employee_id is not None:
            tenant_db = connect_tenant(int(tenant_id))

            try:
                active_session = tenant_db.execute(
                    """
                    SELECT 1
                    FROM WorkSession
                    WHERE EmployeeID = ?
                      AND LogoutTime IS NULL
                    LIMIT 1
                    """,
                    (int(employee_id),),
                ).fetchone()

                if active_session:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "You cannot log out while a work session is active. "
                            "Stop your task first, then log out."
                        ),
                    )
            finally:
                tenant_db.close()

    # Logout never modifies WorkSession records.
    master = connect_master()

    try:
        master.execute(
            "DELETE FROM AuthSession WHERE Token = ?",
            (token,),
        )
        master.commit()
    except Exception:
        master.rollback()
        raise
    finally:
        master.close()
