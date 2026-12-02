from pathlib import Path
from datetime import datetime
import hashlib
import json
import shutil
import sqlite3
import sys
import traceback

ROOT = Path(r"C:\audit-time-management")
BACKUP = ROOT / "_root_migration_preparation" / "20261202_102651"
SOURCE_MASTER = BACKUP / "db" / "master.db"
SOURCE_TENANT = BACKUP / "db" / "tenants" / "tenant_1.db"

STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
WORK = ROOT / "_root_migration_preparation" / f"fmo_rehearsal_{STAMP}"
DB_DIR = WORK / "db"
TENANT_DIR = DB_DIR / "tenants"
REPORT = WORK / "rehearsal_report.json"

PROTECTED = (
    "Tenant", "Employee", "Client", "Mission", "MissionTask",
    "WorkSession", "Service", "SectionCatalog", "Industry",
)

def ro(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn

def snapshot(path):
    conn = ro(path)
    result = {}
    try:
        names = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for table in names:
            q = '"' + table.replace('"', '""') + '"'
            columns = [
                row["name"] for row in conn.execute(f"PRAGMA table_info({q})")
            ]
            count = conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]
            result[table] = {"columns": columns, "row_count": count}
        return result
    finally:
        conn.close()

def protected_hash(path, table, original_columns):
    conn = ro(path)
    try:
        q = '"' + table.replace('"', '""') + '"'
        columns = [c for c in original_columns if c != "CompanyID"]
        if not columns:
            return hashlib.sha256(b"").hexdigest()
        selected = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)
        rows = [tuple(r) for r in conn.execute(f"SELECT {selected} FROM {q}")]
        rows.sort(key=repr)
        return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()
    finally:
        conn.close()

