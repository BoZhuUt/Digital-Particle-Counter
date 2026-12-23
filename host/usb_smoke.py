"""Check the DPC stage-1 USB CDC firmware. Requires pyserial >= 3.5."""
import argparse
import json
import time
from pathlib import Path

import serial
from serial.tools import list_ports


def find_port(requested=None):
    if requested:
        return requested
    matches = [p.device for p in list_ports.comports()
               if p.vid == 0x0483 and p.pid == 0x5740]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one DPC USB CDC port, found {matches}; use --port COMx")
    return matches[0]


def read_line(port):
    raw = port.read_until(b"\n", 1024)
    if not raw.endswith(b"\n"):
        raise TimeoutError(f"Incomplete USB response: {raw!r}")
    return raw.rstrip(b"\r\n").decode("ascii")


def request(port, text):
    port.write(text.encode("ascii") + b"\n")
    port.flush()
    return read_line(port)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="COM port; otherwise find VID 0483 / PID 5740")
    parser.add_argument("--repeat", type=int, default=100)
    parser.add_argument("--report", type=Path, help="Optional JSON result file")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    name = find_port(args.port)
    checks = []
    started = time.monotonic()
    with serial.Serial(name, 115200, timeout=3, write_timeout=3) as port:
        port.reset_input_buffer()
        assert request(port, "PING") == "PONG"
        checks.append("ping")
        info = json.loads(request(port, "INFO"))
        assert info["firmware"] in ("0.1.0-usb", "0.2.0-waveform", "0.3.0-frame100k", "0.4.0-pcba"), info
        assert info["device_id"] == 0x450, info
        assert info["sysclk_hz"] == 400_000_000, info
        assert info["usb_clock_hz"] == 48_000_000, info
        assert isinstance(info["adc_enabled"], bool), info
        if info['firmware'] == '0.4.0-pcba':
            assert info['board'] == 'DPC-PCBA-V0.1', info
            assert info['reference_nominal_v'] == 3.0, info
            assert info['hclk_hz'] == 200_000_000, info
        checks.append("identity_and_clocks")

        port.write(b"PI")
        time.sleep(0.02)
        port.write(b"NG\n")
        assert read_line(port) == "PONG"
        checks.append("split_command")

        port.write(b"PING\nPING\r\nINFO\n")
        assert read_line(port) == "PONG"
        assert read_line(port) == "PONG"
        assert json.loads(read_line(port))["firmware"] == info["firmware"]
        checks.append("multiple_commands_one_write")

        for size in (1, 62, 126, 200, 249):
            payload = "".join(chr(65 + i % 26) for i in range(size))
            assert request(port, "ECHO " + payload) == payload
        checks.append("echo_including_64_and_128_byte_responses")

        assert request(port, "X" * 300) == "ERR LINE_TOO_LONG"
        assert request(port, "PING") == "PONG"
        assert request(port, "INVALID") == "ERR UNKNOWN_COMMAND"
        checks.append("invalid_input_recovery")

        for _ in range(args.repeat):
            assert request(port, "PING") == "PONG"
        checks.append(f"{args.repeat}_ping_roundtrips")
        stats = json.loads(request(port, "STATS"))
        assert stats["rx_overflows"] == 0, stats

    for _ in range(3):
        with serial.Serial(name, 115200, timeout=3, write_timeout=3) as port:
            assert request(port, "PING") == "PONG"
    checks.append("three_serial_reopens")
    report = dict(port=name, passed=True, info=info, stats=stats,
                  checks=checks, elapsed_s=round(time.monotonic() - started, 3))
    formatted = json.dumps(report, indent=2, ensure_ascii=False)
    print(formatted)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(formatted + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
