"""Validated local persistence for JobHunter job postings."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterator
from urllib.parse import unquote_plus, urlsplit, urlunsplit

_MAX_TITLE_CHARS = 300
_MAX_EMPLOYER_CHARS = 300
_MAX_SOURCE_CHARS = 64
_MAX_SOURCE_JOB_ID_CHARS = 500
_MAX_LOCATION_CHARS = 300
_MAX_COUNTRY_CHARS = 100
_MAX_URL_CHARS = 2_048
_MAX_DESCRIPTION_CHARS = 200_000
_MAX_QUERY_CHARS = 300
_MAX_LIST_LIMIT = 100
_SOURCE_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
_ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}"
    r"(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?$"
)
_TRACKING_QUERY_PARAMETERS = frozenset(
    {
        "_ga",
        "_gl",
        "dclid",
        "fbclid",
        "gbraid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "msclkid",
        "ttclid",
        "twclid",
        "wbraid",
        "yclid",
    }
)
_JOB_COLUMNS = (
    "job_id, source, source_job_id, title, employer, location, country, "
    "url, description, posted_at, deadline, created_at, updated_at"
)
_UPDATE_FIELDS = {
    "title",
    "employer",
    "location",
    "country",
    "url",
    "description",
    "posted_at",
    "deadline",
}


@dataclass(frozen=True)
class JobRecord:
    """A stored job posting, with source content kept separate from assessments."""

    job_id: int
    source: str
    source_job_id: str | None
    title: str
    employer: str
    location: str | None
    country: str | None
    url: str | None
    description: str | None
    posted_at: str | None
    deadline: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class JobAddResult:
    """An inserted job or an existing job matched by its supplied identifiers."""

    job: JobRecord
    created: bool
    duplicate_by: tuple[str, ...] = ()


class JobIdentityConflictError(ValueError):
    """Supplied job identifiers point to multiple existing postings."""

    def __init__(
        self,
        job_ids: tuple[int, ...],
        identifiers: tuple[str, ...],
    ) -> None:
        self.job_ids = tuple(sorted(set(job_ids)))
        self.identifiers = tuple(sorted(set(identifiers)))
        super().__init__(
            "Job identifiers matched different saved postings "
            f"(job IDs: {', '.join(map(str, self.job_ids))})."
        )


class JobRepository:
    """CRUD operations over the existing JobHunter SQLite jobs table."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add_job(
        self,
        *,
        title: str,
        employer: str,
        source: str = "manual",
        source_job_id: str | None = None,
        location: str | None = None,
        country: str | None = None,
        url: str | None = None,
        description: str | None = None,
        posted_at: str | None = None,
        deadline: str | None = None,
    ) -> JobAddResult:
        """Insert a posting, or return its existing match without modifying it."""
        values = {
            "source": _validate_source(source),
            "source_job_id": _validate_identifier(
                source_job_id,
                "source_job_id",
                _MAX_SOURCE_JOB_ID_CHARS,
            ),
            "title": _validate_required_text(
                title,
                "title",
                _MAX_TITLE_CHARS,
            ),
            "employer": _validate_required_text(
                employer,
                "employer",
                _MAX_EMPLOYER_CHARS,
            ),
            "location": _validate_optional_text(
                location,
                "location",
                _MAX_LOCATION_CHARS,
            ),
            "country": _validate_optional_text(
                country,
                "country",
                _MAX_COUNTRY_CHARS,
            ),
            "url": _validate_url(url),
            "description": _validate_description(description),
            "posted_at": _validate_iso_date(posted_at, "posted_at"),
            "deadline": _validate_iso_date(deadline, "deadline"),
        }

        with self._write_transaction():
            existing, duplicate_by = self._find_identifier_match(
                source=values["source"],
                source_job_id=values["source_job_id"],
                url=values["url"],
            )
            if existing is not None:
                return JobAddResult(
                    job=existing,
                    created=False,
                    duplicate_by=duplicate_by,
                )

            cursor = self._connection.execute(
                """
                INSERT INTO jobs (
                    source, source_job_id, title, employer, location, country,
                    url, description, posted_at, deadline
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    values["source"],
                    values["source_job_id"],
                    values["title"],
                    values["employer"],
                    values["location"],
                    values["country"],
                    values["url"],
                    values["description"],
                    values["posted_at"],
                    values["deadline"],
                ),
            )
            job = self.get_job(cursor.lastrowid)
            if job is None:
                raise RuntimeError("Inserted job could not be read back.")
            return JobAddResult(job=job, created=True)

    def get_job(self, job_id: int) -> JobRecord | None:
        """Return one job by its positive database ID."""
        job_id = _validate_job_id(job_id)
        row = self._connection.execute(
            f"SELECT {_JOB_COLUMNS} FROM jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return _job_from_row(row) if row is not None else None

    def list_jobs(
        self,
        *,
        query: str | None = None,
        source: str | None = None,
        country: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[JobRecord, ...]:
        """List or search postings with fixed, parameterized filters."""
        limit = _validate_limit(limit)
        offset = _validate_offset(offset)
        query = _validate_query(query)
        source = _validate_source(source) if source is not None else None
        country = (
            _validate_optional_text(country, "country", _MAX_COUNTRY_CHARS)
            if country is not None
            else None
        )

        conditions: list[str] = []
        parameters: list[object] = []
        if source is not None:
            conditions.append("source = ?")
            parameters.append(source)
        if country is not None:
            conditions.append("country = ? COLLATE NOCASE")
            parameters.append(country)
        if query:
            pattern = _like_pattern(query)
            conditions.append(
                "(title LIKE ? ESCAPE '!' COLLATE NOCASE "
                "OR employer LIKE ? ESCAPE '!' COLLATE NOCASE "
                "OR description LIKE ? ESCAPE '!' COLLATE NOCASE)"
            )
            parameters.extend((pattern, pattern, pattern))

        where = f"WHERE {' AND '.join(conditions)} " if conditions else ""
        parameters.extend((limit, offset))
        rows = self._connection.execute(
            f"SELECT {_JOB_COLUMNS} FROM jobs {where}"
            "ORDER BY created_at DESC, job_id DESC LIMIT ? OFFSET ?",
            parameters,
        ).fetchall()
        return tuple(_job_from_row(row) for row in rows)

    def search_jobs(
        self,
        query: str,
        *,
        source: str | None = None,
        country: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[JobRecord, ...]:
        """Search posting text, title, and employer with optional filters."""
        normalized_query = _validate_query(query)
        if normalized_query is None:
            raise ValueError("search query must not be empty.")
        return self.list_jobs(
            query=normalized_query,
            source=source,
            country=country,
            limit=limit,
            offset=offset,
        )

    def update_job(self, job_id: int, **changes: object) -> JobRecord | None:
        """Update editable fields; pass None to clear an optional field.

        Empty optional values are rejected rather than treated as a clear.
        An empty description is retained as an empty description.
        """
        job_id = _validate_job_id(job_id)
        if not changes:
            raise ValueError("At least one job field must be supplied.")
        unknown = set(changes) - _UPDATE_FIELDS
        if unknown:
            raise ValueError(
                "Unsupported job fields: " + ", ".join(sorted(unknown))
            )

        values = {
            name: _validate_update_field(name, value)
            for name, value in changes.items()
        }
        with self._write_transaction():
            current = self.get_job(job_id)
            if current is None:
                return None

            changed_values = {
                name: value
                for name, value in values.items()
                if getattr(current, name) != value
            }
            if not changed_values:
                return current

            if "url" in changed_values and changed_values["url"] is not None:
                duplicate, matched_by = self._find_identifier_match(
                    url=changed_values["url"],
                    exclude_job_id=job_id,
                )
                if duplicate is not None:
                    raise JobIdentityConflictError(
                        (job_id, duplicate.job_id),
                        matched_by or ("url",),
                    )

            assignments = ", ".join(
                f"{name} = ?" for name in changed_values
            )
            updated_at = _next_updated_at(current.updated_at)
            self._connection.execute(
                f"UPDATE jobs SET {assignments}, "
                "updated_at = ? WHERE job_id = ?",
                (*changed_values.values(), updated_at, job_id),
            )
            updated = self.get_job(job_id)
            if updated is None:
                raise RuntimeError("Updated job could not be read back.")
            return updated

    def _find_identifier_match(
        self,
        *,
        source: str | None = None,
        source_job_id: str | None = None,
        url: str | None = None,
        exclude_job_id: int | None = None,
    ) -> tuple[JobRecord | None, tuple[str, ...]]:
        matches: dict[str, set[int]] = {}
        if source is not None and source_job_id is not None:
            sql = (
                "SELECT job_id FROM jobs "
                "WHERE source = ? AND source_job_id = ?"
            )
            parameters: tuple[object, ...] = (source, source_job_id)
            if exclude_job_id is not None:
                sql += " AND job_id != ?"
                parameters += (exclude_job_id,)
            rows = self._connection.execute(sql, parameters).fetchall()
            matches["source_job_id"] = {row[0] for row in rows}

        if url is not None:
            requested_key = _canonical_url(url)
            sql = (
                "SELECT job_id, url FROM jobs "
                "WHERE url IS NOT NULL"
            )
            parameters = ()
            if exclude_job_id is not None:
                sql += " AND job_id != ?"
                parameters = (exclude_job_id,)
            matching_ids: set[int] = set()
            for row in self._connection.execute(sql, parameters):
                stored_url = row[1]
                if not isinstance(stored_url, str):
                    continue
                try:
                    stored_key = _canonical_url(stored_url)
                except ValueError:
                    continue
                if stored_key == requested_key:
                    matching_ids.add(row[0])
            matches["url"] = matching_ids

        all_job_ids = set().union(*matches.values()) if matches else set()
        if len(all_job_ids) > 1:
            identifiers = tuple(
                name for name, ids in matches.items() if ids
            )
            raise JobIdentityConflictError(
                tuple(sorted(all_job_ids)),
                identifiers,
            )
        if not all_job_ids:
            return None, ()

        matched_job_id = next(iter(all_job_ids))
        row = self._connection.execute(
            f"SELECT {_JOB_COLUMNS} FROM jobs WHERE job_id = ?",
            (matched_job_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Matched job could not be read back.")
        duplicate_by = tuple(
            name
            for name, ids in matches.items()
            if matched_job_id in ids
        )
        return _job_from_row(row), duplicate_by

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        if self._connection.in_transaction:
            raise RuntimeError(
                "Job repository writes require a connection without an "
                "existing transaction."
            )
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._connection.commit()
        except BaseException:
            self._connection.rollback()
            raise


def _job_from_row(row: tuple[object, ...]) -> JobRecord:
    return JobRecord(
        job_id=int(row[0]),
        source=str(row[1]),
        source_job_id=row[2],
        title=str(row[3]),
        employer=str(row[4]),
        location=row[5],
        country=row[6],
        url=row[7] if isinstance(row[7], str) else None,
        description=row[8],
        posted_at=row[9],
        deadline=row[10],
        created_at=str(row[11]),
        updated_at=str(row[12]),
    )


def _validate_job_id(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("job_id must be a positive integer.")
    return value


def _validate_source(value: str | None) -> str:
    if value is None:
        raise ValueError("source is required.")
    if not isinstance(value, str):
        raise TypeError("source must be a string.")
    normalized = value.strip().casefold()
    if (
        len(normalized) > _MAX_SOURCE_CHARS
        or not _SOURCE_PATTERN.fullmatch(normalized)
    ):
        raise ValueError(
            "source must be a lowercase identifier of at most "
            f"{_MAX_SOURCE_CHARS} characters."
        )
    return normalized


def _validate_identifier(
    value: str | None,
    field_name: str,
    max_chars: int,
) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if (
        len(value) > max_chars
        or value != value.strip()
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError(f"{field_name} is invalid or too long.")
    return value


def _validate_required_text(
    value: str,
    field_name: str,
    max_chars: int,
) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} is required.")
    if len(normalized) > max_chars:
        raise ValueError(f"{field_name} exceeds {max_chars} characters.")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise ValueError(f"{field_name} contains control characters.")
    return normalized


def _validate_optional_text(
    value: str | None,
    field_name: str,
    max_chars: int,
) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > max_chars:
        raise ValueError(f"{field_name} exceeds {max_chars} characters.")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise ValueError(f"{field_name} contains control characters.")
    return normalized


def _validate_url(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError("url must be a string.")
    if len(value) > _MAX_URL_CHARS:
        raise ValueError(f"url exceeds {_MAX_URL_CHARS} characters.")
    if (
        value != value.strip()
        or "\\" in value
        or any(ord(character) <= 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError("url must not contain whitespace or control characters.")
    _canonical_url(value)
    return value


def _canonical_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ValueError("url must be a valid absolute HTTP(S) URL.") from error
    scheme = parsed.scheme.casefold()
    hostname = parsed.hostname
    if (
        scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.netloc.endswith(":")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("url must be a valid absolute HTTP(S) URL without credentials.")

    host = hostname.casefold()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = (scheme == "http" and port == 80) or (
        scheme == "https" and port == 443
    )
    netloc = host if port is None or default_port else f"{host}:{port}"
    path = parsed.path.rstrip("/") or ("/" if parsed.path.startswith("/") else "")
    query = _without_tracking_parameters(parsed.query)
    return urlunsplit(
        (scheme, netloc, path, query, parsed.fragment)
    )


def _without_tracking_parameters(query: str) -> str:
    if not query:
        return query
    retained: list[str] = []
    for parameter in query.split("&"):
        key = unquote_plus(parameter.partition("=")[0]).casefold()
        if key.startswith("utm_") or key in _TRACKING_QUERY_PARAMETERS:
            continue
        retained.append(parameter)
    return "&".join(retained)


def _next_updated_at(previous: str) -> str:
    """Return a high-resolution UTC timestamp strictly after the prior value."""
    now = datetime.now(timezone.utc)
    try:
        previous_time = datetime.fromisoformat(
            previous[:-1] + "+00:00" if previous.endswith("Z") else previous
        )
    except ValueError:
        previous_time = None
    if previous_time is not None:
        if previous_time.tzinfo is None:
            previous_time = previous_time.replace(tzinfo=timezone.utc)
        previous_time = previous_time.astimezone(timezone.utc)
        if now <= previous_time:
            now = previous_time + timedelta(microseconds=1)
    return now.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _validate_description(value: str | None) -> str | None:
    if value is not None and not isinstance(value, str):
        raise TypeError("description must be a string.")
    if value is not None and len(value) > _MAX_DESCRIPTION_CHARS:
        raise ValueError(
            f"description exceeds {_MAX_DESCRIPTION_CHARS} characters."
        )
    return value


def _validate_iso_date(value: str | None, field_name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    try:
        if _ISO_DATE_PATTERN.fullmatch(value):
            date.fromisoformat(value)
        elif _ISO_DATETIME_PATTERN.fullmatch(value):
            datetime.fromisoformat(
                value[:-1] + "+00:00" if value.endswith("Z") else value
            )
        else:
            raise ValueError
    except ValueError as error:
        raise ValueError(
            f"{field_name} must be an ISO 8601 date or date-time."
        ) from error
    return value


def _validate_query(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError("query must be a string.")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > _MAX_QUERY_CHARS:
        raise ValueError(f"query exceeds {_MAX_QUERY_CHARS} characters.")
    return normalized


def _validate_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("limit must be an integer.")
    if not 1 <= value <= _MAX_LIST_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_LIST_LIMIT}.")
    return value


def _validate_offset(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("offset must be an integer.")
    if value < 0:
        raise ValueError("offset must not be negative.")
    return value


def _like_pattern(value: str) -> str:
    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def _validate_update_field(name: str, value: object) -> object:
    if name == "title":
        return _validate_required_text(value, name, _MAX_TITLE_CHARS)
    if name == "employer":
        return _validate_required_text(value, name, _MAX_EMPLOYER_CHARS)
    if name in {"location", "country", "url", "posted_at", "deadline"}:
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"{name} must be None to clear it.")
    if name == "location":
        return _validate_optional_text(value, name, _MAX_LOCATION_CHARS)
    if name == "country":
        return _validate_optional_text(value, name, _MAX_COUNTRY_CHARS)
    if name == "url":
        return _validate_url(value)
    if name == "description":
        return _validate_description(value)
    if name in {"posted_at", "deadline"}:
        return _validate_iso_date(value, name)
    raise ValueError(f"Unsupported job field: {name}")
