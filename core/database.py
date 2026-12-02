
"""TymeNaro database connections, schemas and migrations.

Database architecture:
    db/audit.db                 Legacy database; preserved during migration
    db/master.db                Central tenant directory and authentication
    db/tenants/tenant_1.db      Fiduciaire du Moyen Orient
    db/tenants/tenant_2.db      Company 2

IMPORTANT:
- connect() continues to use the legacy database.
- connect_master() connects to master.db.
- connect_tenant(id) connects to an existing tenant database.
- init_tenant_db() initializes a tenant database but DOES NOT
  import Excel files or migrate records from audit.db.
"""

import os
import sqlite3

from config import (
    DB_PATH,
    MASTER_DB_PATH,
    tenant_db_path,
)


# ============================================================
# TENANT OPERATIONAL DATABASE SCHEMA
# ============================================================

SCHEMA = """
CREATE TABLE IF NOT EXISTS Tenant(
  TenantID     INTEGER PRIMARY KEY AUTOINCREMENT,
  CompanyName  TEXT NOT NULL UNIQUE,
  Industry     TEXT NOT NULL,
  IsActive     INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS Company (
    CompanyID INTEGER PRIMARY KEY AUTOINCREMENT,
    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
    ParentCompanyID INTEGER REFERENCES Company(CompanyID),
    CompanyName TEXT NOT NULL,
    CompanyCode TEXT NOT NULL COLLATE NOCASE,
    CompanyType TEXT NOT NULL
        CHECK (CompanyType IN ('standalone', 'holding', 'subsidiary')),
    IsActive INTEGER NOT NULL DEFAULT 1 CHECK (IsActive IN (0, 1)),
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (TenantID, CompanyCode),
    UNIQUE (TenantID, CompanyName)
);

CREATE TABLE IF NOT EXISTS Service(
  ServiceID    INTEGER PRIMARY KEY AUTOINCREMENT,
  TenantID     INTEGER REFERENCES Tenant(TenantID),
  ServiceName  TEXT NOT NULL,
  Letter       TEXT DEFAULT '',
  CompanyID    INTEGER REFERENCES Company(CompanyID),
  UNIQUE(TenantID, CompanyID, ServiceName)
);

CREATE TABLE IF NOT EXISTS SectionCatalog (
    SectionID INTEGER PRIMARY KEY AUTOINCREMENT,
    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
    Industry TEXT NOT NULL,
    Service TEXT NOT NULL,
    SectionName TEXT,
    SubSectionName TEXT,
    SubSubSectionName TEXT,
    Remarks TEXT,
    DefaultHours REAL DEFAULT 1,
    IsDeleted INTEGER NOT NULL DEFAULT 0,
    CompanyID INTEGER REFERENCES Company(CompanyID),
    UNIQUE(
        TenantID,
        CompanyID,
        Industry,
        Service,
        SectionName,
        SubSectionName,
        SubSubSectionName
    )
);

CREATE TABLE IF NOT EXISTS Industry (
    IndustryID INTEGER PRIMARY KEY AUTOINCREMENT,
    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
    ClientType TEXT NOT NULL,
    Industry TEXT NOT NULL,
    UNIQUE(TenantID, ClientType, Industry)
);

CREATE TABLE IF NOT EXISTS Client(
  ClientID     INTEGER PRIMARY KEY AUTOINCREMENT,
  TenantID     INTEGER REFERENCES Tenant(TenantID),
  CustomerName TEXT NOT NULL,
  IDHonorary   TEXT,
  Contact      TEXT,
  Email        TEXT,
  Phone        TEXT,
  Phone2       TEXT,
  Address      TEXT,
  Building     TEXT,
  Street       TEXT,
  City         TEXT,
  Region       TEXT,
  Country      TEXT,
  Nationality  TEXT,
  ClientType   TEXT,
  TeamLeader   TEXT,
  IndustryID   INTEGER REFERENCES Industry(IndustryID),
  CompanyID    INTEGER REFERENCES Company(CompanyID)
);

CREATE TABLE IF NOT EXISTS Employee(
    EmployeeID INTEGER PRIMARY KEY AUTOINCREMENT,
    TenantID INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS EmployeeCompanyAccess (
    EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
    CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
    IsActive INTEGER NOT NULL DEFAULT 1 CHECK (IsActive IN (0, 1)),
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (EmployeeID, CompanyID)
);

CREATE TABLE IF NOT EXISTS CompanyRoleAssignment (
    AssignmentID INTEGER PRIMARY KEY AUTOINCREMENT,
    EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
    CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
    RoleCode TEXT NOT NULL CHECK (
        RoleCode IN (
            'employee',
            'standalone_company_admin',
            'standalone_company_managing_partner',
            'holding_managing_partner',
            'holding_administrator',
            'subsidiary_administrator'
        )
    ),
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (EmployeeID, CompanyID)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_emp_uname
ON Employee(LOWER(Username));

CREATE TABLE IF NOT EXISTS Mission(
  MissionID    INTEGER PRIMARY KEY AUTOINCREMENT,
  TenantID     INTEGER REFERENCES Tenant(TenantID),
  IDHonorary   INTEGER NOT NULL,
  CustomerName TEXT NOT NULL,
  ServiceID    INTEGER REFERENCES Service(ServiceID),
  FiscalYear   TEXT,
  WindowStart  TEXT NOT NULL,
  WindowEnd    TEXT NOT NULL,
  CompanyID    INTEGER REFERENCES Company(CompanyID),
  UNIQUE(
      TenantID,
      CompanyID,
      IDHonorary,
      CustomerName,
      WindowStart,
      WindowEnd
  )
);

CREATE TABLE IF NOT EXISTS MissionTask(
  TaskID          INTEGER PRIMARY KEY AUTOINCREMENT,
  MissionID       INTEGER REFERENCES Mission(MissionID),
  TaskName        TEXT NOT NULL,
  TaskDescription TEXT,
  TeamMemberName  TEXT NOT NULL,
  EmployeeID      INTEGER REFERENCES Employee(EmployeeID),
  AllocatedHours  REAL NOT NULL DEFAULT 0,
  Date1           TEXT,
  Date2           TEXT,
  JobDesc         TEXT,
  Adopted         INTEGER DEFAULT 0,
  Launched        INTEGER DEFAULT 0,
  Suspended       INTEGER DEFAULT 0,
  Accomplished    INTEGER DEFAULT 0,
  ExcelRow        INTEGER,
  CompanyID       INTEGER REFERENCES Company(CompanyID),
  UNIQUE(MissionID, CompanyID, TaskName, TeamMemberName)
);

CREATE TABLE IF NOT EXISTS WorkSession(
  SessionID  INTEGER PRIMARY KEY AUTOINCREMENT,
  EmployeeID INTEGER REFERENCES Employee(EmployeeID),
  MissionID  INTEGER REFERENCES Mission(MissionID),
  TaskID     INTEGER REFERENCES MissionTask(TaskID),
  LoginTime  TEXT NOT NULL,
  LogoutTime TEXT,
  TimeLogID  INTEGER,
  JobDesc    TEXT,
  CompanyID  INTEGER REFERENCES Company(CompanyID)
);

CREATE TABLE IF NOT EXISTS CompanyTeam (
    TeamID INTEGER PRIMARY KEY AUTOINCREMENT,
    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
    CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
    TeamName TEXT NOT NULL,
    LeaderEmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
    IsActive INTEGER NOT NULL DEFAULT 1 CHECK (IsActive IN (0, 1)),
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (CompanyID, TeamName),
    UNIQUE (CompanyID, LeaderEmployeeID)
);

CREATE TABLE IF NOT EXISTS CompanyTeamMember (
    TeamID INTEGER NOT NULL REFERENCES CompanyTeam(TeamID) ON DELETE CASCADE,
    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
    CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
    EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (CompanyID, EmployeeID)
);

CREATE TABLE IF NOT EXISTS CompanyScopeMigration (
    MigrationKey TEXT PRIMARY KEY,
    AppliedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS Token(
  Token      TEXT PRIMARY KEY,
  EmployeeID INTEGER,
  CreatedAt  TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_one_active_work_session_per_employee
ON WorkSession(EmployeeID)
WHERE LogoutTime IS NULL;

CREATE VIEW IF NOT EXISTS MemberMissionBudget AS
WITH sess AS (
  SELECT EmployeeID, MissionID,
         SUM(
             (julianday(LogoutTime)-julianday(LoginTime))*24
         ) AS ConsumedHours
  FROM WorkSession
  WHERE LogoutTime IS NOT NULL
  GROUP BY EmployeeID, MissionID
),
tasks AS (
  SELECT EmployeeID, MissionID,
         SUM(AllocatedHours) AS AllocatedHours,
         SUM(Accomplished) AS TasksDone,
         COUNT(*) AS TasksTotal
  FROM MissionTask
  GROUP BY EmployeeID, MissionID
)
SELECT
       m.MissionID,
       m.CustomerName,
       m.IDHonorary,
       m.TenantID,
       m.ServiceID,
       m.WindowStart,
       m.WindowEnd,
       t.EmployeeID,
       t.AllocatedHours,
       COALESCE(s.ConsumedHours, 0) AS ConsumedHours,
       ROUND(
           100.0 * COALESCE(s.ConsumedHours, 0)
           / NULLIF(t.AllocatedHours, 0),
           1
       ) AS PctConsumed,
       t.TasksDone,
       t.TasksTotal
FROM Mission m
JOIN tasks t ON t.MissionID = m.MissionID
LEFT JOIN sess s
       ON s.MissionID = m.MissionID
      AND s.EmployeeID = t.EmployeeID;

CREATE VIEW IF NOT EXISTS TaskSignTimes AS
SELECT
       t.TaskID,
       DATE(MAX(ws.LoginTime)) AS Signindate,
       TIME(MAX(ws.LoginTime)) AS Signintime,
       DATE(MAX(ws.LogoutTime)) AS Signoutdate,
       TIME(MAX(ws.LogoutTime)) AS Signouttime,
       SUM(
           (julianday(ws.LogoutTime)-julianday(ws.LoginTime))*24
       ) AS HoursLogged
FROM MissionTask t
LEFT JOIN WorkSession ws ON ws.TaskID = t.TaskID
GROUP BY t.TaskID;
"""


