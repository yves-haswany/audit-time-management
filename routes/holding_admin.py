from __future__ import annotations

import re
import sqlite3
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.database import connect_master, connect_tenant
from core.dependencies import current_holding_admin, current_user
from core.security import hash_password


router = APIRouter(tags=["holding-admin"])

HOLDING_ROLES = ("holding_managing_partner", "holding_administrator")
SUBSIDIARY_ROLES = ("employee", "subsidiary_administrator")


class SubsidiaryIn(BaseModel):
    CompanyName: str = Field(min_length=2, max_length=200)
    CompanyCode: str = Field(min_length=2, max_length=12)


class HoldingEmployeeIn(BaseModel):
    EmployeeName: str = Field(min_length=2, max_length=200)
    Username: str = Field(min_length=2, max_length=100)
    Password: str = Field(min_length=8)
    CompanyIDs: list[int] = Field(min_length=1)


class HoldingEmployeeUpdateIn(BaseModel):
    EmployeeName: str = Field(min_length=2, max_length=200)
    Username: str = Field(min_length=2, max_length=100)
    Password: Optional[str] = Field(default=None, min_length=8)


class EmployeeAccessIn(BaseModel):
    CompanyID: int = Field(gt=0)


class SubsidiaryRoleIn(BaseModel):
    RoleCode: str = "subsidiary_administrator"


class SharedClientIn(BaseModel):
    CustomerName: str = Field(min_length=1, max_length=250)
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


def _context(user):
    tenant_id = int(user["TenantID"])
    holding_id = int(user["HoldingCompanyID"])
    employee_id = int(user["EmployeeID"])
    return tenant_id, holding_id, employee_id


def _tenant_db(user):
    tenant_id, holding_id, employee_id = _context(user)
    db = connect_tenant(tenant_id)
    identity = db.execute(
        "SELECT TenantID FROM Tenant LIMIT 1"
    ).fetchone()

    if not identity or int(identity["TenantID"]) != tenant_id:
        db.close()
        raise HTTPException(409, "Tenant database identity mismatch.")

    holding = db.execute(
        """
        SELECT CompanyID, TenantID, CompanyName, CompanyCode,
               CompanyType, ParentCompanyID, IsActive
        FROM Company
        WHERE CompanyID = ? AND TenantID = ?
        """,
        (holding_id, tenant_id),
    ).fetchone()

    if (
        not holding
        or holding["CompanyType"] != "holding"
        or holding["ParentCompanyID"] is not None
        or not holding["IsActive"]
    ):
        db.close()
        raise HTTPException(403, "The holding company is no longer active.")

    role = db.execute(
        """
        SELECT RoleCode
        FROM CompanyRoleAssignment
        WHERE EmployeeID = ? AND CompanyID = ?
        """,
        (employee_id, holding_id),
    ).fetchone()

    if not role or role["RoleCode"] not in HOLDING_ROLES:
        db.close()
        raise HTTPException(403, "Holding administrator access is required.")

    return db


def _subsidiary(db, company_id, tenant_id, holding_id):
    row = db.execute(
        """
        SELECT CompanyID, CompanyName, CompanyCode, CompanyType,
               ParentCompanyID, IsActive
        FROM Company
        WHERE CompanyID = ?
          AND TenantID = ?
          AND ParentCompanyID = ?
          AND CompanyType = 'subsidiary'
          AND IsActive = 1
        """,
        (company_id, tenant_id, holding_id),
    ).fetchone()

    if not row:
        raise HTTPException(404, "Active subsidiary not found.")

    return row


def _employee_in_holding(db, employee_id, tenant_id, holding_id):
    """Require an employee to belong to this holding or one of its subsidiaries."""
    row = db.execute(
        """
        SELECT e.EmployeeID
        FROM Employee e
        WHERE e.EmployeeID = ?
          AND e.TenantID = ?
          AND (
                e.CompanyID = ?
                OR EXISTS (
                    SELECT 1
                    FROM EmployeeCompanyAccess a
                    JOIN Company c ON c.CompanyID = a.CompanyID
                    WHERE a.EmployeeID = e.EmployeeID
                      AND a.IsActive = 1
                      AND c.TenantID = ?
                      AND c.ParentCompanyID = ?
                      AND c.CompanyType = 'subsidiary'
                      AND c.IsActive = 1
                )
          )
        """,
        (employee_id, tenant_id, holding_id, tenant_id, holding_id),
    ).fetchone()

    if not row:
        raise HTTPException(404, "Employee is not part of this holding company.")

    return row


def _directory_insert(master, values):
    info = master.execute("PRAGMA table_info(EmployeeDirectory)").fetchall()
    if not info:
        raise HTTPException(500, "EmployeeDirectory table was not found.")

    available = {row["name"] for row in info}
    payload = {
        "TenantID": values["TenantID"],
        "EmployeeID": values["EmployeeID"],
        "NormalizedUsername": values["NormalizedUsername"],
        "Username": values["NormalizedUsername"],
    }

    columns = [name for name in payload if name in available]
    if not {"TenantID", "EmployeeID", "NormalizedUsername"}.issubset(columns):
        raise HTTPException(
            500,
            "EmployeeDirectory does not have the expected tenant, employee, and normalized-username columns.",
        )

    for row in info:
        name = row["name"]
        if (
            row["notnull"]
            and not row["pk"]
            and row["dflt_value"] is None
            and name not in columns
        ):
            raise HTTPException(
                500,
                f"EmployeeDirectory has an unsupported required column: {name}",
            )

    sql_columns = ", ".join(f'"{name}"' for name in columns)
    placeholders = ", ".join("?" for _ in columns)
    master.execute(
        f"INSERT INTO EmployeeDirectory ({sql_columns}) VALUES ({placeholders})",
        [payload[name] for name in columns],
    )


