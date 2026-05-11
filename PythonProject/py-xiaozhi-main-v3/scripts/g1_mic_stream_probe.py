#!/usr/bin/env python3
"""
Probe Unitree G1 microphone multicast audio stream.

This script listens to the G1 microphone multicast group and reports whether
audio packets are arriving. It follows the same basic UDP multicast detection
idea used in the official G1 audio examples.

Example:
python3 scripts/g1_mic_stream_probe.py --interface eth0
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import time


DEFAULT_GROUP = "239.168.123.161"
DEFAULT_PORT = 5555


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Probe G1 microphone multicast audio stream"
    )
    parser.add_argument(
        "--interface",
        default="eth0",
        help="Local network interface bound to the G1 network, default: eth0",
    )
    parser.add_argument(
        "--iface-ip",
        default=None,
        help="IPv4 address of the local interface. Auto-detected when omitted.",
    )
    parser.add_argument(
        "--group",
        default=DEFAULT_GROUP,
        help=f"Multicast group address, default: {DEFAULT_GROUP}",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"UDP port, default: {DEFAULT_PORT}",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=5.0,
        help="Probe duration in seconds, default: 5.0",
    )
    parser.add_argument(
        "--max-samples",
        type=int,
        default=10,
        help="Maximum number of packet lengths to keep in the summary",
    )
    return parser.parse_args()


def get_interface_ipv4(interface: str) -> str:
    """
    Resolve IPv4 address for a Linux network interface using stdlib only.
    """
    import fcntl

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = struct.pack("256s", interface[:15].encode("utf-8"))
        result = fcntl.ioctl(sock.fileno(), 0x8915, packed)
        return socket.inet_ntoa(result[20:24])
    finally:
        sock.close()


def probe_stream(
    iface_ip: str,
    group: str,
    port: int,
    duration: float,
    max_samples: int,
) -> dict:
    result = {
        "group": group,
        "port": port,
        "iface_ip": iface_ip,
        "duration_seconds": duration,
        "received_packets": 0,
        "received_bytes": 0,
        "first_packet_len": None,
        "sample_lengths": [],
        "status": "unknown",
    }

    sock = None
    start = time.time()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            sock.bind(("", port))
        except OSError:
            sock.bind((group, port))

        membership = struct.pack(
            "4s4s",
            socket.inet_aton(group),
            socket.inet_aton(iface_ip),
        )
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        sock.settimeout(0.5)

        deadline = start + max(0.1, duration)
        while time.time() < deadline:
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue

            packet_len = len(data)
            result["received_packets"] += 1
            result["received_bytes"] += packet_len

            if result["first_packet_len"] is None:
                result["first_packet_len"] = packet_len
            if len(result["sample_lengths"]) < max_samples:
                result["sample_lengths"].append(packet_len)

        result["status"] = "ok" if result["received_packets"] > 0 else "no_packets"
        elapsed = max(0.001, time.time() - start)
        result["packets_per_second"] = round(result["received_packets"] / elapsed, 2)
        result["bytes_per_second"] = round(result["received_bytes"] / elapsed, 2)
        return result

    except Exception as exc:
        result["status"] = "error"
        result["error"] = repr(exc)
        return result
    finally:
        if sock is not None:
            sock.close()


def main() -> int:
    args = parse_args()
    iface_ip = args.iface_ip or get_interface_ipv4(args.interface)

    result = probe_stream(
        iface_ip=iface_ip,
        group=args.group,
        port=args.port,
        duration=args.duration,
        max_samples=args.max_samples,
    )

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
