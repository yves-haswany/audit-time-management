from __future__ import annotations

import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

PATCH_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PATCH_ROOT))

# Capture the original module registry BEFORE installing any test stubs.
# Otherwise the config stub itself would be mistaken for the original module.
_STUBBED_MODULE_NAMES = (
    "config",
    "services.auth_service",
    "core.security",
    "models",
    "models.session",
)
_PREVIOUS_MODULES = {
    name: sys.modules.get(name) for name in _STUBBED_MODULE_NAMES
}

_tmp_exports = Path(tempfile.mkdtemp(prefix="tymenaro_exports_"))
config_stub = types.ModuleType("config")
config_stub.DB_PATH = _tmp_exports / "legacy.db"
config_stub.MASTER_DB_PATH = _tmp_exports / "master.db"
config_stub.TENANT_DB_DIR = _tmp_exports
config_stub.INITIAL_TENANT_ID = 1
config_stub.MIS_XLS = _tmp_exports / "mission_template.xlsx"
config_stub.tenant_db_path = lambda tenant_id: _tmp_exports / f"tenant_{tenant_id}.db"
config_stub.tenant_export_dir = lambda tenant_id: _tmp_exports / f"tenant_{tenant_id}"
config_stub.EMP_XLS = _tmp_exports / "employees.xlsx"
config_stub.MIS_XLS = _tmp_exports / "missions.xlsx"
config_stub.TEAMS_XLS = _tmp_exports / "teams.xlsx"
config_stub.ALIASES = {}
config_stub.MISSING_EMPLOYEES = []
sys.modules.setdefault("config", config_stub)

# The uploaded source set intentionally excludes the unrelated auth/security
# implementation modules; these stubs satisfy import-time dependencies only.
auth_stub = types.ModuleType("services.auth_service")
auth_stub._eligible_companies = lambda *args, **kwargs: []
sys.modules.setdefault("services.auth_service", auth_stub)
security_stub = types.ModuleType("core.security")
security_stub.hash_password = lambda value: "test-hash"
sys.modules.setdefault("core.security", security_stub)

models_stub = types.ModuleType("models")
models_stub.__path__ = []
sys.modules.setdefault("models", models_stub)
from pydantic import BaseModel
session_stub = types.ModuleType("models.session")
class TaskUpdateIn(BaseModel):
    Launched: bool | None = None
    Suspended: bool | None = None
    Accomplished: bool | None = None
    Adopted: bool | None = None
session_stub.TaskUpdateIn = TaskUpdateIn
sys.modules.setdefault("models.session", session_stub)

from core import database
from services import mission_service, task_service
from scripts import export_timelog
from routes import admin as admin_routes
from routes import tasks as task_routes
from routes import super_admin as super_admin_routes
from services import importer as legacy_importer

# The imported test targets retain the objects they imported. Restore the
# global module registry so subsequent tests can import the real modules.
for _module_name, _previous_module in _PREVIOUS_MODULES.items():
    if _previous_module is None:
        sys.modules.pop(_module_name, None)
    else:
        sys.modules[_module_name] = _previous_module


class CompanyScopeTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = Path(handle.name)
        handle.close()
        self._create_database()

        replacements = (
            (mission_service, "connect_tenant"),
            (task_service, "connect_tenant"),
            (admin_routes, "connect_tenant"),
            (task_routes, "connect_tenant"),
        )
        for module, attribute in replacements:
            patcher = patch.object(
                module,
                attribute,
                new=lambda tenant_id, self=self: self._connect(),
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        try:
            self.db_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _connect(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        return c

    def _create_database(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(database.SCHEMA)
        c.execute("INSERT INTO Tenant (TenantID, CompanyName, Industry) VALUES (1,'Holding Tenant','Auditing')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,ParentCompanyID,CompanyName,CompanyCode,CompanyType) VALUES (1,1,NULL,'Holding','HOLD','holding')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,ParentCompanyID,CompanyName,CompanyCode,CompanyType) VALUES (2,1,1,'Subsidiary A','SUBA','subsidiary')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,ParentCompanyID,CompanyName,CompanyCode,CompanyType) VALUES (3,1,1,'Subsidiary B','SUBB','subsidiary')")
        c.execute("""INSERT INTO Employee (EmployeeID,TenantID,EmployeeName,LoginCode,Username,PasswordHash,IsActive,CompanyID)
                     VALUES (10,1,'Employee A','EA','employee.a','hash',1,1)""")
        c.executemany("INSERT INTO EmployeeCompanyAccess (EmployeeID,CompanyID,IsActive) VALUES (10,?,1)", [(2,), (3,)])
        c.execute("INSERT INTO CompanyRoleAssignment (EmployeeID,CompanyID,RoleCode) VALUES (10,1,'holding_administrator')")
        c.execute("INSERT INTO Employee (EmployeeID,TenantID,EmployeeName,LoginCode,Username,PasswordHash,IsActive,CompanyID) VALUES (11,1,'Employee B','EB','employee.b','hash',1,1)")
        c.executemany("INSERT INTO EmployeeCompanyAccess (EmployeeID,CompanyID,IsActive) VALUES (11,?,1)", [(2,), (3,)])
        c.execute("INSERT INTO CompanyRoleAssignment (EmployeeID,CompanyID,RoleCode) VALUES (11,2,'employee')")
        c.execute("INSERT INTO Service (ServiceID,TenantID,ServiceName,CompanyID) VALUES (20,1,'Audit',2)")
        c.execute("INSERT INTO Service (ServiceID,TenantID,ServiceName,CompanyID) VALUES (30,1,'Audit',3)")
        c.execute("""INSERT INTO Mission (MissionID,TenantID,IDHonorary,CustomerName,ServiceID,WindowStart,WindowEnd,CompanyID)
                     VALUES (200,1,100,'Client A',20,'2020-01-01','2099-12-31',2)""")
        c.execute("""INSERT INTO Mission (MissionID,TenantID,IDHonorary,CustomerName,ServiceID,WindowStart,WindowEnd,CompanyID)
                     VALUES (300,1,200,'Client B',30,'2020-01-01','2099-12-31',3)""")
        c.execute("""INSERT INTO MissionTask (TaskID,MissionID,TaskName,TeamMemberName,EmployeeID,CompanyID)
                     VALUES (2000,200,'Task A','Employee A',10,2)""")
        c.execute("""INSERT INTO MissionTask (TaskID,MissionID,TaskName,TeamMemberName,EmployeeID,CompanyID)
                     VALUES (3000,300,'Task B','Employee A',10,3)""")
        database._migrate_company_scope(c)
        c.commit()
        c.close()

    def test_mission_listing_is_limited_to_selected_company(self):
        rows = mission_service.list_missions(10, 1, 2)
        self.assertEqual([row["MissionID"] for row in rows], [200])

    def test_mission_start_rejects_other_company(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as caught:
            mission_service.start(10, 200, 1, 3)
        self.assertEqual(caught.exception.status_code, 404)

    def test_mission_start_stores_company_and_preserves_global_single_session(self):
        result = mission_service.start(10, 200, 1, 2)
        self.assertTrue(result["ok"])
        c = self._connect()
        row = c.execute("SELECT CompanyID FROM WorkSession WHERE EmployeeID=10 AND LogoutTime IS NULL").fetchone()
        c.close()
        self.assertEqual(row["CompanyID"], 2)
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as caught:
            mission_service.start(10, 300, 1, 3)
        self.assertEqual(caught.exception.status_code, 409)

    def test_task_start_and_update_are_company_scoped(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as caught:
            task_service.start(10, 2000, 1, 3)
        self.assertEqual(caught.exception.status_code, 404)
        task_service.start(10, 2000, 1, 2)
        with self.assertRaises(HTTPException) as update_caught:
            task_service.update(10, 2000, 1, 3, {"Launched": True})
        self.assertEqual(update_caught.exception.status_code, 404)
        task_service.update(10, 2000, 1, 2, {"Launched": True})
        c = self._connect()
        session = c.execute("SELECT CompanyID FROM WorkSession WHERE EmployeeID=10 AND LogoutTime IS NULL").fetchone()
        launched = c.execute("SELECT Launched FROM MissionTask WHERE TaskID=2000").fetchone()[0]
        c.close()
        self.assertEqual(session["CompanyID"], 2)
        self.assertEqual(launched, 1)

    def test_subsidiary_admin_authorization_is_company_scoped(self):
        c = self._connect()
        c.execute("INSERT INTO CompanyRoleAssignment (EmployeeID,CompanyID,RoleCode) VALUES (10,2,'subsidiary_administrator')")
        c.commit()
        c.close()
        user = {"EmployeeID": 10, "TenantID": 1, "CompanyID": 2,
                "ActiveCompanyType": "subsidiary", "CompanyRole": "subsidiary_administrator",
                "HoldingCompanyID": 1}
        self.assertIs(admin_routes._validate_company_admin(user), user)
        wrong_company = {**user, "CompanyID": 3}
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            admin_routes._validate_company_admin(wrong_company)

    def test_holding_admin_is_limited_to_its_originating_holding(self):
        c = self._connect()
        c.execute("DELETE FROM EmployeeCompanyAccess WHERE EmployeeID=10 AND CompanyID=2")
        c.commit()
        c.close()
        user = {"EmployeeID": 10, "TenantID": 1, "CompanyID": 2,
                "ActiveCompanyType": "subsidiary", "CompanyRole": "holding_administrator",
                "HoldingCompanyID": 1}
        # A holding administrator's parent-company role grants subsidiary entry;
        # a duplicate direct subsidiary access row is not required.
        self.assertIs(admin_routes._validate_company_admin(user), user)
        other_holding = {**user, "HoldingCompanyID": 99}
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            admin_routes._validate_company_admin(other_holding)

    def test_employee_classification_does_not_grant_company_wide_time_log_access(self):
        original = admin_routes.get_filtered_logs_as_list
        calls = []
        admin_routes.get_filtered_logs_as_list = lambda **kwargs: calls.append(kwargs) or []
        try:
            user = {"TenantID": 1, "CompanyID": 2, "EmployeeID": 10,
                    "EmployeeName": "Employee A", "Classification": "Administrator",
                    "CompanyRole": "employee"}
            admin_routes._get_logs_for_user(user, 1)
            self.assertEqual(calls[-1].get("employees"), ["Employee A"])
            self.assertFalse(calls[-1].get("all_logs", False))
        finally:
            admin_routes.get_filtered_logs_as_list = original

    def test_client_scope_is_limited_to_owned_and_shared_clients(self):
        c = self._connect()
        c.execute("INSERT INTO Client (ClientID,TenantID,CustomerName,CompanyID) VALUES (1,1,'Shared',NULL)")
        c.execute("INSERT INTO Client (ClientID,TenantID,CustomerName,CompanyID) VALUES (2,1,'A Client',2)")
        c.execute("INSERT INTO Client (ClientID,TenantID,CustomerName,CompanyID) VALUES (3,1,'B Client',3)")
        c.commit()
        subsidiary_user = {"TenantID": 1, "CompanyID": 2, "ActiveCompanyType": "subsidiary"}
        scope, params = admin_routes._client_scope(subsidiary_user)
        rows = c.execute(f"SELECT ClientID FROM Client cl WHERE {scope}", params).fetchall()
        self.assertEqual({row["ClientID"] for row in rows}, {1, 2})
        with self.assertRaises(Exception):
            admin_routes._require_owned_client(c, 1, subsidiary_user)
        self.assertEqual(admin_routes._require_owned_client(c, 2, subsidiary_user)["CompanyID"], 2)
        c.close()

    def test_task_http_routes_keep_timer_and_excel_record_in_company_scope(self):
        user = {"EmployeeID": 10, "TenantID": 1, "CompanyID": 2,
                "EmployeeName": "Employee A"}
        start_calls = []
        end_calls = []
        old_start = task_routes.log_start_time
        old_end = task_routes.log_end_time
        task_routes.log_start_time = lambda *args: start_calls.append(args) or 900
        task_routes.log_end_time = lambda *args: end_calls.append(args)
        try:
            task_routes.start_task(2000, user)
            self.assertEqual(len(start_calls), 1)
            self.assertEqual(start_calls[0][-1], 2)
            c = self._connect()
            row = c.execute("SELECT CompanyID,TimeLogID FROM WorkSession WHERE EmployeeID=10 AND LogoutTime IS NULL").fetchone()
            c.close()
            self.assertEqual((row["CompanyID"], row["TimeLogID"]), (2, 900))
            active = task_routes.get_active_task(user)
            self.assertTrue(active["active"])
            other_company = task_routes.get_active_task({**user, "CompanyID": 3})
            self.assertFalse(other_company["active"])
            task_routes.stop_task(2000, task_routes.StopTaskIn(JobDesc="Done"), user)
            self.assertEqual(len(end_calls), 1)
            self.assertEqual(end_calls[0][-1], 2)
        finally:
            task_routes.log_start_time = old_start
            task_routes.log_end_time = old_end

    def test_employee_creation_and_username_change_update_master_directory(self):
        c = self._connect()
        c.execute("INSERT INTO CompanyRoleAssignment (EmployeeID,CompanyID,RoleCode) VALUES (10,2,'subsidiary_administrator')")
        c.commit()
        c.close()
        master_path = Path(tempfile.mktemp(suffix="_master.db"))
        master = sqlite3.connect(master_path)
        master.row_factory = sqlite3.Row
        master.execute("PRAGMA foreign_keys=ON")
        master.executescript(database.MASTER_SCHEMA)
        master.execute("INSERT INTO TenantDirectory (TenantID,CompanyName,CompanyCode,Industry,DatabaseFile) VALUES (1,'Holding Tenant','HT','Auditing','tenant_1.db')")
        master.commit()
        master.close()
        def open_master():
            connection = sqlite3.connect(master_path)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection
        old_connect_master = admin_routes.connect_master
        admin_routes.connect_master = open_master
        user = {"EmployeeID": 10, "TenantID": 1, "CompanyID": 2,
                "ActiveCompanyType": "subsidiary", "CompanyRole": "subsidiary_administrator",
                "HoldingCompanyID": 1}
        try:
            created = admin_routes.create_employee(
                admin_routes.EmployeeIn(EmployeeName="New Employee", Username="New.User", Password="StrongPass123"),
                user,
            )
            employee_id = created["EmployeeID"]
            check = open_master()
            self.assertEqual(check.execute("SELECT NormalizedUsername FROM EmployeeDirectory WHERE EmployeeID=?", (employee_id,)).fetchone()[0], "new.user")
            check.close()
            admin_routes.update_employee(
                employee_id,
                admin_routes.EmployeeIn(EmployeeName="New Employee", Username="Renamed.User"),
                user,
            )
            check = open_master()
            self.assertEqual(check.execute("SELECT NormalizedUsername FROM EmployeeDirectory WHERE EmployeeID=?", (employee_id,)).fetchone()[0], "renamed.user")
            check.close()
        finally:
            admin_routes.connect_master = old_connect_master
            master_path.unlink(missing_ok=True)

    def test_team_membership_is_stored_per_company(self):
        user = {"EmployeeID": 10, "TenantID": 1, "CompanyID": 2,
                "ActiveCompanyType": "subsidiary", "CompanyRole": "holding_administrator",
                "HoldingCompanyID": 1}
        payload = admin_routes.TeamIn(TeamName="Subsidiary A Team", LeaderEmployeeID=10, MemberIDs=[11])
        result = admin_routes._save_team(payload, user)
        self.assertTrue(result["ok"])
        c = self._connect()
        memberships = c.execute("SELECT CompanyID,EmployeeID FROM CompanyTeamMember").fetchall()
        c.close()
        self.assertEqual([(r["CompanyID"], r["EmployeeID"]) for r in memberships], [(2, 11)])

    def test_legacy_team_links_migrate_only_for_unambiguous_leader_company(self):
        c = self._connect()
        c.execute("INSERT INTO Company (CompanyID,TenantID,CompanyName,CompanyCode,CompanyType) VALUES (4,1,'Standalone','ST','standalone')")
        c.execute("INSERT INTO Employee (EmployeeID,TenantID,EmployeeName,LoginCode,Username,PasswordHash,IsActive,IsTeamLead,Classification,CompanyID) VALUES (12,1,'Legacy Leader','LL','legacy.leader','hash',1,1,'Member',4)")
        c.execute("INSERT INTO Employee (EmployeeID,TenantID,EmployeeName,LoginCode,Username,PasswordHash,IsActive,TeamLeader,TeamLeaderEmployeeID,CompanyID) VALUES (13,1,'Legacy Member','LM','legacy.member','hash',1,'Legacy Leader',12,4)")
        c.execute("INSERT INTO EmployeeCompanyAccess (EmployeeID,CompanyID,IsActive) VALUES (12,4,1)")
        c.execute("INSERT INTO EmployeeCompanyAccess (EmployeeID,CompanyID,IsActive) VALUES (13,4,1)")
        c.execute("DELETE FROM CompanyScopeMigration WHERE MigrationKey='legacy_company_teams_v1'")
        database._migrate_company_scope(c)
        team = c.execute("SELECT TeamID FROM CompanyTeam WHERE CompanyID=4 AND LeaderEmployeeID=12").fetchone()
        member = c.execute("SELECT EmployeeID FROM CompanyTeamMember WHERE CompanyID=4 AND EmployeeID=13").fetchone()
        c.close()
        self.assertIsNotNone(team)
        self.assertIsNotNone(member)

    def test_explicitly_scoped_legacy_task_name_maps_only_to_accessible_employee(self):
        c = self._connect()
        c.execute("UPDATE MissionTask SET EmployeeID=NULL WHERE TaskID=2000")
        database._migrate_company_scope(c)
        employee_id = c.execute("SELECT EmployeeID FROM MissionTask WHERE TaskID=2000").fetchone()[0]
        c.close()
        self.assertEqual(employee_id, 10)

    def test_insert_triggers_assign_mission_task_and_session_company(self):
        c = self._connect()
        c.execute("INSERT INTO Mission (TenantID,IDHonorary,CustomerName,ServiceID,WindowStart,WindowEnd) VALUES (1,555,'Trigger Client',20,'2020-01-01','2099-12-31')")
        mission_id = c.execute("SELECT MissionID FROM Mission WHERE IDHonorary=555").fetchone()[0]
        mission_company = c.execute("SELECT CompanyID FROM Mission WHERE MissionID=?", (mission_id,)).fetchone()[0]
        self.assertEqual(mission_company, 2)
        c.execute("INSERT INTO MissionTask (MissionID,TaskName,TeamMemberName) VALUES (?, 'Trigger Task', 'Employee A')", (mission_id,))
        task = c.execute("SELECT TaskID,CompanyID,EmployeeID FROM MissionTask WHERE MissionID=?", (mission_id,)).fetchone()
        self.assertEqual((task["CompanyID"], task["EmployeeID"]), (2, 10))
        c.execute("INSERT INTO WorkSession (EmployeeID,MissionID,TaskID,LoginTime) VALUES (10,?,?, '2026-11-30T09:00:00')", (mission_id, task["TaskID"]))
        session_company = c.execute("SELECT CompanyID FROM WorkSession WHERE MissionID=?", (mission_id,)).fetchone()[0]
        c.close()
        self.assertEqual(session_company, 2)

    def test_ambiguous_holding_legacy_rows_are_not_backfilled(self):
        c = self._connect()
        c.execute("UPDATE Service SET CompanyID=NULL WHERE ServiceID=20")
        c.execute("UPDATE Mission SET CompanyID=NULL WHERE MissionID=200")
        c.execute("UPDATE MissionTask SET CompanyID=NULL, EmployeeID=NULL WHERE TaskID=2000")
        database._migrate_company_scope(c)
        service_company = c.execute("SELECT CompanyID FROM Service WHERE ServiceID=20").fetchone()[0]
        mission_company = c.execute("SELECT CompanyID FROM Mission WHERE MissionID=200").fetchone()[0]
        task_company = c.execute("SELECT CompanyID FROM MissionTask WHERE TaskID=2000").fetchone()[0]
        c.close()
        self.assertIsNone(service_company)
        self.assertIsNone(mission_company)
        self.assertIsNone(task_company)


class StandaloneMigrationTest(unittest.TestCase):
    def test_multiple_root_companies_prevent_automatic_backfill(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(database.SCHEMA)
        c.execute("INSERT INTO Tenant (TenantID,CompanyName,Industry) VALUES (1,'Mixed','Auditing')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,CompanyName,CompanyCode,CompanyType) VALUES (1,1,'Standalone','ST','standalone')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,CompanyName,CompanyCode,CompanyType) VALUES (2,1,'Holding','HO','holding')")
        c.execute("INSERT INTO Service (ServiceID,TenantID,ServiceName,CompanyID) VALUES (1,1,'Audit',NULL)")
        database._migrate_company_scope(c)
        self.assertIsNone(c.execute("SELECT CompanyID FROM Service WHERE ServiceID=1").fetchone()[0])
        c.close()

    def test_single_standalone_legacy_records_are_backfilled(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(database.SCHEMA)
        c.execute("INSERT INTO Tenant (TenantID,CompanyName,Industry) VALUES (1,'Standalone','Auditing')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,CompanyName,CompanyCode,CompanyType) VALUES (1,1,'Standalone','ST','standalone')")
        c.execute("INSERT INTO Employee (EmployeeID,TenantID,EmployeeName,LoginCode,Username,PasswordHash,IsActive) VALUES (1,1,'Admin','A','admin','hash',1)")
        c.execute("INSERT INTO Service (ServiceID,TenantID,ServiceName,CompanyID) VALUES (1,1,'Audit',NULL)")
        c.execute("INSERT INTO Client (ClientID,TenantID,CustomerName,CompanyID) VALUES (1,1,'Client',NULL)")
        c.execute("INSERT INTO Mission (MissionID,TenantID,IDHonorary,CustomerName,WindowStart,WindowEnd,CompanyID) VALUES (1,1,1,'Client','2020-01-01','2099-12-31',NULL)")
        c.execute("INSERT INTO MissionTask (TaskID,MissionID,TaskName,TeamMemberName,EmployeeID,CompanyID) VALUES (1,1,'Task','Admin',NULL,NULL)")
        c.execute("INSERT INTO WorkSession (SessionID,EmployeeID,MissionID,LoginTime,CompanyID) VALUES (1,1,1,'2026-01-01T10:00:00',NULL)")
        database._migrate_company_scope(c)
        self.assertEqual(c.execute("SELECT CompanyID FROM Service WHERE ServiceID=1").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT CompanyID FROM Client WHERE ClientID=1").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT CompanyID FROM MissionTask WHERE TaskID=1").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT CompanyID FROM WorkSession WHERE SessionID=1").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM EmployeeCompanyAccess WHERE EmployeeID=1 AND CompanyID=1 AND IsActive=1").fetchone()[0], 1)
        c.close()


class UniqueConstraintMigrationTest(unittest.TestCase):
    def test_legacy_tenant_wide_uniques_become_company_scoped(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(database.SCHEMA)
        c.execute("INSERT INTO Tenant (TenantID,CompanyName,Industry) VALUES (1,'Tenant','Auditing')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,CompanyName,CompanyCode,CompanyType) VALUES (1,1,'Holding','H','holding')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,ParentCompanyID,CompanyName,CompanyCode,CompanyType) VALUES (2,1,1,'A','A','subsidiary')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,ParentCompanyID,CompanyName,CompanyCode,CompanyType) VALUES (3,1,1,'B','B','subsidiary')")
        c.execute("PRAGMA foreign_keys=OFF")
        for table in ("MissionTask", "WorkSession", "Mission", "Service", "SectionCatalog"):
            c.execute(f"DROP TABLE {table}")
        c.execute("""CREATE TABLE Service (
            ServiceID INTEGER PRIMARY KEY AUTOINCREMENT, TenantID INTEGER,
            ServiceName TEXT NOT NULL, Letter TEXT DEFAULT '', CompanyID INTEGER,
            UNIQUE(TenantID, ServiceName))""")
        c.execute("""CREATE TABLE SectionCatalog (
            SectionID INTEGER PRIMARY KEY AUTOINCREMENT, TenantID INTEGER NOT NULL,
            Industry TEXT NOT NULL, Service TEXT NOT NULL, SectionName TEXT,
            SubSectionName TEXT, SubSubSectionName TEXT, Remarks TEXT,
            DefaultHours REAL DEFAULT 1, IsDeleted INTEGER NOT NULL DEFAULT 0,
            CompanyID INTEGER,
            UNIQUE(TenantID,Industry,Service,SectionName,SubSectionName,SubSubSectionName))""")
        c.execute("""CREATE TABLE Mission (
            MissionID INTEGER PRIMARY KEY AUTOINCREMENT, TenantID INTEGER,
            IDHonorary INTEGER NOT NULL, CustomerName TEXT NOT NULL,
            ServiceID INTEGER, FiscalYear TEXT, WindowStart TEXT NOT NULL,
            WindowEnd TEXT NOT NULL, CompanyID INTEGER,
            UNIQUE(TenantID,IDHonorary,CustomerName,WindowStart,WindowEnd))""")
        c.execute("""CREATE TABLE MissionTask (
            TaskID INTEGER PRIMARY KEY AUTOINCREMENT, MissionID INTEGER,
            TaskName TEXT NOT NULL, TaskDescription TEXT, TeamMemberName TEXT NOT NULL,
            EmployeeID INTEGER, AllocatedHours REAL NOT NULL DEFAULT 0,
            Date1 TEXT, Date2 TEXT, JobDesc TEXT, Adopted INTEGER DEFAULT 0,
            Launched INTEGER DEFAULT 0, Suspended INTEGER DEFAULT 0,
            Accomplished INTEGER DEFAULT 0, ExcelRow INTEGER, CompanyID INTEGER)""")
        c.execute("""CREATE TABLE WorkSession (
            SessionID INTEGER PRIMARY KEY AUTOINCREMENT, EmployeeID INTEGER,
            MissionID INTEGER, TaskID INTEGER, LoginTime TEXT NOT NULL,
            LogoutTime TEXT, TimeLogID INTEGER, JobDesc TEXT, CompanyID INTEGER)""")
        c.execute("INSERT INTO Service (ServiceID,TenantID,ServiceName,CompanyID) VALUES (20,1,'Audit',2)")
        c.execute("INSERT INTO SectionCatalog (SectionID,TenantID,Industry,Service,SectionName,CompanyID) VALUES (20,1,'Audit','Audit','Planning',2)")
        c.execute("INSERT INTO Mission (MissionID,TenantID,IDHonorary,CustomerName,ServiceID,WindowStart,WindowEnd,CompanyID) VALUES (20,1,1,'Same Client',20,'2026-01-01','2026-12-31',2)")
        c.execute("CREATE INDEX ix_service_custom_name ON Service(ServiceName)")
        c.execute("PRAGMA foreign_keys=ON")
        c.commit()
        database._migrate_company_scope(c)
        c.execute("INSERT INTO Service (TenantID,ServiceName,CompanyID) VALUES (1,'Audit',3)")
        c.execute("INSERT INTO SectionCatalog (TenantID,Industry,Service,SectionName,CompanyID) VALUES (1,'Audit','Audit','Planning',3)")
        service_b = c.execute("SELECT ServiceID FROM Service WHERE TenantID=1 AND ServiceName='Audit' AND CompanyID=3").fetchone()[0]
        c.execute("INSERT INTO Mission (TenantID,IDHonorary,CustomerName,ServiceID,WindowStart,WindowEnd,CompanyID) VALUES (1,1,'Same Client',?,'2026-01-01','2026-12-31',3)", (service_b,))
        c.commit()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM Service WHERE ServiceName='Audit'").fetchone()[0], 2)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM SectionCatalog WHERE SectionName='Planning'").fetchone()[0], 2)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM Mission WHERE CustomerName='Same Client'").fetchone()[0], 2)
        indexes = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertTrue({"ix_service_company", "ix_section_company", "ix_mission_company", "ix_service_custom_name"}.issubset(indexes))
        views = {row["name"] for row in c.execute("SELECT name FROM sqlite_master WHERE type='view'")}
        self.assertTrue({"MemberMissionBudget", "TaskSignTimes"}.issubset(views))
        c.close()


class CompanyScopeMigrationAtomicityTest(unittest.TestCase):
    def test_failed_view_recreation_rolls_back_table_swap_and_restores_views(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(database.SCHEMA)
        c.execute("INSERT INTO Tenant (TenantID,CompanyName,Industry) VALUES (1,'Tenant','Auditing')")
        c.execute("INSERT INTO Company (CompanyID,TenantID,CompanyName,CompanyCode,CompanyType) VALUES (1,1,'Holding','H','holding')")
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute("DROP VIEW IF EXISTS MemberMissionBudget")
        c.execute("DROP VIEW IF EXISTS TaskSignTimes")
        c.execute("DROP TABLE Service")
        c.execute("""CREATE TABLE Service (
            ServiceID INTEGER PRIMARY KEY AUTOINCREMENT,
            TenantID INTEGER,
            ServiceName TEXT NOT NULL,
            Letter TEXT DEFAULT '',
            CompanyID INTEGER,
            UNIQUE(TenantID, ServiceName)
        )""")
        c.execute("INSERT INTO Service (TenantID,ServiceName,Letter,CompanyID) VALUES (1,'Audit','A',NULL)")
        c.execute("CREATE VIEW MemberMissionBudget AS SELECT 'original-budget-view' AS marker")
        c.execute("CREATE VIEW TaskSignTimes AS SELECT 'original-sign-view' AS marker")
        c.commit()
        c.execute("PRAGMA foreign_keys=ON")

        with patch.object(
            database,
            "_refresh_company_scoped_views",
            side_effect=RuntimeError("simulated view recreation failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated view recreation failure"):
                database._migrate_company_scope(c)

        service_sql = c.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='Service'"
        ).fetchone()[0]
        budget_marker = c.execute("SELECT marker FROM MemberMissionBudget").fetchone()[0]
        sign_marker = c.execute("SELECT marker FROM TaskSignTimes").fetchone()[0]
        c.close()

        self.assertIn("UNIQUE(TenantID, ServiceName)", service_sql)
        self.assertEqual(budget_marker, "original-budget-view")
        self.assertEqual(sign_marker, "original-sign-view")


class MissionExportCompanyScopeTest(unittest.TestCase):
    def test_non_fmo_company_cannot_use_fmo_template(self):
        from scripts import export_mission
        original_connect = export_mission.connect_tenant
        export_mission.connect_tenant = lambda tenant_id: self._connection()
        try:
            from fastapi import HTTPException
            with self.assertRaises(ValueError):
                export_mission.export_mission_to_bytes(200, tenant_id=1, company_id=2)
        finally:
            export_mission.connect_tenant = original_connect

    @staticmethod
    def _connection():
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE Company (CompanyID INTEGER, TenantID INTEGER, CompanyCode TEXT, CompanyType TEXT, ParentCompanyID INTEGER, IsActive INTEGER)")
        c.execute("INSERT INTO Company VALUES (2,1,'SUBA','subsidiary',1,1)")
        return c


class TimeLogCompanyScopeTest(unittest.TestCase):
    def setUp(self):
        self.export_dir = Path(tempfile.mkdtemp(prefix="tymenaro_timelog_"))
        export_timelog.tenant_export_dir = lambda tenant_id: self.export_dir

    def test_time_logs_are_filtered_and_closed_by_company(self):
        first = export_timelog.log_start_time("A", 1, "Client A", "Audit", "S", "", "T", "2026-11-30T09:00:00", 1, 2)
        export_timelog.log_start_time("B", 2, "Client B", "Audit", "S", "", "T", "2026-11-30T10:00:00", 1, 3)
        rows = export_timelog.get_filtered_logs_as_list(all_logs=True, tenant_id=1, company_id=2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["CompanyID"], 2)
        with self.assertRaises(ValueError):
            export_timelog.log_end_time(first, "2026-11-30T11:00:00", 2, "Done", 1, 3)
        export_timelog.log_end_time(first, "2026-11-30T11:00:00", 2, "Done", 1, 2)




class CompanyScopeCorrectionGuardTests(unittest.TestCase):
    def test_super_admin_credential_update_preserves_managing_partner_role(self):
        self.assertEqual(
            super_admin_routes._root_admin_role(
                "standalone", "standalone_company_managing_partner"
            ),
            "standalone_company_managing_partner",
        )
        self.assertEqual(
            super_admin_routes._root_admin_role(
                "holding", "holding_managing_partner"
            ),
            "holding_managing_partner",
        )
        self.assertEqual(
            super_admin_routes._root_admin_role("holding", "employee"),
            "holding_administrator",
        )

    def test_company_wide_admin_mission_routes_require_admin_dependency(self):
        protected_paths = {"/missions", "/export/{mission_id}"}
        routes = {
            route.path: route
            for route in admin_routes.router.routes
            if getattr(route, "path", "").endswith(("/missions", "/export/{mission_id}"))
        }
        self.assertEqual(
            {route.path.rsplit("/api/admin", 1)[-1] for route in routes.values()},
            protected_paths,
        )
        for route in routes.values():
            calls = [dependency.call for dependency in route.dependant.dependencies]
            self.assertIn(admin_routes._require_company_admin, calls)

    def test_legacy_importer_fails_closed_before_database_access(self):
        with self.assertRaisesRegex(RuntimeError, "legacy tenant-wide Excel importer is disabled"):
            legacy_importer.load_data([])

    def test_legacy_reset_script_is_disabled(self):
        import importlib.util
        reset_path = PATCH_ROOT / "scripts" / "reset_db.py"
        spec = importlib.util.spec_from_file_location("tymenaro_legacy_reset_db", reset_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with self.assertRaisesRegex(RuntimeError, "is disabled"):
            module.main()

if __name__ == "__main__":
    unittest.main(verbosity=2)
