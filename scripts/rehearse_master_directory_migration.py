from pathlib import Path
from datetime import datetime
import shutil
import sqlite3
import sys
import json

ROOT = Path(r"C:\audit-time-management")
BACKUP = ROOT / "_root_migration_preparation" / "20261202_102651"
PREP = ROOT / "_root_migration_preparation"

SOURCE_MASTER = BACKUP / "db" / "master.db"
SOURCE_TENANT = BACKUP / "db" / "tenants" / "tenant_1.db"

STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
WORK = PREP / f"master_directory_rehearsal_{STAMP}"
DB_DIR = WORK / "db"
TENANT_DIR = DB_DIR / "tenants"

master_path = DB_DIR / "master.db"
tenant_path = TENANT_DIR / "tenant_1.db"
report_path = WORK / "master_rehearsal_report.json"

for source in (SOURCE_MASTER, SOURCE_TENANT):
    if not source.is_file():
        raise SystemExit(f"Required verified backup is missing: {source}")

if WORK.exists():
    raise SystemExit(f"Refusing to reuse existing rehearsal directory: {WORK}")

TENANT_DIR.mkdir(parents=True)
shutil.copy2(SOURCE_MASTER, master_path)
shutil.copy2(SOURCE_TENANT, tenant_path)

def connect_readonly(path):
    return sqlite3.connect(
        f"file:{path.resolve().as_posix()}?mode=ro",
        uri=True
    )

