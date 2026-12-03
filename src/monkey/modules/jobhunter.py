"""Local data foundation for the trusted JobHunter module."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from monkey.module_registry import ModuleHealth
from monkey.modules.jobhunter_jobs import JobRepository
from monkey.modules.jobhunter_profile import (
    MAX_PROFILE_BYTES,
    PARSER_VERSION,
    ParsedCandidateProfile,
    ProfileParseError,
    parse_candidate_profile,
)

_SCHEMA_VERSION = 3
_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_PROFILE_IMPORTS_TABLE = """
    CREATE TABLE IF NOT EXISTS profile_imports (
        import_id INTEGER PRIMARY KEY,
        content_hash TEXT NOT NULL,
        parser_version TEXT NOT NULL,
        source_profile_version TEXT,
        source_markdown TEXT NOT NULL,
        imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (content_hash, parser_version)
    )
    """
_PROFILE_SKILLS_TABLE = """
    CREATE TABLE IF NOT EXISTS profile_skills (
        skill_id INTEGER PRIMARY KEY,
        profile_id INTEGER NOT NULL
            REFERENCES candidate_profile(profile_id) ON DELETE CASCADE,
        import_id INTEGER
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        category TEXT,
        name TEXT NOT NULL CHECK (length(trim(name)) > 0),
        proficiency TEXT,
        years_experience REAL
            CHECK (years_experience IS NULL OR years_experience >= 0),
        ordinal INTEGER
    )
    """
_PROFILE_SKILLS_INDEX = """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_profile_skills_import_name
    ON profile_skills(import_id, category, name)
    WHERE import_id IS NOT NULL
    """
_SCHEMA_STATEMENTS = (
    _PROFILE_IMPORTS_TABLE,
    """
    CREATE TABLE IF NOT EXISTS candidate_profile (
        profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1),
        current_import_id INTEGER
            REFERENCES profile_imports(import_id) ON DELETE RESTRICT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_personal_details (
        import_id INTEGER PRIMARY KEY
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        full_name TEXT,
        email TEXT,
        phone TEXT,
        location TEXT,
        professional_status TEXT,
        graduation TEXT,
        professional_links TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_education (
        education_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        title TEXT,
        qualification TEXT,
        field_of_study TEXT,
        institution TEXT,
        location TEXT,
        period TEXT,
        graduation TEXT,
        details TEXT,
        UNIQUE (import_id, ordinal)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_experience (
        experience_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        record_type TEXT NOT NULL,
        title TEXT,
        organization TEXT,
        role TEXT,
        location TEXT,
        period TEXT,
        details TEXT,
        UNIQUE (import_id, ordinal)
    )
    """,
    _PROFILE_SKILLS_TABLE,
    _PROFILE_SKILLS_INDEX,
    """
    CREATE TABLE IF NOT EXISTS profile_languages (
        language_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        name TEXT NOT NULL,
        proficiency TEXT,
        notes TEXT,
        UNIQUE (import_id, ordinal)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_roles (
        role_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        title TEXT NOT NULL,
        preference TEXT NOT NULL,
        UNIQUE (import_id, ordinal)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_locations (
        location_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        preference_type TEXT NOT NULL,
        detail TEXT NOT NULL,
        UNIQUE (import_id, ordinal)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_work_authorization (
        authorization_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        topic TEXT NOT NULL,
        statement TEXT NOT NULL,
        UNIQUE (import_id, ordinal)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile_preferences (
        preference_id INTEGER PRIMARY KEY,
        import_id INTEGER NOT NULL
            REFERENCES profile_imports(import_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        category TEXT NOT NULL,
        detail TEXT NOT NULL,
        UNIQUE (import_id, ordinal)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS jobs (
        job_id INTEGER PRIMARY KEY,
        source TEXT NOT NULL DEFAULT 'manual',
        source_job_id TEXT,
        title TEXT NOT NULL CHECK (length(trim(title)) > 0),
        employer TEXT NOT NULL CHECK (length(trim(employer)) > 0),
        location TEXT,
        country TEXT,
        url TEXT,
        description TEXT,
        posted_at TEXT,
        deadline TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (source, source_job_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS applications (
        application_id INTEGER PRIMARY KEY,
        job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(job_id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'saved',
        applied_at TEXT,
        deadline TEXT,
        follow_up_at TEXT,
        notes TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS application_events (
        event_id INTEGER PRIMARY KEY,
        application_id INTEGER NOT NULL
            REFERENCES applications(application_id) ON DELETE CASCADE,
        old_status TEXT,
        new_status TEXT NOT NULL,
        note TEXT,
        occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS job_assessments (
        assessment_id INTEGER PRIMARY KEY,
        job_id INTEGER NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
        profile_id INTEGER NOT NULL
            REFERENCES candidate_profile(profile_id) ON DELETE CASCADE,
        assessment_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
)

_PROFILE_TEMPLATE = """# Candidate Profile

Edit this file with information you choose to keep for your job search.
All fields are optional. This Markdown file is stored locally by MONKEY.

## Personal and contact information (optional)
- Name:
- Email:
- Phone:
- Professional links:

## Education
- Institution, qualification, field of study, and dates:

## Work experience and internships
- Role, organization, responsibilities, achievements, and dates:

## Technical skills
- Skills and relevant experience:

## Languages
- Language and proficiency:

## Preferred roles
- Job titles, functions, or industries:

## Preferred countries and locations
- Countries, cities, or remote-work preferences:

## Work authorization and sponsorship requirements
- Countries where you are authorized to work:
- Visa or sponsorship requirements:

## Relocation constraints
- Locations or conditions that affect relocation:

## Additional notes
- Other information relevant to your job search:
"""


class ProfileImportError(Exception):
    """Base class for candidate profile import errors."""


class ProfileFileError(ProfileImportError):
    """The predefined profile file cannot be read safely."""


class ProfileImportConfirmationRequired(ProfileImportError):
    """A profile import was requested without explicit confirmation."""


class ProfileChangedSincePreviewError(ProfileImportError):
    """The profile or active database version changed after preview."""


@dataclass(frozen=True)
class ProfileImportChange:
    """One added, changed, or removed candidate profile fact."""

    key: str
    previous: str | None = field(repr=False)
    current: str | None = field(repr=False)

    @property
    def kind(self) -> str:
        if self.previous is None:
            return "added"
        if self.current is None:
            return "removed"
        return "changed"


@dataclass(frozen=True)
class ProfileImportPreview:
    """A read-only parse and diff tied to the exact source bytes."""

    content_hash: str
    active_import_id: int | None
    parsed_profile: ParsedCandidateProfile = field(repr=False)
    changes: tuple[ProfileImportChange, ...]
    source_section_changes: tuple[ProfileImportChange, ...]
    unsupported_sections: tuple[str, ...]
    warnings: tuple[str, ...]
    unchanged: bool


@dataclass(frozen=True)
class ProfileImportResult:
    """Result of committing or reactivating a confirmed profile version."""

    import_id: int
    changed: bool
    reactivated: bool


class JobHunter:
    """Provide JobHunter's local profile and job storage."""

    module_id = "jobhunter"
    name = "JobHunter"
    version = "0.1.0"
    description = "Stores local job-search profile and application data."
    capabilities = ("jobhunter.profile", "jobhunter.job_tracking")

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir.expanduser().resolve()
        self._storage_dir = self._data_dir / "jobhunter"
        self._profile_path = self._storage_dir / "candidate_profile.md"
        self._database_path = self._storage_dir / "jobhunter.sqlite3"
        self._connection: sqlite3.Connection | None = None
        self._job_repository: JobRepository | None = None

    @property
    def profile_path(self) -> Path:
        """Return the module-owned profile template path."""
        return self._profile_path

    @property
    def database_path(self) -> Path:
        """Return the module-owned SQLite database path."""
        return self._database_path

    @property
    def job_repository(self) -> JobRepository:
        """Return the job repository while the module is initialized."""
        if self._job_repository is None:
            raise RuntimeError("JobHunter is not initialized.")
        return self._job_repository

    def initialize(self) -> None:
        """Create local storage and initialize the versioned SQLite schema."""
        if self._connection is not None:
            return

        self._ensure_storage_directory()
        self._reject_link(self._database_path, "Database path")
        if self._database_path.exists() and not self._database_path.is_file():
            raise OSError(f"Database path is not a regular file: {self._database_path}")

        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(self._database_path)
            self._initialize_database(connection)
            self._ensure_profile_template()
        except Exception:
            if connection is not None:
                connection.close()
            raise
        self._connection = connection
        self._job_repository = JobRepository(connection)

    def shutdown(self) -> None:
        """Close the module-owned database connection."""
        connection = self._connection
        self._connection = None
        self._job_repository = None
        if connection is not None:
            connection.close()

    def health_check(self) -> ModuleHealth:
        """Report whether the database is initialized and usable."""
        connection = self._connection
        if connection is None:
            return ModuleHealth(
                healthy=False,
                message="JobHunter is not initialized.",
                details={"database_initialized": False},
            )
        try:
            version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            foreign_keys_enabled = (
                connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            )
            profile = connection.execute(
                "SELECT profile_id FROM candidate_profile WHERE profile_id = ?",
                (1,),
            ).fetchone()
        except (sqlite3.Error, TypeError, ValueError):
            return ModuleHealth(
                healthy=False,
                message="JobHunter database health check failed.",
                details={"database_initialized": False},
            )
        healthy = (
            version == _SCHEMA_VERSION
            and foreign_keys_enabled
            and profile is not None
        )
        return ModuleHealth(
            healthy=healthy,
            message=(
                "JobHunter database is ready."
                if healthy
                else "JobHunter database configuration is invalid."
            ),
            details={
                "database_initialized": True,
                "schema_version": version,
                "foreign_keys_enabled": foreign_keys_enabled,
            },
        )

    def preview_profile_import(self) -> ProfileImportPreview:
        """Parse the fixed Markdown profile and compare it with the active import."""
        connection = self._require_connection()
        source_bytes = self._read_profile_bytes()
        content_hash = hashlib.sha256(source_bytes).hexdigest()
        source_text, parsed = self._parse_source_bytes(source_bytes)

        row = connection.execute(
            """
            SELECT profile.current_import_id, imports.content_hash,
                   imports.parser_version, imports.source_markdown
            FROM candidate_profile AS profile
            LEFT JOIN profile_imports AS imports
              ON imports.import_id = profile.current_import_id
            WHERE profile.profile_id = ?
            """,
            (1,),
        ).fetchone()
        if row is None:
            raise ProfileImportError("Candidate profile database record is missing.")

        active_import_id = row[0]
        unchanged = (
            active_import_id is not None
            and row[1] == content_hash
            and row[2] == PARSER_VERSION
        )
        if unchanged:
            changes: tuple[ProfileImportChange, ...] = ()
            source_section_changes: tuple[ProfileImportChange, ...] = ()
        else:
            previous_profile = (
                parse_candidate_profile(row[3])
                if active_import_id is not None
                else None
            )
            changes = _profile_changes(previous_profile, parsed)
            source_section_changes = _section_changes(previous_profile, parsed)
        return ProfileImportPreview(
            content_hash=content_hash,
            active_import_id=active_import_id,
            parsed_profile=parsed,
            changes=changes,
            source_section_changes=source_section_changes,
            unsupported_sections=parsed.unsupported_sections,
            warnings=parsed.warnings,
            unchanged=unchanged,
        )

    def commit_profile_import(
        self,
        preview: ProfileImportPreview,
        *,
        confirmed: bool = False,
    ) -> ProfileImportResult | None:
        """Commit a previewed profile only after confirmation and hash checks."""
        if not isinstance(preview, ProfileImportPreview):
            raise ProfileImportError("A valid profile import preview is required.")
        if preview.unchanged:
            return None
        if confirmed is not True:
            raise ProfileImportConfirmationRequired(
                "Explicit confirmation is required before importing profile data."
            )
        if not _HASH_PATTERN.fullmatch(preview.content_hash):
            raise ProfileImportError("The profile preview hash is invalid.")

        connection = self._require_connection()
        source_bytes = self._read_profile_bytes()
        if hashlib.sha256(source_bytes).hexdigest() != preview.content_hash:
            raise ProfileChangedSincePreviewError(
                "The candidate profile changed after preview; preview it again."
            )
        source_text, parsed = self._parse_source_bytes(source_bytes)

        try:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT current_import_id FROM candidate_profile "
                "WHERE profile_id = ?",
                (1,),
            ).fetchone()
            if current is None or current[0] != preview.active_import_id:
                raise ProfileChangedSincePreviewError(
                    "The active profile import changed after preview."
                )

            existing = connection.execute(
                "SELECT import_id FROM profile_imports "
                "WHERE content_hash = ? AND parser_version = ?",
                (preview.content_hash, PARSER_VERSION),
            ).fetchone()
            reactivated = existing is not None
            if existing is None:
                cursor = connection.execute(
                    """
                    INSERT INTO profile_imports (
                        content_hash, parser_version, source_profile_version,
                        source_markdown
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        preview.content_hash,
                        PARSER_VERSION,
                        parsed.source_profile_version,
                        source_text,
                    ),
                )
                import_id = int(cursor.lastrowid)
                self._insert_profile_facts(connection, import_id, parsed)
            else:
                import_id = int(existing[0])

            connection.execute(
                "UPDATE candidate_profile SET current_import_id = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE profile_id = ?",
                (import_id, 1),
            )
            if hashlib.sha256(self._read_profile_bytes()).hexdigest() != preview.content_hash:
                raise ProfileChangedSincePreviewError(
                    "The candidate profile changed during import; no changes were saved."
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

        return ProfileImportResult(
            import_id=import_id,
            changed=True,
            reactivated=reactivated,
        )

    def _insert_profile_facts(
        self,
        connection: sqlite3.Connection,
        import_id: int,
        profile: ParsedCandidateProfile,
    ) -> None:
        personal = profile.personal
        connection.execute(
            """
            INSERT INTO profile_personal_details (
                import_id, full_name, email, phone, location,
                professional_status, graduation, professional_links
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                import_id,
                personal.full_name,
                personal.email,
                personal.phone,
                personal.location,
                personal.professional_status,
                personal.graduation,
                personal.professional_links,
            ),
        )
        for entry in profile.education:
            connection.execute(
                """
                INSERT INTO profile_education (
                    import_id, ordinal, title, qualification, field_of_study,
                    institution, location, period, graduation, details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    import_id,
                    entry.ordinal,
                    entry.title,
                    entry.qualification,
                    entry.field_of_study,
                    entry.institution,
                    entry.location,
                    entry.period,
                    entry.graduation,
                    entry.details,
                ),
            )
        for entry in profile.experience:
            connection.execute(
                """
                INSERT INTO profile_experience (
                    import_id, ordinal, record_type, title, organization,
                    role, location, period, details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    import_id,
                    entry.ordinal,
                    entry.record_type,
                    entry.title,
                    entry.organization,
                    entry.role,
                    entry.location,
                    entry.period,
                    entry.details,
                ),
            )
        for entry in profile.skills:
            connection.execute(
                """
                INSERT INTO profile_skills (
                    profile_id, import_id, category, name, proficiency,
                    years_experience, ordinal
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    import_id,
                    entry.category,
                    entry.name,
                    None,
                    None,
                    entry.ordinal,
                ),
            )
        for entry in profile.languages:
            connection.execute(
                """
                INSERT INTO profile_languages (
                    import_id, ordinal, name, proficiency, notes
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    import_id,
                    entry.ordinal,
                    entry.name,
                    entry.proficiency,
                    entry.notes,
                ),
            )
        for entry in profile.roles:
            connection.execute(
                """
                INSERT INTO profile_roles (
                    import_id, ordinal, title, preference
                ) VALUES (?, ?, ?, ?)
                """,
                (import_id, entry.ordinal, entry.title, entry.preference),
            )
        for entry in profile.locations:
            connection.execute(
                """
                INSERT INTO profile_locations (
                    import_id, ordinal, preference_type, detail
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    import_id,
                    entry.ordinal,
                    entry.preference_type,
                    entry.detail,
                ),
            )
        for entry in profile.authorization:
            connection.execute(
                """
                INSERT INTO profile_work_authorization (
                    import_id, ordinal, topic, statement
                ) VALUES (?, ?, ?, ?)
                """,
                (import_id, entry.ordinal, entry.topic, entry.statement),
            )
        for entry in profile.preferences:
            connection.execute(
                """
                INSERT INTO profile_preferences (
                    import_id, ordinal, category, detail
                ) VALUES (?, ?, ?, ?)
                """,
                (import_id, entry.ordinal, entry.category, entry.detail),
            )

    def _read_profile_bytes(self) -> bytes:
        try:
            self._reject_link(self._profile_path, "Candidate profile path")
        except OSError as error:
            raise ProfileFileError(str(error)) from error
        if not self._profile_path.is_file():
            raise ProfileFileError(
                "The predefined candidate profile is missing or is not a regular file."
            )
        try:
            if self._profile_path.stat().st_size > MAX_PROFILE_BYTES:
                raise ProfileFileError(
                    f"Candidate profile exceeds the {MAX_PROFILE_BYTES}-byte limit."
                )
            source_bytes = self._profile_path.read_bytes()
        except OSError as error:
            raise ProfileFileError(
                "The predefined candidate profile could not be read."
            ) from error
        try:
            self._reject_link(self._profile_path, "Candidate profile path")
        except OSError as error:
            raise ProfileFileError(str(error)) from error
        if len(source_bytes) > MAX_PROFILE_BYTES:
            raise ProfileFileError(
                f"Candidate profile exceeds the {MAX_PROFILE_BYTES}-byte limit."
            )
        return source_bytes

    @staticmethod
    def _parse_source_bytes(
        source_bytes: bytes,
    ) -> tuple[str, ParsedCandidateProfile]:
        try:
            source_text = source_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ProfileParseError(
                "Candidate profile must be valid UTF-8 Markdown."
            ) from error
        return source_text, parse_candidate_profile(source_text)

    def _require_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise ProfileImportError("JobHunter is not initialized.")
        return self._connection

    def _ensure_storage_directory(self) -> None:
        self._reject_link(self._storage_dir, "JobHunter data directory")
        self._storage_dir.mkdir(parents=True, exist_ok=True)
        if not self._storage_dir.is_dir():
            raise OSError(
                f"JobHunter data path is not a directory: {self._storage_dir}"
            )
        self._reject_link(self._storage_dir, "JobHunter data directory")

    def _initialize_database(self, connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("Could not enable SQLite foreign key enforcement.")

        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version > _SCHEMA_VERSION:
            raise RuntimeError(
                f"JobHunter database schema version {version} is newer than "
                f"the supported version {_SCHEMA_VERSION}."
            )
        if version < _SCHEMA_VERSION:
            connection.execute("BEGIN")
            try:
                if version == 0:
                    for statement in _SCHEMA_STATEMENTS:
                        connection.execute(statement)
                    connection.execute(
                        "INSERT OR IGNORE INTO candidate_profile (profile_id) "
                        "VALUES (?)",
                        (1,),
                    )
                elif version == 1:
                    self._migrate_v1_to_v2(connection)
                    self._migrate_v2_to_v3(connection)
                elif version == 2:
                    self._migrate_v2_to_v3(connection)
                else:
                    raise RuntimeError(
                        f"Unsupported JobHunter schema version {version}."
                    )
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = ?",
                ("table",),
            )
        }
        expected_tables = {
            "profile_imports",
            "candidate_profile",
            "profile_personal_details",
            "profile_education",
            "profile_experience",
            "profile_skills",
            "profile_languages",
            "profile_roles",
            "profile_locations",
            "profile_work_authorization",
            "profile_preferences",
            "jobs",
            "applications",
            "application_events",
            "job_assessments",
        }
        if not expected_tables.issubset(tables):
            raise RuntimeError("JobHunter database is missing required tables.")
        profile = connection.execute(
            "SELECT profile_id FROM candidate_profile WHERE profile_id = ?",
            (1,),
        ).fetchone()
        if profile is None:
            raise RuntimeError("JobHunter database has no candidate profile record.")
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) != _SCHEMA_VERSION:
            raise RuntimeError("JobHunter database schema version was not updated.")

    @staticmethod
    def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
        connection.execute(_PROFILE_IMPORTS_TABLE)
        connection.execute(
            "ALTER TABLE candidate_profile ADD COLUMN current_import_id "
            "INTEGER REFERENCES profile_imports(import_id) ON DELETE RESTRICT"
        )
        connection.execute(
            "ALTER TABLE profile_skills RENAME TO profile_skills_v1"
        )
        connection.execute(_PROFILE_SKILLS_TABLE)
        connection.execute(
            """
            INSERT INTO profile_skills (
                skill_id, profile_id, import_id, category, name,
                proficiency, years_experience, ordinal
            )
            SELECT skill_id, profile_id, NULL, NULL, name,
                   proficiency, years_experience, NULL
            FROM profile_skills_v1
            """
        )
        connection.execute("DROP TABLE profile_skills_v1")
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)

    @staticmethod
    def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(profile_education)"
            )
        }
        if "qualification" not in columns:
            connection.execute(
                "ALTER TABLE profile_education ADD COLUMN qualification TEXT"
            )
        if "field_of_study" not in columns:
            connection.execute(
                "ALTER TABLE profile_education ADD COLUMN field_of_study TEXT"
            )

    def _ensure_profile_template(self) -> None:
        self._reject_link(self._profile_path, "Candidate profile path")
        if self._profile_path.exists():
            if not self._profile_path.is_file():
                raise OSError(
                    "Candidate profile path is not a regular file: "
                    f"{self._profile_path}"
                )
            return
        try:
            with self._profile_path.open("x", encoding="utf-8", newline="\n") as file:
                file.write(_PROFILE_TEMPLATE)
        except FileExistsError:
            self._reject_link(self._profile_path, "Candidate profile path")
            if not self._profile_path.is_file():
                raise OSError(
                    "Candidate profile path is not a regular file: "
                    f"{self._profile_path}"
                )

    @staticmethod
    def _reject_link(path: Path, label: str) -> None:
        is_junction = getattr(path, "is_junction", None)
        if path.is_symlink() or (is_junction is not None and is_junction()):
            raise OSError(f"{label} must not be a symlink or junction: {path}")


def _profile_changes(
    previous: ParsedCandidateProfile | None,
    current: ParsedCandidateProfile,
) -> tuple[ProfileImportChange, ...]:
    old_facts = previous.facts() if previous is not None else {}
    new_facts = current.facts()
    changes = [
        ProfileImportChange(
            key=key,
            previous=old_facts.get(key),
            current=new_facts.get(key),
        )
        for key in sorted(old_facts.keys() | new_facts.keys())
        if old_facts.get(key) != new_facts.get(key)
    ]
    return tuple(changes)


def _section_changes(
    previous: ParsedCandidateProfile | None,
    current: ParsedCandidateProfile,
) -> tuple[ProfileImportChange, ...]:
    def indexed_sections(
        profile: ParsedCandidateProfile | None,
    ) -> dict[str, str]:
        if profile is None:
            return {}
        counts: dict[str, int] = {}
        result: dict[str, str] = {}
        for section in profile.sections:
            heading = re.sub(
                r"\s+",
                " ",
                re.sub(r"[^a-zA-Z0-9 ]", " ", section.title),
            ).strip().casefold()
            counts[heading] = counts.get(heading, 0) + 1
            result[f"{heading}[{counts[heading]}]"] = section.raw_markdown
        return result

    old_sections = indexed_sections(previous)
    new_sections = indexed_sections(current)
    return tuple(
        ProfileImportChange(
            key=key,
            previous=old_sections.get(key),
            current=new_sections.get(key),
        )
        for key in sorted(old_sections.keys() | new_sections.keys())
        if old_sections.get(key) != new_sections.get(key)
    )
