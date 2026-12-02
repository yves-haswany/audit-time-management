from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
import routes.admin as admin


class SubsidiaryClientAdminTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "client_fixture.db"
        self._connections = []
        self._create_database()

        self.connection_patch = patch.object(
            admin, "connect_tenant", side_effect=self._connect_tenant
        )
        self.connection_patch.start()

        self.sub_user = {
            "TenantID": 1,
            "CompanyID": 10,
            "ActiveCompanyType": "subsidiary",
            "CompanyRole": "subsidiary_administrator",
            "EmployeeID": 8,
        }
        self.standalone_user = {
            "TenantID": 1,
            "CompanyID": 40,
            "ActiveCompanyType": "standalone",
            "CompanyRole": "standalone_company_admin",
            "EmployeeID": 10,
        }

    def tearDown(self):
        self.connection_patch.stop()
        for connection in self._connections:
            try:
                connection.close()
            except Exception:
                pass
        self.temp.cleanup()

    def _connect_tenant(self, tenant_id):
        self.assertEqual(int(tenant_id), 1)
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        self._connections.append(db)
        return db

    def _create_database(self):
        db = sqlite3.connect(self.db_path)
        db.executescript("""
            CREATE TABLE Industry (
                IndustryID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                ClientType TEXT,
                Industry TEXT
            );

            CREATE TABLE Employee (
                EmployeeID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                EmployeeName TEXT NOT NULL,
                Classification TEXT
            );

            CREATE TABLE Client (
                ClientID INTEGER PRIMARY KEY AUTOINCREMENT,
                TenantID INTEGER NOT NULL,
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

            INSERT INTO Client(TenantID, CustomerName, CompanyID)
            VALUES
                (1, 'Shared Client', NULL),
                (1, 'Subsidiary 10 Client', 10),
                (1, 'Subsidiary 11 Client', 11),
                (1, 'Standalone Client', 40);
        """)
        db.commit()
        db.close()

    def _payload(self, name):
        return admin.ClientIn(CustomerName=name)

    def _client(self, client_id):
        with self._connect_tenant(1) as db:
            return db.execute(
                "SELECT CustomerName, CompanyID FROM Client WHERE ClientID=?",
                (client_id,),
            ).fetchone()

    def test_subsidiary_listing_includes_shared_and_own_only(self):
        rows = admin.list_clients(self.sub_user)
        names = {row["CustomerName"] for row in rows}
        self.assertIn("Shared Client", names)
        self.assertIn("Subsidiary 10 Client", names)
        self.assertNotIn("Subsidiary 11 Client", names)
        self.assertNotIn("Standalone Client", names)

    def test_subsidiary_cannot_update_shared_client(self):
        with self.assertRaises(HTTPException) as caught:
            admin.update_client(1, self._payload("Tampered Shared"), self.sub_user)
        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(self._client(1)["CustomerName"], "Shared Client")

    def test_subsidiary_cannot_update_another_subsidiarys_client(self):
        with self.assertRaises(HTTPException) as caught:
            admin.update_client(3, self._payload("Tampered Other"), self.sub_user)
        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(self._client(3)["CustomerName"], "Subsidiary 11 Client")

    def test_subsidiary_can_update_own_client(self):
        result = admin.update_client(
            2, self._payload("Updated Subsidiary 10 Client"), self.sub_user
        )
        self.assertTrue(result["ok"])
        row = self._client(2)
        self.assertEqual(row["CustomerName"], "Updated Subsidiary 10 Client")
        self.assertEqual(row["CompanyID"], 10)

    def test_subsidiary_cannot_delete_shared_client(self):
        with self.assertRaises(HTTPException) as caught:
            admin.delete_client(1, self.sub_user)
        self.assertEqual(caught.exception.status_code, 404)
        self.assertIsNotNone(self._client(1))

    def test_subsidiary_cannot_delete_another_subsidiarys_client(self):
        with self.assertRaises(HTTPException) as caught:
            admin.delete_client(3, self.sub_user)
        self.assertEqual(caught.exception.status_code, 404)
        self.assertIsNotNone(self._client(3))

    def test_subsidiary_can_delete_own_client(self):
        result = admin.delete_client(2, self.sub_user)
        self.assertTrue(result["ok"])
        self.assertIsNone(self._client(2))

    def test_subsidiary_created_client_is_assigned_to_active_company(self):
        result = admin.create_client(
            self._payload("New Subsidiary Client"), self.sub_user
        )
        row = self._client(result["ClientID"])
        self.assertEqual(row["CustomerName"], "New Subsidiary Client")
        self.assertEqual(row["CompanyID"], 10)

    def test_standalone_listing_includes_own_company_only(self):
        rows = admin.list_clients(self.standalone_user)
        names = {row["CustomerName"] for row in rows}
        self.assertEqual(names, {"Standalone Client"})

    def test_standalone_cannot_update_another_company_client(self):
        with self.assertRaises(HTTPException) as caught:
            admin.update_client(
                3, self._payload("Unauthorized Update"), self.standalone_user
            )
        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(
            self._client(3)["CustomerName"], "Subsidiary 11 Client"
        )


if __name__ == "__main__":
    unittest.main()
