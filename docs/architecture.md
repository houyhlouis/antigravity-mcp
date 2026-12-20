# Architecture

**English** · [简体中文](architecture.zh-CN.md)

[Back to README](../README.md)

## Components

```text
MCP client (e.g. Claude Code)
    │  MCP JSON-RPC over stdin/stdout
    ▼
server.py serve            ── mcp.py, tools.py: handshake, tool schemas, validation, human review forms
    │  one JSON request per connection over a private Unix socket / Windows named pipe
    ▼
background broker          ── broker.py, ipc.py: lifecycle, identity, local transport
    │                         service.py, lifecycle.py, events.py, authority.py: tasks, turns, approvals
    │                         store.py: SQLite tasks, turns, requests, operation keys, event journal
    │  ACP (JSON-RPC 2.0) over the child's stdin/stdout, one process per task
    ▼
agy acp                    ── Antigravity CLI: your sign-in, models, permission engine, sandbox, tools
    │
    ▼
your project / Google's model service
```

Headless tasks (`engine: "headless"`) replace the long-running `agy acp` process with one `agy` print-mode process per turn (`--input-format stream-json --output-format stream-json`).

| Module | Responsibility |
|---|---|
| `cli.py` | Command line: `serve`, `start`, `stop`, `status`, `doctor`, `review`, `call`, `worktree`, `--version` |
| `mcp.py`, `mcp_frames.py` | MCP stdio negotiation, request IDs, batch replies and cancellation of long polls |
| `tools.py`, `catalog_guidance.py` | Catalog assembly, initialization instructions, tool descriptions, argument checks and result encoding |
| `tool_inputs.py`, `tool_outputs.py` | Shared input rules for discovery and dispatch, plus version 1 success and error schemas |
| `review_forms.py`, `invocation.py` | Adapting client forms, validating replies and quoting operator commands for the active installation |
| `broker.py`, `ipc.py`, `dispatch.py` | Broker lifecycle, identity, private local transport and delivery uncertainty |
| `service.py` | Task operations: admission, folder reservations, live-session limit, idle close, controls, recovery, event polling |
| `lifecycle.py` | Task and turn states and their transitions, stop-reason mapping, reservations |
| `engine_acp.py`, `acp.py` | One ACP session per task: `initialize`, `session/new`/`resume`/`load`/`close`, prompts, steering, cancel, settings; ordered JSON-RPC with bounded frames |
| `acp_settings.py` | Validating settings, saving per-field receipts and checking the permission mode before dispatch |
| `headless.py`, `engine_headless.py` | Headless arguments, stream parser, conversation identity, outcome mapping and interrupts |
| `history.py` | Matching replayed text to the prepared input, conversation, native IDs and turn order |
| `events.py` | Turning ACP updates and headless steps into journal events, coalescing text and deriving edits, commands, plans, subagents and background activity |
| `event_views.py` | Paging the journal, task snapshots and pending request summaries independently |
| `authority.py`, `schema.py` | Who may answer a request, validation of permission choices and question answers, review forms |
| `agy_cli.py`, `native_queries.py` | Checking the executable and engine versions and caching read-only queries (`agy models`, `agy agents`, `/usage`, `/credits`, `/model`, `/effort`, `/skills`) |
| `workspace_ops.py`, `worktrees.py`, `observed_diff.py` | Guarding repository operations, producing handoff patches and distinguishing Git comparisons from recorded edits |
| `checkout_cleanup.py` | Matching private checkout receipts to pending worktree removals in SQLite |
| `store.py` | SQLite persistence (WAL, current schema version 6, transactional migrations) and content-addressed artifacts |
| `artifact_pages.py` | [Verifying artifact pages](#artifact-verification) and mapping character offsets to file blocks |
| `deferred_files.py`, `retention.py` | Retrying private file operations and minimizing saved results when a task is forgotten |
| `config.py`, `contract.py` | Settings file, broker fingerprint, supported MCP/ACP/agy versions |
| `security.py`, `platforms.py`, `windows.py` | Paths, private files, redaction; OS-specific locking, processes, peer checks and named pipes |
| `diagnostics.py` | The checks behind `doctor` |

## Tool discovery and validation

The adapter advertises 23 tools with `listChanged: false`. [Input schemas](tools.md#annotations-and-input-schemas) keep the properties flat for clients that simplify alternatives. The adapter and broker apply the same selector and action rules as `tools/list`. Runtime checks also enforce alias agreement, UTF-8 byte limits, native offers and session identity.

Starting with MCP `2025-06-18`, each output schema requires the fields of a matching success variant or a structured error. The schema accepts additional fields, including diagnostics. All revisions keep the same JSON text envelope.

For `agy_agents`, `agy_skills` and the `list` action of `agy_sessions`, `workspace_ops.py` validates the folder or resolves an existing project ID without registering paths or merging aliases. A native query can still run and update a cache. [Explicit selection, creation, start and import](tools.md#discovering-a-folder) can register folders.

## Lifecycle

- The MCP client starts the stdio adapter with `serve`. The handshake and `tools/list` work without starting anything else.
- The adapter accepts incoming JSON-RPC batches only after negotiating MCP `2025-03-26`. It checks each item, returns replies together with their request IDs and sends no reply to a notification-only batch. Empty arrays and batches on other revisions return `-32600`. The adapter sends its own requests individually. Tool results use JSON text on all four revisions and add `structuredContent` from `2025-06-18` onward.
- The first tool call starts the broker or connects to the running one. A startup lock prevents two brokers on the same endpoint. The broker runs detached and survives the client.
- `agy_start` starts one `agy acp` process for the task, in the task's folder, with only documented flags (`--add-dir`, `--agent`, `--sandbox`, `--disable-telemetry`). The process stays open between turns, because the Antigravity agent may keep working after a turn ended (timers, subagents).
- On macOS and Linux each `agy` process runs in its own POSIX process group. Windows uses a verified named Job Object when possible, then an unnamed job or `taskkill` against a live owned root. The broker records process creation identity when available to guard against PID reuse.
- Explicit `agy_close`, idle eviction after `idle_close_minutes`, LRU eviction and `server.py stop` all attempt local cleanup. ACP tries `session/close` only when advertised. Local cleanup can succeed without native acknowledgement. Both engines check for surviving owned processes, even after clean headless EOF.
- Unconfirmed cleanup can leave the task `uncertain` and retain its live-session slot. The Boolean `process.cleanup_pending` is then `true`. The [folder claims](tools.md#folder-reservations) can include both `cleanup` and `recovery`. If a Windows root exits without a verifiable job identity, cleanup may remain unresolved after inspection and retry.
- `server.py stop` waits for the broker to exit. Intentional cancellation of a running turn normally leaves the task `interrupted` with `turn_status: "cancelled"`. Losing contact before the turn settles can leave `turn_status: "unknown"`.
- A broker rejects tool calls with a different version or settings fingerprint (`broker_identity_mismatch`). Running adapters keep their original fingerprint and endpoint until restarted. Changing `state_dir` selects a different endpoint and leaves the old database in place.
- `agy_status` and `doctor` report `bridge_version` and `agy_version` separately. The broker refreshes installation details when it detects a replaced executable. The legacy `version` holds the native version after a completed probe or the bridge version if `doctor` failed before getting a result.
- `installation_ready` covers CLI compatibility and ACP availability. For authentication, check `signed_in` and `sign_in_reason`. An inconclusive sign-in probe gives `sign_in_unknown` in [`doctor`](troubleshooting.md#run-the-doctor-first). A confirmed signed-out state gives `not_signed_in`. Both cause exit code 1.

## A turn, step by step

```mermaid
sequenceDiagram
    participant Main as Main agent
    participant Broker as Broker
    participant Agy as agy acp
    Main->>Broker: agy_start(prompt)
    Broker->>Agy: initialize, session/new, session/prompt
    Broker-->>Main: task_id, turn_id
    Agy->>Broker: session/update (messages, tool calls)
    Agy->>Broker: session/request_permission
    Note over Broker: store the pending request, status waiting
    Main->>Broker: agy_events(cursor)
    Broker-->>Main: events + pending request summary
    Main->>Broker: agy_review_request → your client shows a form
    Broker-->>Agy: selected option (allow or deny)
    Agy->>Broker: more updates, then the prompt result (stopReason)
    Main->>Broker: agy_get(view: result)
    Broker-->>Main: final message, edits, commands, usage
```

- **Questions and permissions** must match the task's ACP session ID to become pending requests. A [subagent warning](usage.md#background-work-and-native-subagents) alone never opens a request. The main agent can answer supported `elicitation/create` questions.
- **Human review** runs through the stdio adapter. If the client cannot show a form, the adapter leaves the decision pending and supplies a [terminal review command](security.md#what-needs-a-person).
- **Steering** sends a second `session/prompt` while the first is running. Antigravity answers the first one at once with `end_turn` and finishes the work under the second; the server keeps one turn open while any prompt is outstanding.
- **Interrupt** sends `session/cancel`, answers open requests with `cancelled`, and waits for the prompt's `cancelled` result.
- **Background activity**: updates that arrive after the turn ended are journaled with `origin: "background"`; the task shows `activity: "background"` until it is quiet again.

The server never calls the main agent's model. The main agent polls [`agy_events`](tools.md#events) with `wait_seconds` up to 25. Global polls page the journal, task snapshots and pending summaries independently. The broker builds snapshots directly from the task page without a second query per task. `cursor` and `has_more` apply only to journal entries. Even in `outcome` view, `event_task_ids` identifies the distinct tasks whose events the page consumed, including archived tasks. Use `agy_get` for missing snapshots and `agy_requests` for full pending forms.

## IDs and delivery guarantees

| ID | Meaning |
|---|---|
| `task_id` | The server's handle for one Antigravity conversation |
| `session_id` | Antigravity's own conversation ID (the same as `agy --conversation ID`) |
| `turn_id` | One round of work (`turn-1`, `turn-2`, …) |
| operation `request_id` | Duplicate protection for a call that changes something |
| pending `request_id` | One open question or permission prompt |
| event `cursor` | Position in the broker's event journal |

- Task state and the events that change it are committed to SQLite together, in one transaction.
- The adapter tracks the first write attempt on both Unix sockets and Windows named pipes. A [lost broker reply](tools.md#lost-broker-replies) after a possible mutation leaves delivery uncertain. Repeating the identical call with a recorded key returns the saved receipt or `operation_uncertain` without dispatching it again.
- A lost native acknowledgement can leave the task itself `uncertain`. While this broker owns the live process, other session controls refuse with `state_conflict`. Use `agy_close` to cancel pending requests without answering them and stop the owned process tree. Confirm cleanup before `agy_resume`.
- ACP applies settings one field at a time. The broker checkpoints each [settings change](tools.md#acp-settings) so an interrupted sequence retains earlier acknowledgements. An unconfirmed mode can block further sends across restarts.
- After a client reconnect, read journaled events with `agy_events` from the saved cursor.
- The broker records launch intent before starting a process. After an unexpected restart, tasks caught starting or running normally become `needs_resume`. Their folder reservations persist and pending requests expire.
- A restart alone cannot prove the earlier process tree exited. The broker checks previous POSIX groups and named Windows jobs without signaling earlier PIDs. Until it can verify exit, `agy_close` and `agy_resume` return `state_conflict`.
- `agy_resume` uses ACP `session/resume` when available or resumes ordinary headless tasks locally with `native_identity_verified: false`. It never resends prompts. On either engine, [history replay](tools.md#native-identity-and-history-replay) uses ACP `session/load` to restore only uniquely attributable text. Unknown outcomes stay `unknown` with `evidence_complete: false`. Settled turns keep their recorded results.
- Null ACP options and malformed optional usage leave valid stop reasons intact. Invalid essential results usually leave the task `failed` with `turn_status: "unknown"`, result `status: "unknown"` and `evidence_complete: false`. An unrecognized ACP `stop_reason` may remain for diagnosis.
- The broker commits terminal state independently of artifact publication. It queues private content durably before writing files and retries across restarts. [Turn results](tools.md#terminal-evidence-and-pending-pages) stay readable with `evidence_pending: true` and `evidence_complete: false`. Only reads of unavailable queued artifacts return retryable `state_conflict` during publication. Retries cannot restore lost evidence.
- ACP traffic, request answers and ACP interrupts (`session/cancel`) run on the broker's event loop. Blocking native `agy` reads, artifact pages and the server's Git work run in a bounded pool of four threads (along with starting a headless turn), while headless stop calls (`agy_interrupt`, the graceful and forced stops in `agy_close`, and stopping a run after a conflicting conversation ID) use a separate two-thread process-control lane so slow reads or Git operations do not delay them; a headless stop can still wait behind two concurrent stop calls and takes as long as the operating system needs to end the process tree.
- Lines from `agy` are limited to 8 MiB; a longer line is dropped with a warning and the task's evidence is marked incomplete.
- Every tool result stays under 8 MiB. Long lists are paged and large content becomes an artifact read in pages.

## Indexed task lookups

The broker updates the indexes in the same write as the task record.

- **Folder and Git checks** combine indexed [claims](tools.md#folder-reservations) on unarchived tasks with live reservations, including starts awaiting their first save. A completed task can still block a folder while background work continues.
- **Session capacity checks** look for surviving processes and incomplete cleanup among `needs_resume` and `uncertain` tasks. Startup recovery still examines every saved task.
- **Model and effort checks before launch** use a private lookup key to find the most recently created matching ACP session, which may be archived. The broker verifies the working directory, agent, `agy` executable identity, engine and stored session ID before using a previous model offer. Omitting both settings skips this lookup.

## Artifact verification

For each [artifact page](tools.md#artifact-pages), the broker checks the task's access and opens the private file. The first read streams the whole file to verify its SHA-256 and determine the encoding and character count. Each store caches metadata for up to 16 file versions, with at most 4,096 block hashes per entry and offsets for UTF-8 text. The cache holds no artifact content or open handles.

The broker reuses an entry only for the same digest, file identity, size and change times. It verifies the blocks needed for the page and rechecks the open file's metadata after reading. A digest mismatch invalidates the entry and returns `state_invalid`. If the metadata changes during a read, the broker verifies the full file again through the same open handle.

After eviction or restart, the next read requires another full scan. Files over 256 MiB or without reliable file identity require full streaming verification on every page. See the [assumptions about private files](security.md#stored-data) and [offline measurements](development.md#storage-benchmark).

## Retention and upgrades

Migrations run transactionally to schema version 6, preserving historical IDs and project aliases. The step from 3 to 4 lets `pending_io` hold private artifact content. Schema 3 brokers refuse newer databases, preventing them from treating queued artifacts as stderr. Step 5 links operation receipts to tasks where ownership can be established and records pending file deletions and worktree cleanup.

Step 6 reads up to 64 tasks at a time within the transaction to populate `has_claims` and `offer_key` and build the [task indexes](#indexed-task-lookups). This step leaves task JSON, revisions, operation receipts and pending maintenance unchanged. When opening a schema 6 database, the broker requires both columns and verifies the index definitions.

`agy_close` with `action: "forget"` removes the local task, replaces its saved operation results with [minimal receipts](security.md#stored-data) and queues private file deletions in one transaction. File removal follows commit. Managed worktrees have a separate cleanup operation. The broker records its intent before running Git and keeps the original checkout receipt until SQLite acknowledges removal. Recovery can verify completed work without repeating destructive Git commands.

Before [upgrading](installation.md#updating), finish or reconcile work, quit all clients, stop the broker with its original configuration and back up the full private state directory while stopped. After updating code or settings, restart all clients and stdio adapters and check the endpoint, database schema and both versions with `doctor`. To downgrade, restore the matching backup while stopped and inspect Git state separately.

## Why ACP

`agy acp` is the interface Google documents for editors and "other clients" that drive Antigravity CLI. It is the only documented interface with two-way permission prompts, questions, steering, cancellation, persistent sessions and their history. Alternatives were considered:

| Alternative | Why it is not the main engine |
|---|---|
| Headless mode (`agy -p`) | Documented and used for `engine: "headless"`, the read-only queries and structured output, but it cannot ask for permission (Antigravity denies such actions) and cannot be steered |
| The Antigravity Python SDK | Documented, but adds a dependency and its own runtime binary, and leases agents differently from the CLI the user signed in to |
| Driving the terminal UI | Screen scraping loses typed requests and decisions |
| Calling Google's model services directly | Not a documented interface, and it would use the sign-in outside the official program |

The offline suite replays message shapes recorded from real `agy` 1.5.13 sessions with a scripted fake (`tests/fake_agy.py`). Other version profiles, optional IDs and changing settings offers are simulated test cases. Use `agy_capabilities` to inspect the offers for your task.
