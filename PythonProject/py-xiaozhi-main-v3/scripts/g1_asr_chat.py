#!/usr/bin/env python3
"""
Use the official Unitree G1 microphone multicast stream as Xiaozhi input.

This entrypoint does not use G1 ASR text. It starts the Xiaozhi application,
keeps the G1 speaker output path, joins the G1 microphone multicast group, and
encodes the incoming PCM stream into Opus for the existing Xiaozhi protocol
channel.

Example:
python3 scripts/g1_asr_chat.py eth0 --mode cli --protocol websocket
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import struct
import sys
from contextlib import suppress
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from main import handle_activation, resolve_run_mode
from src.application import Application
from src.constants.constants import AudioConfig, DeviceState
from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger, setup_logging


logger = get_logger(__name__)

DEFAULT_GROUP = "239.168.123.161"
DEFAULT_PORT = 5555
DEFAULT_SAMPLE_RATE = 16000


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Use the official G1 microphone stream to chat with Xiaozhi"
    )
    parser.add_argument(
        "network_interface",
        help="DDS/network interface used by the G1 network, for example eth0",
    )
    parser.add_argument(
        "--mode",
        choices=["gui", "cli"],
        default="cli",
        help="Run mode for Xiaozhi app. CLI is recommended.",
    )
    parser.add_argument(
        "--protocol",
        choices=["mqtt", "websocket"],
        default="websocket",
        help="Protocol used by Xiaozhi app.",
    )
    parser.add_argument(
        "--skip-activation",
        action="store_true",
        help="Skip activation flow.",
    )
    parser.add_argument(
        "--sdk-path",
        default=None,
        help="Optional unitree_sdk2_python path.",
    )
    parser.add_argument(
        "--startup-timeout",
        type=float,
        default=30.0,
        help="等待小智应用初始化完成的超时时间（秒）。",
    )
    parser.add_argument(
        "--iface-ip",
        default=None,
        help="本机加入G1麦克风组播使用的IPv4地址，不填则按网卡自动获取。",
    )
    parser.add_argument(
        "--mic-group",
        default=DEFAULT_GROUP,
        help=f"G1麦克风组播地址，默认 {DEFAULT_GROUP}",
    )
    parser.add_argument(
        "--mic-port",
        type=int,
        default=DEFAULT_PORT,
        help=f"G1麦克风组播端口，默认 {DEFAULT_PORT}",
    )
    parser.add_argument(
        "--mic-sample-rate",
        type=int,
        default=DEFAULT_SAMPLE_RATE,
        help=f"G1麦克风PCM采样率，默认 {DEFAULT_SAMPLE_RATE}",
    )
    parser.add_argument(
        "--no-auto-listen",
        action="store_true",
        help="启动后不自动开始监听，改为手动在 CLI 里输入 r 触发。",
    )
    parser.add_argument(
        "--use-local-tts",
        action="store_true",
        help="回退到G1本地TtsMaker播报，不使用小智远端音色流。",
    )
    return parser.parse_args()


def configure_runtime_robot_audio(args: argparse.Namespace) -> ConfigManager:
    """
    同步当前脚本的运行时配置。
    """
    config = ConfigManager.get_instance()
    system_options = config._config.setdefault("SYSTEM_OPTIONS", {})
    robot_audio = system_options.setdefault("ROBOT_AUDIO", {})
    audio_io = system_options.setdefault("AUDIO_IO", {})
    wake_word_options = config._config.setdefault("WAKE_WORD_OPTIONS", {})

    robot_audio["NETWORK_INTERFACE"] = args.network_interface
    if args.sdk_path:
        robot_audio["SDK_PATH"] = args.sdk_path

    use_remote_tts_stream = not args.use_local_tts
    robot_audio["USE_REMOTE_TTS_STREAM"] = use_remote_tts_stream
    os.environ["UNITREE_USE_REMOTE_TTS_STREAM"] = (
        "1" if use_remote_tts_stream else "0"
    )

    # G1 麦克风来自官方UDP组播，不再启用本地输入流。
    audio_io["ENABLE_INPUT"] = False
    wake_word_options["USE_WAKE_WORD"] = False

    logger.info(
        "机器人音频运行时配置: interface=%s, remote_tts_stream=%s%s",
        args.network_interface,
        use_remote_tts_stream,
        f", sdk_path={args.sdk_path}" if args.sdk_path else "",
    )
    logger.info(
        "G1麦克风组播配置: group=%s, port=%s, sample_rate=%s",
        args.mic_group,
        args.mic_port,
        args.mic_sample_rate,
    )
    return config


def get_interface_ipv4(interface: str) -> str:
    """
    Resolve the IPv4 address of a Linux network interface.
    """
    import fcntl

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = struct.pack("256s", interface[:15].encode("utf-8"))
        result = fcntl.ioctl(sock.fileno(), 0x8915, packed)
        return socket.inet_ntoa(result[20:24])
    finally:
        sock.close()


def create_multicast_socket(group: str, port: int, iface_ip: str) -> socket.socket:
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
    sock.settimeout(1.0)
    return sock


async def wait_until_app_initialized(
    app: Application,
    timeout: float = 30.0,
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if (
            app.running
            and app.protocol is not None
            and app.display is not None
            and app.command_queue is not None
            and app.audio_codec is not None
        ):
            return True
        await asyncio.sleep(0.1)
    return False


async def wait_for_state(
    app: Application,
    target_state: str,
    timeout: float = 10.0,
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if app.device_state == target_state:
            return True
        await asyncio.sleep(0.1)
    return app.device_state == target_state


async def start_direct_audio_chat(app: Application) -> bool:
    if app.audio_codec is None:
        logger.error("音频编解码器未初始化成功，无法启动G1麦克风直连")
        return False

    if app.device_state == DeviceState.LISTENING:
        logger.info("应用已经处于监听状态")
        return True

    logger.info("开始使用G1官方麦克风音频流与小智对话")
    await app.toggle_chat_state()

    if await wait_for_state(app, DeviceState.LISTENING, timeout=10.0):
        logger.info(
            "G1麦克风音频桥接已启动，目标Opus帧大小: %s 样本 / %s 字节",
            AudioConfig.INPUT_FRAME_SIZE,
            AudioConfig.INPUT_FRAME_SIZE * 2,
        )
        return True

    logger.error("应用未能进入监听状态，当前状态: %s", app.device_state)
    return False


async def bridge_g1_mic_to_xiaozhi(
    app: Application,
    sock: socket.socket,
    sample_rate: int,
) -> None:
    packet_count = 0

    logger.info("G1麦克风桥接任务已启动，开始接收官方组播音频流")

    while app.running:
        try:
            data, _addr = await asyncio.to_thread(sock.recvfrom, 65535)
        except socket.timeout:
            continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("接收G1麦克风组播数据失败: %s", exc, exc_info=True)
            await asyncio.sleep(0.2)
            continue

        if not data:
            continue

        if not (
            app.protocol
            and app.protocol.is_audio_channel_opened()
            and app.device_state == DeviceState.LISTENING
        ):
            app.audio_codec.clear_external_input_buffer()
            continue

        try:
            encoded_packets = app.audio_codec.encode_external_pcm(data, sample_rate)
        except Exception as exc:
            logger.error("编码G1麦克风PCM失败: %s", exc, exc_info=True)
            app.audio_codec.clear_external_input_buffer()
            continue

        for encoded_data in encoded_packets:
            if not (
                app.protocol
                and app.protocol.is_audio_channel_opened()
                and app.device_state == DeviceState.LISTENING
            ):
                app.audio_codec.clear_external_input_buffer()
                break

            await app.protocol.send_audio(encoded_data)
            packet_count += 1
            if packet_count % 20 == 0:
                logger.info("已转发G1麦克风音频帧到小智: %s", packet_count)


async def main() -> int:
    setup_logging()
    args = parse_args()
    args.mode = resolve_run_mode(args.mode)

    if args.mode != "cli":
        logger.warning("G1音频直连模式建议使用 CLI，已请求模式: %s", args.mode)

    if not args.skip_activation:
        activation_success = await handle_activation(args.mode)
        if not activation_success:
            logger.error("设备激活失败，程序退出")
            return 1
    else:
        logger.warning("跳过激活流程（调试模式）")

    configure_runtime_robot_audio(args)
    iface_ip = args.iface_ip or get_interface_ipv4(args.network_interface)
    logger.info("G1麦克风组播将绑定本机地址: %s", iface_ip)

    try:
        mic_socket = create_multicast_socket(args.mic_group, args.mic_port, iface_ip)
    except Exception as exc:
        logger.error("创建G1麦克风组播套接字失败: %s", exc, exc_info=True)
        return 1

    app = Application.get_instance()
    app_task = asyncio.create_task(
        app.run(mode=args.mode, protocol=args.protocol),
        name="xiaozhi-app",
    )

    if not await wait_until_app_initialized(app, timeout=args.startup_timeout):
        logger.error("应用程序未能在预期时间内完成初始化")
        app_task.cancel()
        with suppress(asyncio.CancelledError):
            await app_task
        mic_socket.close()
        return 1

    if app.audio_codec is None:
        logger.error("音频编解码器初始化失败，无法使用G1麦克风直连模式")
        app.running = False
        mic_socket.close()
        return 1

    # 外部G1音频输入直连，不再使用本地声卡输入编码回调。
    app.audio_codec.set_encoded_audio_callback(None)
    await app.audio_codec.stop_streams()

    bridge_task = asyncio.create_task(
        bridge_g1_mic_to_xiaozhi(app, mic_socket, args.mic_sample_rate),
        name="g1-mic-bridge",
    )

    if not args.no_auto_listen:
        if not await start_direct_audio_chat(app):
            bridge_task.cancel()
            app.running = False
            mic_socket.close()
            return 1
    else:
        logger.info("已禁用自动监听，请在 CLI 中输入 r 手动开始对话")

    try:
        return await app_task
    except KeyboardInterrupt:
        logger.info("收到键盘中断，准备退出")
        app.running = False
        return 0
    finally:
        bridge_task.cancel()
        with suppress(asyncio.CancelledError):
            await bridge_task
        mic_socket.close()
        if not app_task.done():
            app.running = False
            with suppress(asyncio.CancelledError):
                await app_task


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
