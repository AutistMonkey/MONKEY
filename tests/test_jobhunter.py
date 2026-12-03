import sqlite3
from pathlib import Path

import pytest

from monkey.module_registry import Module, ModuleHealth, ModuleLifecycleState, ModuleRegistry
from monkey.modules import JobHunter


def test_jobhunter_implements_module_protocol_and_lifecycle(
    tmp_path: Path,
) -> None:
    module = JobHunter(tmp_path / "data")

    assert isinstance(module, Module)
    assert module.health_check() == ModuleHealth(
        healthy=False,
        message="JobHunter is not initialized.",
        details={"database_initialized": False},
    )

    module.initialize()
    health = module.health_check()

    assert health.healthy
    assert health.details == {
        "database_initialized": True,
        "schema_version": 3,
        "foreign_keys_enabled": True,
    }

    module.shutdown()

    assert not module.health_check().healthy


def test_jobhunter_is_registered_but_not_activated_by_default(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    module = JobHunter(data_dir)
    registry = ModuleRegistry(data_dir)

    status = registry.register(module)

    assert status.state is ModuleLifecycleState.DISCOVERED
    assert not status.enabled
    assert module.health_check().healthy is False
    assert not (data_dir / "jobhunter").exists()
    assert registry.restore_enabled_modules() == []
    assert not (data_dir / "jobhunter").exists()


def test_database_initialization_creates_versioned_schema_and_foreign_keys(
    tmp_path: Path,
) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()

    connection = module._connection
    assert connection is not None
    table_names = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = ?",
            ("table",),
        )
    }
    assert {
        "candidate_profile",
        "profile_skills",
        "jobs",
        "applications",
        "application_events",
        "job_assessments",
    }.issubset(table_names)
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO profile_skills (profile_id, name) VALUES (?, ?)",
            (999, "Python"),
        )

    module.shutdown()


def test_health_check_detects_missing_candidate_profile_record(
    tmp_path: Path,
) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()
    connection = module._connection
    assert connection is not None
    connection.execute(
        "DELETE FROM candidate_profile WHERE profile_id = ?",
        (1,),
    )

    assert not module.health_check().healthy

    module.shutdown()


def test_profile_template_has_requested_sections_and_is_preserved(
    tmp_path: Path,
) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()

    template = module.profile_path.read_text(encoding="utf-8")
    for heading in (
        "Personal and contact information",
        "Education",
        "Work experience and internships",
        "Technical skills",
        "Languages",
        "Preferred roles",
        "Preferred countries and locations",
        "Work authorization and sponsorship requirements",
        "Relocation constraints",
        "Additional notes",
    ):
        assert f"## {heading}" in template

    module.shutdown()
    custom_profile = "# My existing profile\nMy own content.\n"
    module.profile_path.write_text(custom_profile, encoding="utf-8")
    module.initialize()

    assert module.profile_path.read_text(encoding="utf-8") == custom_profile
    module.shutdown()


