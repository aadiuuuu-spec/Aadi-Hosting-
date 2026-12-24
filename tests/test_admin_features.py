import tempfile
import unittest
from pathlib import Path

from admin_features import register_admin_features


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


if __name__ == "__main__":
    unittest.main()