@router.get("/api/me/available-holdings")
def available_holdings(user=Depends(current_user)):
    """List only active holdings for which this employee has a holding role."""
    tenant_id = int(user["TenantID"])
    employee_id = int(user["EmployeeID"])
    db = connect_tenant(tenant_id)

    try:
        rows = db.execute(
            """
            SELECT c.CompanyID, c.CompanyName, c.CompanyCode, r.RoleCode
            FROM Company c
            JOIN CompanyRoleAssignment r
              ON r.CompanyID = c.CompanyID
            WHERE c.TenantID = ?
              AND c.CompanyType = 'holding'
              AND c.ParentCompanyID IS NULL
              AND c.IsActive = 1
              AND r.EmployeeID = ?
              AND r.RoleCode IN ('holding_managing_partner',
                                 'holding_administrator')
            ORDER BY c.CompanyName
            """,
            (tenant_id, employee_id),
        ).fetchall()
        return {"holdings": [dict(row) for row in rows]}
    finally:
        db.close()


@router.get("/api/me/holding")
def holding_context(user=Depends(current_holding_admin)):
    tenant_id, holding_id, employee_id = _context(user)
    db = _tenant_db(user)

    try:
        holding = db.execute(
            """
            SELECT CompanyID, CompanyName, CompanyCode
            FROM Company
            WHERE CompanyID = ? AND TenantID = ?
            """,
            (holding_id, tenant_id),
        ).fetchone()

        return {
            "UserType": "employee",
            "TenantID": tenant_id,
            "EmployeeID": employee_id,
            "EmployeeName": user.get("EmployeeName"),
            "HoldingCompanyID": holding_id,
            "HoldingCompanyName": holding["CompanyName"],
            "HoldingCompanyCode": holding["CompanyCode"],
            "HoldingCompanyRole": user.get("HoldingCompanyRole"),
            "ContextType": "holding_admin",
        }
    finally:
        db.close()


@router.get("/api/holding-admin/overview")
def holding_overview(user=Depends(current_holding_admin)):
    tenant_id, holding_id, employee_id = _context(user)
    db = _tenant_db(user)
    _ensure_holding_client_status(db)

    try:
        subsidiaries = db.execute(
            """
            SELECT CompanyID, CompanyName, CompanyCode, IsActive
            FROM Company
            WHERE TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
            ORDER BY CompanyName
            """,
            (tenant_id, holding_id),
        ).fetchall()

        employees = db.execute(
            """
            SELECT e.EmployeeID, e.EmployeeName, e.Username,
                   e.Classification, e.IsActive, e.CompanyID
            FROM Employee e
            WHERE e.TenantID = ?
              AND (
                    e.CompanyID = ?
                    OR EXISTS (
                        SELECT 1
                        FROM EmployeeCompanyAccess a
                        JOIN Company c ON c.CompanyID = a.CompanyID
                        WHERE a.EmployeeID = e.EmployeeID
                          AND a.IsActive = 1
                          AND c.TenantID = ?
                          AND c.ParentCompanyID = ?
                    )
              )
            ORDER BY e.EmployeeName
            """,
            (tenant_id, holding_id, tenant_id, holding_id),
        ).fetchall()

        clients = db.execute(
            """
            SELECT ClientID, CustomerName, Contact, Email, Phone,
                   City, Country, ClientType, IndustryID
            FROM Client
            WHERE TenantID = ?
              AND CompanyID IS NULL
            ORDER BY CustomerName
            """,
            (tenant_id,),
        ).fetchall()

        return {
            "subsidiaries": [dict(row) for row in subsidiaries],
            "employees": [dict(row) for row in employees],
            "clients": [dict(row) for row in clients],
        }
    finally:
        db.close()


@router.post("/api/holding-admin/subsidiaries")
def create_subsidiary(payload: SubsidiaryIn, user=Depends(current_holding_admin)):
    tenant_id, holding_id, employee_id = _context(user)
    name = payload.CompanyName.strip()
    code = payload.CompanyCode.strip().upper()

    if not re.fullmatch(r"[A-Z0-9_-]{2,12}", code):
        raise HTTPException(400, "Company Code must contain 2-12 letters, numbers, hyphens or underscores.")

    db = _tenant_db(user)
    try:
        cursor = db.execute(
            """
            INSERT INTO Company (
                TenantID, ParentCompanyID, CompanyName,
                CompanyCode, CompanyType, IsActive
            )
            VALUES (?, ?, ?, ?, 'subsidiary', 1)
            """,
            (tenant_id, holding_id, name, code),
        )
        db.commit()
        return {"ok": True, "CompanyID": cursor.lastrowid}
    except sqlite3.IntegrityError:
        db.rollback()
        raise HTTPException(409, "A company with that name or code already exists.")
    finally:
        db.close()


