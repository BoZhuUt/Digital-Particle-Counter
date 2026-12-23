"""Check positive-pulse analysis against a known stable square-wave input."""
import argparse
import json
import time
from pathlib import Path

from device import Device
from pulses import PulseSettings, analyze_pulses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--frames', type=int, default=20)
    parser.add_argument('--frequency', type=float, default=10000)
    parser.add_argument('--output', type=Path, default=Path('captures/pa6-stage2.csv'))
    parser.add_argument('--report', type=Path, default=Path('docs/validation/pulse-check.json'))
    args = parser.parse_args()
    if args.frames < 1 or args.frequency <= 0:
        parser.error('frames and frequency must be positive')
    rows = []
    device = Device(args.port)
    started = time.monotonic()
    try:
        device.command('ABORT')
        for index in range(args.frames):
            frame = device.capture()
            result = analyze_pulses(frame, 3.31, PulseSettings())
            summary = result.summary()
            expected = args.frequency * result.duration_s
            summary.update(sequence=frame.header['sequence'], count_in_expected_range=abs(len(result.events)-expected) <= 1,
                           frequency_in_expected_range=summary['interval_frequency_hz'] is not None and
                           abs(summary['interval_frequency_hz']-args.frequency) <= .01*args.frequency)
            rows.append(summary)
            if not summary['count_in_expected_range'] or not summary['frequency_in_expected_range']:
                failure = args.output.with_name(f'pulse-unexpected-{index}.csv')
                frame.save_csv(failure, 3.31)
                result.save(failure)
        frame.save_csv(args.output, 3.31)
        result.save(args.output)
    finally:
        device.close()
    elapsed = time.monotonic()-started
    report = dict(passed=all(r['count_in_expected_range'] and r['frequency_in_expected_range'] for r in rows),
                  input_note=f'User-confirmed approximately {args.frequency:g} Hz, 0 to +2 V square wave; amplitude not calibrated',
                  frame_count=len(rows), elapsed_s=round(elapsed, 3),
                  acquired_s=sum(r['observed_duration_s'] for r in rows), frames=rows)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='frames'}, indent=2))
    print('Complete pulse counts:', [r['complete_pulses'] for r in rows])
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
