import unittest
import numpy as np
from device import Waveform
from pulses import PulseSettings, analyze_pulses


def frame(volts, rate=1000000):
    codes = np.rint(np.asarray(volts)*65535/3.31).astype(np.uint16)
    return Waveform(dict(sample_rate_hz=rate), codes)


class PulseChecks(unittest.TestCase):
    def test_leading_and_trailing_partial_pulses_are_excluded(self):
        result = analyze_pulses(frame([2]*10+[0]*10+[2]*20+[0]*10+[2]*10))
        self.assertEqual(len(result.events), 1)
        self.assertTrue(result.partial_start and result.partial_end)
        self.assertEqual(result.events[0]['width_us'], 20)

    def test_one_sample_dip_does_not_split_pulse(self):
        result = analyze_pulses(frame([0]*10+[2]*10+[0]+[2]*10+[0]*10))
        self.assertEqual(len(result.events), 1)
        self.assertEqual(result.events[0]['width_us'], 21)

    def test_single_sample_high_spike_is_rejected(self):
        result = analyze_pulses(frame([0]*10+[2]+[0]*10))
        self.assertEqual(result.events, [])
        self.assertEqual(result.rejected_short, 1)

    def test_two_pulses_with_confirmed_low_gap_are_separate(self):
        result = analyze_pulses(frame([0]*10+[2]*20+[0]*3+[2]*20+[0]*10))
        self.assertEqual(len(result.events), 2)

    def test_threshold_chatter_in_band_stays_one_pulse(self):
        result = analyze_pulses(frame([0]*5+[1.2,.8,.7,.9,1.1,.7]+[0]*5))
        self.assertEqual(len(result.events), 1)
        self.assertEqual(result.events[0]['width_us'], 6)

    def test_width_and_area_scale_with_sample_interval(self):
        result = analyze_pulses(frame([0]*10+[2]*10+[0]*10, 500000))
        self.assertEqual(result.events[0]['width_us'], 20)
        self.assertAlmostEqual(result.events[0]['area_v_us'], 40, places=2)

    def test_clipping_and_baseline_are_reported(self):
        result = analyze_pulses(frame([0]*5+[3.31]*5+[0]*5))
        self.assertEqual(result.clipped_samples, 5)
        self.assertTrue(result.events[0]['clipped'])

    def test_constant_low_has_no_events(self):
        result = analyze_pulses(frame([0]*1000))
        self.assertEqual(result.events, [])
        self.assertFalse(result.partial_start or result.partial_end)

    def test_nonfinite_and_reversed_thresholds_are_rejected(self):
        for settings in [PulseSettings(high_v=.4), PulseSettings(release_us=0), PulseSettings(high_v=float('nan'))]:
            with self.assertRaises(ValueError):
                analyze_pulses(frame([0]*10), settings=settings)


if __name__ == '__main__':
    unittest.main()
