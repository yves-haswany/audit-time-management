
"""Central Super Admin routes for TymeNaro.

Super Admin can manage tenant accounts and view aggregate statistics.
No individual tenant operational records are exposed through these routes.
"""

import re
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from config import TENANT_DB_DIR, tenant_db_path
from core.database import (
    connect_master,
    connect_tenant,
    init_tenant_db,
)
from core.dependencies import current_super_admin
from core.security import hash_password


router = APIRouter(
    prefix="/api/super-admin",
    tags=["super-admin"],
)


class TenantCreate(BaseModel):
    company_name: str = Field(min_length=2, max_length=200)
    company_code: str = Field(min_length=2, max_length=12)
    company_type: str = Field(min_length=1, max_length=20)
    industry: str = Field(min_length=1, max_length=100)
    admin_username: str = Field(min_length=2, max_length=100)
    admin_password: str = Field(min_length=8)


class TenantUpdate(BaseModel):
    company_name: str | None = Field(default=None, min_length=2, max_length=200)
    company_code: str | None = Field(default=None, min_length=2, max_length=12)
    industry: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None
    admin_username: str | None = Field(default=None, min_length=2, max_length=100)
    admin_password: str | None = Field(default=None, min_length=8)


def _root_admin_role(company_type: str, existing_role: str | None) -> str:
    """Preserve an existing valid root-company admin role during credential edits."""
    company_type = str(company_type or "").strip().lower()
    existing_role = str(existing_role or "").strip().lower()

    allowed = {
        "standalone": {
            "standalone_company_admin",
            "standalone_company_managing_partner",
        },
        "holding": {
            "holding_administrator",
            "holding_managing_partner",
        },
    }
    defaults = {
        "standalone": "standalone_company_admin",
        "holding": "holding_administrator",
    }
    if company_type not in allowed:
        raise ValueError("Unsupported root company type.")
    return existing_role if existing_role in allowed[company_type] else defaults[company_type]


def _validate_company_code(value: str) -> str:
    code = value.strip().upper()

    if not re.fullmatch(r"[A-Z0-9_-]{2,12}", code):
        raise HTTPException(
            status_code=400,
            detail="Company Code must contain 2-12 letters, numbers, hyphens or underscores.",
        )

    return code


def _mark_tenant_inactive(tenant_id: int) -> None:
    """Disable a tenant centrally after an incomplete creation attempt."""

    master = connect_master()

    try:
        master.execute(
            """
            UPDATE TenantDirectory
            SET IsActive = 0
            WHERE TenantID = ?
            """,
            (tenant_id,),
        )
        master.commit()

    except Exception:
        master.rollback()
        raise

    finally:
        master.close()


def _tenant_statistics(tenant: dict) -> dict:
    """Return aggregate counts only, never individual company records."""

    result = {
        "TenantID": tenant["TenantID"],
        "CompanyName": tenant["CompanyName"],
        "CompanyCode": tenant["CompanyCode"],
        "Industry": tenant["Industry"],
        "IsActive": bool(tenant["IsActive"]),
        "CreatedAt": tenant["CreatedAt"],
        "EmployeeCount": None,
        "ClientCount": None,
        "MissionCount": None,
        "DatabaseStatus": "unavailable",
    }

    try:
        db = connect_tenant(int(tenant["TenantID"]))

        try:
            identities = db.execute(
                "SELECT TenantID FROM Tenant"
            ).fetchall()

            if (
                len(identities) != 1
                or int(identities[0]["TenantID"]) != int(tenant["TenantID"])
            ):
                return result

            for table, key in (
                ("Employee", "EmployeeCount"),
                ("Client", "ClientCount"),
                ("Mission", "MissionCount"),
            ):
                result[key] = db.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]

            result["DatabaseStatus"] = "healthy"

        finally:
            db.close()

    except Exception:
        # Do not expose database errors or company records.
        pass

    return result


