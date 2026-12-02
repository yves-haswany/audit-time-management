import sqlite3
import unittest
from unittest.mock import patch

from core import database as database_module


class TenantAwareCatalogMigrationTests(unittest.TestCase):

    def create_legacy_database(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")

        db.executescript("""
            CREATE TABLE Tenant (
                TenantID INTEGER PRIMARY KEY,
                CompanyName TEXT NOT NULL,
                Industry TEXT NOT NULL
            );

            INSERT INTO Tenant VALUES
                (1, 'FMO Test', 'Auditing'),
                (4, 'Holding Test', 'Professional Services'),
                (5, 'Subsidiary Test', 'Professional Services');

            CREATE TABLE Company (
                CompanyID INTEGER PRIMARY KEY,
                TenantID INTEGER NOT NULL,
                ParentCompanyID INTEGER,
                CompanyName TEXT NOT NULL,
                CompanyCode TEXT NOT NULL,
                CompanyType TEXT NOT NULL,
                IsActive INTEGER NOT NULL DEFAULT 1,
                CreatedAt TEXT
            );

            CREATE TABLE Employee (
                EmployeeID INTEGER PRIMARY KEY,
                CompanyID INTEGER,
                TeamLeaderEmployeeID INTEGER
            );

            CREATE TABLE Industry (
                IndustryID INTEGER PRIMARY KEY,
                ClientType TEXT NOT NULL,
                Industry TEXT NOT NULL
            );

            INSERT INTO Industry VALUES
                (101, 'Corporate', 'Audit'),
                (102, 'Individual', 'Consulting');

            CREATE TABLE SectionCatalog (
                SectionID INTEGER PRIMARY KEY,
                Industry TEXT NOT NULL,
                Service TEXT NOT NULL,
                SectionName TEXT,
                SubSectionName TEXT,
                SubSubSectionName TEXT,
                Remarks TEXT,
                DefaultHours REAL DEFAULT 1,
                IsDeleted INTEGER NOT NULL DEFAULT 0
            );

            INSERT INTO SectionCatalog VALUES
                (201, 'Audit', 'Assurance', 'Planning',
                 'Initial', NULL, 'First section', 2.5, 0),
                (202, 'Consulting', 'Advisory', 'Review',
                 NULL, NULL, 'Second section', 3.5, 1);
        """)

        return db

    def run_migration(self, db, tenant_id=None):
        with patch.object(
            database_module,
            "_migrate_company_scope",
            return_value=None,
        ):
            if tenant_id is None:
                database_module._migrate(db)
            else:
                database_module._migrate(db, tenant_id=tenant_id)

    def assert_catalog_ownership(self, db, expected_tenant_id):
        industries = db.execute("""
            SELECT IndustryID, TenantID
            FROM Industry
            ORDER BY IndustryID
        """).fetchall()

        sections = db.execute("""
            SELECT SectionID, TenantID, IsDeleted
            FROM SectionCatalog
            ORDER BY SectionID
        """).fetchall()

        self.assertEqual(
            [(row["IndustryID"], row["TenantID"]) for row in industries],
            [(101, expected_tenant_id), (102, expected_tenant_id)],
        )

        self.assertEqual(
            [
                (row["SectionID"], row["TenantID"], row["IsDeleted"])
                for row in sections
            ],
            [(201, expected_tenant_id, 0), (202, expected_tenant_id, 1)],
        )

    def test_tenant_4_catalogs_are_assigned_to_tenant_4(self):
        db = self.create_legacy_database()
        try:
            self.run_migration(db, tenant_id=4)
            self.assert_catalog_ownership(db, 4)
        finally:
            db.close()

    def test_tenant_5_catalogs_are_assigned_to_tenant_5(self):
        db = self.create_legacy_database()
        try:
            self.run_migration(db, tenant_id=5)
            self.assert_catalog_ownership(db, 5)
        finally:
            db.close()

    def test_legacy_default_assigns_catalogs_to_tenant_1(self):
        db = self.create_legacy_database()
        try:
            self.run_migration(db)
            self.assert_catalog_ownership(db, 1)
        finally:
            db.close()

    def test_foreign_key_failure_rolls_back_catalog_rebuild_and_restores_fk(self):
        db = self.create_legacy_database()
        try:
            db.executescript("""
                CREATE TABLE FKParent (
                    ParentID INTEGER PRIMARY KEY
                );

                CREATE TABLE FKChild (
                    ChildID INTEGER PRIMARY KEY,
                    ParentID INTEGER NOT NULL REFERENCES FKParent(ParentID)
                );
            """)

            db.execute("PRAGMA foreign_keys = OFF")
            db.execute(
                "INSERT INTO FKChild (ChildID, ParentID) VALUES (1, 999)"
            )
            db.commit()
            db.execute("PRAGMA foreign_keys = ON")

            self.assertEqual(
                db.execute("PRAGMA foreign_keys").fetchone()[0], 1
            )

            with self.assertRaisesRegex(
                RuntimeError, "Foreign-key violations detected"
            ):
                self.run_migration(db, tenant_id=4)

            industry_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(Industry)")
            }
            section_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(SectionCatalog)")
            }

            self.assertNotIn("TenantID", industry_columns)
            self.assertNotIn("TenantID", section_columns)

            self.assertEqual(
                [
                    tuple(row)
                    for row in db.execute(
                        "SELECT IndustryID FROM Industry ORDER BY IndustryID"
                    ).fetchall()
                ],
                [(101,), (102,)],
            )

            self.assertEqual(
                [
                    tuple(row)
                    for row in db.execute(
                        "SELECT SectionID FROM SectionCatalog ORDER BY SectionID"
                    ).fetchall()
                ],
                [(201,), (202,)],
            )

            self.assertEqual(
                db.execute("PRAGMA foreign_keys").fetchone()[0], 1
            )
        finally:
            db.close()

    def test_missing_tenant_rejects_catalog_migration_without_rebuilding(self):
        db = self.create_legacy_database()
        try:
            industry_before = db.execute("""
                SELECT IndustryID, ClientType, Industry
                FROM Industry ORDER BY IndustryID
            """).fetchall()

            section_before = db.execute("""
                SELECT SectionID, Industry, Service, SectionName,
                       SubSectionName, SubSubSectionName, Remarks,
                       DefaultHours, IsDeleted
                FROM SectionCatalog ORDER BY SectionID
            """).fetchall()

            with self.assertRaisesRegex(RuntimeError, "TenantID=99"):
                self.run_migration(db, tenant_id=99)

            industry_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(Industry)")
            }
            section_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(SectionCatalog)")
            }

            self.assertNotIn("TenantID", industry_columns)
            self.assertNotIn("TenantID", section_columns)

            self.assertEqual(
                industry_before,
                db.execute("""
                    SELECT IndustryID, ClientType, Industry
                    FROM Industry ORDER BY IndustryID
                """).fetchall(),
            )

            self.assertEqual(
                section_before,
                db.execute("""
                    SELECT SectionID, Industry, Service, SectionName,
                           SubSectionName, SubSubSectionName, Remarks,
                           DefaultHours, IsDeleted
                    FROM SectionCatalog ORDER BY SectionID
                """).fetchall(),
            )
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
