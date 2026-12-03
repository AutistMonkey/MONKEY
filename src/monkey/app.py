"""MONKEY application lifecycle and command-line interface."""

import logging
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace

from monkey.ai_context import ContextBuilder
from monkey.ai_provider import ChatProvider
from monkey.config import AppConfig, load_config, save_config
from monkey.conversation import ConversationService
from monkey.logging_config import configure_logging
from monkey.module_registry import (
    ModuleLifecycleState,
    ModuleRegistry,
    ModuleRegistryError,
)
from monkey.modules import JobHunter, MockHardwareMonitor
from monkey.modules.jobhunter import (
    ProfileImportError,
    ProfileImportPreview,
)
from monkey.ollama_provider import OllamaProvider
from monkey.skill_manager import (
    SkillError,
    SkillManager,
    SkillPermissionApprovalRequired,
)
from monkey.tooling import (
    ToolCatalog,
    ToolExecutor,
    ToolSelection,
    ToolSelector,
    mock_hardware_operations,
)

_HELP = (
    "Commands: help, status, exit, "
    "skills list|show|enable|disable, modules list|show|enable|disable, "
    "jobhunter profile preview|import, "
    "chat, ollama status|models, model show|set <name>"
)


def run_cli(
    config: AppConfig,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    provider_factory: Callable[[AppConfig], ChatProvider] = OllamaProvider,
) -> int:
    """Run the minimal interactive shell and return its process exit code."""
    skill_manager: SkillManager | None = None
    module_registry: ModuleRegistry | None = None
    output_fn("MONKEY foundation ready. Type 'help' for available commands.")
    while True:
        try:
            raw_command = input_fn("monkey> ").strip()
            command = raw_command.lower()
        except EOFError:
            output_fn("")
            return 0
        except KeyboardInterrupt:
            output_fn("")
            return 0

        if command in {"exit", "quit"}:
            return 0
        if command == "help":
            output_fn(_HELP)
        elif command == "status":
            output_fn(f"MONKEY is running. Data directory: {config.data_dir}")
        elif command == "skills" or command.startswith("skills "):
            if skill_manager is None:
                try:
                    skill_manager = SkillManager(config.data_dir)
                except (SkillError, OSError) as error:
                    output_fn(f"Skill manager error: {error}")
                    continue
            _run_skill_command(command, skill_manager, input_fn, output_fn)
        elif command == "modules" or command.startswith("modules "):
            if module_registry is None:
                try:
                    module_registry = _create_module_registry(config)
                except (ModuleRegistryError, OSError) as error:
                    output_fn(f"Module registry error: {error}")
                    continue
            _run_module_command(command, module_registry, output_fn)
        elif command == "jobhunter" or command.startswith("jobhunter "):
            if module_registry is None:
                try:
                    module_registry = _create_module_registry(config)
                except (ModuleRegistryError, OSError) as error:
                    output_fn(f"Module registry error: {error}")
                    continue
            _run_jobhunter_command(
                command,
                module_registry,
                input_fn,
                output_fn,
            )
        elif command == "ollama status":
            try:
                provider = provider_factory(config)
                models = provider.list_models()
            except Exception as error:
                output_fn(f"Ollama unavailable: {error}")
            else:
                output_fn(f"Ollama is available at {config.ollama_base_url}.")
                output_fn(
                    f"Configured model: {config.ollama_model or 'not set'}"
                )
                output_fn(f"Installed models: {', '.join(models) or 'none'}")
        elif command == "ollama models":
            try:
                models = provider_factory(config).list_models()
            except Exception as error:
                output_fn(f"Could not list Ollama models: {error}")
            else:
                output_fn("\n".join(models) if models else "No models are installed.")
        elif command == "model show":
            output_fn(config.ollama_model or "No model configured.")
        elif command.startswith("model set "):
            model_name = raw_command[len("model set ") :].strip()
            if not model_name:
                output_fn("Usage: model set <installed_model_name>")
                continue
            config = replace(config, ollama_model=model_name)
            try:
                save_config(config)
            except OSError as error:
                output_fn(f"Could not save model configuration: {error}")
            else:
                output_fn(
                    f"Configured model '{model_name}'. MONKEY will not download it."
                )
        elif command == "chat":
            config, skill_manager, module_registry = _run_chat(
                config,
                skill_manager,
                module_registry,
                input_fn,
                output_fn,
                provider_factory,
            )
        elif command:
            output_fn(f"Unknown command: {command}. Type 'help' for commands.")


