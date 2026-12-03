import hashlib
import sqlite3
from pathlib import Path

import pytest

from monkey.modules import JobHunter
from monkey.modules.jobhunter import (
    ProfileChangedSincePreviewError,
    ProfileFileError,
    ProfileImportConfirmationRequired,
)
from monkey.modules.jobhunter_profile import (
    MAX_PROFILE_BYTES,
    ProfileParseError,
    parse_candidate_profile,
)

CURRENT_PROFILE = """# Candidate Profile

> Profile version: 1.1
> Last updated: 2026-01-02

## 1. Personal Information
- **Full name:** Example Candidate
- **Location:** Example City
- **Phone:** 000-0000
- **Email:** candidate@example.invalid
- **Professional status:** Computer Science graduate
- **Graduation:** June 2025

## 2. Education

### Computer Science Degree
- **Qualification:** Bachelor's degree
- **Field of study:** Computer Science
- **Institution:** Example University
- **Location:** Example City
- **Period:** 2021–2025

## 3. Professional Experience

### Example Systems — Software Development Internship
- **Location:** Example City
- **Period:** June 2024 – August 2024

Contributions:
- Built a local reporting feature.

## 4. Projects

### Example Data Project
- **Period:** 2024
- Created a local analysis pipeline.

## 5. Technical Skills

Skills are listed without assumed proficiency.

### Programming Languages
- Python
- SQL

### Data Tools
- ExampleDB

## 6. Languages

- Arabic
- English
Proficiency levels: To be confirmed.

## 7. Target Positions

Primary targets:
- Junior Data Engineer

### Less Preferred Positions
- Manual testing roles.

## 8. Geographic Preferences

- **Current country:** Exampleland.
- **International opportunities:** Open to opportunities worldwide.
- **Remote opportunities:** Welcome.
- **Relocation:** After an offer and required visa.

## 9. Work Authorization & Sponsorship

- **Current work authorization:** Exampleland.
- **International work authorization:** Not established.
- **Sponsorship:** May be necessary for international relocation.

## 10. Availability

- **Start date:** To be confirmed.

## 11. Application Preferences

- Require approval before sending applications.

## 12. Information Requiring Confirmation

- Exact start date.
- Language proficiency.

## 13. Research Notes

This section is not currently mapped to structured profile fields.
Keep this text in the original import snapshot.
"""


def active_module(tmp_path: Path, markdown: str = CURRENT_PROFILE) -> JobHunter:
    module = JobHunter(tmp_path / "data")
    module.initialize()
    module.profile_path.write_text(markdown, encoding="utf-8")
    return module


def test_parser_supports_installed_profile_structure_without_inference() -> None:
    profile = parse_candidate_profile(CURRENT_PROFILE)

    assert profile.source_profile_version == "1.1"
    assert profile.personal.full_name == "Example Candidate"
    assert len(profile.education) == 1
    assert profile.education[0].period == "2021–2025"
    assert profile.education[0].qualification == "Bachelor's degree"
    assert profile.education[0].field_of_study == "Computer Science"
    assert len(profile.experience) == 2
    assert profile.experience[0].record_type == "professional_experience"
    assert profile.experience[1].record_type == "project"
    assert [skill.category for skill in profile.skills] == [
        "Programming Languages",
        "Programming Languages",
        "Data Tools",
    ]
    assert all(skill.name for skill in profile.skills)
    assert profile.languages[0].proficiency is None
    assert {role.preference for role in profile.roles} == {
        "preferred",
        "less_preferred",
    }
    assert any(
        entry.topic == "International work authorization"
        and entry.statement == "Not established."
        for entry in profile.authorization
    )
    assert any(
        entry.category == "pending_confirmation"
        for entry in profile.preferences
    )
    assert "Contributions:" in profile.experience[0].details
    assert profile.unsupported_sections == ("13. Research Notes",)


