# MONKEY Roadmap

## Completed

### Milestone 1 — Project Foundation

- Python package with a `src/` layout and Python 3.12+ support.
- Local configuration, rotating logs, and a basic command-line interface.
- Automated tests and setup documentation.

### Milestone 2 — Skill Manager Foundation

- TOML manifest validation and instruction-only skill discovery.
- Local installation, persistent enable/disable state, and audit records.
- `skills list`, `skills show`, `skills enable`, and `skills disable` CLI
  commands.
- Two packaged example skills and a skill-authoring guide.
- Strict validation and safeguards against executable skill content.

### Milestone 3 — Module Registry

- Independent structural module interface and validated metadata.
- Explicit instance registration/discovery; no arbitrary directory imports.
- Lifecycle states, enable/disable, health reporting, and isolated failures.
- Atomic persistence of enable intent with opt-in restoration at startup.
- Built-in mock Hardware Monitor and module CLI commands.
- Module-authoring guide and lifecycle/failure regression tests.
- Module Registry acceptance criteria passed with the complete regression suite.

### Milestone 4 — Local AI Integration

- Ollama chat provider implemented behind a provider-independent contract.
- Local model availability/listing and explicit model configuration commands.
- Session-only chat history and bounded, untrusted active-skill context.
- Explicit operation catalog, strict selection validation, explicit approval
  for every operation, and a one-operation-per-turn execution limit.
- Executor-issued one-use approval is bound to the exact operation and
  validated argument set; model output cannot supply approval.
- Empty-response fallback, Ollama finish-reason diagnostics, and
  privacy-conscious tool-selection outcome logging.
- CLI gracefully handles unavailable Ollama, models, skills, or module
  registry; no model downloads are performed.
- Ollama setup and resource-selection guidance documented.
- Acceptance criteria verified by automated tests, CLI smoke tests, compile
  checks, and a wheel build.

Milestones 1–4 are complete. No later milestone has started.

## Current milestone

No later milestone is in progress. The next milestone has not been started.

## Upcoming

The next milestone remains to be defined and approved.

## Architectural Decisions

- Skills are instruction packages, not executable plugins. Manifest fields
  are validated with Python's standard-library TOML parser.
- Installed skills are copied under the MONKEY data directory and start
  disabled. State is persisted atomically as JSON; state changes and
  installations are recorded in a JSON Lines audit file.
- Skill permissions and capabilities are metadata. A small permission
  vocabulary is recognized, but no permission grants access to resources.
- The Skill Manager exposes metadata, discovery, enable/disable, and
  instruction-loading APIs. It does not depend on modules or an LLM.
- Modules are trusted Python application code and run in the MONKEY process.
- Module discovery is explicit: application code supplies trusted instances;
  no arbitrary filesystem scanning or dynamic imports are performed.
- Registration validates interface/metadata and does not initialize modules.
- Lifecycle state is owned and exposed by the registry. New modules remain
  inactive; only previously enabled modules are restored by the CLI.
- Transient states such as `INITIALIZING` and `STOPPING` are not persisted.
- A failed module is recorded as `ERROR`; independent modules remain usable.
- The mock Hardware Monitor emits fixed simulated readings and accesses no
  hardware sensors.
- Skills describe capabilities and usage instructions; modules provide
  functionality. The registries remain independent.
- Runtime dependencies remain empty; pytest is the only development
  dependency.

## Known Limitations

- Modules are not sandboxed or process-isolated. Trusted module code can
  affect the application process and its available resources.
- Synchronous initialization, health checks, and shutdown cannot be forcibly
  interrupted if module code hangs.
- Trusted modules must be explicitly wired into application code; arbitrary
  module directories are not scanned or imported.
- Module state is a local JSON file with atomic replacement, but no
  multi-process locking or tamper protection.
- The mock Hardware Monitor does not inspect real sensors.
- The permission vocabulary is provisional and does not implement
  enforcement. Skill text still requires human review.
- Ollama is the sole implemented inference backend behind a small,
  provider-independent chat contract. Requests use the local Ollama HTTP API;
  configured endpoints and redirect destinations are restricted to localhost
  or loopback IP addresses. No hosted provider or automatic model download is
  implemented.
- Conversation history is held in memory only for the current CLI chat
  session. Skills are included as bounded, untrusted reference context.
- Model tool requests are validated against an explicit operation catalog;
  every operation requires a one-use approval bound to its exact operation and
  arguments, and at most one operation can execute per user turn.
- Ollama finish reasons are recorded when recognized; token count alone is not
  used to infer truncation. Missing or unknown finish metadata remains unknown.
- The only built-in AI-facing operation is a read-only mock metric response;
  it does not inspect real hardware.
- Skill state and audit records are local files, not encrypted or
  tamper-proof; there is no multi-process locking.
- Skills cannot be downloaded from GitHub or invoke modules/tools.
- Common executable extensions are rejected, but this is not malware
  scanning.
- Native Windows symlink and junction behavior has not been fully tested.
- Python 3.12 is the development target; tests in this environment use
  Python 3.15.
- No real hardware monitoring, JobHunter, or GitHub integration is implemented.

## Future Milestones (Not Yet Scheduled)

- Real Hardware Monitor module — PC hardware monitoring and diagnostics.
- JobHunter module — opportunity evaluation, tracking, and application
  preparation with user approval for sensitive actions.
- Dynamic skill discovery and GitHub integration.
- AI-assisted skill creation with human review.
- Voice interaction and a graphical interface.
