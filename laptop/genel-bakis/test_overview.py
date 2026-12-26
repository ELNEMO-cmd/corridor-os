import unittest
from unittest.mock import Mock, patch
import overview
import core
from overview import spread, selection, drop_action, hit


class OverviewTests(unittest.TestCase):
    def test_reopen_ignores_previous_read_and_preview(self):
        view = overview.Overview.__new__(overview.Overview)
        view.demo, view.open, view.dirty = True, True, False
        view.win, view.area, view.animate, view.pool = Mock(), Mock(), Mock(), Mock()
        view.core, view.timer, view.error_until = core, 42, 0
        view.state = core.State((core.Desktop(1, "", (), True),), "1")
        old, shot, new = Mock(), Mock(), Mock()
        view.loading, view.pending, view.cache = old, {"a": shot}, {"a": "old"}
        with patch.object(overview, "GLib", create=True):
            view.hide()
            self.assertFalse(view.cache)
            self.assertFalse(view.pending)
            view.event("toggle")
            view.loaded(old)
            old.result.assert_not_called()
            view.loading.result.return_value = core.State(
                (core.Desktop(1, "", ()), core.Desktop(2, "", (), True)), "2")
            view.loaded(view.loading)
            self.assertEqual(view.current, 2)
            view.pending["a"] = new
            view.received("a", shot)
            self.assertIs(view.pending["a"], new)
            self.assertFalse(view.cache)
            new.cancelled.return_value = False
            new.result.return_value = "fresh"
            view.received("a", new)
            self.assertEqual(view.cache, {"a": "fresh"})

    def test_late_action_does_not_close_new_overview(self):
        view = overview.Overview.__new__(overview.Overview)
        view.core, view.pool, view.hide = Mock(), Mock(), Mock()
        view.open, view.opening = True, object()
        with patch.object(overview, "GLib", create=True) as glib:
            view.act("go", 1)
            view.pool.submit.call_args.args[0]()
            complete, callback = glib.idle_add.call_args.args
            view.opening = object()
            complete(callback)
            view.hide.assert_not_called()

    def test_spread(self):
        for count in range(1,13):
            for ratios in ([1.6]*count, ([.45,2.4,1]*4)[:count]):
                boxes = spread(ratios,1328,613)
                self.assertEqual(len(boxes),count)
                for i,(x,y,w,h) in enumerate(boxes):
                    self.assertAlmostEqual(w/h,ratios[i])
                    self.assertTrue(x>=0 and y>=0 and x+w<=1328 and y+h+35<=613)
                    for a,b,c,d in boxes[:i]:
                        self.assertTrue(x+w<=a or a+c<=x or y+h+35<=b or b+d+35<=y)

    def test_selection(self):
        boxes = {1:(0,0,20,20),2:(50,0,20,20),3:(25,50,20,20)}
        self.assertEqual(selection(boxes,1,"Right"),2)
        self.assertEqual(selection(boxes,2,"Down"),3)
        self.assertEqual(selection(boxes,1,"Left"),1)
        self.assertIsNone(selection({},1,"Up"))

    def test_drop(self):
        self.assertEqual(drop_action((2,12),0,3),("move_window",12,2,3))
        self.assertEqual(drop_action((2,12),1,3),("move_window",12,2,1))
        self.assertIsNone(drop_action((2,12),2,3))
        self.assertIsNone(drop_action((2,12),None,3))
        self.assertEqual(hit({0:(0,0,100,100)},(30,40)),0)

    def test_hidden(self):
        state = core.State((core.Desktop(2,"",()),),"1")
        with patch.object(core,"_ask",return_value=[]), patch.object(core,"read_state",return_value=state), patch.dict(core.PENDING,{}), patch.object(core,"_run") as run:
            core.set_mode(2,"alt")
            run.assert_not_called()
            self.assertEqual(core.PENDING[2],"alt")

    def test_grid(self):
        area = dict(x=0,y=24,width=1440,height=876)
        for n in range(1,13):
            boxes = list(core.rectangles(area,n,"izgara"))
            self.assertEqual(sum(w*h for x,y,w,h in boxes),1440*876)
