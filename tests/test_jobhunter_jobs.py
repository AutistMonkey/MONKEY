import sqlite3
from pathlib import Path

import pytest

from monkey.modules import JobHunter
from monkey.modules.jobhunter_jobs import (
    JobIdentityConflictError,
    JobRecord,
)


@pytest.fixture
def jobhunter(tmp_path: Path):
    module = JobHunter(tmp_path / "data")
    module.initialize()
    yield module
    module.shutdown()


def test_job_repository_requires_initialized_module(tmp_path: Path) -> None:
    module = JobHunter(tmp_path / "data")

    with pytest.raises(RuntimeError, match="not initialized"):
        _ = module.job_repository


def test_add_get_list_search_and_update_preserve_description_and_url(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    description = (
        "  Responsibilities:\r\n"
        "- Build data pipelines.\r\n"
        "Literal SQL-looking text: '); DROP TABLE jobs; --\n"
    )
    original_url = "HTTPS://Jobs.Example:443/posting/42?ref=A#details"

    added = repository.add_job(
        title="  Junior Data Engineer  ",
        employer="Example Company",
        source="Manual",
        location="Paris",
        country="France",
        url=original_url,
        description=description,
        posted_at="2026-12-01",
        deadline="2026-12-31T23:59:00Z",
    )

    assert added.created
    assert added.duplicate_by == ()
    assert added.job.title == "Junior Data Engineer"
    assert added.job.source == "manual"
    assert added.job.url == original_url
    assert added.job.description == description
    assert added.job.posted_at == "2026-12-01"
    assert added.job.deadline == "2026-12-31T23:59:00Z"
    assert added.job.created_at == added.job.updated_at
    assert repository.get_job(added.job.job_id) == added.job
    assert repository.get_job(9999) is None

    other = repository.add_job(
        title="Data Analyst",
        employer="Other Company",
        description="Python reporting",
        country="france",
    ).job
    assert [
        job.job_id
        for job in repository.list_jobs(country="FRANCE", limit=1)
    ] == [other.job_id]
    assert [
        job.job_id
        for job in repository.search_jobs("pipelines", country="France")
    ] == [added.job.job_id]
    assert [
        job.job_id for job in repository.search_jobs("DROP TABLE jobs")
    ] == [added.job.job_id]

    connection = jobhunter._connection
    assert connection is not None
    connection.execute(
        "UPDATE jobs SET created_at = ?, updated_at = ? WHERE job_id = ?",
        ("2000-01-01 00:00:00", "2000-01-01 00:00:00", added.job.job_id),
    )
    connection.commit()
    updated = repository.update_job(
        added.job.job_id,
        title="Senior Data Engineer",
        description=description,
    )

    assert updated is not None
    assert updated.title == "Senior Data Engineer"
    assert updated.description == description
    assert updated.url == original_url
    assert updated.created_at == "2000-01-01 00:00:00"
    assert updated.updated_at > updated.created_at
    assert repository.update_job(9999, title="Unused") is None

    assessments = connection.execute(
        "SELECT COUNT(*) FROM job_assessments"
    ).fetchone()[0]
    assert assessments == 0


def test_source_id_duplicate_returns_existing_record_without_overwrite(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    original = repository.add_job(
        source="career_board",
        source_job_id="posting-123",
        title="Original title",
        employer="Original employer",
        description="Original description",
    )

    duplicate = repository.add_job(
        source="CAREER_BOARD",
        source_job_id="posting-123",
        title="Changed title",
        employer="Changed employer",
        description="Changed description",
    )

    assert duplicate.job.job_id == original.job.job_id
    assert not duplicate.created
    assert duplicate.duplicate_by == ("source_job_id",)
    assert repository.get_job(original.job.job_id) == original.job


def test_conservative_url_normalization_deduplicates_but_preserves_url(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    original_url = "HTTPS://Jobs.Example:443/posting/42?ref=A#details"
    original = repository.add_job(
        title="Original title",
        employer="Example Company",
        url=original_url,
        description="Original description",
    )

    duplicate = repository.add_job(
        source="archive",
        title="Different title",
        employer="Different company",
        url="https://jobs.example/posting/42?ref=A#details",
        description="Different description",
    )

    assert not duplicate.created
    assert duplicate.job.job_id == original.job.job_id
    assert duplicate.duplicate_by == ("url",)
    assert duplicate.job.url == original_url
    assert duplicate.job.description == "Original description"

    distinct_query = repository.add_job(
        title="Distinct query",
        employer="Example Company",
        url="https://jobs.example/posting/42?ref=B#details",
    )
    assert distinct_query.created


def test_url_deduplication_ignores_trailing_slashes_and_known_tracking(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    original_url = (
        "https://jobs.example/posting/42/?ref=board&utm_source=newsletter"
        "&gclid=tracking#description"
    )
    original = repository.add_job(
        title="Original",
        employer="Example Company",
        url=original_url,
    )

    duplicate = repository.add_job(
        title="Duplicate",
        employer="Other Company",
        url="https://jobs.example/posting/42?ref=board#description",
    )
    distinct_reference = repository.add_job(
        title="Distinct reference",
        employer="Example Company",
        url="https://jobs.example/posting/42?ref=another#description",
    )
    distinct_fragment = repository.add_job(
        title="Distinct fragment",
        employer="Example Company",
        url="https://jobs.example/posting/42?ref=board#requirements",
    )

    assert not duplicate.created
    assert duplicate.job.job_id == original.job.job_id
    assert duplicate.job.url == original_url
    assert distinct_reference.created
    assert distinct_fragment.created


def test_non_text_legacy_url_is_ignored_safely(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    connection = jobhunter._connection
    assert connection is not None
    cursor = connection.execute(
        """
        INSERT INTO jobs (title, employer, url)
        VALUES (?, ?, ?)
        """,
        ("Legacy record", "Example Company", sqlite3.Binary(b"not-a-url")),
    )
    connection.commit()

    legacy = repository.get_job(cursor.lastrowid)
    assert legacy is not None
    assert legacy.url is None
    assert repository.list_jobs()[0].url is None

    added = repository.add_job(
        title="New record",
        employer="Example Company",
        url="https://jobs.example/new",
    )
    assert added.created


def test_rapid_successive_updates_have_distinct_utc_timestamps(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    added = repository.add_job(title="Engineer", employer="Company").job

    first = repository.update_job(added.job_id, title="Senior Engineer")
    assert first is not None
    second = repository.update_job(added.job_id, title="Lead Engineer")

    assert second is not None
    assert second.updated_at > first.updated_at
    assert second.updated_at.endswith("Z")
    assert "." in second.updated_at


def test_none_clears_optional_fields_and_empty_values_are_not_clear_requests(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    added = repository.add_job(
        title="Engineer",
        employer="Company",
        location="Paris",
        country="France",
        url="https://jobs.example/engineer",
        description="Original description",
        posted_at="2026-12-01",
        deadline="2026-12-31",
    ).job

    cleared = repository.update_job(
        added.job_id,
        location=None,
        country=None,
        url=None,
        description=None,
        posted_at=None,
        deadline=None,
    )
    assert cleared is not None
    assert (
        cleared.location,
        cleared.country,
        cleared.url,
        cleared.description,
        cleared.posted_at,
        cleared.deadline,
    ) == (None, None, None, None, None, None)

    for field in ("location", "country", "url", "posted_at", "deadline"):
        with pytest.raises(ValueError, match="must be None to clear"):
            repository.update_job(added.job_id, **{field: ""})

    empty_description = repository.update_job(
        added.job_id,
        description="",
    )
    assert empty_description is not None
    assert empty_description.description == ""
    cleared_description = repository.update_job(
        added.job_id,
        description=None,
    )
    assert cleared_description is not None
    assert cleared_description.description is None


def test_conflicting_identifiers_are_reported_without_changes(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    first = repository.add_job(
        source="board",
        source_job_id="one",
        title="First",
        employer="First employer",
        url="https://jobs.example/one",
    ).job
    second = repository.add_job(
        source="board",
        source_job_id="two",
        title="Second",
        employer="Second employer",
        url="https://jobs.example/two",
    ).job

    with pytest.raises(JobIdentityConflictError) as error:
        repository.add_job(
            source="board",
            source_job_id="one",
            title="Conflicting",
            employer="Conflicting employer",
            url="https://jobs.example/two",
        )

    assert error.value.job_ids == tuple(sorted((first.job_id, second.job_id)))
    assert set(error.value.identifiers) == {"source_job_id", "url"}
    assert {
        job.job_id for job in repository.list_jobs()
    } == {first.job_id, second.job_id}


def test_update_rejects_url_collision_and_immutable_identifier_fields(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    first = repository.add_job(
        title="First",
        employer="Employer",
        url="https://jobs.example/first",
    ).job
    second = repository.add_job(
        title="Second",
        employer="Employer",
        url="https://jobs.example/second",
    ).job

    with pytest.raises(JobIdentityConflictError):
        repository.update_job(second.job_id, url="https://JOBS.example:443/first")
    with pytest.raises(ValueError, match="Unsupported job fields"):
        repository.update_job(second.job_id, source_job_id="external-2")

    assert repository.get_job(first.job_id) == first
    assert repository.get_job(second.job_id) == second


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("title", "   ", "title is required"),
        ("title", "x" * 301, "title exceeds"),
        ("employer", "x" * 301, "employer exceeds"),
        ("source", "not a source!", "source must be"),
        ("source_job_id", "x" * 501, "source_job_id is invalid"),
        ("location", "x" * 301, "location exceeds"),
        ("country", "x" * 101, "country exceeds"),
        ("url", "javascript:alert(1)", "absolute HTTP"),
        ("url", "https://user:secret@jobs.example/x", "without credentials"),
        ("url", "https://jobs.example:99999/x", "absolute HTTP"),
        ("url", "https://jobs.example:/x", "absolute HTTP"),
        ("url", "https://jobs.example/a b", "whitespace"),
        ("description", "x" * 200_001, "description exceeds"),
        ("posted_at", "2026-02-30", "ISO 8601"),
        ("deadline", "next Friday", "ISO 8601"),
    ],
)
def test_add_validates_fields(
    jobhunter: JobHunter,
    field: str,
    value: object,
    message: str,
) -> None:
    values: dict[str, object] = {
        "title": "Engineer",
        "employer": "Company",
    }
    values[field] = value

    with pytest.raises((TypeError, ValueError), match=message):
        jobhunter.job_repository.add_job(**values)

    assert jobhunter.job_repository.list_jobs() == ()


def test_list_validation_and_parameterized_search(jobhunter: JobHunter) -> None:
    repository = jobhunter.job_repository
    repository.add_job(
        title="Data Engineer",
        employer="A",
        description="Looking for 100% Python",
    )
    repository.add_job(
        title="Data Analyst",
        employer="B",
        description="SQL reporting",
    )

    assert [job.title for job in repository.search_jobs("100%")] == [
        "Data Engineer"
    ]
    assert repository.search_jobs("' OR 1=1 --") == ()
    with pytest.raises(ValueError, match="limit must be between"):
        repository.list_jobs(limit=101)
    with pytest.raises(ValueError, match="offset"):
        repository.list_jobs(offset=-1)
    with pytest.raises(ValueError, match="must not be empty"):
        repository.search_jobs("  ")


def test_write_failures_roll_back_insert_and_update(
    jobhunter: JobHunter,
) -> None:
    repository = jobhunter.job_repository
    connection = jobhunter._connection
    assert connection is not None
    connection.execute(
        """
        CREATE TRIGGER reject_job_insert
        BEFORE INSERT ON jobs
        BEGIN
            SELECT RAISE(ABORT, 'insert rejected');
        END
        """
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match="insert rejected"):
        repository.add_job(title="Blocked", employer="Company")
    assert not connection.in_transaction
    assert repository.list_jobs() == ()

    connection.execute("DROP TRIGGER reject_job_insert")
    connection.commit()
    existing = repository.add_job(
        title="Original",
        employer="Company",
        description="Original description",
    ).job
    connection.execute(
        """
        CREATE TRIGGER reject_job_update
        BEFORE UPDATE ON jobs
        BEGIN
            SELECT RAISE(ABORT, 'update rejected');
        END
        """
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match="update rejected"):
        repository.update_job(existing.job_id, title="Changed")

    assert not connection.in_transaction
    assert repository.get_job(existing.job_id) == existing


def test_job_record_is_a_typed_immutable_record(jobhunter: JobHunter) -> None:
    added = jobhunter.job_repository.add_job(
        title="Engineer",
        employer="Company",
    )

    assert isinstance(added.job, JobRecord)
    with pytest.raises(AttributeError):
        added.job.title = "Changed"  # type: ignore[misc]
