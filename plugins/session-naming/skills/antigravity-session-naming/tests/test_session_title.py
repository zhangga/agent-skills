import argparse
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import session_title  # noqa: E402


class TestHelpers(unittest.TestCase):
    def test_is_top_level(self) -> None:
        self.assertTrue(
            session_title.is_top_level(
                {"id": "c1", "metadata": {"rootConversationId": "c1"}}
            )
        )
        self.assertTrue(session_title.is_top_level({"id": "c1", "metadata": {}}))
        self.assertFalse(
            session_title.is_top_level(
                {
                    "id": "c2",
                    "metadata": {"parentConversationId": "c1", "rootConversationId": "c1"},
                }
            )
        )
        self.assertFalse(
            session_title.is_top_level(
                {"id": "c2", "metadata": {"rootConversationId": "c1"}}
            )
        )

    def test_extract_bracket_tags(self) -> None:
        title = "🏃 [同步/API] [同步, 缓存] 修复重复上传 · 验证重试"
        self.assertEqual(
            session_title.extract_bracket_tags(title),
            ["同步", "API", "缓存"],
        )

    def test_normalize_title(self) -> None:
        self.assertEqual(
            session_title.normalize_title("  🏃 [同步]\n  修复   问题 \r\n "),
            "🏃 [同步] 修复 问题",
        )


class TestUpdateSingle(unittest.TestCase):
    def test_skips_subagent_by_default(self) -> None:
        fake_conv = {
            "id": "child-1",
            "metadata": {"parentConversationId": "root-1", "rootConversationId": "root-1"},
            "annotations": {"title": "Subtask"},
            "state": {},
        }
        with mock.patch.object(session_title, "call_service", return_value=fake_conv) as mocked:
            res = session_title.update_single("child-1", "🏃 [子任务] 测试 · 运行中")
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(res["reason"], "subagent_session")
        mocked.assert_called_once_with("GetConversation", {"conversationId": "child-1"})

    def test_idempotent_unchanged_skips_update(self) -> None:
        fake_conv = {
            "id": "root-1",
            "metadata": {"rootConversationId": "root-1"},
            "annotations": {"title": "🏁 [插件] 会话命名 · 已完成", "tags": ["插件"]},
            "state": {},
        }
        with mock.patch.object(session_title, "call_service", return_value=fake_conv) as mocked:
            res = session_title.update_single(
                "root-1",
                "🏁 [插件] 会话命名 · 已完成",
                sync_tags=True,
            )
        self.assertEqual(res["status"], "unchanged")
        mocked.assert_called_once()

    def test_dry_run_merges_tags_without_updating(self) -> None:
        fake_conv = {
            "id": "root-1",
            "metadata": {"rootConversationId": "root-1"},
            "annotations": {"title": "Old Title", "tags": ["existing"]},
            "state": {},
        }
        with mock.patch.object(session_title, "call_service", return_value=fake_conv) as mocked:
            res = session_title.update_single(
                "root-1",
                "🏃 [插件/命名] 会话整理 · 进行中",
                explicit_tags=["work"],
                sync_tags=True,
                dry_run=True,
            )
        self.assertEqual(res["status"], "dry_run")
        self.assertEqual(res["tags"], ["existing", "work", "插件", "命名"])
        mocked.assert_called_once()

    def test_updates_title_and_replaces_tags(self) -> None:
        before = {
            "id": "root-1",
            "metadata": {"rootConversationId": "root-1"},
            "annotations": {"title": "English Auto Title", "tags": ["legacy"]},
            "state": {},
        }
        after = {
            "id": "root-1",
            "metadata": {"rootConversationId": "root-1"},
            "annotations": {"title": "🙋 [发布] 迁移构建 · 待确认", "tags": ["发布"]},
            "state": {},
        }
        with mock.patch.object(
            session_title, "call_service", side_effect=[before, after]
        ) as mocked:
            res = session_title.update_single(
                "root-1",
                "🙋 [发布] 迁移构建 · 待确认",
                sync_tags=True,
                replace_tags=True,
            )
        self.assertEqual(res["status"], "updated")
        self.assertEqual(res["previousTitle"], "English Auto Title")
        self.assertEqual(res["title"], "🙋 [发布] 迁移构建 · 待确认")
        self.assertEqual(res["tags"], ["发布"])
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(
            mocked.call_args_list[1].args,
            (
                "UpdateConversation",
                {
                    "conversationId": "root-1",
                    "annotations": {
                        "title": "🙋 [发布] 迁移构建 · 待确认",
                        "tags": ["发布"],
                    },
                },
            ),
        )

    def test_rejects_empty_title(self) -> None:
        with self.assertRaises(ValueError):
            session_title.update_single("root-1", "   \n\t  ")


class TestListAndBatch(unittest.TestCase):
    def test_cmd_list_filters_project_and_top_level(self) -> None:
        args = argparse.Namespace(
            limit=500,
            project=None,
            all_projects=False,
            include_archived=False,
            top_level_only=True,
        )
        fake_resp = {
            "conversations": [
                {
                    "id": "c1",
                    "metadata": {"projectId": "proj-1", "rootConversationId": "c1"},
                    "annotations": {"title": "🏃 [测试] 样例 · 进行中"},
                    "state": {"summary": "样例", "runState": "RUN_STATE_IDLE"},
                }
            ],
            "nextPageToken": "tok-1",
        }
        with mock.patch.dict("os.environ", {"ANTIGRAVITY_PROJECT_ID": "proj-1"}, clear=False):
            with mock.patch.object(session_title, "call_service", return_value=fake_resp) as mocked:
                res = session_title.cmd_list(args)
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["nextPageToken"], "tok-1")
        mocked.assert_called_once_with(
            "ListConversations",
            {
                "pageSize": 100,
                "includeArchived": False,
                "projectId": "proj-1",
                "parentConversationId": "",
            },
        )

    def test_cmd_batch_from_stdin(self) -> None:
        batch_input = json.dumps(
            [
                {"id": "c1", "title": "🏁 [A] 完成任务 · 已交付"},
                {"id": "c2"},
            ],
            ensure_ascii=False,
        )
        args = argparse.Namespace(
            stdin=True,
            file=None,
            sync_tags=False,
            allow_subagent=False,
            force=False,
            dry_run=True,
        )
        fake_conv = {
            "id": "c1",
            "metadata": {"rootConversationId": "c1"},
            "annotations": {"title": "Old"},
            "state": {},
        }
        with mock.patch.object(sys, "stdin", io.StringIO(batch_input)):
            with mock.patch.object(session_title, "call_service", return_value=fake_conv):
                res = session_title.cmd_batch(args)
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["results"][0]["status"], "dry_run")
        self.assertEqual(res["results"][1]["status"], "error")


if __name__ == "__main__":
    unittest.main()
