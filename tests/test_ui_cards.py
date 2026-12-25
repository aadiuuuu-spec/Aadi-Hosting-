import unittest

from ui_cards import card


class CardLayoutTests(unittest.TestCase):
    def test_card_uses_native_telegram_blockquote_and_preserves_html(self):
        rendered = card("Project Details", "<b>Name:</b> demo &amp; test")
        self.assertIn("<b>ᴘʀᴏᴊᴇᴄᴛ ᴅᴇᴛᴀɪʟꜱ</b>", rendered)
        self.assertIn("<blockquote>", rendered)
        self.assertIn("</blockquote>", rendered)
        self.assertIn("<b>Name:</b> demo &amp; test", rendered)
        self.assertNotIn("╭─", rendered)
        self.assertNotIn("╰─", rendered)

    def test_title_is_escaped_and_footer_is_optional(self):
        rendered = card("<Project>", "Status: <code>running</code>", "Use the buttons below")
        self.assertIn("&lt;ᴘʀᴏᴊᴇᴄᴛ&gt;", rendered)
        self.assertIn("<i>Use the buttons below</i>", rendered)

    def test_empty_body_has_safe_placeholder(self):
        rendered = card("Notice", "")
        self.assertIn("<blockquote>", rendered)
        self.assertIn("<i>No details available.</i>", rendered)


if __name__ == "__main__":
    unittest.main()
