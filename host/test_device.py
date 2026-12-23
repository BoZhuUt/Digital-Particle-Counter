"""Protocol regression checks without hardware: split delivery, corruption and framing."""
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import zlib

import numpy as np
from device import Device, Waveform, plot_indices


class FakePort:
    def __init__(self, corrupt=False, triggers=100000):
        self.data = bytearray()
        self.corrupt, self.triggers = corrupt, triggers
        self.commands = []
        self.closed = False

    def reset_input_buffer(self):
        self.data.clear()

    def close(self):
        self.closed = True

    def write(self, raw):
        command = raw.decode().strip()
        self.commands.append(command)
        if command == 'INFO':
            response = dict(protocol=2, adc_enabled=True)
        elif command.startswith('CAPTURE'):
            _, rate, count = command.split()
            rate, count = int(rate), int(count)
            payload = np.arange(count, dtype=np.uint16).astype('<u2').tobytes()
            response = dict(type='waveform', protocol=2, sequence=7, samples=count,
                            bytes=count*2, adc_bits=16, sample_rate_hz=rate,
                            trigger_count=self.triggers, dma_segments=2,
                            duration_us=count*1_000_000//rate, crc32=zlib.crc32(payload),
                            adc_error=0, dma_error=0, ack_required=True)
            if self.corrupt:
                payload = bytes([payload[0] ^ 1]) + payload[1:]
            self.data.extend(json.dumps(response).encode() + b'\n' + payload)
            return len(raw)
        elif command.startswith('ACK '):
            response = dict(type='ack', sequence=7, usb_send_ms=201, ack_wait_ms=1)
        else:
            self.data.extend(b'OK NACK 7\n')
            return len(raw)
        self.data.extend(json.dumps(response).encode() + b'\n')
        return len(raw)

    def read_until(self, terminator, size):
        # Deliberately fragment headers across reads, including inside numbers.
        count = min(size, 19, len(self.data))
        if terminator in self.data[:count]:
            count = self.data[:count].index(terminator) + 1
        result = self.data[:count]
        del self.data[:count]
        return result

    def read(self, count):
        count = min(count, 127, len(self.data))
        result = self.data[:count]
        del self.data[:count]
        return result


class ProtocolChecks(unittest.TestCase):
    def open_fake(self, **kwargs):
        port = FakePort(**kwargs)
        with patch('device.serial.Serial', return_value=port):
            device = Device('TEST')
        return device, port

    def test_fragmented_full_frame_ack_only_after_validation(self):
        device, port = self.open_fake()
        frame = device.capture()
        self.assertEqual(len(frame.codes), 100000)
        self.assertEqual(frame.codes[50000], 50000)
        self.assertTrue(frame.header['acknowledged'])
        self.assertTrue(port.commands[-1].startswith('ACK 7 '))

    def test_bad_payload_nack_without_ack(self):
        device, port = self.open_fake(corrupt=True)
        with self.assertRaisesRegex(RuntimeError, 'CRC32'):
            device.capture()
        self.assertEqual(port.commands[-1], 'NACK 7')
        self.assertFalse(any(c.startswith('ACK ') for c in port.commands))

    def test_trigger_count_mismatch_rejected(self):
        device, port = self.open_fake(triggers=100001)
        with self.assertRaisesRegex(RuntimeError, '完整性'):
            device.capture()
        self.assertEqual(port.commands[-1], 'NACK 7')

    def test_view_reduction_preserves_sparse_peaks_and_endpoints(self):
        codes = np.zeros(100000, dtype=np.uint16)
        codes[[1, 50000, 99998]] = 65535
        indices = plot_indices(codes)
        self.assertTrue({0, 1, 50000, 99998, 99999}.issubset(set(indices)))
        self.assertLess(len(indices), 6100)

    def test_frequency_uses_hysteresis_across_band(self):
        codes = np.tile(np.array([0, 0, 20000, 40000, 50000, 50000, 20000, 0], dtype=np.uint16), 200)
        stats = Waveform(dict(sample_rate_hz=80000), codes).statistics(3.31)
        self.assertAlmostEqual(stats['frequency_hz'], 10000)

    def test_csv_roundtrip_and_modified_codes_rejected(self):
        device, _ = self.open_fake()
        original = device.capture()
        temp_root = Path.cwd().resolve()
        with tempfile.TemporaryDirectory(dir=temp_root, prefix='.dpc-test-') as directory:
            self.assertEqual(Path(directory).resolve().parent, temp_root)
            path = Path(directory)/'frame.csv'
            original.save_csv(path, 3.31)
            loaded = Waveform.load_csv(path)
            np.testing.assert_array_equal(loaded.codes, original.codes)
            text = path.read_text(encoding='utf-8-sig').replace('0,0.000000000,0,', '0,0.000000000,1,', 1)
            path.write_text(text, encoding='utf-8-sig')
            with self.assertRaisesRegex(ValueError, 'CRC32'):
                Waveform.load_csv(path)


if __name__ == '__main__':
    unittest.main()