def test_database_data_persists_across_module_lifecycle(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    first = JobHunter(data_dir)
    first.initialize()
    connection = first._connection
    assert connection is not None
    connection.execute(
        "INSERT INTO jobs (title, employer) VALUES (?, ?)",
        ("Python Developer", "Example Co."),
    )
    connection.commit()
    first.shutdown()

    restarted = JobHunter(data_dir)
    restarted.initialize()
    connection = restarted._connection
    assert connection is not None
    assert connection.execute(
        "SELECT title, employer FROM jobs WHERE job_id = ?",
        (1,),
    ).fetchone() == ("Python Developer", "Example Co.")
    restarted.shutdown()


def test_initialization_rejects_non_directory_storage_path(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    data_dir.write_text("not a directory", encoding="utf-8")
    module = JobHunter(data_dir)

    with pytest.raises(OSError):
        module.initialize()

    assert module._connection is None
    assert not module.health_check().healthy


def test_initialization_rejects_database_path_that_is_a_directory(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    storage_dir = data_dir / "jobhunter"
    storage_dir.mkdir(parents=True)
    (storage_dir / "jobhunter.sqlite3").mkdir()
    module = JobHunter(data_dir)

    with pytest.raises(OSError):
        module.initialize()

    assert module._connection is None


def test_initialization_failure_closes_database_connection_and_can_retry(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    storage_dir = data_dir / "jobhunter"
    storage_dir.mkdir(parents=True)
    (storage_dir / "candidate_profile.md").mkdir()
    module = JobHunter(data_dir)

    with pytest.raises(OSError, match="Candidate profile path"):
        module.initialize()

    assert module._connection is None
    (storage_dir / "candidate_profile.md").rmdir()
    module.initialize()
    assert module.health_check().healthy
    module.shutdown()


def test_initialization_rejects_newer_database_schema(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    storage_dir = data_dir / "jobhunter"
    storage_dir.mkdir(parents=True)
    database_path = storage_dir / "jobhunter.sqlite3"
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA user_version = 99")
    connection.close()
    module = JobHunter(data_dir)

    with pytest.raises(RuntimeError, match="newer than the supported version"):
        module.initialize()

    assert module._connection is None


def test_schema_v1_migration_preserves_existing_profile_skills(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    storage_dir = data_dir / "jobhunter"
    storage_dir.mkdir(parents=True)
    database_path = storage_dir / "jobhunter.sqlite3"
    connection = sqlite3.connect(database_path)
    connection.execute(
        "CREATE TABLE candidate_profile ("
        "profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1), "
        "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    connection.execute(
        "INSERT INTO candidate_profile (profile_id) VALUES (?)",
        (1,),
    )
    connection.execute(
        "CREATE TABLE profile_skills ("
        "skill_id INTEGER PRIMARY KEY, "
        "profile_id INTEGER NOT NULL REFERENCES candidate_profile(profile_id) "
        "ON DELETE CASCADE, name TEXT NOT NULL, proficiency TEXT, "
        "years_experience REAL, UNIQUE (profile_id, name))"
    )
    connection.execute(
        "INSERT INTO profile_skills "
        "(profile_id, name, proficiency, years_experience) VALUES (?, ?, ?, ?)",
        (1, "Python", None, None),
    )
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()

    module = JobHunter(data_dir)
    module.initialize()
    migrated = module._connection
    assert migrated is not None

    assert migrated.execute("PRAGMA user_version").fetchone()[0] == 3
    assert migrated.execute(
        "SELECT profile_id, import_id, category, name, proficiency, "
        "years_experience FROM profile_skills"
    ).fetchone() == (1, None, None, "Python", None, None)
    assert migrated.execute(
        "SELECT current_import_id FROM candidate_profile WHERE profile_id = ?",
        (1,),
    ).fetchone() == (None,)
    module.shutdown()


def test_schema_v2_migration_adds_education_fields_without_data_loss(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    module = JobHunter(data_dir)
    module.initialize()
    connection = module._connection
    assert connection is not None
    connection.execute(
        "INSERT INTO profile_imports "
        "(content_hash, parser_version, source_markdown) VALUES (?, ?, ?)",
        ("a" * 64, "1", "legacy source"),
    )
    connection.execute(
        "INSERT INTO profile_education "
        "(import_id, ordinal, title, institution) VALUES (?, ?, ?, ?)",
        (1, 1, "Existing degree", "Existing institution"),
    )
    connection.commit()
    connection.execute("ALTER TABLE profile_education DROP COLUMN qualification")
    connection.execute("ALTER TABLE profile_education DROP COLUMN field_of_study")
    connection.execute("PRAGMA user_version = 2")
    connection.commit()
    module.shutdown()

    restarted = JobHunter(data_dir)
    restarted.initialize()
    migrated = restarted._connection
    assert migrated is not None

    assert migrated.execute("PRAGMA user_version").fetchone()[0] == 3
    assert migrated.execute(
        "SELECT title, qualification, field_of_study, institution "
        "FROM profile_education WHERE import_id = ?",
        (1,),
    ).fetchone() == (
        "Existing degree",
        None,
        None,
        "Existing institution",
    )
    restarted.shutdown()
