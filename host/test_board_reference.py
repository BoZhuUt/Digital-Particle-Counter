"""Keep PCBA voltage conversion separate from legacy captures."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from device import Device, Waveform, default_reference
from test_device import FakePort


class BoardReferenceChecks(unittest.TestCase):
    def test_nominal_legacy_and_measured_references(self):
        self.assertEqual(default_reference({}), 3.31)
        self.assertEqual(default_reference({'reference_nominal_v': 3.0}), 3.0)
        self.assertEqual(default_reference({'reference_nominal_v': 3.0, 'reference_v': 2.998}), 2.998)
        for value in (0, float('nan'), float('inf'), 5):
            with self.assertRaises(ValueError):
                default_reference({'reference_v': value})

    def test_capture_metadata_and_saved_override_survive_replay(self):
        port = FakePort()
        with patch('device.serial.Serial', return_value=port):
            device = Device('TEST')
        try:
            device.info.update(board='DPC-PCBA-V0.1', reference_nominal_v=3.0)
            frame = device.capture()
            self.assertEqual(frame.header['board'], 'DPC-PCBA-V0.1')
            self.assertEqual(default_reference(frame.header), 3.0)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'frame.csv'
                frame.save_csv(path, 2.998)
                replay = Waveform.load_csv(path)
                self.assertEqual(default_reference(replay.header), 2.998)
                np.testing.assert_array_equal(replay.codes, frame.codes)
        finally:
            device.close()


if __name__ == '__main__':
    unittest.main()
