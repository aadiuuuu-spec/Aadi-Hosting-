import unittest

from ui_cards import card


class CardLayoutTests(unittest.TestCase):
    def test_card_has_small_caps_heading_and_preserves_html_body(self):
        rendered = card("Project Details", "<b>Name:</b> demo &amp; test")
        self.assertIn("<b>ᴘʀᴏᴊᴇᴄᴛ ᴅᴇᴛᴀɪʟs</b>", rendered)
        self.assertIn("<b>Name:</b> demo &amp; test", rendered)
        self.assertIn("╭─", rendered)
        self.assertIn("╰────────────────────", rendered)

    def test_title_is_escaped_and_footer_is_optional(self):
        rendered = card("<Project>", "Status: <code>running</code>", "Use the buttons below")
        self.assertIn("&lt;ᴘʀᴏᴊᴇᴄᴛ&gt;", rendered)
        self.assertIn("<i>Use the buttons below</i>", rendered)

    def test_empty_body_is_safe(self):
        self.assertIn("╭─", card("Notice", ""))


if __name__ == "__main__":
    unittest.main()
