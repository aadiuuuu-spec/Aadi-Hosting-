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
        self.assertEqual(mapping.get("📦 Manual Install"), "manual_install_menu")
        self.assertEqual(mapping.get("🛠️ Manual Install"), "manual_install_menu")
        self.assertEqual(mapping.get("📢 Broadcast"), "broadcast_menu")
        self.assertEqual(mapping.get("🟢 Run All Code"), "run_all_projects")
        defined = {
            node.name
            for node in ast.walk(self.admin_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIn(mapping["🛠️ Manual Install"], defined)
        self.assertIn(mapping["🟢 Run All Code"], defined)
        self.assertIn('types.KeyboardButton("📦 Manual Install")', self.bot_source)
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

    def test_project_controls_follow_container_state_and_keep_restart_policy(self):
        state_check = ast.unparse(find_function(self.bot_tree, "_project_is_running"))
        keyboard = ast.unparse(find_function(self.bot_tree, "file_keyboard"))
        self.assertIn("State.Running", state_check)
        self.assertIn("_project_is_running", keyboard)
        self.assertIn("if is_running", keyboard)
        self.assertIn("start:", keyboard)
        self.assertIn("stop:", keyboard)
        self.assertEqual(self.bot_source.count('"--restart", "unless-stopped"'), 1)
        self.assertIn('"--restart", "unless-stopped"', self.admin_source)


    def test_reference_project_ui_has_list_detail_and_back_navigation(self):
        list_content = ast.unparse(find_function(self.bot_tree, "_project_list_content"))
        detail = ast.unparse(find_function(self.bot_tree, "_project_detail_text"))
        navigation = ast.unparse(find_function(self.bot_tree, "project_navigation"))
        self.assertIn("project:", list_content)
        self.assertIn("Tap a project", list_content)
        self.assertIn("Main File", detail)
        self.assertIn("Status", detail)
        self.assertIn("files:back:", navigation)
        self.assertIn("back_user_id", navigation)
        self.assertIn("file_keyboard", navigation)
        self.assertIn("back_user_id=uid", self.admin_source)

    def test_admin_manual_install_menu_can_select_any_users_project(self):
        menu = ast.unparse(find_function(self.admin_tree, "manual_install_menu"))
        self.assertIn("admin_view = is_admin", menu)
        self.assertIn("FROM files ORDER BY created_at DESC LIMIT 100", menu)
        self.assertIn("WHERE user_id=?", menu)
        self.assertIn("owner_suffix", menu)

    def test_pending_zip_archive_is_retained_for_owner_review(self):
        pending_schema = find_function(self.admin_tree, "show_pending")
        show_pending = ast.unparse(pending_schema)
        self.assertIn("source_archive_path", show_pending)
        self.assertIn("send_document", show_pending)
        self.assertIn("pending_zips", show_pending)
        self.assertIn("source_archive_path", self.bot_source)
        self.assertIn("PENDING_ZIPS_DIR", self.bot_source)

    def test_abandoned_upload_wizards_clean_project_and_pending_zip(self):
        cleanup = find_function(self.bot_tree, "cleanup_expired_upload_wizards")
        source = ast.unparse(cleanup)
        self.assertIn("datetime('now','-30 minutes')", source)
        self.assertIn("source_archive_path", source)
        self.assertIn("PENDING_ZIPS_DIR", source)
        upload = find_function(self.bot_tree, "upload")
        self.assertIn("cleanup_expired_upload_wizards", ast.unparse(upload))

    def test_menu_broadcast_accepts_a_message_without_replying_to_one(self):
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
        self.assertEqual(mapping.get("📢 Broadcast"), "broadcast_menu")
        prepare = find_function(self.admin_tree, "prepare_menu_broadcast")
        self.assertIn("pending_broadcasts", ast.unparse(prepare))
        self.assertIn("register_next_step_handler", ast.unparse(find_function(self.admin_tree, "broadcast_menu")))


    def test_start_sends_uploaded_artwork_without_removing_reply_menu(self):
        start = ast.unparse(find_function(self.bot_tree, "start"))
        self.assertIn("bot.send_photo", start)
        self.assertIn("START_IMAGE_URL", start)
        self.assertIn("caption=welcome_text", start)
        self.assertIn("reply_markup=main_menu_keyboard(user_id)", start)
        self.assertIn("START_IMAGE_URL = \"https://raw.githubusercontent.com/aadiuuuu-spec/Aadi-Hosting-/main/0279df19-df34-4a12-a95c-a1402be44ec6.jpeg\"", self.bot_source)
        menu = ast.unparse(find_function(self.bot_tree, "main_menu_keyboard"))
        for label in ("📤 Upload File", "📂 Check Files", "👑 Admin Panel", "💳 Subscriptions", "📢 Broadcast"):
            self.assertIn(label, menu)


    def test_owner_admin_panel_actions_are_wired_and_protect_primary_owner(self):
        keyboard = find_function(self.admin_tree, "admin_panel_keyboard")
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
            {"adm:add_admin", "adm:remove_admin", "adm:list_admins", "adm:back"},
        )
        process = ast.unparse(find_function(self.admin_tree, "process_admin_id_prompt"))
        callbacks = ast.unparse(find_function(self.admin_tree, "admin_callbacks"))
        panel = ast.unparse(find_function(self.admin_tree, "admin_panel"))
        self.assertIn("is_owner", process)
        self.assertIn("target_id == admin_id", process)
        self.assertIn("user_id<>?", process)
        for action in ("adm:add_admin", "adm:remove_admin", "adm:list_admins", "adm:back"):
            self.assertIn(action, callbacks)
        self.assertIn("owner_only", panel)
        self.assertIn("SELECT COUNT(*) FROM admins", panel)


if __name__ == "__main__":
    unittest.main()
