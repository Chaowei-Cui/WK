import queue
import sys
import threading
from pathlib import Path
from typing import Optional

from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger
from src.utils.resource_finder import resource_finder

logger = get_logger(__name__)


class UnitreeAudioSpeaker:
    """
    使用 Unitree G1 音频服务进行机器人本体 TTS 播放。
    """

    def __init__(self, config: Optional[ConfigManager] = None):
        self.config = config or ConfigManager.get_instance()
        self.enabled = bool(
            self.config.get_config("SYSTEM_OPTIONS.ROBOT_AUDIO.ENABLED", False)
        )
        self.speaker_id = int(
            self.config.get_config("SYSTEM_OPTIONS.ROBOT_AUDIO.SPEAKER_ID", 0)
        )
        self.rpc_timeout = float(
            self.config.get_config("SYSTEM_OPTIONS.ROBOT_AUDIO.RPC_TIMEOUT", 10.0)
        )
        self.network_interface = self.config.get_config(
            "SYSTEM_OPTIONS.ROBOT_AUDIO.NETWORK_INTERFACE"
        )
        self.target_volume = self.config.get_config(
            "SYSTEM_OPTIONS.ROBOT_AUDIO.SET_VOLUME"
        )

        self._lock = threading.Lock()
        self._queue = queue.Queue(maxsize=100)
        self._worker_thread = None
        self._running = False
        self._initialized = False
        self._init_attempted = False
        self._client = None

    def is_enabled(self) -> bool:
        return self.enabled

    def is_active(self) -> bool:
        return self.enabled and self._initialized and self._client is not None

    def initialize(self) -> bool:
        if not self.enabled:
            return False

        with self._lock:
            if self._initialized and self._client is not None:
                return True

            if self._init_attempted and self._client is None:
                return False

            self._init_attempted = True

            try:
                sdk_path = self._resolve_sdk_path()
                if str(sdk_path) not in sys.path:
                    sys.path.insert(0, str(sdk_path))

                from unitree_sdk2py.core.channel import ChannelFactoryInitialize
                from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

                interface = self.network_interface or None
                ChannelFactoryInitialize(0, interface)

                client = AudioClient()
                client.SetTimeout(self.rpc_timeout)
                client.Init()

                if self.target_volume is not None:
                    try:
                        client.SetVolume(int(self.target_volume))
                    except Exception as exc:
                        logger.warning(f"设置机器人音量失败: {exc}")

                self._client = client
                self._start_worker()
                self._initialized = True

                logger.info(
                    "Unitree G1 机器人音频已初始化%s",
                    f"，网卡: {interface}" if interface else "",
                )
                return True

            except ModuleNotFoundError as e:
                self._client = None
                missing_name = getattr(e, "name", "") or str(e)
                logger.error(
                    f"初始化 Unitree G1 机器人音频失败，缺少依赖: {missing_name}"
                )
                return False
            except Exception as e:
                self._client = None
                logger.error(f"初始化 Unitree G1 机器人音频失败: {e}")
                return False

    def enqueue_tts(self, text: str) -> bool:
        if not self.enabled:
            return False

        text = (text or "").strip()
        if not text:
            return False

        if not self.initialize():
            return False

        try:
            self._queue.put_nowait(text)
            return True
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                pass

            try:
                self._queue.put_nowait(text)
                logger.warning("机器人TTS队列已满，已丢弃最旧消息")
                return True
            except queue.Full:
                logger.warning("机器人TTS队列仍然已满，忽略当前消息")
                return False

    def _resolve_sdk_path(self) -> Path:
        configured_path = self.config.get_config("SYSTEM_OPTIONS.ROBOT_AUDIO.SDK_PATH")
        candidates = []

        if configured_path:
            candidates.append(Path(configured_path))

        project_root = resource_finder.get_project_root()
        candidates.append(project_root.parent.parent / "unitree_sdk2_python")
        candidates.append(project_root.parent / "unitree_sdk2_python")

        for candidate in candidates:
            resolved = candidate if candidate.is_absolute() else (project_root / candidate)
            if resolved.is_dir():
                return resolved

        raise FileNotFoundError("未找到 unitree_sdk2_python SDK 目录")

    def _start_worker(self):
        if self._worker_thread and self._worker_thread.is_alive():
            return

        self._running = True
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            name="unitree-audio-speaker",
            daemon=True,
        )
        self._worker_thread.start()

    def _worker_loop(self):
        while self._running:
            text = self._queue.get()
            if text is None:
                self._queue.task_done()
                break

            try:
                code = self._client.TtsMaker(text, self.speaker_id)
                if code != 0:
                    logger.warning(f"机器人TTS调用失败，返回码: {code}，文本: {text}")
            except Exception as e:
                logger.error(f"机器人TTS播放失败: {e}")
            finally:
                self._queue.task_done()

    def close(self):
        self._running = False

        if self._worker_thread and self._worker_thread.is_alive():
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            self._worker_thread.join(timeout=1.0)

        self._worker_thread = None
        self._client = None
        self._initialized = False
