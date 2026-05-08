# 5.59 -2.6 0
#!/usr/bin/env python3
"""
Use G1 ASR as the input source for Xiaozhi conversation.

This script intentionally does not modify main.py. Instead, it follows the
same startup flow: logging, activation, Application startup, then bridges G1
ASR text into the existing Xiaozhi text input path.


python3 g1_asr_chat.py eth0 --mode cli --protocol websocket
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path
from contextlib import suppress

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from main import handle_activation, resolve_run_mode
from src.application import Application
from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger, setup_logging
from src.utils.unitree_asr import UnitreeAsrClient


logger = get_logger(__name__)


_PUNCT_ONLY_RE = re.compile(r"^[\s\W_]+$", re.UNICODE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]+")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Use G1 ASR to chat with Xiaozhi")
    parser.add_argument(
        "network_interface",
        help="DDS network interface used by Unitree SDK, for example eth0",
    )
    parser.add_argument(
        "--mode",
        choices=["gui", "cli"],
        default="cli",
        help="Run mode for Xiaozhi app. CLI is recommended for G1 ASR bridge.",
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
        "--timeout",
        type=float,
        default=15.0,
        help="等待一次 G1 ASR 结果的超时时间（秒）。",
    )
    parser.add_argument(
        "--sdk-path",
        default=None,
        help="Optional unitree_sdk2_python path.",
    )
    parser.add_argument(
        "--settle-time",
        type=float,
        default=0.6,
        help="同一句识别结果的收敛等待时间（秒），用于合并 partial/final 更新。",
    )
    parser.add_argument(
        "--min-interval",
        type=float,
        default=0.5,
        help="Delay between ASR attempts after each round.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="收到一条 G1 ASR 文本并转发后退出。",
    )
    parser.add_argument(
        "--use-local-tts",
        action="store_true",
        help="回退到G1本地TtsMaker播报，不使用小智远端音色流。",
    )
    return parser.parse_args()


def configure_runtime_robot_audio(args: argparse.Namespace) -> ConfigManager:
    """
    将当前脚本的启动参数同步到机器人音频配置。

    这里仅修改当前进程内的配置对象，不覆盖用户原始配置文件。
    """
    config = ConfigManager.get_instance()
    system_options = config._config.setdefault("SYSTEM_OPTIONS", {})
    robot_audio = system_options.setdefault("ROBOT_AUDIO", {})

    robot_audio["NETWORK_INTERFACE"] = args.network_interface
    if args.sdk_path:
        robot_audio["SDK_PATH"] = args.sdk_path

    use_remote_tts_stream = not args.use_local_tts
    robot_audio["USE_REMOTE_TTS_STREAM"] = use_remote_tts_stream
    os.environ["UNITREE_USE_REMOTE_TTS_STREAM"] = (
        "1" if use_remote_tts_stream else "0"
    )

    logger.info(
        "机器人音频运行时配置: interface=%s, remote_tts_stream=%s%s",
        args.network_interface,
        use_remote_tts_stream,
        f", sdk_path={args.sdk_path}" if args.sdk_path else "",
    )
    return config


def should_forward_asr_text(text: str) -> bool:
    """
    过滤明显无效或噪声性质的 G1 ASR 结果，避免误触发小智。
    """
    text = (text or "").strip()
    if not text:
        return False

    if _PUNCT_ONLY_RE.fullmatch(text):
        return False

    if _HANGUL_RE.search(text):
        return False

    cjk_chars = "".join(_CJK_RE.findall(text))
    if cjk_chars:
        # 单个中文字大多是噪声，例如“中”“啊”“币”“生”
        return len(cjk_chars) >= 2

    ascii_words = _ASCII_WORD_RE.findall(text)
    if ascii_words:
        compact = "".join(ascii_words)
        return len(compact) >= 2

    return False



async def bridge_asr_to_xiaozhi(
    app: Application,
    asr_client: UnitreeAsrClient,
    min_interval: float,
    once: bool = False,
) -> None:
    logger.info("G1 ASR桥接已启动，开始等待机器人识别结果")

    while app.running:
        try:
            text = await asyncio.to_thread(asr_client.recognize_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("G1 ASR调用失败: %s", exc, exc_info=True)
            await asyncio.sleep(max(1.0, min_interval))
            continue

        text = (text or "").strip()
        if text:
            if not should_forward_asr_text(text):
                logger.info("忽略低质量G1 ASR结果: %s", text)
                await asyncio.sleep(min_interval)
                continue

            logger.info("G1 ASR识别结果: %s", text)
            app.set_chat_message("user", text)

            try:
                await app._send_text_tts(text)
            except Exception as exc:
                logger.error("转发G1 ASR文本到小智失败: %s", exc, exc_info=True)
            if once:
                app.running = False
                return

        await asyncio.sleep(min_interval)


async def wait_until_app_ready(app: Application, timeout: float = 30.0) -> bool:
    end_time = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end_time:
        if app.running:
            return True
        await asyncio.sleep(0.1)
    return app.running


async def main() -> int:
    setup_logging()
    args = parse_args()
    args.mode = resolve_run_mode(args.mode)

    if args.mode != "cli":
        logger.warning("G1 ASR桥接模式建议使用 CLI，已请求模式: %s", args.mode)

    if not args.skip_activation:
        activation_success = await handle_activation(args.mode)
        if not activation_success:
            logger.error("设备激活失败，程序退出")
            return 1
    else:
        logger.warning("跳过激活流程（调试模式）")

    configure_runtime_robot_audio(args)

    asr_client = UnitreeAsrClient(
        network_interface=args.network_interface,
        timeout=args.timeout,
        sdk_path=args.sdk_path,
        settle_time=args.settle_time,
    )

    try:
        asr_client.initialize()
    except Exception as exc:
        logger.error("G1 ASR订阅初始化失败: %s", exc, exc_info=True)
        return 1

    logger.info("请在 G1 上切到语音按键模式，然后按 L2 + Select 触发一次 ASR")

    app = Application.get_instance()
    app_task = asyncio.create_task(
        app.run(mode=args.mode, protocol=args.protocol),
        name="xiaozhi-app",
    )

    if not await wait_until_app_ready(app):
        logger.error("应用程序未能在预期时间内启动")
        app_task.cancel()
        with suppress(asyncio.CancelledError):
            await app_task
        return 1

    bridge_task = asyncio.create_task(
        bridge_asr_to_xiaozhi(app, asr_client, args.min_interval, args.once),
        name="g1-asr-bridge",
    )

    try:
        return await app_task
    except KeyboardInterrupt:
        logger.info("程序被用户中断")
        return 0
    finally:
        bridge_task.cancel()
        with suppress(asyncio.CancelledError):
            await bridge_task

        asr_client.close()

        if app.running:
            with suppress(Exception):
                await app.shutdown()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)
