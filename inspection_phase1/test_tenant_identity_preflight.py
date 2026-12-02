from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.database import _preflight_tenant_database_identity


class TenantIdentityPreflightTests(unittest.TestCase):
    TENANT_ID = 7
    TENANT_NAME = "Preflight Test Tenant"
    INDUSTRY = "Professional Services"

    def connect(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        return db

    def create_identity_table(self, db):
        db.execute("""
            CREATE TABLE Tenant (
                TenantID INTEGER PRIMARY KEY,
                CompanyName TEXT NOT NULL,
                Industry TEXT NOT NULL
            )
        """)

    def insert_identity(self, db, tenant_id=None, name=None, industry=None):
        if tenant_id is None:
            tenant_id = self.TENANT_ID
        if name is None:
            name = self.TENANT_NAME
        if industry is None:
            industry = self.INDUSTRY

        db.execute(
            """
            INSERT INTO Tenant (TenantID, CompanyName, Industry)
            VALUES (?, ?, ?)
            """,
            (tenant_id, name, industry),
        )

    def run_preflight(self, db):
        return _preflight_tenant_database_identity(
            db,
            self.TENANT_ID,
            self.TENANT_NAME,
            self.INDUSTRY,
        )

    def schema_snapshot(self, db):
        return db.execute("""
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%'
            ORDER BY type, name
        """).fetchall()

    def assert_rejected_without_schema_change(self, db):
        before = self.schema_snapshot(db)

        with self.assertRaises(RuntimeError):
            self.run_preflight(db)

        self.assertEqual(before, self.schema_snapshot(db))

    def test_empty_database_is_allowed(self):
        db = self.connect()
        try:
            self.run_preflight(db)
            self.assertEqual(self.schema_snapshot(db), [])
        finally:
            db.close()

    def test_matching_identity_is_allowed(self):
        db = self.connect()
        try:
            self.create_identity_table(db)
            self.insert_identity(db)
            self.run_preflight(db)
        finally:
            db.close()

    def test_wrong_tenant_id_is_rejected(self):
        db = self.connect()
        try:
            self.create_identity_table(db)
            self.insert_identity(db, tenant_id=8)
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()

    def test_wrong_company_name_is_rejected(self):
        db = self.connect()
        try:
            self.create_identity_table(db)
            self.insert_identity(db, name="Different Tenant")
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()

    def test_wrong_industry_is_rejected(self):
        db = self.connect()
        try:
            self.create_identity_table(db)
            self.insert_identity(db, industry="Different Industry")
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()

    def test_nonempty_database_without_tenant_table_is_rejected(self):
        db = self.connect()
        try:
            db.execute("CREATE TABLE UnrelatedData (Value TEXT)")
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()

    def test_view_only_database_is_not_treated_as_empty(self):
        db = self.connect()
        try:
            db.execute("CREATE VIEW ExistingView AS SELECT 1 AS Value")
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()

    def test_incomplete_tenant_identity_schema_is_rejected(self):
        db = self.connect()
        try:
            db.execute("""
                CREATE TABLE Tenant (
                    TenantID INTEGER PRIMARY KEY,
                    CompanyName TEXT NOT NULL
                )
            """)
            db.execute(
                "INSERT INTO Tenant (TenantID, CompanyName) VALUES (?, ?)",
                (self.TENANT_ID, self.TENANT_NAME),
            )
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()

    def test_multiple_tenant_identities_are_rejected(self):
        db = self.connect()
        try:
            self.create_identity_table(db)
            self.insert_identity(db)
            self.insert_identity(
                db,
                tenant_id=8,
                name="Another Tenant",
                industry="Other",
            )
            self.assert_rejected_without_schema_change(db)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