# ============================================================
# MASTER DATABASE SCHEMA
# ============================================================

MASTER_SCHEMA = """
CREATE TABLE IF NOT EXISTS TenantDirectory (
    TenantID INTEGER PRIMARY KEY,
    CompanyName TEXT NOT NULL UNIQUE,
    CompanyCode TEXT NOT NULL COLLATE NOCASE UNIQUE,
    Industry TEXT NOT NULL,
    IsActive INTEGER NOT NULL DEFAULT 1,
    DatabaseFile TEXT NOT NULL UNIQUE,
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS SuperAdmin (
    SuperAdminID INTEGER PRIMARY KEY AUTOINCREMENT,
    FullName TEXT NOT NULL,
    Username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    PasswordHash TEXT NOT NULL,
    IsActive INTEGER NOT NULL DEFAULT 1,
    CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS AuthSession (
    Token TEXT PRIMARY KEY,
    UserType TEXT NOT NULL
        CHECK (UserType IN ('superadmin', 'employee')),
    SuperAdminID INTEGER,
    TenantID INTEGER,
    EmployeeID INTEGER,
    CompanyID INTEGER,
    ContextType TEXT NOT NULL DEFAULT 'operational',
    HoldingCompanyID INTEGER,
    CreatedAt TEXT NOT NULL,
    ExpiresAt TEXT NOT NULL,

    CHECK (
        (
            UserType = 'superadmin'
            AND SuperAdminID IS NOT NULL
            AND TenantID IS NULL
            AND EmployeeID IS NULL
            AND CompanyID IS NULL
        )
        OR
        (
            UserType = 'employee'
            AND SuperAdminID IS NULL
            AND TenantID IS NOT NULL
            AND EmployeeID IS NOT NULL
        )
    ),

    FOREIGN KEY (SuperAdminID)
        REFERENCES SuperAdmin(SuperAdminID),

    FOREIGN KEY (TenantID)
        REFERENCES TenantDirectory(TenantID)
);

CREATE INDEX IF NOT EXISTS ix_authsession_tenant
ON AuthSession(TenantID);

CREATE INDEX IF NOT EXISTS ix_authsession_superadmin
ON AuthSession(SuperAdminID);

CREATE TABLE IF NOT EXISTS EmployeeDirectory (
    NormalizedUsername TEXT NOT NULL COLLATE BINARY,
    TenantID INTEGER NOT NULL,
    EmployeeID INTEGER NOT NULL,
    CreatedAt TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%f', 'now')
    ),
    PRIMARY KEY (NormalizedUsername),
    UNIQUE (TenantID, EmployeeID),
    FOREIGN KEY (TenantID)
        REFERENCES TenantDirectory(TenantID)
);

CREATE INDEX IF NOT EXISTS ix_employeedirectory_tenant
ON EmployeeDirectory(TenantID);

CREATE TABLE IF NOT EXISTS ImportLog (
    ImportID INTEGER PRIMARY KEY AUTOINCREMENT,
    ImportKey TEXT NOT NULL UNIQUE,
    TenantID INTEGER NOT NULL,
    SourceDescription TEXT,
    ImportedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    Status TEXT NOT NULL DEFAULT 'completed',
    Details TEXT,

    FOREIGN KEY (TenantID)
        REFERENCES TenantDirectory(TenantID)
);

CREATE TABLE IF NOT EXISTS MigrationLog (
    MigrationID INTEGER PRIMARY KEY AUTOINCREMENT,
    MigrationKey TEXT NOT NULL UNIQUE,
    Status TEXT NOT NULL,
    ExecutedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    Details TEXT
);
"""


# ============================================================
# LEGACY DATABASE CONNECTION
# ============================================================

def connect() -> sqlite3.Connection:
    """
    Connect to the original shared database.

    Kept unchanged for compatibility with existing application
    routes while the tenant migration is being implemented.
    """
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


# ============================================================
# GENERIC DATABASE CONNECTION
# ============================================================

def _connect_database(path) -> sqlite3.Connection:
    """
    Connect to an existing SQLite database.

    Does not silently create a missing database.
    """
    path = str(path)

    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"Database does not exist: {path}"
        )

    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")

    return c


# ============================================================
# MASTER DATABASE CONNECTION
# ============================================================

def connect_master() -> sqlite3.Connection:
    """
    Connect to the central master database.

    init_master_db() must be called before this function.
    """
    return _connect_database(MASTER_DB_PATH)


# ============================================================
# TENANT DATABASE CONNECTION
# ============================================================

def connect_tenant(tenant_id: int) -> sqlite3.Connection:
    """
    Connect to an existing tenant database.

    The tenant ID must be positive.
    This function does not create a missing database.
    """
    tenant_id = int(tenant_id)

    if tenant_id <= 0:
        raise ValueError("Invalid tenant ID.")

    return _connect_database(tenant_db_path(tenant_id))


# ============================================================
# EXISTING SCHEMA HELPERS
# ============================================================

def _column_exists(c, table, column) -> bool:
    rows = c.execute(
        f"PRAGMA table_info({table})"
    ).fetchall()

    return any(row["name"] == column for row in rows)