def _create_module_registry(config: AppConfig) -> ModuleRegistry:
    registry = ModuleRegistry(config.data_dir)
    registry.discover(
        [MockHardwareMonitor(), JobHunter(config.data_dir)]
    )
    registry.restore_enabled_modules()
    return registry


def _run_chat(
    config: AppConfig,
    skill_manager: SkillManager | None,
    module_registry: ModuleRegistry | None,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
    provider_factory: Callable[[AppConfig], ChatProvider],
) -> tuple[AppConfig, SkillManager | None, ModuleRegistry | None]:
    try:
        provider = provider_factory(config)
        models = provider.list_models()
    except Exception as error:
        output_fn(f"Chat unavailable: {error}")
        return config, skill_manager, module_registry
    if not provider.model:
        output_fn("Chat unavailable: no model configured. Use 'model set <name>'.")
        return config, skill_manager, module_registry
    if provider.model not in models:
        output_fn(
            f"Chat unavailable: model '{provider.model}' is not installed. "
            "Use 'ollama models'; MONKEY does not download models."
        )
        return config, skill_manager, module_registry

    if skill_manager is None:
        try:
            skill_manager = SkillManager(config.data_dir)
        except Exception as error:
            logging.getLogger("monkey.ai").exception("Skill context is unavailable")
            output_fn(f"Warning: skill context unavailable: {error}")
    if module_registry is None:
        try:
            module_registry = _create_module_registry(config)
        except Exception as error:
            logging.getLogger("monkey.ai").exception("Module context is unavailable")
            output_fn(f"Warning: module context unavailable: {error}")

    catalog = ToolCatalog(module_registry, mock_hardware_operations())
    selector = ToolSelector(catalog)

    def request_approval(selection: ToolSelection) -> bool:
        try:
            answer = input_fn(
                f"Approve operation?\n"
                f"  Module: {selection.operation.module_id}\n"
                f"  Operation: {selection.operation.operation}\n"
                f"  Description: {selection.operation.description}\n"
                f"  Arguments: {selection.arguments!r}\n"
                "Approve? [y/N] "
            )
        except (EOFError, KeyboardInterrupt):
            return False
        return answer.strip().lower() in {"y", "yes"}

    executor = ToolExecutor(catalog, request_approval)
    operation_descriptions = tuple(
        {
            "operation": operation.operation,
            "description": operation.description,
        }
        for operation in catalog.available()
    )
    context_builder = ContextBuilder(
        skill_manager,
        module_registry,
        operations=operation_descriptions,
        max_skill_chars=config.max_skill_context_chars,
    )
    conversation = ConversationService(
        provider,
        selector=selector,
        executor=executor,
    )
    output_fn(
        f"Chat started with {provider.model}. Use :clear to clear history "
        "or :back to return."
    )
    while True:
        try:
            user_text = input_fn("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            output_fn("")
            break
        if user_text.lower() in {":back", "back", "exit", "quit"}:
            break
        if user_text == ":clear":
            conversation.history.clear()
            output_fn("Conversation history cleared.")
            continue
        if not user_text:
            output_fn("Enter a message, or use :back to return.")
            continue

        context = context_builder.build()
        result = conversation.send(user_text, context)
        output_fn(f"MONKEY> {result.text}")

    return config, skill_manager, module_registry


def _run_skill_command(
    command: str,
    manager: SkillManager,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> None:
    parts = command.split()
    if len(parts) == 2 and parts[1] == "list":
        skills = manager.list_skills()
        if not skills:
            output_fn("No valid skills found.")
        for skill in skills:
            status = "enabled" if skill.enabled else "disabled"
            output_fn(f"{skill.id} - {skill.name} ({skill.version}) [{status}]")
        for issue in manager.discovery_issues:
            output_fn(f"Skipped {issue.path.name}: {issue.message}")
        return

    if len(parts) == 3 and parts[1] == "show":
        try:
            skill = manager.get_skill_metadata(parts[2])
            instructions = manager.load_instructions(parts[2], include_disabled=True)
        except SkillError as error:
            output_fn(f"Skill error: {error}")
            return
        output_fn(f"{skill.name} ({skill.id}) v{skill.version}")
        output_fn(f"Description: {skill.description}")
        output_fn(f"Author: {skill.author or 'Not specified'}")
        output_fn(f"Permissions: {', '.join(skill.permissions) or 'none'}")
        output_fn(f"Capabilities: {', '.join(skill.capabilities) or 'none'}")
        output_fn(f"Status: {'enabled' if skill.enabled else 'disabled'}")
        output_fn("Instructions:")
        output_fn(instructions)
        return

    if len(parts) == 3 and parts[1] in {"enable", "disable"}:
        skill_id = parts[2]
        try:
            if parts[1] == "disable":
                skill = manager.disable_skill(skill_id)
            else:
                try:
                    skill = manager.enable_skill(skill_id)
                except SkillPermissionApprovalRequired as approval:
                    output_fn(str(approval))
                    try:
                        answer = input_fn("Approve enabling this skill? [y/N] ")
                    except (EOFError, KeyboardInterrupt):
                        output_fn("Enable cancelled.")
                        return
                    if answer.strip().lower() not in {"y", "yes"}:
                        output_fn("Enable cancelled; skill remains disabled.")
                        return
                    skill = manager.enable_skill(
                        skill_id, approve_permissions=True
                    )
        except SkillError as error:
            output_fn(f"Skill error: {error}")
            return
        status = "enabled" if skill.enabled else "disabled"
        output_fn(f"Skill '{skill.id}' is now {status}.")
        return

    output_fn(
        "Usage: skills list | skills show <skill_id> | "
        "skills enable <skill_id> | skills disable <skill_id>"
    )


def _run_module_command(
    command: str,
    registry: ModuleRegistry,
    output_fn: Callable[[str], None],
) -> None:
    parts = command.split()
    if len(parts) == 2 and parts[1] == "list":
        modules = registry.list_modules()
        if not modules:
            output_fn("No modules are registered.")
        for module in modules:
            metadata = module.metadata
            output_fn(
                f"{metadata.module_id} - {metadata.name} "
                f"({metadata.version}) [{module.state.value}]"
            )
        for issue in registry.discovery_issues:
            output_fn(f"Skipped {issue.module}: {issue.message}")
        return

    if len(parts) == 3 and parts[1] == "show":
        try:
            status = registry.get_status(parts[2])
        except ModuleRegistryError as error:
            output_fn(f"Module error: {error}")
            return
        metadata = status.metadata
        output_fn(f"{metadata.name} ({metadata.module_id}) v{metadata.version}")
        output_fn(f"Description: {metadata.description}")
        output_fn(f"Capabilities: {', '.join(metadata.capabilities) or 'none'}")
        output_fn(f"Lifecycle: {status.state.value}")
        if status.health is not None:
            output_fn(f"Health: {'healthy' if status.health.healthy else 'unhealthy'}")
            output_fn(status.health.message)
        if status.error:
            output_fn(f"Error: {status.error}")
        return

    if len(parts) == 3 and parts[1] in {"enable", "disable"}:
        try:
            if parts[1] == "enable":
                status = registry.enable_module(parts[2])
            else:
                status = registry.disable_module(parts[2])
        except ModuleRegistryError as error:
            output_fn(f"Module error: {error}")
            return
        if status.state is ModuleLifecycleState.ERROR:
            output_fn(f"Module '{parts[2]}' failed: {status.error}")
        else:
            output_fn(
                f"Module '{parts[2]}' is {status.state.value.lower()}."
            )
        return

    output_fn(
        "Usage: modules list | modules show <module_id> | "
        "modules enable <module_id> | modules disable <module_id>"
    )


def _run_jobhunter_command(
    command: str,
    registry: ModuleRegistry,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> None:
    parts = command.split()
    if parts != ["jobhunter", "profile", "preview"] and parts != [
        "jobhunter",
        "profile",
        "import",
    ]:
        output_fn(
            "Usage: jobhunter profile preview | jobhunter profile import"
        )
        return

    try:
        status = registry.get_status("jobhunter", check_health=False)
    except ModuleRegistryError as error:
        output_fn(f"JobHunter error: {error}")
        return
    if status.state is not ModuleLifecycleState.ACTIVE:
        output_fn(
            "JobHunter is inactive. Run 'modules enable jobhunter' first."
        )
        return

    module = registry.get_module("jobhunter")
    if not isinstance(module, JobHunter):
        output_fn("JobHunter error: the registered module has an invalid type.")
        return

    try:
        preview = module.preview_profile_import()
    except (
        ProfileImportError,
        OSError,
        UnicodeError,
        ValueError,
        sqlite3.Error,
    ) as error:
        output_fn(f"Profile preview failed: {_safe_cli_text(str(error))}")
        return

    _display_profile_import_preview(preview, output_fn)
    if parts[2] == "preview":
        return
    if preview.unchanged:
        return

    try:
        answer = input_fn(
            "Import this profile snapshot into the local database? [y/N] "
        )
    except (EOFError, KeyboardInterrupt):
        output_fn("Profile import cancelled; the database was not changed.")
        return
    if answer.strip().lower() not in {"y", "yes"}:
        output_fn("Profile import cancelled; the database was not changed.")
        return

    try:
        result = module.commit_profile_import(preview, confirmed=True)
    except (
        ProfileImportError,
        OSError,
        UnicodeError,
        ValueError,
        sqlite3.Error,
    ) as error:
        output_fn(f"Profile import failed: {_safe_cli_text(str(error))}")
        return
    if result is None:
        output_fn("No database changes were needed.")
    elif result.reactivated:
        output_fn(f"Previously imported profile version {result.import_id} restored.")
    else:
        output_fn(f"Profile imported as version {result.import_id}.")


def _display_profile_import_preview(
    preview: ProfileImportPreview,
    output_fn: Callable[[str], None],
) -> None:
    output_fn("Candidate profile import preview")
    output_fn(f"SHA-256: {preview.content_hash}")
    if preview.unchanged:
        output_fn("No changes: this exact profile version is already active.")
        return

    added = [change for change in preview.changes if change.kind == "added"]
    changed = [change for change in preview.changes if change.kind == "changed"]
    removed = [change for change in preview.changes if change.kind == "removed"]
    output_fn(
        f"Structured facts: {len(added)} added, {len(changed)} changed, "
        f"{len(removed)} removed."
    )
    for change in added:
        output_fn(f"+ {change.key}: {change.current!r}")
    for change in changed:
        output_fn(
            f"~ {change.key}: {change.previous!r} -> {change.current!r}"
        )
    for change in removed:
        output_fn(f"- {change.key}: {change.previous!r}")

    if preview.source_section_changes:
        output_fn(
            "Markdown sections whose source text changes "
            "(the complete source is retained):"
        )
        for change in preview.source_section_changes:
            output_fn(f"- {change.kind}: {change.key}")
    if preview.unsupported_sections:
        output_fn("Unsupported sections will be retained verbatim:")
        for heading in preview.unsupported_sections:
            output_fn(f"- {_safe_cli_text(heading)}")
    if preview.warnings:
        output_fn("Parser warnings:")
        for warning in preview.warnings:
            output_fn(f"- {_safe_cli_text(warning)}")
    output_fn(
        "The original Markdown is stored as an import snapshot; it is not "
        "executed or used as model instructions."
    )


def _safe_cli_text(value: str) -> str:
    """Escape terminal control characters in user-authored profile text."""
    return "".join(
        character
        if character.isprintable()
        else f"\\u{ord(character):04x}"
        for character in value
    )


def main() -> int:
    """Initialize configuration and logging, then start the CLI."""
    try:
        config = load_config()
        logger = configure_logging(config)
    except (OSError, ValueError) as error:
        print(f"MONKEY could not start: {error}", file=sys.stderr)
        return 1

    logger.info("MONKEY started")
    try:
        return run_cli(config)
    finally:
        logger.info("MONKEY stopped")
