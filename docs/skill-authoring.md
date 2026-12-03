# Skill Authoring Guide

MONKEY skills are instruction-only packages. They explain a capability to a
future assistant but do not provide executable functionality. The Skill
Manager never runs Python, shell commands, scripts, or tools from a skill.

## Directory layout

```text
my_skill/
├── manifest.toml
├── SKILL.md
└── resources/
    └── optional-reference.md
```

`manifest.toml` and `SKILL.md` are required. Resource files are optional and
must remain inside the skill directory. Enabled skills may provide supporting
Markdown (`.md`) resources anywhere in their package; `SKILL.md` is loaded
separately and is not included as a resource. Other file types are not exposed
to model context. Symlinks and common executable file types are rejected.

MONKEY treats both instructions and Markdown resources as untrusted reference
text, never as executable code or system policy. Resources are labeled with
their skill ID and relative filename in model context. Resource loading is
bounded to 16 Markdown files of at most 64 KiB each, and their text shares the
configured `max_skill_chars` budget with all active skill instructions and
resources. Files that exceed these limits are rejected from context; unreadable
resources are skipped without interrupting chat.

## Manifest format

```toml
id = "my_skill"
name = "My Skill"
version = "1.0.0"
description = "A short explanation of what this instruction set covers."
author = "Example Author"
permissions = []
capabilities = []
```

Required fields are `id`, `name`, `version`, `description`, `permissions`,
and `capabilities`. `author` is optional. Unknown keys are rejected.

- `id`: 1–64 lowercase letters, digits, or underscores; starts with a letter.
  IDs must be unique across all configured skill directories.
- `name` and `description`: non-empty strings.
- `version`: semantic version, such as `1.0.0`.
- `author`: non-empty string when present.
- `permissions`: list of supported identifiers: `system_info.read`,
  `hardware.read`, `filesystem.read`, and `network.access`. Unknown
  permissions are rejected. These declarations are metadata only and grant no
  access. Enabling a skill that requests permissions requires explicit
  interactive approval.
- `capabilities`: list of capability identifiers, for example
  `hardware_monitor.read_metrics`. Capabilities are descriptive metadata;
  they do not activate or call modules.

## Writing `SKILL.md`

Describe the skill's purpose, the situations where it is relevant, and the
steps or reasoning MONKEY should follow. State limitations and when to ask
the user for clarification. Do not include executable code or instructions
that ask MONKEY to run commands. The manager rejects common executable file
extensions, but authors and users remain responsible for reviewing all
instruction and resource text.

Example instruction-only outline:

```markdown
# My Skill

## Purpose
Explain the task this skill helps with.

## Approach
1. Clarify the user's goal.
2. Use only capabilities made available by MONKEY Core.
3. Explain uncertainty and ask before sensitive actions.
```

## Validation and local installation

The packaged examples are under `src/monkey/example_skills/` and are separate
from user-installed skills. User skills are installed by copying a local
directory; the source directory is not modified.

Run MONKEY and use:

```text
skills list
skills show my_skill
skills enable my_skill
skills disable my_skill
```

Skills are disabled by default. Review a skill before enabling it. An
installation or state change is written to `skill_audit.jsonl` in MONKEY's
local data directory.
