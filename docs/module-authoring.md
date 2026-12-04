# Module Authoring Guide

MONKEY modules provide functionality. Skills are separate instruction
packages that describe when and how such functionality should be used. The
Module Registry has no dependency on the Skill Manager.

## Trust boundary

A module is executable Python code running in the MONKEY process. It is
trusted application code, not an untrusted package. The registry validates
metadata and method availability; this does **not** make arbitrary Python
safe. There is no process isolation, sandboxing, dynamic plugin import,
GitHub download, or arbitrary-directory discovery. Review and test module
code before explicitly wiring it into the application.

The current CLI explicitly registers the built-in Mock Hardware Monitor and
JobHunter. Neither is activated unless its persisted enable intent is true.
To integrate another trusted module, import it from a controlled application
location and pass its instance to `ModuleRegistry.discover()` or
`ModuleRegistry.register()`. These methods do not import files.

## Module interface

A module must expose:

```python
module_id: str
name: str
version: str
description: str
capabilities: tuple[str, ...]

def initialize(self) -> None: ...
def shutdown(self) -> None: ...
def health_check(self) -> ModuleHealth: ...
```

`ModuleHealth` is provided by `monkey.module_registry` and contains `healthy`,
`message`, and optional simple details. Metadata rules:

- `module_id`: 1–64 lowercase letters, digits, or underscores, starting with
  a letter; IDs must be unique.
- `name` and `description`: non-empty strings.
- `version`: semantic version, such as `1.0.0`.
- `capabilities`: a list or tuple of unique capability identifiers such as
  `hardware_monitor.read_metrics`.

The `Module` protocol documents the interface. A module does not need to
subclass it, but must satisfy it structurally.

## Lifecycle

The registry owns lifecycle state; module implementations should not report
themselves active outside this registry lifecycle:

```text
DISCOVERED -> INITIALIZING -> ACTIVE -> STOPPING -> DISABLED
                  |                         |
                  v                         v
                ERROR <-------------------- ERROR

DISCOVERED -> DISABLED
DISABLED -> INITIALIZING
ERROR -> INITIALIZING (when cleanup is not pending)
ERROR -> STOPPING -> DISABLED (retry failed cleanup)
```

Registration and discovery validate and record a module but never activate
it. `enable_module()` initializes the module; an initialization failure
records `ERROR` and attempts cleanup. `disable_module()` shuts down an
active module. Repeated enable/disable calls are idempotent where safe.
Shutdown errors stay in `ERROR` with cleanup pending, and a later disable
can retry cleanup. Initialization and shutdown run in the MONKEY process;
they are not forcibly interrupted or isolated.

## Registry example

```python
from pathlib import Path

from monkey.module_registry import ModuleRegistry
from monkey.modules import MockHardwareMonitor

registry = ModuleRegistry(Path("path/to/local/data"))
registry.discover([MockHardwareMonitor()])
status = registry.enable_module("mock_hardware_monitor")
if status.state.value == "ACTIVE":
    module = registry.get_module("mock_hardware_monitor")
    metrics = module.read_mock_metrics()
registry.disable_module("mock_hardware_monitor")
```

In the application, use MONKEY's configured data directory instead of a
hard-coded path. Tests should use `tmp_path`.

## Discovery and persistence

Discovery receives explicit trusted module instances. The registry does not
search a filesystem or import dynamically discovered Python files. Bad
instances are reported in `discovery_issues`; valid modules remain registered
even if another candidate is invalid or duplicated.

Enable intent is stored in `module_state.json` using an atomic JSON
replacement. Discovery itself does not initialize modules. The CLI calls
`restore_enabled_modules()` after explicit built-in registration, so only
modules previously enabled by the user are restored. Runtime states such as
`INITIALIZING` and `STOPPING` are never persisted.

The Mock Hardware Monitor is an integration fixture. It returns fixed
simulated values and must not be used as evidence about actual hardware.

## JobHunter foundation

JobHunter is a trusted built-in module registered explicitly by the
application. It remains inactive until enabled through the module lifecycle.
On initialization it creates a module-owned `jobhunter/` directory beneath
MONKEY's configured data directory, preserves or creates
`candidate_profile.md`, and initializes `jobhunter.sqlite3`.

The profile template is editable Markdown for the user's own notes. MONKEY
does not execute it or treat it as instructions. The SQLite database has a
versioned schema with foreign-key enforcement for profile imports and
structured candidate facts, jobs, applications, application events, and job
assessments. Profile facts are kept separate from job assessments.

Once JobHunter is enabled, `jobhunter profile preview` parses only the
predefined `candidate_profile.md` file and shows a deterministic diff.
`jobhunter profile import` presents that preview and requires an explicit
yes/no confirmation before a transaction commits. The importer hashes and
rechecks the source so a changed file or concurrent profile-version update
cannot silently replace the previewed data. Identical active content is a
no-op; changed content creates a new version while retaining previous
snapshots. The complete Markdown source is stored with each version, including
sections not mapped to structured columns. Parsing never executes Markdown,
uses no model calls, and accepts no caller-supplied path.

The parser supports both the starter headings and the numbered installed
profile headings. Personal information uses recognized labeled fields;
education, experience, and projects use third-level headings with labeled
details; skills use third-level category headings and bullet lists. Language,
role, location, authorization, availability, application preference, and
confirmation sections support their documented labels and bullets. Unknown
sections remain in the source snapshot, and content inside fenced code blocks
is preserved but not parsed as structured facts.

Schema version 3 migrates version 1 and version 2 databases transactionally.
The version 2 migration adds optional education qualification and field-of-study
columns without changing existing rows. Existing
`profile_skills` rows are retained as legacy rows without an import version or
inferred category. This milestone does not discover jobs or evaluate
candidates.

The local job repository provides validated add, get, list/search, and update
methods over the existing `jobs` table. When JobHunter is active, the CLI
exposes these methods through `jobhunter jobs add`, `list`, `search`, `show`,
and `update`. The AI tool catalog exposes `jobhunter.add_job`,
`jobhunter.list_jobs`, `jobhunter.get_job`, and `jobhunter.update_job` only
while the module is active. Their complete argument JSON Schemas are included
in model context, while the repository remains responsible for field
validation and persistence. Every tool call requires explicit user approval;
the existing one-operation and tool-result size limits still apply.

Add/update CLI values can be quoted with shell-style quotes. List/search accept
`--source`, `--country`, `--limit`, and `--offset`; search takes the query text
after `search`. `show` and `update` take the numeric job ID. Use
`--description "..."` to provide a description; displayed records include the
complete description.

For example:

```text
jobhunter jobs add --title "Data Engineer" --employer "Example Corp" --description "Build data pipelines."
jobhunter jobs search Python --country France
jobhunter jobs update 1 --deadline none --description none
```

In `update`, the literal value `none` clears an optional field. Omitting a
field leaves it unchanged. URL matching normalizes host/scheme case, default
ports, trailing slashes, and recognized tracking parameters such as `utm_*`
and click IDs. Other query parameters and fragments remain significant, and
the originally supplied URL and description are preserved.

Updates use high-resolution UTC timestamps. For optional fields, pass `None`
to `update_job()` to clear the stored value. Empty values are not interpreted
as a clear request; an empty description is retained as an empty description.
Non-text legacy URL values are left unchanged in SQLite, omitted as URLs when
returned, and ignored during URL matching.
