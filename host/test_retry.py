"""Exercise the viewer's actual acquisition worker with a scripted USB port."""
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from device import Device
from particle_collection import ParticleCriteria, PulseCollection, load_collection
from test_device import FakePort
from test_particle_collection import make_frame
from viewer import Viewer


class RetryPort(FakePort):
    def __init__(self, *failures):
        super().__init__()
        self.failures = list(failures)
        self.aborts = 0

    def write(self, raw):
        if raw == b'ABORT\n':
            self.aborts += 1
            self.commands.append('ABORT')
            self.data.extend(b'OK ABORT\r\n')
            return len(raw)
        if raw.startswith(b'CAPTURE '):
            failure = self.failures.pop(0) if self.failures else None
            self.corrupt = failure == 'crc'
            super().write(raw)
            if failure == 'short':
                del self.data[-128:]
            elif failure == 'busy':
                self.data[:] = b'ERR WAIT_ACK 6\r\n'
            return len(raw)
        return super().write(raw)


class RetryChecks(unittest.TestCase):
    def setUp(self):
        self.app = Viewer.__new__(Viewer)
        self.app.events, self.app.tasks = queue.Queue(), queue.Queue()
        self.app.stop_retries = threading.Event()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_data = PulseCollection(folder.name, 3, ParticleCriteria(), 3.31, 8, 1000000, 100000)

    def acquire(self, *failures, collect=False, cancel=False):
        port = RetryPort(*failures)
        with patch('device.serial.Serial', return_value=port):
            self.app.device = Device('TEST')
        self.app.tasks.put(('capture', 1000000, 100000, self.run_data if collect else None))
        self.app.tasks.put(('close',))
        # No Tk loop or hardware. Advance the payload timeout once the short read ends.
        now = 0
        def clock():
            nonlocal now
            if not port.data:
                now += 6
            return now
        if cancel:
            self.app.stop_retries.set()
        with patch('device.RETRY_DELAYS', (0, 0, 0)), patch('device.time.monotonic', clock):
            self.app.worker()
        events = []
        while not self.app.events.empty():
            events.append(self.app.events.get_nowait())
        return port, events

    def test_missing_128_bytes_recovers_and_counts_only_complete_frame(self):
        self.run_data.accept(make_frame([200], sequence=5, samples=100000))
        port, events = self.acquire('short', collect=True)
        self.assertEqual([e[0] for e in events], ['retry','collection_frame'])
        self.assertIn('199872/200000', events[0][1][2])
        self.assertEqual([c.split()[0] for c in port.commands],
                         ['INFO','CAPTURE','ABORT','CAPTURE','ACK'])
        frame = events[1][1][0]
        self.assertEqual(frame.header['capture_retries'], 1)
        self.assertTrue(frame.header['acknowledged'])
        summary, records, _, _ = load_collection(self.run_data.path)
        self.assertEqual(summary['status'], 'running')
        self.assertEqual(summary['recovered_frames'], 1)
        self.assertEqual(summary['refreshes'], 2)
        self.assertEqual(summary['acquired_s'], .2)
        self.assertEqual(len(records), 1)

    def test_crc_and_locked_frame_recover_without_duplicate_ack(self):
        port, events = self.acquire('crc', 'busy')
        self.assertEqual([e[0] for e in events], ['retry','retry','frame'])
        self.assertEqual(port.aborts, 2)
        self.assertIn('NACK 7', port.commands)
        self.assertEqual(sum(c.startswith('ACK ') for c in port.commands), 1)
        self.assertEqual(events[-1][1].header['capture_retries'], 2)

    def test_exhaustion_preserves_prior_records(self):
        self.run_data.accept(make_frame([200], sequence=5, samples=100000))
        port, events = self.acquire(*(['short']*4), collect=True)
        self.assertEqual(port.aborts, 3)
        self.assertEqual([e[0] for e in events], ['retry']*3+['error'])
        summary, records, _, _ = load_collection(self.run_data.path)
        self.assertEqual(summary['status'], 'error')
        self.assertEqual(summary['acquired_s'], .1)
        self.assertEqual(len(records), 1)

    def test_stop_during_failed_capture_does_not_retry(self):
        port, events = self.acquire('short', collect=True, cancel=True)
        self.assertEqual(port.aborts, 0)
        self.assertEqual(events, [('stopped', self.run_data)])
        self.assertEqual(self.run_data.reason, 'manual')

    def test_cancel_backoff_does_not_issue_another_command(self):
        port = RetryPort('crc')
        with patch('device.serial.Serial', return_value=port):
            device = Device('TEST')
        self.addCleanup(device.close)
        stop = self.app.stop_retries
        result = device.capture_with_retry(1000000, 100000, stop, lambda *_: stop.set())
        self.assertIsNone(result)
        self.assertEqual(port.aborts, 0)

    def test_storage_error_never_retries(self):
        with patch.object(self.run_data, 'accept', side_effect=OSError('disk full')):
            port, events = self.acquire(collect=True)
        self.assertEqual(port.aborts, 0)
        self.assertEqual(events, [('error', 'disk full')])

    def test_progress_does_not_end_refresh_or_allow_parallel_request(self):
        app = self.app
        app.root, app.status, app.collection_view = Mock(), Mock(), Mock()
        app.pending = app.running = app.connected = app.collection_active = True
        app.closing = app.close_after_pending = False
        app.events.put(('retry', (1, 3, 'timeout')))
        app.poll()
        app.capture()
        self.assertTrue(app.pending and app.running and app.connected and app.collection_active)
        self.assertTrue(app.tasks.empty())
        app.collection_view.timing.set.assert_called_once()