def table_names(conn):
    return [
        row[0] for row in conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type='table'
              AND name NOT LIKE 'sqlite_%'
            ORDER BY name
        """)
    ]

def snapshot_tables(conn):
    result = {}
    for table in table_names(conn):
        columns = [
            row[1] for row in
            conn.execute(f'PRAGMA table_info("{table}")')
        ]
        rows = conn.execute(
            f'SELECT * FROM "{table}"'
        ).fetchall()
        result[table] = {
            "columns": columns,
            "rows": sorted([tuple(row) for row in rows], key=repr),
        }
    return result

# Capture original master records before schema migration.
with connect_readonly(master_path) as conn:
    before = snapshot_tables(conn)

# Read and validate FMO employee identities from the copied tenant.
with connect_readonly(tenant_path) as conn:
    tenant_rows = conn.execute("""
        SELECT EmployeeID, TenantID, Username, IsActive
        FROM Employee
        ORDER BY EmployeeID
    """).fetchall()

    tenant_identity = conn.execute("""
        SELECT TenantID, CompanyName, Industry, IsActive
        FROM Tenant
    """).fetchall()

if len(tenant_identity) != 1:
    raise SystemExit(
        f"Expected exactly one FMO Tenant identity; found {len(tenant_identity)}"
    )

if tuple(tenant_identity[0]) != (
    1, "Fiduciaire du Moyen Orient", "Auditing", 1
):
    raise SystemExit(
        f"Unexpected FMO tenant identity: {tenant_identity[0]}"
    )

if not tenant_rows:
    raise SystemExit("FMO employee table is empty; aborting.")

directory_rows = []
seen_usernames = {}

for employee_id, tenant_id, username, is_active in tenant_rows:
    normalized = (username or "").strip().lower()

    if tenant_id != 1:
        raise SystemExit(
            f"Employee {employee_id} has unexpected TenantID {tenant_id}"
        )

    if not normalized:
        raise SystemExit(
            f"Employee {employee_id} has a blank username; aborting."
        )

    if normalized in seen_usernames:
        raise SystemExit(
            f"Duplicate normalized username {normalized!r}: "
            f"employees {seen_usernames[normalized]} and {employee_id}"
        )

    seen_usernames[normalized] = employee_id
    directory_rows.append((normalized, 1, employee_id))

# Redirect BOTH modules: config owns tenant_db_path(), while database
# holds the imported master path used by its connection functions.
sys.path.insert(0, str(ROOT))
import config
import core.database as database

config.DB_DIR = DB_DIR
config.TENANT_DB_DIR = TENANT_DIR
config.MASTER_DB_PATH = master_path

database.DB_DIR = DB_DIR
database.TENANT_DB_DIR = TENANT_DIR
database.MASTER_DB_PATH = master_path

actual_master = Path(database.MASTER_DB_PATH).resolve()
actual_tenant = Path(database.tenant_db_path(1)).resolve()

if actual_master != master_path.resolve():
    raise SystemExit(
        f"ABORT: master path mismatch: {actual_master}"
    )

if actual_tenant != tenant_path.resolve():
    raise SystemExit(
        f"ABORT: tenant path mismatch: {actual_tenant}"
    )

print("Isolated master rehearsal paths verified:")
print("  Master:", actual_master)
print("  Tenant:", actual_tenant)
print("  FMO employees:", len(directory_rows))

print("\nInitializing copied master database...")
database.init_master_db()

master = database.connect_master()
try:
    # Verify the copied master still identifies the expected FMO tenant.
    tenant_record = master.execute("""
        SELECT TenantID, CompanyName, CompanyCode, Industry,
               IsActive, DatabaseFile
        FROM TenantDirectory
        WHERE TenantID = 1
    """).fetchone()

    if not tenant_record:
        raise RuntimeError("FMO TenantDirectory record is missing.")

    expected_tenant = (
        1, "Fiduciaire du Moyen Orient", "FMO",
        "Auditing", 1, "tenant_1.db"
    )

    if tuple(tenant_record) != expected_tenant:
        raise RuntimeError(
            f"Unexpected FMO master directory record: {tuple(tenant_record)}"
        )

    # Existing directory mappings must not be overwritten or silently merged.
    existing_table = master.execute("""
        SELECT name FROM sqlite_master
        WHERE type='table' AND name='EmployeeDirectory'
    """).fetchone()

    if not existing_table:
        raise RuntimeError("init_master_db did not create EmployeeDirectory.")

    existing_count = master.execute(
        "SELECT COUNT(*) FROM EmployeeDirectory"
    ).fetchone()[0]

    if existing_count != 0:
        raise RuntimeError(
            "Expected an empty EmployeeDirectory in the original master "
            f"backup; found {existing_count} rows."
        )

    master.execute("BEGIN IMMEDIATE")

    master.executemany("""
        INSERT INTO EmployeeDirectory (
            NormalizedUsername, TenantID, EmployeeID
        )
        VALUES (?, ?, ?)
    """, directory_rows)

    master.commit()

    actual_rows = master.execute("""
        SELECT NormalizedUsername, TenantID, EmployeeID
        FROM EmployeeDirectory
        ORDER BY EmployeeID
    """).fetchall()

    expected_rows = sorted(directory_rows, key=lambda row: row[2])

    if sorted([tuple(row) for row in actual_rows], key=lambda row: row[2]) != expected_rows:
        raise RuntimeError("EmployeeDirectory mappings do not match FMO employees.")

    # Verify the exact lookup used by authentication resolves every employee.
    auth_rows = master.execute("""
        SELECT d.NormalizedUsername, d.TenantID, d.EmployeeID,
               t.CompanyCode, t.IsActive
        FROM EmployeeDirectory d
        JOIN TenantDirectory t ON t.TenantID = d.TenantID
        WHERE d.TenantID = 1
        ORDER BY d.EmployeeID
    """).fetchall()

    if len(auth_rows) != len(directory_rows):
        raise RuntimeError(
            f"Authentication lookup returned {len(auth_rows)} rows; "
            f"expected {len(directory_rows)}."
        )

    if any(row[3] != "FMO" or row[4] != 1 for row in auth_rows):
        raise RuntimeError("Authentication lookup returned an invalid tenant.")

    fk_errors = [
        tuple(row) for row in
        master.execute("PRAGMA foreign_key_check").fetchall()
    ]

    integrity = master.execute(
        "PRAGMA integrity_check"
    ).fetchone()[0]

    if fk_errors:
        raise RuntimeError(f"Master foreign-key errors: {fk_errors}")

    if integrity != "ok":
        raise RuntimeError(f"Master integrity check failed: {integrity}")

finally:
    master.close()

# Confirm every pre-existing master table retains all original columns
# and records. New AuthSession columns are allowed; old values must match.
with connect_readonly(master_path) as conn:
    after = snapshot_tables(conn)

for table, old in before.items():
    if table not in after:
        raise RuntimeError(f"Existing master table disappeared: {table}")

    current = after[table]
    old_columns = old["columns"]

    if not set(old_columns).issubset(set(current["columns"])):
        raise RuntimeError(
            f"Existing columns disappeared from master table {table}"
        )

    positions = [current["columns"].index(column) for column in old_columns]
    projected = [
        tuple(row[index] for index in positions)
        for row in current["rows"]
    ]

    if sorted(projected, key=repr) != old["rows"]:
        raise RuntimeError(
            f"Existing master records changed in table {table}"
        )

report = {
    "result": "PASS",
    "rehearsal_directory": str(WORK),
    "source_backup": str(BACKUP),
    "fmo_employee_count": len(directory_rows),
    "employee_directory_count": len(actual_rows),
    "authentication_lookup_count": len(auth_rows),
    "existing_master_tables_preserved": sorted(before.keys()),
    "existing_master_records_preserved": True,
    "master_integrity": integrity,
    "master_foreign_key_errors": fk_errors,
    "live_root_databases_opened": False,
    "live_root_databases_modified": False,
}

report_path.write_text(
    json.dumps(report, indent=2),
    encoding="utf-8"
)

print("\nRESULT: PASS")
print("FMO directory mappings registered:", len(actual_rows))
print("Authentication lookups verified:", len(auth_rows))
print("Existing master records preserved.")
print("Master integrity:", integrity)
print("Foreign-key errors:", len(fk_errors))
print("REPORT:", report_path)
