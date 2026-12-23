"""Replay a saved raw frame and export positive pulse measurements."""
import argparse
import json
from pathlib import Path

from device import Waveform
from pulses import PulseSettings, analyze_pulses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('--high', type=float, default=1.0)
    parser.add_argument('--low', type=float, default=.5)
    parser.add_argument('--min-width-us', type=float, default=2.0)
    parser.add_argument('--release-us', type=float, default=3.0)
    parser.add_argument('--baseline', type=float, default=0.0)
    parser.add_argument('--reference', type=float)
    args = parser.parse_args()
    frame = Waveform.load_csv(args.csv)
    reference = args.reference if args.reference is not None else frame.header.get('reference_v', 3.31)
    settings = PulseSettings(args.high, args.low, args.min_width_us, args.release_us, args.baseline)
    result = analyze_pulses(frame, reference, settings)
    path = result.save(args.csv)
    print(json.dumps(dict(output=str(path), **result.summary()), indent=2))


if __name__ == '__main__':
    main()