@router.get("/api/holding-admin/employees")
def list_holding_employees(user=Depends(current_holding_admin)):
    tenant_id, holding_id, employee_id = _context(user)
    db = _tenant_db(user)

    try:
        rows = db.execute(
            """
            SELECT e.EmployeeID, e.EmployeeName, e.Username,
                   e.Classification, e.IsActive, e.CompanyID,
                   GROUP_CONCAT(
                       CASE WHEN a.IsActive = 1 THEN c.CompanyName END,
                       ', '
                   ) AS Subsidiaries
            FROM Employee e
            LEFT JOIN EmployeeCompanyAccess a
              ON a.EmployeeID = e.EmployeeID
            LEFT JOIN Company c
              ON c.CompanyID = a.CompanyID
             AND c.TenantID = ?
             AND c.ParentCompanyID = ?
            WHERE e.TenantID = ?
              AND (
                    e.CompanyID = ?
                    OR EXISTS (
                        SELECT 1
                        FROM EmployeeCompanyAccess x
                        JOIN Company y ON y.CompanyID = x.CompanyID
                        WHERE x.EmployeeID = e.EmployeeID
                          AND x.IsActive = 1
                          AND y.ParentCompanyID = ?
                    )
              )
            GROUP BY e.EmployeeID
            ORDER BY e.EmployeeName
            """,
            (tenant_id, holding_id, tenant_id, holding_id, holding_id),
        ).fetchall()

        return {"employees": [dict(row) for row in rows]}
    finally:
        db.close()


@router.post("/api/holding-admin/employees")
def create_holding_employee(
    payload: HoldingEmployeeIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, employee_id = _context(user)
    username = payload.Username.strip().lower()
    employee_name = payload.EmployeeName.strip()
    company_ids = sorted(set(int(value) for value in payload.CompanyIDs))

    if not username or not employee_name:
        raise HTTPException(400, "Employee name and username are required.")

    db = _tenant_db(user)
    master = connect_master()
    new_employee_id = None

    try:
        for company_id in company_ids:
            _subsidiary(db, company_id, tenant_id, holding_id)

        if db.execute(
            "SELECT 1 FROM Employee WHERE LOWER(Username) = ?",
            (username,),
        ).fetchone():
            raise HTTPException(409, "That username is already in use.")

        if master.execute(
            "SELECT 1 FROM EmployeeDirectory WHERE NormalizedUsername = ?",
            (username,),
        ).fetchone():
            raise HTTPException(409, "That username is already registered.")

        employee_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(Employee)")
        }

        required = {
            "TenantID", "EmployeeName", "LoginCode",
            "Username", "PasswordHash", "CompanyID",
        }
        if not required.issubset(employee_columns):
            raise HTTPException(
                500,
                "Employee schema is missing required holding-company employee fields.",
            )

        cursor = db.execute(
            """
            INSERT INTO Employee (
                TenantID, EmployeeName, LoginCode, Username,
                PasswordHash, IsActive, IsTeamLead,
                Classification, CompanyID
            )
            VALUES (?, ?, ?, ?, ?, 1, 0, 'Member', ?)
            """,
            (
                tenant_id,
                employee_name,
                username,
                username,
                hash_password(payload.Password),
                holding_id,
            ),
        )
        new_employee_id = int(cursor.lastrowid)

        for company_id in company_ids:
            db.execute(
                """
                INSERT INTO EmployeeCompanyAccess (EmployeeID, CompanyID, IsActive)
                VALUES (?, ?, 1)
                """,
                (new_employee_id, company_id),
            )
            db.execute(
                """
                INSERT INTO CompanyRoleAssignment (EmployeeID, CompanyID, RoleCode)
                VALUES (?, ?, 'employee')
                """,
                (new_employee_id, company_id),
            )

        _directory_insert(
            master,
            {
                "TenantID": tenant_id,
                "EmployeeID": new_employee_id,
                "NormalizedUsername": username,
            },
        )

        db.commit()
        try:
            master.commit()
        except Exception:
            # Compensate if central registration fails after the tenant commit.
            db.execute("DELETE FROM CompanyRoleAssignment WHERE EmployeeID = ?", (new_employee_id,))
            db.execute("DELETE FROM EmployeeCompanyAccess WHERE EmployeeID = ?", (new_employee_id,))
            db.execute("DELETE FROM Employee WHERE EmployeeID = ?", (new_employee_id,))
            db.commit()
            raise

        return {"ok": True, "EmployeeID": new_employee_id}
    except HTTPException:
        db.rollback()
        master.rollback()
        raise
    except sqlite3.IntegrityError:
        db.rollback()
        master.rollback()
        raise HTTPException(409, "The employee, username, or company assignment conflicts with an existing record.")
    except Exception:
        db.rollback()
        master.rollback()
        raise
    finally:
        master.close()
        db.close()


