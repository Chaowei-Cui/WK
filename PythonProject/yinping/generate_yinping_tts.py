#!/usr/bin/env python3
"""
Generate a Volcengine TTS MP3 into the yinping directory.

Defaults are set for the Shanghai University Future Technology College
third-floor tea room broadcast text and the warm Ahu male voice.
"""

import argparse
import asyncio
import sys
from pathlib import Path


PROJECT_ROOT = Path("/home/unitree/auto_nav/WK/PythonProject/py-xiaozhi-main")
DEFAULT_OUTPUT_DIR = Path("/home/unitree/auto_nav/WK/PythonProject/yinping")
DEFAULT_VOICE_TYPE = "zh_male_wennuanahu_uranus_bigtts"
DEFAULT_FILENAME = "上海大学未来技术学院三楼茶水间.mp3"
DEFAULT_TEXT = (
    "已经到达上海大学未来技术学院三楼茶水间，坐落于学院主楼三层，"
    "是师生日常休憩放松、轻松交流的专属空间。整体风格简约清新，"
    "环境干净整洁、采光通透，配备直饮热水机、休闲桌椅与基础便民设施。"
    "这里既是科研学习间隙补水歇脚的好去处，也是师生偶遇闲聊、"
    "交流学术思路、轻松碰头讨论的温馨角落，氛围感安静舒适，实用性十足。"
)


def read_text(args: argparse.Namespace) -> str:
    if args.text:
        return args.text.strip()
    if args.text_file:
        return Path(args.text_file).read_text(encoding="utf-8").strip()
    return DEFAULT_TEXT


def build_output_path(args: argparse.Namespace) -> Path:
    if args.output:
        return Path(args.output).expanduser()
    output_dir = Path(args.output_dir).expanduser()
    filename = args.filename
    if not filename.lower().endswith(f".{args.encoding}"):
        filename = f"{filename}.{args.encoding}"
    return output_dir / filename


async def generate_audio(args: argparse.Namespace) -> Path:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    from scripts import test_volc_tts_hardcoded as tts

    text = read_text(args)
    if not text:
        raise ValueError("TTS text is empty")

    output_path = build_output_path(args)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    tts.VOICE_TYPE = args.voice_type
    audio_data = await tts.synthesize(
        text=text,
        encoding=args.encoding,
        sample_rate=args.sample_rate,
        timeout=args.timeout,
    )
    tts.write_output(audio_data, output_path, args.encoding, args.sample_rate)
    return output_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成火山 TTS mp3 音频")
    parser.add_argument("--text", help="要合成的文字；不传则使用默认茶水间文案")
    parser.add_argument("--text-file", help="从 UTF-8 文本文件读取合成文字")
    parser.add_argument(
        "--voice-type",
        default=DEFAULT_VOICE_TYPE,
        help="火山 TTS 音色 ID",
    )
    parser.add_argument(
        "--encoding",
        default="mp3",
        choices=["mp3", "pcm", "ogg_opus"],
        help="输出音频格式",
    )
    parser.add_argument("--sample-rate", type=int, default=24000, help="采样率")
    parser.add_argument("--timeout", type=float, default=60.0, help="接口超时时间")
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="输出目录",
    )
    parser.add_argument(
        "--filename",
        default=DEFAULT_FILENAME,
        help="输出文件名；未带扩展名时会按 encoding 自动补齐",
    )
    parser.add_argument("--output", help="完整输出文件路径；优先级高于 output-dir")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        output_path = asyncio.run(generate_audio(args))
    except Exception as exc:
        print(f"生成失败: {exc}", file=sys.stderr)
        return 1

    print(f"已生成: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
