"""Hardware checks for exact finite acquisition and frame ownership. No GUI may use the port."""
import argparse
import json
import time
from pathlib import Path

import numpy as np
from device import default_reference, Device, RATES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--reference', type=float, help='Measured VREF+ override')
    parser.add_argument('--repeat', type=int, default=10)
    parser.add_argument('--expect-frequency', type=float, help='Optional stable square-wave frequency in Hz')
    parser.add_argument('--report', type=Path, default=Path('captures/stage2-check.json'))
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('--repeat must be positive')
    device = Device(args.port)
    frames, checks = [], []
    try:
        reference = default_reference(dict(device.info, reference_v=args.reference)) if args.reference is not None else default_reference(device.info)
        assert device.info['protocol'] == 2, device.info
        assert device.command('ABORT') == 'OK ABORT'
        initial = device.command('STATS')
        for rate in RATES:
            for count in (4096, 100_000):
                frame = device.capture(rate, count)
                frames.append(dict(frame.header, statistics=frame.statistics(reference)))
        checks.append('four_rates_both_frame_sizes_exact_triggers_two_dma_segments_crc_ack')
        for _ in range(args.repeat):
            frame = device.capture()
            frames.append(dict(frame.header, statistics=frame.statistics(reference)))
        checks.append(f'{args.repeat}_repeated_100ms_frames')
        assert len({f['sequence'] for f in frames}) == len(frames)
        if args.expect_frequency:
            low, high = np.percentile(frame.codes, [10, 90])
            assert high - low > 256, 'Input amplitude too small for edge verification'
            indices = np.flatnonzero((frame.codes < low + .35 * (high-low)) |
                                     (frame.codes > low + .65 * (high-low)))
            levels = frame.codes[indices] > low + .65 * (high-low)
            edges = indices[1:][~levels[:-1] & levels[1:]]
            periods = np.diff(edges)
            expected = 1_000_000 / args.expect_frequency
            assert len(edges) > 10 and abs(np.median(periods)-expected) <= max(2, expected*.03), periods
            assert np.any(edges < 50000) and np.any(edges > 50000)
            boundary = np.searchsorted(edges, 50000)
            assert 0 < boundary < len(edges)
            edge_checks = dict(rising_edges=len(edges), min_period_samples=int(periods.min()),
                               max_period_samples=int(periods.max()),
                               boundary_period_samples=int(edges[boundary]-edges[boundary-1]),
                               last_edge_sample=int(edges[-1]),
                               anomalous_intervals=int(np.sum(np.abs(periods-expected)>max(2, expected*.03))),
                               anomalous_edge_samples=edges[1:][np.abs(periods-expected)>max(2, expected*.03)].tolist())
            # An extra threshold crossing is an input/ADC quality observation, not proof
            # of a missing DMA sample. Preserve raw data and do not silently filter it.
            assert abs(edge_checks['boundary_period_samples']-expected) <= max(2, expected*.03), edge_checks
            frame.save_csv(args.report.parent/'stage2-edge-frame.csv', reference)
            checks.append('median_square_wave_period_and_dma_boundary_interval')
        else:
            edge_checks = dict(skipped='Use --expect-frequency with a known stable input')

        frame = device.capture(acknowledge=False)
        seq, crc = frame.header['sequence'], frame.header['crc32']
        assert device.command(f'ACK {seq + 1} {crc}') == 'ERR ACK_MISMATCH'
        assert device.command(f'ACK {seq} {crc ^ 1}') == 'ERR ACK_MISMATCH'
        assert device.command('CAPTURE 1000000 100000') == f'ERR WAIT_ACK {seq}'
        time.sleep(.3)
        frozen = device.command(f'FRAMECHECK {seq}')
        assert frozen == dict(type='framecheck', sequence=seq, crc32=crc), frozen
        device.acknowledge(frame)
        checks.append('wrong_ack_rejected_new_capture_blocked_frozen_crc_stable_correct_ack_releases')

        frame = device.capture(acknowledge=False)
        seq = frame.header['sequence']
        assert device.command(f'NACK {seq}') == f'OK NACK {seq}'
        device.capture()
        checks.append('nack_discards_and_next_frame_recovers')

        device.capture(acknowledge=False)
        time.sleep(5.2)
        assert device.command('STATS')['wait_ack'] == 0
        device.capture()
        checks.append('missing_ack_expires_and_next_frame_recovers')
        final = device.command('STATS')
        assert final['rx_overflows'] == initial['rx_overflows'] == 0
        assert final['nack_count'] == initial['nack_count'] + 1
        assert final['ack_timeouts'] == initial['ack_timeouts'] + 1
        report = dict(passed=True, scope='finite acquisition, frame transport and ownership',
                      analog_quality_calibrated=False,
                      info=device.info, checks=checks, initial=initial, final=final,
                      frames=frames, edge_checks=edge_checks,
                      usb_send_ms=[f['usb_send_ms'] for f in frames if f['samples'] == 100_000])
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'frames'}, indent=2))
    finally:
        device.close()


if __name__ == '__main__':
    main()
