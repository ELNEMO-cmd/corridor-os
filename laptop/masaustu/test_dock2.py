"""No display, GI, user files or Sway connection needed."""
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import dock2
from dock2 import (App, Catalog, Dock, Window, command_for, cycle, groups, icon_for,
                   menu_actions, scan, Sway, BINDINGS, switch_order)


def leaf(cid, app, **kwargs):
    return dict(type="con", id=cid, app_id=app, **kwargs)


def workspace(name, *nodes, **kwargs):
    return dict(type="workspace", name=name, nodes=list(nodes), **kwargs)


class DockTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog([
            ("org.demo.Paper.desktop", "Paper", "paper.svg", "paper-editor"),
            ("Alacritty.desktop", "Alacritty", "Alacritty", "Alacritty"),
            ("brave-browser.desktop", "Brave", "brave-browser", "Brave-browser"),
        ])
        self.paper = self.catalog.resolve("PAPER-EDITOR")
        self.windows = [Window(3, "1", self.paper, "A"),
                        Window(4, "2", self.paper, "B", True, pid=66),
                        Window(5, "2", self.paper, "C")]

    def test_mix_wayland_xwayland_and_pins(self):
        tree = dict(nodes=[
            workspace("2", leaf(8, "com.brave.Browser"), leaf(6, "brave-browser"),
                      leaf(10, "org.demo.Paper"), floating_nodes=[
                          leaf(2, None, window_properties={"class": "Paper-Editor"})]),
            workspace("3", leaf(1, "org.alacritty.Alacritty"))])
        result = groups(scan(tree, self.catalog)[0], ["alacritty", "brave-browser"])
        self.assertEqual(list(result), ["alacritty", "brave-browser", "org.demo.paper"])
        self.assertEqual([w.cid for w in result["org.demo.paper"]], [2, 10])
        self.assertEqual(len(result["brave-browser"]), 2)
        self.assertEqual(groups([]), {})

    def test_only_host_leaves_and_fullscreen_parent(self):
        tree = dict(nodes=[workspace(ws, leaf(i, "demo"))
                           for i, ws in enumerate(("ultra", "zorin", "windows", "0", "1a"), 1)])
        tree["nodes"].append(workspace("1", leaf(7, "org.corridor.Home"),
            leaf(8, "corridor-windows"), leaf(9, "bad", window_properties={"instance": "corridor-zorin"}),
            leaf(10, "scratch", scratchpad_state="changed"), leaf(11, None),
            leaf(12, None, nodes=[leaf(13, "Paper", name="  Test\n <x> ")], fullscreen_mode=1)))
        wins, full, _ = scan(tree, self.catalog)
        self.assertEqual([w.cid for w in wins], [13])
        self.assertEqual(wins[0].title, "Test <x>")
        self.assertEqual(full, {"1"})
        self.assertTrue(wins[0].full)

    def test_empty_workspaces_and_switch_preserve_page_and_widgets(self):
        dock = Dock.__new__(Dock)
        dock.sway, dock.shell, dock.display = Mock(), Mock(), Mock()
        dock.display.get_monitors.return_value.get_item.return_value.get_geometry.return_value.width = 1440
        dock.ws, dock.selection, dock.popup = "1", [], None
        dock.catalog, dock.recent, dock.signature = self.catalog, [], None
        dock.rebuild, dock.update_tile = Mock(), Mock()
        dock.locations = {"home": Mock(), "desktops": Mock()}
        dock.page, dock.pins = 0, []
        for ws in ("ultra", "1", "3"):
            dock.sway.workspace.return_value = ws
            dock.sway.msg.return_value = workspace(ws)
            dock.refresh()
            dock.shell.set_visible.assert_called_with(True)
        dock.rebuild.assert_called_once_with([], 0)
        dock.locations["home"].add_css_class.assert_called_once_with("current")
        dock.pins = [str(i) for i in range(10)]
        dock.catalog.apps.update({key: App(key, key) for key in dock.pins})
        dock.page = 1
        dock.draw()
        dock.sway.workspace.return_value = "ultra"
        dock.refresh()
        self.assertEqual(dock.page, 1)
        self.assertEqual(dock.rebuild.call_count, 2)

    def test_shared_pins_reload_and_unpin_running_app(self):
        dock = Dock.__new__(Dock)
        dock.catalog, dock.pins, dock.signature = self.catalog, (), ()
        dock.desktops = {"Alacritty.desktop": Mock(), self.paper.desktop: Mock()}
        dock.draw = Mock()
        source = Mock()
        catalog = source.AppCatalog.return_value
        catalog.apps = dock.desktops
        with patch.dict("sys.modules", home_apps=source):
            catalog.pins = [self.paper.desktop, "Alacritty.desktop"]
            dock.reload_pins()
            dock.reload_pins()
            dock.draw.assert_called_once()
            self.assertEqual(list(groups(self.windows, dock.pins)), [self.paper.key, "alacritty"])
            catalog.pins = ["Alacritty.desktop"]
            dock.reload_pins()
            self.assertEqual(list(groups(self.windows, dock.pins)), ["alacritty", self.paper.key])
            self.assertEqual(dock.draw.call_count, 2)

    def test_home_actions_switch_before_dispatch(self):
        dock = Dock.__new__(Dock)
        dock.sway, dock.ws = Mock(), "3"
        dock.sway.workspace.return_value = "3"
        with patch("dock2.subprocess.Popen") as spawn:
            for action in ("settings", "shortcuts", "system"):
                dock.sway.command.reset_mock()
                spawn.side_effect = lambda argv: dock.sway.command.assert_called_once_with(
                    "workspace --no-auto-back-and-forth ultra")
                dock.navigate(action)
                spawn.assert_called_with(["gapplication", "action", "org.corridor.Home", action])

    def test_focus_cycles_and_wraps(self):
        self.assertEqual(cycle(self.windows, "2", []).cid, 5)
        items = [replace(w, focused=w.cid == 5) for w in self.windows]
        self.assertEqual(cycle(items, "2", []).cid, 3)
        items = [replace(w, focused=False) for w in items]
        self.assertEqual(cycle(items, "2", [3, 5, 4]).cid, 5)

    def test_desktop_and_icon_priority(self):
        self.assertEqual(self.paper.desktop, "org.demo.Paper.desktop")
        self.assertEqual(icon_for(self.paper, {"paper", "org.demo.paper"}.__contains__, None),
                         ("theme", "paper"))
        app = App("demo", "Örnek", "/icons/a.png")
        self.assertEqual(icon_for(app, lambda _: False, lambda _: True), ("file", app.icon))
        self.assertEqual(icon_for(app, lambda _: False, lambda _: False), ("badge", "Ö"))
        self.assertEqual(icon_for(app, {"demo"}.__contains__, lambda _: False), ("theme", "demo"))
        self.assertEqual(icon_for(App("a", ""), lambda _: False, None), ("badge", "?"))

    def test_menu_and_targets(self):
        rows = menu_actions(self.paper, self.windows, "2", [])
        self.assertEqual([key for key, *_ in rows],
                         ["focus"] * 3 + ["new", "left", "right", "full", "close"])
        self.assertEqual([r[2] for r in rows[:3]], self.windows)
        self.assertTrue(all(w == self.windows[1] for _, _, w in rows[-4:]))
        self.assertEqual(menu_actions(self.catalog.resolve("Alacritty"), [], "1", []),
                         [("new", "New window", None)])

    def test_targeted_actions_and_snap(self):
        win = self.windows[1]
        rect = dict(x=100, y=55, width=1441, height=752)
        prefix = f'[con_id=4 pid={win.pid} workspace="^2$"] '
        self.assertEqual(command_for("focus", win), prefix + "focus")
        self.assertEqual(command_for("close", win), prefix + "kill")
        self.assertEqual(command_for("full", win), prefix + "focus, fullscreen toggle")
        self.assertIn("width 720 px height 752 px, move absolute position 100 px 55 px",
                      command_for("left", win, rect))
        self.assertIn("width 721 px height 752 px, move absolute position 820 px 55 px",
                      command_for("right", win, rect))
        for bad in (replace(win, ws="2; kill"), replace(win, cid=-1), replace(win, ws="ultra")):
            with self.assertRaises(ValueError):
                command_for("close", bad)
        with self.assertRaises(ValueError):
            command_for("kill", win, rect)

    def test_marked_scratchpad(self):
        tree = workspace("__i3_scratch", floating_nodes=[
            leaf(7, "paper-editor", scratchpad_state="changed", marks=["_mini_7_3"]),
            leaf(8, "paper-editor", marks=["_mini_7_3"]),
            leaf(9, "paper-editor", marks=["_mini_9_3;kill"]),
            leaf(12, "corridor-zorin", marks=["_mini_12_3"])])
        wins, _, _ = scan(tree, self.catalog)
        self.assertEqual(len(wins), 1)
        win = wins[0]
        self.assertTrue(win.mini)
        self.assertEqual(win.ws, "3")
        cmd = command_for("focus", win)
        self.assertIn('con_id=7 con_mark="^_mini_7_3$"', cmd)
        self.assertIn('move container to workspace number 3', cmd)
        self.assertIn('workspace="^3$" con_mark="^_mini_7_3$"', cmd)
        with self.assertRaises(ValueError):
            command_for("close", win)

    def test_stale_menu_does_not_close_replacement(self):
        dock = Dock.__new__(Dock)
        dock.catalog, dock.sway, dock.ws, dock.popup = self.catalog, Mock(), "2", None
        dock.sway.workspace.return_value = "2"
        for ws, pid in (("2", 99), ("3", 66)):
            dock.sway.msg.return_value = workspace(ws, leaf(4, "paper-editor", pid=pid))
            dock.act("close", self.windows[1])
            dock.sway.command.assert_not_called()

    def test_binding_guard_and_cleanup(self):
        sway = Sway.__new__(Sway)
        sway.external = False
        sway.installed, sway.command = [], Mock()
        sway.workspace = Mock(return_value="")
        sway.bind()
        sway.command.assert_not_called()
        sway.workspace.return_value = "2"
        sway.msg = Mock(return_value={"name": "default", "config": "bindsym Mod1+F4 nop"})
        sway.bind()
        self.assertEqual(sway.installed, list(BINDINGS))
        sway.unbind()
        self.assertEqual(sway.installed, [])
        sway.command.reset_mock()
        sway.msg.return_value = {"name": "default", "config": "bindsym Mod1+Tab exec another-switcher"}
        with patch("dock2.warn") as warning:
            sway.bind()
            warning.assert_called_once()
        sway.command.assert_not_called()

    def test_no_monitor_during_reconfiguration(self):
        dock = Dock.__new__(Dock)
        dock.display, dock.sway, dock.enabled = Mock(), Mock(), True
        dock.display.get_monitors.return_value.get_item.return_value = None
        dock.windows, dock.selection = self.windows, []
        dock.draw()
        dock.step(1)
        self.assertEqual(dock.selection, [])

    def test_switcher_without_keyboard_enter_releases_grab(self):
        dock = Dock.__new__(Dock)
        dock.sway, dock.picker, dock.display, dock.act = Mock(), Mock(), Mock(), Mock()
        dock.selection, dock.index = self.windows, 0
        with patch.multiple(dock2, Gtk=Mock(), Layer=Mock(), GLib=Mock(), create=True), \
                patch.object(dock2.time, "monotonic", side_effect=[10, 11, 13]):
            dock.open_overlay()
            dock.overlay.is_active.return_value = False
            dock2.GLib.timeout_add.assert_called_once_with(50, dock.check_alt)
            handle, overlay = dock.alt_timer, dock.overlay
            self.assertTrue(dock.check_alt())
            self.assertFalse(dock.check_alt())
            dock2.GLib.source_remove.assert_called_once_with(handle)
            overlay.destroy.assert_called_once()
            self.assertEqual(dock.alt_timer, 0)
            dock.act.assert_not_called()

    def test_reveal_does_not_repeat_if_already_hidden_again(self):
        dock = Dock.__new__(Dock)
        dock.strip, dock.away = Mock(), True
        self.assertFalse(dock.reveal_strip())
        dock.strip.remove_css_class.assert_not_called()
        dock.away = False
        self.assertFalse(dock.reveal_strip())
        dock.strip.remove_css_class.assert_called_once_with("away")

    def test_select_then_cancel_or_commit(self):
        dock = Dock.__new__(Dock)
        dock.sway, dock.picker, dock.overlay = Mock(), Mock(), Mock()
        dock.display, dock.act = Mock(), Mock()
        order = switch_order(self.windows, [5, 4, 3])
        self.assertEqual([w.cid for w in order], [4, 5, 3])
        dock.selection, dock.index = order, 1
        dock2.Layer = Mock()
        dock.finish(False)
        dock.overlay = Mock()
        dock.act.assert_not_called()
        dock.selection = order
        dock.finish(True)
        dock.finish(True)
        dock.act.assert_called_once_with("focus", self.windows[2])

    def test_visibility_and_no_automatic_window_actions(self):
        dock = Dock.__new__(Dock)
        dock.ws, dock.selection, dock.popup = "2", [], None
        dock.catalog, dock.sway, dock.shell, dock.draw = self.catalog, Mock(), Mock(), Mock()
        for ws, full, visible in (("2", False, True), ("2", True, False), ("", False, False),
                                  ("ultra", False, True), ("ultra", True, False), ("windows", False, False),
                                  ("zorin", False, False), ("4", False, True)):
            dock.sway.workspace.return_value = ws
            dock.sway.msg.return_value = workspace(ws, leaf(12, "Alacritty", fullscreen_mode=full))
            dock.refresh()
            dock.shell.set_visible.assert_called_with(visible)
            dock.sway.command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