def test_remote_location_uses_explicit_remote_employment_detail() -> None:
    content = """# Candidate Profile

## 8. Geographic Preferences
- **Current country:** Exampleland
- **Domestic opportunities:** Open to employment in Exampleland.
- **International opportunities:** Open to opportunities worldwide.
- **Remote opportunities:** Welcome.
- **Relocation:** After an offer and required visa.

## 9. Work Authorization & Sponsorship
- **Current work authorization:** Exampleland citizen — authorized to work in Exampleland.
- **International work authorization:** Not established.
- **Remote employment:** Open to remote opportunities, subject to employer and country-specific employment requirements.

## 10. Availability
- Exact start date: To be confirmed.

## 11. Application Preferences
- Require approval before submitting applications.
"""

    profile = parse_candidate_profile(content)

    assert [
        (entry.preference_type, entry.detail)
        for entry in profile.locations
    ] == [
        ("current country", "Exampleland"),
        ("domestic opportunities", "Open to employment in Exampleland."),
        ("international opportunities", "Open to opportunities worldwide."),
        (
            "remote opportunities",
            "Open to remote opportunities, subject to employer and "
            "country-specific employment requirements.",
        ),
        ("relocation", "After an offer and required visa."),
    ]
    assert [
        (entry.topic, entry.statement)
        for entry in profile.authorization
        if entry.topic in {"Citizenship", "Current work authorization"}
    ] == [
        ("Citizenship", "Exampleland citizen"),
        ("Current work authorization", "authorized to work in Exampleland."),
    ]
    assert any(
        entry.category == "pending_confirmation"
        and "Exact start date" in entry.detail
        for entry in profile.preferences
    )
    assert any(
        entry.category == "application"
        and entry.detail == "Require approval before submitting applications."
        for entry in profile.preferences
    )


def test_parser_supports_original_starter_template_without_inventing_facts(
    tmp_path: Path,
) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()

    profile = parse_candidate_profile(module.profile_path.read_text(encoding="utf-8"))

    assert profile.personal.full_name is None
    assert profile.education == ()
    assert profile.skills == ()
    assert profile.unsupported_sections == ()
    assert any(
        entry.category == "pending_confirmation"
        for entry in profile.preferences
    )
    module.shutdown()


@pytest.mark.parametrize(
    "content",
    [
        "",
        "Some text without a profile heading.",
        "# Candidate Profile\nThis profile has no sections.\n",
    ],
)
def test_parser_rejects_malformed_profile_structure(content: str) -> None:
    with pytest.raises(ProfileParseError):
        parse_candidate_profile(content)


def test_parser_rejects_duplicate_single_value_fields_and_skills() -> None:
    duplicate_personal = CURRENT_PROFILE.replace(
        "- **Email:** candidate@example.invalid\n",
        "- **Email:** candidate@example.invalid\n"
        "- **Email:** other@example.invalid\n",
    )
    with pytest.raises(ProfileParseError, match="Duplicate personal field"):
        parse_candidate_profile(duplicate_personal)

    duplicate_education = CURRENT_PROFILE.replace(
        "- **Institution:** Example University\n",
        "- **Institution:** Example University\n"
        "- **Institution:** Another University\n",
    )
    with pytest.raises(ProfileParseError, match="Duplicate education field"):
        parse_candidate_profile(duplicate_education)

    duplicate_skill = CURRENT_PROFILE.replace(
        "- SQL\n",
        "- SQL\n- SQL\n",
    )
    with pytest.raises(ProfileParseError, match="Duplicate skill"):
        parse_candidate_profile(duplicate_skill)


def test_headings_and_lists_inside_code_fences_are_preserved_as_data() -> None:
    content = CURRENT_PROFILE.replace(
        "### Data Tools\n- ExampleDB\n",
        "### Data Tools\n- ExampleDB\n\n```markdown\n"
        "## Not a real profile section\n"
        "- Not a real skill\n"
        "```\n\n",
    )

    profile = parse_candidate_profile(content)

    assert profile.unsupported_sections == ("13. Research Notes",)
    assert all(skill.name != "Not a real skill" for skill in profile.skills)
    assert "## Not a real profile section" in profile.sections[4].raw_markdown


