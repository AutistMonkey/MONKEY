"""Discovery, validation, installation, and state for instruction-only skills."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

_SKILL_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_VERSION = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_CAPABILITY = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
_SUPPORTED_PERMISSIONS = frozenset(
    {"system_info.read", "hardware.read", "filesystem.read", "network.access"}
)
_MANIFEST_FIELDS = {
    "id",
    "name",
    "version",
    "description",
    "author",
    "permissions",
    "capabilities",
}
_EXECUTABLE_SUFFIXES = {
    ".bat",
    ".bash",
    ".class",
    ".cmd",
    ".com",
    ".cjs",
    ".dll",
    ".exe",
    ".hta",
    ".jar",
    ".js",
    ".lua",
    ".msi",
    ".mjs",
    ".php",
    ".pl",
    ".ps1",
    ".ps1xml",
    ".psd1",
    ".psm1",
    ".py",
    ".pyc",
    ".pyo",
    ".pyw",
    ".r",
    ".rb",
    ".scr",
    ".sh",
    ".sys",
    ".vbs",
    ".wasm",
    ".wsf",
}
_MAX_MANIFEST_BYTES = 64 * 1024
_MAX_INSTRUCTIONS_BYTES = 1024 * 1024
_MAX_RESOURCE_BYTES = 64 * 1024
_MAX_RESOURCES = 16


def _is_link(path: Path) -> bool:
    """Detect symbolic links and Windows junctions."""
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (is_junction is not None and is_junction())


class SkillError(Exception):
    """Base class for expected skill manager errors."""


class SkillValidationError(SkillError):
    """A skill package does not conform to the supported format."""


class SkillNotFoundError(SkillError):
    """A skill identifier is not available."""


class DuplicateSkillError(SkillError):
    """A skill identifier is already present in a configured directory."""


class SkillPermissionApprovalRequired(SkillError):
    """Enabling a skill requires an explicit approval decision."""

    def __init__(self, permissions: tuple[str, ...]) -> None:
        self.permissions = permissions
        super().__init__(
            "This skill requests permissions: "
            + ", ".join(permissions)
            + ". Explicit approval is required."
        )


@dataclass(frozen=True)
class SkillMetadata:
    """Validated manifest fields and the persisted enabled state."""

    id: str
    name: str
    version: str
    description: str
    author: str | None
    permissions: tuple[str, ...]
    capabilities: tuple[str, ...]
    enabled: bool = False


@dataclass(frozen=True)
class SkillDiscoveryIssue:
    """A skill directory that could not safely be discovered or validated."""

    path: Path
    message: str


def _read_package(skill_dir: Path) -> tuple[SkillMetadata, str]:
    """Validate a directory and return its metadata and instruction text."""
    try:
        if _is_link(skill_dir) or not skill_dir.is_dir():
            raise SkillValidationError(
                f"Skill path is not a safe directory: {skill_dir}"
            )
        root = skill_dir.resolve()
    except OSError as error:
        raise SkillValidationError(
            f"Could not inspect skill directory {skill_dir}: {error}"
        ) from error
    pending = [skill_dir]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as error:
            raise SkillValidationError(
                f"Could not inspect skill directory {current}: {error}"
            ) from error
        for entry in entries:
            child = Path(entry.path)
            if _is_link(child):
                raise SkillValidationError(f"Symlinks are not allowed: {child}")
            try:
                child.resolve().relative_to(root)
            except ValueError as error:
                raise SkillValidationError(
                    f"Skill file escapes its directory: {child}"
                ) from error
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
                is_regular_file = entry.is_file(follow_symlinks=False)
            except OSError as error:
                raise SkillValidationError(
                    f"Could not inspect skill entry {child}: {error}"
                ) from error
            if is_directory:
                pending.append(child)
            elif is_regular_file and child.suffix.lower() in _EXECUTABLE_SUFFIXES:
                raise SkillValidationError(
                    f"Executable content is not allowed in instruction-only skills: {child}"
                )
            elif not is_regular_file:
                raise SkillValidationError(
                    f"Unsupported filesystem entry in skill: {child}"
                )

    manifest_path = skill_dir / "manifest.toml"
    instructions_path = skill_dir / "SKILL.md"
    for required_file in (manifest_path, instructions_path):
        if _is_link(required_file) or not required_file.is_file():
            raise SkillValidationError(
                f"Required regular file is missing: {required_file}"
            )
        try:
            required_file.resolve().relative_to(root)
        except ValueError as error:
            raise SkillValidationError(
                f"Required file escapes its skill directory: {required_file}"
            ) from error

    try:
        if manifest_path.stat().st_size > _MAX_MANIFEST_BYTES:
            raise SkillValidationError(
                f"Manifest exceeds {_MAX_MANIFEST_BYTES} bytes: {manifest_path}"
            )
        if instructions_path.stat().st_size > _MAX_INSTRUCTIONS_BYTES:
            raise SkillValidationError(
                f"Instructions exceed {_MAX_INSTRUCTIONS_BYTES} bytes: "
                f"{instructions_path}"
            )
        with manifest_path.open("rb") as file:
            values: dict[str, Any] = tomllib.load(file)
        instructions = instructions_path.read_text(encoding="utf-8")
    except SkillValidationError:
        raise
    except tomllib.TOMLDecodeError as error:
        raise SkillValidationError(
            f"Invalid TOML in {manifest_path}: {error}"
        ) from error
    except (OSError, UnicodeError) as error:
        raise SkillValidationError(
            f"Could not read skill package {skill_dir}: {error}"
        ) from error

    unknown_fields = set(values) - _MANIFEST_FIELDS
    missing_fields = {
        "id",
        "name",
        "version",
        "description",
        "permissions",
        "capabilities",
    } - set(values)
    if unknown_fields:
        raise SkillValidationError(
            f"Unsupported manifest fields in {manifest_path}: "
            + ", ".join(sorted(unknown_fields))
        )
    if missing_fields:
        raise SkillValidationError(
            f"Missing required manifest fields in {manifest_path}: "
            + ", ".join(sorted(missing_fields))
        )

    skill_id = values["id"]
    if not isinstance(skill_id, str) or not _SKILL_ID.fullmatch(skill_id):
        raise SkillValidationError(
            f"Invalid skill id in {manifest_path}; use 1-64 lowercase letters, "
            "digits, and underscores, starting with a letter."
        )

    for field in ("name", "description"):
        if not isinstance(values[field], str) or not values[field].strip():
            raise SkillValidationError(
                f"Manifest field '{field}' must be a non-empty string."
            )
    author = values.get("author")
    if author is not None and (not isinstance(author, str) or not author.strip()):
        raise SkillValidationError(
            "Manifest field 'author' must be a non-empty string when provided."
        )
    version = values["version"]
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise SkillValidationError(
            f"Invalid version in {manifest_path}; expected semantic versioning "
            "such as 1.0.0."
        )

    permissions = values["permissions"]
    if not isinstance(permissions, list) or any(
        not isinstance(permission, str) for permission in permissions
    ):
        raise SkillValidationError("Manifest field 'permissions' must be a string list.")
    if len(set(permissions)) != len(permissions):
        raise SkillValidationError("Manifest field 'permissions' contains duplicates.")
    unsupported = set(permissions) - _SUPPORTED_PERMISSIONS
    if unsupported:
        raise SkillValidationError(
            "Unsupported permissions: " + ", ".join(sorted(unsupported))
        )

    capabilities = values["capabilities"]
    if not isinstance(capabilities, list) or any(
        not isinstance(capability, str)
        or not _CAPABILITY.fullmatch(capability)
        for capability in capabilities
    ):
        raise SkillValidationError(
            "Manifest field 'capabilities' must contain valid capability identifiers."
        )
    if len(set(capabilities)) != len(capabilities):
        raise SkillValidationError("Manifest field 'capabilities' contains duplicates.")

    return (
        SkillMetadata(
            id=skill_id,
            name=values["name"],
            version=version,
            description=values["description"],
            author=author,
            permissions=tuple(permissions),
            capabilities=tuple(capabilities),
        ),
        instructions,
    )


class SkillManager:
    """Manage instruction-only skills without executing their contents."""

    def __init__(
        self,
        data_dir: Path,
        skill_dirs: Iterable[Path] | None = None,
    ) -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self.installed_dir = self.data_dir / "skills"
        if skill_dirs is None:
            configured_dirs = [Path(__file__).parent / "example_skills"]
        else:
            configured_dirs = list(skill_dirs)
        self.skill_dirs = tuple(
            dict.fromkeys((self.installed_dir, *(path.expanduser() for path in configured_dirs)))
        )
        self._state_file = self.data_dir / "skill_state.json"
        self._audit_file = self.data_dir / "skill_audit.jsonl"
        self._state = self._read_state()
        self._issues: tuple[SkillDiscoveryIssue, ...] = ()
        self._duplicate_ids: frozenset[str] = frozenset()

    @property
    def discovery_issues(self) -> tuple[SkillDiscoveryIssue, ...]:
        """Return issues from the most recent discovery operation."""
        return self._issues

    @staticmethod
    def validate_skill(skill_dir: Path) -> SkillMetadata:
        """Validate one skill directory and return its manifest metadata."""
        metadata, _ = _read_package(skill_dir)
        return metadata

    def list_skills(self, active_only: bool = False) -> list[SkillMetadata]:
        """Discover valid skills, optionally returning enabled skills only."""
        discovered = self._discover_skill_paths()
        results = [
            replace(metadata, enabled=self._state.get(metadata.id, False))
            for metadata, _ in discovered.values()
        ]
        if active_only:
            results = [metadata for metadata in results if metadata.enabled]
        return sorted(results, key=lambda skill: skill.id)

    def _discover_skill_paths(self) -> dict[str, tuple[SkillMetadata, Path]]:
        """Validate configured roots and return unique skill directory pairs."""
        issues: list[SkillDiscoveryIssue] = []
        discovered: dict[str, tuple[SkillMetadata, Path]] = {}
        duplicates: set[str] = set()

        for root in self.skill_dirs:
            try:
                if _is_link(root):
                    issues.append(
                        SkillDiscoveryIssue(
                            root, "Configured skill directory is a symlink."
                        )
                    )
                    continue
                if not root.exists():
                    continue
                if not root.is_dir():
                    issues.append(
                        SkillDiscoveryIssue(
                            root, "Configured skill path is not a directory."
                        )
                    )
                    continue
                entries = sorted(root.iterdir(), key=lambda item: item.name.casefold())
            except OSError as error:
                issues.append(SkillDiscoveryIssue(root, f"Could not scan directory: {error}"))
                continue

            for entry in entries:
                try:
                    if _is_link(entry):
                        issues.append(
                            SkillDiscoveryIssue(
                                entry, "Skill directory symlinks are not allowed."
                            )
                        )
                        continue
                    if not entry.is_dir():
                        continue
                    metadata = self.validate_skill(entry)
                except (OSError, SkillError) as error:
                    issues.append(SkillDiscoveryIssue(entry, str(error)))
                    continue
                if metadata.id in discovered or metadata.id in duplicates:
                    discovered.pop(metadata.id, None)
                    duplicates.add(metadata.id)
                    issues.append(
                        SkillDiscoveryIssue(
                            entry,
                            f"Duplicate skill id '{metadata.id}' found; neither copy is active.",
                        )
                    )
                    continue
                discovered[metadata.id] = (metadata, entry)

        self._issues = tuple(issues)
        self._duplicate_ids = frozenset(duplicates)
        return discovered

    def get_skill_metadata(self, skill_id: str) -> SkillMetadata:
        """Return metadata for a unique discovered skill."""
        self._validate_lookup_id(skill_id)
        for skill in self.list_skills():
            if skill.id == skill_id:
                return skill
        if skill_id in self._duplicate_ids:
            raise DuplicateSkillError(
                f"Skill id '{skill_id}' is duplicated across configured directories."
            )
        raise SkillNotFoundError(f"Skill '{skill_id}' was not found.")

    def load_instructions(
        self, skill_id: str, include_disabled: bool = False
    ) -> str:
        """Load validated instructions; disabled skills are excluded by default."""
        metadata, skill_path = self._find_skill_path(skill_id)
        if not metadata.enabled and not include_disabled:
            raise SkillError(f"Skill '{skill_id}' is disabled.")
        current_metadata, instructions = _read_package(skill_path)
        if current_metadata.id != skill_id:
            raise SkillValidationError(
                f"Skill id changed on disk for '{skill_id}'; refresh discovery."
            )
        return instructions

    def load_resources(
        self, skill_id: str, include_disabled: bool = False
    ) -> dict[str, str]:
        """Load bounded Markdown resources from an enabled, validated skill."""
        metadata, skill_path = self._find_skill_path(skill_id)
        if not metadata.enabled and not include_disabled:
            raise SkillError(f"Skill '{skill_id}' is disabled.")

        current_metadata, _ = _read_package(skill_path)
        if current_metadata.id != skill_id:
            raise SkillValidationError(
                f"Skill id changed on disk for '{skill_id}'; refresh discovery."
            )
        root = skill_path.resolve()
        pending = [skill_path]
        resource_paths: list[tuple[str, Path]] = []
        while pending:
            current = pending.pop()
            try:
                entries = sorted(os.scandir(current), key=lambda entry: entry.name.casefold())
            except OSError as error:
                raise SkillValidationError(
                    f"Could not inspect skill resources in {current}: {error}"
                ) from error
            for entry in entries:
                path = Path(entry.path)
                if _is_link(path):
                    raise SkillValidationError(
                        f"Symlinks are not allowed in skill resources: {path}"
                    )
                try:
                    relative = path.resolve().relative_to(root)
                    is_directory = entry.is_dir(follow_symlinks=False)
                    is_regular_file = entry.is_file(follow_symlinks=False)
                except (OSError, ValueError) as error:
                    raise SkillValidationError(
                        f"Skill resource escapes or cannot be inspected: {path}"
                    ) from error
                if is_directory:
                    pending.append(path)
                elif (
                    is_regular_file
                    and path.name.casefold() != "skill.md"
                    and path.suffix.casefold() == ".md"
                ):
                    resource_paths.append((relative.as_posix(), path))

        resource_paths.sort(key=lambda item: item[0].casefold())
        if len(resource_paths) > _MAX_RESOURCES:
            raise SkillValidationError(
                f"Skill '{skill_id}' has more than {_MAX_RESOURCES} Markdown resources."
            )

        resources: dict[str, str] = {}
        for relative, path in resource_paths:
            try:
                if path.stat(follow_symlinks=False).st_size > _MAX_RESOURCE_BYTES:
                    raise SkillValidationError(
                        f"Markdown resource exceeds {_MAX_RESOURCE_BYTES} bytes: "
                        f"{relative}"
                    )
                resolved = path.resolve()
                resolved.relative_to(root)
                if _is_link(path) or not path.is_file():
                    raise SkillValidationError(
                        f"Markdown resource is not a regular file: {relative}"
                    )
                resources[relative] = path.read_text(encoding="utf-8")
            except SkillValidationError:
                raise
            except (OSError, UnicodeError, ValueError) as error:
                raise SkillValidationError(
                    f"Could not safely read Markdown resource '{relative}': {error}"
                ) from error
        return resources

    def enable_skill(
        self, skill_id: str, approve_permissions: bool = False
    ) -> SkillMetadata:
        """Enable a skill, requiring explicit approval for requested permissions."""
        metadata = self.get_skill_metadata(skill_id)
        if metadata.permissions and not approve_permissions:
            raise SkillPermissionApprovalRequired(metadata.permissions)
        updated_state = {**self._state, skill_id: True}
        self._write_state(updated_state)
        self._state = updated_state
        self._append_audit("enabled", skill_id)
        return self.get_skill_metadata(skill_id)

    def disable_skill(self, skill_id: str) -> SkillMetadata:
        """Disable a skill and persist that state."""
        self.get_skill_metadata(skill_id)
        updated_state = {**self._state, skill_id: False}
        self._write_state(updated_state)
        self._state = updated_state
        self._append_audit("disabled", skill_id)
        return self.get_skill_metadata(skill_id)

    def install_skill(self, source_dir: Path) -> SkillMetadata:
        """Validate and copy a local skill into MONKEY's private skill directory."""
        source = source_dir.expanduser()
        if _is_link(source) or not source.is_dir():
            raise SkillValidationError(f"Skill source is not a safe directory: {source}")
        source = source.resolve()
        metadata = self.validate_skill(source)

        existing = self.list_skills()
        if (
            any(skill.id == metadata.id for skill in existing)
            or metadata.id in self._duplicate_ids
        ):
            raise DuplicateSkillError(
                f"Skill id '{metadata.id}' is already installed or discovered."
            )
        if self._is_relative_to(source, self.installed_dir.resolve()):
            raise SkillValidationError(
                "Skill source is already inside MONKEY's installed skills directory."
            )

        if self._state.get(metadata.id, False):
            updated_state = {**self._state, metadata.id: False}
            self._write_state(updated_state)
            self._state = updated_state
            self._append_audit("disabled_before_reinstall", metadata.id)

        self._ensure_installed_dir()
        destination = self.installed_dir / metadata.id
        if destination.exists() or _is_link(destination):
            raise DuplicateSkillError(f"Installation destination already exists: {destination}")

        temporary_dir = Path(
            tempfile.mkdtemp(prefix=".skill-install-", dir=self.installed_dir)
        )
        staged = temporary_dir / metadata.id
        try:
            shutil.copytree(source, staged, symlinks=True)
            copied_metadata = self.validate_skill(staged)
            if copied_metadata.id != metadata.id:
                raise SkillValidationError("Skill identity changed while installing.")
            if destination.exists() or _is_link(destination):
                raise DuplicateSkillError(f"Installation destination already exists: {destination}")
            os.replace(staged, destination)
        except OSError as error:
            raise SkillError(f"Could not install skill '{metadata.id}': {error}") from error
        finally:
            shutil.rmtree(temporary_dir)

        self._append_audit("installed", metadata.id)
        return self.get_skill_metadata(metadata.id)

    def _find_skill_path(self, skill_id: str) -> tuple[SkillMetadata, Path]:
        self._validate_lookup_id(skill_id)
        discovered = self._discover_skill_paths()
        if skill_id in discovered:
            metadata, path = discovered[skill_id]
            return replace(metadata, enabled=self._state.get(skill_id, False)), path
        if skill_id in self._duplicate_ids:
            raise DuplicateSkillError(
                f"Skill id '{skill_id}' is duplicated across configured directories."
            )
        raise SkillNotFoundError(f"Skill '{skill_id}' was not found.")

    def _read_state(self) -> dict[str, bool]:
        if _is_link(self._state_file):
            raise SkillError(f"Skill state file must not be a symlink: {self._state_file}")
        if not self._state_file.exists():
            return {}
        try:
            value = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise SkillError(f"Could not read skill state {self._state_file}: {error}") from error
        if (
            not isinstance(value, dict)
            or set(value) != {"enabled"}
            or not isinstance(value["enabled"], dict)
            or any(
                not isinstance(skill_id, str)
                or not _SKILL_ID.fullmatch(skill_id)
                or not isinstance(enabled, bool)
                for skill_id, enabled in value["enabled"].items()
            )
        ):
            raise SkillError(f"Invalid skill state format in {self._state_file}.")
        return value["enabled"]

    def _write_state(self, state: dict[str, bool]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if _is_link(self._state_file):
            raise SkillError(f"Skill state file must not be a symlink: {self._state_file}")
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self.data_dir,
                prefix=".skill-state-",
                delete=False,
            ) as file:
                temporary_path = Path(file.name)
                json.dump({"enabled": state}, file, indent=2, sort_keys=True)
                file.write("\n")
            os.replace(temporary_path, self._state_file)
        except OSError as error:
            raise SkillError(f"Could not persist skill state: {error}") from error
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _append_audit(self, action: str, skill_id: str) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if _is_link(self._audit_file):
            raise SkillError(f"Skill audit file must not be a symlink: {self._audit_file}")
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "skill_id": skill_id,
        }
        try:
            with self._audit_file.open("a", encoding="utf-8") as file:
                file.write(json.dumps(record, sort_keys=True) + "\n")
        except OSError as error:
            raise SkillError(f"Could not write skill audit log: {error}") from error

    def _ensure_installed_dir(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if _is_link(self.installed_dir):
            raise SkillError(f"Installed skills directory must not be a symlink: {self.installed_dir}")
        self.installed_dir.mkdir(exist_ok=True)
        if self.installed_dir.resolve().parent != self.data_dir:
            raise SkillError("Installed skills directory resolves outside MONKEY's data directory.")

    @staticmethod
    def _validate_lookup_id(skill_id: str) -> None:
        if not isinstance(skill_id, str) or not _SKILL_ID.fullmatch(skill_id):
            raise SkillNotFoundError(f"Invalid skill id: {skill_id!r}")

    @staticmethod
    def _is_relative_to(path: Path, parent: Path) -> bool:
        try:
            path.relative_to(parent)
        except ValueError:
            return False
        return True
