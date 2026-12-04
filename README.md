# MONKEY

MONKEY is a modular, local-first personal AI assistant built in independently
testable milestones. The foundation includes local configuration and logging.
Milestone 2 adds an instruction-only Skill Manager; Milestone 3 adds an
independent Module Registry.

## Architecture

The `src/` package separates application startup (`app.py`), configuration
(`config.py`), logging (`logging_config.py`), skill management
(`skill_manager.py`), and functional module registration
(`module_registry.py`). Local model integration is separated into the provider
contract, Ollama adapter, context builder, conversation service, and constrained
tool catalog. Configuration, logs, skill/module state, audit records, and
installed skills live in a per-user local application-data directory.
`MONKEY_HOME` can override that location for development or tests.

No runtime third-party dependencies are required. Configuration uses TOML,
registry state uses JSON, and JobHunter uses SQLite through Python's standard
library. Skills contain a
`manifest.toml` and `SKILL.md`; MONKEY validates and displays their
instructions, but does not execute skill code or commands. Example skills
ship separately from user-installed skills under
`src/monkey/example_skills/`.

## Local AI chat

Milestone 4 adds Ollama as the only implemented inference backend, behind a
small provider-independent interface so another local provider can be added
later. Install and start Ollama separately, then see the
[Ollama setup guide](docs/ollama.md). The configured endpoint and redirect
destinations are restricted to localhost or loopback IP addresses. MONKEY does
not download models or send prompts to a hosted API. Chat history is held in
memory for the current CLI session only.

## Requirements and setup

- Python 3.12 or newer (Python 3.12 is the development target)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Run MONKEY with either command:

```powershell
python -m monkey
monkey
```

The CLI supports `help`, `status`, `exit`, and `quit`, along with:

```text
skills list
skills show <skill_id>
skills enable <skill_id>
skills disable <skill_id>
modules list
modules show <module_id>
modules enable <module_id>
modules disable <module_id>
jobhunter profile preview
jobhunter profile import
chat
ollama status
ollama models
model show
model set <installed_model_name>
```

The model can propose only explicitly catalogued operations attached to active
modules. MONKEY validates the operation and its arguments, requires explicit
interactive approval for every operation (including read-only operations), and
executes at most one operation per user turn. The executor enforces a one-use
approval bound to the exact operation and arguments; a model cannot approve its
own request. Currently, only the mock Hardware Monitor's simulated metrics
operation is exposed; it does not read hardware.

## Configuration and local data

MONKEY reads `config.toml` from its data directory. Ollama and context settings
can be configured there:

```toml
log_level = "INFO"

[ollama]
base_url = "http://127.0.0.1:11434"
model = ""
request_timeout = 30.0
think = false

[generation]
temperature = 0.2
num_ctx = 4096
num_predict = 256

[context]
max_skill_chars = 12000
```

By default, MONKEY uses `%LOCALAPPDATA%\MONKEY` on Windows, the application
support directory on macOS, or `$XDG_DATA_HOME/monkey` (falling back to
`~/.local/share/monkey`) on Linux. Logs are written to `logs/monkey.log` with
rotation. Installed skills live in `skills/`; their enabled state is persisted
in `skill_state.json`, and installations/state changes are recorded in
`skill_audit.jsonl`. Module enable intent is stored in `module_state.json`.
Previously enabled modules are restored at CLI module startup; new modules
remain inactive until explicitly enabled.

If `generation.num_predict` is not configured, MONKEY limits Ollama responses
to 256 generated tokens. Successful inference logs Ollama timing, token-count,
and completion-reason diagnostics; prompts, conversation history, skills, and
responses are not logged by these diagnostics.
Empty or whitespace-only model responses are shown as a visible fallback and
are not automatically retried. Ollama finish reasons and privacy-conscious
tool-selection outcome categories are logged without response content.
Ollama thinking output defaults to disabled with `ollama.think = false`; when
enabled, MONKEY discards the private thinking text and uses only the response
content. It logs thinking-field presence and character count only. Rejected or
unavailable tool approval cancels the operation without executing it or
requesting a model follow-up.

Do not put credentials or secrets in the configuration file. Future secret
management will be designed separately rather than storing credentials in
plain text.

## Skills

See the [skill-authoring guide](docs/skill-authoring.md) for the manifest
schema, supported permission metadata, validation rules, and local
installation. Skills are disabled by default. Enabling one that requests
permissions requires interactive approval. Permission and capability
declarations are metadata only; they grant no access to system resources.

The Skill Manager rejects unsupported permission identifiers, unknown
manifest fields, unsafe symlinks, and common executable files. It loads
`SKILL.md` and bounded Markdown resources within the skill's own directory.
Instructions and resources are passed as untrusted reference context; neither
is executed or treated as system policy. Resource content shares the configured
skill-context character budget. These checks do not make imported text
trustworthy; review skills before enabling them.

## Modules

Modules provide functional capabilities; skills provide instructions about
when and how a capability should be used. The two systems are independent:
the Module Registry does not depend on the Skill Manager.

Modules are trusted Python application code running in the MONKEY process.
The registry accepts explicitly supplied instances and validates their
metadata/interface; it does not scan directories, import third-party Python
files, download modules, or provide process isolation. Registration is
separate from initialization and activation. Built-in modules are wired
explicitly by the CLI. The example Mock Hardware Monitor returns fixed
simulated metrics and reads no sensors.

JobHunter is registered explicitly but remains inactive until enabled. Its
module-owned SQLite database is initialized only when enabled. Use
`jobhunter profile preview` to review a deterministic import from the fixed
`jobhunter/candidate_profile.md` file, then `jobhunter profile import` to
review and explicitly confirm it. Imports are versioned, preserve the full
Markdown source, and do not call the model. A local job repository foundation
supports validated job records through `jobhunter jobs add|list|search|show|update`
when the module is active. The AI tool catalog also exposes approved
`jobhunter.add_job`, `list_jobs`, `get_job`, and `update_job` operations with
their argument schemas; tool calls require explicit approval. Use `none` as an
explicit optional-field clear value with `jobhunter jobs update`; full
descriptions are shown by the job commands. Job discovery, evaluation, and
application-management operations are not implemented yet.

See the [module-authoring guide](docs/module-authoring.md) for the interface,
lifecycle states, and explicit registration pattern. The registry persists
enable intent atomically. On startup, the CLI restores only modules that
were previously enabled; transient lifecycle states are not persisted.

The current scope does not include GitHub skill downloads, persistent
conversation history, arbitrary tool execution, real hardware monitoring,
JobHunter AI operations, job discovery, or application workflows.

See [ROADMAP.md](ROADMAP.md) for milestone status and known limitations.

## Tests

```powershell
python -m pytest
```

Tests cover foundation behavior, skill validation/discovery/state/installation,
module registration/lifecycle/persistence, provider HTTP behavior, bounded
context, constrained tool calls, session conversation behavior, and CLI
commands.
