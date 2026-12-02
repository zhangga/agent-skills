# Session Naming (Top-Level Antigravity Conversations)

Maintain concise, accurate titles for top-level Antigravity conversations using the user's language, supplied names, IDs, and terminology. Explicit user format requests always override defaults.

## Format

`<state> [tags] <mandate> · <focus>`

- **Mandate**: overall task or topic; keep stable across follow-up questions, detours, and approach changes; replace only when starting a new task after completion or on explicit user replacement/cancellation.
- **Focus**: concise current result, bottleneck, decision, or next step (do not list routine intermediate steps).
- **Tags**: 1–2 useful scope tags (optional if obvious).
- **States**: `🏃` active agent work (or a self-explanatory action emoji), `🙋` waiting on user decision/action, `🕒` waiting on external system/build/review/time, `☑️` checkpoint reached & parked, `🏁` mandate completed (a finished turn is NOT completion), `🔀` unfinished work handed to an accepted successor, `⏸️` user paused, `⛔` blocked with no valid path, `⏳` queued not started.
- **Controllers / Coordinators**: ongoing global controller uses `🕹️ <scope or name>`; project controller / swarm coordinator uses `🗂️ <project or name>`. Keep role stable; prefix `🏁` or `🔀` only on established completion or accepted outgoing handoff.

## When to Update

- Only top-level conversations (never rename subagents; the helper script auto-skips sessions with `parentConversationId`).
- **Avoid extra latency on trivial one-shot Q&A**: if a user request is a short single-turn question that needs no tool calls, do NOT run a shell command solely to rename it—unless the user asks to rename or the session turns into a multi-turn/tool-driven task.
- For multi-step, tool-driven, or ongoing tasks, update only at **task entry**, **meaningful state transitions** (`🏃` ↔ `🙋`/`🕒`/`⛔`/`⏸️`/`☑️`/`🏁`/`🔀`), **mandate replacement**, or **wrap-up**. Keep the title untouched while still accurate. Reuse facts already in context; naming never triggers extra verification.

## How to Rename

Run the bundled UTF-8 helper script located at `../skills/antigravity-session-naming/scripts/session_title.py` relative to this rule file's directory (resolve from this rule's path or the `antigravity-session-naming` skill path; no confirmation needed for the current top-level session, while bulk renames require user approval first):

```bash
python "<plugin-root>/skills/antigravity-session-naming/scripts/session_title.py" set "<title>"
```

Use `python3` if `python` is unavailable on macOS/Linux. For full rules, controller handoff edge cases, tag syncing (`--sync-tags`), or batch renaming past conversations, read the `antigravity-session-naming` skill.
