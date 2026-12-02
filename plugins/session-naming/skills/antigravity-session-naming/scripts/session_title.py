#!/usr/bin/env python3
"""UTF-8 safe helper for inspecting and renaming Antigravity conversations.

Talks to the local Antigravity Language Server ConversationService over
Connect HTTP+JSON using environment variables injected into agent commands:
  - ANTIGRAVITY_LS_ADDRESS
  - ANTIGRAVITY_CSRF_TOKEN
  - ANTIGRAVITY_CONVERSATION_ID
  - ANTIGRAVITY_PROJECT_ID (optional)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any


def configure_stdio() -> None:
    """Ensure UTF-8 output/input on Windows terminals so CJK and emojis never fail."""
    for stream_name in ("stdout", "stderr", "stdin"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def call_service(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    address = require_env("ANTIGRAVITY_LS_ADDRESS")
    csrf_token = require_env("ANTIGRAVITY_CSRF_TOKEN")
    url = f"http://{address}/product.v1.ConversationService/{method}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} calling {method}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Connection error calling {method}: {exc.reason}") from exc


def is_top_level(conv: dict[str, Any]) -> bool:
    meta = conv.get("metadata") or {}
    parent_id = (meta.get("parentConversationId") or "").strip()
    if parent_id:
        return False
    conv_id = (conv.get("id") or "").strip()
    root_id = (meta.get("rootConversationId") or "").strip()
    if root_id and conv_id and root_id != conv_id:
        return False
    return True


def summarize_conv(conv: dict[str, Any]) -> dict[str, Any]:
    meta = conv.get("metadata") or {}
    ann = conv.get("annotations") or {}
    state = conv.get("state") or {}
    return {
        "id": conv.get("id", ""),
        "isTopLevel": is_top_level(conv),
        "projectId": meta.get("projectId", ""),
        "parentConversationId": meta.get("parentConversationId", ""),
        "title": ann.get("title", ""),
        "tags": ann.get("tags", []),
        "pinned": bool(ann.get("pinned", False)),
        "starred": bool(ann.get("starred", False)),
        "archived": bool(ann.get("archived", False)),
        "summary": state.get("summary", ""),
        "runState": state.get("runState", ""),
        "updateTime": state.get("updateTime", ""),
    }


def extract_bracket_tags(title: str) -> list[str]:
    """Extract tags from bracketed segments like '[sync/api]' or '[tag1] [tag2]'."""
    tags: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"\[([^\[\]]+)\]", title):
        raw_segment = match.group(1)
        for piece in re.split(r"[,，/|]+", raw_segment):
            tag = piece.strip()
            if tag and tag not in seen:
                seen.add(tag)
                tags.append(tag)
    return tags


def parse_explicit_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    tags: list[str] = []
    seen: set[str] = set()
    for piece in re.split(r"[,，]+", raw):
        tag = piece.strip()
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tags


def merge_tags(existing: list[str], additions: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for item in [*existing, *additions]:
        tag = str(item).strip()
        if tag and tag not in seen:
            seen.add(tag)
            merged.append(tag)
    return merged


def normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", title.replace("\r", " ").replace("\n", " ")).strip()


def update_single(
    conv_id: str,
    new_title: str,
    *,
    explicit_tags: list[str] | None = None,
    sync_tags: bool = False,
    replace_tags: bool = False,
    allow_subagent: bool = False,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    cleaned_title = normalize_title(new_title)
    if not cleaned_title:
        raise ValueError("Title cannot be empty.")

    current = call_service("GetConversation", {"conversationId": conv_id})
    info = summarize_conv(current)

    if not info["isTopLevel"] and not allow_subagent:
        return {
            "status": "skipped",
            "reason": "subagent_session",
            "id": conv_id,
            "parentConversationId": info["parentConversationId"],
            "currentTitle": info["title"],
        }

    existing_tags = list(info["tags"])
    target_tags: list[str] | None = None
    additions: list[str] = []
    if explicit_tags:
        additions.extend(explicit_tags)
    if sync_tags:
        additions.extend(extract_bracket_tags(cleaned_title))

    if additions:
        target_tags = merge_tags([] if replace_tags else existing_tags, additions)

    title_changed = info["title"] != cleaned_title
    tags_changed = target_tags is not None and target_tags != existing_tags

    if not force and not title_changed and not tags_changed:
        return {
            "status": "unchanged",
            "id": conv_id,
            "title": info["title"],
            "tags": existing_tags,
        }

    annotations: dict[str, Any] = {"title": cleaned_title}
    if target_tags is not None and (tags_changed or force):
        annotations["tags"] = target_tags

    if dry_run:
        return {
            "status": "dry_run",
            "id": conv_id,
            "previousTitle": info["title"],
            "title": cleaned_title,
            "previousTags": existing_tags,
            "tags": target_tags if target_tags is not None else existing_tags,
        }

    updated = call_service(
        "UpdateConversation",
        {"conversationId": conv_id, "annotations": annotations},
    )
    updated_info = summarize_conv(updated)
    return {
        "status": "updated",
        "id": conv_id,
        "previousTitle": info["title"],
        "title": updated_info["title"],
        "tags": updated_info["tags"],
    }


def cmd_get(args: argparse.Namespace) -> dict[str, Any]:
    conv_id = args.id or require_env("ANTIGRAVITY_CONVERSATION_ID")
    conv = call_service("GetConversation", {"conversationId": conv_id})
    return summarize_conv(conv)


def cmd_set(args: argparse.Namespace) -> dict[str, Any]:
    conv_id = args.id or require_env("ANTIGRAVITY_CONVERSATION_ID")
    if args.title_stdin:
        title = sys.stdin.read()
    elif args.title is not None:
        title = args.title
    else:
        raise ValueError("Provide a title argument or pass --title-stdin.")

    return update_single(
        conv_id,
        title,
        explicit_tags=parse_explicit_tags(args.tags),
        sync_tags=args.sync_tags,
        replace_tags=args.replace_tags,
        allow_subagent=args.allow_subagent,
        force=args.force,
        dry_run=args.dry_run,
    )


def cmd_list(args: argparse.Namespace) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "pageSize": max(1, min(args.limit, 100)),
        "includeArchived": bool(args.include_archived),
    }
    if not args.all_projects:
        project_id = args.project or os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        if project_id and project_id != "outside-of-project":
            payload["projectId"] = project_id
    if args.top_level_only:
        payload["parentConversationId"] = ""

    resp = call_service("ListConversations", payload)
    items = [summarize_conv(c) for c in resp.get("conversations", [])]
    return {
        "count": len(items),
        "nextPageToken": resp.get("nextPageToken", ""),
        "conversations": items,
    }


def cmd_batch(args: argparse.Namespace) -> dict[str, Any]:
    if args.stdin:
        raw = sys.stdin.read()
    elif args.file:
        with open(args.file, "r", encoding="utf-8") as fh:
            raw = fh.read()
    else:
        raise ValueError("Provide --file <path> or --stdin.")

    entries = json.loads(raw)
    if not isinstance(entries, list):
        raise ValueError("Batch input must be a JSON array of objects.")

    results: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("title"):
            results.append(
                {"index": idx, "status": "error", "error": "Each item needs 'id' and 'title'."}
            )
            continue
        raw_tags = entry.get("tags")
        explicit_tags = [str(t).strip() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
        try:
            res = update_single(
                str(entry["id"]).strip(),
                str(entry["title"]),
                explicit_tags=explicit_tags,
                sync_tags=bool(entry.get("syncTags", args.sync_tags)),
                replace_tags=bool(entry.get("replaceTags", False)),
                allow_subagent=args.allow_subagent,
                force=args.force,
                dry_run=args.dry_run,
            )
            results.append(res)
        except Exception as exc:
            results.append({"id": entry.get("id"), "status": "error", "error": str(exc)})

    return {"count": len(results), "results": results}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect and rename local Antigravity conversations with UTF-8 safety."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_get = sub.add_parser("get", help="Get metadata and current title for a conversation.")
    p_get.add_argument("--id", help="Conversation ID (defaults to ANTIGRAVITY_CONVERSATION_ID).")

    p_set = sub.add_parser("set", help="Rename a top-level conversation.")
    p_set.add_argument("title", nargs="?", help="New conversation title.")
    p_set.add_argument("--title-stdin", action="store_true", help="Read title from UTF-8 stdin.")
    p_set.add_argument("--id", help="Conversation ID (defaults to ANTIGRAVITY_CONVERSATION_ID).")
    p_set.add_argument("--tags", help="Comma-separated native annotation tags to merge.")
    p_set.add_argument(
        "--sync-tags",
        action="store_true",
        help="Also extract [bracketed] tags from the title and merge into annotations.tags.",
    )
    p_set.add_argument(
        "--replace-tags",
        action="store_true",
        help="Replace existing annotations.tags instead of merging when tags are supplied.",
    )
    p_set.add_argument(
        "--allow-subagent",
        action="store_true",
        help="Allow renaming a conversation even if parentConversationId is set.",
    )
    p_set.add_argument("--force", action="store_true", help="Update even if title/tags match.")
    p_set.add_argument("--dry-run", action="store_true", help="Preview change without updating.")

    p_list = sub.add_parser("list", help="List recent conversations.")
    p_list.add_argument("--limit", type=int, default=20, help="Max items (1-100, default 20).")
    p_list.add_argument("--project", help="Filter by specific projectId.")
    p_list.add_argument(
        "--all-projects",
        action="store_true",
        help="List across all projects instead of filtering by ANTIGRAVITY_PROJECT_ID.",
    )
    p_list.add_argument("--include-archived", action="store_true", help="Include archived items.")
    p_list.add_argument(
        "--top-level-only",
        action="store_true",
        help="Only return top-level conversations (no parentConversationId).",
    )

    p_batch = sub.add_parser("batch", help="Batch rename conversations from a JSON array.")
    p_batch.add_argument("--file", help="Path to UTF-8 JSON file with [{id, title, tags?}].")
    p_batch.add_argument("--stdin", action="store_true", help="Read JSON array from stdin.")
    p_batch.add_argument("--sync-tags", action="store_true", help="Extract [tags] for all items.")
    p_batch.add_argument("--allow-subagent", action="store_true", help="Allow subagent renames.")
    p_batch.add_argument("--force", action="store_true", help="Force update unchanged items.")
    p_batch.add_argument("--dry-run", action="store_true", help="Preview changes without writing.")

    return parser


def main() -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "get":
            output = cmd_get(args)
        elif args.command == "set":
            output = cmd_set(args)
        elif args.command == "list":
            output = cmd_list(args)
        elif args.command == "batch":
            output = cmd_batch(args)
        else:
            raise ValueError(f"Unknown command: {args.command}")
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
