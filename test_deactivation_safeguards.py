import hashlib
import sqlite3
from pathlib import Path
from datetime import datetime

DB = Path(
    r"C:\audit-time-management\implementation\working\phase1c_tenant_1_integrity_test.db"
)
EXPECTED_HASH = "CECC7C558D78DA94A3C1E3418C7D460033FA07C7AF672681828DB27F51C40438"

def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().upper()

if not DB.exists() or sha256(DB) != EXPECTED_HASH:
    raise SystemExit("ABORTED: test database does not match the verified installed state.")

con = sqlite3.connect(DB)
passed = 0
failed = 0

def expect_rejected(label, sql, params):
    global passed, failed
    try:
        con.execute(sql, params)
        print("FAIL:", label, "— operation was unexpectedly allowed")
        failed += 1
    except sqlite3.IntegrityError:
        print("PASS:", label)
        passed += 1

def expect_allowed(label, sql, params):
    global passed, failed
    try:
        con.execute(sql, params)
        print("PASS:", label)
        passed += 1
    except sqlite3.IntegrityError as exc:
        print("FAIL:", label, "—", str(exc))
        failed += 1

try:
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("BEGIN IMMEDIATE")

    employee = con.execute("""
        SELECT EmployeeID, TenantID, IsActive
        FROM Employee WHERE EmployeeID = 34
    """).fetchone()

    company = con.execute("""
        SELECT CompanyID, TenantID, IsActive, CompanyType
        FROM Company WHERE CompanyID = 1
    """).fetchone()

    access = con.execute("""
        SELECT IsActive
        FROM EmployeeCompanyAccess
        WHERE EmployeeID = 34 AND CompanyID = 1
    """).fetchone()

    mission = con.execute("""
        SELECT MissionID, TenantID, CompanyID
        FROM Mission WHERE MissionID = 4
    """).fetchone()

    active_sessions = con.execute("""
        SELECT COUNT(*) FROM WorkSession WHERE LogoutTime IS NULL
    """).fetchone()[0]

    if not employee or employee[2] != 1:
        raise RuntimeError("Employee 34 is missing or inactive.")
    if not company or company[2] != 1 or company[3] == "holding":
        raise RuntimeError("FMO company is missing, inactive, or invalid.")
    if not access or access[0] != 1:
        raise RuntimeError("Employee 34 does not have active FMO access.")
    if not mission or mission[1] != 1 or mission[2] != 1:
        raise RuntimeError("Mission 4 is not a valid FMO mission.")
    if active_sessions:
        raise RuntimeError("An active session already exists; refusing to create a test session.")

    now = datetime.now().astimezone().isoformat(timespec="seconds")

    cur = con.execute("""
        INSERT INTO WorkSession
            (EmployeeID, MissionID, CompanyID, LoginTime)
        VALUES (34, 4, 1, ?)
    """, (now,))
    session_id = cur.lastrowid
    print("TEMPORARY ACTIVE SESSION CREATED:", session_id)

    print("\nACTIVE-SESSION DEACTIVATION TESTS")

    expect_rejected(
        "Employee cannot be deactivated during an active session",
        "UPDATE Employee SET IsActive = 0 WHERE EmployeeID = 34",
        ()
    )

    expect_rejected(
        "Company cannot be deactivated during an active session",
        "UPDATE Company SET IsActive = 0 WHERE CompanyID = 1",
        ()
    )

    expect_rejected(
        "Company access cannot be deactivated during that active session",
        """UPDATE EmployeeCompanyAccess
           SET IsActive = 0
           WHERE EmployeeID = 34 AND CompanyID = 1""",
        ()
    )

    expect_rejected(
        "Company access cannot be deleted during that active session",
        """DELETE FROM EmployeeCompanyAccess
           WHERE EmployeeID = 34 AND CompanyID = 1""",
        ()
    )

    still_active = con.execute("""
        SELECT COUNT(*) FROM WorkSession
        WHERE SessionID = ? AND LogoutTime IS NULL
    """, (session_id,)).fetchone()[0]

    if still_active != 1:
        raise RuntimeError("Temporary session unexpectedly changed during rejection tests.")

    print("\nSTOPPING TEMPORARY SESSION")

    con.execute("""
        UPDATE WorkSession
        SET LogoutTime = ?
        WHERE SessionID = ? AND LogoutTime IS NULL
    """, (datetime.now().astimezone().isoformat(timespec="seconds"), session_id))

    stopped = con.execute("""
        SELECT LogoutTime FROM WorkSession WHERE SessionID = ?
    """, (session_id,)).fetchone()

    if not stopped or stopped[0] is None:
        raise RuntimeError("Temporary session could not be stopped.")

    print("TEMPORARY SESSION STOPPED.")

    print("\nPOST-SESSION DEACTIVATION TESTS")

    expect_allowed(
        "Employee can be deactivated after the session is stopped",
        "UPDATE Employee SET IsActive = 0 WHERE EmployeeID = 34",
        ()
    )

    expect_allowed(
        "Company access can be deactivated after the session is stopped",
        """UPDATE EmployeeCompanyAccess
           SET IsActive = 0
           WHERE EmployeeID = 34 AND CompanyID = 1""",
        ()
    )

    expect_allowed(
        "Company access can be deleted after the session is stopped",
        """DELETE FROM EmployeeCompanyAccess
           WHERE EmployeeID = 34 AND CompanyID = 1""",
        ()
    )

    expect_allowed(
        "Company can be deactivated after the session is stopped",
        "UPDATE Company SET IsActive = 0 WHERE CompanyID = 1",
        ()
    )

    print("\nRESULT:", passed, "passed,", failed, "failed")

    if failed:
        raise RuntimeError("One or more safeguard tests failed.")

finally:
    con.rollback()
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = con.execute("PRAGMA foreign_key_check").fetchall()

    con.close()

    print("\nALL TEST CHANGES ROLLED BACK.")
    print("INTEGRITY:", integrity)
    print("FOREIGN KEY VIOLATIONS:", len(fk_errors))
    print("DATABASE SHA256 AFTER ROLLBACK:", sha256(DB))

    if integrity != "ok" or fk_errors:
        raise SystemExit("DATABASE VALIDATION FAILED.")

    if sha256(DB) != EXPECTED_HASH:
        raise SystemExit("DATABASE HASH CHANGED — investigate before proceeding.")
