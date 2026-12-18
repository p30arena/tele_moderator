from datetime import datetime
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import reporting
from moderator import poll, compile_rules, BaleError


class Tracking(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "offset"
        self.db = sqlite3.connect(str(self.path) + ".sqlite3")
        self.addCleanup(self.db.close)
        reporting.initialize(self.db)
        self.rules = compile_rules([dict(word="teh", replacement="the")])
        self.msg = {"chat": {"type": "group", "id": 2}, "message_id": 8,
                    "from": {"id": 3}, "date": 101, "text": "teh"}
        self.config = (9, 24, 21)
        self.slot = int(datetime(2026, 1, 2, 21, tzinfo=reporting.TEHRAN).timestamp())
        self.admins = [{"user": {"id": 9}, "status": "administrator"}]
        self.private = dict(type="private", id=9)

    def warn(self, result):
        api = Mock(side_effect=[[dict(update_id=1, message=self.msg)], result])
        with patch("moderator.time.time", return_value=self.slot - 86400), patch("builtins.print"):
            poll(api, "2", self.rules, self.path, 100)

    def deliver(self, api, seconds=0):
        return reporting.deliver(self.db, api, "2", self.config, self.slot + seconds)

    def test_edit_lifecycle(self):
        self.warn({"message_id": 11})
        for i, (text, status) in enumerate([("teh", "violating"), ("the", "resolved"),
                                            ("teh", "violating")], 2):
            api = Mock(return_value=[dict(update_id=i, edited_message=self.msg | {"text": text})])
            poll(api, "2", self.rules, self.path, 200)
            api.assert_called_once()
            self.assertEqual(self.db.execute("SELECT status FROM warnings").fetchone()[0], status)

    def test_no_failed_or_suppressed(self):
        self.warn(TimeoutError())
        api = Mock(return_value=[dict(update_id=2, message=self.msg | {"message_id": 9})])
        with patch("moderator.time.time", return_value=self.slot - 86399):
            poll(api, "2", self.rules, self.path, 100)
        api.assert_called_once()
        self.assertFalse(self.deliver(Mock()))

    def test_deadline_and_dedup(self):
        self.warn({"message_id": 11})
        api = Mock(side_effect=[self.private, self.admins, {}])
        self.assertFalse(self.deliver(api, -1))
        self.assertTrue(self.deliver(api))
        self.assertFalse(self.deliver(api, 86400))
        self.assertEqual(api.call_args.kwargs["chat_id"], 9)
        self.assertIn("اصلاحی مشاهده نشد", api.call_args.kwargs["text"])

    def test_recipient_guard(self):
        self.warn({"message_id": 11})
        for dest in [dict(type="group", id=9), dict(type="private", id=10)]:
            api = Mock(return_value=dest)
            with self.assertRaises(ValueError):
                self.deliver(api)
            api.assert_called_once_with("getChat", chat_id=9)

    def test_report_retry(self):
        self.warn({"message_id": 11})
        api = Mock(side_effect=[self.private, self.admins, BaleError(429), self.private, self.admins, TimeoutError()])
        with self.assertRaises(BaleError):
            self.deliver(api)
        with self.assertRaises(TimeoutError):
            self.deliver(api)
        self.assertFalse(self.deliver(api))

    def test_settings(self):
        with patch.dict("os.environ", REPORT_TARGET="2:9"):
            self.assertEqual(reporting.settings("2"), self.config)
            with self.assertRaises(ValueError):
                reporting.settings("3")

    def test_removed_admin(self):
        self.warn({"message_id": 11})
        api = Mock(side_effect=[self.private, []])
        with self.assertRaises(ValueError):
            self.deliver(api)
        self.assertEqual(api.call_count, 2)

    @patch.dict("os.environ", REPORT_TARGET="2:9")
    def test_only_selected_private_contact(self):
        self.warn({"message_id": 11})
        msg = {"chat": {"type": "private", "id": 9}, "from": {"id": 7}}
        reporting.confirm_contact(self.db, "2", msg)
        self.assertFalse(self.db.execute("SELECT * FROM contacts").fetchall())
        msg["from"]["id"] = 9
        reporting.confirm_contact(self.db, "2", msg)
        api = Mock(side_effect=[self.admins, {}])
        self.assertTrue(self.deliver(api))
        self.assertEqual(api.call_args.kwargs["chat_id"], 9)

    def test_failed_report_never_sends_error_or_falls_back_to_group(self):
        self.warn({"message_id": 11})
        api = Mock(side_effect=[self.private, self.admins, TimeoutError("sensitive diagnostic")])
        with self.assertRaises(TimeoutError):
            self.deliver(api)
        self.assertFalse(self.deliver(api, 86400))
        sends = [c.kwargs for c in api.call_args_list if c.args == ("sendMessage",)]
        self.assertEqual([s["chat_id"] for s in sends], [9])
        self.assertNotIn("sensitive diagnostic", sends[0]["text"])

    def test_failed_group_reply_never_sends_diagnostics(self):
        api = Mock(side_effect=[[dict(update_id=1, message=self.msg)],
                                TimeoutError("sensitive diagnostic")])
        with patch("builtins.print") as log:
            poll(api, "2", self.rules, self.path, 100)
        self.assertEqual([c.args[0] for c in api.call_args_list], ["getUpdates", "sendMessage"])
        self.assertNotIn("sensitive diagnostic", str(log.call_args_list))
        self.assertFalse(self.deliver(api))

    def test_poll_and_verification_errors_send_nothing(self):
        self.warn({"message_id": 11})
        api = Mock(side_effect=TimeoutError("sensitive diagnostic"))
        with self.assertRaises(TimeoutError):
            poll(api, "2", self.rules, self.path, 100)
        with self.assertRaises(TimeoutError):
            self.deliver(api)
        self.assertEqual([c.args[0] for c in api.call_args_list], ["getUpdates", "getChat"])

    @patch.dict("os.environ", REPORT_TARGET="2:9")
    def test_named_report_and_private_forward(self):
        import re
        self.msg["chat"]["title"] = "Example Group"
        self.msg["from"].update(first_name="Test", last_name="Member")
        self.warn({"message_id": 11})
        api = Mock(side_effect=[self.private, self.admins, {}])
        self.assertTrue(self.deliver(api))
        report = api.call_args.kwargs["text"]
        self.assertIn("Example Group", report)
        self.assertIn("[Test Member](uid:3)", report)
        command = re.search(r"send:(/view_[a-f0-9]+)", report)[1]
        msg = dict(message_id=55, text=command, date=105,
                   chat=dict(type="private", id=9), **{"from": {"id": 9}})
        for i, sender in enumerate([7, 9, 9], 2):
            request = msg | {"from": {"id": sender}}
            api = Mock(side_effect=[[dict(update_id=i, message=request)], self.admins, {}])
            poll(api, "2", self.rules, self.path, 100)
            if i == 3:
                api.assert_called_with("forwardMessage", chat_id=9, from_chat_id=2, message_id=8)
            else:
                self.assertFalse(any(c.args[0] == "forwardMessage" for c in api.call_args_list))

    def test_removed_admin_cannot_fetch_original(self):
        self.warn({"message_id": 11})
        self.deliver(Mock(side_effect=[self.private, self.admins, {}]))
        token = self.db.execute("SELECT token FROM report_details").fetchone()[0]
        api = Mock(return_value=[])
        with self.assertRaises(ValueError):
            reporting.view_original(self.db, api, "2", 9, dict(message_id=12, text="/view_" + token))
        api.assert_called_once_with("getChatAdministrators", chat_id=2)

    def test_report_markup_injection(self):
        self.msg["from"]["first_name"] = "A](send:/start)\n[B"
        self.msg["chat"].update(title="Example", username="example_group")
        self.warn({"message_id": 11})
        api = Mock(side_effect=[self.private, self.admins, {}])
        self.deliver(api)
        text = api.call_args.kwargs["text"]
        self.assertNotIn("send:/start", text)
        self.assertIn("[Example](https://ble.ir/example_group)", text)

    @patch.dict("os.environ", REPORT_TARGET="2:9")
    def test_private_copy_only_for_named_author_admin(self):
        self.warn({"message_id": 11})
        with self.db:
            self.db.execute("UPDATE warnings SET reported=1000")
            self.db.execute("UPDATE report_details SET recipient='3'")
        token = self.db.execute("SELECT token FROM report_details").fetchone()[0]
        msg = {"chat": {"type": "private", "id": 3}, "from": {"id": 3},
               "text": "/view_" + token, "message_id": 55}
        self.assertEqual(reporting.confirm_contact(self.db, "2", msg), 3)
        api = Mock(side_effect=[[{"user": {"id": 3}, "status": "administrator"}], {}])
        reporting.view_original(self.db, api, "2", 3, msg)
        api.assert_called_with("forwardMessage", chat_id=3, from_chat_id=2, message_id=8)
        self.assertFalse(self.db.execute("SELECT * FROM contacts").fetchall())
        with self.db:
            self.db.execute("UPDATE warnings SET sender='5'")
        self.assertIsNone(reporting.confirm_contact(self.db, "2", msg))

    @patch.dict("os.environ", REPORT_TARGET="2:9")
    def test_manual_closure_is_final(self):
        self.warn({"message_id": 11})
        report = Mock(side_effect=[self.private, self.admins, {}])
        self.deliver(report)
        token = self.db.execute("SELECT token FROM report_details").fetchone()[0]
        for i, action in enumerate(["resolve", "dismiss"], 2):
            command = f"/{action}_{token}"
            self.assertIn("send:" + command, report.call_args.kwargs["text"])
            msg = {"chat": {"type": "private", "id": 9}, "from": {"id": 9},
                   "text": command, "date": 110, "message_id": i}
            api = Mock(side_effect=[[dict(update_id=i, message=msg)], self.admins, {}])
            poll(api, "2", self.rules, self.path, 100)
            if i == 2:
                self.assertEqual(api.call_args.kwargs["chat_id"], 9)
            else:
                self.assertEqual(api.call_count, 2)
        self.assertEqual(self.db.execute("SELECT action,admin FROM closures").fetchone(), ("resolve","9"))
        check = Mock()
        reporting.edit(self.db, "2", dict(update_id=4, edited_message=self.msg), check)
        check.assert_not_called()
        with self.db:
            self.db.execute("UPDATE warnings SET reported=NULL")
        self.assertFalse(self.deliver(Mock()))

    def test_dismiss_requires_recipient_and_current_admin(self):
        self.warn({"message_id": 11})
        self.deliver(Mock(side_effect=[self.private, self.admins, {}]))
        token = self.db.execute("SELECT token FROM report_details").fetchone()[0]
        msg = dict(message_id=55, text="/dismiss_" + token)
        api = Mock(side_effect=[[], self.admins, {}])
        reporting.handle_action(self.db, api, "2", 7, msg)
        api.assert_not_called()
        with self.assertRaises(ValueError):
            reporting.handle_action(self.db, api, "2", 9, msg)
        self.assertFalse(self.db.execute("SELECT * FROM closures").fetchall())
        reporting.handle_action(self.db, api, "2", 9, msg)
        self.assertEqual(self.db.execute("SELECT action FROM closures").fetchone(), ("dismiss",))
