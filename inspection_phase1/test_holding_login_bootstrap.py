from pathlib import Path
import sqlite3
from contextlib import contextmanager
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
import services.auth_service as auth


class HoldingLoginBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.master_path = root / "master.db"
        self.tenant_path = root / "tenant.db"

        with self.db_context(self.master_path) as db:
            db.executescript("""
                CREATE TABLE EmployeeDirectory (
                    TenantID INTEGER,
                    EmployeeID INTEGER,
                    NormalizedUsername TEXT
                );
                CREATE TABLE TenantDirectory (
                    TenantID INTEGER,
                    CompanyName TEXT,
                    CompanyCode TEXT,
                    Industry TEXT,
                    IsActive INTEGER,
                    DatabaseFile TEXT
                );
                CREATE TABLE AuthSession (
                    Token TEXT,
                    UserType TEXT,
                    SuperAdminID INTEGER,
                    TenantID INTEGER,
                    EmployeeID INTEGER,
                    CreatedAt TEXT,
                    ExpiresAt TEXT,
                    CompanyID INTEGER,
                    ContextType TEXT,
                    HoldingCompanyID INTEGER
                );
            """)
            db.execute(
                "INSERT INTO EmployeeDirectory VALUES (1, 7, 'h1admin')"
            )
            db.execute(
                "INSERT INTO TenantDirectory VALUES (1, 'Test Tenant', 'TEST', 'General', 1, 'tenant.db')"
            )

        with self.db_context(self.tenant_path) as db:
            db.executescript("""
                CREATE TABLE Tenant (TenantID INTEGER);
                INSERT INTO Tenant VALUES (1);

                CREATE TABLE Employee (
                    EmployeeID INTEGER,
                    Username TEXT,
                    IsActive INTEGER,
                    PasswordHash TEXT,
                    EmployeeName TEXT,
                    Classification TEXT,
                    CompanyID INTEGER
                );
                INSERT INTO Employee
                VALUES (7, 'H1Admin', 1, 'hashed', 'Holding Admin', 'Administrator', 20);

                CREATE TABLE Company (
                    CompanyID INTEGER,
                    TenantID INTEGER,
                    CompanyName TEXT,
                    CompanyCode TEXT,
                    CompanyType TEXT,
                    ParentCompanyID INTEGER,
                    IsActive INTEGER
                );

                CREATE TABLE CompanyRoleAssignment (
                    EmployeeID INTEGER,
                    CompanyID INTEGER,
                    RoleCode TEXT
                );

                INSERT INTO Company
                VALUES (20, 1, 'Test Holding', 'HOLD', 'holding', NULL, 1);

                INSERT INTO CompanyRoleAssignment
                VALUES (7, 20, 'holding_administrator');
            """)

        self.master_factory = lambda: self.connect(self.master_path)
        self.tenant_factory = lambda tenant_id: self.connect(self.tenant_path)

        self.patches = [
            patch.object(auth, "connect_master", side_effect=self.master_factory),
            patch.object(auth, "connect_tenant", side_effect=self.tenant_factory),
            patch.object(auth, "verify_password", return_value=True),
            patch.object(auth, "_create_session", return_value="test-login-token"),
        ]
        for item in self.patches:
            item.start()

    @staticmethod
    def connect(path):
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    @contextmanager
    def db_context(path):
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def login(self):
        return auth.login_employee("H1Admin", "test-password")

    def test_holding_admin_can_login_before_first_subsidiary(self):
        with patch.object(auth, "_eligible_companies", return_value=[]):
            with patch.object(auth, "_create_session", return_value="test-token") as create:
                result = self.login()

        self.assertEqual(result["token"], "test-token")
        self.assertFalse(result["requires_company_selection"])
        self.assertEqual(result["companies"], [])
        self.assertIsNone(result["selected_company"])
        self.assertNotIn("CompanyID", result["employee"])

        create.assert_called_once()
        args = create.call_args.kwargs
        self.assertEqual(args["context_type"], "holding_admin")
        self.assertIsNone(args["company_id"])
        self.assertEqual(args["holding_company_id"], 20)

    def test_standalone_employee_without_access_is_still_denied(self):
        with self.db_context(self.tenant_path) as db:
            db.execute("DELETE FROM CompanyRoleAssignment")

        with patch.object(auth, "_eligible_companies", return_value=[]):
            with self.assertRaises(HTTPException) as caught:
                self.login()

        self.assertEqual(caught.exception.status_code, 403)

    def test_inactive_holding_does_not_allow_holding_login(self):
        with self.db_context(self.tenant_path) as db:
            db.execute("UPDATE Company SET IsActive=0 WHERE CompanyID=20")

        with patch.object(auth, "_eligible_companies", return_value=[]):
            with self.assertRaises(HTTPException) as caught:
                self.login()

        self.assertEqual(caught.exception.status_code, 403)

    def test_holding_admin_with_subsidiary_access_still_enters_holding_dashboard(self):
        with self.db_context(self.tenant_path) as db:
            db.execute("""
                INSERT INTO Company
                VALUES (10, 1, 'Test Subsidiary', 'SUB', 'subsidiary', 20, 1)
            """)

        eligible = [{
            "CompanyID": 10,
            "CompanyName": "Test Subsidiary",
            "CompanyCode": "SUB",
            "CompanyType": "subsidiary",
            "AccessRole": "employee",
        }]

        with patch.object(auth, "_eligible_companies", return_value=eligible):
            with patch.object(auth, "_create_session", return_value="holding-token") as create:
                result = self.login()

        self.assertFalse(result["requires_company_selection"])
        self.assertEqual(result["companies"], eligible)
        self.assertIsNone(result["selected_company"])
        self.assertNotIn("CompanyID", result["employee"])

        args = create.call_args.kwargs
        self.assertIsNone(args["company_id"])
        self.assertEqual(args["context_type"], "holding_admin")
        self.assertEqual(args["holding_company_id"], 20)

    def test_existing_single_operational_company_login_is_preserved(self):
        with self.db_context(self.tenant_path) as db:
            db.execute(
                "DELETE FROM CompanyRoleAssignment WHERE CompanyID = 20"
            )
            db.execute("""
                INSERT INTO Company
                VALUES (10, 1, 'Test Subsidiary', 'SUB', 'subsidiary', 20, 1)
            """)
            db.execute("""
                INSERT INTO CompanyRoleAssignment
                VALUES (7, 10, 'employee')
            """)

        eligible = [{
            "CompanyID": 10,
            "CompanyName": "Test Subsidiary",
            "CompanyCode": "SUB",
            "CompanyType": "subsidiary",
            "AccessRole": "employee",
        }]

        with patch.object(auth, "_eligible_companies", return_value=eligible):
            with patch.object(auth, "_create_session", return_value="operational-token") as create:
                result = self.login()

        self.assertFalse(result["requires_company_selection"])
        self.assertEqual(result["selected_company"]["CompanyID"], 10)

        args = create.call_args.kwargs
        self.assertEqual(args["company_id"], 10)
        self.assertEqual(args["context_type"], "operational")
        self.assertIsNone(args["holding_company_id"])


if __name__ == "__main__":
    unittest.main()
