import unittest

from ui_text import small_caps, restore_small_caps


class SmallCapsTypographyTests(unittest.TestCase):
    def test_display_labels_use_small_caps(self):
        self.assertEqual(small_caps("Upload File"), "ᴜᴘʟᴏᴀᴅ ғɪʟᴇ")
        self.assertEqual(small_caps("Run All Code"), "ʀᴜɴ ᴀʟʟ ᴄᴏᴅᴇ")

    def test_reply_keyboard_text_round_trips_to_canonical_label(self):
        labels = (
            "📤 Upload File",
            "📂 Check Files",
            "⚡ Bot Speed",
            "🟢 Run All Code",
            "👑 Admin Panel",
            "📦 Manual Install",
            "🔓 Unlock Bot",
        )
        for label in labels:
            with self.subTest(label=label):
                self.assertEqual(restore_small_caps(small_caps(label)), label)

    def test_non_ascii_symbols_and_callback_data_are_not_transformed(self):
        self.assertEqual(small_caps("📁 123 · @Owner"), "📁 123 · @owner")


if __name__ == "__main__":
    unittest.main()