def test_preview_is_read_only_and_preserves_unsupported_sections(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    connection = module._connection
    assert connection is not None
    before_changes = connection.total_changes

    preview = module.preview_profile_import()

    assert preview.content_hash == hashlib.sha256(
        module.profile_path.read_bytes()
    ).hexdigest()
    assert preview.changes
    assert preview.unsupported_sections == ("13. Research Notes",)
    assert connection.total_changes == before_changes
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 0
    module.shutdown()


def test_confirmed_import_stores_structured_facts_and_full_source_snapshot(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    source_bytes_before = module.profile_path.read_bytes()
    source_before = source_bytes_before.decode("utf-8-sig")
    preview = module.preview_profile_import()
    result = module.commit_profile_import(preview, confirmed=True)
    assert result is not None

    connection = module._connection
    assert connection is not None
    import_row = connection.execute(
        "SELECT content_hash, parser_version, source_profile_version, "
        "source_markdown FROM profile_imports WHERE import_id = ?",
        (result.import_id,),
    ).fetchone()
    assert import_row == (
        preview.content_hash,
        "1",
        "1.1",
        source_before,
    )
    assert "## 13. Research Notes" in import_row[3]
    assert connection.execute(
        "SELECT current_import_id FROM candidate_profile WHERE profile_id = ?",
        (1,),
    ).fetchone() == (result.import_id,)
    assert connection.execute(
        "SELECT full_name, email, graduation FROM profile_personal_details "
        "WHERE import_id = ?",
        (result.import_id,),
    ).fetchone() == (
        "Example Candidate",
        "candidate@example.invalid",
        "June 2025",
    )
    assert connection.execute(
        "SELECT qualification, field_of_study FROM profile_education "
        "WHERE import_id = ?",
        (result.import_id,),
    ).fetchone() == ("Bachelor's degree", "Computer Science")
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_experience WHERE import_id = ?",
        (result.import_id,),
    ).fetchone()[0] == 2
    assert connection.execute(
        "SELECT name, proficiency, years_experience FROM profile_skills "
        "WHERE import_id = ? ORDER BY ordinal",
        (result.import_id,),
    ).fetchall() == [
        ("Python", None, None),
        ("SQL", None, None),
        ("ExampleDB", None, None),
    ]
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_work_authorization WHERE import_id = ?",
        (result.import_id,),
    ).fetchone()[0] == 3
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_preferences WHERE import_id = ? "
        "AND category = ?",
        (result.import_id, "pending_confirmation"),
    ).fetchone()[0] >= 2
    assert connection.execute(
        "SELECT COUNT(*) FROM job_assessments"
    ).fetchone()[0] == 0
    assert module.profile_path.read_bytes() == source_bytes_before
    module.shutdown()


def test_confirmation_rejection_does_not_change_database(tmp_path: Path) -> None:
    module = active_module(tmp_path)
    preview = module.preview_profile_import()
    connection = module._connection
    assert connection is not None
    before_changes = connection.total_changes

    with pytest.raises(ProfileImportConfirmationRequired):
        module.commit_profile_import(preview, confirmed=False)

    assert connection.total_changes == before_changes
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 0
    module.shutdown()


def test_unchanged_import_is_idempotent_without_database_changes(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    first_preview = module.preview_profile_import()
    first_result = module.commit_profile_import(
        first_preview,
        confirmed=True,
    )
    assert first_result is not None
    connection = module._connection
    assert connection is not None
    before_changes = connection.total_changes
    count_before = connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0]

    second_preview = module.preview_profile_import()
    result = module.commit_profile_import(second_preview, confirmed=True)

    assert second_preview.unchanged
    assert second_preview.changes == ()
    assert result is None
    assert connection.total_changes == before_changes
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == count_before
    module.shutdown()