@router.patch("/api/holding-admin/employees/{employee_id}")
def update_holding_employee(
    employee_id: int,
    payload: HoldingEmployeeUpdateIn,
    user=Depends(current_holding_admin),
):
    """Edit an employee profile without changing company access or roles."""
    tenant_id, holding_id, _admin_employee_id = _context(user)
    employee_name = payload.EmployeeName.strip()
    username = payload.Username.strip().lower()
    password = payload.Password

    if not employee_name or not username:
        raise HTTPException(400, "Employee name and username are required.")

    db = _tenant_db(user)
    master = connect_master()
    master_committed = False
    old_username = None
    username_changed = False

    def restore_directory_username():
        if master_committed and username_changed and old_username is not None:
            master.execute(
                """
                UPDATE EmployeeDirectory
                SET NormalizedUsername = ?
                WHERE TenantID = ? AND EmployeeID = ?
                """,
                (old_username, tenant_id, employee_id),
            )
            master.commit()

    try:
        _employee_in_holding(db, employee_id, tenant_id, holding_id)

        existing = db.execute(
            """
            SELECT EmployeeID, EmployeeName, Username, LoginCode, PasswordHash
            FROM Employee
            WHERE EmployeeID = ? AND TenantID = ?
            """,
            (employee_id, tenant_id),
        ).fetchone()

        if not existing:
            raise HTTPException(404, "Employee not found.")

        old_username = str(existing["Username"] or "").strip().lower()
        username_changed = username != old_username

        duplicate = db.execute(
            """
            SELECT 1
            FROM Employee
            WHERE TenantID = ?
              AND LOWER(Username) = ?
              AND EmployeeID <> ?
            """,
            (tenant_id, username, employee_id),
        ).fetchone()

        if duplicate:
            raise HTTPException(409, "That username is already in use.")

        if username_changed:
            directory_collision = master.execute(
                """
                SELECT 1
                FROM EmployeeDirectory
                WHERE NormalizedUsername = ?
                  AND NOT (TenantID = ? AND EmployeeID = ?)
                """,
                (username, tenant_id, employee_id),
            ).fetchone()

            if directory_collision:
                raise HTTPException(409, "That username is already registered.")

            directory_cursor = master.execute(
                """
                UPDATE EmployeeDirectory
                SET NormalizedUsername = ?
                WHERE TenantID = ? AND EmployeeID = ?
                """,
                (username, tenant_id, employee_id),
            )

            if directory_cursor.rowcount != 1:
                raise HTTPException(
                    409,
                    "The employee's central directory record could not be updated.",
                )

        if password is not None:
            db.execute(
                """
                UPDATE Employee
                SET EmployeeName = ?,
                    Username = ?,
                    LoginCode = ?,
                    PasswordHash = ?
                WHERE EmployeeID = ? AND TenantID = ?
                """,
                (
                    employee_name,
                    username,
                    username,
                    hash_password(password),
                    employee_id,
                    tenant_id,
                ),
            )
        else:
            db.execute(
                """
                UPDATE Employee
                SET EmployeeName = ?,
                    Username = ?,
                    LoginCode = ?
                WHERE EmployeeID = ? AND TenantID = ?
                """,
                (
                    employee_name,
                    username,
                    username,
                    employee_id,
                    tenant_id,
                ),
            )

        # Commit the directory first. If the tenant commit fails, restore it.
        master.commit()
        master_committed = True
        db.commit()

        return {"ok": True, "EmployeeID": employee_id}

    except HTTPException:
        db.rollback()
        master.rollback()
        raise
    except sqlite3.IntegrityError:
        db.rollback()
        master.rollback()
        try:
            restore_directory_username()
        except Exception:
            raise HTTPException(
                500,
                "The employee update failed and directory rollback needs attention.",
            )
        raise HTTPException(
            409,
            "The employee name or username conflicts with an existing record.",
        )
    except Exception:
        db.rollback()
        master.rollback()
        try:
            restore_directory_username()
        except Exception:
            raise HTTPException(
                500,
                "The employee update failed and directory rollback needs attention.",
            )
        raise
    finally:
        master.close()
        db.close()


