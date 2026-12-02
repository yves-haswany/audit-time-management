from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
import routes.holding_admin as holding


class HoldingAdminEndpointTests(unittest.TestCase):
    def setUp(self):
        self._open_connections = []
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.tenant_path = base / "tenant_fixture.db"
        self.master_path = base / "master_fixture.db"
        self._create_tenant()
        self._create_master()

        self.tenant_patch = patch.object(
            holding, "connect_tenant", side_effect=self._tenant_connection
        )
        self.master_patch = patch.object(
            holding, "connect_master", side_effect=self._master_connection
        )
        self.hash_patch = patch.object(
            holding, "hash_password", side_effect=lambda value: "HASHED:" + value
        )
        self.tenant_patch.start()
        self.master_patch.start()
        self.hash_patch.start()

        self.user = {
            "TenantID": 1,
            "HoldingCompanyID": 20,
            "EmployeeID": 7,
            "EmployeeName": "Holding Admin",
            "HoldingCompanyRole": "holding_administrator",
        }

    def tearDown(self):
        self.hash_patch.stop()
        self.master_patch.stop()
        self.tenant_patch.stop()
        for connection in self._open_connections:
            try:
                connection.close()
            except Exception:
                pass
        self.temp.cleanup()

    def _tenant_connection(self, tenant_id):
        self.assertEqual(tenant_id, 1)
        db = sqlite3.connect(self.tenant_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        self._open_connections.append(db)
        return db

    def _master_connection(self):
        db = sqlite3.connect(self.master_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        self._open_connections.append(db)
        return db

    def _create_tenant(self):
        db = sqlite3.connect(self.tenant_path)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE Tenant (
                TenantID INTEGER PRIMARY KEY,
                CompanyName TEXT NOT NULL,
                Industry TEXT NOT NULL,
                IsActive INTEGER DEFAULT 1
            );

            CREATE TABLE Company (
                CompanyID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
                ParentCompanyID INTEGER REFERENCES Company(CompanyID),
                CompanyName TEXT NOT NULL,
                CompanyCode TEXT NOT NULL,
                CompanyType TEXT NOT NULL,
                IsActive INTEGER NOT NULL DEFAULT 1,
                UNIQUE(TenantID, CompanyCode),
                UNIQUE(TenantID, CompanyName)
            );

            CREATE TABLE Employee (
                EmployeeID INTEGER PRIMARY KEY AUTOINCREMENT,
                TenantID INTEGER NOT NULL,
                EmployeeName TEXT NOT NULL,
                LoginCode TEXT NOT NULL,
                Username TEXT NOT NULL,
                PasswordHash TEXT NOT NULL,
                IsActive INTEGER DEFAULT 1,
                IsTeamLead INTEGER DEFAULT 0,
                Classification TEXT,
                TeamLeader TEXT,
                CompanyID INTEGER REFERENCES Company(CompanyID),
                TeamLeaderEmployeeID INTEGER REFERENCES Employee(EmployeeID),
                UNIQUE(TenantID, EmployeeName)
            );
            CREATE UNIQUE INDEX ux_emp_uname ON Employee(LOWER(Username));

            CREATE TABLE EmployeeCompanyAccess (
                EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
                CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
                IsActive INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(EmployeeID, CompanyID)
            );

            CREATE TABLE CompanyRoleAssignment (
                AssignmentID INTEGER PRIMARY KEY AUTOINCREMENT,
                EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
                CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
                RoleCode TEXT NOT NULL,
                UNIQUE(EmployeeID, CompanyID)
            );

            CREATE TABLE CompanyTeamMember (
                TeamID INTEGER,
                TenantID INTEGER,
                CompanyID INTEGER,
                EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID)
            );

            CREATE TABLE Token (
                Token TEXT PRIMARY KEY,
                EmployeeID INTEGER NOT NULL
            );

            CREATE TABLE Industry (
                IndustryID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                ClientType TEXT NOT NULL,
                Industry TEXT NOT NULL
            );

            CREATE TABLE Client (
                ClientID INTEGER PRIMARY KEY AUTOINCREMENT,
                TenantID INTEGER,
                CustomerName TEXT NOT NULL,
                IDHonorary TEXT,
                Contact TEXT,
                Email TEXT,
                Phone TEXT,
                Phone2 TEXT,
                Address TEXT,
                Building TEXT,
                Street TEXT,
                City TEXT,
                Region TEXT,
                Country TEXT,
                Nationality TEXT,
                ClientType TEXT,
                TeamLeader TEXT,
                IndustryID INTEGER,
                CompanyID INTEGER
            );

            INSERT INTO Tenant VALUES (1, 'Fixture Tenant', 'Professional Services', 1);
            INSERT INTO Company VALUES
                (20, 1, NULL, 'Fixture Holding', 'HOLD20', 'holding', 1),
                (10, 1, 20, 'Subsidiary One', 'SUB10', 'subsidiary', 1),
                (11, 1, 20, 'Subsidiary Two', 'SUB11', 'subsidiary', 1),
                (30, 1, NULL, 'Other Holding', 'HOLD30', 'holding', 1),
                (31, 1, 30, 'Other Subsidiary', 'SUB31', 'subsidiary', 1),
                (40, 1, NULL, 'Standalone Company', 'STAND40', 'standalone', 1);

            INSERT INTO Employee
                (EmployeeID, TenantID, EmployeeName, LoginCode, Username,
                 PasswordHash, CompanyID)
            VALUES
                (7, 1, 'Holding Admin', 'admin', 'admin', 'HASH', 20),
                (8, 1, 'Holding Employee', 'staff', 'staff', 'HASH', 20),
                (9, 1, 'Other Holding Employee', 'other', 'other', 'HASH', 30),
                (10, 1, 'Standalone Employee', 'solo', 'solo', 'HASH', 40);

            INSERT INTO CompanyRoleAssignment(EmployeeID, CompanyID, RoleCode)
            VALUES (7, 20, 'holding_administrator');

            INSERT INTO EmployeeCompanyAccess(EmployeeID, CompanyID, IsActive)
            VALUES (8, 10, 1);

            INSERT INTO CompanyRoleAssignment(EmployeeID, CompanyID, RoleCode)
            VALUES (8, 10, 'employee');

            INSERT INTO Industry
                (IndustryID, TenantID, ClientType, Industry)
            VALUES
                (1, 1, 'Corporate', 'Shared Industry'),
                (3, 2, 'Corporate', 'Other Tenant Industry');

            INSERT INTO Client(TenantID, CustomerName, CompanyID)
            VALUES
                (1, 'Shared Existing Client', NULL),
                (1, 'Subsidiary-only Client', 10);
        """)
        db.commit()
        db.close()

    def _create_master(self):
        db = sqlite3.connect(self.master_path)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE TenantDirectory (
                TenantID INTEGER PRIMARY KEY
            );
            INSERT INTO TenantDirectory VALUES (1);

            CREATE TABLE AuthSession (
                Token TEXT PRIMARY KEY,
                TenantID INTEGER,
                EmployeeID INTEGER
            );

            CREATE TABLE EmployeeDirectory (
                NormalizedUsername TEXT NOT NULL COLLATE BINARY PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                EmployeeID INTEGER NOT NULL,
                CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(TenantID, EmployeeID),
                FOREIGN KEY(TenantID) REFERENCES TenantDirectory(TenantID)
            );

            INSERT INTO EmployeeDirectory
                (NormalizedUsername, TenantID, EmployeeID)
            VALUES
                ('admin', 1, 7),
                ('staff', 1, 8),
                ('other', 1, 9),
                ('solo', 1, 10),
                ('reserved', 1, 99);
        """)
        db.commit()
        db.close()

    def _tenant_rows(self, sql, params=()):
        with self._tenant_connection(1) as db:
            return db.execute(sql, params).fetchall()

    def test_create_subsidiary_under_current_holding(self):
        from routes.holding_admin import SubsidiaryIn
        result = holding.create_subsidiary(
            SubsidiaryIn(CompanyName="New Subsidiary", CompanyCode="NEW-SUB"),
            self.user,
        )
        self.assertTrue(result["ok"])
        row = self._tenant_rows(
            "SELECT * FROM Company WHERE CompanyID=?", (result["CompanyID"],)
        )[0]
        self.assertEqual(row["ParentCompanyID"], 20)
        self.assertEqual(row["CompanyType"], "subsidiary")

    def test_create_employee_with_access_to_multiple_subsidiaries(self):
        from routes.holding_admin import HoldingEmployeeIn
        result = holding.create_holding_employee(
            HoldingEmployeeIn(
                EmployeeName="Multi Company Staff",
                Username="multi.staff",
                Password="long-password",
                CompanyIDs=[10, 11],
            ),
            self.user,
        )
        employee_id = result["EmployeeID"]
        employee = self._tenant_rows(
            "SELECT * FROM Employee WHERE EmployeeID=?", (employee_id,)
        )[0]
        self.assertEqual(employee["CompanyID"], 20)
        self.assertEqual(employee["PasswordHash"], "HASHED:long-password")

        access = self._tenant_rows(
            "SELECT CompanyID FROM EmployeeCompanyAccess WHERE EmployeeID=? ORDER BY CompanyID",
            (employee_id,),
        )
        self.assertEqual([row["CompanyID"] for row in access], [10, 11])

        roles = self._tenant_rows(
            "SELECT CompanyID, RoleCode FROM CompanyRoleAssignment WHERE EmployeeID=? ORDER BY CompanyID",
            (employee_id,),
        )
        self.assertEqual(
            [(row["CompanyID"], row["RoleCode"]) for row in roles],
            [(10, "employee"), (11, "employee")],
        )

        with self._master_connection() as db:
            directory = db.execute(
                "SELECT * FROM EmployeeDirectory WHERE NormalizedUsername='multi.staff'"
            ).fetchone()
        self.assertIsNotNone(directory)
        self.assertEqual(directory["TenantID"], 1)
        self.assertEqual(directory["EmployeeID"], employee_id)

    def test_employee_creation_rejects_subsidiary_of_another_holding(self):
        from routes.holding_admin import HoldingEmployeeIn
        payload = HoldingEmployeeIn(
            EmployeeName="Wrong Holding Staff",
            Username="wrong.staff",
            Password="long-password",
            CompanyIDs=[31],
        )
        with self.assertRaises(HTTPException) as caught:
            holding.create_holding_employee(payload, self.user)
        self.assertEqual(caught.exception.status_code, 404)

    def test_grant_access_to_employee_in_same_holding(self):
        from routes.holding_admin import EmployeeAccessIn
        result = holding.grant_employee_access(
            8, EmployeeAccessIn(CompanyID=11), self.user
        )
        self.assertTrue(result["ok"])
        row = self._tenant_rows(
            "SELECT IsActive FROM EmployeeCompanyAccess WHERE EmployeeID=8 AND CompanyID=11"
        )[0]
        self.assertEqual(row["IsActive"], 1)

    def test_grant_access_rejects_employee_of_another_holding(self):
        from routes.holding_admin import EmployeeAccessIn
        with self.assertRaises(HTTPException) as caught:
            holding.grant_employee_access(
                9, EmployeeAccessIn(CompanyID=10), self.user
            )
        self.assertEqual(caught.exception.status_code, 404)

    def test_grant_access_rejects_standalone_employee(self):
        from routes.holding_admin import EmployeeAccessIn
        with self.assertRaises(HTTPException) as caught:
            holding.grant_employee_access(
                10, EmployeeAccessIn(CompanyID=10), self.user
            )
        self.assertEqual(caught.exception.status_code, 404)

    def test_delegate_admin_only_after_active_access(self):
        from routes.holding_admin import SubsidiaryRoleIn
        result = holding.delegate_subsidiary_admin(
            8, 10, SubsidiaryRoleIn(), self.user
        )
        self.assertTrue(result["ok"])
        row = self._tenant_rows(
            "SELECT RoleCode FROM CompanyRoleAssignment WHERE EmployeeID=8 AND CompanyID=10"
        )[0]
        self.assertEqual(row["RoleCode"], "subsidiary_administrator")

    def test_delegate_admin_rejects_employee_without_access(self):
        from routes.holding_admin import SubsidiaryRoleIn
        with self.assertRaises(HTTPException) as caught:
            holding.delegate_subsidiary_admin(
                9, 10, SubsidiaryRoleIn(), self.user
            )
        self.assertEqual(caught.exception.status_code, 404)

    def test_shared_client_accepts_tenant_shared_industry_and_null_company(self):
        from routes.holding_admin import SharedClientIn
        result = holding.create_shared_client(
            SharedClientIn(CustomerName="New Shared Client", IndustryID=1),
            self.user,
        )
        self.assertTrue(result["SharedAcrossTenant"])
        row = self._tenant_rows(
            "SELECT TenantID, IndustryID, CompanyID FROM Client WHERE ClientID=?",
            (result["ClientID"],),
        )[0]
        self.assertEqual(row["TenantID"], 1)
        self.assertEqual(row["IndustryID"], 1)
        self.assertIsNone(row["CompanyID"])

    def test_shared_client_rejects_unknown_industry(self):
        from routes.holding_admin import SharedClientIn
        with self.assertRaises(HTTPException) as caught:
            holding.create_shared_client(
                SharedClientIn(CustomerName="Invalid Industry Client", IndustryID=2),
                self.user,
            )
        self.assertEqual(caught.exception.status_code, 400)

    def test_shared_client_rejects_other_tenant_industry(self):
        from routes.holding_admin import SharedClientIn
        with self.assertRaises(HTTPException) as caught:
            holding.create_shared_client(
                SharedClientIn(CustomerName="Other Tenant Client", IndustryID=3),
                self.user,
            )
        self.assertEqual(caught.exception.status_code, 400)

    def test_shared_client_listing_excludes_subsidiary_specific_clients(self):
        result = holding.list_shared_clients(self.user)
        names = [row["CustomerName"] for row in result["clients"]]
        self.assertIn("Shared Existing Client", names)
        self.assertNotIn("Subsidiary-only Client", names)

    def test_overview_excludes_subsidiary_specific_clients(self):
        result = holding.holding_overview(self.user)
        names = [row["CustomerName"] for row in result["clients"]]
        self.assertIn("Shared Existing Client", names)
        self.assertNotIn("Subsidiary-only Client", names)


    def test_holding_employee_profile_edit_preserves_password_roles_and_access(self):
        from routes.holding_admin import HoldingEmployeeUpdateIn

        before_roles = self._tenant_rows(
            "SELECT CompanyID, RoleCode FROM CompanyRoleAssignment "
            "WHERE EmployeeID=8 ORDER BY CompanyID"
        )
        before_access = self._tenant_rows(
            "SELECT CompanyID, IsActive FROM EmployeeCompanyAccess "
            "WHERE EmployeeID=8 ORDER BY CompanyID"
        )

        result = holding.update_holding_employee(
            8,
            HoldingEmployeeUpdateIn(
                EmployeeName="Updated Holding Employee",
                Username="staff",
            ),
            self.user,
        )

        self.assertTrue(result["ok"])
        employee = self._tenant_rows(
            "SELECT EmployeeName, Username, LoginCode, PasswordHash "
            "FROM Employee WHERE EmployeeID=8"
        )[0]
        self.assertEqual(employee["EmployeeName"], "Updated Holding Employee")
        self.assertEqual(employee["Username"], "staff")
        self.assertEqual(employee["LoginCode"], "staff")
        self.assertEqual(employee["PasswordHash"], "HASH")

        after_roles = self._tenant_rows(
            "SELECT CompanyID, RoleCode FROM CompanyRoleAssignment "
            "WHERE EmployeeID=8 ORDER BY CompanyID"
        )
        after_access = self._tenant_rows(
            "SELECT CompanyID, IsActive FROM EmployeeCompanyAccess "
            "WHERE EmployeeID=8 ORDER BY CompanyID"
        )
        self.assertEqual([tuple(r) for r in after_roles],
                         [tuple(r) for r in before_roles])
        self.assertEqual([tuple(r) for r in after_access],
                         [tuple(r) for r in before_access])

    def test_holding_employee_username_edit_updates_central_directory(self):
        from routes.holding_admin import HoldingEmployeeUpdateIn

        result = holding.update_holding_employee(
            8,
            HoldingEmployeeUpdateIn(
                EmployeeName="Renamed Staff",
                Username="renamed.staff",
            ),
            self.user,
        )

        self.assertTrue(result["ok"])
        employee = self._tenant_rows(
            "SELECT Username, LoginCode, PasswordHash "
            "FROM Employee WHERE EmployeeID=8"
        )[0]
        self.assertEqual(employee["Username"], "renamed.staff")
        self.assertEqual(employee["LoginCode"], "renamed.staff")
        self.assertEqual(employee["PasswordHash"], "HASH")

        with self._master_connection() as master:
            row = master.execute(
                "SELECT TenantID, EmployeeID FROM EmployeeDirectory "
                "WHERE NormalizedUsername='renamed.staff'"
            ).fetchone()

        self.assertIsNotNone(row)
        self.assertEqual((row["TenantID"], row["EmployeeID"]), (1, 8))

    def test_holding_employee_password_changes_when_supplied(self):
        from routes.holding_admin import HoldingEmployeeUpdateIn

        result = holding.update_holding_employee(
            8,
            HoldingEmployeeUpdateIn(
                EmployeeName="Password Updated Staff",
                Username="staff",
                Password="new-secure-password",
            ),
            self.user,
        )

        self.assertTrue(result["ok"])
        employee = self._tenant_rows(
            "SELECT PasswordHash FROM Employee WHERE EmployeeID=8"
        )[0]
        self.assertEqual(employee["PasswordHash"], "HASHED:new-secure-password")

    def test_holding_employee_edit_rejects_employee_outside_holding(self):
        from routes.holding_admin import HoldingEmployeeUpdateIn

        payload = HoldingEmployeeUpdateIn(
            EmployeeName="Unauthorized Edit",
            Username="unauthorized",
        )

        for employee_id in (9, 10):
            with self.subTest(employee_id=employee_id):
                with self.assertRaises(HTTPException) as caught:
                    holding.update_holding_employee(
                        employee_id, payload, self.user
                    )
                self.assertEqual(caught.exception.status_code, 404)

    def test_holding_employee_edit_rejects_tenant_username_collision(self):
        from routes.holding_admin import HoldingEmployeeUpdateIn

        payload = HoldingEmployeeUpdateIn(
            EmployeeName="Collision Attempt",
            Username="admin",
        )

        with self.assertRaises(HTTPException) as caught:
            holding.update_holding_employee(8, payload, self.user)

        self.assertEqual(caught.exception.status_code, 409)

    def test_holding_employee_edit_rejects_central_directory_collision(self):
        from routes.holding_admin import HoldingEmployeeUpdateIn

        payload = HoldingEmployeeUpdateIn(
            EmployeeName="Collision Attempt",
            Username="reserved",
        )

        with self.assertRaises(HTTPException) as caught:
            holding.update_holding_employee(8, payload, self.user)

        self.assertEqual(caught.exception.status_code, 409)


    # ---------------------------------------------------------------
    # Holding employee lifecycle
    # ---------------------------------------------------------------

    def test_holding_employee_lifecycle_rejects_self_deactivation(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self.assertRaises(HTTPException) as caught:
            holding.holding_employee_lifecycle(
                7, HoldingLifecycleIn(Action="deactivate"), self.user
            )

        self.assertEqual(caught.exception.status_code, 403)
        employee = self._tenant_rows(
            "SELECT IsActive FROM Employee WHERE EmployeeID=7"
        )[0]
        self.assertEqual(employee["IsActive"], 1)

    def test_holding_employee_lifecycle_rejects_self_deletion(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self.assertRaises(HTTPException) as caught:
            holding.holding_employee_lifecycle(
                7, HoldingLifecycleIn(Action="delete"), self.user
            )

        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(
            len(self._tenant_rows(
                "SELECT EmployeeID FROM Employee WHERE EmployeeID=7"
            )),
            1,
        )

    def test_holding_employee_deactivation_preserves_profile_roles_and_access(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute(
                "INSERT INTO Token(Token, EmployeeID) VALUES ('tenant-token-8', 8)"
            )
            db.commit()

        with self._master_connection() as db:
            db.execute(
                "INSERT INTO AuthSession(Token, TenantID, EmployeeID) "
                "VALUES ('master-token-8', 1, 8)"
            )
            db.commit()

        before = self._tenant_rows(
            "SELECT EmployeeName, Username, PasswordHash, CompanyID "
            "FROM Employee WHERE EmployeeID=8"
        )[0]
        roles_before = self._tenant_rows(
            "SELECT CompanyID, RoleCode FROM CompanyRoleAssignment "
            "WHERE EmployeeID=8 ORDER BY CompanyID"
        )
        access_before = self._tenant_rows(
            "SELECT CompanyID, IsActive FROM EmployeeCompanyAccess "
            "WHERE EmployeeID=8 ORDER BY CompanyID"
        )

        result = holding.holding_employee_lifecycle(
            8, HoldingLifecycleIn(Action="deactivate"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "deactivate")

        employee = self._tenant_rows(
            "SELECT IsActive, EmployeeName, Username, PasswordHash, CompanyID "
            "FROM Employee WHERE EmployeeID=8"
        )[0]
        self.assertEqual(employee["IsActive"], 0)
        self.assertEqual(
            tuple(employee[k] for k in (
                "EmployeeName", "Username", "PasswordHash", "CompanyID"
            )),
            tuple(before[k] for k in (
                "EmployeeName", "Username", "PasswordHash", "CompanyID"
            )),
        )

        self.assertEqual(
            [tuple(r) for r in self._tenant_rows(
                "SELECT CompanyID, RoleCode FROM CompanyRoleAssignment "
                "WHERE EmployeeID=8 ORDER BY CompanyID"
            )],
            [tuple(r) for r in roles_before],
        )
        self.assertEqual(
            [tuple(r) for r in self._tenant_rows(
                "SELECT CompanyID, IsActive FROM EmployeeCompanyAccess "
                "WHERE EmployeeID=8 ORDER BY CompanyID"
            )],
            [tuple(r) for r in access_before],
        )
        self.assertEqual(
            self._tenant_rows(
                "SELECT Token FROM Token WHERE EmployeeID=8"
            ),
            [],
        )

        with self._master_connection() as db:
            self.assertIsNone(db.execute(
                "SELECT Token FROM AuthSession WHERE Token='master-token-8'"
            ).fetchone())

    def test_holding_employee_can_be_reactivated(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute(
                "UPDATE Employee SET IsActive=0 WHERE EmployeeID=8"
            )
            db.commit()

        result = holding.holding_employee_lifecycle(
            8, HoldingLifecycleIn(Action="activate"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "activate")
        self.assertEqual(
            self._tenant_rows(
                "SELECT IsActive FROM Employee WHERE EmployeeID=8"
            )[0]["IsActive"],
            1,
        )

    def test_holding_employee_lifecycle_rejects_employee_outside_holding(self):
        from routes.holding_admin import HoldingLifecycleIn

        for employee_id in (9, 10):
            with self.subTest(employee_id=employee_id):
                with self.assertRaises(HTTPException) as caught:
                    holding.holding_employee_lifecycle(
                        employee_id,
                        HoldingLifecycleIn(Action="deactivate"),
                        self.user,
                    )
                self.assertEqual(caught.exception.status_code, 404)

    def test_holding_employee_permanent_delete_is_blocked_by_mission_task_history(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute("""
                CREATE TABLE MissionTask (
                    TaskID INTEGER PRIMARY KEY,
                    EmployeeID INTEGER,
                    CompanyID INTEGER
                )
            """)
            db.execute(
                "INSERT INTO MissionTask(TaskID, EmployeeID, CompanyID) "
                "VALUES (1, 8, 10)"
            )
            db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_employee_lifecycle(
                8, HoldingLifecycleIn(Action="delete"), self.user
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("MissionTask", str(caught.exception.detail))
        self.assertEqual(
            self._tenant_rows(
                "SELECT EmployeeID FROM Employee WHERE EmployeeID=8"
            )[0]["EmployeeID"],
            8,
        )

    def test_holding_employee_permanent_delete_removes_employee_and_directory(self):
        from routes.holding_admin import HoldingLifecycleIn

        result = holding.holding_employee_lifecycle(
            8, HoldingLifecycleIn(Action="delete"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "delete")
        self.assertEqual(
            self._tenant_rows(
                "SELECT EmployeeID FROM Employee WHERE EmployeeID=8"
            ),
            [],
        )
        self.assertEqual(
            self._tenant_rows(
                "SELECT EmployeeID FROM EmployeeCompanyAccess WHERE EmployeeID=8"
            ),
            [],
        )
        self.assertEqual(
            self._tenant_rows(
                "SELECT EmployeeID FROM CompanyRoleAssignment WHERE EmployeeID=8"
            ),
            [],
        )

        with self._master_connection() as db:
            self.assertIsNone(db.execute(
                "SELECT EmployeeID FROM EmployeeDirectory "
                "WHERE TenantID=1 AND EmployeeID=8"
            ).fetchone())

    # ---------------------------------------------------------------
    # Holding subsidiary lifecycle
    # ---------------------------------------------------------------

    def test_holding_subsidiary_edit_updates_only_selected_subsidiary(self):
        from routes.holding_admin import SubsidiaryUpdateIn

        result = holding.update_holding_subsidiary(
            11,
            SubsidiaryUpdateIn(
                CompanyName="Renamed Subsidiary",
                CompanyCode="RENAMED11",
            ),
            self.user,
        )

        self.assertTrue(result["ok"])
        row = self._tenant_rows(
            "SELECT CompanyName, CompanyCode, ParentCompanyID, CompanyType "
            "FROM Company WHERE CompanyID=11"
        )[0]
        self.assertEqual(row["CompanyName"], "Renamed Subsidiary")
        self.assertEqual(row["CompanyCode"], "RENAMED11")
        self.assertEqual(row["ParentCompanyID"], 20)
        self.assertEqual(row["CompanyType"], "subsidiary")

    def test_holding_subsidiary_edit_rejects_another_holdings_subsidiary(self):
        from routes.holding_admin import SubsidiaryUpdateIn

        with self.assertRaises(HTTPException) as caught:
            holding.update_holding_subsidiary(
                31,
                SubsidiaryUpdateIn(
                    CompanyName="Unauthorized Rename",
                    CompanyCode="UNAUTH31",
                ),
                self.user,
            )

        self.assertEqual(caught.exception.status_code, 404)

    def test_holding_subsidiary_deactivation_preserves_company_and_access(self):
        from routes.holding_admin import HoldingLifecycleIn

        result = holding.holding_subsidiary_lifecycle(
            10, HoldingLifecycleIn(Action="deactivate"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "deactivate")
        company = self._tenant_rows(
            "SELECT IsActive FROM Company WHERE CompanyID=10"
        )[0]
        self.assertEqual(company["IsActive"], 0)

        access = self._tenant_rows(
            "SELECT IsActive FROM EmployeeCompanyAccess "
            "WHERE EmployeeID=8 AND CompanyID=10"
        )[0]
        self.assertEqual(access["IsActive"], 1)

    def test_holding_subsidiary_can_be_reactivated(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute(
                "UPDATE Company SET IsActive=0 WHERE CompanyID=10"
            )
            db.commit()

        result = holding.holding_subsidiary_lifecycle(
            10, HoldingLifecycleIn(Action="activate"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(
            self._tenant_rows(
                "SELECT IsActive FROM Company WHERE CompanyID=10"
            )[0]["IsActive"],
            1,
        )

    def test_holding_subsidiary_permanent_delete_is_blocked_by_employee_access(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self.assertRaises(HTTPException) as caught:
            holding.holding_subsidiary_lifecycle(
                10, HoldingLifecycleIn(Action="delete"), self.user
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("EmployeeCompanyAccess", str(caught.exception.detail))
        self.assertEqual(
            self._tenant_rows(
                "SELECT CompanyID FROM Company WHERE CompanyID=10"
            )[0]["CompanyID"],
            10,
        )

    def test_holding_subsidiary_permanent_delete_succeeds_without_dependencies(self):
        from routes.holding_admin import HoldingLifecycleIn

        result = holding.holding_subsidiary_lifecycle(
            11, HoldingLifecycleIn(Action="delete"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "delete")
        self.assertEqual(
            self._tenant_rows(
                "SELECT CompanyID FROM Company WHERE CompanyID=11"
            ),
            [],
        )

    # ---------------------------------------------------------------
    # Holding shared-client lifecycle
    # ---------------------------------------------------------------

    def test_holding_shared_client_edit_preserves_shared_ownership(self):
        from routes.holding_admin import SharedClientIn

        result = holding.update_holding_shared_client(
            1,
            SharedClientIn(
                CustomerName="Updated Shared Client",
                IndustryID=1,
            ),
            self.user,
        )

        self.assertTrue(result["ok"])
        row = self._tenant_rows(
            "SELECT CustomerName, TenantID, CompanyID "
            "FROM Client WHERE ClientID=1"
        )[0]
        self.assertEqual(row["CustomerName"], "Updated Shared Client")
        self.assertEqual(row["TenantID"], 1)
        self.assertIsNone(row["CompanyID"])

    def test_holding_shared_client_edit_rejects_subsidiary_client(self):
        from routes.holding_admin import SharedClientIn

        with self.assertRaises(HTTPException) as caught:
            holding.update_holding_shared_client(
                2,
                SharedClientIn(
                    CustomerName="Should Not Update",
                    IndustryID=1,
                ),
                self.user,
            )

        self.assertEqual(caught.exception.status_code, 404)

    def test_holding_shared_client_deactivation_preserves_record(self):
        from routes.holding_admin import HoldingLifecycleIn

        result = holding.holding_shared_client_lifecycle(
            1, HoldingLifecycleIn(Action="deactivate"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "deactivate")

        row = self._tenant_rows(
            "SELECT CustomerName, CompanyID, IsActive "
            "FROM Client WHERE ClientID=1"
        )[0]
        self.assertEqual(row["CustomerName"], "Shared Existing Client")
        self.assertIsNone(row["CompanyID"])
        self.assertEqual(row["IsActive"], 0)

        listing = holding.list_shared_clients(self.user)
        self.assertNotIn(
            "Shared Existing Client",
            [client["CustomerName"] for client in listing["clients"]],
        )

    def test_holding_shared_client_can_be_reactivated(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute(
                "ALTER TABLE Client ADD COLUMN IsActive INTEGER NOT NULL DEFAULT 1"
            )
            db.execute(
                "UPDATE Client SET IsActive=0 WHERE ClientID=1"
            )
            db.commit()

        result = holding.holding_shared_client_lifecycle(
            1, HoldingLifecycleIn(Action="activate"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(
            self._tenant_rows(
                "SELECT IsActive FROM Client WHERE ClientID=1"
            )[0]["IsActive"],
            1,
        )

    def test_holding_shared_client_permanent_delete_is_blocked_by_mission_history(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute("""
                CREATE TABLE Mission (
                    MissionID INTEGER PRIMARY KEY,
                    TenantID INTEGER,
                    CustomerName TEXT,
                    IDHonorary TEXT,
                    CompanyID INTEGER
                )
            """)
            db.execute("""
                INSERT INTO Mission(
                    MissionID, TenantID, CustomerName, IDHonorary
                )
                VALUES (1, 1, 'Shared Existing Client', NULL)
            """)
            db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_shared_client_lifecycle(
                1, HoldingLifecycleIn(Action="delete"), self.user
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("mission record", str(caught.exception.detail))
        self.assertEqual(
            self._tenant_rows(
                "SELECT ClientID FROM Client WHERE ClientID=1"
            )[0]["ClientID"],
            1,
        )

    def test_holding_shared_client_permanent_delete_succeeds_without_history(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute("""
                CREATE TABLE Mission (
                    MissionID INTEGER PRIMARY KEY,
                    TenantID INTEGER,
                    CustomerName TEXT,
                    IDHonorary TEXT,
                    CompanyID INTEGER
                )
            """)
            db.commit()

        result = holding.holding_shared_client_lifecycle(
            1, HoldingLifecycleIn(Action="delete"), self.user
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["Action"], "delete")
        self.assertEqual(
            self._tenant_rows(
                "SELECT ClientID FROM Client WHERE ClientID=1"
            ),
            [],
        )


    def test_holding_employee_delete_checks_team_leader_references(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute(
                "UPDATE Employee SET TeamLeaderEmployeeID=8 WHERE EmployeeID=7"
            )
            db.execute("""
                CREATE TABLE CompanyTeam (
                    TeamID INTEGER PRIMARY KEY,
                    TenantID INTEGER,
                    CompanyID INTEGER,
                    LeaderEmployeeID INTEGER
                )
            """)
            db.execute("""
                INSERT INTO CompanyTeam(
                    TeamID, TenantID, CompanyID, LeaderEmployeeID
                ) VALUES (1, 1, 10, 8)
            """)
            db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_employee_lifecycle(
                8, HoldingLifecycleIn(Action="delete"), self.user
            )

        self.assertEqual(caught.exception.status_code, 409)
        detail = str(caught.exception.detail)
        self.assertIn("Employee.TeamLeaderEmployeeID", detail)
        self.assertIn("CompanyTeam.LeaderEmployeeID", detail)
        self.assertEqual(
            self._tenant_rows(
                "SELECT EmployeeID FROM Employee WHERE EmployeeID=8"
            )[0]["EmployeeID"],
            8,
        )

    def test_holding_subsidiary_delete_is_blocked_by_child_subsidiary(self):
        from routes.holding_admin import HoldingLifecycleIn

        with self._tenant_connection(1) as db:
            db.execute("""
                INSERT INTO Company(
                    CompanyID, TenantID, ParentCompanyID,
                    CompanyName, CompanyCode, CompanyType, IsActive
                ) VALUES (
                    12, 1, 11, 'Nested Subsidiary',
                    'NEST12', 'subsidiary', 1
                )
            """)
            db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_subsidiary_lifecycle(
                11, HoldingLifecycleIn(Action="delete"), self.user
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("Company.ParentCompanyID", str(caught.exception.detail))
        self.assertEqual(
            self._tenant_rows(
                "SELECT CompanyID FROM Company WHERE CompanyID=11"
            )[0]["CompanyID"],
            11,
        )
        self.assertEqual(
            self._tenant_rows(
                "SELECT ParentCompanyID FROM Company WHERE CompanyID=12"
            )[0]["ParentCompanyID"],
            11,
        )



if __name__ == "__main__":
    unittest.main()


    def test_shared_client_delete_is_blocked_by_id_number_mission_history(self):
        db = self._tenant_connection()
        db.execute("""
            CREATE TABLE Mission (
                MissionID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                CustomerName TEXT,
                IDHonorary TEXT
            )
        """)
        db.execute("""
            INSERT INTO Mission (TenantID, CustomerName, IDHonorary)
            VALUES (1, 'Different Name', 'CLIENT-ID-001')
        """)
        db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_shared_client_lifecycle(
                1,
                holding.HoldingLifecycleIn(Action="delete"),
                self.user,
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("mission record", str(caught.exception.detail).lower())
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM Client WHERE ClientID=1").fetchone()[0],
            1,
        )

    def test_shared_client_delete_is_blocked_by_nonstandard_foreign_key(self):
        db = self._tenant_connection()
        db.execute("""
            CREATE TABLE ClientHistory (
                HistoryID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                CustomerID INTEGER NOT NULL,
                FOREIGN KEY (CustomerID) REFERENCES Client(ClientID)
            )
        """)
        db.execute("""
            INSERT INTO ClientHistory (TenantID, CustomerID)
            VALUES (1, 1)
        """)
        db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_shared_client_lifecycle(
                1,
                holding.HoldingLifecycleIn(Action="delete"),
                self.user,
            )

        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("ClientHistory.CustomerID", str(caught.exception.detail))
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM Client WHERE ClientID=1").fetchone()[0],
            1,
        )

    def test_employee_permanent_delete_rolls_back_if_master_directory_delete_fails(self):
        tenant_db = self._tenant_connection()
        master_db = self._master_connection()

        # Employee 8 has active subsidiary access and role records. Those
        # disposable records are removed inside the same transaction as
        # the Employee and central-directory rows.
        original_employee = tenant_db.execute("""
            SELECT EmployeeID, EmployeeName, Username, IsActive
            FROM Employee WHERE EmployeeID=8
        """).fetchone()
        self.assertIsNotNone(original_employee)

        original_directory = master_db.execute("""
            SELECT TenantID, EmployeeID
            FROM EmployeeDirectory
            WHERE TenantID=1 AND EmployeeID=8
        """).fetchone()
        self.assertIsNotNone(original_directory)

        # Simulate a master-directory write failure with a trigger.
        master_db.execute("""
            CREATE TRIGGER block_employee_directory_delete
            BEFORE DELETE ON EmployeeDirectory
            WHEN OLD.TenantID = 1 AND OLD.EmployeeID = 8
            BEGIN
                SELECT RAISE(ABORT, 'simulated central directory failure');
            END
        """)
        master_db.commit()

        with self.assertRaises(HTTPException) as caught:
            holding.holding_employee_lifecycle(
                8,
                holding.HoldingLifecycleIn(Action="delete"),
                self.user,
            )

        self.assertEqual(caught.exception.status_code, 409)

        # Both tenant and master records must remain after the failed
        # attached-database transaction.
        current_employee = tenant_db.execute("""
            SELECT EmployeeID, EmployeeName, Username, IsActive
            FROM Employee WHERE EmployeeID=8
        """).fetchone()
        current_directory = master_db.execute("""
            SELECT TenantID, EmployeeID
            FROM EmployeeDirectory
            WHERE TenantID=1 AND EmployeeID=8
        """).fetchone()

        self.assertEqual(tuple(current_employee), tuple(original_employee))
        self.assertEqual(tuple(current_directory), tuple(original_directory))
        self.assertEqual(
            tenant_db.execute("""
                SELECT COUNT(*) FROM EmployeeCompanyAccess
                WHERE EmployeeID=8
            """).fetchone()[0],
            1,
        )
