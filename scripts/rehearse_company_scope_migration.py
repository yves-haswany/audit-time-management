from pathlib import Path
from datetime import datetime
import hashlib
import json
import shutil
import sqlite3
import sys
import traceback

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DB = ROOT / "db"
SOURCE_MASTER = SOURCE_DB / "master.db"
SOURCE_TENANTS = SOURCE_DB / "tenants"

TENANT_IDS = (1, 4, 5)
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
REHEARSAL = ROOT / "_migration_rehearsal" / STAMP
REHEARSAL_TENANTS = REHEARSAL / "tenants"
REPORT = REHEARSAL / "rehearsal_report.json"

PROTECTED_TABLES = (
    "Tenant",
    "Company",
    "Employee",
    "EmployeeCompanyAccess",
    "CompanyRoleAssignment",
    "Client",
    "Mission",
    "MissionTask",
    "WorkSession",
)

EXPECTED_TRIGGERS = {
    "trg_company_scope_mission_validate",
    "trg_company_scope_mission_insert",
    "trg_company_scope_task_validate",
    "trg_company_scope_task_insert",
    "trg_company_scope_session_validate",
    "trg_company_scope_session_insert",
}


def connect_readonly(path):
    uri = path.resolve().as_uri() + "?mode=ro"
    c = sqlite3.connect(uri, uri=True)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only = ON")
    return c


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sqlite_backup(source, destination):
    """Copy a consistent SQLite snapshot without modifying the source."""
    src = connect_readonly(source)
    try:
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


def json_value(value):
    if isinstance(value, bytes):
        return {"blob_hex": value.hex()}
    return value


def canonical_rows(rows):
    values = [
        [json_value(value) for value in tuple(row)]
        for row in rows
    ]
    values.sort(
        key=lambda item: json.dumps(
            item, sort_keys=True, default=str, ensure_ascii=False
        )
    )
    return values


