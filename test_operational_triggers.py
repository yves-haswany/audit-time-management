import sqlite3
from pathlib import Path

DB = Path(
    r"C:\audit-time-management\implementation\working\phase1c_tenant_1_integrity_test.db"
)

con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
con.execute("PRAGMA foreign_keys = ON")
con.execute("BEGIN IMMEDIATE")

passed = 0
failed = 0

def test(name, statements, should_fail=False):
    global passed, failed

    con.execute("SAVEPOINT test_case")
    rejected = False
    error = None

    try:
        for sql, params in statements:
            con.execute(sql, params)

    except sqlite3.IntegrityError as exc:
        rejected = True
        error = str(exc)

    except Exception as exc:
        error = f"Unexpected error: {exc}"

    finally:
        con.execute("ROLLBACK TO test_case")
        con.execute("RELEASE test_case")

    success = rejected if should_fail else (not rejected and error is None)

    if success:
        passed += 1
        print("PASS:", name)
    else:
        failed += 1
        print("FAIL:", name)
        if error:
            print("     ", error)
        elif should_fail:
            print("      Operation was unexpectedly accepted.")

try:
    # Valid mission insert
    test(
        "Valid FMO mission insert",
        [("""
            INSERT INTO Mission
                (TenantID, IDHonorary, CustomerName, WindowStart,
                 WindowEnd, CompanyID)
            VALUES (1, -99001, 'Trigger Test Mission',
                    '2099-01-01', '2099-12-31', 1)
        """, ())]
    )

    # Invalid mission insert
    test(
        "Mission insert without CompanyID is rejected",
        [("""
            INSERT INTO Mission
                (TenantID, IDHonorary, CustomerName, WindowStart,
                 WindowEnd, CompanyID)
            VALUES (1, -99002, 'Invalid Mission',
                    '2099-01-01', '2099-12-31', NULL)
        """, ())],
        should_fail=True
    )

    # Valid task insert
    employee = con.execute("""
        SELECT EmployeeName
        FROM Employee
        WHERE EmployeeID = 34
    """).fetchone()

    if not employee:
        raise RuntimeError("Expected FMO test employee 34 was not found.")

    test(
        "Valid task insert with active FMO employee access",
        [("""
            INSERT INTO MissionTask
                (MissionID, TaskName, TeamMemberName, EmployeeID, CompanyID)
            VALUES (4, 'Trigger Test Task 99001', ?, 34, 1)
        """, (employee["EmployeeName"],))]
    )

    # Invalid task insert
    test(
        "Task insert with wrong company is rejected",
        [("""
            INSERT INTO MissionTask
                (MissionID, TaskName, TeamMemberName, EmployeeID, CompanyID)
            VALUES (4, 'Trigger Test Task 99002', ?, 34, 999999)
        """, (employee["EmployeeName"],))],
        should_fail=True
    )

    # Valid task relationship update
    test(
        "Existing task may retain its valid employee and company",
        [("""
            UPDATE MissionTask
            SET EmployeeID = 34, CompanyID = 1
            WHERE TaskID = 15
        """, ())]
    )

    # Invalid task relationship update
    test(
        "Task cannot be moved to a different company",
        [("""
            UPDATE MissionTask
            SET CompanyID = 999999
            WHERE TaskID = 15
        """, ())],
        should_fail=True
    )

    # Valid task-level session
    test(
        "Valid task-level FMO work session",
        [("""
            INSERT INTO WorkSession
                (EmployeeID, MissionID, TaskID, LoginTime, CompanyID)
            VALUES (34, 4, 15, '2099-01-01T09:00:00', 1)
        """, ())]
    )

    # Valid mission-level session
    test(
        "Valid mission-level FMO work session",
        [("""
            INSERT INTO WorkSession
                (EmployeeID, MissionID, TaskID, LoginTime, CompanyID)
            VALUES (34, 4, NULL, '2099-01-01T09:00:00', 1)
        """, ())]
    )

    # Invalid session missing company
    test(
        "Work session without CompanyID is rejected",
        [("""
            INSERT INTO WorkSession
                (EmployeeID, MissionID, TaskID, LoginTime, CompanyID)
            VALUES (34, 4, NULL, '2099-01-01T09:00:00', NULL)
        """, ())],
        should_fail=True
    )

    # Invalid session with task belonging to another mission
    test(
        "Work session cannot combine a different mission and task",
        [("""
            INSERT INTO WorkSession
                (EmployeeID, MissionID, TaskID, LoginTime, CompanyID)
            VALUES (34, 3, 15, '2099-01-01T09:00:00', 1)
        """, ())],
        should_fail=True
    )

    # Global one-active-session-per-employee rule
    test(
        "Only one active session per employee remains enforced",
        [
            ("""
                INSERT INTO WorkSession
                    (EmployeeID, MissionID, TaskID, LoginTime, CompanyID)
                VALUES (34, 4, NULL, '2099-01-01T09:00:00', 1)
            """, ()),
            ("""
                INSERT INTO WorkSession
                    (EmployeeID, MissionID, TaskID, LoginTime, CompanyID)
                VALUES (34, 4, NULL, '2099-01-01T10:00:00', 1)
            """, ())
        ],
        should_fail=True
    )

finally:
    con.rollback()

print("\nRESULT:", passed, "passed,", failed, "failed")
print("ALL TEST CHANGES ROLLED BACK.")

integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
fk_errors = con.execute("PRAGMA foreign_key_check").fetchall()

print("INTEGRITY:", integrity)
print("FOREIGN KEY VIOLATIONS:", len(fk_errors))

trigger_count = con.execute("""
    SELECT COUNT(*)
    FROM sqlite_master
    WHERE type = 'trigger'
      AND tbl_name IN ('Mission', 'MissionTask', 'WorkSession')
""").fetchone()[0]

print("OPERATIONAL TRIGGERS:", trigger_count)

con.close()

if failed or integrity != "ok" or fk_errors or trigger_count != 7:
    raise SystemExit("VALIDATION FAILED — do not proceed.")