def test_changed_import_reports_additions_changes_removals_and_keeps_history(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    original_source = module.profile_path.read_bytes().decode("utf-8-sig")
    original_preview = module.preview_profile_import()
    original_result = module.commit_profile_import(
        original_preview,
        confirmed=True,
    )
    assert original_result is not None

    changed = CURRENT_PROFILE.replace("Example Candidate", "Updated Candidate")
    changed = changed.replace("- SQL\n", "- Rust\n")
    changed = changed.replace("- ExampleDB\n", "")
    module.profile_path.write_text(changed, encoding="utf-8")
    preview = module.preview_profile_import()

    changes_by_key = {change.key: change for change in preview.changes}
    assert any(
        change.kind == "changed" and "personal.full_name" == key
        for key, change in changes_by_key.items()
    )
    assert any(
        change.kind == "added" and "rust" in key
        for key, change in changes_by_key.items()
    )
    assert any(
        change.kind == "removed" and "exampledb" in key
        for key, change in changes_by_key.items()
    )
    assert preview.source_section_changes
    new_result = module.commit_profile_import(preview, confirmed=True)
    assert new_result is not None

    connection = module._connection
    assert connection is not None
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 2
    assert connection.execute(
        "SELECT source_markdown FROM profile_imports WHERE import_id = ?",
        (original_result.import_id,),
    ).fetchone()[0] == original_source
    assert connection.execute(
        "SELECT current_import_id FROM candidate_profile WHERE profile_id = ?",
        (1,),
    ).fetchone()[0] == new_result.import_id
    assert connection.execute(
        "SELECT name FROM profile_skills WHERE import_id = ? ORDER BY ordinal",
        (new_result.import_id,),
    ).fetchall() == [("Python",), ("Rust",)]
    module.shutdown()


def test_reactivating_previous_profile_hash_does_not_duplicate_snapshot(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    first = module.commit_profile_import(
        module.preview_profile_import(),
        confirmed=True,
    )
    assert first is not None
    module.profile_path.write_text(
        CURRENT_PROFILE.replace("Example Candidate", "Another Candidate"),
        encoding="utf-8",
    )
    second = module.commit_profile_import(
        module.preview_profile_import(),
        confirmed=True,
    )
    assert second is not None
    module.profile_path.write_text(CURRENT_PROFILE, encoding="utf-8")
    preview = module.preview_profile_import()

    restored = module.commit_profile_import(preview, confirmed=True)

    assert restored is not None
    assert restored.reactivated
    assert restored.import_id == first.import_id
    connection = module._connection
    assert connection is not None
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 2
    assert connection.execute(
        "SELECT current_import_id FROM candidate_profile WHERE profile_id = ?",
        (1,),
    ).fetchone()[0] == first.import_id
    module.shutdown()


def test_hash_mismatch_after_preview_fails_without_writes(tmp_path: Path) -> None:
    module = active_module(tmp_path)
    preview = module.preview_profile_import()
    module.profile_path.write_text(
        CURRENT_PROFILE.replace("Example Candidate", "Changed after preview"),
        encoding="utf-8",
    )
    connection = module._connection
    assert connection is not None
    before_changes = connection.total_changes

    with pytest.raises(ProfileChangedSincePreviewError):
        module.commit_profile_import(preview, confirmed=True)

    assert connection.total_changes == before_changes
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 0
    module.shutdown()


def test_hash_mismatch_during_commit_rolls_back_all_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = active_module(tmp_path)
    preview = module.preview_profile_import()
    connection = module._connection
    assert connection is not None
    insert_facts = module._insert_profile_facts

    def insert_facts_then_change_source(
        connection: sqlite3.Connection,
        import_id: int,
        profile: object,
    ) -> None:
        insert_facts(connection, import_id, profile)
        module.profile_path.write_text(
            CURRENT_PROFILE.replace("Example Candidate", "Changed mid-import"),
            encoding="utf-8",
        )

    monkeypatch.setattr(
        module,
        "_insert_profile_facts",
        insert_facts_then_change_source,
    )
    with pytest.raises(ProfileChangedSincePreviewError):
        module.commit_profile_import(preview, confirmed=True)

    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_education"
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT current_import_id FROM candidate_profile WHERE profile_id = ?",
        (1,),
    ).fetchone() == (None,)
    module.shutdown()


def test_transaction_rolls_back_snapshot_and_facts_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = active_module(tmp_path)
    preview = module.preview_profile_import()
    connection = module._connection
    assert connection is not None

    def fail_after_partial_insert(
        connection: sqlite3.Connection,
        import_id: int,
        _profile: object,
    ) -> None:
        connection.execute(
            "INSERT INTO profile_personal_details (import_id, full_name) "
            "VALUES (?, ?)",
            (import_id, "partial"),
        )
        raise RuntimeError("simulated insert failure")

    monkeypatch.setattr(module, "_insert_profile_facts", fail_after_partial_insert)
    with pytest.raises(RuntimeError, match="simulated insert failure"):
        module.commit_profile_import(preview, confirmed=True)

    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM profile_personal_details"
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT current_import_id FROM candidate_profile WHERE profile_id = ?",
        (1,),
    ).fetchone() == (None,)
    module.shutdown()


