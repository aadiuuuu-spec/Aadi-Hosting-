import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read_tree(name):
    source = (ROOT / name).read_text(encoding="utf-8")
    return source, ast.parse(source)


def find_function(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"Function not found: {name}")


class AdminMenuContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot_source, cls.bot_tree = read_tree("bot.py")
        cls.admin_source, cls.admin_tree = read_tree("admin_features.py")

    def test_admin_reply_menu_buttons_have_real_dispatch_targets(self):
        dispatch = find_function(self.admin_tree, "reply_menu_dispatch")
        actions = next(
            node.value
            for node in dispatch.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "actions" for target in node.targets)
        )
        mapping = {
            key.value: value.id
            for key, value in zip(actions.keys, actions.values)
            if isinstance(key, ast.Constant) and isinstance(value, ast.Name)
        }
        self.assertEqual(mapping.get("🛠️ Manual Install"), "manual_install_request")
        self.assertEqual(mapping.get("🟢 Run All Code"), "run_all_projects")
        defined = {
            node.name
            for node in ast.walk(self.admin_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIn(mapping["🛠️ Manual Install"], defined)
        self.assertIn(mapping["🟢 Run All Code"], defined)
        self.assertIn('types.KeyboardButton("🛠️ Manual Install")', self.bot_source)
        self.assertIn('types.KeyboardButton("🟢 Run All Code")', self.bot_source)

    def test_subscription_menu_callbacks_are_handled(self):
        keyboard = find_function(self.admin_tree, "subscription_menu_keyboard")
        callback_values = {
            keyword.value.value
            for node in ast.walk(keyboard)
            if isinstance(node, ast.Call)
            for keyword in node.keywords
            if keyword.arg == "callback_data"
            and isinstance(keyword.value, ast.Constant)
        }
        self.assertEqual(
            callback_values,
            {"sub:add", "sub:remove", "sub:check", "sub:back"},
        )
        callbacks = ast.unparse(find_function(self.admin_tree, "admin_callbacks"))
        for action in ("sub:", "add", "remove", "check", "back"):
            self.assertIn(action, callbacks)

    def test_channel_setup_rechecks_owner_and_bot_admin(self):
        add_prompt = ast.unparse(find_function(self.admin_tree, "process_channel_add_prompt"))
        add_text = ast.unparse(find_function(self.admin_tree, "add_channel_from_text"))
        self.assertIn("is_owner", add_prompt)
        self.assertIn("is_owner", add_text)
        self.assertIn("get_chat_member", add_prompt)
        self.assertIn("get_chat_member", add_text)
        self.assertIn("administrator", add_prompt)
        self.assertIn("administrator", add_text)


if __name__ == "__main__":
    unittest.main()