def _table_exists(c, table) -> bool:
    row = c.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        """,
        (table,),
    ).fetchone()

    return row is not None


# ============================================================
# COMPANY-SCOPED OPERATIONAL MIGRATION
# ============================================================

def _rebuild_company_unique_tables(c) -> None:
    """Rebuild legacy unique constraints inside the company-scope transaction.

    Explicit indexes are preserved. Unknown columns, custom triggers, or
    tenant-wide unique indexes that cannot safely survive the new ownership
    model stop the migration before a table is replaced.
    """
    definitions = {
        "Service": {
            "columns": ["ServiceID", "TenantID", "ServiceName", "Letter", "CompanyID"],
            "create": """CREATE TABLE Service_new (
                ServiceID INTEGER PRIMARY KEY AUTOINCREMENT,
                TenantID INTEGER REFERENCES Tenant(TenantID),
                ServiceName TEXT NOT NULL,
                Letter TEXT DEFAULT '',
                CompanyID INTEGER REFERENCES Company(CompanyID),
                UNIQUE(TenantID, CompanyID, ServiceName)
            )""",
            "legacy_unique": "unique(tenantid, servicename)",
        },
        "SectionCatalog": {
            "columns": ["SectionID", "TenantID", "Industry", "Service", "SectionName", "SubSectionName", "SubSubSectionName", "Remarks", "DefaultHours", "IsDeleted", "CompanyID"],
            "create": """CREATE TABLE SectionCatalog_new (
                SectionID INTEGER PRIMARY KEY AUTOINCREMENT,
                TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
                Industry TEXT NOT NULL,
                Service TEXT NOT NULL,
                SectionName TEXT,
                SubSectionName TEXT,
                SubSubSectionName TEXT,
                Remarks TEXT,
                DefaultHours REAL DEFAULT 1,
                IsDeleted INTEGER NOT NULL DEFAULT 0,
                CompanyID INTEGER REFERENCES Company(CompanyID),
                UNIQUE(TenantID, CompanyID, Industry, Service,
                       SectionName, SubSectionName, SubSubSectionName)
            )""",
            "legacy_unique": "unique(tenantid, industry, service",
        },
        "Mission": {
            "columns": ["MissionID", "TenantID", "IDHonorary", "CustomerName", "ServiceID", "FiscalYear", "WindowStart", "WindowEnd", "CompanyID"],
            "create": """CREATE TABLE Mission_new (
                MissionID INTEGER PRIMARY KEY AUTOINCREMENT,
                TenantID INTEGER REFERENCES Tenant(TenantID),
                IDHonorary INTEGER NOT NULL,
                CustomerName TEXT NOT NULL,
                ServiceID INTEGER REFERENCES Service(ServiceID),
                FiscalYear TEXT,
                WindowStart TEXT NOT NULL,
                WindowEnd TEXT NOT NULL,
                CompanyID INTEGER REFERENCES Company(CompanyID),
                UNIQUE(TenantID, CompanyID, IDHonorary, CustomerName,
                       WindowStart, WindowEnd)
            )""",
            "legacy_unique": "unique(tenantid, idhonorary, customername",
        },
    }

    rebuild = []
    preserved_indexes = []
    for table, definition in definitions.items():
        row = c.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not row or not row["sql"]:
            continue
        sql = "".join(str(row["sql"]).lower().split())
        legacy_unique = "".join(definition["legacy_unique"].lower().split())
        if legacy_unique not in sql:
            continue

        actual = [r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
        missing = set(definition["columns"]) - set(actual)
        extra = set(actual) - set(definition["columns"])
        if missing or extra:
            raise RuntimeError(
                f"Cannot safely rebuild {table}: schema columns differ. "
                f"Missing={sorted(missing)}, extra={sorted(extra)}"
            )

        triggers = c.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND name NOT GLOB 'trg_company_scope_*'",
            (table,),
        ).fetchall()
        if triggers:
            raise RuntimeError(
                f"Cannot safely rebuild {table}: custom triggers exist: "
                f"{[r['name'] for r in triggers]}"
            )

        for index in c.execute(f"PRAGMA index_list({table})").fetchall():
            index_name = index["name"]
            index_sql_row = c.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                (index_name,),
            ).fetchone()
            index_sql = index_sql_row["sql"] if index_sql_row else None
            if not index_sql:
                continue  # SQLite autoindex for a table constraint.
            index_columns = [
                item["name"]
                for item in c.execute(f"PRAGMA index_info({index_name})").fetchall()
            ]
            if index["unique"] and "CompanyID" not in index_columns:
                raise RuntimeError(
                    f"Cannot safely rebuild {table}: unique index {index_name} "
                    "is not company-scoped."
                )
            preserved_indexes.append(index_sql)

        rebuild.append((table, definition))

    if not rebuild:
        return

    # The caller owns one transaction covering the entire company-scope
    # migration, with FK enforcement temporarily disabled for table swaps.
    if not c.in_transaction or c.execute("PRAGMA foreign_keys").fetchone()[0] != 0:
        raise RuntimeError(
            "Company-scoped table rebuild requires the active migration "
            "transaction with foreign-key enforcement temporarily disabled."
        )

    # View drops and replacements are now rollback-safe with the table swaps.
    c.execute("DROP VIEW IF EXISTS MemberMissionBudget")
    c.execute("DROP VIEW IF EXISTS TaskSignTimes")

    for table, definition in rebuild:
        temp = f"{table}_new"
        c.execute(f"DROP TABLE IF EXISTS {temp}")
        c.execute(definition["create"])
        cols = ", ".join(definition["columns"])
        c.execute(f"INSERT INTO {temp} ({cols}) SELECT {cols} FROM {table}")
        c.execute(f"DROP TABLE {table}")
        c.execute(f"ALTER TABLE {temp} RENAME TO {table}")

    for index_sql in preserved_indexes:
        c.execute(index_sql)

    violations = c.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "Foreign-key validation failed during company-scope table rebuild: "
            f"{[tuple(row) for row in violations]}"
        )


def _refresh_company_scoped_views(c) -> None:
    c.execute("DROP VIEW IF EXISTS MemberMissionBudget")
    c.execute("DROP VIEW IF EXISTS TaskSignTimes")
    c.execute("""
        CREATE VIEW MemberMissionBudget AS
        WITH sess AS (
            SELECT EmployeeID, MissionID, CompanyID,
                   SUM((julianday(LogoutTime)-julianday(LoginTime))*24) AS ConsumedHours
            FROM WorkSession
            WHERE LogoutTime IS NOT NULL
            GROUP BY EmployeeID, MissionID, CompanyID
        ), tasks AS (
            SELECT EmployeeID, MissionID, CompanyID,
                   SUM(AllocatedHours) AS AllocatedHours,
                   SUM(Accomplished) AS TasksDone,
                   COUNT(*) AS TasksTotal
            FROM MissionTask
            GROUP BY EmployeeID, MissionID, CompanyID
        )
        SELECT m.MissionID, m.CustomerName, m.IDHonorary, m.TenantID,
               m.ServiceID, m.WindowStart, m.WindowEnd, m.CompanyID,
               t.EmployeeID, t.AllocatedHours,
               COALESCE(s.ConsumedHours, 0) AS ConsumedHours,
               ROUND(100.0 * COALESCE(s.ConsumedHours, 0) /
                     NULLIF(t.AllocatedHours, 0), 1) AS PctConsumed,
               t.TasksDone, t.TasksTotal
        FROM Mission m
        JOIN tasks t ON t.MissionID=m.MissionID AND t.CompanyID=m.CompanyID
        LEFT JOIN sess s ON s.MissionID=m.MissionID
                        AND s.EmployeeID=t.EmployeeID
                        AND s.CompanyID=m.CompanyID
    """)
    c.execute("""
        CREATE VIEW TaskSignTimes AS
        SELECT t.TaskID, t.CompanyID,
               DATE(MAX(ws.LoginTime)) AS Signindate,
               TIME(MAX(ws.LoginTime)) AS Signintime,
               DATE(MAX(ws.LogoutTime)) AS Signoutdate,
               TIME(MAX(ws.LogoutTime)) AS Signouttime,
               SUM((julianday(ws.LogoutTime)-julianday(ws.LoginTime))*24) AS HoursLogged
        FROM MissionTask t
        LEFT JOIN WorkSession ws ON ws.TaskID=t.TaskID AND ws.CompanyID=t.CompanyID
        GROUP BY t.TaskID, t.CompanyID
    """)

    for trigger in (
        "trg_company_scope_mission_validate",
        "trg_company_scope_mission_insert",
        "trg_company_scope_task_validate",
        "trg_company_scope_task_insert",
        "trg_company_scope_session_validate",
        "trg_company_scope_session_insert",
    ):
        c.execute(f"DROP TRIGGER IF EXISTS {trigger}")

    c.execute("""
        CREATE TRIGGER trg_company_scope_mission_validate
        BEFORE INSERT ON Mission
        WHEN (
            NEW.CompanyID IS NULL AND (
                NEW.ServiceID IS NULL OR NOT EXISTS (
                    SELECT 1 FROM Service s
                    WHERE s.ServiceID=NEW.ServiceID AND s.TenantID=NEW.TenantID
                      AND s.CompanyID IS NOT NULL
                )
            )
        ) OR (
            NEW.CompanyID IS NOT NULL AND NEW.ServiceID IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM Service s
                WHERE s.ServiceID=NEW.ServiceID AND s.TenantID=NEW.TenantID
                  AND s.CompanyID=NEW.CompanyID
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'A mission must use a service belonging to the same company.');
        END
    """)
    c.execute("""
        CREATE TRIGGER trg_company_scope_mission_insert
        AFTER INSERT ON Mission
        WHEN NEW.CompanyID IS NULL AND NEW.ServiceID IS NOT NULL
        BEGIN
            UPDATE Mission SET CompanyID=(
                SELECT s.CompanyID FROM Service s
                WHERE s.ServiceID=NEW.ServiceID AND s.TenantID=NEW.TenantID
            ) WHERE MissionID=NEW.MissionID;
        END
    """)
    c.execute("""
        CREATE TRIGGER trg_company_scope_task_validate
        BEFORE INSERT ON MissionTask
        WHEN (SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID) IS NULL
          OR (
             (NEW.CompanyID IS NOT NULL AND NEW.CompanyID !=
                (SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID))
             OR NOT EXISTS (
                SELECT 1 FROM Employee e
                JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                JOIN Mission m ON m.MissionID=NEW.MissionID
                WHERE e.TenantID=m.TenantID AND e.IsActive=1
                  AND a.CompanyID=m.CompanyID AND a.IsActive=1
                  AND e.EmployeeID=COALESCE(
                      NEW.EmployeeID,
                      (SELECT e2.EmployeeID FROM Employee e2
                       WHERE e2.TenantID=m.TenantID
                         AND e2.EmployeeName=NEW.TeamMemberName)
                  )
             )
         )
        BEGIN
            SELECT RAISE(ABORT, 'Task employee must have active access to the mission company.');
        END
    """)
    c.execute("""
        CREATE TRIGGER trg_company_scope_task_insert
        AFTER INSERT ON MissionTask
        WHEN NEW.CompanyID IS NULL OR NEW.EmployeeID IS NULL
        BEGIN
            UPDATE MissionTask
            SET CompanyID=COALESCE(NEW.CompanyID, (
                    SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID
                )),
                EmployeeID=COALESCE(NEW.EmployeeID, (
                    SELECT e.EmployeeID FROM Employee e
                    JOIN Mission m ON m.MissionID=NEW.MissionID
                    JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                      AND a.CompanyID=m.CompanyID AND a.IsActive=1
                    WHERE e.TenantID=m.TenantID AND e.IsActive=1
                      AND e.EmployeeName=NEW.TeamMemberName
                ))
            WHERE TaskID=NEW.TaskID;
        END
    """)
    c.execute("""
        CREATE TRIGGER trg_company_scope_session_validate
        BEFORE INSERT ON WorkSession
        WHEN NEW.MissionID IS NULL
          OR (SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID) IS NULL
          OR (NEW.CompanyID IS NOT NULL AND NEW.CompanyID !=
              (SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID)
              OR (
                (SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID) IS NOT NULL
                AND NOT EXISTS (
                    SELECT 1 FROM EmployeeCompanyAccess a
                    JOIN Employee e ON e.EmployeeID=a.EmployeeID
                    WHERE a.EmployeeID=NEW.EmployeeID
                      AND a.CompanyID=(SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID)
                      AND a.IsActive=1 AND e.IsActive=1
                )
              )
              OR (
                NEW.TaskID IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM MissionTask t
                    WHERE t.TaskID=NEW.TaskID AND t.MissionID=NEW.MissionID
                      AND t.EmployeeID=NEW.EmployeeID
                      AND t.CompanyID=(SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID)
                )
              ))
        BEGIN
            SELECT RAISE(ABORT, 'Work session must belong to an accessible mission and task in the active company.');
        END
    """)
    c.execute("""
        CREATE TRIGGER trg_company_scope_session_insert
        AFTER INSERT ON WorkSession
        WHEN NEW.CompanyID IS NULL AND NEW.MissionID IS NOT NULL
        BEGIN
            UPDATE WorkSession SET CompanyID=(
                SELECT CompanyID FROM Mission WHERE MissionID=NEW.MissionID
            ) WHERE SessionID=NEW.SessionID;
        END
    """)


def _migrate_legacy_company_teams(c) -> None:
    """Convert legacy global TeamLeader links only when a leader maps to one company."""
    c.execute("""
        CREATE TABLE IF NOT EXISTS CompanyScopeMigration (
            MigrationKey TEXT PRIMARY KEY,
            AppliedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    key = "legacy_company_teams_v1"
    if c.execute("SELECT 1 FROM CompanyScopeMigration WHERE MigrationKey=?", (key,)).fetchone():
        return

    leaders = c.execute("""
        SELECT e.EmployeeID, e.EmployeeName, e.TenantID, MIN(a.CompanyID) AS CompanyID
        FROM Employee e
        JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID AND a.IsActive=1
        WHERE e.IsActive=1
          AND (
              COALESCE(e.IsTeamLead,0)=1
              OR LOWER(COALESCE(e.Classification,''))='team leader'
              OR EXISTS (SELECT 1 FROM Employee m WHERE m.TenantID=e.TenantID AND m.TeamLeaderEmployeeID=e.EmployeeID)
              OR EXISTS (SELECT 1 FROM Employee m WHERE m.TenantID=e.TenantID AND m.TeamLeader=e.EmployeeName)
          )
        GROUP BY e.EmployeeID, e.EmployeeName, e.TenantID
        HAVING COUNT(DISTINCT a.CompanyID)=1
    """).fetchall()

    for leader in leaders:
        team_name = f"{leader['EmployeeName']} Team"
        c.execute("""
            INSERT OR IGNORE INTO CompanyTeam (TenantID,CompanyID,TeamName,LeaderEmployeeID,IsActive)
            VALUES (?,?,?,?,1)
        """, (leader["TenantID"], leader["CompanyID"], team_name, leader["EmployeeID"]))

    if _column_exists(c, "Employee", "TeamLeaderEmployeeID"):
        member_sql = """
            INSERT OR IGNORE INTO CompanyTeamMember (TeamID,TenantID,CompanyID,EmployeeID)
            SELECT ct.TeamID, e.TenantID, ct.CompanyID, e.EmployeeID
            FROM Employee e
            JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                 AND a.IsActive=1
            JOIN CompanyTeam ct ON ct.TenantID=e.TenantID
                 AND ct.CompanyID=a.CompanyID
                 AND ct.LeaderEmployeeID=COALESCE(
                     e.TeamLeaderEmployeeID,
                     (SELECT leader.EmployeeID FROM Employee leader
                      WHERE leader.TenantID=e.TenantID AND leader.EmployeeName=e.TeamLeader)
                 )
                 AND ct.IsActive=1
            WHERE e.IsActive=1 AND e.EmployeeID != ct.LeaderEmployeeID
        """
    else:
        member_sql = """
            INSERT OR IGNORE INTO CompanyTeamMember (TeamID,TenantID,CompanyID,EmployeeID)
            SELECT ct.TeamID, e.TenantID, ct.CompanyID, e.EmployeeID
            FROM Employee e
            JOIN EmployeeCompanyAccess a ON a.EmployeeID=e.EmployeeID
                 AND a.IsActive=1
            JOIN Employee leader ON leader.TenantID=e.TenantID
                 AND leader.EmployeeName=e.TeamLeader
            JOIN CompanyTeam ct ON ct.TenantID=e.TenantID
                 AND ct.CompanyID=a.CompanyID
                 AND ct.LeaderEmployeeID=leader.EmployeeID
                 AND ct.IsActive=1
            WHERE e.IsActive=1 AND e.EmployeeID != ct.LeaderEmployeeID
        """
    c.execute(member_sql)
    c.execute("INSERT INTO CompanyScopeMigration (MigrationKey) VALUES (?)", (key,))


def _migrate_company_scope_steps(c) -> None:
    """Add company ownership to operational records without guessing ownership.

    Existing populated data is backfilled only when the tenant has exactly one
    root company in total and that root is standalone. In a holding tenant,
    ambiguous legacy rows
    remain NULL and are consequently excluded by company-scoped queries until
    an explicit, reviewed data migration assigns them.
    """
    additions = {
        "Service": ("CompanyID", "INTEGER REFERENCES Company(CompanyID)"),
        "SectionCatalog": ("CompanyID", "INTEGER REFERENCES Company(CompanyID)"),
        "Mission": ("CompanyID", "INTEGER REFERENCES Company(CompanyID)"),
        "MissionTask": ("CompanyID", "INTEGER REFERENCES Company(CompanyID)"),
        "WorkSession": ("CompanyID", "INTEGER REFERENCES Company(CompanyID)"),
    }
    for table, (column, declaration) in additions.items():
        if _table_exists(c, table) and not _column_exists(c, table, column):
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    c.execute("""
        CREATE TABLE IF NOT EXISTS CompanyTeam (
            TeamID INTEGER PRIMARY KEY AUTOINCREMENT,
            TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
            CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
            TeamName TEXT NOT NULL,
            LeaderEmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
            IsActive INTEGER NOT NULL DEFAULT 1 CHECK (IsActive IN (0, 1)),
            CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (CompanyID, TeamName)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS CompanyTeamMember (
            TeamID INTEGER NOT NULL REFERENCES CompanyTeam(TeamID) ON DELETE CASCADE,
            TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
            CompanyID INTEGER NOT NULL REFERENCES Company(CompanyID),
            EmployeeID INTEGER NOT NULL REFERENCES Employee(EmployeeID),
            CreatedAt TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (CompanyID, EmployeeID)
        )
    """)
    for index_sql in (
        "CREATE INDEX IF NOT EXISTS ix_mission_company ON Mission(TenantID, CompanyID)",
        "CREATE INDEX IF NOT EXISTS ix_missiontask_company ON MissionTask(CompanyID, EmployeeID, MissionID)",
        "CREATE INDEX IF NOT EXISTS ix_worksession_company ON WorkSession(CompanyID, EmployeeID, LogoutTime)",
        "CREATE INDEX IF NOT EXISTS ix_service_company ON Service(TenantID, CompanyID)",
        "CREATE INDEX IF NOT EXISTS ix_section_company ON SectionCatalog(TenantID, CompanyID)",
        "CREATE INDEX IF NOT EXISTS ix_companyteam_member ON CompanyTeamMember(TenantID, CompanyID, EmployeeID)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_companyteam_one_leader_per_company ON CompanyTeam(CompanyID, LeaderEmployeeID)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_one_active_work_session_per_employee ON WorkSession(EmployeeID) WHERE LogoutTime IS NULL",
    ):
        c.execute(index_sql)

    roots = c.execute("""
        SELECT CompanyID, CompanyType FROM Company
        WHERE ParentCompanyID IS NULL
    """).fetchall()
    if len(roots) == 1 and str(roots[0]["CompanyType"] or "").lower() == "standalone":
        company_id = roots[0]["CompanyID"]
        for table in ("Service", "SectionCatalog", "Mission", "Client"):
            if _table_exists(c, table) and _column_exists(c, table, "CompanyID"):
                c.execute(
                    f"UPDATE {table} SET CompanyID = ? WHERE CompanyID IS NULL",
                    (company_id,),
                )
        c.execute("UPDATE Employee SET CompanyID=? WHERE CompanyID IS NULL", (company_id,))
        tenant_id = c.execute(
            "SELECT TenantID FROM Company WHERE CompanyID=?", (company_id,)
        ).fetchone()[0]
        c.execute("""
            INSERT OR IGNORE INTO EmployeeCompanyAccess (EmployeeID, CompanyID, IsActive)
            SELECT EmployeeID, ?, 1 FROM Employee WHERE TenantID = ? AND IsActive = 1
        """, (company_id, tenant_id))
        c.execute("""
            INSERT OR IGNORE INTO CompanyRoleAssignment (EmployeeID, CompanyID, RoleCode)
            SELECT
                e.EmployeeID,
                ?,
                CASE
                    WHEN LOWER(TRIM(COALESCE(e.Classification, ''))) = 'administrator'
                        THEN 'standalone_company_admin'
                    WHEN LOWER(TRIM(COALESCE(e.Classification, ''))) = 'managing partner'
                        THEN 'standalone_company_managing_partner'
                    ELSE 'employee'
                END
            FROM Employee e
            WHERE e.IsActive = 1 AND NOT EXISTS (
                SELECT 1 FROM CompanyRoleAssignment r
                WHERE r.EmployeeID=e.EmployeeID AND r.CompanyID=?
            )
        """, (company_id, company_id))
        c.execute("""
            UPDATE MissionTask
            SET CompanyID = (
                SELECT m.CompanyID FROM Mission m
                WHERE m.MissionID = MissionTask.MissionID
            )
            WHERE CompanyID IS NULL
        """)
        c.execute("""
            UPDATE WorkSession
            SET CompanyID = (
                SELECT m.CompanyID FROM Mission m
                WHERE m.MissionID = WorkSession.MissionID
            )
            WHERE CompanyID IS NULL
        """)
        c.execute("""
            UPDATE WorkSession
            SET CompanyID = (
                SELECT t.CompanyID FROM MissionTask t
                WHERE t.TaskID = WorkSession.TaskID
            )
            WHERE CompanyID IS NULL AND MissionID IS NULL AND TaskID IS NOT NULL
        """)
        # Resolve legacy name-only assignments only when the employee has
        # active access to the mission's already-known company.
        c.execute("""
            UPDATE MissionTask
            SET EmployeeID = (
                SELECT e.EmployeeID
                FROM Employee e
                JOIN Mission m ON m.MissionID = MissionTask.MissionID
                JOIN EmployeeCompanyAccess a
                  ON a.EmployeeID = e.EmployeeID
                 AND a.CompanyID = m.CompanyID
                 AND a.IsActive = 1
                WHERE e.TenantID = m.TenantID
                  AND e.EmployeeName = MissionTask.TeamMemberName
                  AND e.IsActive = 1
            )
            WHERE EmployeeID IS NULL AND CompanyID IS NOT NULL
              AND EXISTS (SELECT 1 FROM Mission m
                          WHERE m.MissionID=MissionTask.MissionID
                            AND m.CompanyID=MissionTask.CompanyID)
        """)
    else:
        # Only derive child ownership where the parent record is already
        # explicitly scoped. Never infer from Employee.CompanyID.
        c.execute("""
            UPDATE MissionTask
            SET CompanyID = (
                SELECT m.CompanyID FROM Mission m
                WHERE m.MissionID = MissionTask.MissionID
            )
            WHERE CompanyID IS NULL
              AND EXISTS (SELECT 1 FROM Mission m
                          WHERE m.MissionID = MissionTask.MissionID
                            AND m.CompanyID IS NOT NULL)
        """)
        c.execute("""
            UPDATE WorkSession
            SET CompanyID = (
                SELECT m.CompanyID FROM Mission m
                WHERE m.MissionID = WorkSession.MissionID
            )
            WHERE CompanyID IS NULL
              AND EXISTS (SELECT 1 FROM Mission m
                          WHERE m.MissionID = WorkSession.MissionID
                            AND m.CompanyID IS NOT NULL)
        """)
        c.execute("""
            UPDATE MissionTask
            SET EmployeeID = (
                SELECT e.EmployeeID
                FROM Employee e
                JOIN Mission m ON m.MissionID = MissionTask.MissionID
                JOIN EmployeeCompanyAccess a
                  ON a.EmployeeID = e.EmployeeID
                 AND a.CompanyID = m.CompanyID
                 AND a.IsActive = 1
                WHERE e.TenantID = m.TenantID
                  AND e.EmployeeName = MissionTask.TeamMemberName
                  AND e.IsActive = 1
            )
            WHERE EmployeeID IS NULL AND CompanyID IS NOT NULL
              AND EXISTS (SELECT 1 FROM Mission m
                          WHERE m.MissionID=MissionTask.MissionID
                            AND m.CompanyID=MissionTask.CompanyID)
        """)

    _migrate_legacy_company_teams(c)
    _rebuild_company_unique_tables(c)
    # Recreate indexes that may have been removed when legacy tables were rebuilt.
    for index_sql in (
        "CREATE INDEX IF NOT EXISTS ix_mission_company ON Mission(TenantID, CompanyID)",
        "CREATE INDEX IF NOT EXISTS ix_missiontask_company ON MissionTask(CompanyID, EmployeeID, MissionID)",
        "CREATE INDEX IF NOT EXISTS ix_worksession_company ON WorkSession(CompanyID, EmployeeID, LogoutTime)",
        "CREATE INDEX IF NOT EXISTS ix_service_company ON Service(TenantID, CompanyID)",
        "CREATE INDEX IF NOT EXISTS ix_section_company ON SectionCatalog(TenantID, CompanyID)",
        "CREATE INDEX IF NOT EXISTS ix_companyteam_member ON CompanyTeamMember(TenantID, CompanyID, EmployeeID)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_companyteam_one_leader_per_company ON CompanyTeam(CompanyID, LeaderEmployeeID)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_one_active_work_session_per_employee ON WorkSession(EmployeeID) WHERE LogoutTime IS NULL",
    ):
        c.execute(index_sql)
    _refresh_company_scoped_views(c)


def _migrate_company_scope(c) -> None:
    """Apply the full company-scope schema/backfill as one recoverable phase."""
    # Finish any earlier legacy-schema work before beginning this independently
    # atomic phase. The company-scope changes themselves then commit together.
    if c.in_transaction:
        c.commit()

    c.execute("PRAGMA foreign_keys = OFF")
    try:
        c.execute("BEGIN IMMEDIATE")
        _migrate_company_scope_steps(c)
        violations = c.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(
                "Foreign-key validation failed during company-scope migration: "
                f"{[tuple(row) for row in violations]}"
            )
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.execute("PRAGMA foreign_keys = ON")


def _migrate(c, tenant_id: int = 1) -> None:
    """
    Migrate existing operational tables while preserving IDs
    and relationships.
    """


    # TYMENARO_COMPANY_SCHEMA_GUARD_V1
    # Fail closed on legacy Company schemas; never rebuild populated Company.
    company_columns = {
        row[1] for row in c.execute("PRAGMA table_info(Company)").fetchall()
    }
    required_company_columns = {
        "CompanyID", "TenantID", "ParentCompanyID",
        "CompanyName", "CompanyCode", "CompanyType",
        "IsActive", "CreatedAt",
    }
    missing_company_columns = required_company_columns - company_columns

    if missing_company_columns:
        raise RuntimeError(
            "Tenant Company schema is legacy or incomplete. "
            "Automatic migration stopped without modifying Company. "
            f"Missing columns: {sorted(missing_company_columns)}"
        )

    employee_columns = {
        row[1] for row in c.execute("PRAGMA table_info(Employee)").fetchall()
    }

    employee_foreign_keys = c.execute(
        "PRAGMA foreign_key_list(Employee)"
    ).fetchall()

    if any(str(row[2]).lower() == "tenant" for row in employee_foreign_keys):
        raise RuntimeError(
            "Employee still has the legacy Tenant foreign key. "
            "Automatic Employee rebuild is blocked to protect existing "
            "employee relationships. A separately reviewed migration is required."
        )

    if "CompanyID" not in employee_columns:
        c.execute(
            "ALTER TABLE Employee ADD COLUMN "
            "CompanyID INTEGER REFERENCES Company(CompanyID)"
        )

    if "TeamLeaderEmployeeID" not in employee_columns:
        c.execute(
            "ALTER TABLE Employee ADD COLUMN "
            "TeamLeaderEmployeeID INTEGER REFERENCES Employee(EmployeeID)"
        )

# ---- Service.Letter ----

    if (
        _table_exists(c, "Service")
        and not _column_exists(c, "Service", "Letter")
    ):
        c.execute(
            "ALTER TABLE Service ADD COLUMN Letter TEXT DEFAULT ''"
        )

    # ---- Client extended columns ----

    new_client_cols = [
        ("Phone2", "TEXT"),
        ("Building", "TEXT"),
        ("Street", "TEXT"),
        ("City", "TEXT"),
        ("Region", "TEXT"),
        ("Country", "TEXT"),
        ("Nationality", "TEXT"),
        ("ClientType", "TEXT"),
        ("TeamLeader", "TEXT"),
        ("IndustryID", "INTEGER"),
        ("CompanyID", "INTEGER REFERENCES Company(CompanyID)"),
    ]

    if _table_exists(c, "Client"):
        for name, typ in new_client_cols:
            if not _column_exists(c, "Client", name):
                c.execute(
                    f"ALTER TABLE Client ADD COLUMN {name} {typ}"
                )

    # ---- SectionCatalog.IsDeleted ----

    if (
        _table_exists(c, "SectionCatalog")
        and not _column_exists(c, "SectionCatalog", "IsDeleted")
    ):
        c.execute("""
            ALTER TABLE SectionCatalog
            ADD COLUMN IsDeleted INTEGER NOT NULL DEFAULT 0
        """)

    # ---- Determine which tables require rebuilding ----

    employee_needs_migration = False

    if _table_exists(c, "Employee"):
        employee_fks = c.execute(
            "PRAGMA foreign_key_list(Employee)"
        ).fetchall()

        employee_needs_migration = any(
            row["table"] == "Tenant"
            for row in employee_fks
        )

    industry_needs_migration = (
        _table_exists(c, "Industry")
        and not _column_exists(c, "Industry", "TenantID")
    )

    section_needs_migration = (
        _table_exists(c, "SectionCatalog")
        and not _column_exists(c, "SectionCatalog", "TenantID")
    )

    if not (
        employee_needs_migration
        or industry_needs_migration
        or section_needs_migration
    ):
        _migrate_company_scope(c)
        return

    # Existing catalogs are assigned to the verified tenant.

    if industry_needs_migration or section_needs_migration:
        tenant = c.execute("""
            SELECT TenantID
            FROM Tenant
            WHERE TenantID = ?
        """, (tenant_id,)).fetchone()

        if tenant is None:
            raise RuntimeError(
                f"TenantID={tenant_id} does not exist. "
                "Catalog migration cancelled."
            )

    # Foreign keys must be disabled outside a transaction.

    c.commit()
    c.execute("PRAGMA foreign_keys = OFF")

    try:
        c.execute("BEGIN IMMEDIATE")

        # ----------------------------------------------------
        # 1. REBUILD EMPLOYEE
        # ----------------------------------------------------

        if employee_needs_migration:
            c.execute("DROP TABLE IF EXISTS Employee_new")

            c.execute("""
                CREATE TABLE Employee_new (
                    EmployeeID INTEGER PRIMARY KEY AUTOINCREMENT,
                    TenantID INTEGER NOT NULL DEFAULT 0,
                    EmployeeName TEXT NOT NULL,
                    LoginCode TEXT NOT NULL,
                    Username TEXT NOT NULL,
                    PasswordHash TEXT NOT NULL,
                    IsActive INTEGER DEFAULT 1,
                    IsTeamLead INTEGER DEFAULT 0,
                    Classification TEXT,
                    TeamLeader TEXT,
                    UNIQUE(TenantID, EmployeeName)
                )
            """)

            c.execute("""
                INSERT INTO Employee_new (
                    EmployeeID,
                    TenantID,
                    EmployeeName,
                    LoginCode,
                    Username,
                    PasswordHash,
                    IsActive,
                    IsTeamLead,
                    Classification,
                    TeamLeader
                )
                SELECT
                    EmployeeID,
                    TenantID,
                    EmployeeName,
                    LoginCode,
                    Username,
                    PasswordHash,
                    IsActive,
                    IsTeamLead,
                    Classification,
                    TeamLeader
                FROM Employee
            """)

            c.execute("DROP TABLE Employee")

            c.execute(
                "ALTER TABLE Employee_new RENAME TO Employee"
            )

            c.execute("""
                CREATE UNIQUE INDEX ux_emp_uname
                ON Employee(LOWER(Username))
            """)

        # ----------------------------------------------------
        # 2. REBUILD INDUSTRY
        # ----------------------------------------------------

        if industry_needs_migration:
            c.execute("DROP TABLE IF EXISTS Industry_new")

            c.execute("""
                CREATE TABLE Industry_new (
                    IndustryID INTEGER PRIMARY KEY AUTOINCREMENT,
                    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
                    ClientType TEXT NOT NULL,
                    Industry TEXT NOT NULL,
                    UNIQUE(TenantID, ClientType, Industry)
                )
            """)

            c.execute("""
                INSERT INTO Industry_new (
                    IndustryID,
                    TenantID,
                    ClientType,
                    Industry
                )
                SELECT
                    IndustryID,
                    ?,
                    ClientType,
                    Industry
                FROM Industry
            """, (tenant_id,))

            c.execute("DROP TABLE Industry")

            c.execute(
                "ALTER TABLE Industry_new RENAME TO Industry"
            )

        # ----------------------------------------------------
        # 3. REBUILD SECTION CATALOG
        # ----------------------------------------------------

        if section_needs_migration:
            c.execute("DROP TABLE IF EXISTS SectionCatalog_new")

            c.execute("""
                CREATE TABLE SectionCatalog_new (
                    SectionID INTEGER PRIMARY KEY AUTOINCREMENT,
                    TenantID INTEGER NOT NULL REFERENCES Tenant(TenantID),
                    Industry TEXT NOT NULL,
                    Service TEXT NOT NULL,
                    SectionName TEXT,
                    SubSectionName TEXT,
                    SubSubSectionName TEXT,
                    Remarks TEXT,
                    DefaultHours REAL DEFAULT 1,
                    IsDeleted INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(
                        TenantID,
                        Industry,
                        Service,
                        SectionName,
                        SubSectionName,
                        SubSubSectionName
                    )
                )
            """)

            c.execute("""
                INSERT INTO SectionCatalog_new (
                    SectionID,
                    TenantID,
                    Industry,
                    Service,
                    SectionName,
                    SubSectionName,
                    SubSubSectionName,
                    Remarks,
                    DefaultHours,
                    IsDeleted
                )
                SELECT
                    SectionID,
                    ?,
                    Industry,
                    Service,
                    SectionName,
                    SubSectionName,
                    SubSubSectionName,
                    Remarks,
                    DefaultHours,
                    COALESCE(IsDeleted, 0)
                FROM SectionCatalog
            """, (tenant_id,))

            c.execute("DROP TABLE SectionCatalog")

            c.execute(
                "ALTER TABLE SectionCatalog_new RENAME TO SectionCatalog"
            )

        # ----------------------------------------------------
        # 4. VALIDATE FOREIGN KEYS
        # ----------------------------------------------------

        violations = c.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if violations:
            details = [
                tuple(row) for row in violations
            ]

            raise RuntimeError(
                "Foreign-key violations detected. "
                f"Migration cancelled: {details}"
            )

        c.commit()

        print("Employee migration completed.")
        print("Industry migration completed.")
        print("SectionCatalog migration completed.")
        print("Foreign-key validation passed.")
        _migrate_company_scope(c)

    except Exception:
        c.rollback()
        raise

    finally:
        c.execute("PRAGMA foreign_keys = ON")


# ============================================================
# LEGACY DATABASE INITIALIZATION
# ============================================================

def init_db() -> None:
    """
    Initialize the original shared database.

    Kept for backward compatibility during the transition.
    """
    c = connect()

    try:
        c.executescript(SCHEMA)

        _migrate(c)

        c.execute("DROP INDEX IF EXISTS ux_client_name")
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_client_company_name
            ON Client(TenantID, CompanyID, CustomerName)
            WHERE CompanyID IS NOT NULL
        """)
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_client_shared_name
            ON Client(TenantID, CustomerName)
            WHERE CompanyID IS NULL
        """)

        c.commit()

    finally:
        c.close()