def test_profile_file_safety_rejects_non_regular_file(tmp_path: Path) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()
    module.profile_path.unlink()
    module.profile_path.mkdir()

    with pytest.raises(ProfileFileError, match="regular file"):
        module.preview_profile_import()

    module.shutdown()


def test_profile_file_safety_rejects_oversized_markdown(tmp_path: Path) -> None:
    module = active_module(tmp_path)
    module.profile_path.write_bytes(b"x" * (MAX_PROFILE_BYTES + 1))

    with pytest.raises(ProfileFileError, match="byte limit"):
        module.preview_profile_import()

    module.shutdown()


def test_profile_import_rejects_invalid_utf8(tmp_path: Path) -> None:
    module = active_module(tmp_path)
    module.profile_path.write_bytes(b"\xff")

    with pytest.raises(ProfileParseError, match="valid UTF-8"):
        module.preview_profile_import()

    module.shutdown()


def test_profile_file_safety_rejects_native_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()
    external = tmp_path / "external.md"
    external.write_text(CURRENT_PROFILE, encoding="utf-8")
    module.profile_path.unlink()

    try:
        module.profile_path.symlink_to(external)
    except (OSError, NotImplementedError):
        module.shutdown()
        pytest.skip("Native symlink creation is unavailable.")

    original_read_bytes = Path.read_bytes

    def reject_profile_read(path: Path) -> bytes:
        if path == module.profile_path:
            pytest.fail("The symlinked profile target was read.")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", reject_profile_read)

    with pytest.raises(ProfileFileError, match="symlink"):
        module.preview_profile_import()

    module.shutdown()


def test_profile_file_safety_rejects_simulated_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = JobHunter(tmp_path / "data")
    module.initialize()
    external = tmp_path / "external.md"
    external.write_text(CURRENT_PROFILE, encoding="utf-8")
    original_is_symlink = Path.is_symlink
    original_read_bytes = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == module.profile_path or original_is_symlink(path),
    )

    def reject_profile_read(path: Path) -> bytes:
        if path == module.profile_path:
            pytest.fail("The simulated symlink profile target was read.")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", reject_profile_read)

    with pytest.raises(ProfileFileError, match="symlink"):
        module.preview_profile_import()

    module.shutdown()


def test_profile_import_does_not_accept_an_arbitrary_path(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    alternate = tmp_path / "alternate.md"
    alternate.write_text(CURRENT_PROFILE, encoding="utf-8")

    with pytest.raises(TypeError):
        module.preview_profile_import(alternate)  # type: ignore[call-arg]

    module.shutdown()


def test_invalid_utf8_profile_is_rejected_without_database_changes(
    tmp_path: Path,
) -> None:
    module = active_module(tmp_path)
    module.profile_path.write_bytes(b"# Candidate Profile\n\xff")
    connection = module._connection
    assert connection is not None

    with pytest.raises(ProfileParseError, match="valid UTF-8"):
        module.preview_profile_import()

    assert connection.execute(
        "SELECT COUNT(*) FROM profile_imports"
    ).fetchone()[0] == 0
    module.shutdown()
