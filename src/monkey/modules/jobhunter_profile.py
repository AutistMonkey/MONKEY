"""Deterministic parsing of the human-edited JobHunter profile Markdown."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TypeVar

PARSER_VERSION = "1"
MAX_PROFILE_BYTES = 1_000_000
_Record = TypeVar("_Record")

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_BOLD_LABEL = re.compile(r"^\*\*(?P<label>[^*]+):\*\*\s*(?P<value>.*)$")
_PLAIN_LABEL = re.compile(r"^(?P<label>[^:]+):\s*(?P<value>.*)$")
_NUMBERED_HEADING = re.compile(r"^\d+[.)]\s*")
_PROFILE_VERSION = re.compile(r"^\s*>\s*Profile version:\s*(.*?)\s*$", re.IGNORECASE)

_SECTION_ALIASES = {
    "personal information": "personal",
    "personal and contact information": "personal",
    "education": "education",
    "professional experience": "experience",
    "work experience and internships": "experience",
    "projects": "projects",
    "technical skills": "skills",
    "languages": "languages",
    "target positions": "roles",
    "preferred roles": "roles",
    "geographic preferences": "locations",
    "preferred countries and locations": "locations",
    "work authorization and sponsorship": "authorization",
    "work authorization and sponsorship requirements": "authorization",
    "relocation constraints": "relocation",
    "availability": "availability",
    "application preferences": "application",
    "information requiring confirmation": "confirmation",
    "additional notes": "notes",
}
_DETAIL_LABELS = {
    "contributions",
    "additional technical context",
    "technical context",
    "responsibilities",
    "achievements",
    "description",
}

_PERSONAL_LABELS = {
    "name": "full_name",
    "full name": "full_name",
    "email": "email",
    "phone": "phone",
    "location": "location",
    "professional status": "professional_status",
    "graduation": "graduation",
    "professional links": "professional_links",
}
_EDUCATION_LABELS = {
    "institution": "institution",
    "location": "location",
    "period": "period",
    "graduation": "graduation",
    "field of study": "field_of_study",
    "qualification": "qualification",
}
_EXPERIENCE_LABELS = {
    "location": "location",
    "period": "period",
    "role": "role",
    "organization": "organization",
    "employer": "organization",
}


class ProfileParseError(ValueError):
    """The Markdown profile cannot be parsed safely as a candidate profile."""


@dataclass(frozen=True)
class ProfileSection:
    """A top-level Markdown section preserved from the source document."""

    title: str
    content: str
    raw_markdown: str
    category: str | None


@dataclass(frozen=True)
class PersonalDetails:
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    professional_status: str | None = None
    graduation: str | None = None
    professional_links: str | None = None


@dataclass(frozen=True)
class EducationEntry:
    ordinal: int
    title: str | None
    qualification: str | None = None
    field_of_study: str | None = None
    institution: str | None = None
    location: str | None = None
    period: str | None = None
    graduation: str | None = None
    details: str | None = None


@dataclass(frozen=True)
class ExperienceEntry:
    ordinal: int
    record_type: str
    title: str | None
    organization: str | None = None
    role: str | None = None
    location: str | None = None
    period: str | None = None
    details: str | None = None


@dataclass(frozen=True)
class SkillEntry:
    ordinal: int
    category: str
    name: str


@dataclass(frozen=True)
class LanguageEntry:
    ordinal: int
    name: str
    proficiency: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class RoleEntry:
    ordinal: int
    title: str
    preference: str


@dataclass(frozen=True)
class LocationEntry:
    ordinal: int
    preference_type: str
    detail: str


@dataclass(frozen=True)
class AuthorizationEntry:
    ordinal: int
    topic: str
    statement: str


@dataclass(frozen=True)
class PreferenceEntry:
    ordinal: int
    category: str
    detail: str


@dataclass(frozen=True)
class ParsedCandidateProfile:
    source_profile_version: str | None
    personal: PersonalDetails
    education: tuple[EducationEntry, ...]
    experience: tuple[ExperienceEntry, ...]
    skills: tuple[SkillEntry, ...]
    languages: tuple[LanguageEntry, ...]
    roles: tuple[RoleEntry, ...]
    locations: tuple[LocationEntry, ...]
    authorization: tuple[AuthorizationEntry, ...]
    preferences: tuple[PreferenceEntry, ...]
    sections: tuple[ProfileSection, ...]
    unsupported_sections: tuple[str, ...]
    warnings: tuple[str, ...]

    def facts(self) -> dict[str, str]:
        """Flatten parsed facts to stable keys for import preview diffs."""
        facts: dict[str, str] = {}
        if self.source_profile_version is not None:
            facts["profile.source_version"] = self.source_profile_version

        for field_name in PersonalDetails.__dataclass_fields__:
            value = getattr(self.personal, field_name)
            if value is not None:
                facts[f"personal.{field_name}"] = value

        for collection_name in (
            "education",
            "experience",
            "skills",
            "languages",
            "roles",
            "locations",
            "authorization",
            "preferences",
        ):
            entries = getattr(self, collection_name)
            for entry in entries:
                for field_name in entry.__dataclass_fields__:
                    value = getattr(entry, field_name)
                    if field_name == "ordinal" or value is None:
                        continue
                    if collection_name == "skills":
                        key = (
                            f"skills.{_key(entry.category)}."
                            f"{_key(entry.name)}.{field_name}"
                        )
                    elif collection_name == "languages":
                        key = f"languages.{_key(entry.name)}.{field_name}"
                    else:
                        key = (
                            f"{collection_name}[{entry.ordinal}].{field_name}"
                        )
                    facts[key] = str(value)

        return facts


def parse_candidate_profile(markdown: str) -> ParsedCandidateProfile:
    """Parse known profile sections without interpreting Markdown as commands."""
    if not isinstance(markdown, str) or not markdown.strip():
        raise ProfileParseError("Candidate profile is empty.")

    lines = markdown.splitlines(keepends=True)
    first_content = next((line.strip() for line in lines if line.strip()), "")
    title_match = _HEADING.fullmatch(first_content)
    if (
        title_match is None
        or len(title_match.group(1)) != 1
        or title_match.group(2).strip().casefold() != "candidate profile"
    ):
        raise ProfileParseError(
            "The first non-empty line must be '# Candidate Profile'."
        )

    sections, preamble = _split_sections(lines)
    if not sections:
        raise ProfileParseError("Candidate profile has no level-two sections.")

    source_version = None
    for line in _content_lines(preamble):
        match = _PROFILE_VERSION.fullmatch(line)
        if match:
            source_version = match.group(1).strip() or None
            break

    personal_values: dict[str, str] = {}
    education: list[EducationEntry] = []
    experience: list[ExperienceEntry] = []
    skills: list[SkillEntry] = []
    languages: list[LanguageEntry] = []
    roles: list[RoleEntry] = []
    locations: list[LocationEntry] = []
    authorization: list[AuthorizationEntry] = []
    preferences: list[PreferenceEntry] = []
    unsupported: list[str] = []
    warnings: list[str] = []
    pending: list[str] = []

    for section in sections:
        if section.category is None:
            unsupported.append(section.title)
            continue
        if section.category == "personal":
            for line_number, line in enumerate(_content_lines(section.content), 1):
                label_value = _label_value(line)
                if label_value is None:
                    continue
                label, value = label_value
                field_name = _PERSONAL_LABELS.get(_key(label))
                if field_name is None:
                    warnings.append(
                        f"Unmapped personal field in '{section.title}' "
                        f"at section line {line_number}: {label.strip()}"
                    )
                    continue
                if not value.strip():
                    pending.append(f"Personal information: {label.strip()}")
                    continue
                if field_name in personal_values:
                    raise ProfileParseError(
                        f"Duplicate personal field '{label.strip()}'."
                    )
                personal_values[field_name] = value.strip()
        elif section.category == "education":
            education.extend(_parse_education(section, pending))
        elif section.category in {"experience", "projects"}:
            kind = (
                "project"
                if section.category == "projects"
                else "professional_experience"
            )
            new_experience = _parse_experience(section, kind, pending)
            experience.extend(
                replace(entry, ordinal=len(experience) + index + 1)
                for index, entry in enumerate(new_experience)
            )
        elif section.category == "skills":
            skills.extend(_parse_skills(section, pending))
        elif section.category == "languages":
            languages.extend(_parse_languages(section, pending))
        elif section.category == "roles":
            roles.extend(_parse_roles(section, pending))
        elif section.category == "locations":
            locations.extend(_parse_locations(section, pending))
        elif section.category == "authorization":
            authorization.extend(_parse_authorization(section, pending))
        else:
            category = {
                "relocation": "relocation",
                "availability": "availability",
                "application": "application",
                "confirmation": "pending_confirmation",
                "notes": "additional_note",
            }[section.category]
            preferences.extend(
                _parse_preferences(section, category, pending)
            )

    locations = _resolve_remote_opportunity_preference(
        locations,
        authorization,
    )
    education = _renumber(education)
    experience = _renumber(experience)
    skills = _renumber(skills)
    languages = _renumber(languages)
    roles = _renumber(roles)
    locations = _renumber(locations)
    authorization = _renumber(authorization)
    preferences = _renumber(preferences)
    _reject_duplicate_skills(skills)
    for item in pending:
        preferences.append(
            PreferenceEntry(
                ordinal=len(preferences) + 1,
                category="pending_confirmation",
                detail=item,
            )
        )

    personal = PersonalDetails(**personal_values)
    return ParsedCandidateProfile(
        source_profile_version=source_version,
        personal=personal,
        education=tuple(education),
        experience=tuple(experience),
        skills=tuple(skills),
        languages=tuple(languages),
        roles=tuple(roles),
        locations=tuple(locations),
        authorization=tuple(authorization),
        preferences=tuple(preferences),
        sections=tuple(sections),
        unsupported_sections=tuple(unsupported),
        warnings=tuple(warnings),
    )


def _split_sections(
    lines: list[str],
) -> tuple[list[ProfileSection], str]:
    heading_indexes = [
        (index, title)
        for index, level, title in _find_headings(lines)
        if level == 2
    ]

    if not heading_indexes:
        return [], "".join(lines)
    preamble = "".join(lines[: heading_indexes[0][0]])
    sections: list[ProfileSection] = []
    for position, (start, title) in enumerate(heading_indexes):
        end = (
            heading_indexes[position + 1][0]
            if position + 1 < len(heading_indexes)
            else len(lines)
        )
        raw_markdown = "".join(lines[start:end])
        content = "".join(lines[start + 1 : end])
        normalized = _normalize_heading(title)
        sections.append(
            ProfileSection(
                title=title,
                content=content,
                raw_markdown=raw_markdown,
                category=_SECTION_ALIASES.get(normalized),
            )
        )
    return sections, preamble


def _parse_education(
    section: ProfileSection,
    pending: list[str],
) -> list[EducationEntry]:
    records: list[EducationEntry] = []
    for title, body in _subsections(section.content):
        values, other_lines = _record_fields(
            body, _EDUCATION_LABELS, pending, "Education"
        )
        if not title.strip() and not any(value.strip() for value in values.values()):
            continue
        records.append(
            EducationEntry(
                ordinal=len(records) + 1,
                title=title.strip() or None,
                qualification=values.get("qualification"),
                field_of_study=values.get("field_of_study"),
                institution=values.get("institution"),
                location=values.get("location"),
                period=values.get("period"),
                graduation=values.get("graduation"),
                details=_joined_details(other_lines),
            )
        )
    return records


def _parse_experience(
    section: ProfileSection,
    record_type: str,
    pending: list[str],
) -> list[ExperienceEntry]:
    records: list[ExperienceEntry] = []
    for title, body in _subsections(section.content):
        values, detail_lines = _record_fields(
            body, _EXPERIENCE_LABELS, pending, section.title
        )
        if not title.strip() and not any(value.strip() for value in values.values()):
            continue
        organization, role = _split_experience_title(title.strip())
        records.append(
            ExperienceEntry(
                ordinal=len(records) + 1,
                record_type=record_type,
                title=title.strip() or None,
                organization=values.get("organization") or organization,
                role=values.get("role") or role,
                location=values.get("location"),
                period=values.get("period"),
                details=_joined_details(detail_lines),
            )
        )
    return records


def _parse_skills(
    section: ProfileSection, pending: list[str]
) -> list[SkillEntry]:
    entries: list[SkillEntry] = []
    groups = _subsections(section.content)
    if not groups:
        groups = [("Technical Skills", section.content)]
    for category, body in groups:
        for line in _content_lines(body):
            label_value = _label_value(line)
            if label_value is not None:
                if not label_value[1].strip():
                    pending.append(f"Technical skills: {label_value[0].strip()}")
                continue
            item = _bullet_value(line)
            if item:
                entries.append(
                    SkillEntry(
                        ordinal=len(entries) + 1,
                        category=category.strip() or "Technical Skills",
                        name=item,
                    )
                )
    return entries


def _parse_languages(
    section: ProfileSection, pending: list[str]
) -> list[LanguageEntry]:
    entries: list[LanguageEntry] = []
    for line in _content_lines(section.content):
        label_value = _label_value(line)
        if label_value is not None:
            if not label_value[1].strip():
                pending.append(f"Languages: {label_value[0].strip()}")
            elif "confirm" in label_value[1].casefold():
                pending.append(
                    f"Languages: {label_value[0].strip()} — "
                    f"{label_value[1].strip()}"
                )
            continue
        item = _bullet_value(line)
        if item:
            entries.append(
                LanguageEntry(ordinal=len(entries) + 1, name=item)
            )
    return entries


def _parse_roles(
    section: ProfileSection, pending: list[str]
) -> list[RoleEntry]:
    entries: list[RoleEntry] = []
    preference = "preferred"
    for line in _content_lines(section.content):
        heading = _HEADING.fullmatch(line.strip())
        if heading and len(heading.group(1)) >= 3:
            if _normalize_heading(heading.group(2)) == "less preferred positions":
                preference = "less_preferred"
            continue
        if line.strip().casefold().rstrip(":") == "primary targets":
            preference = "preferred"
            continue
        label_value = _label_value(line)
        if label_value is not None:
            if not label_value[1].strip():
                pending.append(f"Preferred roles: {label_value[0].strip()}")
            continue
        item = _bullet_value(line)
        if item:
            entries.append(
                RoleEntry(
                    ordinal=len(entries) + 1,
                    title=item,
                    preference=preference,
                )
            )
    return entries


def _parse_locations(
    section: ProfileSection, pending: list[str]
) -> list[LocationEntry]:
    entries: list[LocationEntry] = []
    for line in _content_lines(section.content):
        label_value = _label_value(line)
        if label_value is not None:
            label, value = label_value
            if not value.strip():
                pending.append(f"Geographic preferences: {label.strip()}")
            else:
                entries.append(
                    LocationEntry(
                        ordinal=len(entries) + 1,
                        preference_type=_key(label),
                        detail=value.strip(),
                    )
                )
            continue
        item = _bullet_value(line)
        if item:
            entries.append(
                LocationEntry(
                    ordinal=len(entries) + 1,
                    preference_type="unspecified",
                    detail=item,
                )
            )
    return entries


def _parse_authorization(
    section: ProfileSection, pending: list[str]
) -> list[AuthorizationEntry]:
    entries: list[AuthorizationEntry] = []
    for line in _content_lines(section.content):
        label_value = _label_value(line)
        if label_value is not None:
            label, value = label_value
            if value.strip():
                citizenship, separator, work_authorization = value.partition(
                    " — "
                )
                if (
                    _key(label) == "current work authorization"
                    and separator
                    and "citizen" in citizenship.casefold()
                    and work_authorization.casefold().startswith(
                        "authorized to work"
                    )
                ):
                    entries.append(
                        AuthorizationEntry(
                            ordinal=len(entries) + 1,
                            topic="Citizenship",
                            statement=citizenship.strip(),
                        )
                    )
                    entries.append(
                        AuthorizationEntry(
                            ordinal=len(entries) + 1,
                            topic=label.strip(),
                            statement=work_authorization.strip(),
                        )
                    )
                    continue
                entries.append(
                    AuthorizationEntry(
                        ordinal=len(entries) + 1,
                        topic=label.strip(),
                        statement=value.strip(),
                    )
                )
            else:
                pending.append(f"Work authorization: {label.strip()}")
            continue
        item = _bullet_value(line)
        if item:
            entries.append(
                AuthorizationEntry(
                    ordinal=len(entries) + 1,
                    topic="unspecified",
                    statement=item,
                )
            )
    return entries


def _resolve_remote_opportunity_preference(
    locations: list[LocationEntry],
    authorization: list[AuthorizationEntry],
) -> list[LocationEntry]:
    """Replace a generic remote placeholder only with an explicit source fact."""
    explicit_remote_statements = [
        entry.statement
        for entry in authorization
        if _key(entry.topic) == "remote employment"
    ]
    if len(explicit_remote_statements) != 1:
        return locations

    statement = explicit_remote_statements[0]
    return [
        replace(entry, detail=statement)
        if (
            _key(entry.preference_type) == "remote opportunities"
            and entry.detail.strip().casefold() in {"welcome", "welcome."}
        )
        else entry
        for entry in locations
    ]


def _parse_preferences(
    section: ProfileSection,
    category: str,
    pending: list[str],
) -> list[PreferenceEntry]:
    entries: list[PreferenceEntry] = []
    for line in _content_lines(section.content):
        value = _bullet_value(line)
        if value is None:
            value = line.strip()
        if not value:
            continue
        label_value = _label_value(line)
        if label_value is not None:
            label, detail = label_value
            if not detail.strip():
                pending.append(f"{section.title}: {label.strip()}")
                continue
            value = f"{label.strip()}: {detail.strip()}"
            if "to be confirmed" in detail.casefold():
                category_for_item = "pending_confirmation"
            else:
                category_for_item = category
        else:
            category_for_item = category
            if "to be confirmed" in value.casefold():
                category_for_item = "pending_confirmation"
        entries.append(
            PreferenceEntry(
                ordinal=len(entries) + 1,
                category=category_for_item,
                detail=value,
            )
        )
    return entries


def _record_fields(
    body: str,
    label_map: dict[str, str],
    pending: list[str],
    section_name: str,
) -> tuple[dict[str, str], list[str]]:
    values: dict[str, str] = {}
    other_lines: list[str] = []
    for line in _content_lines(body):
        label_value = _label_value(line)
        if label_value is None:
            other_lines.append(line)
            continue
        label, value = label_value
        field_name = label_map.get(_key(label))
        if field_name is None:
            if value.strip() or _key(label) in _DETAIL_LABELS:
                other_lines.append(line)
            else:
                pending.append(f"{section_name}: {label.strip()}")
        elif not value.strip():
            pending.append(f"{section_name}: {label.strip()}")
        elif value.strip():
            if field_name in values:
                raise ProfileParseError(
                    f"Duplicate {section_name.lower()} field "
                    f"'{label.strip()}'."
                )
            values[field_name] = value.strip()
    return values, other_lines


def _subsections(content: str) -> list[tuple[str, str]]:
    lines = content.splitlines(keepends=True)
    starts = [
        (index, title)
        for index, level, title in _find_headings(lines)
        if level == 3
    ]
    if not starts:
        return [("", content)] if content.strip() else []
    groups: list[tuple[str, str]] = []
    if lines[: starts[0][0]]:
        groups.append(("", "".join(lines[: starts[0][0]])))
    for position, (start, title) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        groups.append((title, "".join(lines[start + 1 : end])))
    return groups


def _label_value(line: str) -> tuple[str, str] | None:
    value = line.strip()
    value = re.sub(r"^[-*+]\s+", "", value)
    match = _BOLD_LABEL.fullmatch(value) or _PLAIN_LABEL.fullmatch(value)
    if match is None:
        return None
    return match.group("label").strip(), match.group("value").strip()


def _bullet_value(line: str) -> str | None:
    match = re.match(r"^\s*[-*+]\s+(.+?)\s*$", line)
    if match is None:
        return None
    value = match.group(1).strip()
    label_value = _label_value(line)
    if label_value is not None:
        return None
    return value or None


def _split_experience_title(title: str) -> tuple[str | None, str | None]:
    parts = re.split(r"\s+—\s+", title, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip() or None, parts[1].strip() or None
    return None, title or None


def _joined_details(lines: list[str]) -> str | None:
    details = "\n".join(line.rstrip() for line in lines).strip()
    return details or None


def _normalize_heading(value: str) -> str:
    value = _NUMBERED_HEADING.sub("", value.strip())
    value = re.sub(r"\([^)]*\)", "", value)
    value = value.replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-zA-Z0-9 ]", " ", value)).strip().casefold()


def _key(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-zA-Z0-9 ]", " ", value)).strip().casefold()


def _reject_duplicate_skills(skills: list[SkillEntry]) -> None:
    seen: set[tuple[str, str]] = set()
    for skill in skills:
        key = (_key(skill.category), _key(skill.name))
        if key in seen:
            raise ProfileParseError(
                f"Duplicate skill '{skill.name}' in category '{skill.category}'."
            )
        seen.add(key)


def _renumber(entries: list[_Record]) -> list[_Record]:
    return [
        replace(entry, ordinal=index)
        for index, entry in enumerate(entries, start=1)
    ]


def _find_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    headings: list[tuple[int, int, str]] = []
    fence_character: str | None = None
    fence_length = 0
    for index, line in enumerate(lines):
        fence = _FENCE.match(line)
        if fence is not None:
            marker = fence.group(1)
            if fence_character is None:
                fence_character = marker[0]
                fence_length = len(marker)
            elif marker[0] == fence_character and len(marker) >= fence_length:
                fence_character = None
                fence_length = 0
            continue
        if fence_character is not None:
            continue
        heading = _HEADING.fullmatch(line.rstrip("\r\n"))
        if heading:
            headings.append(
                (index, len(heading.group(1)), heading.group(2).strip())
            )
    return headings


def _content_lines(content: str) -> list[str]:
    lines: list[str] = []
    fence_character: str | None = None
    fence_length = 0
    for line in content.splitlines():
        fence = _FENCE.match(line)
        if fence is not None:
            marker = fence.group(1)
            if fence_character is None:
                fence_character = marker[0]
                fence_length = len(marker)
            elif marker[0] == fence_character and len(marker) >= fence_length:
                fence_character = None
                fence_length = 0
            continue
        if fence_character is None:
            lines.append(line)
    return lines
