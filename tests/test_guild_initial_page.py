import gc
import json
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from guild_initial_page import GuildInitialPage
from liming_maze_assistant import ConfigManager


class GuildInitialPageTests(unittest.TestCase):
    """Exercise the real portrait controls without touching installed settings."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.temp = tempfile.TemporaryDirectory()
        self.cfg = ConfigManager(Path(self.temp.name) / "liming_maze_config.json")
        self.saved_path = self.cfg.section_paths["guild_initial"]
        self.save_count = 0
        self.thumbnail_calls = []
        self.cfg.data["autopcr"]["guild_id"] = 3
        save_guilds = self.cfg.save_guild_initial_profiles

        def save():
            self.save_count += 1
            save_guilds()

        self.cfg.save_guild_initial_profiles = save
        self.page = GuildInitialPage(self.root, config=self.cfg, thumbnail=self.thumbnail)
        self.page.pack(fill="both", expand=True)
        self.root.update()

    def tearDown(self):
        self.root.update_idletasks()
        self.root.destroy()
        self.page = self.root = None
        self.cfg = None
        gc.collect()
        self.temp.cleanup()

    def thumbnail(self, role, size, master):
        self.thumbnail_calls.append((role["name"], size))
        photo = tk.PhotoImage(master=master, width=size[0], height=size[1])
        photo.put("#b9cedf", to=(0, 0, size[0], size[1]))
        return photo

    def choose(self, guild_id):
        profile = next(profile for profile in self.page.profiles if profile["guild_id"] == guild_id)
        self.page.tree.selection_set(str(profile["id"]))
        self.page._select_guild()
        self.root.update()

    def persisted_profile(self, guild_id):
        saved = json.loads(self.saved_path.read_text(encoding="utf-8"))
        return next(profile for profile in saved["guild_initial_profiles"]
                    if profile["guild_id"] == guild_id)

    @staticmethod
    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from GuildInitialPageTests.descendants(child)

    def test_builtin_guilds_match_opening_choices_and_select_target(self):
        from labyrinth_guilds import GUILD_NAMES
        self.assertEqual([self.page.tree.item(row, "text") for row in self.page.tree.get_children()],
                         list(GUILD_NAMES))
        self.assertEqual(self.page.current_profile["guild_id"], 3)
        self.assertEqual(self.page.title_var.get(), "咲恋救济院")
        widgets = list(self.descendants(self.page))
        self.assertFalse(any(isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox)) for widget in widgets))
        texts = [str(widget.cget("text")) for widget in widgets if "text" in widget.keys()]
        for removed_text in ("当前实战公会", "保存当前公会", "新增公会", "删除公会"):
            self.assertFalse(any(removed_text in text for text in texts))

    def test_portraits_are_visible_and_selected_slots_get_small_portraits(self):
        self.assertGreaterEqual(len(self.page.cards), 4)
        for _name, button in self.page.cards:
            self.assertTrue(button.cget("image"))
        name, button = self.page.cards[0]
        button.invoke()
        self.assertIn((name, (76, 76)), self.thumbnail_calls)
        self.assertIn((name, (42, 42)), self.thumbnail_calls)
        self.assertTrue(self.page.slots[0].cget("image"))
        self.assertIn(name, self.page.slots[0].cget("text"))

    def test_clicks_limit_to_three_and_clicking_again_cancels(self):
        cards = self.page.cards[:4]
        for _name, button in cards[:3]:
            button.invoke()
        self.assertEqual(self.page.selected, [name for name, _button in cards[:3]])
        saves_after_three = self.save_count
        cards[3][1].invoke()
        self.assertEqual(self.save_count, saves_after_three)
        self.assertEqual(self.page.count_var.get(), "已选 3/3")
        self.assertIn("已选满3名", self.page.status_var.get())
        cards[1][1].invoke()
        cards[3][1].invoke()
        self.assertEqual(self.page.selected, [cards[0][0], cards[2][0], cards[3][0]])
        self.assertEqual(self.persisted_profile(3)["roles"], self.page.selected)

    def test_guilds_keep_independent_selections_when_switched_and_reopened(self):
        first_name = self.page.cards[0][0]
        self.page.cards[0][1].invoke()
        self.choose(1)
        self.assertEqual(self.page.selected, [])
        second_name = self.page.cards[1][0]
        self.page.cards[1][1].invoke()
        self.choose(3)
        self.assertEqual(self.page.selected, [first_name])
        self.assertEqual(self.persisted_profile(3)["roles"], [first_name, "", ""])
        self.assertEqual(self.persisted_profile(1)["roles"], [second_name, "", ""])
        self.page.destroy()
        self.cfg.data.update(json.loads(self.saved_path.read_text(encoding="utf-8")))
        self.page = GuildInitialPage(self.root, config=self.cfg, thumbnail=self.thumbnail)
        self.assertEqual(self.page.selected, [first_name])
        self.choose(1)
        self.assertEqual(self.page.selected, [second_name])

    def test_selected_slot_removes_role_and_clear_saves_empty_slots(self):
        names = [name for name, _button in self.page.cards[:3]]
        for _name, button in self.page.cards[:3]:
            button.invoke()
        self.page.slots[1].invoke()
        self.assertEqual(self.page.selected, [names[0], names[2]])
        self.page.clear_selection()
        self.assertEqual(self.page.selected, [])
        self.assertEqual(self.persisted_profile(3)["roles"], ["", "", ""])
        self.assertEqual(self.page.count_var.get(), "已选 0/3")
        self.assertTrue(all(not button.cget("image") for button in self.page.slots))

    def test_enabled_checkbox_persists_per_guild(self):
        checkbox = next(widget for widget in self.descendants(self.page)
                        if isinstance(widget, ttk.Checkbutton))
        self.page.cards[0][1].invoke()
        selected = list(self.page.selected)
        checkbox.invoke()
        self.assertFalse(self.persisted_profile(3)["enabled"])
        self.assertEqual(self.page.tree.set(str(self.page.current_profile["id"]), "count"), "停用")
        self.choose(1)
        self.assertTrue(self.page.enabled_var.get())
        self.choose(3)
        self.assertFalse(self.page.enabled_var.get())
        self.assertEqual(self.page.selected, selected)
        checkbox.invoke()
        self.assertTrue(self.persisted_profile(3)["enabled"])

    def test_portrait_grid_reflows_at_narrow_and_wide_widths(self):
        self.page.cards[0][1].invoke()
        selected = list(self.page.selected)
        self.page._resize(SimpleNamespace(width=250))
        narrow_rows = {int(button.grid_info()["row"]) for _name, button in self.page.cards}
        self.page._resize(SimpleNamespace(width=850))
        wide_rows = {int(button.grid_info()["row"]) for _name, button in self.page.cards}
        self.assertGreater(len(narrow_rows), len(wide_rows))
        self.assertEqual(self.page.selected, selected)
        self.page._resize(SimpleNamespace(width=90))
        self.assertTrue(all(int(button.grid_info()["column"]) == 0 for _name, button in self.page.cards))
        self.assertEqual(len({int(button.grid_info()["row"]) for _name, button in self.page.cards}),
                         len(self.page.cards))

    def test_missing_thumbnail_keeps_selectable_name_fallback(self):
        self.page.thumbnail = lambda *_args: None
        self.page.refresh_roles()
        name, button = self.page.cards[0]
        self.assertFalse(button.cget("image"))
        self.assertIn(name, button.cget("text"))
        button.invoke()
        self.assertEqual(self.page.selected, [name])
        self.assertIn(name, self.page.slots[0].cget("text"))

    def test_saving_page_seven_does_not_write_other_page_files(self):
        before = {path: path.read_bytes() for section, path in self.cfg.section_paths.items()
                  if section != "guild_initial"}
        self.page.cards[0][1].invoke()
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)
        reopened = ConfigManager(Path(self.temp.name) / "liming_maze_config.json")
        self.assertEqual(reopened.data["guild_initial_profiles"][2]["roles"],
                         [self.page.selected[0], "", ""])

    def test_new_guild_portraits_save_three_and_restore_after_reopening(self):
        for guild in (6, 7, 8, 9, 10):
            with self.subTest(guild=guild):
                self.choose(guild)
                names = [name for name, _button in self.page.cards[-3:]]
                for _name, button in self.page.cards[-3:]:
                    button.invoke()
                self.assertEqual(self.persisted_profile(guild)['roles'], names)
                self.choose(1)
                self.choose(guild)
                self.assertEqual(self.page.selected, names)
                reopened = ConfigManager(Path(self.temp.name) / 'liming_maze_config.json')
                self.assertEqual(reopened.data['guild_initial_profiles'][guild - 1]['roles'], names)

    def test_save_error_is_reported_without_claiming_success(self):
        before = self.saved_path.read_bytes()
        with patch.object(self.cfg, "save_guild_initial_profiles", side_effect=OSError("disk full")), \
                patch("guild_initial_page.messagebox.showerror") as show_error:
            self.page.cards[0][1].invoke()
        self.assertEqual(self.saved_path.read_bytes(), before)
        self.assertIn("保存失败", self.page.status_var.get())
        self.assertNotIn("已自动保存", self.page.status_var.get())
        show_error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
