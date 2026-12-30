"""Offline checks. All Feishu and keychain calls are replaced before using the CLI."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "feishu-bot-docs" / "scripts"))

import feishu
from blocks import compile_body
from reader import document_source, render


class DocumentTests(unittest.TestCase):
    def test_markdown_round_trip(self):
        body = (
            "# 进度\n- **上线** 与 `测试`\n"
            "| 名称 | 链接 |\n| --- | --- |\n"
            r"| A\|B | [说明](https://example.org/a%20b?q=1&v=2) |" "\n"
            "```python\nif ready:\n    run()\n```"
        )
        batch, = compile_body(body)
        root = {"block_id": "doc", "block_type": 1, "children": batch["children_id"]}
        output = render({"document_id": "doc", "title": "周报"}, [root] + batch["descendants"])
        self.assertEqual(output, "# 周报\n\n#" + body)

    def test_incomplete_inputs_are_rejected(self):
        for body in ("  ", "```py\npass", "| a | b |\n| --- | --- |\n| a |"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                compile_body(body)

    def test_table_is_never_split_across_batches(self):
        table = "| name |\n| --- |\n" + "| item |\n" * 498
        batches = compile_body("a\nb\n" + table)
        self.assertEqual([len(b["descendants"]) for b in batches], [2, 999])
        with self.assertRaises(ValueError):
            compile_body(table + "| extra |")

    def test_references_only_accept_feishu_documents(self):
        self.assertEqual(document_source("https://example.feishu.cn/docx/Doc?x=1#part"),
                         ("docx", "Doc"))
        for url in ("https://feishu.cn.example.org/docx/Doc", "https://feishu.cn/sheets/Sheet",
                    "https://feishu.cn@example.org/docx/Doc", "../Doc"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                document_source(url)


class OfflineTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(feishu, "HOME", self.home))
        stack.enter_context(patch.object(feishu, "CONFIG", self.home / "account.json"))
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        self.login = stack.enter_context(patch.object(feishu, "login", return_value=("test", "bot")))
        self.request = stack.enter_context(patch.object(feishu, "request"))

    def test_dry_run_works_without_config_or_login(self):
        argv = ["feishu.py", "create", "--dry-run", "--title", "周报", "-"]
        with patch.object(sys, "argv", argv), patch.object(sys, "stdin", io.StringIO("# 进展")):
            feishu.main()
        self.login.assert_not_called()
        self.request.assert_not_called()
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertIn("标题块 1", self.output.getvalue())

    def test_wiki_read_pins_revision_across_pages(self):
        doc = {"document_id": "Doc", "revision_id": 7}
        self.request.side_effect = [
            {"data": {"node": {"obj_type": "docx", "obj_token": "Doc"}}},
            {"data": {"document": doc}},
            {"data": {"items": [{"block_id": "Doc"}], "has_more": True, "page_token": "next"}},
            {"data": {"items": [{"block_id": "p2"}], "has_more": False}},
        ]
        result = json.loads(feishu.read_document("app", "https://example.feishu.cn/wiki/Node", "json"))
        self.login.assert_called_once_with("app", "docx:document:readonly wiki:wiki:readonly", quiet=True)
        self.assertEqual([b["block_id"] for b in result["blocks"]], ["Doc", "p2"])
        queries = [parse_qs(urlsplit(c.args[0]).query) for c in self.request.call_args_list[-2:]]
        self.assertEqual([q["document_revision_id"] for q in queries], [["7"], ["7"]])
        self.assertEqual(queries[1]["page_token"], ["next"])

    def test_repeated_page_token_stops_reading(self):
        self.request.return_value = {"data": {"items": [], "has_more": True, "page_token": "same"}}
        with self.assertRaises(ValueError):
            list(feishu.document_blocks("test", "Doc", 7))
        self.assertEqual(self.request.call_count, 2)

    def publish(self, resume=None, public=False):
        feishu.publish("test", "bot", "admin@example.invalid", "周报", compile_body("正文"),
                       resume, public=public)

    def test_empty_resume_never_creates_a_new_document(self):
        with self.assertRaises(ValueError):
            self.publish(resume="")
        self.request.assert_not_called()

    def test_resume_does_not_repeat_writes_or_grants(self):
        self.request.side_effect = [
            {"data": {"document": {"document_id": "Doc"}}},
            {"data": {"block_id_relations": [{"temporary_block_id": "b0_root", "block_id": "p"}]}},
            {"data": {"items": []}},
            {"data": {"member": {"member_id": "admin@example.invalid", "member_type": "email",
                                 "perm": "full_access"}}},
            TimeoutError("sharing result unknown"),
        ]
        with patch.object(feishu, "metadata", return_value={"owner_id": "bot"}):
            with self.assertRaises(TimeoutError):
                self.publish()
            self.assertEqual(self.request.call_args.kwargs["method"], "PATCH")
            self.assertEqual(self.request.call_args.args[1], {"link_share_entity": "closed"})
            self.request.reset_mock()
            with self.assertRaises(ValueError):
                self.publish(resume="Doc", public=True)
            self.request.assert_not_called()
            self.request.side_effect = [
                {"data": {"items": []}},
                {"data": {"permission_public": {"link_share_entity": "closed"}}},
            ]
            self.publish(resume="Doc")
            self.assertEqual(self.request.call_count, 2)
            for call in self.request.call_args_list:
                self.assertEqual(len(call.args), 1)
                self.assertNotIn("method", call.kwargs)
            self.assertTrue(json.loads((self.home / "Doc.json").read_text())["link_verified"])

    def test_wrong_owner_stops_before_writing(self):
        self.request.return_value = {"data": {"document": {"document_id": "Doc"}}}
        with patch.object(feishu, "metadata", return_value={"owner_id": "other"}):
            with self.assertRaises(ValueError):
                self.publish()
        self.request.assert_called_once()

    def test_delete_preview_and_mismatches_never_submit_delete(self):
        meta = {"doc_token": "Doc", "doc_type": "docx", "owner_id": "bot", "title": "周报"}
        with patch.object(feishu, "metadata", return_value=meta):
            feishu.delete_document("app", "Doc")
            self.login.assert_called_once_with("app", "drive:drive.metadata:readonly", quiet=True)
            with self.assertRaises(ValueError):
                feishu.delete_document("app", "Doc", confirm_id="Other")
            with self.assertRaises(ValueError):
                feishu.delete_document("app", "Doc", confirm_id="Doc", expected_title="旧标题")
        self.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
