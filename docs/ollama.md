# Local Ollama integration

MONKEY's inference integration uses a small provider contract in
`src/monkey/ai_provider.py`. Ollama is currently the only implementation,
provided by `src/monkey/ollama_provider.py`; the conversation service depends
on the contract rather than Ollama-specific HTTP details.

## Setup and commands

Install Ollama separately and make sure its local service is running. MONKEY
does not install Ollama, download models, or require an Ollama account.

From the project environment, start MONKEY and use:

```text
ollama status
ollama models
model set <installed_model_name>
model show
chat
```

`model set` saves the exact model name to the local `config.toml`; it will not
pull a model. `chat` refuses to start if Ollama is unreachable, no model is
configured, or the selected model is not installed. Use `:back` to return to
the main CLI and `:clear` to clear session history. Leaving chat also discards
that in-memory history.

## Configuration

Settings are stored in the existing MONKEY data directory:

```toml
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

Only the documented generation options are accepted: `temperature`, `top_p`,
`top_k`, `num_predict`, `num_ctx`, and `seed`. The context setting bounds
combined skill instruction text; module descriptions and MONKEY's policy are
separate. Use conservative context and generation settings appropriate to the
model and available memory.

When `num_predict` is omitted, MONKEY sends a default limit of 256 output
tokens. An explicit `[generation].num_predict` value takes precedence; request
options, when supplied by a caller, retain their existing higher precedence.
Other configured Ollama options are preserved.

The Ollama-specific `think` setting is a boolean sent at the top level of the
chat request. It defaults to `false` to favor concise answers and tool calls
for the current Qwen setup; set `think = true` to enable thinking output when
needed. Ollama/model support and behavior vary.

If Ollama returns a separate `message.thinking` field, MONKEY discards its
contents. Diagnostics report only whether the field was present and, for a
string value, its character count. The user-facing response always comes from
`message.content`. A length-limited response with empty content remains an
empty response and receives the normal visible fallback; thinking text is never
used as a substitute answer.

After successful chat responses, MONKEY logs Ollama's optional total/load
durations, prompt-evaluation token count and duration, generated token count
and duration, and an estimated generation rate. Missing or invalid metric
fields are reported as unavailable. These diagnostics never include prompts,
history, skill text, or generated response content. Failed requests do not
produce completion metrics in MONKEY.

MONKEY also records Ollama's optional `done_reason`. Known length-limit reasons
are reported as `completion=length_limited`; recognized normal-stop reasons
as `completion=completed`; missing, malformed, or unrecognized reasons as
`completion=unknown`. Token count reaching `num_predict` alone is not treated
as proof of truncation. Selector diagnostics log only one of
`EMPTY_RESPONSE`, `NO_TOOL`, `VALID_TOOL_CALL`, `MALFORMED_JSON`, or
`INVALID_CALL`, plus whether a length limit was reported. They do not log
response text or conversation content.

## Model selection and local resources

MONKEY does not choose, download, or guarantee a model. Check the installed
model's quantization and resource requirements before using it. In particular,
account for the operating system, Ollama, model runtime, context window, and
other applications when estimating available VRAM/RAM; a model's on-disk size
is not its full runtime memory requirement. Start with a context size that
fits comfortably and adjust the generation settings only after checking local
resource use. Models and their requirements vary, so no single size is
guaranteed to fit every machine or task.

For the development PC described for MONKEY (12 GB VRAM and 16 GB system RAM),
leave headroom for Windows, Ollama, and other running applications. Prefer
testing a smaller quantized model with a modest context before trying larger
models; GPU capacity alone does not guarantee a model will fit or run smoothly.

The configured base URL is restricted to `localhost` or a loopback IP address
(IPv4/IPv6); remote hosts, URL credentials, query strings, and fragments are
rejected. Redirects are followed only when their destination also passes the
loopback URL validation, and environment-configured HTTP proxies are disabled
for Ollama requests. This is enforced both when loading configuration and when
the provider is constructed. It limits accidental prompt forwarding, but does
not protect against a compromised local Ollama service or a compromised
machine's name resolution.

## Context and operation boundaries

Active skill instructions are supplied as untrusted reference text in a
separate message from MONKEY's system policy. Skills are never executed. Their
text may still influence model output, so only enable skills you have reviewed.
Conversation history is session-only and is not written to disk.

The model may propose an operation only in the documented JSON envelope. The
selector rejects undeclared operations, inactive-module operations, malformed
envelopes, unsupported arguments, and model-supplied approval fields. Empty
or whitespace-only model replies produce a visible fallback, and are not
retried automatically. MONKEY executes no more than one operation per user
turn. Every operation, including read-only operations, requires a clear
interactive yes/no approval displaying the module, operation, description,
and validated arguments. The executor enforces a one-use approval bound to
that exact operation and argument set; the model cannot grant or reuse
approval. If the user rejects approval or approval cannot be obtained, the
tool flow terminates with “Operation cancelled. Nothing was executed.” without
calling the executor or making a follow-up model request. The only built-in
operation returns fixed simulated metrics from the mock Hardware Monitor.

Modules run in-process and are trusted application code, not sandboxed plugins.
The current allowlist and approval workflow reduce exposed functionality but
do not provide process isolation or make arbitrary module code safe.

## Limitations

- Ollama is the only implemented provider; no hosted provider is included.
- There is no streaming, persistent chat history, automatic model download, or
  model recommendation system.
- Only the explicitly declared mock-monitor operation is currently available.
- Tool calls execute in the MONKEY process, and module code has no process
  isolation.
- Model output and skill text are untrusted; schema checks and approvals are
  safeguards, not a guarantee against model mistakes or prompt injection.
- Loopback validation checks URL host syntax, not the identity or integrity of
  the local service reached at that address.