# ============================================================
# MASTER DATABASE INITIALIZATION
# ============================================================

def init_master_db() -> None:
    """
    Initialize the central master database.

    Creates:
    - TenantDirectory
    - SuperAdmin
    - AuthSession
    - ImportLog
    - MigrationLog

    Does not import or copy company records.
    """
    path = str(MASTER_DB_PATH)

    os.makedirs(os.path.dirname(path), exist_ok=True)

    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")

    try:
        c.executescript(MASTER_SCHEMA)

        # Backward-compatible addition for existing master databases.
        # CompanyID remains nullable until an employee selects a company.
        if not _column_exists(c, "AuthSession", "CompanyID"):
            c.execute(
                "ALTER TABLE AuthSession ADD COLUMN CompanyID INTEGER"
            )

        if not _column_exists(c, "AuthSession", "ContextType"):
            c.execute(
                "ALTER TABLE AuthSession "
                "ADD COLUMN ContextType TEXT NOT NULL DEFAULT 'operational'"
            )

        if not _column_exists(c, "AuthSession", "HoldingCompanyID"):
            c.execute(
                "ALTER TABLE AuthSession ADD COLUMN HoldingCompanyID INTEGER"
            )

        c.execute("""
            CREATE TABLE IF NOT EXISTS EmployeeDirectory (
                NormalizedUsername TEXT NOT NULL COLLATE BINARY,
                TenantID INTEGER NOT NULL,
                EmployeeID INTEGER NOT NULL,
                CreatedAt TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%f', 'now')
                ),
                PRIMARY KEY (NormalizedUsername),
                UNIQUE (TenantID, EmployeeID),
                FOREIGN KEY (TenantID)
                    REFERENCES TenantDirectory(TenantID)
            )
        """)

        c.execute("""
            CREATE INDEX IF NOT EXISTS ix_employeedirectory_tenant
            ON EmployeeDirectory(TenantID)
        """)

        violations = c.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if violations:
            raise RuntimeError(
                "Master database foreign-key violations: "
                f"{[tuple(row) for row in violations]}"
            )

        c.commit()

        result = c.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        if result != "ok":
            raise RuntimeError(
                f"Master database integrity check failed: {result}"
            )

        print("Master database initialized successfully.")

    except Exception:
        c.rollback()
        raise

    finally:
        c.close()


