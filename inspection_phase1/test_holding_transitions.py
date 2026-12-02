from pathlib import Path
from datetime import datetime, timedelta
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
import services.auth_service as auth
import core.dependencies as deps


class HoldingTransitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.master_path = root / "master_test.db"
        self.tenant_path = root / "tenant_test.db"

        expires = (datetime.utcnow() + timedelta(hours=2)).isoformat()

        with self.fixture_db(self.master_path) as db:
            db.execute("""
                CREATE TABLE TenantDirectory (
                    TenantID INTEGER PRIMARY KEY,
                    IsActive INTEGER
                )
            """)
            db.execute("""
                CREATE TABLE AuthSession (
                    Token TEXT PRIMARY KEY,
                    UserType TEXT,
                    TenantID INTEGER,
                    EmployeeID INTEGER,
                    CompanyID INTEGER,
                    ContextType TEXT,
                    HoldingCompanyID INTEGER,
                    ExpiresAt TEXT
                )
            """)
            db.execute(
                "INSERT INTO TenantDirectory VALUES (1, 1)"
            )
            db.execute("""
                INSERT INTO AuthSession
                VALUES ('test-token', 'employee', 1, 7, ?, ?, ?, ?)
            """, (
                self.session_company,
                self.session_context,
                self.session_holding,
                expires,
            ))

        with self.fixture_db(self.tenant_path) as db:
            db.execute("CREATE TABLE Tenant (TenantID INTEGER)")
            db.execute("INSERT INTO Tenant VALUES (1)")
            db.execute("""
                CREATE TABLE Employee (
                    EmployeeID INTEGER,
                    IsActive INTEGER
                )
            """)
            db.execute("INSERT INTO Employee VALUES (7, 1)")
            db.execute("""
                CREATE TABLE Company (
                    CompanyID INTEGER,
                    TenantID INTEGER,
                    CompanyName TEXT,
                    CompanyCode TEXT,
                    CompanyType TEXT,
                    ParentCompanyID INTEGER,
                    IsActive INTEGER
                )
            """)
            db.executemany("""
                INSERT INTO Company VALUES (?, 1, ?, ?, ?, ?, 1)
            """, [
                (10, "Test Subsidiary", "SUB10", "subsidiary", 20),
                (20, "Test Holding", "HOLD20", "holding", None),
                (30, "Other Subsidiary", "SUB30", "subsidiary", 99),
            ])
            db.execute("""
                CREATE TABLE CompanyRoleAssignment (
                    EmployeeID INTEGER,
                    CompanyID INTEGER,
                    RoleCode TEXT
                )
            """)
            db.execute("""
                INSERT INTO CompanyRoleAssignment
                VALUES (7, 20, 'holding_administrator')
            """)

        self.master_factory = lambda: self.connect(self.master_path)
        self.tenant_factory = lambda tenant_id: self.connect(self.tenant_path)

        self.patches = [
            patch.object(auth, "connect_master", side_effect=self.master_factory),
            patch.object(auth, "connect_tenant", side_effect=self.tenant_factory),
        ]
        for item in self.patches:
            item.start()

    # Default fixture is an ordinary operational session.
    session_company = 10
    session_context = "operational"
    session_holding = None

    @staticmethod
    def connect(path):
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    @contextmanager
    def fixture_db(path):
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
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def session(self):
        with self.fixture_db(self.master_path) as db:
            return dict(db.execute(
                "SELECT * FROM AuthSession WHERE Token='test-token'"
            ).fetchone())

    def test_enter_holding(self):
        eligible = [{"CompanyID": 10}]
        with patch.object(auth, "_eligible_companies", return_value=eligible):
            result = auth.enter_holding("test-token", 20)

        self.assertEqual(result["CompanyID"], 20)
        row = self.session()
        self.assertEqual(row["ContextType"], "holding_admin")
        self.assertIsNone(row["CompanyID"])
        self.assertEqual(row["HoldingCompanyID"], 20)

    def test_enter_subsidiary(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=NULL, ContextType='holding_admin',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        eligible = [{"CompanyID": 10}]
        with patch.object(auth, "_eligible_companies", return_value=eligible):
            result = auth.enter_subsidiary("test-token", 10)

        self.assertEqual(result["CompanyID"], 10)
        row = self.session()
        self.assertEqual(row["ContextType"], "operational")
        self.assertEqual(row["CompanyID"], 10)
        self.assertEqual(row["HoldingCompanyID"], 20)

    def test_reject_subsidiary_of_another_holding(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=NULL, ContextType='holding_admin',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        with self.assertRaises(HTTPException) as caught:
            auth.enter_subsidiary("test-token", 30)

        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(self.session()["ContextType"], "holding_admin")

    def test_return_to_holding(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=10, ContextType='operational',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        result = auth.return_to_holding("test-token")
        self.assertEqual(result["CompanyID"], 20)
        row = self.session()
        self.assertEqual(row["ContextType"], "holding_admin")
        self.assertIsNone(row["CompanyID"])
        self.assertEqual(row["HoldingCompanyID"], 20)

    def test_reject_holding_entry_without_role(self):
        with self.fixture_db(self.tenant_path) as db:
            db.execute("DELETE FROM CompanyRoleAssignment")

        with patch.object(
            auth, "_eligible_companies", return_value=[{"CompanyID": 10}]
        ):
            with self.assertRaises(HTTPException) as caught:
                auth.enter_holding("test-token", 20)

        self.assertEqual(caught.exception.status_code, 403)
        row = self.session()
        self.assertEqual(row["ContextType"], "operational")
        self.assertEqual(row["CompanyID"], 10)
        self.assertIsNone(row["HoldingCompanyID"])

    def test_pending_selection_rejects_holding_context(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=NULL, ContextType='holding_admin',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        with self.assertRaises(HTTPException) as caught:
            auth.select_company("test-token", 10)

        self.assertEqual(caught.exception.status_code, 401)
        row = self.session()
        self.assertEqual(row["ContextType"], "holding_admin")
        self.assertIsNone(row["CompanyID"])


    def test_revoked_holding_role_blocks_subsidiary_entry(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=NULL, ContextType='holding_admin',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        with self.fixture_db(self.tenant_path) as db:
            db.execute("DELETE FROM CompanyRoleAssignment")

        with self.assertRaises(HTTPException) as caught:
            auth.enter_subsidiary("test-token", 10)

        self.assertEqual(caught.exception.status_code, 403)
        row = self.session()
        self.assertEqual(row["ContextType"], "holding_admin")
        self.assertIsNone(row["CompanyID"])
        self.assertEqual(row["HoldingCompanyID"], 20)

    def test_revoked_holding_role_blocks_return_to_holding(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=10, ContextType='operational',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        with self.fixture_db(self.tenant_path) as db:
            db.execute("DELETE FROM CompanyRoleAssignment")

        with self.assertRaises(HTTPException) as caught:
            auth.return_to_holding("test-token")

        self.assertEqual(caught.exception.status_code, 403)
        row = self.session()
        self.assertEqual(row["ContextType"], "operational")
        self.assertEqual(row["CompanyID"], 10)
        self.assertEqual(row["HoldingCompanyID"], 20)

    def test_inactive_subsidiary_is_rejected(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET CompanyID=NULL, ContextType='holding_admin',
                    HoldingCompanyID=20
                WHERE Token='test-token'
            """)

        with self.fixture_db(self.tenant_path) as db:
            db.execute(
                "UPDATE Company SET IsActive=0 WHERE CompanyID=10"
            )

        with self.assertRaises(HTTPException) as caught:
            auth.enter_subsidiary("test-token", 10)

        self.assertEqual(caught.exception.status_code, 403)
        row = self.session()
        self.assertEqual(row["ContextType"], "holding_admin")
        self.assertIsNone(row["CompanyID"])

    def test_expired_session_cannot_enter_holding(self):
        with self.fixture_db(self.master_path) as db:
            db.execute("""
                UPDATE AuthSession
                SET ExpiresAt='2000-01-01T00:00:00'
                WHERE Token='test-token'
            """)

        with patch.object(
            auth, "_eligible_companies", return_value=[{"CompanyID": 10}]
        ):
            with self.assertRaises(HTTPException) as caught:
                auth.enter_holding("test-token", 20)

        self.assertEqual(caught.exception.status_code, 401)
        row = self.session()
        self.assertEqual(row["ContextType"], "operational")
        self.assertEqual(row["CompanyID"], 10)
        self.assertIsNone(row["HoldingCompanyID"])

    def test_operational_context_cannot_enter_subsidiary_directly(self):
        with self.assertRaises(HTTPException) as caught:
            auth.enter_subsidiary("test-token", 10)

        self.assertEqual(caught.exception.status_code, 409)
        row = self.session()
        self.assertEqual(row["ContextType"], "operational")
        self.assertEqual(row["CompanyID"], 10)
        self.assertIsNone(row["HoldingCompanyID"])


class AuthenticationDependencyTests(unittest.TestCase):
    def test_current_user_rejects_holding_context(self):
        holding_user = {
            "UserType": "employee",
            "ContextType": "holding_admin",
            "CompanyID": None,
            "HoldingCompanyID": 20,
            "_CompanySelectionPending": False,
        }

        with patch.object(deps, "current_session_user", return_value=holding_user):
            with self.assertRaises(HTTPException) as caught:
                deps.current_user("Bearer test-token")

        self.assertEqual(caught.exception.status_code, 403)

    def test_current_holding_admin_rejects_operational_context(self):
        operational_user = {
            "UserType": "employee",
            "ContextType": "operational",
            "CompanyID": 10,
            "HoldingCompanyID": 20,
            "_CompanySelectionPending": False,
        }

        with patch.object(deps, "current_session_user", return_value=operational_user):
            with self.assertRaises(HTTPException) as caught:
                deps.current_holding_admin("Bearer test-token")

        self.assertEqual(caught.exception.status_code, 403)

    def test_current_holding_admin_accepts_valid_holding_context(self):
        holding_user = {
            "UserType": "employee",
            "ContextType": "holding_admin",
            "CompanyID": None,
            "HoldingCompanyID": 20,
            "_CompanySelectionPending": False,
        }

        with patch.object(deps, "current_session_user", return_value=holding_user):
            result = deps.current_holding_admin("Bearer test-token")

        self.assertIs(result, holding_user)

    def test_current_holding_admin_rejects_operational_company_id(self):
        malformed_user = {
            "UserType": "employee",
            "ContextType": "holding_admin",
            "CompanyID": 10,
            "HoldingCompanyID": 20,
            "_CompanySelectionPending": False,
        }

        with patch.object(deps, "current_session_user", return_value=malformed_user):
            with self.assertRaises(HTTPException) as caught:
                deps.current_holding_admin("Bearer test-token")

        self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(
        HoldingTransitionTests
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
