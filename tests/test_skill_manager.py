import json
import shutil
from pathlib import Path

import pytest

from monkey.skill_manager import (
    DuplicateSkillError,
    SkillError,
    SkillManager,
    SkillNotFoundError,
    SkillPermissionApprovalRequired,
    SkillValidationError,
)


def create_skill(
    directory: Path,
    skill_id: str = "sample_skill",
    *,
    permissions: str = "[]",
    capabilities: str = '["hardware_monitor.read_metrics"]',
    extra_manifest: str = "",
    instructions: str = "# Sample Skill\n\nInstructions only.\n",
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.toml").write_text(
        "\n".join(
            [
                f'id = "{skill_id}"',
                'name = "Sample Skill"',
                'version = "1.2.3"',
                'description = "A test skill."',
                f"permissions = {permissions}",
                f"capabilities = {capabilities}",
                extra_manifest,
            ]
        ),
        encoding="utf-8",
    )
    (directory / "SKILL.md").write_text(instructions, encoding="utf-8")
    return directory


def manager_for(tmp_path: Path, skills_dir: Path) -> SkillManager:
    return SkillManager(tmp_path / "data", skill_dirs=[skills_dir])


def test_discovers_valid_skill_and_metadata(tmp_path: Path) -> None:
    skills_dir = tmp_path / "available"
    create_skill(skills_dir / "sample")
    manager = manager_for(tmp_path, skills_dir)

    skills = manager.list_skills()

    assert len(skills) == 1
    assert skills[0].id == "sample_skill"
    assert skills[0].version == "1.2.3"
    assert skills[0].capabilities == ("hardware_monitor.read_metrics",)
    assert skills[0].enabled is False


def test_rejects_malformed_toml(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "available" / "broken")
    (skill_dir / "manifest.toml").write_text("id = [\n", encoding="utf-8")

    with pytest.raises(SkillValidationError, match="Invalid TOML"):
        SkillManager.validate_skill(skill_dir)


def test_rejects_missing_required_manifest_field(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "skill")
    text = (skill_dir / "manifest.toml").read_text(encoding="utf-8")
    (skill_dir / "manifest.toml").write_text(
        text.replace('name = "Sample Skill"\n', ""), encoding="utf-8"
    )

    with pytest.raises(SkillValidationError, match="Missing required"):
        SkillManager.validate_skill(skill_dir)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("name", "42", "name"),
        ("version", '"1.0"', "version"),
        ("permissions", '"network.access"', "permissions"),
        ("capabilities", "[42]", "capabilities"),
        ("id", '"../unsafe"', "id"),
    ],
)
def test_rejects_invalid_manifest_types_and_values(
    tmp_path: Path, field: str, value: str, message: str
) -> None:
    skill_dir = create_skill(tmp_path / "skill")
    manifest_path = skill_dir / "manifest.toml"
    manifest = manifest_path.read_text(encoding="utf-8")
    lines = manifest.splitlines()
    key = "id" if field == "id" else field
    lines = [f"{key} = {value}" if line.startswith(f"{key} = ") else line for line in lines]
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(SkillValidationError, match=message):
        SkillManager.validate_skill(skill_dir)


def test_rejects_unknown_manifest_fields(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "skill", extra_manifest='entry_point = "run.py"')

    with pytest.raises(SkillValidationError, match="Unsupported manifest fields"):
        SkillManager.validate_skill(skill_dir)


def test_rejects_missing_skill_instructions(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "skill")
    (skill_dir / "SKILL.md").unlink()

    with pytest.raises(SkillValidationError, match="SKILL.md"):
        SkillManager.validate_skill(skill_dir)


def test_discovery_skips_invalid_skill_and_reports_issue(tmp_path: Path) -> None:
    skills_dir = tmp_path / "available"
    create_skill(skills_dir / "valid")
    invalid_dir = create_skill(skills_dir / "invalid")
    (invalid_dir / "manifest.toml").write_text("invalid = [", encoding="utf-8")
    manager = manager_for(tmp_path, skills_dir)

    assert [skill.id for skill in manager.list_skills()] == ["sample_skill"]
    assert any("Invalid TOML" in issue.message for issue in manager.discovery_issues)


