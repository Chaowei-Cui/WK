#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4


DEFAULT_AUDIO = "/home/unitree/auto_nav/WK/PythonProject/yinping/茶水间.mp3"
DEFAULT_SDK = "/home/unitree/auto_nav/WK/unitree_sdk2_python"


def add_runtime_paths(sdk_path: Path):
    python_version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    paths = [
        sdk_path,
        Path("/home/unitree/miniconda3/envs/auto_nav/lib")
        / python_version
        / "site-packages",
        Path("/home/unitree/miniconda3/envs/py-xiaozhi/lib")
        / python_version
        / "site-packages",
        Path("/home/unitree/miniconda3/envs/vln/lib")
        / python_version
        / "site-packages",
    ]

    for path in reversed(paths):
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))


def init_audio_client(network_interface: str, volume: int | None):
    sdk_path = Path(DEFAULT_SDK)
    if not sdk_path.is_dir():
        raise FileNotFoundError(f"未找到 Unitree SDK: {sdk_path}")

    add_runtime_paths(sdk_path)

    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

    ChannelFactoryInitialize(0, network_interface)

    client = AudioClient()
    client.SetTimeout(10.0)
    client.Init()

    if volume is not None:
        client.SetVolume(int(volume))

    return client


def decode_to_pcm(audio_path: Path) -> bytes:
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-",
    ]
    result = subprocess.run(cmd, capture_output=True, check=True)
    if not result.stdout:
        raise RuntimeError("ffmpeg 未输出 PCM 数据")
    return result.stdout


def play_pcm(client, pcm_data: bytes, app_name: str):
    stream_id = str(uuid4())
    chunk_size = 32000
    bytes_per_second = 16000 * 2

    print(f"开始播放: stream_id={stream_id}, bytes={len(pcm_data)}")
    offset = 0
    try:
        while offset < len(pcm_data):
            chunk = pcm_data[offset : offset + chunk_size]
            ret_code, _ = client.PlayStream(app_name, stream_id, chunk)
            if ret_code != 0:
                raise RuntimeError(f"Unitree PlayStream 调用失败，返回码: {ret_code}")

            offset += len(chunk)
            time.sleep(len(chunk) / bytes_per_second)
    finally:
        client.PlayStop(app_name)


def parse_args():
    parser = argparse.ArgumentParser(description="直接通过 G1 本体扬声器播放音频文件")
    parser.add_argument(
        "--audio",
        default=DEFAULT_AUDIO,
        help=f"要播放的音频文件，默认: {DEFAULT_AUDIO}",
    )
    parser.add_argument(
        "--network-interface",
        default=os.environ.get("UNITREE_NETWORK_INTERFACE", "eth0"),
        help="连接 G1 的网卡名，默认读取 UNITREE_NETWORK_INTERFACE 或 eth0",
    )
    parser.add_argument(
        "--volume",
        type=int,
        default=int(os.environ.get("UNITREE_AUDIO_VOLUME", "100")),
        help="G1 音量，默认读取 UNITREE_AUDIO_VOLUME 或 100",
    )
    parser.add_argument(
        "--app-name",
        default="g1_audio_test",
        help="Unitree 音频流 app_name",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    audio_path = Path(args.audio).expanduser().resolve()
    if not audio_path.is_file():
        raise FileNotFoundError(f"音频文件不存在: {audio_path}")

    print(f"音频文件: {audio_path}")
    print(f"网卡: {args.network_interface}")
    print(f"音量: {args.volume}")

    client = init_audio_client(args.network_interface, args.volume)
    pcm_data = decode_to_pcm(audio_path)
    play_pcm(client, pcm_data, args.app_name)
    print("播放完成")


if __name__ == "__main__":
    main()
