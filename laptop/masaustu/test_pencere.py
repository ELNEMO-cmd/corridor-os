import unittest
from pencere import command, reachable, grab, landing, roomy, overlap, place, saved, windows, Manager

AREA = (0, 0, 1441, 900)


def node(cid=7, app="editor", marks=()):
    return dict(type="con", id=cid, app_id=app, marks=marks,
                rect=dict(x=85, y=60, width=900, height=700))


class WindowTests(unittest.TestCase):
    def test_geometry(self):
        self.assertEqual(place(AREA, "left"), (0, 0, 720, 900))
        self.assertEqual(place(AREA, "right"), (720, 0, 721, 900))
        self.assertEqual(place(AREA, size=(301, 200)), (570, 350, 301, 200))
        self.assertEqual(place(AREA), (129, 72, 1182, 756))
        self.assertNotEqual(place(AREA), place(AREA, index=1))

    def test_pull(self):
        x, y, w, h = grab(AREA, AREA, (100, 80, 700, 500), 1200)
        self.assertEqual((w, h), (700, 500))
        self.assertTrue(x < 1200 < x + w)       # the pointer still holds the title
        self.assertEqual([landing(AREA, *p) for p in ((600, 0), (0, 400), (1439, 400), (600, 400))],
                         ['max', 'left', 'right', None])

    def test_reachable(self):
        self.assertTrue(reachable(AREA, (-300, 100, 800, 500)))      # parked half outside on purpose
        for box in ((-790, 100, 800, 500), (1500, 100, 800, 500), (100, -40, 800, 500), (100, 890, 800, 500), (0, 0, 1700, 500)):
            self.assertFalse(reachable(AREA, box))

    def test_smaller_screen(self):
        self.assertEqual(roomy(AREA, (0, 0, 1700, 500))[2], AREA[2])
        self.assertIn('resize set width 500 px height 300 px, move absolute position 941 px 600 px',
                      command(("1",7), (dict(node(), rect=dict(x=1200, y=700, width=500, height=300), deco_rect={}),True,AREA), "fit"))

    def test_roomy(self):
        self.assertEqual(roomy(AREA, AREA), place(AREA))
        x, y, w, h = roomy(AREA, (-113, 322, 1181, 727))
        self.assertTrue(x >= AREA[0] and y + h <= AREA[1] + AREA[3])
        self.assertEqual((w, h), (1181, 727))

    def test_overlap(self):
        for boxes, expected in (([], (False, False)), ([AREA], (True, True)),
                                ([(10, 54, 100, 846)], (True, False)),
                                ([(110, 55, 500, 725)], (False, False)),
                                ([(110, 55, 500, 726)], (False, True))):
            self.assertEqual(overlap(AREA, boxes, (1000, 120)), expected)

    def test_protection(self):
        spaces = [dict(type="workspace", name=name, rect=node()["rect"],
                       nodes=[node(), node(8, "org.corridor.Home"),
                              node(9, "corridor-windows"), node(10, "corridor-zorin")])
                  for name in ("ultra", "1", "windows", "zorin", '1";kill')]
        self.assertEqual(list(dict(windows(dict(nodes=[dict(nodes=spaces)])))), [("1", 7)])
        for key in (('1";kill', 7), ("1", True), ("1", 8)):
            with self.assertRaises(ValueError):
                command(key, (node(), True, AREA), "close")

    def test_restore_after_restart(self):
        n = node()
        def act(action):
            return command(("2", 7), (n, True, AREA), action)
        self.assertIn("mark --add _mini_7_2, move scratchpad", act("min"))
        for action in ("left", "max", "right"):
            line = act(action)
            n = node(marks=[line.split("mark --add ")[1].split(",")[0]])
            n["rect"].update(x=0, width=720)
            self.assertEqual(saved(n)[2], (85, 60, 900, 700))
        self.assertIn("width 900 px height 700 px, move absolute position 85 px 60 px", act("restore"))
        self.assertIsNone(saved(node(marks=["_ada_7_max_1_2_3_4;kill"]))[0])

    def test_dialog_and_tiled(self):
        self.assertIn("move position center", command(("1",7), (node(),True,AREA), "dialog"))
        self.assertIn("floating enable", command(("1",7), (node(),False,AREA), "open"))

    def test_fragmented_ipc(self):
        manager = Manager.__new__(Manager)
        class Stream:
            def recv(self, size):
                return b"x"
        manager.sock = Stream()
        self.assertEqual(manager.read(5), b"xxxxx")


class ManagerTests(unittest.TestCase):
    def test_stale_focus(self):
        from unittest.mock import Mock
        m = Manager.__new__(Manager)
        m.blocked = set()
        m.run = Mock()
        active = node()
        active["focused"] = True
        tree = dict(nodes=[dict(nodes=[dict(type="workspace", name="2",
                    rect=active["rect"], floating_nodes=[active])])])
        m.ipc = Mock(return_value=tree)
        m.act("close", ("1", 7))
        m.run.assert_not_called()
        m.ipc.side_effect = [tree, {"name":"default"}, [{"focused":True, "name":"1"}]]
        m.act("close", ("2", 7))
        m.run.assert_not_called()
