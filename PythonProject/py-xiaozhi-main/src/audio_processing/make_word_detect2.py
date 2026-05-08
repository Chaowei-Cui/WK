import asyncio
import importlib
import inspect
import os
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from src.constants.constants import AudioConfig
from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger

logger = get_logger(__name__)


class WakeWordDetector2:
    """
    Sherpa-ONNX 版唤醒词检测器。

    这份实现不替换现有 wake_word_detect.py，只提供一个独立的新版本，
    便于单独验证或后续手动接入。
    """

    def __init__(self):
        self.audio_codec = None
        self.is_running_flag = False
        self.paused = False
        self.detection_task = None

        self.last_detection_time = 0.0
        self.detection_cooldown = 2.0

        self.on_detected_callback: Optional[Callable] = None
        self.on_error: Optional[Callable] = None

        self._spotter = None
        self._stream = None
        self._sherpa_onnx = None

        self.config = ConfigManager.get_instance()
        if not self.config.get_config("WAKE_WORD_OPTIONS.USE_WAKE_WORD", False):
            logger.info("唤醒词功能已禁用")
            self.enabled = False
            return

        self.enabled = True
        self.sample_rate = int(
            self.config.get_config(
                "WAKE_WORD_OPTIONS.SAMPLE_RATE", AudioConfig.INPUT_SAMPLE_RATE
            )
        )
        self.wake_words = self.config.get_config(
            "WAKE_WORD_OPTIONS.WAKE_WORDS", ["小智", "小美"]
        )
        self.num_threads = int(self.config.get_config("WAKE_WORD_OPTIONS.NUM_THREADS", 2))
        self.provider = self.config.get_config("WAKE_WORD_OPTIONS.PROVIDER", "cpu")
        self.max_active_paths = int(
            self.config.get_config("WAKE_WORD_OPTIONS.MAX_ACTIVE_PATHS", 4)
        )
        self.num_trailing_blanks = int(
            self.config.get_config("WAKE_WORD_OPTIONS.NUM_TRAILING_BLANKS", 1)
        )
        self.keywords_score = float(
            self.config.get_config("WAKE_WORD_OPTIONS.KEYWORDS_SCORE", 1.5)
        )
        self.keywords_threshold = float(
            self.config.get_config("WAKE_WORD_OPTIONS.KEYWORDS_THRESHOLD", 0.25)
        )

        try:
            self.model_dir = self._get_model_dir()
            self.tokens_path = self._resolve_model_file("tokens.txt")
            self.encoder_path = self._resolve_onnx_file("encoder")
            self.decoder_path = self._resolve_onnx_file("decoder")
            self.joiner_path = self._resolve_onnx_file("joiner")
            self.keywords_path = self._resolve_model_file("keywords.txt")
            self._validate_keywords_file()
            self._init_spotter()
            logger.info(
                "Sherpa-ONNX 唤醒词检测器初始化完成，模型目录: %s", self.model_dir
            )
        except Exception as exc:
            logger.error("WakeWordDetector2 初始化失败: %s", exc, exc_info=True)
            self.enabled = False

    def on_detected(self, callback: Callable):
        self.on_detected_callback = callback

    async def start(self, audio_codec) -> bool:
        if not self.enabled:
            logger.warning("唤醒词功能未启用")
            return False

        self.audio_codec = audio_codec
        self.is_running_flag = True
        self.paused = False
        self.detection_task = asyncio.create_task(self._detection_loop())
        logger.info("WakeWordDetector2 已启动")
        return True

    async def stop(self):
        self.is_running_flag = False

        if self.detection_task:
            self.detection_task.cancel()
            try:
                await self.detection_task
            except asyncio.CancelledError:
                pass

        self._reset_stream()
        logger.info("WakeWordDetector2 已停止")

    async def pause(self):
        self.paused = True

    async def resume(self):
        self.paused = False

    def is_running(self) -> bool:
        return self.is_running_flag and not self.paused

    async def _detection_loop(self):
        error_count = 0
        max_errors = 5

        while self.is_running_flag:
            try:
                if self.paused or not self.audio_codec:
                    await asyncio.sleep(0.1)
                    continue

                data = await self.audio_codec.get_raw_audio_for_detection()
                if not data:
                    await asyncio.sleep(0.01)
                    continue

                await self._process_audio_data(data)
                error_count = 0

            except asyncio.CancelledError:
                break
            except Exception as exc:
                error_count += 1
                logger.error("WakeWordDetector2 检测循环错误(%s/%s): %s", error_count, max_errors, exc)
                if self.on_error:
                    try:
                        if asyncio.iscoroutinefunction(self.on_error):
                            await self.on_error(exc)
                        else:
                            self.on_error(exc)
                    except Exception as callback_exc:
                        logger.error("WakeWordDetector2 错误回调失败: %s", callback_exc)

                if error_count >= max_errors:
                    logger.critical("WakeWordDetector2 达到最大错误次数，停止检测")
                    self.is_running_flag = False
                    break

                await asyncio.sleep(1.0)

    async def _process_audio_data(self, data: bytes):
        if not data or self._stream is None or self._spotter is None:
            return

        samples_int16 = np.frombuffer(data, dtype=np.int16)
        if samples_int16.size == 0:
            return

        samples_float32 = samples_int16.astype(np.float32) / 32768.0
        self._stream.accept_waveform(self.sample_rate, samples_float32)

        while self._is_ready():
            self._decode_stream()
            keyword = self._get_keyword_result()
            if keyword:
                now = time.time()
                if now - self.last_detection_time >= self.detection_cooldown:
                    self.last_detection_time = now
                    logger.info("WakeWordDetector2 检测到唤醒词: %s", keyword)
                    await self._trigger_callbacks(keyword, keyword)
                self._reset_stream()
                break

    async def _trigger_callbacks(self, wake_word: str, text: str):
        if not self.on_detected_callback:
            return

        try:
            if asyncio.iscoroutinefunction(self.on_detected_callback):
                await self.on_detected_callback(wake_word, text)
            else:
                self.on_detected_callback(wake_word, text)
        except Exception as exc:
            logger.error("WakeWordDetector2 回调执行失败: %s", exc, exc_info=True)

    def _init_spotter(self):
        self._sherpa_onnx = self._import_sherpa_onnx()
        self._spotter = self._create_keyword_spotter()
        self._stream = self._spotter.create_stream()

    def _create_keyword_spotter(self):
        sherpa_onnx = self._sherpa_onnx
        constructor = getattr(sherpa_onnx, "KeywordSpotter", None)
        if constructor is None:
            raise RuntimeError("当前 sherpa_onnx 包缺少 KeywordSpotter 类")

        kwargs = {
            "tokens": str(self.tokens_path),
            "encoder": str(self.encoder_path),
            "decoder": str(self.decoder_path),
            "joiner": str(self.joiner_path),
            "num_threads": self.num_threads,
            "max_active_paths": self.max_active_paths,
            "keywords_file": str(self.keywords_path),
            "keywords_score": self.keywords_score,
            "keywords_threshold": self.keywords_threshold,
            "num_trailing_blanks": self.num_trailing_blanks,
            "provider": self.provider,
        }

        try:
            return constructor(**self._filter_supported_kwargs(constructor, kwargs))
        except TypeError:
            config_class = getattr(sherpa_onnx, "KeywordSpotterConfig", None)
            if config_class is None:
                raise

            config = config_class(
                keywords_file=str(self.keywords_path),
                keywords_score=self.keywords_score,
                keywords_threshold=self.keywords_threshold,
                max_active_paths=self.max_active_paths,
                num_trailing_blanks=self.num_trailing_blanks,
            )
            return constructor(config)

    def _is_ready(self) -> bool:
        if hasattr(self._spotter, "is_ready"):
            return bool(self._spotter.is_ready(self._stream))
        if hasattr(self._spotter, "isReady"):
            return bool(self._spotter.isReady(self._stream))
        raise RuntimeError("KeywordSpotter 缺少 is_ready/isReady 方法")

    def _decode_stream(self) -> None:
        if hasattr(self._spotter, "decode_stream"):
            self._spotter.decode_stream(self._stream)
            return
        if hasattr(self._spotter, "decode"):
            self._spotter.decode(self._stream)
            return
        raise RuntimeError("KeywordSpotter 缺少 decode_stream/decode 方法")

    def _get_keyword_result(self) -> Optional[str]:
        result = None
        if hasattr(self._spotter, "get_result"):
            result = self._spotter.get_result(self._stream)
        elif hasattr(self._spotter, "getResult"):
            result = self._spotter.getResult(self._stream)

        if result is None:
            return None

        keyword = getattr(result, "keyword", None)
        if keyword is None and isinstance(result, str):
            keyword = result

        keyword = (keyword or "").strip()
        return keyword or None

    def _reset_stream(self):
        if self._spotter is None or self._stream is None:
            return

        if hasattr(self._spotter, "reset_stream"):
            self._spotter.reset_stream(self._stream)
            return
        if hasattr(self._spotter, "reset"):
            self._spotter.reset(self._stream)
            return
        if hasattr(self._stream, "reset"):
            self._stream.reset()

    def _get_model_dir(self) -> Path:
        from src.utils.resource_finder import resource_finder

        model_path = self.config.get_config("WAKE_WORD_OPTIONS.MODEL_PATH", "models")
        path = Path(model_path)
        if not path.is_absolute():
            path = resource_finder.get_project_root() / path
        path = path.resolve()

        if not path.exists():
            raise FileNotFoundError(f"模型目录不存在: {path}")
        if not path.is_dir():
            raise NotADirectoryError(f"模型路径不是目录: {path}")
        return path

    def _resolve_model_file(self, filename: str) -> Path:
        path = self.model_dir / filename
        if not path.is_file():
            raise FileNotFoundError(f"缺少模型文件: {path}")
        return path

    def _resolve_onnx_file(self, prefix: str) -> Path:
        direct = self.model_dir / f"{prefix}.onnx"
        if direct.is_file():
            return direct

        candidates = sorted(self.model_dir.glob(f"{prefix}*.onnx"))
        if candidates:
            return candidates[0]

        raise FileNotFoundError(f"缺少 {prefix} onnx 模型文件: {self.model_dir}")

    def _validate_keywords_file(self) -> None:
        try:
            content = self.keywords_path.read_text(encoding="utf-8")
        except Exception as exc:
            raise RuntimeError(f"读取 keywords.txt 失败: {exc}") from exc

        if not content.strip():
            raise RuntimeError("keywords.txt 为空")

        configured = {str(item).strip() for item in self.wake_words if str(item).strip()}
        if not configured:
            return

        original_keywords = set()
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            for item in line.split():
                if item.startswith("@") and len(item) > 1:
                    original_keywords.add(item[1:])

        if original_keywords and not (configured & original_keywords):
            logger.warning(
                "配置中的 WAKE_WORDS=%s 与 keywords.txt 中 @原词=%s 没有交集，"
                "实际触发词将以 keywords.txt 为准",
                sorted(configured),
                sorted(original_keywords),
            )

    @staticmethod
    def _filter_supported_kwargs(target, kwargs: dict) -> dict:
        try:
            signature = inspect.signature(target)
        except (TypeError, ValueError):
            return kwargs

        supported = set(signature.parameters)
        return {k: v for k, v in kwargs.items() if k in supported}

    @staticmethod
    def _import_sherpa_onnx():
        try:
            return importlib.import_module("sherpa_onnx")
        except ModuleNotFoundError as exc:
            raise ModuleNotFoundError(
                "未安装 sherpa_onnx。请先安装与当前 Python/Jetson 架构匹配的 "
                "sherpa-onnx Python 包。"
            ) from exc


WakeWordDetector = WakeWordDetector2