def main():
    if not SOURCE_MASTER.is_file() or not SOURCE_TENANT.is_file():
        raise FileNotFoundError(
            "The verified backup master.db or tenants/tenant_1.db is missing."
        )

    WORK.mkdir(parents=True, exist_ok=False)
    TENANT_DIR.mkdir(parents=True)
    shutil.copy2(SOURCE_MASTER, DB_DIR / "master.db")
    shutil.copy2(SOURCE_TENANT, TENANT_DIR / "tenant_1.db")

    master_path = DB_DIR / "master.db"
    tenant_path = TENANT_DIR / "tenant_1.db"

    before = snapshot(tenant_path)
    before_hashes = {
        table: protected_hash(tenant_path, table, before[table]["columns"])
        for table in PROTECTED if table in before
    }

    sys.path.insert(0, str(ROOT))
    import config
    import core.database as database

    # Redirect the config module that owns tenant_db_path().
    config.DB_DIR = DB_DIR
    config.TENANT_DB_DIR = TENANT_DIR
    config.MASTER_DB_PATH = master_path

    # Redirect core.database references.
    database.DB_DIR = DB_DIR
    database.TENANT_DB_DIR = TENANT_DIR
    database.MASTER_DB_PATH = master_path

    # Fail closed before either database initializer runs.
    actual_tenant = Path(database.tenant_db_path(1)).resolve()
    expected_tenant = tenant_path.resolve()

    if actual_tenant != expected_tenant:
        raise RuntimeError(
            f"ABORT: tenant path mismatch. "
            f"Expected {expected_tenant}; got {actual_tenant}"
        )

    if Path(database.MASTER_DB_PATH).resolve() != master_path.resolve():
        raise RuntimeError("ABORT: master path mismatch")

    print("Rehearsal paths verified:")
    print("  Master:", database.MASTER_DB_PATH)
    print("  Tenant:", actual_tenant)
    database.TENANT_DB_DIR = TENANT_DIR
    database.MASTER_DB_PATH = master_path

    print("Rehearsal copy:", WORK)
    print("Initializing copied master database...")
    database.init_master_db()

    print("Migrating copied FMO tenant database...")
    database.init_tenant_db(tenant_id=1)

    after = snapshot(tenant_path)
    errors = []

    for table in PROTECTED:
        if table not in before:
            continue
        if table not in after:
            errors.append(f"{table}: table missing after migration")
            continue
        if before[table]["row_count"] != after[table]["row_count"]:
            errors.append(
                f"{table}: row count changed from "
                f"{before[table]['row_count']} to {after[table]['row_count']}"
            )
        current_columns = set(after[table]["columns"])
        if not set(before[table]["columns"]).issubset(current_columns):
            errors.append(f"{table}: one or more original columns disappeared")
            continue
        current_hash = protected_hash(
            tenant_path, table, before[table]["columns"]
        )
        if current_hash != before_hashes[table]:
            errors.append(
                f"{table}: original values/IDs/relationships changed "
                "(CompanyID backfill excluded)"
            )

    conn = ro(tenant_path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check")]
        if integrity != "ok":
            errors.append(f"integrity_check: {integrity}")
        if fk_errors:
            errors.append(f"foreign_key_check: {fk_errors[:10]}")

        company_rows = [
            dict(r) for r in conn.execute(
                """
                SELECT CompanyID, TenantID, ParentCompanyID,
                       CompanyName, CompanyCode, CompanyType, IsActive
                FROM Company ORDER BY CompanyID
                """
            )
        ]
        if len(company_rows) != 1:
            errors.append(f"Expected one FMO Company row; found {len(company_rows)}")
            company_id = None
        else:
            company = company_rows[0]
            company_id = company["CompanyID"]
            expected = (
                company["TenantID"] == 1
                and company["ParentCompanyID"] is None
                and company["CompanyName"] == "Fiduciaire du Moyen Orient"
                and company["CompanyCode"] == "FMO"
                and company["CompanyType"] == "standalone"
                and company["IsActive"] == 1
            )
            if not expected:
                errors.append(f"Unexpected FMO Company row: {company}")

        if company_id is not None:
            active_count = conn.execute(
                "SELECT COUNT(*) FROM Employee WHERE IsActive=1"
            ).fetchone()[0]
            access_count = conn.execute(
                """
                SELECT COUNT(*) FROM EmployeeCompanyAccess
                WHERE CompanyID=? AND IsActive=1
                """, (company_id,)
            ).fetchone()[0]
            if active_count != access_count:
                errors.append(
                    f"Active employee access mismatch: {access_count}/{active_count}"
                )

            role_counts = {
                r["RoleCode"]: r["n"]
                for r in conn.execute(
                    """
                    SELECT RoleCode, COUNT(*) AS n
                    FROM CompanyRoleAssignment
                    WHERE CompanyID=?
                    GROUP BY RoleCode
                    """, (company_id,)
                )
            }
            expected_admins = conn.execute(
                """
                SELECT COUNT(*) FROM Employee
                WHERE IsActive=1
                  AND LOWER(TRIM(COALESCE(Classification,'')))='administrator'
                """
            ).fetchone()[0]
            expected_partners = conn.execute(
                """
                SELECT COUNT(*) FROM Employee
                WHERE IsActive=1
                  AND LOWER(TRIM(COALESCE(Classification,'')))='managing partner'
                """
            ).fetchone()[0]

            if role_counts.get("standalone_company_admin", 0) < expected_admins:
                errors.append("Administrator role mapping is incomplete.")
            if role_counts.get("standalone_company_managing_partner", 0) < expected_partners:
                errors.append("Managing Partner role mapping is incomplete.")

        expected_triggers = {
            "trg_company_scope_mission_validate",
            "trg_company_scope_mission_insert",
            "trg_company_scope_task_validate",
            "trg_company_scope_task_insert",
            "trg_company_scope_session_validate",
            "trg_company_scope_session_insert",
        }
        actual_triggers = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        missing = sorted(expected_triggers - actual_triggers)
        if missing:
            errors.append(f"Missing company-scope triggers: {missing}")

        # Confirm scoped ownership for the legacy FMO business tables.
        for table in (
            "Employee", "Client", "Service", "SectionCatalog",
            "Mission", "MissionTask", "WorkSession",
        ):
            if table not in after:
                continue
            if "CompanyID" not in after[table]["columns"]:
                errors.append(f"{table}: CompanyID column missing")
                continue
            nulls = conn.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE CompanyID IS NULL'
            ).fetchone()[0]
            if nulls:
                errors.append(f"{table}: {nulls} rows have NULL CompanyID")

    finally:
        conn.close()

    report = {
        "result": "PASS" if not errors else "FAIL",
        "rehearsal_directory": str(WORK),
        "source_backup": str(BACKUP),
        "before": before,
        "after": after,
        "errors": errors,
    }
    REPORT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    print("\nRESULT:", report["result"])
    print("REPORT:", REPORT)
    for error in errors:
        print("FAIL:", error)

    if errors:
        raise SystemExit(1)

    print("Original protected record values and row counts preserved.")
    print("FMO root company, employee roles/access, ownership, triggers,")
    print("SQLite integrity and foreign-key checks passed.")
    print("Live root databases were not opened or modified.")

try:
    main()
except Exception:
    traceback.print_exc()
    raise
