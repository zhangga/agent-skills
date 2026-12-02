---
name: antigravity-session-naming
description: >-
  Maintain clear, state-aware titles for top-level Antigravity App conversations
  at task entry, meaningful state transitions, and wrap-up, or batch-organize
  existing conversation titles via the local ConversationService API. Excludes
  subagent child conversations. Use when naming/updating the current session,
  handling controller/coordinator handoffs, or auditing and renaming past
  Antigravity conversations.
---

# Antigravity Session Naming

Keep top-level Antigravity conversation titles short, recognizable, and faithful to actual task state. Use the user's language and supplied names; preserve IDs, paths, and domain terminology. Explicit user format requests always override the defaults below.

## Title Format

```text
<state> [tags] <mandate> · <focus>
```

Use 1–2 concise scope tags (when helpful) and two semantic parts:

- **Mandate**: the overall goal or topic. Preserve it across follow-up questions, explanations, detours, experiments, and approach changes. Replace it only for a new task after prior completion, or when the user clearly replaces or cancels the prior task.
- **Focus**: the meaningful current outcome, blocker, pending decision, or next concrete step. Keep it concise—never enumerate routine tool actions.

Examples:
- `🏃 [同步] 修复重复上传 · 验证重试逻辑`
- `🙋 [发布] 迁移构建脚本 · 等待确认灰度策略`
- `🕒 [CI] 修复打包参数 · 等待流水线构建`
- `🏁 [插件] 构建 Antigravity 会话命名插件 · 已验证可用`

## States

State expresses who acts next and the verified current condition from facts already in context. **A finished turn is not a completed task.**

| Emoji | Meaning |
| :--- | :--- |
| `🏃` | Agent-owned active work (a self-explanatory action emoji also fits) |
| `🙋` | Waiting for user decision, authorization, or action |
| `🕒` | Waiting on time, device, review, CI build, or external system |
| `☑️` | Agreed checkpoint reached; work parked |
| `🏁` | Mandate completed and supported by delivered results |
| `🔀` | Unfinished work handed off to an accepted successor |
| `⏸️` | Paused by the user |
| `⛔` | Blocked with no valid path forward |
| `⏳` | Owned queue not started yet |

## Controllers & Coordinators

For long-lived orchestrators (e.g. machine-level control threads, project controllers, or `/swarm` coordinators):

- **Global controller**: `🕹️ <scope or name>`
- **Project controller / coordinator**: `🗂️ <project or name>`

Handoff & stability rules:
- Keep the role headline stable during routine supervision and Q&A; do not add date suffixes or churn worker-style focus text.
- **Receiving controller**: once it verifies and accepts responsibility, use the normal role headline (`🕹️` / `🗂️`), **not** `🔀`.
- **Receiving worker**: once it accepts unfinished work, use the normal worker format with its actual live state (e.g. `🏃` or `🕒`), **not** `🔀`.
- **Proposed handoff**: until the successor verifies and accepts ownership, the current owner keeps its ongoing title.
- **Outgoing controller**: prefix `🔀` (e.g. `🔀 🗂️ Billing 项目主控`) only after transfer is verified and accepted; prefix `🏁` only when the controller's mandate is genuinely completed.

## Update Cadence & Cost Control

Because renaming in Antigravity runs a local shell helper against `ConversationService`, keep updates deliberate:

1. **Skip subagents**: only top-level conversations (`parentConversationId` empty) should be named. The helper script automatically skips subagent sessions unless `--allow-subagent` is explicitly passed.
2. **Skip trivial one-shot Q&A**: if the user asks a quick question that requires no tool calls, do not invoke `run_command` purely to change the title unless the user explicitly asks to name the session or the conversation evolves into a multi-turn / multi-step task.
3. **Update only on meaningful transitions**:
   - Task entry (once the mandate is clear in a multi-step or tool-driven task)
   - Meaningful state changes (`🏃` ↔ `🙋` / `🕒` / `⛔` / `⏸️` / `☑️` / `🏁` / `🔀`)
   - Mandate replacement or cancellation
   - Task wrap-up
4. **No extra work for naming**: reuse facts already in context. Naming never triggers extra tests, builds, or coordination checks.

## Authority & Safety

- **Current top-level session**: rename directly without asking confirmation.
- **Subagents / child conversations**: never rename automatically, and never mutate another conversation unless the user asked or you are an authorized coordinator renaming owned workers.
- **Batch renaming**: before bulk-renaming multiple existing conversations, always run `list` first, show the proposed old → new title mapping, and get explicit user confirmation.
- **Scope boundary**: naming only updates metadata (`annotations.title`, and optionally `annotations.tags`). It never archives, deletes, or transfers ownership.

## Helper Script Usage

Use the bundled UTF-8 Python script at [scripts/session_title.py](./scripts/session_title.py) (resolve relative to this `SKILL.md` directory; avoids Windows PowerShell encoding bugs with Chinese text and emojis, checks top-level status, and skips no-op updates):

```bash
# Resolve SCRIPT to <this-skill-dir>/scripts/session_title.py (use python3 on macOS/Linux if needed)

# 1. Inspect current conversation metadata and title
python "<skill-dir>/scripts/session_title.py" get

# 2. Set current top-level conversation title
python "<skill-dir>/scripts/session_title.py" set "🏃 [插件] 会话命名工具 · 编写脚本"

# 3. Also sync bracketed [tags] into Antigravity native annotations.tags (additive merge)
python "<skill-dir>/scripts/session_title.py" set "🏁 [插件/规范] 会话命名工具 · 已交付" --sync-tags

# 4. Preview without mutating
python "<skill-dir>/scripts/session_title.py" set "🏁 [插件] 会话命名工具 · 已交付" --dry-run

# 5. List recent conversations (for audit or batch organization)
python "<skill-dir>/scripts/session_title.py" list --limit 20
python "<skill-dir>/scripts/session_title.py" list --limit 30 --all-projects

# 6. Batch rename after user approval (reads JSON array of {"id": "...", "title": "...", "tags": [...]})
python "<skill-dir>/scripts/session_title.py" batch --file "path/to/renames.json" --dry-run
python "<skill-dir>/scripts/session_title.py" batch --file "path/to/renames.json"
```

### Troubleshooting

- **Missing environment variables**: `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN`, and `ANTIGRAVITY_CONVERSATION_ID` are injected automatically by Antigravity into `run_command`.
- **Sandbox HTTP block**: if a sandboxed shell blocks `localhost` requests, rerun the command outside the sandbox or refer to the built-in `conversations` skill.
- **Special characters / quotes in shell**: pass `--title-stdin` and pipe the title via UTF-8 stdin to avoid shell quoting issues.