def table_names(c):
    return [
        row[0]
        for row in c.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
            ORDER BY name
        """)
    ]


def snapshot_database(path):
    c = connect_readonly(path)
    try:
        tables = {}
        for table in table_names(c):
            quoted = '"' + table.replace('"', '""') + '"'
            columns = [
                row["name"]
                for row in c.execute(
                    f"PRAGMA table_info({quoted})"
                )
            ]
            rows = c.execute(
                f"SELECT * FROM {quoted}"
            ).fetchall()

            tables[table] = {
                "columns": columns,
                "row_count": len(rows),
            }

            if table in PROTECTED_TABLES:
                # CompanyID is the only field intentionally allowed
                # to be populated by this company-scope migration.
                compare_columns = [
                    col for col in columns if col != "CompanyID"
                ]
                if compare_columns:
                    selected = ", ".join(
                        '"' + col.replace('"', '""') + '"'
                        for col in compare_columns
                    )
                    compare_rows = c.execute(
                        f"SELECT {selected} FROM {quoted}"
                    ).fetchall()
                else:
                    compare_rows = rows

                tables[table]["protected_hash"] = hashlib.sha256(
                    json.dumps(
                        canonical_rows(compare_rows),
                        sort_keys=True,
                        default=str,
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()

        objects = [
            dict(row)
            for row in c.execute("""
                SELECT type, name, tbl_name, sql
                FROM sqlite_master
                WHERE name NOT LIKE 'sqlite_%'
                ORDER BY type, name
            """)
        ]

        fk_violations = [
            tuple(row)
            for row in c.execute("PRAGMA foreign_key_check")
        ]
        integrity = c.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        identity = [
            dict(row)
            for row in c.execute("""
                SELECT TenantID, CompanyName, Industry, IsActive
                FROM Tenant
                ORDER BY TenantID
            """)
        ] if "Tenant" in tables else []

        return {
            "tables": tables,
            "objects": objects,
            "foreign_key_violations": fk_violations,
            "integrity": integrity,
            "tenant_identity": identity,
        }
    finally:
        c.close()


def verify_master_and_sources():
    if not SOURCE_MASTER.is_file():
        raise FileNotFoundError(SOURCE_MASTER)

    if not SOURCE_TENANTS.is_dir():
        raise FileNotFoundError(SOURCE_TENANTS)

    master = connect_readonly(SOURCE_MASTER)
    try:
        directory = {}
        for tenant_id in TENANT_IDS:
            row = master.execute("""
                SELECT TenantID, CompanyName, CompanyCode,
                       Industry, IsActive, DatabaseFile
                FROM TenantDirectory
                WHERE TenantID = ?
            """, (tenant_id,)).fetchone()

            if row is None:
                raise RuntimeError(
                    f"Tenant {tenant_id} is absent from master.db"
                )

            if not row["IsActive"]:
                raise RuntimeError(
                    f"Tenant {tenant_id} is inactive; rehearsal stopped"
                )

            expected_file = f"tenant_{tenant_id}.db"
            if row["DatabaseFile"] != expected_file:
                raise RuntimeError(
                    f"Unexpected database filename for tenant "
                    f"{tenant_id}: {row['DatabaseFile']!r}"
                )

            source = SOURCE_TENANTS / expected_file
            if not source.is_file():
                raise FileNotFoundError(source)

            directory[tenant_id] = dict(row)
    finally:
        master.close()

    return directory


def compare_snapshots(before, after, tenant_id):
    errors = []

    if before["foreign_key_violations"]:
        errors.append("Source copy already has foreign-key violations")

    if before["integrity"] != "ok":
        errors.append("Source copy failed integrity_check")

    if after["foreign_key_violations"]:
        errors.append("Post-migration foreign-key violations exist")

    if after["integrity"] != "ok":
        errors.append("Post-migration integrity_check failed")

    for table, old in before["tables"].items():
        new = after["tables"].get(table)
        if new is None:
            errors.append(f"Existing table disappeared: {table}")
            continue

        if old["row_count"] != new["row_count"]:
            errors.append(
                f"{table}: row count changed from "
                f"{old['row_count']} to {new['row_count']}"
            )

        if "protected_hash" in old:
            if old["protected_hash"] != new.get("protected_hash"):
                errors.append(
                    f"{table}: protected non-CompanyID data changed"
                )

    new_objects = {
        (item["type"], item["name"])
        for item in after["objects"]
    }

    new_triggers = {
        name for kind, name in new_objects if kind == "trigger"
    }

    missing_triggers = EXPECTED_TRIGGERS - new_triggers
    if missing_triggers:
        errors.append(
            f"Missing company-scope triggers: {sorted(missing_triggers)}"
        )

    for required in ("CompanyTeam", "CompanyTeamMember",
                     "CompanyScopeMigration"):
        if required not in after["tables"]:
            errors.append(f"Missing required table: {required}")

    required_views = {"MemberMissionBudget", "TaskSignTimes"}
    new_views = {
        name for kind, name in new_objects if kind == "view"
    }
    if not required_views.issubset(new_views):
        errors.append(
            f"Missing required views: {sorted(required_views - new_views)}"
        )

    # FMO's existing test session must be retained and assigned to FMO.
    if tenant_id == 1:
        old_path = REHEARSAL_TENANTS / "tenant_1.db"
        c = connect_readonly(old_path)
        try:
            rows = c.execute("""
                SELECT SessionID, EmployeeID, MissionID, TaskID,
                       LoginTime, LogoutTime, TimeLogID, JobDesc, CompanyID
                FROM WorkSession
                ORDER BY SessionID
            """).fetchall()
            if len(rows) != 1:
                errors.append(
                    f"Expected one FMO test session; found {len(rows)}"
                )
            else:
                row = rows[0]
                if row["CompanyID"] != 1:
                    errors.append(
                        "FMO test session CompanyID was not set to 1"
                    )
                if row["MissionID"] != 4 or row["TaskID"] != 15:
                    errors.append(
                        "FMO test session mission/task identity changed"
                    )
        finally:
            c.close()

    return errors


def main():
    if REHEARSAL.exists():
        raise RuntimeError(
            f"Rehearsal directory already exists: {REHEARSAL}"
        )

    directory = verify_master_and_sources()

    # Hash the original files before creating or migrating any copies.
    source_files = [SOURCE_MASTER] + [
        SOURCE_TENANTS / f"tenant_{tenant_id}.db"
        for tenant_id in TENANT_IDS
    ]
    source_hashes_before = {
        str(path): file_sha256(path)
        for path in source_files
    }

    REHEARSAL_TENANTS.mkdir(parents=True)
    copied_master = REHEARSAL / "master.db"

    sqlite_backup(SOURCE_MASTER, copied_master)

    for tenant_id in TENANT_IDS:
        source = SOURCE_TENANTS / f"tenant_{tenant_id}.db"
        destination = REHEARSAL_TENANTS / source.name
        sqlite_backup(source, destination)

    # Confirm copied identities before importing or patching the module.
    for tenant_id in TENANT_IDS:
        copied = REHEARSAL_TENANTS / f"tenant_{tenant_id}.db"
        snap = snapshot_database(copied)
        expected = directory[tenant_id]

        if snap["tenant_identity"] != [{
            "TenantID": tenant_id,
            "CompanyName": expected["CompanyName"],
            "Industry": expected["Industry"],
            "IsActive": snap["tenant_identity"][0]["IsActive"],
        }]:
            raise RuntimeError(
                f"Copied tenant {tenant_id} identity does not match master"
            )

    # Ensure the isolated runtime root is importable when this script
    # is launched by its path from the scripts directory.
    root_string = str(ROOT)
    if root_string not in sys.path:
        sys.path.insert(0, root_string)

    # Import only after the copies exist. Redirect the exact globals used
    # by init_tenant_db(), connect_master(), and tenant_db_path().
    from core import database

    # Resolve and validate every database path before allowing migration.
    rehearsal_root = REHEARSAL.resolve()
    safe_master_path = copied_master.resolve()

    if not safe_master_path.is_relative_to(rehearsal_root):
        raise RuntimeError(
            f"Master database path escapes rehearsal directory: "
            f"{safe_master_path}"
        )

    if not safe_master_path.is_file():
        raise FileNotFoundError(safe_master_path)

    def safe_tenant_db_path(tenant_id):
        tenant_id = int(tenant_id)

        if tenant_id not in TENANT_IDS:
            raise RuntimeError(
                f"Tenant {tenant_id} is not approved for this rehearsal"
            )

        candidate = (
            REHEARSAL_TENANTS / f"tenant_{tenant_id}.db"
        ).resolve()

        if not candidate.is_relative_to(rehearsal_root):
            raise RuntimeError(
                f"Tenant database path escapes rehearsal directory: "
                f"{candidate}"
            )

        if not candidate.is_file():
            raise FileNotFoundError(candidate)

        return candidate

    database.MASTER_DB_PATH = safe_master_path
    database.tenant_db_path = safe_tenant_db_path

    print("DATABASE PATH ISOLATION:")
    print(f"  Master: {database.MASTER_DB_PATH}")
    for tenant_id in TENANT_IDS:
        print(
            f"  Tenant {tenant_id}: "
            f"{database.tenant_db_path(tenant_id)}"
        )

    results = {
        "rehearsal_directory": str(REHEARSAL),
        "source_directory": str(ROOT),
        "tenants": {},
        "original_database_files_unchanged": None,
    }

    overall_ok = True

    for tenant_id in TENANT_IDS:
        tenant_path = REHEARSAL_TENANTS / f"tenant_{tenant_id}.db"
        before = snapshot_database(tenant_path)

        result = {
            "company": directory[tenant_id]["CompanyName"],
            "before_table_count": len(before["tables"]),
            "before_row_counts": {
                name: item["row_count"]
                for name, item in before["tables"].items()
            },
        }

        try:
            database.init_tenant_db(tenant_id)
            after = snapshot_database(tenant_path)
            errors = compare_snapshots(before, after, tenant_id)

            result.update({
                "initialization": "completed",
                "after_table_count": len(after["tables"]),
                "after_row_counts": {
                    name: item["row_count"]
                    for name, item in after["tables"].items()
                },
                "trigger_names": sorted(
                    item["name"] for item in after["objects"]
                    if item["type"] == "trigger"
                ),
                "errors": errors,
                "verification": "passed" if not errors else "failed",
            })

            if errors:
                overall_ok = False

        except Exception as exc:
            overall_ok = False
            result.update({
                "initialization": "failed",
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "verification": "not completed",
            })

        results["tenants"][str(tenant_id)] = result

    # Verify the original source files still have exactly the same
    # contents after all disposable-copy migrations have completed.
    source_hashes_after = {
        str(path): file_sha256(path)
        for path in source_files
    }
    originals_unchanged = (
        source_hashes_before == source_hashes_after
    )

    results["source_file_hashes_before"] = source_hashes_before
    results["source_file_hashes_after"] = source_hashes_after
    results["original_database_files_unchanged"] = originals_unchanged

    if not originals_unchanged:
        overall_ok = False
        results["source_file_hash_warning"] = (
            "At least one original database file changed during rehearsal."
        )

    results["overall"] = (
        "PASSED" if overall_ok else "FAILED"
    )

    REPORT.write_text(
        json.dumps(results, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )

    print(f"REHEARSAL: {REHEARSAL}")
    print(f"REPORT: {REPORT}")
    print(f"OVERALL: {results['overall']}")

    for tenant_id, result in results["tenants"].items():
        print(
            f"Tenant {tenant_id}: "
            f"{result['initialization']} / "
            f"{result['verification']}"
        )
        for error in result.get("errors", []):
            print(f"  ERROR: {error}")
        if "error" in result:
            print(f"  ERROR: {result['error']}")

    if not overall_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
