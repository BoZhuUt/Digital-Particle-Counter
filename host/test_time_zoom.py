"""Main waveform navigation on an offline frame, without serial I/O."""
import tkinter as tk
import unittest
from unittest.mock import patch

import numpy as np
from matplotlib.backend_bases import MouseEvent
from test_particle_collection import make_frame
from viewer import Viewer, zoom_samples


class TimeZoomChecks(unittest.TestCase):
    def test_bounds_at_all_rates_and_fusions(self):
        for rate in [100000, 250000, 500000, 1000000]:
            for size in [4096, 100000]:
                right = (size-1)*1000/rate
                for fusion in [1, 2, 4, 8, 16, 32, 64, 128, 256]:
                    for fraction in [0, .13, .5, .92, 1]:
                        start, count = zoom_samples(0, right, right*fraction, 1, rate, size, fusion)
                        self.assertTrue(0 <= start <= size-count)
                        self.assertLess(count, size)
                        self.assertAlmostEqual(start+fraction*(count-1), fraction*(size-1), delta=.501)
                        self.assertEqual(zoom_samples(0, right, right*fraction, -5, rate, size, fusion), (0,size))
        self.assertEqual(zoom_samples(0, .001, .001, -1, 1000000, 4096, 1), (0,3))

    @classmethod
    def setUpClass(cls):
        root = tk.Tk()
        root.withdraw()
        with patch('viewer.ports', return_value=[]):
            cls.app = Viewer(root)
        cls.addClassCleanup(cls.app.close)

    def setUp(self):
        app = self.app
        app.frame = make_frame([1680, 19000], width=120, height=.07, samples=100000)
        app.fusion_var.set('4 点')
        app.window_var.set('10 ms')
        app.offset_var.set('0')
        app.select_window(None)
        app.canvas.draw()

    def mouse(self, time, step=1, reset=False):
        app = self.app
        x,y = app.axes.transData.transform((time, 1.27))
        event = MouseEvent('button_press_event' if reset else 'scroll_event',
                           app.canvas, x, y, button=1 if reset else None, step=step, dblclick=reset)
        app.canvas.callbacks.process(event.name, event)

    def test_wheel_zoom_keeps_cursor_y_and_detection_and_reset(self):
        app = self.app
        x = app.axes.get_xlim()
        y = app.axes.get_ylim()
        result = app.pulse_result
        cursor = 1.7
        self.mouse(cursor, step=6)
        low,high = app.axes.get_xlim()
        self.assertLess(high-low, 3)
        self.assertAlmostEqual(low+(high-low)*cursor/x[1], cursor, delta=.00051)
        self.assertEqual(app.axes.get_ylim(), y)
        self.assertIs(app.pulse_result, result)
        self.assertEqual(len(app.peak_marks.get_xdata()), 1)
        self.assertAlmostEqual(float(app.offset_var.get()), low)
        self.assertAlmostEqual(float(app.window_var.get().split()[0]), high-low+.001)
        app.pan_window(1)
        self.assertAlmostEqual(app.axes.get_xlim()[0], high+.001)
        app.frame = make_frame([1680], samples=100000, sequence=2)
        app.plot()
        self.assertAlmostEqual(app.axes.get_xlim()[0], high+.001)
        self.mouse(high+1, reset=True)
        self.assertEqual(app.axes.get_xlim(), x)
        self.assertEqual(app.window_var.get(), '10 ms')

    def test_full_frame_redraw_recovers_detail_and_limits(self):
        app = self.app
        app.window_var.set('全帧')
        app.select_window(None)
        self.assertLess(len(app.trace.get_xdata()), 25000)
        self.mouse(1.7, step=20)
        np.testing.assert_allclose(np.diff(app.trace.get_xdata()), .004)
        # Keep the pointer inside the axes even if sampling rounds 1.7 ms to the left edge.
        for _ in range(3):
            self.mouse(np.mean(app.axes.get_xlim()), step=20)
        low, high = app.axes.get_xlim()
        self.assertAlmostEqual(high-low, .015)
        for _ in range(3):
            self.mouse(np.mean(app.axes.get_xlim()), step=-20)
        self.assertEqual(app.window_var.get(), '全帧')
        self.assertEqual(app.offset_var.get(), '0')
        self.assertAlmostEqual(app.axes.get_xlim()[1], 99.999)

    def test_toolbar_and_other_areas_ignored_and_jump_cancels_reset(self):
        app = self.app
        app.offset_var.set('10')
        x = app.axes.get_xlim()
        self.mouse(-5)
        self.assertEqual(app.axes.get_xlim(), x)
        app.toolbar.pan()
        try:
            self.mouse(15)
            self.assertEqual(app.axes.get_xlim(), x)
        finally:
            app.toolbar.pan()
        self.mouse(15)
        self.mouse(15, reset=True)
        self.assertEqual(app.axes.get_xlim(), x)
        self.mouse(15)
        app.jump_window('tail')
        self.mouse(99.5, reset=True)
        np.testing.assert_allclose(app.axes.get_xlim(), (99,99.999))
