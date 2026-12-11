import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PLUGIN_DIR = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("keybindings_manager", PLUGIN_DIR / "manager.py")
manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manager)


class ShortcutManagerTests(unittest.TestCase):
    def test_normalize_captured_chord(self):
        self.assertEqual(
            manager.normalize_chord("SUPER + SHIFT + D"),
            ("SUPER + SHIFT + D", 65, "D"),
        )

    def test_normalize_chord_rejects_missing_key_and_duplicate_modifier(self):
        with self.assertRaises(ValueError):
            manager.normalize_chord("SUPER + SHIFT")
        with self.assertRaises(ValueError):
            manager.normalize_chord("SUPER + SUPER + D")

    def test_chord_from_bind_preserves_case_sensitive_xkb_key(self):
        self.assertEqual(
            manager.chord_from_bind({"key": "comma", "modmask": 64}),
            ("SUPER + comma", 64, "comma"),
        )

    def test_chord_from_bind_handles_keycode_bindings(self):
        self.assertEqual(
            manager.chord_from_bind({"key": "", "keycode": 10, "modmask": 64}),
            ("SUPER + code:10", 64, "code:10"),
        )

    def test_unbind_variants_include_each_modifier_order(self):
        variants = manager.unbind_variants(73, "A")
        self.assertEqual(len(variants), 6)
        self.assertIn("SUPER + SHIFT + ALT + A", variants)
        self.assertIn("SUPER + ALT + SHIFT + A", variants)

    def test_lua_string_escapes_quotes_backslashes_and_newlines(self):
        self.assertEqual(manager.lua_string('Yap "fast"\\\n'), '"Yap \\"fast\\"\\\\\\n"')

    def test_render_lua_uses_desktop_entry_and_removes_overridden_chord(self):
        rendered = manager.render_lua(
            [
                {
                    "id": "1",
                    "desktopId": "yapfast",
                    "name": 'Yap "Fast"',
                    "keys": "SUPER + SHIFT + D",
                    "removeKeys": ["SUPER + K"],
                    "originalKeys": "SUPER + K",
                }
            ]
        ).decode()
        self.assertEqual(rendered.count('hl.unbind("SUPER + K")'), 1)
        self.assertIn('require("hypr.omarchy-keybindings-custom")', rendered)
        self.assertIn(
            'o.bind("SUPER + SHIFT + D", "Yap \\"Fast\\"", '
            '{ launch = "gtk-launch yapfast.desktop" })',
            rendered,
        )

    def test_render_lua_quotes_desktop_ids_containing_spaces(self):
        rendered = manager.render_lua(
            [
                {
                    "id": "1",
                    "desktopId": "Example App",
                    "name": "Example",
                    "keys": "SUPER + E",
                    "removeKeys": [],
                    "originalKeys": "",
                }
            ]
        ).decode()
        self.assertIn("gtk-launch 'Example App.desktop'", rendered)

    def test_render_lua_uses_the_fixed_system_action_command(self):
        rendered = manager.render_lua(
            [
                {
                    "id": "entry-1",
                    "kind": "system",
                    "desktopId": "",
                    "actionId": "screenshot",
                    "name": "Take a screenshot",
                    "keys": "SUPER + SHIFT + P",
                    "removeKeys": [],
                    "originalKeys": "",
                }
            ]
        ).decode()
        self.assertIn(
            'o.bind("SUPER + SHIFT + P", "Take a screenshot", "omarchy-capture-screenshot")',
            rendered,
        )

    def test_load_records_keeps_legacy_app_records_and_system_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bindings.json"
            path.write_text(
                json.dumps(
                    [
                        {"id": "app", "desktopId": "example", "name": "Example", "keys": "SUPER + E"},
                        {
                            "id": "action",
                            "kind": "system",
                            "actionId": "lock",
                            "name": "Lock the screen",
                            "keys": "SUPER + SHIFT + L",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            with patch.object(manager, "database_file", return_value=path):
                records = manager.load_records()

        self.assertEqual([record["kind"] for record in records], ["application", "system"])
        self.assertEqual(records[1]["actionId"], "lock")

    def test_uninstall_removes_only_the_managed_loader_and_keeps_user_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bindings.lua"
            menu = root / "menu.jsonc"
            menu.write_text("{\n}\n", encoding="utf-8")
            user_content = "-- my other bindings\n"
            path.write_text(user_content + "\n" + manager.LOADER_CONTENT + "\n", encoding="utf-8")
            with (
                patch.object(manager, "bindings_file", return_value=path),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")) as reload_hyprland,
                patch.object(manager, "emit"),
            ):
                manager.uninstall()

            self.assertEqual(path.read_text(encoding="utf-8"), user_content)
            self.assertEqual(len(list((root / "backups").glob("*.bak"))), 1)
            reload_hyprland.assert_called_once_with([])

    def test_uninstall_leaves_an_unmarked_manual_require_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bindings.lua"
            menu = root / "menu.jsonc"
            menu.write_text("{\n}\n", encoding="utf-8")
            manual = 'require("hypr.omarchy-keybindings")\n'
            path.write_text(manual, encoding="utf-8")
            with (
                patch.object(manager, "bindings_file", return_value=path),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "emit"),
                patch.object(manager, "reload_hyprland") as reload_hyprland,
            ):
                manager.uninstall()

            self.assertEqual(path.read_text(encoding="utf-8"), manual)
            reload_hyprland.assert_not_called()

    def test_uninstall_leaves_an_edited_loader_block_but_still_cleans_menu(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bindings.lua"
            menu = root / "menu.jsonc"
            edited = manager.LOADER_CONTENT.replace(
                'require("hypr.omarchy-keybindings")',
                'require("hypr.some-other-module")',
            )
            path.write_text(edited + "\n", encoding="utf-8")
            menu.write_text("{\n  " + manager.menu_block() + "\n}\n", encoding="utf-8")
            emitted = []
            with (
                patch.object(manager, "bindings_file", return_value=path),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")),
                patch.object(manager, "emit", side_effect=emitted.append),
            ):
                manager.uninstall()

            self.assertEqual(path.read_text(encoding="utf-8"), edited + "\n")
            self.assertNotIn("setup.keybindings", menu.read_text(encoding="utf-8"))
            self.assertTrue(any("loader block was edited" in warning for warning in emitted[0]["warnings"]))

    def test_uninstall_removes_menu_block_when_loader_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            bindings.write_text("-- user bindings\n", encoding="utf-8")
            menu.write_text("{\n  " + manager.menu_block() + "\n}\n", encoding="utf-8")
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")) as reload,
                patch.object(manager, "emit"),
            ):
                manager.uninstall()

            self.assertNotIn("setup.keybindings", menu.read_text(encoding="utf-8"))
            self.assertEqual(bindings.read_text(encoding="utf-8"), "-- user bindings\n")
            reload.assert_called_once_with([])

    def test_conflict_detection_compares_case_insensitively(self):
        binds = [{"key": "d", "modmask": 65, "description": "Existing app"}]
        with patch.object(manager, "current_binds", return_value=binds):
            self.assertEqual(manager.find_conflict("SUPER + SHIFT + D", set()), "Existing app")
            self.assertEqual(
                manager.find_conflict_details("SUPER + SHIFT + D", set()),
                {
                    "keys": "SUPER + SHIFT + d",
                    "description": "Existing app",
                    "source": "hyprland",
                    "recordId": "",
                    "replaceable": True,
                },
            )

    def test_conflict_detection_can_ignore_a_binding_being_replaced(self):
        binds = [{"key": "F", "modmask": 65, "description": "File manager"}]
        with patch.object(manager, "current_binds", return_value=binds):
            self.assertEqual(
                manager.find_conflict("SUPER + SHIFT + F", {"SUPER + SHIFT + F".casefold()}),
                "",
            )

    def test_save_replacing_existing_binding_preserves_what_to_restore(self):
        binds = [{"key": "F", "modmask": 65, "description": "File manager"}]
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            entry = manager.save_app(
                "example.desktop",
                "Example",
                "SUPER + SHIFT + F",
                original_keys="SUPER + SHIFT + F",
                original_description="File manager",
            )

        self.assertEqual(entry["removeKeys"], ["SUPER + SHIFT + F"])
        self.assertEqual(entry["originalKeys"], "SUPER + SHIFT + F")
        self.assertEqual(entry["originalDescription"], "File manager")
        persist.assert_called_once()

    def test_save_rejects_a_conflict_without_persisting(self):
        binds = [{"key": "D", "modmask": 65, "description": "Existing shortcut"}]
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            with self.assertRaises(manager.ShortcutConflict):
                manager.save_app("example", "Example", "SUPER + SHIFT + D")

        persist.assert_not_called()

    def test_confirmed_system_conflict_is_replaced_and_restorable(self):
        binds = [{"key": "D", "modmask": 65, "description": "Open dashboard"}]
        conflict = {
            "keys": "SUPER + SHIFT + D",
            "description": "Open dashboard",
            "source": "hyprland",
            "recordId": "",
            "replaceable": True,
        }
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            entry = manager.save_app(
                "yapfast",
                "Yapfast",
                "SUPER + SHIFT + D",
                expected_conflict=conflict,
            )

        self.assertEqual(entry["originalKeys"], "SUPER + SHIFT + D")
        self.assertEqual(entry["originalDescription"], "Open dashboard")
        self.assertEqual(entry["removeKeys"], ["SUPER + SHIFT + D"])
        persist.assert_called_once()

    def test_conflict_confirmation_reprompts_if_the_occupied_binding_changed(self):
        binds = [{"key": "D", "modmask": 65, "description": "Open another app"}]
        stale_conflict = {
            "keys": "SUPER + SHIFT + D",
            "description": "Open dashboard",
            "source": "hyprland",
            "recordId": "",
        }
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            with self.assertRaises(manager.ShortcutConflict) as raised:
                manager.save_app(
                    "yapfast",
                    "Yapfast",
                    "SUPER + SHIFT + D",
                    expected_conflict=stale_conflict,
                )

        self.assertEqual(raised.exception.conflict["description"], "Open another app")
        persist.assert_not_called()

    def test_confirmed_managed_conflict_replaces_the_record_and_keeps_restore_keys(self):
        existing = {
            "id": "old-entry",
            "kind": "application",
            "desktopId": "old-app",
            "name": "Old app",
            "keys": "SUPER + SHIFT + D",
            "removeKeys": ["SUPER + K", "SUPER + SHIFT + D"],
            "originalKeys": "SUPER + K",
            "originalDescription": "Open terminal",
        }
        conflict = {
            "keys": "SUPER + SHIFT + D",
            "description": "Old app",
            "source": "managed",
            "recordId": "old-entry",
            "replaceable": True,
        }
        with (
            patch.object(manager, "load_records", return_value=[existing.copy()]),
            patch.object(manager, "current_binds", return_value=[
                {"key": "D", "modmask": 65, "description": "Old app"},
            ]),
            patch.object(manager, "persist") as persist,
        ):
            entry = manager.save_app(
                "yapfast",
                "Yapfast",
                "SUPER + SHIFT + D",
                expected_conflict=conflict,
            )
            saved_records = persist.call_args.args[0]

        self.assertEqual(entry["originalKeys"], "SUPER + K")
        self.assertEqual(entry["originalDescription"], "Open terminal")
        self.assertEqual(entry["removeKeys"], ["SUPER + K", "SUPER + SHIFT + D"])
        self.assertEqual([record["name"] for record in saved_records], ["Yapfast"])
        persist.assert_called_once()

    def test_confirmed_reserved_conflict_moves_the_reservation_to_the_new_shortcut(self):
        existing = {
            "id": "old-entry",
            "kind": "application",
            "desktopId": "old-app",
            "name": "Old app",
            "keys": "SUPER + SHIFT + F",
            "removeKeys": ["SUPER + K", "SUPER + SHIFT + F"],
            "originalKeys": "SUPER + K",
            "originalDescription": "Open terminal",
        }
        conflict = {
            "keys": "SUPER + K",
            "description": "Open terminal",
            "source": "reserved",
            "recordId": "old-entry",
            "replaceable": True,
        }
        with (
            patch.object(manager, "load_records", return_value=[existing.copy()]),
            patch.object(manager, "current_binds", return_value=[]),
            patch.object(manager, "persist") as persist,
        ):
            entry = manager.save_app(
                "yapfast",
                "Yapfast",
                "SUPER + K",
                expected_conflict=conflict,
            )
            saved_records = persist.call_args.args[0]

        old_entry = next(record for record in saved_records if record["id"] == "old-entry")
        self.assertEqual(old_entry["removeKeys"], ["SUPER + SHIFT + F"])
        self.assertEqual(old_entry["originalKeys"], "")
        self.assertEqual(entry["originalKeys"], "SUPER + K")
        self.assertEqual(entry["originalDescription"], "Open terminal")
        persist.assert_called_once()

    def test_save_system_action_can_replace_a_binding_reversibly(self):
        binds = [{"key": "P", "modmask": 65, "description": "Power"}]
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            entry = manager.save_system_action(
                "screenshot",
                "SUPER + SHIFT + P",
                original_keys="SUPER + SHIFT + P",
                original_description="Power",
            )

        self.assertEqual(entry["kind"], "system")
        self.assertEqual(entry["actionId"], "screenshot")
        self.assertEqual(entry["removeKeys"], ["SUPER + SHIFT + P"])
        self.assertEqual(entry["originalDescription"], "Power")
        persist.assert_called_once()

    def test_save_system_action_rejects_an_existing_conflict(self):
        binds = [{"key": "P", "modmask": 65, "description": "Existing shortcut"}]
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            with self.assertRaisesRegex(manager.ShortcutConflict, "Existing shortcut"):
                manager.save_system_action("screenshot", "SUPER + SHIFT + P")

        persist.assert_not_called()

    def test_editing_custom_binding_keeps_original_restore_chord(self):
        existing = {
            "id": "entry-1",
            "desktopId": "example",
            "name": "Example",
            "keys": "SUPER + SHIFT + F",
            "removeKeys": ["SUPER + SHIFT + B"],
            "originalKeys": "SUPER + SHIFT + B",
            "originalDescription": "Browser",
        }
        binds = [{"key": "F", "modmask": 65, "description": "Example"}]
        with (
            patch.object(manager, "load_records", return_value=[existing.copy()]),
            patch.object(manager, "current_binds", return_value=binds),
            patch.object(manager, "persist") as persist,
        ):
            entry = manager.save_app(
                "example",
                "Example",
                "SUPER + SHIFT + G",
                entry_id="entry-1",
            )

        self.assertEqual(entry["keys"], "SUPER + SHIFT + G")
        self.assertEqual(entry["originalKeys"], "SUPER + SHIFT + B")
        self.assertEqual(entry["originalDescription"], "Browser")
        self.assertEqual(entry["removeKeys"], ["SUPER + SHIFT + B", "SUPER + SHIFT + F"])
        persist.assert_called_once()

    def test_save_rejects_chord_reserved_by_another_shortcut_for_restore(self):
        existing = {
            "id": "entry-1",
            "desktopId": "example",
            "name": "Example",
            "keys": "SUPER + SHIFT + G",
            "removeKeys": ["SUPER + K"],
            "originalKeys": "SUPER + K",
            "originalDescription": "Keybindings",
        }
        with (
            patch.object(manager, "load_records", return_value=[existing]),
            patch.object(manager, "current_binds", return_value=[]),
            patch.object(manager, "persist") as persist,
        ):
            with self.assertRaisesRegex(manager.ShortcutConflict, "Keybindings"):
                manager.save_app("other-app", "Other app", "SUPER + K")

        persist.assert_not_called()

    def test_editing_missing_record_does_not_create_a_new_shortcut(self):
        with (
            patch.object(manager, "load_records", return_value=[]),
            patch.object(manager, "persist") as persist,
        ):
            with self.assertRaisesRegex(ValueError, "shortcut not found"):
                manager.save_app("example", "Example", "SUPER + D", entry_id="missing")

        persist.assert_not_called()

    def test_capture_start_temporarily_unbinds_keyboard_shortcuts(self):
        binds = [
            {"key": "M", "modmask": 65, "description": "Music"},
            {"key": "F12", "modmask": 12, "description": "Test"},
            {"key": "A", "modmask": 73, "description": "Grok"},
            {"key": "BTN_LEFT", "modmask": 0, "mouse": True},
        ]
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(manager, "state_dir", return_value=Path(directory)),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "current_binds", side_effect=[binds, []]),
                patch.object(manager.subprocess, "run") as run,
            ):
                run.return_value = subprocess.CompletedProcess(
                    ["hyprctl"], 0, "ok", ""
                )
                with patch.object(manager.subprocess, "Popen") as popen:
                    manager.capture_start()

            lua_command = run.call_args.args[0][2]
            self.assertIn("hl.unbind(chord)", lua_command)
            self.assertIn('"SUPER + SHIFT + M"', lua_command)
            self.assertIn('"CTRL + ALT + F12"', lua_command)
            self.assertIn('"SUPER + SHIFT + ALT + A"', lua_command)
            self.assertNotIn("BTN_LEFT", lua_command)
            self.assertEqual(popen.call_count, 1)
            state = json.loads((Path(directory) / "capture-session.json").read_text())
            self.assertEqual(
                state["chords"],
                ["CTRL + ALT + F12", "SUPER + ALT + SHIFT + A", "SUPER + SHIFT + M"],
            )

    def test_capture_start_reloads_configuration_if_shortcuts_cannot_be_paused(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(manager, "state_dir", return_value=Path(directory)),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(
                    manager,
                    "current_binds",
                    return_value=[{"key": "M", "modmask": 65, "description": "Music"}],
                ),
                patch.object(manager.subprocess, "run") as run,
                patch.object(manager, "reload_hyprland", return_value=(True, "")) as reload,
            ):
                run.return_value = subprocess.CompletedProcess(
                    ["hyprctl"], 1, "", "failed"
                )
                with patch.object(manager.subprocess, "Popen"):
                    with self.assertRaisesRegex(RuntimeError, "couldn't pause keyboard shortcuts"):
                        manager.capture_start()

            reload.assert_called_once_with([])
            self.assertFalse((Path(directory) / "capture-session.json").exists())

    def test_capture_stop_reloads_hyprland_and_clears_its_session(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "capture-session.json"
            state_path.write_text(
                json.dumps({"token": "capture-token", "beforeErrors": ["old warning"]}),
                encoding="utf-8",
            )
            with (
                patch.object(manager, "state_dir", return_value=Path(directory)),
                patch.object(manager, "reload_hyprland", return_value=(True, "")) as reload,
                patch.object(manager, "emit"),
            ):
                manager.capture_stop()

            reload.assert_called_once_with(["old warning"])
            self.assertFalse(state_path.exists())

    def test_capture_watchdog_restores_shortcuts_when_capture_is_abandoned(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "capture-session.json"
            state_path.write_text(
                json.dumps({"token": "capture-token", "beforeErrors": []}),
                encoding="utf-8",
            )
            with (
                patch.object(manager, "state_dir", return_value=Path(directory)),
                patch.object(manager, "CAPTURE_WATCHDOG_SECONDS", 0),
                patch.object(manager, "reload_hyprland", return_value=(True, "")) as reload,
            ):
                manager.capture_watchdog("capture-token")

            reload.assert_called_once_with([])
            self.assertFalse(state_path.exists())

    def test_setup_auto_reports_validation_failure_and_restores_all_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            generated = root / "generated.lua"
            custom = root / "custom.lua"
            original_bindings = "-- user bindings\n"
            original_menu = '{\n  "keep": true\n}\n'
            bindings.write_text(original_bindings, encoding="utf-8")
            menu.write_text(original_menu, encoding="utf-8")
            emitted = []
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "generated_file", return_value=generated),
                patch.object(manager, "custom_lua_file", return_value=custom),
                patch.object(manager, "database_file", return_value=root / "bindings.json"),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(False, "bad config")),
                patch.object(manager, "emit", side_effect=emitted.append),
            ):
                code = manager.main(["setup-auto"])

            self.assertEqual(code, 1)
            self.assertFalse(emitted[0]["ok"])
            self.assertIn("bad config", emitted[0]["message"])
            self.assertEqual(bindings.read_text(encoding="utf-8"), original_bindings)
            self.assertEqual(menu.read_text(encoding="utf-8"), original_menu)
            self.assertFalse(generated.exists())
            self.assertFalse(custom.exists())

    def test_setup_auto_creates_managed_files_from_saved_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            generated = root / "generated.lua"
            custom = root / "custom.lua"
            database = root / "bindings.json"
            bindings.write_text("-- user bindings\n", encoding="utf-8")
            menu.write_text("{\n}\n", encoding="utf-8")
            database.write_text(
                json.dumps(
                    [
                        {
                            "id": "entry-1",
                            "kind": "application",
                            "desktopId": "example",
                            "name": "Example",
                            "keys": "SUPER + E",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            emitted = []
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "generated_file", return_value=generated),
                patch.object(manager, "custom_lua_file", return_value=custom),
                patch.object(manager, "database_file", return_value=database),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")),
                patch.object(manager, "emit", side_effect=emitted.append),
            ):
                code = manager.main(["setup-auto"])

            self.assertEqual(code, 0)
            self.assertTrue(emitted[0]["ok"])
            self.assertIn(manager.LOADER_CONTENT, bindings.read_text(encoding="utf-8"))
            self.assertIn(manager.menu_block(), menu.read_text(encoding="utf-8"))
            self.assertTrue(custom.exists())
            self.assertIn(
                'o.bind("SUPER + E", "Example", { launch = "gtk-launch example.desktop" })',
                generated.read_text(encoding="utf-8"),
            )

    def test_install_rolls_back_menu_and_custom_lua_on_validation_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            generated = root / "generated.lua"
            custom = root / "custom.lua"
            original_bindings = "-- user bindings\n"
            original_menu = '{\n  "keep": true\n}\n'
            bindings.write_text(original_bindings, encoding="utf-8")
            menu.write_text(original_menu, encoding="utf-8")
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "generated_file", return_value=generated),
                patch.object(manager, "custom_lua_file", return_value=custom),
                patch.object(manager, "database_file", return_value=root / "bindings.json"),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(False, "bad config")),
            ):
                with self.assertRaisesRegex(RuntimeError, "bad config"):
                    manager.install()

            self.assertEqual(bindings.read_text(encoding="utf-8"), original_bindings)
            self.assertEqual(menu.read_text(encoding="utf-8"), original_menu)
            self.assertFalse(generated.exists())
            self.assertFalse(custom.exists())

    def test_setup_handles_comment_only_menu_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            generated = root / "generated.lua"
            custom = root / "custom.lua"
            database = root / "bindings.json"
            bindings.write_text("-- user bindings\n", encoding="utf-8")
            menu.write_text("// menu header only\n// more comments\n", encoding="utf-8")
            emitted = []
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "generated_file", return_value=generated),
                patch.object(manager, "custom_lua_file", return_value=custom),
                patch.object(manager, "database_file", return_value=database),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")),
                patch.object(manager, "emit", side_effect=emitted.append),
            ):
                code = manager.main(["setup-auto"])

            self.assertEqual(code, 0)
            content = menu.read_text(encoding="utf-8")
            self.assertIn("// menu header only", content)
            self.assertIn('"setup.keybindings"', content)
            parsed = manager.parse_jsonc(content)
            self.assertIn("setup.keybindings", parsed)

    def test_setup_handles_menu_file_with_leading_comments_and_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            generated = root / "generated.lua"
            custom = root / "custom.lua"
            database = root / "bindings.json"
            bindings.write_text("-- user bindings\n", encoding="utf-8")
            menu.write_text(
                '{\n  // Extend menu\n  "about": {"label": "About"}\n}\n',
                encoding="utf-8",
            )
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "generated_file", return_value=generated),
                patch.object(manager, "custom_lua_file", return_value=custom),
                patch.object(manager, "database_file", return_value=database),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")),
                patch.object(manager, "emit"),
            ):
                code = manager.main(["setup-auto"])

            self.assertEqual(code, 0)
            content = menu.read_text(encoding="utf-8")
            parsed = manager.parse_jsonc(content)
            self.assertIn("about", parsed)
            self.assertIn("setup.keybindings", parsed)

    def test_setup_restores_menu_when_resulting_jsonc_is_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bindings = root / "bindings.lua"
            menu = root / "menu.jsonc"
            generated = root / "generated.lua"
            custom = root / "custom.lua"
            database = root / "bindings.json"
            original_menu = '{\n  "keep": true\n}\n'
            bindings.write_text("-- user bindings\n", encoding="utf-8")
            menu.write_text(original_menu, encoding="utf-8")
            emitted = []
            with (
                patch.object(manager, "bindings_file", return_value=bindings),
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "generated_file", return_value=generated),
                patch.object(manager, "custom_lua_file", return_value=custom),
                patch.object(manager, "database_file", return_value=database),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "config_errors", return_value=[]),
                patch.object(manager, "reload_hyprland", return_value=(True, "")),
                patch.object(manager, "validate_menu_content", side_effect=RuntimeError("menu JSONC is invalid")),
                patch.object(manager, "emit", side_effect=emitted.append),
            ):
                code = manager.main(["setup-auto"])

            self.assertEqual(code, 1)
            self.assertFalse(emitted[0]["ok"])
            self.assertIn("invalid", emitted[0]["message"])
            self.assertEqual(menu.read_text(encoding="utf-8"), original_menu)
            self.assertEqual(bindings.read_text(encoding="utf-8"), "-- user bindings\n")

    def test_parse_jsonc_supports_comments_trailing_commas_and_strings(self):
        payload = """
        {
          // line comment
          "a": "http://example.com // not a comment",
          "b": [1, 2,],
          /* block
             comment */
          "c": {"nested": true,},
        }
        """
        self.assertEqual(
            manager.parse_jsonc(payload),
            {"a": "http://example.com // not a comment", "b": [1, 2], "c": {"nested": True}},
        )

    def test_ensure_menu_entries_preserves_empty_object(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            menu = root / "menu.jsonc"
            menu.write_text("{\n}\n", encoding="utf-8")
            with (
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
            ):
                changed = manager.ensure_menu_entries()

            self.assertTrue(changed)
            parsed = manager.parse_jsonc(menu.read_text(encoding="utf-8"))
            self.assertIn("setup.keybindings", parsed)

    def test_remove_menu_entries_refuses_to_publish_invalid_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            menu = root / "menu.jsonc"
            menu.write_text("{\n  " + manager.menu_block() + "\n}\n", encoding="utf-8")
            with (
                patch.object(manager, "menu_file", return_value=menu),
                patch.object(manager, "backup_dir", return_value=root / "backups"),
                patch.object(manager, "validate_menu_content", side_effect=RuntimeError("menu JSONC is invalid")),
            ):
                removed, warning = manager.remove_menu_entries()

            self.assertFalse(removed)
            self.assertIn("invalid", warning)
            self.assertIn("setup.keybindings", menu.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
