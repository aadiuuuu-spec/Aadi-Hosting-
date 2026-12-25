import sqlite3
import tempfile
import unittest
from pathlib import Path

from admin_features import parse_decision_callback, register_admin_features


class FakeBot:
    def __init__(self):
        self.callback_filters = []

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


class MembershipGateTests(unittest.TestCase):
    def test_support_group_and_configured_channels_are_both_required(self):
        import os
        from unittest.mock import patch

        class MemberBot(FakeBot):
            def __init__(self, statuses):
                super().__init__()
                self.statuses = statuses
            def get_chat_member(self, channel, user_id):
                status = self.statuses.get(str(channel), "left")
                if isinstance(status, Exception):
                    raise status
                return type("Member", (), {"status": status, "is_member": status == "restricted"})()

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ,
            {"SUPPORT_GROUP_ID": "-1004445995145", "SUPPORT_GROUP_URL": "https://t.me/Aadixbots"},
        ):
            bot = MemberBot({"-1004445995145": "member"})
            register_admin_features(
                bot, str(Path(tmp) / "hosting.db"), admin_id=12345,
                default_limit=5, file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
            )
            self.assertTrue(bot._aadi_host_check_membership(77))

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"SUPPORT_GROUP_ID": "-1004445995145"},
        ):
            bot = MemberBot({"-1004445995145": "left"})
            register_admin_features(
                bot, str(Path(tmp) / "hosting.db"), admin_id=12345,
                default_limit=5, file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
            )
            self.assertFalse(bot._aadi_host_check_membership(77))


class MembershipAndQuotaPolicyTests(unittest.TestCase):
    def test_admin_is_exempt_from_membership_gate(self):
        import os
        from unittest.mock import patch

        class DenyBot(FakeBot):
            def get_chat_member(self, channel, user_id):
                raise RuntimeError("membership API unavailable")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"SUPPORT_GROUP_ID": "-1004445995145"},
        ):
            bot = DenyBot()
            register_admin_features(
                bot, str(Path(tmp) / "hosting.db"), admin_id=12345,
                default_limit=5, file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
            )
            self.assertTrue(bot._aadi_host_check_membership(12345))

    def test_non_owner_custom_limit_is_capped_at_five(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot = FakeBot()
            register_admin_features(
                bot, str(Path(tmp) / "hosting.db"), admin_id=12345,
                default_limit=10, file_keyboard=lambda _project_id: None,
                upload_dir=Path(tmp) / "uploads",
            )
            with sqlite3.connect(Path(tmp) / "hosting.db") as conn:
                conn.execute("INSERT INTO user_controls(user_id,file_limit) VALUES(77,99)")
            self.assertEqual(bot._aadi_host_user_limit(77), 5)
            self.assertEqual(bot._aadi_host_user_limit(12345), float("inf"))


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


if __name__ == "__main__":
    unittest.main()
