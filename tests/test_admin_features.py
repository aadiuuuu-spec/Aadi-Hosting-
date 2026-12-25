import tempfile
import unittest
from pathlib import Path

from admin_features import membership_status_allows_access, parse_decision_callback, register_admin_features, registered_user_count
import sqlite3
from types import SimpleNamespace


class FakeBot:
    def __init__(self):
        self.callback_filters = []
        self.memberships = {}

    def get_chat_member(self, chat_id, user_id):
        status = self.memberships.get((str(chat_id), user_id), "left")
        return SimpleNamespace(status=status, is_member=False)

    def callback_query_handler(self, func):
        self.callback_filters.append(func)
        return lambda handler: handler

    def message_handler(self, **kwargs):
        return lambda handler: handler


class AdminCallbackRoutingTests(unittest.TestCase):
    def test_broadcast_confirmation_callbacks_are_routed_to_admin_handler(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot = FakeBot()
            register_admin_features(
                bot,
                str(Path(tmp) / "hosting.db"),
                admin_id=12345,
                default_limit=3,
                file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
            )

            callback_filter = next(
                callback_filter
                for callback_filter in bot.callback_filters
                if callback_filter(type("Call", (), {"data": "broadcast:yes:0123456789ab"})())
            )

            for data in (
                "broadcast:yes:0123456789ab",
                "broadcast:no:0123456789ab",
                "approval:yes:0123456789ab",
                "depapproval:no:0123456789ab",
                "adm:users",
            ):
                with self.subTest(data=data):
                    self.assertTrue(callback_filter(type("Call", (), {"data": data})()))

            self.assertFalse(callback_filter(type("Call", (), {"data": "unknown:action"})()))
            self.assertFalse(callback_filter(type("Call", (), {"data": None})()))


    def test_user_management_and_manual_install_callbacks_are_registered(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot = FakeBot()
            register_admin_features(
                bot,
                str(Path(tmp) / "hosting.db"),
                admin_id=12345,
                default_limit=5,
                file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
            )

            def is_routed(data):
                call = type("Call", (), {"data": data})()
                return any(callback_filter(call) for callback_filter in bot.callback_filters)

            for data in (
                "users:page:1",
                "users:noop",
                "userpanel:12345",
                "userprojects:12345",
                "user:ban:12345",
                "user:unban:12345",
                "user:message:12345",
                "user:setlimit:12345",
                "manualproject:0123456789ab",
            ):
                with self.subTest(data=data):
                    self.assertTrue(is_routed(data))


class AdminDecisionPayloadTests(unittest.TestCase):
    def test_accepts_only_expected_yes_no_actions_with_opaque_ids(self):
        self.assertEqual(
            parse_decision_callback("approval:yes:0123456789ab", "approval"),
            ("yes", "0123456789ab"),
        )
        self.assertEqual(
            parse_decision_callback("depapproval:no:abcdef012345", "depapproval"),
            ("no", "abcdef012345"),
        )

    def test_rejects_unknown_decisions_malformed_ids_and_wrong_actions(self):
        for data, action in (
            ("approval:maybe:0123456789ab", "approval"),
            ("approval:yes:not-an-id", "approval"),
            ("depapproval:yes:0123456789ab", "approval"),
            ("approval:yes", "approval"),
            (None, "approval"),
            ("broadcast:yes:0123456789ab", "approval"),
        ):
            with self.subTest(data=data, action=action):
                self.assertIsNone(parse_decision_callback(data, action))


class MembershipPolicyTests(unittest.TestCase):
    def test_registered_user_count_includes_legacy_and_pending_users(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(
                "CREATE TABLE user_controls(user_id INTEGER);"
                "CREATE TABLE files(user_id INTEGER);"
                "CREATE TABLE pending_uploads(user_id INTEGER);"
                "INSERT INTO user_controls VALUES (1),(2);"
                "INSERT INTO files VALUES (2),(3);"
                "INSERT INTO pending_uploads VALUES (4);"
            )
            self.assertEqual(registered_user_count(conn), 4)
        finally:
            conn.close()

    def test_telegram_membership_states(self):
        for status in ("creator", "administrator", "member"):
            with self.subTest(status=status):
                self.assertTrue(membership_status_allows_access(status))
        self.assertTrue(membership_status_allows_access("restricted", is_member=True))
        self.assertFalse(membership_status_allows_access("restricted", is_member=False))
        self.assertFalse(membership_status_allows_access("left"))
        self.assertFalse(membership_status_allows_access("kicked"))

    def test_support_group_gate_and_owner_exemption(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot = FakeBot()
            register_admin_features(
                bot,
                str(Path(tmp) / "hosting.db"),
                admin_id=12345,
                default_limit=5,
                file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
                support_group_id="-100support",
                support_group_url="https://t.me/support",
            )
            check = bot._aadi_host_check_membership
            self.assertTrue(check(12345))
            self.assertEqual(bot._aadi_host_user_limit(12345), float("inf"))
            self.assertEqual(bot._aadi_host_user_limit(67890), 5)
            self.assertFalse(check(67890))
            bot.memberships[("-100support", 67890)] = "member"
            self.assertTrue(check(67890))
            bot.memberships[("-100support", 67890)] = "left"
            self.assertFalse(check(67890))


if __name__ == "__main__":
    unittest.main()