# ============================================================
# MASTER TENANT REGISTRATION
# ============================================================

def register_master_tenant(
    tenant_id: int,
    company_name: str,
    company_code: str,
    industry: str,
    is_active: int = 1,
) -> None:
    """
    Register a company in the master tenant directory.

    Existing company details cannot be silently replaced.

    This function does not create its tenant database.
    """
    tenant_id = int(tenant_id)

    company_name = company_name.strip()
    company_code = company_code.strip().upper()
    industry = industry.strip()

    if tenant_id <= 0:
        raise ValueError("Invalid tenant ID.")

    if not company_name:
        raise ValueError("Company name is required.")

    if not company_code:
        raise ValueError("Company code is required.")

    if not industry:
        raise ValueError("Industry is required.")

    if is_active not in (0, 1):
        raise ValueError("is_active must be 0 or 1.")

    database_file = tenant_db_path(tenant_id).name

    c = connect_master()

    try:
        existing = c.execute("""
            SELECT *
            FROM TenantDirectory
            WHERE TenantID = ?
        """, (tenant_id,)).fetchone()

        if existing:
            if (
                existing["CompanyName"] != company_name
                or existing["CompanyCode"].upper() != company_code
                or existing["Industry"] != industry
                or existing["DatabaseFile"] != database_file
            ):
                raise ValueError(
                    f"Tenant {tenant_id} is already registered "
                    "with different company details."
                )

            c.execute("""
                UPDATE TenantDirectory
                SET IsActive = ?
                WHERE TenantID = ?
            """, (is_active, tenant_id))

        else:
            c.execute("""
                INSERT INTO TenantDirectory (
                    TenantID,
                    CompanyName,
                    CompanyCode,
                    Industry,
                    IsActive,
                    DatabaseFile
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                tenant_id,
                company_name,
                company_code,
                industry,
                is_active,
                database_file,
            ))

        c.commit()

    except Exception:
        c.rollback()
        raise

    finally:
        c.close()


# ============================================================
# TENANT DATABASE INITIALIZATION
# ============================================================

def _preflight_tenant_database_identity(
    c,
    tenant_id: int,
    tenant_name: str,
    tenant_industry: str,
) -> None:
    """
    Verify an existing tenant database identity before any schema changes.

    A database with no user tables is considered genuinely empty and may
    proceed to first-time schema creation. Any nonempty database must
    already contain exactly the expected Tenant identity.
    """
    schema_objects = {
        (row["type"], row["name"])
        for row in c.execute("""
            SELECT type, name
            FROM sqlite_master
            WHERE type IN ('table', 'view', 'trigger', 'index')
              AND name NOT LIKE 'sqlite_%'
        """).fetchall()
    }

    if not schema_objects:
        return

    tables = {
        name
        for object_type, name in schema_objects
        if object_type == "table"
    }

    if "Tenant" not in tables:
        raise RuntimeError(
            "Tenant database is not empty but has no Tenant identity table. "
            "Initialization stopped before schema changes."
        )

    columns = {
        row[1]
        for row in c.execute("PRAGMA table_info(Tenant)").fetchall()
    }
    required = {"TenantID", "CompanyName", "Industry"}
    missing = required - columns

    if missing:
        raise RuntimeError(
            "Tenant database identity schema is incomplete. "
            f"Missing columns: {sorted(missing)}. "
            "Initialization stopped before schema changes."
        )

    identities = c.execute("""
        SELECT TenantID, CompanyName, Industry
        FROM Tenant
        ORDER BY TenantID
    """).fetchall()

    if len(identities) != 1:
        raise RuntimeError(
            "Nonempty tenant database must contain exactly one "
            "verifiable Tenant identity. "
            f"Found {len(identities)} identity rows. "
            "Initialization stopped before schema changes."
        )

    identity = identities[0]

    if (
        identity["TenantID"] != tenant_id
        or identity["CompanyName"] != tenant_name
        or identity["Industry"] != tenant_industry
    ):
        raise RuntimeError(
            "Tenant database identity does not match the master "
            "tenant directory. Initialization stopped before schema changes."
        )



def _bootstrap_legacy_standalone_company(c, tenant_id: int) -> None:
    """Bootstrap a standalone root only for an existing legacy tenant DB."""
    tenant_rows = c.execute(
        """
        SELECT TenantID, CompanyName, Industry, IsActive
        FROM Tenant
        ORDER BY TenantID
        """
    ).fetchall()

    if (
        len(tenant_rows) != 1
        or int(tenant_rows[0]["TenantID"]) != int(tenant_id)
    ):
        raise RuntimeError(
            "Legacy company bootstrap stopped: tenant identity is not unique "
            "or does not match the requested tenant."
        )

    # Never add a root or otherwise modify an existing company hierarchy.
    if int(c.execute("SELECT COUNT(*) FROM Company").fetchone()[0]) != 0:
        return

    master = connect_master()
    try:
        directory = master.execute(
            """
            SELECT TenantID, CompanyName, CompanyCode, Industry,
                   IsActive, DatabaseFile
            FROM TenantDirectory
            WHERE TenantID = ?
            """,
            (tenant_id,),
        ).fetchone()
    finally:
        master.close()

    if directory is None:
        raise RuntimeError(
            f"Legacy company bootstrap stopped: tenant {tenant_id} "
            "is missing from master TenantDirectory."
        )

    if directory["DatabaseFile"] != tenant_db_path(tenant_id).name:
        raise RuntimeError(
            "Legacy company bootstrap stopped: tenant database filename "
            "does not match the master directory."
        )

    tenant = tenant_rows[0]
    if (
        str(tenant["CompanyName"]).strip()
        != str(directory["CompanyName"]).strip()
        or str(tenant["Industry"]).strip()
        != str(directory["Industry"]).strip()
        or int(tenant["IsActive"]) != int(directory["IsActive"])
        or not bool(directory["IsActive"])
    ):
        raise RuntimeError(
            "Legacy company bootstrap stopped: tenant identity differs "
            "from master TenantDirectory or tenant is inactive."
        )

    company_name = str(directory["CompanyName"] or "").strip()
    company_code = str(directory["CompanyCode"] or "").strip().upper()
    if not company_name or not company_code:
        raise RuntimeError(
            "Legacy company bootstrap stopped: master company name/code is blank."
        )

    c.execute(
        """
        INSERT INTO Company (
            TenantID, ParentCompanyID, CompanyName,
            CompanyCode, CompanyType, IsActive
        )
        VALUES (?, NULL, ?, ?, 'standalone', ?)
        """,
        (
            tenant_id,
            company_name,
            company_code,
            int(directory["IsActive"]),
        ),
    )

    created = c.execute(
        """
        SELECT TenantID, ParentCompanyID, CompanyName,
               CompanyCode, CompanyType, IsActive
        FROM Company
        WHERE TenantID = ?
        """,
        (tenant_id,),
    ).fetchall()

    if (
        len(created) != 1
        or created[0]["ParentCompanyID"] is not None
        or created[0]["CompanyName"] != company_name
        or created[0]["CompanyCode"] != company_code
        or created[0]["CompanyType"] != "standalone"
        or int(created[0]["IsActive"]) != int(directory["IsActive"])
    ):
        raise RuntimeError("Legacy company bootstrap verification failed.")


def init_tenant_db(
    tenant_id: int,
    company_name: str | None = None,
    industry: str | None = None,
) -> None:
    """
    Initialize one tenant's operational database.

    Requirements:
    - Tenant must already exist in master.db.
    - Tenant must be active.
    - Database identity must match the master directory.

    This function:
    - Creates the operational schema if missing.
    - Runs the existing schema migrations.
    - Creates the tenant identity row if missing.
    - Validates foreign keys and database integrity.

    It does NOT:
    - Import Excel files.
    - Copy data from audit.db.
    - Create employees or administrators.
    - Modify another tenant's database.
    """
    tenant_id = int(tenant_id)

    if tenant_id <= 0:
        raise ValueError("Invalid tenant ID.")

    master = connect_master()

    try:
        tenant = master.execute("""
            SELECT
                TenantID,
                CompanyName,
                CompanyCode,
                Industry,
                IsActive,
                DatabaseFile
            FROM TenantDirectory
            WHERE TenantID = ?
        """, (tenant_id,)).fetchone()

        if tenant is None:
            raise ValueError(
                f"Tenant {tenant_id} is not registered "
                "in the master database."
            )

        if company_name is not None:
            if company_name.strip() != tenant["CompanyName"]:
                raise ValueError(
                    "Company name does not match the master "
                    "tenant directory."
                )

        if industry is not None:
            if industry.strip() != tenant["Industry"]:
                raise ValueError(
                    "Industry does not match the master "
                    "tenant directory."
                )

        expected_filename = tenant_db_path(tenant_id).name

        if tenant["DatabaseFile"] != expected_filename:
            raise RuntimeError(
                "Tenant database filename does not match "
                "the configured tenant database path."
            )

        if not tenant["IsActive"]:
            raise ValueError(
                f"Tenant {tenant_id} is inactive."
            )

        tenant_name = tenant["CompanyName"]
        tenant_industry = tenant["Industry"]
        tenant_active = int(tenant["IsActive"])

    finally:
        master.close()

    path = tenant_db_path(tenant_id)

    os.makedirs(os.path.dirname(str(path)), exist_ok=True)

    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")

    try:
        # Verify an existing database before any schema changes.
        _preflight_tenant_database_identity(
            c,
            tenant_id,
            tenant_name,
            tenant_industry,
        )

        # Create operational tables and views.
        # Capture whether this database already had a tenant identity
        # before SCHEMA creates any missing legacy tables.
        had_existing_tenant_identity = (
            c.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'Tenant'"
            ).fetchone()
            is not None
        )
        if had_existing_tenant_identity:
            had_existing_tenant_identity = (
                c.execute("SELECT 1 FROM Tenant LIMIT 1").fetchone()
                is not None
            )

        c.executescript(SCHEMA)

        if had_existing_tenant_identity:
            _bootstrap_legacy_standalone_company(c, tenant_id)

        # Apply migrations using the verified tenant identity.
        _migrate(c, tenant_id=tenant_id)

        # Preserve existing uniqueness rule.
        c.execute("DROP INDEX IF EXISTS ux_client_name")
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_client_company_name
            ON Client(TenantID, CompanyID, CustomerName)
            WHERE CompanyID IS NOT NULL
        """)
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_client_shared_name
            ON Client(TenantID, CustomerName)
            WHERE CompanyID IS NULL
        """)

        # Check tenant identity.
        existing = c.execute("""
            SELECT TenantID, CompanyName, Industry
            FROM Tenant
            WHERE TenantID = ?
        """, (tenant_id,)).fetchone()

        if existing is None:

            other_tenants = c.execute(
                "SELECT TenantID FROM Tenant"
            ).fetchall()

            if other_tenants:
                raise RuntimeError(
                    "The tenant database already contains "
                    "a different tenant identity."
                )

            c.execute("""
                INSERT INTO Tenant (
                    TenantID,
                    CompanyName,
                    Industry,
                    IsActive
                )
                VALUES (?, ?, ?, ?)
            """, (
                tenant_id,
                tenant_name,
                tenant_industry,
                tenant_active,
            ))

        else:
            if (
                existing["CompanyName"] != tenant_name
                or existing["Industry"] != tenant_industry
            ):
                raise RuntimeError(
                    "Tenant database identity does not match "
                    "the master tenant directory."
                )

        # A tenant database must contain only its own identity.
        other_tenants = c.execute("""
            SELECT TenantID
            FROM Tenant
            WHERE TenantID != ?
        """, (tenant_id,)).fetchall()

        if other_tenants:
            raise RuntimeError(
                "Unexpected additional tenant identities "
                "found in tenant database: "
                f"{[row['TenantID'] for row in other_tenants]}"
            )

        # Validate foreign keys.
        violations = c.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if violations:
            raise RuntimeError(
                "Tenant database foreign-key violations: "
                f"{[tuple(row) for row in violations]}"
            )


        # Validate database integrity before committing.
        result = c.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        if result != "ok":
            raise RuntimeError(
                f"Tenant database integrity check failed: {result}"
            )

        c.commit()

        print(
            "Tenant database initialized successfully: "
            f"{tenant_name} (TenantID={tenant_id})"
        )

    except Exception:
        c.rollback()
        raise

    finally:
        c.close()