@router.post("/tenants")
def create_tenant(
    data: TenantCreate,
    user=Depends(current_super_admin),
):
    """Create a standalone or holding company and its initial administrator."""

    company_name = data.company_name.strip()
    company_code = _validate_company_code(data.company_code)
    company_type = data.company_type.strip().lower()
    industry = data.industry.strip()
    admin_username = data.admin_username.strip()
    normalized_username = admin_username.lower()

    if company_type not in {"standalone", "holding"}:
        raise HTTPException(
            status_code=400,
            detail="Company Type must be standalone or holding.",
        )

    if not company_name or not industry or not admin_username:
        raise HTTPException(
            status_code=400,
            detail="All company and administrator fields are required.",
        )

    tenant_id = None

    # Reserve the tenant ID and enforce global administrator username uniqueness.
    master = connect_master()
    try:
        master.execute("BEGIN IMMEDIATE")

        existing = master.execute(
            """
            SELECT 1 FROM EmployeeDirectory
            WHERE NormalizedUsername = ?
            """,
            (normalized_username,),
        ).fetchone()

        if existing:
            raise HTTPException(
                status_code=409,
                detail="This administrator username is already registered.",
            )

        tenant_id = int(master.execute(
            "SELECT COALESCE(MAX(TenantID), 0) + 1 FROM TenantDirectory"
        ).fetchone()[0])

        while tenant_db_path(tenant_id).exists():
            tenant_id += 1

        master.execute(
            """
            INSERT INTO TenantDirectory (
                TenantID, CompanyName, CompanyCode, Industry,
                IsActive, DatabaseFile
            )
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (
                tenant_id,
                company_name,
                company_code,
                industry,
                tenant_db_path(tenant_id).name,
            ),
        )
        master.commit()

    except HTTPException:
        master.rollback()
        raise
    except sqlite3.IntegrityError:
        master.rollback()
        raise HTTPException(
            status_code=409,
            detail="Company Code or company information conflicts with an existing record.",
        )
    except Exception:
        master.rollback()
        raise HTTPException(
            status_code=500,
            detail="Could not reserve the company account.",
        )
    finally:
        master.close()

    # Initialize the tenant and create its company and administrator.
    try:
        init_tenant_db(
            tenant_id=tenant_id,
            company_name=company_name,
            industry=industry,
        )

        db = connect_tenant(tenant_id)
        try:
            identities = db.execute(
                "SELECT TenantID FROM Tenant"
            ).fetchall()

            if (
                len(identities) != 1
                or int(identities[0]["TenantID"]) != tenant_id
            ):
                raise RuntimeError("Tenant database identity validation failed.")

            company_cursor = db.execute(
                """
                INSERT INTO Company (
                    TenantID, ParentCompanyID, CompanyName,
                    CompanyCode, CompanyType, IsActive
                )
                VALUES (?, NULL, ?, ?, ?, 1)
                """,
                (tenant_id, company_name, company_code, company_type),
            )
            company_id = int(company_cursor.lastrowid)

            employee_cursor = db.execute(
                """
                INSERT INTO Employee (
                    TenantID, EmployeeName, LoginCode, Username,
                    PasswordHash, IsActive, IsTeamLead,
                    Classification, CompanyID
                )
                VALUES (?, ?, ?, ?, ?, 1, 0, 'Administrator', ?)
                """,
                (
                    tenant_id,
                    f"{company_name} Admin",
                    admin_username,
                    admin_username,
                    hash_password(data.admin_password),
                    company_id,
                ),
            )
            employee_id = int(employee_cursor.lastrowid)

            role_code = (
                "standalone_company_admin"
                if company_type == "standalone"
                else "holding_administrator"
            )

            db.execute(
                """
                INSERT INTO CompanyRoleAssignment (
                    EmployeeID, CompanyID, RoleCode
                )
                VALUES (?, ?, ?)
                """,
                (employee_id, company_id, role_code),
            )

            # Holding administrators receive eligible subsidiary access,
            # not direct selectable access to the holding company.
            if company_type == "standalone":
                db.execute(
                    """
                    INSERT INTO EmployeeCompanyAccess (
                        EmployeeID, CompanyID, IsActive
                    )
                    VALUES (?, ?, 1)
                    """,
                    (employee_id, company_id),
                )

            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        # Register the login identity in the central directory.
        master = connect_master()
        try:
            master.execute("BEGIN IMMEDIATE")
            master.execute(
                """
                INSERT INTO EmployeeDirectory (
                    NormalizedUsername, TenantID, EmployeeID
                )
                VALUES (?, ?, ?)
                """,
                (normalized_username, tenant_id, employee_id),
            )
            master.commit()
        except Exception:
            master.rollback()
            raise
        finally:
            master.close()

        return {
            "ok": True,
            "tenant_id": tenant_id,
            "company_name": company_name,
            "company_code": company_code,
            "company_type": company_type,
            "message": "Company and administrator created successfully.",
        }

    except sqlite3.IntegrityError:
        _mark_tenant_inactive(tenant_id)
        raise HTTPException(
            status_code=409,
            detail=(
                "Company initialization encountered a constraint conflict. "
                "The tenant was marked inactive and its database preserved."
            ),
        )
    except Exception:
        _mark_tenant_inactive(tenant_id)
        raise HTTPException(
            status_code=500,
            detail=(
                "Company initialization failed. The tenant was marked inactive "
                "and its database preserved. Check application logs for details."
            ),
        )


@router.get("/tenants")
def list_tenants(user=Depends(current_super_admin)):
    """List company accounts and aggregate counts only."""

    master = connect_master()

    try:
        tenants = master.execute(
            """
            SELECT
                TenantID,
                CompanyName,
                CompanyCode,
                Industry,
                IsActive,
                CreatedAt
            FROM TenantDirectory
            ORDER BY TenantID
            """
        ).fetchall()

        results = [
            _tenant_statistics(dict(tenant))
            for tenant in tenants
        ]

        return {
            "tenants": results,
            "totals": {
                "Companies": len(results),
                "ActiveCompanies": sum(
                    t["IsActive"] for t in results
                ),
                "InactiveCompanies": sum(
                    not t["IsActive"] for t in results
                ),
                "Employees": sum(
                    t["EmployeeCount"] or 0 for t in results
                ),
                "Clients": sum(
                    t["ClientCount"] or 0 for t in results
                ),
                "Missions": sum(
                    t["MissionCount"] or 0 for t in results
                ),
            },
            "statistics_complete": all(
                t["DatabaseStatus"] == "healthy"
                for t in results
            ),
        }

    finally:
        master.close()


@router.put("/tenants/{tenant_id}")
def update_tenant(
    tenant_id: int,
    data: TenantUpdate,
    user=Depends(current_super_admin),
):
    """Update tenant directory and tenant identity atomically."""

    if tenant_id <= 0:
        raise HTTPException(400, "Invalid tenant ID.")

    if not any(
        value is not None
        for value in (
            data.company_name,
            data.company_code,
            data.industry,
            data.is_active,
            data.admin_username,
            data.admin_password,
        )
    ):
        raise HTTPException(400, "No changes were supplied.")

    if (data.admin_username is None) != (data.admin_password is None):
        raise HTTPException(
            400,
            "Provide both administrator username and password when changing administrator credentials.",
        )

    company_name = (
        data.company_name.strip()
        if data.company_name is not None
        else None
    )

    industry = (
        data.industry.strip()
        if data.industry is not None
        else None
    )

    company_code = (
        _validate_company_code(data.company_code)
        if data.company_code is not None
        else None
    )

    admin_username = (
        data.admin_username.strip()
        if data.admin_username is not None
        else None
    )
    normalized_username = admin_username.lower() if admin_username is not None else None

    if company_name == "":
        raise HTTPException(400, "Company name cannot be blank.")

    if industry == "":
        raise HTTPException(400, "Industry cannot be blank.")

    if admin_username == "":
        raise HTTPException(400, "Administrator username cannot be blank.")

    new_admin_hash = (
        hash_password(data.admin_password)
        if data.admin_password is not None
        else None
    )

    master = connect_master()

    try:
        existing = master.execute(
            """
            SELECT
                TenantID,
                CompanyName,
                CompanyCode,
                Industry,
                IsActive,
                DatabaseFile
            FROM TenantDirectory
            WHERE TenantID = ?
            """,
            (tenant_id,),
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Company not found.")

        old = dict(existing)

        new_name = company_name or old["CompanyName"]
        new_industry = industry or old["Industry"]
        new_code = company_code or old["CompanyCode"]

        new_active = (
            int(data.is_active)
            if data.is_active is not None
            else int(old["IsActive"])
        )

        expected_path = tenant_db_path(tenant_id)

        if old["DatabaseFile"] != expected_path.name:
            raise HTTPException(
                409,
                "Tenant database filename does not match its registered identity.",
            )

        if not expected_path.is_file():
            raise HTTPException(
                409,
                "Tenant database file is missing.",
            )

        # Attach the tenant database to the master connection.
        # Both databases can then participate in the same SQLite transaction.
        master.execute(
            "ATTACH DATABASE ? AS tenantdb",
            (str(expected_path.resolve()),),
        )

        try:
            master_mode = master.execute(
                "PRAGMA main.journal_mode"
            ).fetchone()[0].lower()

            tenant_mode = master.execute(
                "PRAGMA tenantdb.journal_mode"
            ).fetchone()[0].lower()

            allowed_modes = {"delete", "truncate", "persist"}

            if (
                master_mode not in allowed_modes
                or tenant_mode not in allowed_modes
            ):
                raise HTTPException(
                    409,
                    "Both databases must use a rollback-journal mode for an atomic tenant update.",
                )

            master.execute("BEGIN IMMEDIATE")

            identities = master.execute(
                """
                SELECT TenantID
                FROM tenantdb.Tenant
                """
            ).fetchall()

            if (
                len(identities) != 1
                or int(identities[0]["TenantID"]) != tenant_id
            ):
                raise HTTPException(
                    409,
                    "Tenant database identity mismatch.",
                )

            root_companies = master.execute(
                """
                SELECT CompanyID, CompanyType
                FROM tenantdb.Company
                WHERE TenantID = ? AND ParentCompanyID IS NULL
                """,
                (tenant_id,),
            ).fetchall()
            if len(root_companies) != 1:
                raise HTTPException(
                    409,
                    "Tenant must contain exactly one root company before it can be updated.",
                )
            root_company_id = int(root_companies[0]["CompanyID"])
            root_company_type = str(root_companies[0]["CompanyType"] or "").lower()
            if root_company_type not in {"standalone", "holding"}:
                raise HTTPException(409, "The tenant root company type is invalid.")

            # Keep the tenant identity and root company identity synchronized.
            master.execute(
                """
                UPDATE tenantdb.Tenant
                SET CompanyName = ?,
                    Industry = ?,
                    IsActive = ?
                WHERE TenantID = ?
                """,
                (
                    new_name,
                    new_industry,
                    new_active,
                    tenant_id,
                ),
            )

            # Keep the root company aligned with the central tenant directory.
            master.execute(
                """
                UPDATE tenantdb.Company
                SET CompanyName = ?, CompanyCode = ?, IsActive = ?
                WHERE CompanyID = ? AND TenantID = ? AND ParentCompanyID IS NULL
                """,
                (new_name, new_code, new_active, root_company_id, tenant_id),
            )

            # Update the first administrator, if credentials were supplied.
            if admin_username is not None:
                admin = master.execute(
                    """
                    SELECT EmployeeID, EmployeeName
                    FROM tenantdb.Employee
                    WHERE LOWER(Classification) = 'administrator'
                    ORDER BY EmployeeID
                    LIMIT 1
                    """
                ).fetchone()

                target_employee_id = int(admin["EmployeeID"]) if admin else None
                collision = master.execute(
                    """
                    SELECT TenantID, EmployeeID
                    FROM main.EmployeeDirectory
                    WHERE NormalizedUsername = ?
                    """,
                    (normalized_username,),
                ).fetchone()
                if collision and (
                    target_employee_id is None
                    or (int(collision["TenantID"]), int(collision["EmployeeID"]))
                    != (tenant_id, target_employee_id)
                ):
                    raise HTTPException(
                        409,
                        "This administrator username is already registered.",
                    )

                if admin:
                    employee_id = int(admin["EmployeeID"])
                    old_admin_name = f"{old['CompanyName']} Admin"
                    new_admin_name = (
                        f"{new_name} Admin"
                        if admin["EmployeeName"] == old_admin_name
                        else admin["EmployeeName"]
                    )

                    master.execute(
                        """
                        UPDATE tenantdb.Employee
                        SET Username = ?,
                            LoginCode = ?,
                            PasswordHash = ?,
                            EmployeeName = ?,
                            CompanyID = ?
                        WHERE EmployeeID = ? AND TenantID = ?
                        """,
                        (
                            admin_username,
                            admin_username,
                            new_admin_hash,
                            new_admin_name,
                            root_company_id,
                            employee_id,
                            tenant_id,
                        ),
                    )
                else:
                    cursor = master.execute(
                        """
                        INSERT INTO tenantdb.Employee (
                            TenantID,
                            EmployeeName,
                            LoginCode,
                            Username,
                            PasswordHash,
                            IsActive,
                            IsTeamLead,
                            Classification,
                            CompanyID
                        )
                        VALUES (?, ?, ?, ?, ?, 1, 0, 'Administrator', ?)
                        """,
                        (
                            tenant_id,
                            f"{new_name} Admin",
                            admin_username,
                            admin_username,
                            new_admin_hash,
                            root_company_id,
                        ),
                    )
                    employee_id = int(cursor.lastrowid)

                existing_role_row = master.execute(
                    """
                    SELECT RoleCode
                    FROM tenantdb.CompanyRoleAssignment
                    WHERE EmployeeID = ? AND CompanyID = ?
                    """,
                    (employee_id, root_company_id),
                ).fetchone()
                role_code = _root_admin_role(
                    root_company_type,
                    existing_role_row["RoleCode"] if existing_role_row else None,
                )
                master.execute(
                    """
                    INSERT INTO tenantdb.CompanyRoleAssignment
                        (EmployeeID, CompanyID, RoleCode)
                    VALUES (?, ?, ?)
                    ON CONFLICT(EmployeeID, CompanyID)
                    DO UPDATE SET RoleCode = excluded.RoleCode
                    """,
                    (employee_id, root_company_id, role_code),
                )

                if root_company_type == "standalone":
                    master.execute(
                        """
                        INSERT INTO tenantdb.EmployeeCompanyAccess
                            (EmployeeID, CompanyID, IsActive)
                        VALUES (?, ?, 1)
                        ON CONFLICT(EmployeeID, CompanyID)
                        DO UPDATE SET IsActive = 1
                        """,
                        (employee_id, root_company_id),
                    )
                else:
                    # Holding administrators enter subsidiaries explicitly;
                    # they must not receive direct operational access to the
                    # holding root company.
                    master.execute(
                        """
                        DELETE FROM tenantdb.EmployeeCompanyAccess
                        WHERE EmployeeID = ? AND CompanyID = ?
                        """,
                        (employee_id, root_company_id),
                    )

                master.execute(
                    """
                    INSERT INTO main.EmployeeDirectory
                        (NormalizedUsername, TenantID, EmployeeID)
                    VALUES (?, ?, ?)
                    ON CONFLICT(TenantID, EmployeeID)
                    DO UPDATE SET NormalizedUsername = excluded.NormalizedUsername
                    """,
                    (normalized_username, tenant_id, employee_id),
                )

            # Update the central directory in the same transaction.
            master.execute(
                """
                UPDATE main.TenantDirectory
                SET CompanyName = ?,
                    CompanyCode = ?,
                    Industry = ?,
                    IsActive = ?
                WHERE TenantID = ?
                """,
                (
                    new_name,
                    new_code,
                    new_industry,
                    new_active,
                    tenant_id,
                ),
            )
            if new_active == 0:
                master.execute(
                    """
                    DELETE FROM main.AuthSession
                    WHERE UserType = 'employee'
                      AND TenantID = ?
                    """,
                    (tenant_id,),
                )
            master.commit()

        except Exception:
            master.rollback()
            raise

        return {
            "ok": True,
            "tenant_id": tenant_id,
            "message": "Company information updated successfully.",
        }

    except sqlite3.IntegrityError:
        master.rollback()

        raise HTTPException(
            status_code=409,
            detail=(
                "Company Code or administrator username is already "
                "in use. No changes were committed."
            ),
        )

    except HTTPException:
        master.rollback()
        raise

    except Exception as exc:
        master.rollback()

        raise HTTPException(
            status_code=500,
            detail=f"Company update failed. No changes were committed: {exc}",
        )

    finally:
        master.close()


class TenantDelete(BaseModel):
    confirmation_company_code: str


@router.delete("/tenants/{tenant_id}")
def delete_tenant(
    tenant_id: int,
    data: TenantDelete,
    user=Depends(current_super_admin),
):
    """
    Permanently delete one tenant and its database.

    The tenant is deactivated and its employee sessions revoked first.
    The tenant database is identity-checked before its file is deleted.
    The master directory record is deleted only after the database file
    has been successfully removed.
    """

    if tenant_id <= 0:
        raise HTTPException(400, "Invalid tenant ID.")

    confirmation_code = data.confirmation_company_code.strip().upper()

    master = connect_master()

    try:
        existing = master.execute(
            """
            SELECT TenantID, CompanyName, CompanyCode,
                   DatabaseFile, IsActive
            FROM TenantDirectory
            WHERE TenantID = ?
            """,
            (tenant_id,),
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Company not found.")

        tenant = dict(existing)

        if confirmation_code != tenant["CompanyCode"].upper():
            raise HTTPException(
                400,
                "Company Code confirmation does not match. Nothing was deleted.",
            )

        expected_filename = f"tenant_{tenant_id}.db"

        if tenant["DatabaseFile"] != expected_filename:
            raise HTTPException(
                409,
                "Registered database filename does not match the tenant ID. "
                "Deletion was stopped.",
            )

        database_path = tenant_db_path(tenant_id).resolve()
        tenant_directory = TENANT_DB_DIR.resolve()

        if database_path.parent != tenant_directory:
            raise HTTPException(
                409,
                "Tenant database path is outside the configured tenant directory.",
            )

        if database_path.name != expected_filename:
            raise HTTPException(
                409,
                "Unexpected tenant database filename. Deletion was stopped.",
            )

        if not database_path.is_file():
            raise HTTPException(
                409,
                "Tenant database file is missing. The directory record was retained.",
            )

        # Stage 1: Disable the tenant and revoke only its employee sessions.
        # This prevents new authenticated access while deletion proceeds.
        try:
            master.execute("BEGIN IMMEDIATE")

            master.execute(
                """
                UPDATE TenantDirectory
                SET IsActive = 0
                WHERE TenantID = ?
                """,
                (tenant_id,),
            )

            master.execute(
                """
                DELETE FROM AuthSession
                WHERE UserType = 'employee'
                  AND TenantID = ?
                """,
                (tenant_id,),
            )

            master.commit()

        except Exception:
            master.rollback()
            raise

        # Stage 2: Verify the database identity before deleting its file.
        # connect_tenant opens only the registered tenant database.
        db = None

        try:
            db = connect_tenant(tenant_id)

            identities = db.execute(
                "SELECT TenantID FROM Tenant"
            ).fetchall()

            if (
                len(identities) != 1
                or int(identities[0]["TenantID"]) != tenant_id
            ):
                raise HTTPException(
                    409,
                    "Tenant database identity validation failed. "
                    "The database file was preserved and the tenant remains inactive.",
                )

        finally:
            if db is not None:
                db.close()

        # Stage 3: Delete only the verified tenant database file.
        # If Windows reports that the file is in use, retain the master
        # directory entry in its inactive state for inspection and retry.
        try:
            database_path.unlink()
        except OSError as exc:
            raise HTTPException(
                500,
                "The tenant has been deactivated, but its database file "
                "could not be deleted. The master directory record was "
                f"retained. Close any application using the file and retry. Details: {exc}",
            )

        if database_path.exists():
            raise HTTPException(
                500,
                "The tenant database file still exists. The tenant remains "
                "inactive and its master directory record was retained.",
            )

        # Stage 4: Remove dependent master records, then the directory row.
        # Super Admin accounts and Super Admin sessions are untouched.
        try:
            master.execute("BEGIN IMMEDIATE")

            master.execute(
                """
                DELETE FROM AuthSession
                WHERE UserType = 'employee'
                  AND TenantID = ?
                """,
                (tenant_id,),
            )

            master.execute(
                """
                DELETE FROM ImportLog
                WHERE TenantID = ?
                """,
                (tenant_id,),
            )

            # Remove this tenant's central employee username registrations
            # before deleting its TenantDirectory parent record.
            master.execute(
                """
                DELETE FROM EmployeeDirectory
                WHERE TenantID = ?
                """,
                (tenant_id,),
            )

            master.execute(
                """
                DELETE FROM TenantDirectory
                WHERE TenantID = ?
                """,
                (tenant_id,),
            )

            if master.execute(
                "SELECT changes()"
            ).fetchone()[0] != 1:
                raise RuntimeError(
                    "Expected exactly one tenant directory record to be deleted."
                )

            master.commit()

        except Exception as exc:
            master.rollback()

            raise HTTPException(
                500,
                "The tenant database file was deleted, but its master "
                "directory record could not be removed. The remaining "
                "inactive record has been retained for manual inspection. "
                f"Details: {exc}",
            )

        return {
            "ok": True,
            "tenant_id": tenant_id,
            "company_name": tenant["CompanyName"],
            "message": (
                "Company and tenant database permanently deleted successfully."
            ),
        }

    finally:
        master.close()