def test_duplicate_ids_are_not_selected_during_discovery(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    create_skill(first / "one")
    create_skill(second / "two")
    manager = SkillManager(tmp_path / "data", skill_dirs=[first, second])

    assert manager.list_skills() == []
    assert any("Duplicate skill id" in issue.message for issue in manager.discovery_issues)
    with pytest.raises(DuplicateSkillError):
        manager.get_skill_metadata("sample_skill")


def test_loads_skill_instructions(tmp_path: Path) -> None:
    skills_dir = tmp_path / "available"
    create_skill(skills_dir / "sample")
    manager = manager_for(tmp_path, skills_dir)
    manager.enable_skill("sample_skill")

    assert "Instructions only." in manager.load_instructions("sample_skill")


def test_disabled_skills_are_not_active_or_loadable_by_default(
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "available"
    create_skill(skills_dir / "sample")
    manager = manager_for(tmp_path, skills_dir)

    assert manager.list_skills(active_only=True) == []
    with pytest.raises(SkillError, match="disabled"):
        manager.load_instructions("sample_skill")
    assert manager.load_instructions("sample_skill", include_disabled=True)


def test_loads_all_four_internal_comms_markdown_examples(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "available" / "internal_comms", "internal_comms")
    examples = skill_dir / "examples"
    examples.mkdir()
    filenames = (
        "3p-updates.md",
        "company-newsletter.md",
        "faq-answers.md",
        "general-comms.md",
    )
    for filename in filenames:
        (examples / filename).write_text(f"# {filename}\nReference text.\n", encoding="utf-8")
    (skill_dir / "SKILL.md").write_text("# Main instructions", encoding="utf-8")
    (examples / "private.txt").write_text("Not Markdown.", encoding="utf-8")

    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("internal_comms")
    resources = manager.load_resources("internal_comms")

    assert tuple(resources) == tuple(f"examples/{filename}" for filename in filenames)
    assert all("Reference text." in resource for resource in resources.values())
    assert all("SKILL.md" not in name for name in resources)
    assert "private.txt" not in resources


def test_disabled_skill_resources_are_not_loadable_by_default(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    (skill_dir / "examples.md").write_text("Reference.", encoding="utf-8")
    manager = manager_for(tmp_path, skill_dir.parent)

    with pytest.raises(SkillError, match="disabled"):
        manager.load_resources("sample_skill")
    assert manager.load_resources("sample_skill", include_disabled=True) == {
        "examples.md": "Reference."
    }


def test_resource_loader_rejects_path_traversal_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    resources_dir = skill_dir / "resources"
    resources_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("sample_skill")

    with pytest.raises(SkillNotFoundError, match="Invalid skill id"):
        manager.load_resources("../outside")

    link = resources_dir / "escape.md"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        link.write_text("simulated link", encoding="utf-8")
        original_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda path: path == link or original_is_symlink(path),
        )
    with pytest.raises((SkillValidationError, SkillNotFoundError)):
        manager.load_resources("sample_skill")
    assert any("Symlinks are not allowed" in issue.message for issue in manager.discovery_issues)


def test_resource_loader_rejects_native_directory_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    resources_dir = skill_dir / "resources"
    resources_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "external.md").write_text(
        "External content must never be loaded.", encoding="utf-8"
    )
    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("sample_skill")
    link = resources_dir / "external"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Native directory symlink creation is unavailable.")
    external_file = link / "external.md"
    original_read_text = Path.read_text

    def reject_external_read(path: Path, *args: object, **kwargs: object) -> str:
        if path == external_file:
            pytest.fail("The external Markdown resource was read.")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", reject_external_read)

    with pytest.raises((SkillValidationError, SkillNotFoundError)):
        manager.load_resources("sample_skill")

    assert any("Symlinks are not allowed" in issue.message for issue in manager.discovery_issues)
    assert "External content must never be loaded." not in repr(
        manager.discovery_issues
    )


def test_resource_loader_rejects_simulated_directory_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    resources_dir = skill_dir / "resources"
    resources_dir.mkdir()
    external = tmp_path / "outside"
    external.mkdir()
    (external / "external.md").write_text(
        "External content must never be loaded.", encoding="utf-8"
    )
    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("sample_skill")
    simulated_link = resources_dir / "external"
    simulated_link.mkdir()
    (simulated_link / "external.md").write_text(
        "External content must never be loaded.", encoding="utf-8"
    )
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == simulated_link or original_is_symlink(path),
    )
    external_file = simulated_link / "external.md"
    original_read_text = Path.read_text

    def reject_external_read(path: Path, *args: object, **kwargs: object) -> str:
        if path == external_file:
            pytest.fail("The external Markdown resource was read.")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", reject_external_read)

    with pytest.raises((SkillValidationError, SkillNotFoundError)):
        manager.load_resources("sample_skill")

    assert any("Symlinks are not allowed" in issue.message for issue in manager.discovery_issues)
    assert "External content must never be loaded." not in repr(
        manager.discovery_issues
    )