@router.post("/api/holding-admin/employees/{employee_id}/access")
def grant_employee_access(
    employee_id: int,
    payload: EmployeeAccessIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, acting_employee_id = _context(user)
    db = _tenant_db(user)

    try:
        _subsidiary(db, payload.CompanyID, tenant_id, holding_id)

        _employee_in_holding(db, employee_id, tenant_id, holding_id)

        db.execute(
            """
            INSERT INTO EmployeeCompanyAccess (EmployeeID, CompanyID, IsActive)
            VALUES (?, ?, 1)
            ON CONFLICT(EmployeeID, CompanyID)
            DO UPDATE SET IsActive = 1
            """,
            (employee_id, payload.CompanyID),
        )
        db.execute(
            """
            INSERT OR IGNORE INTO CompanyRoleAssignment
                (EmployeeID, CompanyID, RoleCode)
            VALUES (?, ?, 'employee')
            """,
            (employee_id, payload.CompanyID),
        )
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.put("/api/holding-admin/employees/{employee_id}/subsidiaries/{company_id}/role")
def delegate_subsidiary_admin(
    employee_id: int,
    company_id: int,
    payload: SubsidiaryRoleIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, acting_employee_id = _context(user)

    if payload.RoleCode != "subsidiary_administrator":
        raise HTTPException(400, "Only subsidiary_administrator can be delegated here.")

    db = _tenant_db(user)
    try:
        _subsidiary(db, company_id, tenant_id, holding_id)

        employee = db.execute(
            """
            SELECT EmployeeID FROM Employee
            WHERE EmployeeID = ? AND TenantID = ?
            """,
            (employee_id, tenant_id),
        ).fetchone()

        access = db.execute(
            """
            SELECT IsActive FROM EmployeeCompanyAccess
            WHERE EmployeeID = ? AND CompanyID = ?
            """,
            (employee_id, company_id),
        ).fetchone()

        if not employee:
            raise HTTPException(404, "Employee not found in this tenant.")

        _employee_in_holding(db, employee_id, tenant_id, holding_id)

        if not access or not access["IsActive"]:
            raise HTTPException(409, "Assign the employee to this subsidiary before delegating administrator privileges.")

        db.execute(
            """
            INSERT INTO CompanyRoleAssignment (EmployeeID, CompanyID, RoleCode)
            VALUES (?, ?, 'subsidiary_administrator')
            ON CONFLICT(EmployeeID, CompanyID)
            DO UPDATE SET RoleCode = 'subsidiary_administrator'
            """,
            (employee_id, company_id),
        )
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.get("/api/holding-admin/clients")
def list_shared_clients(user=Depends(current_holding_admin)):
    tenant_id, holding_id, employee_id = _context(user)
    db = _tenant_db(user)
    _ensure_holding_client_status(db)

    try:
        rows = db.execute(
            """
            SELECT ClientID, CustomerName, IDHonorary, Contact, Email,
                   Phone, Phone2, Address, Building, Street, City,
                   Region, Country, Nationality, ClientType, TeamLeader,
                   IndustryID
            FROM Client
            WHERE TenantID = ?
              AND CompanyID IS NULL AND IsActive = 1
            ORDER BY CustomerName
            """,
            (tenant_id,),
        ).fetchall()

        return {"clients": [dict(row) for row in rows]}
    finally:
        db.close()


@router.post("/api/holding-admin/clients")
def create_shared_client(
    payload: SharedClientIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, employee_id = _context(user)
    db = _tenant_db(user)

    fields = [
        "CustomerName", "IDHonorary", "Contact", "Email", "Phone",
        "Phone2", "Address", "Building", "Street", "City", "Region",
        "Country", "Nationality", "ClientType", "TeamLeader", "IndustryID",
    ]

    values = {name: getattr(payload, name) for name in fields}
    values["CustomerName"] = values["CustomerName"].strip()

    try:
        if payload.IndustryID is not None:
            industry = db.execute(
                """
                SELECT IndustryID FROM Industry
                WHERE IndustryID = ?
                  AND TenantID = ?
                """,
                (payload.IndustryID, tenant_id),
            ).fetchone()
            if not industry:
                raise HTTPException(400, "The selected industry does not belong to this tenant.")

        # CompanyID is explicitly NULL: this client is shared across the tenant.
        columns = ["TenantID"] + fields + ["CompanyID"]
        placeholders = ", ".join("?" for _ in columns)
        sql_columns = ", ".join(f'"{name}"' for name in columns)

        cursor = db.execute(
            f"INSERT INTO Client ({sql_columns}) VALUES ({placeholders})",
            [tenant_id] + [values[name] for name in fields] + [None],
        )
        db.commit()
        return {"ok": True, "ClientID": cursor.lastrowid, "SharedAcrossTenant": True}
    finally:
        db.close()



# HOLDING_LIFECYCLE_PATCH_V1

class HoldingLifecycleIn(BaseModel):
    Action: str = Field(min_length=1, max_length=20)


class SubsidiaryUpdateIn(BaseModel):
    CompanyName: str = Field(min_length=2, max_length=200)
    CompanyCode: str = Field(min_length=2, max_length=12)


def _validate_lifecycle_action(action):
    action = str(action or "").strip().lower()
    if action not in ("deactivate", "activate", "delete"):
        raise HTTPException(
            400,
            "Action must be deactivate, activate, or delete."
        )
    return action


def _table_columns(db, table):
    return {
        row["name"]
        for row in db.execute(
            f'PRAGMA table_info("{table}")'
        ).fetchall()
    }



def _employee_delete_dependencies(db, employee_id):
    """Return every discoverable employee reference that blocks deletion."""
    removable_employee_tables = {
        "EmployeeCompanyAccess",
        "CompanyRoleAssignment",
        "CompanyTeamMember",
        "Token",
    }
    dependencies = []
    seen = set()

    tables = db.execute("""
        SELECT name FROM sqlite_master
        WHERE type='table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
    """).fetchall()

    for table_row in tables:
        table = table_row[0]
        quoted_table = '"' + table.replace('"', '""') + '"'
        columns = {
            row[1] for row in db.execute(
                f"PRAGMA table_info({quoted_table})"
            ).fetchall()
        }

        if table == "Employee":
            reference_columns = {
                column for column in (
                    "TeamLeaderEmployeeID",
                    "LeaderEmployeeID",
                ) if column in columns
            }
        else:
            reference_columns = {
                column for column in (
                    "EmployeeID",
                    "TeamLeaderEmployeeID",
                    "LeaderEmployeeID",
                ) if column in columns
            }

        # Also discover foreign-key columns with nonstandard names.
        for fk in db.execute(
            f"PRAGMA foreign_key_list({quoted_table})"
        ).fetchall():
            if str(fk[2]).lower() == "employee":
                reference_columns.add(fk[3])

        for column in sorted(reference_columns):
            if table in removable_employee_tables:
                continue
            if table == "Employee" and column == "EmployeeID":
                continue
            if column not in columns:
                continue

            key = (table, column)
            if key in seen:
                continue
            seen.add(key)

            quoted_column = '"' + column.replace('"', '""') + '"'
            count = db.execute(
                f"SELECT COUNT(*) FROM {quoted_table} "
                f"WHERE {quoted_column}=?",
                (employee_id,),
            ).fetchone()[0]

            if count:
                dependencies.append((f"{table}.{column}", int(count)))

    return dependencies



def _company_delete_dependencies(db, company_id):
    """Return company references that prevent permanent company deletion."""
    dependencies = []

    tables = db.execute("""
        SELECT name FROM sqlite_master
        WHERE type='table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
    """).fetchall()

    for table_row in tables:
        table = table_row[0]
        quoted_table = '"' + table.replace('"', '""') + '"'
        columns = {
            row[1] for row in db.execute(
                f"PRAGMA table_info({quoted_table})"
            ).fetchall()
        }

        if table == "Company":
            if "ParentCompanyID" in columns:
                count = db.execute(
                    f"SELECT COUNT(*) FROM {quoted_table} "
                    "WHERE ParentCompanyID=?",
                    (company_id,),
                ).fetchone()[0]
                if count:
                    dependencies.append(
                        ("Company.ParentCompanyID", count)
                    )
            continue

        for reference_column in ("CompanyID", "ParentCompanyID"):
            if reference_column in columns:
                count = db.execute(
                    f'SELECT COUNT(*) FROM {quoted_table} '
                    f'WHERE "{reference_column}"=?',
                    (company_id,),
                ).fetchone()[0]
                if count:
                    dependencies.append(
                        (f"{table}.{reference_column}", count)
                    )

    return dependencies



@router.post("/api/holding-admin/employees/{employee_id}/lifecycle")

def holding_employee_lifecycle(
    employee_id: int,
    payload: HoldingLifecycleIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, acting_employee_id = _context(user)
    action = _validate_lifecycle_action(payload.Action)

    if employee_id == acting_employee_id:
        raise HTTPException(
            403,
            "You cannot deactivate or permanently delete your own account."
        )

    db = _tenant_db(user)
    master_probe = None
    attached = False

    try:
        _employee_in_holding(db, employee_id, tenant_id, holding_id)

        employee = db.execute("""
            SELECT EmployeeID, IsActive
            FROM Employee
            WHERE EmployeeID = ? AND TenantID = ?
        """, (employee_id, tenant_id)).fetchone()

        if not employee:
            raise HTTPException(404, "Employee not found.")

        if action == "activate":
            db.execute("""
                UPDATE Employee
                SET IsActive = 1
                WHERE EmployeeID = ? AND TenantID = ?
            """, (employee_id, tenant_id))
            db.commit()
            return {"ok": True, "Action": action}

        holding_role = db.execute("""
            SELECT 1
            FROM CompanyRoleAssignment
            WHERE EmployeeID = ?
              AND CompanyID = ?
              AND RoleCode IN (
                  'holding_administrator',
                  'holding_managing_partner'
              )
        """, (employee_id, holding_id)).fetchone()

        if holding_role:
            remaining = db.execute("""
                SELECT COUNT(DISTINCT e.EmployeeID)
                FROM Employee e
                JOIN CompanyRoleAssignment r
                  ON r.EmployeeID = e.EmployeeID
                WHERE e.TenantID = ?
                  AND e.IsActive = 1
                  AND r.CompanyID = ?
                  AND r.RoleCode IN (
                      'holding_administrator',
                      'holding_managing_partner'
                  )
                  AND e.EmployeeID <> ?
            """, (tenant_id, holding_id, employee_id)).fetchone()[0]

            if int(remaining) == 0:
                raise HTTPException(
                    409,
                    "This is the last active holding administrator. "
                    "Assign another active holding administrator first."
                )

        if action == "deactivate":
            db.execute("""
                UPDATE Employee
                SET IsActive = 0
                WHERE EmployeeID = ? AND TenantID = ?
            """, (employee_id, tenant_id))

            token_table = db.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='Token'
            """).fetchone()
            if token_table:
                db.execute(
                    "DELETE FROM Token WHERE EmployeeID = ?",
                    (employee_id,)
                )

            db.commit()

            master = connect_master()
            try:
                master.execute("""
                    DELETE FROM AuthSession
                    WHERE TenantID = ? AND EmployeeID = ?
                """, (tenant_id, employee_id))
                master.commit()
            finally:
                master.close()

            return {"ok": True, "Action": action}

        # Obtain the actual master DB path, then close the probe connection.
        master_probe = connect_master()
        master_rows = master_probe.execute(
            "PRAGMA database_list"
        ).fetchall()
        master_path = next(
            (row[2] for row in master_rows
             if str(row[1]).lower() == "main" and row[2]),
            None,
        )
        master_probe.close()
        master_probe = None

        if not master_path:
            raise HTTPException(
                409,
                "The central database path could not be verified. "
                "Permanent deletion was not performed."
            )

        db.execute("ATTACH DATABASE ? AS masterdb", (master_path,))
        attached = True

        # Cross-database atomic commits require rollback-journal mode.
        tenant_mode = str(
            db.execute("PRAGMA main.journal_mode").fetchone()[0]
        ).lower()
        master_mode = str(
            db.execute("PRAGMA masterdb.journal_mode").fetchone()[0]
        ).lower()

        if tenant_mode != "delete" or master_mode != "delete":
            raise HTTPException(
                409,
                "Permanent deletion is disabled because both databases "
                "are not using SQLite DELETE journal mode."
            )

        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")

        dependencies = _employee_delete_dependencies(db, employee_id)
        if dependencies:
            detail = ", ".join(
                f"{name}: {count}" for name, count in dependencies
            )
            raise HTTPException(
                409,
                "Permanent deletion refused because records still depend "
                f"on this employee ({detail}). Deactivate the employee instead."
            )

        directory = db.execute("""
            SELECT NormalizedUsername, TenantID, EmployeeID, CreatedAt
            FROM masterdb.EmployeeDirectory
            WHERE TenantID = ? AND EmployeeID = ?
        """, (tenant_id, employee_id)).fetchone()

        if not directory:
            raise HTTPException(
                409,
                "The central employee directory record is missing. "
                "Permanent deletion was not performed."
            )

        # Remove only disposable access/role/session records.
        removable_tables = {
            row[0] for row in db.execute("""
                SELECT name FROM sqlite_master
                WHERE type='table'
            """).fetchall()
        }

        for table in (
            "EmployeeCompanyAccess",
            "CompanyRoleAssignment",
            "CompanyTeamMember",
            "Token",
        ):
            if table in removable_tables:
                db.execute(
                    f'DELETE FROM "{table}" WHERE EmployeeID = ?',
                    (employee_id,),
                )

        db.execute("""
            DELETE FROM Employee
            WHERE EmployeeID = ? AND TenantID = ?
        """, (employee_id, tenant_id))

        db.execute("""
            DELETE FROM masterdb.AuthSession
            WHERE TenantID = ? AND EmployeeID = ?
        """, (tenant_id, employee_id))
        db.execute("""
            DELETE FROM masterdb.EmployeeDirectory
            WHERE TenantID = ? AND EmployeeID = ?
        """, (tenant_id, employee_id))

        # One commit covers both attached database files.
        db.commit()

        return {"ok": True, "Action": action}

    except HTTPException:
        db.rollback()
        raise
    except sqlite3.IntegrityError:
        db.rollback()
        raise HTTPException(
            409,
            "Permanent deletion was blocked by a database dependency. "
            "No deletion was committed."
        )
    except Exception:
        db.rollback()
        raise
    finally:
        if master_probe is not None:
            master_probe.close()
        if attached:
            try:
                db.execute("DETACH DATABASE masterdb")
            except Exception:
                pass
        db.close()


@router.patch("/api/holding-admin/subsidiaries/{company_id}")
def update_holding_subsidiary(
    company_id: int,
    payload: SubsidiaryUpdateIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, _ = _context(user)
    name = payload.CompanyName.strip()
    code = payload.CompanyCode.strip().upper()

    if not re.fullmatch(r"[A-Z0-9_-]{2,12}", code):
        raise HTTPException(
            400,
            "Company Code must contain 2-12 letters, numbers, hyphens or underscores."
        )

    db = _tenant_db(user)
    try:
        company = db.execute("""
            SELECT CompanyID
            FROM Company
            WHERE CompanyID = ?
              AND TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
        """, (company_id, tenant_id, holding_id)).fetchone()

        if not company:
            raise HTTPException(404, "Subsidiary not found.")

        db.execute("""
            UPDATE Company
            SET CompanyName = ?, CompanyCode = ?
            WHERE CompanyID = ?
              AND TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
        """, (name, code, company_id, tenant_id, holding_id))

        db.commit()
        return {"ok": True, "CompanyID": company_id}

    except sqlite3.IntegrityError:
        db.rollback()
        raise HTTPException(409, "That subsidiary name or code is already in use.")
    finally:
        db.close()


@router.post("/api/holding-admin/subsidiaries/{company_id}/lifecycle")
def holding_subsidiary_lifecycle(
    company_id: int,
    payload: HoldingLifecycleIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, _ = _context(user)
    action = _validate_lifecycle_action(payload.Action)
    db = _tenant_db(user)

    try:
        company = db.execute("""
            SELECT CompanyID, IsActive
            FROM Company
            WHERE CompanyID = ?
              AND TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
        """, (company_id, tenant_id, holding_id)).fetchone()

        if not company:
            raise HTTPException(404, "Subsidiary not found.")

        if action == "activate" or action == "deactivate":
            db.execute("""
                UPDATE Company
                SET IsActive = ?
                WHERE CompanyID = ?
                  AND TenantID = ?
                  AND ParentCompanyID = ?
                  AND CompanyType = 'subsidiary'
            """, (
                1 if action == "activate" else 0,
                company_id, tenant_id, holding_id
            ))
            db.commit()
            return {"ok": True, "Action": action, "CompanyID": company_id}

        dependencies = _company_delete_dependencies(db, company_id)
        if dependencies:
            detail = ", ".join(
                f"{name}: {count}" for name, count in dependencies
            )
            raise HTTPException(
                409,
                "Permanent deletion refused because records still depend "
                f"on this subsidiary ({detail}). Deactivate it instead."
            )

        db.execute("""
            DELETE FROM Company
            WHERE CompanyID = ?
              AND TenantID = ?
              AND ParentCompanyID = ?
              AND CompanyType = 'subsidiary'
        """, (company_id, tenant_id, holding_id))
        db.commit()
        return {"ok": True, "Action": action, "CompanyID": company_id}

    except HTTPException:
        db.rollback()
        raise
    except sqlite3.IntegrityError:
        db.rollback()
        raise HTTPException(409, "Deletion was blocked by a database dependency.")
    finally:
        db.close()



# HOLDING_SHARED_CLIENT_LIFECYCLE_V1

def _ensure_holding_client_status(db):
    columns = _table_columns(db, "Client")
    if "IsActive" not in columns:
        db.execute("""
            ALTER TABLE Client
            ADD COLUMN IsActive INTEGER NOT NULL DEFAULT 1
            CHECK (IsActive IN (0, 1))
        """)
        db.commit()


@router.patch("/api/holding-admin/clients/{client_id}")
def update_holding_shared_client(
    client_id: int,
    payload: SharedClientIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, _ = _context(user)
    db = _tenant_db(user)

    try:
        _ensure_holding_client_status(db)

        client = db.execute("""
            SELECT ClientID
            FROM Client
            WHERE ClientID = ?
              AND TenantID = ?
              AND CompanyID IS NULL
        """, (client_id, tenant_id)).fetchone()

        if not client:
            raise HTTPException(404, "Shared client not found.")

        if payload.IndustryID is not None:
            industry = db.execute("""
                SELECT IndustryID
                FROM Industry
                WHERE IndustryID = ? AND TenantID = ?
            """, (payload.IndustryID, tenant_id)).fetchone()

            if not industry:
                raise HTTPException(400, "The selected industry is invalid.")

        values = payload.model_dump()
        values["CustomerName"] = values["CustomerName"].strip()

        fields = (
            "CustomerName", "IDHonorary", "Contact", "Email", "Phone",
            "Phone2", "Address", "Building", "Street", "City", "Region",
            "Country", "Nationality", "ClientType", "TeamLeader", "IndustryID"
        )

        assignments = ", ".join(f'"{field}" = ?' for field in fields)
        parameters = [values.get(field) for field in fields]
        parameters.extend([client_id, tenant_id])

        db.execute(
            f"""
            UPDATE Client
            SET {assignments}
            WHERE ClientID = ?
              AND TenantID = ?
              AND CompanyID IS NULL
            """,
            parameters,
        )
        db.commit()
        return {"ok": True, "ClientID": client_id}

    except HTTPException:
        db.rollback()
        raise
    except sqlite3.IntegrityError:
        db.rollback()
        raise HTTPException(409, "The shared client could not be updated.")
    finally:
        db.close()


@router.post("/api/holding-admin/clients/{client_id}/lifecycle")


def _shared_client_delete_dependencies(db, tenant_id, client):
    """Find relational and text-based history referencing a shared client."""
    dependencies = []
    seen = set()

    tables = db.execute("""
        SELECT name FROM sqlite_master
        WHERE type='table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
    """).fetchall()

    for table_row in tables:
        table = table_row[0]
        if table == "Client":
            continue

        quoted_table = '"' + table.replace('"', '""') + '"'
        columns = {
            row[1] for row in db.execute(
                f"PRAGMA table_info({quoted_table})"
            ).fetchall()
        }

        reference_columns = set()
        if "ClientID" in columns:
            reference_columns.add("ClientID")

        # Discover foreign keys that reference Client, even if their
        # source column is named CustomerID or another custom name.
        for fk in db.execute(
            f"PRAGMA foreign_key_list({quoted_table})"
        ).fetchall():
            if str(fk[2]).lower() == "client":
                reference_columns.add(fk[3])

        for column in sorted(reference_columns):
            if column not in columns:
                continue
            key = (table, column)
            if key in seen:
                continue
            seen.add(key)

            quoted_column = '"' + column.replace('"', '""') + '"'
            where = f"{quoted_column}=?"
            params = [client["ClientID"]]

            if "TenantID" in columns:
                where += " AND TenantID=?"
                params.append(tenant_id)

            count = db.execute(
                f"SELECT COUNT(*) FROM {quoted_table} WHERE {where}",
                tuple(params),
            ).fetchone()[0]

            if count:
                dependencies.append((f"{table}.{column}", int(count)))

    # Missions also store client identity as text, not necessarily as a FK.
    mission_exists = db.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='Mission'
    """).fetchone()

    if not mission_exists:
        raise HTTPException(
            409,
            "Permanent deletion refused because mission history "
            "could not be checked."
        )

    mission_columns = {
        row[1] for row in db.execute(
            'PRAGMA table_info("Mission")'
        ).fetchall()
    }
    if "TenantID" not in mission_columns or "CustomerName" not in mission_columns:
        raise HTTPException(
            409,
            "Permanent deletion refused because the mission history "
            "schema could not be verified."
        )

    identity_conditions = ["CustomerName = ?"]
    identity_params = [client["CustomerName"]]

    if "IDHonorary" in mission_columns and client["IDHonorary"]:
        identity_conditions.append(
            "TRIM(COALESCE(IDHonorary, '')) = TRIM(?)"
        )
        identity_params.append(client["IDHonorary"])

    mission_count = db.execute(
        "SELECT COUNT(*) FROM Mission WHERE TenantID = ? AND (" +
        " OR ".join(identity_conditions) + ")",
        (tenant_id, *identity_params),
    ).fetchone()[0]

    if mission_count:
        dependencies.append(("Mission client identity", int(mission_count)))

    return dependencies


def holding_shared_client_lifecycle(
    client_id: int,
    payload: HoldingLifecycleIn,
    user=Depends(current_holding_admin),
):
    tenant_id, holding_id, _ = _context(user)
    action = _validate_lifecycle_action(payload.Action)
    db = _tenant_db(user)

    try:
        _ensure_holding_client_status(db)

        client = db.execute("""
            SELECT ClientID, CustomerName, IDHonorary, IsActive
            FROM Client
            WHERE ClientID = ?
              AND TenantID = ?
              AND CompanyID IS NULL
        """, (client_id, tenant_id)).fetchone()

        if not client:
            raise HTTPException(404, "Shared client not found.")

        if action in ("activate", "deactivate"):
            db.execute("""
                UPDATE Client
                SET IsActive = ?
                WHERE ClientID = ?
                  AND TenantID = ?
                  AND CompanyID IS NULL
            """, (
                1 if action == "activate" else 0,
                client_id,
                tenant_id,
            ))
            db.commit()
            return {
                "ok": True,
                "Action": action,
                "ClientID": client_id,
            }

        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")

        dependencies = _shared_client_delete_dependencies(
            db, tenant_id, client
        )
        if dependencies:
            detail = ", ".join(
                f"{name}: {count}" for name, count in dependencies
            )
            mission_reference = any(
                name == "Mission client identity"
                for name, count in dependencies
            )
            reason = (
                "mission record(s) and other records"
                if mission_reference
                else "records"
            )
            raise HTTPException(
                409,
                "Permanent deletion refused because this shared client "
                f"is referenced by {reason} ({detail}). "
                "Deactivate it instead."
            )

        db.execute("""
            DELETE FROM Client
            WHERE ClientID = ?
              AND TenantID = ?
              AND CompanyID IS NULL
        """, (client_id, tenant_id))
        db.commit()

        return {
            "ok": True,
            "Action": action,
            "ClientID": client_id,
        }

    except HTTPException:
        db.rollback()
        raise
    except sqlite3.IntegrityError:
        db.rollback()
        raise HTTPException(
            409,
            "Permanent deletion was blocked by a database dependency. "
            "No deletion was committed."
        )
    finally:
        db.close()
