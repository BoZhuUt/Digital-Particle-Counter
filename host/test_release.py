import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app_info import VERSION, collection_root
from device import Device
from particle_collection import ParticleCriteria, PulseCollection
from test_device import FakePort


class ReleaseChecks(unittest.TestCase):
    def test_paths(self):
        with patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(collection_root(), Path.home()/'DigitalParticleCounter'/'captures'/'collections')
        with patch.object(sys, 'frozen', False, create=True):
            self.assertEqual(collection_root(), Path(__file__).resolve().parents[1]/'captures'/'collections')

    def test_version_provenance(self):
        with patch('device.serial.Serial', return_value=FakePort()):
            device = Device('test')
        self.addCleanup(device.close)
        device.info['firmware'] = 'fixture'
        frame = device.capture()
        self.assertEqual(frame.header['capture_host_version'], VERSION)
        self.assertEqual(frame.header['firmware'], 'fixture')
        with tempfile.TemporaryDirectory() as temp:
            run = PulseCollection(temp, 3, ParticleCriteria(), 3.31, 8, 1000000, 100000)
            result = run.accept(frame)
            run.finish()
            self.assertEqual(run.summary()['host_version'], VERSION)
            self.assertEqual(run.summary()['firmware'], 'fixture')
            frame.header['capture_host_version'] = 'older'
            csv = Path(temp)/'sample.csv'
            frame.save_csv(csv, 3.31)
            result.save(csv)
            meta = json.loads(csv.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual(meta['capture_host_version'], 'older')
            self.assertEqual(meta['export_host_version'], VERSION)
            self.assertEqual(json.loads(csv.with_suffix('.pulses.json').read_text(encoding='utf-8'))['host_version'], VERSION)