def test_resource_loader_never_loads_directory_named_markdown(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    non_regular = skill_dir / "resources.md"
    non_regular.mkdir()
    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("sample_skill")

    resources = manager.load_resources("sample_skill")

    assert "resources.md" not in resources
    assert resources == {}


def test_resource_loader_enforces_per_resource_size_limit(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    (skill_dir / "large.md").write_text("x" * (64 * 1024 + 1), encoding="utf-8")
    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("sample_skill")

    with pytest.raises(SkillValidationError, match="exceeds"):
        manager.load_resources("sample_skill")


def test_resource_loader_enforces_resource_count_limit(tmp_path: Path) -> None:
    skill_dir = create_skill(tmp_path / "available" / "sample")
    for index in range(17):
        (skill_dir / f"resource-{index:02}.md").write_text("Reference.", encoding="utf-8")
    manager = manager_for(tmp_path, skill_dir.parent)
    manager.enable_skill("sample_skill")

    with pytest.raises(SkillValidationError, match="more than 16"):
        manager.load_resources("sample_skill")


def test_enable_disable_state_persists_across_manager_instances(
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "available"
    create_skill(skills_dir / "sample")
    manager = manager_for(tmp_path, skills_dir)
    manager.enable_skill("sample_skill")

    restarted = manager_for(tmp_path, skills_dir)
    assert restarted.get_skill_metadata("sample_skill").enabled is True
    assert restarted.list_skills(active_only=True)[0].id == "sample_skill"

    restarted.disable_skill("sample_skill")
    assert manager_for(tmp_path, skills_dir).get_skill_metadata("sample_skill").enabled is False


def test_permission_enable_requires_explicit_approval(tmp_path: Path) -> None:
    skills_dir = tmp_path / "available"
    create_skill(skills_dir / "sample", permissions='["system_info.read"]')
    manager = manager_for(tmp_path, skills_dir)

    with pytest.raises(SkillPermissionApprovalRequired):
        manager.enable_skill("sample_skill")
    assert manager.get_skill_metadata("sample_skill").enabled is False

    manager.enable_skill("sample_skill", approve_permissions=True)
    assert manager.get_skill_metadata("sample_skill").enabled is True


def test_rejects_unsupported_permission(tmp_path: Path) -> None:
    skill_dir = create_skill(
        tmp_path / "skill", permissions='["unrestricted.shell"]'
    )

    with pytest.raises(SkillValidationError, match="Unsupported permissions"):
        SkillManager.validate_skill(skill_dir)


def test_install_copies_skill_without_modifying_source(tmp_path: Path) -> None:
    source = create_skill(tmp_path / "source" / "sample")
    original_instructions = (source / "SKILL.md").read_text(encoding="utf-8")
    manager = SkillManager(tmp_path / "data")

    installed = manager.install_skill(source)

    assert installed.id == "sample_skill"
    assert installed.enabled is False
    assert source.is_dir()
    assert (source / "SKILL.md").read_text(encoding="utf-8") == original_instructions
    assert (tmp_path / "data" / "skills" / "sample_skill" / "SKILL.md").is_file()
    audit = (tmp_path / "data" / "skill_audit.jsonl").read_text(encoding="utf-8")
    assert json.loads(audit.splitlines()[-1])["action"] == "installed"


def test_rejects_duplicate_installation(tmp_path: Path) -> None:
    manager = SkillManager(tmp_path / "data")
    first = create_skill(tmp_path / "first")
    second = create_skill(tmp_path / "second")
    manager.install_skill(first)

    with pytest.raises(DuplicateSkillError):
        manager.install_skill(second)


def test_reinstallation_does_not_inherit_stale_enabled_state(
    tmp_path: Path,
) -> None:
    source = create_skill(tmp_path / "source")
    manager = SkillManager(tmp_path / "data")
    manager.install_skill(source)
    manager.enable_skill("sample_skill")
    shutil.rmtree(tmp_path / "data" / "skills" / "sample_skill")

    installed = manager.install_skill(source)

    assert installed.enabled is False
    assert manager.list_skills(active_only=True) == []


def test_rejects_skill_id_path_traversal(tmp_path: Path) -> None:
    manager = SkillManager(tmp_path / "data")

    with pytest.raises(SkillNotFoundError, match="Invalid skill id"):
        manager.get_skill_metadata("../outside")


def test_rejects_executable_content_without_running_it(tmp_path: Path) -> None:
    marker = tmp_path / "should-not-exist"
    skill_dir = create_skill(tmp_path / "skill")
    (skill_dir / "payload.py").write_text(
        f"from pathlib import Path; Path({str(marker)!r}).touch()\n",
        encoding="utf-8",
    )

    with pytest.raises(SkillValidationError, match="Executable content"):
        SkillManager(tmp_path / "data").install_skill(skill_dir)
    assert not marker.exists()


def test_rejects_symlink_escape_in_skill_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = create_skill(tmp_path / "skill")
    external = tmp_path / "outside.txt"
    external.write_text("outside", encoding="utf-8")
    link = skill_dir / "resources" / "outside.txt"
    link.parent.mkdir()
    try:
        link.symlink_to(external)
    except (OSError, NotImplementedError):
        link.write_text("simulated link", encoding="utf-8")
        original_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda path: path == link or original_is_symlink(path),
        )

    with pytest.raises(SkillValidationError, match="Symlinks are not allowed"):
        SkillManager.validate_skill(skill_dir)


def test_discovery_rejects_symlinked_skill_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = create_skill(tmp_path / "outside")
    available = tmp_path / "available"
    available.mkdir()
    link = available / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        link.mkdir()
        original_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda path: path == link or original_is_symlink(path),
        )
    manager = manager_for(tmp_path, available)

    assert manager.list_skills() == []
    assert any("symlinks are not allowed" in issue.message for issue in manager.discovery_issues)


def test_rejects_symlinked_skill_state_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    external_state = tmp_path / "external-state.json"
    external_state.write_text('{"enabled": {}}', encoding="utf-8")
    state_file = data_dir / "skill_state.json"
    try:
        state_file.symlink_to(external_state)
    except (OSError, NotImplementedError):
        state_file.write_text('{"enabled": {}}', encoding="utf-8")
        original_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda path: path == state_file or original_is_symlink(path),
        )

    with pytest.raises(SkillError, match="must not be a symlink"):
        SkillManager(data_dir)


def test_installation_rejects_symlinked_skills_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    skills_dir = data_dir / "skills"
    try:
        skills_dir.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        skills_dir.mkdir()
        original_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda path: path == skills_dir or original_is_symlink(path),
        )
    source = create_skill(tmp_path / "source")
    manager = SkillManager(data_dir)

    with pytest.raises(SkillError, match="must not be a symlink"):
        manager.install_skill(source)
    assert list(outside.iterdir()) == []
