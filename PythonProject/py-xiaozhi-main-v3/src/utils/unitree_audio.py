import os
import queue
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

import numpy as np
import soxr

from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger
from src.utils.resource_finder import resource_finder

logger = get_logger(__name__)


class UnitreeAudioSpeaker:
    """
    使用 Unitree G1 音频服务进行机器人本体播报。

    支持两种模式：
    1. 本地 TTS：文本直接发送给机器人 `TtsMaker`
    2. 远端 TTS 音频流：将小智服务端返回的音频解码后经 `PlayStream` 播放
    """

    ROBOT_PCM_SAMPLE_RATE = 16000
    ROBOT_PCM_CHANNELS = 1
    REMOTE_STREAM_APP_NAME = "xiaozhi_remote_tts"
    MUSIC_STREAM_APP_NAME = "xiaozhi_music"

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
        self.use_remote_tts_stream = bool(
            self.config.get_config(
                "SYSTEM_OPTIONS.ROBOT_AUDIO.USE_REMOTE_TTS_STREAM", False
            )
        ) or os.environ.get("UNITREE_USE_REMOTE_TTS_STREAM", "0") == "1"

        self._lock = threading.Lock()
        self._queue = queue.Queue(maxsize=100)
        self._worker_thread = None
        self._running = False
        self._initialized = False
        self._init_attempted = False
        self._client = None
        self._remote_stream_id = None
        self._remote_stream_input_rate = None
        self._remote_stream_resampler = None
        self._music_stream_id = None
        self._music_stream_input_rate = None
        self._music_stream_resampler = None

    def is_enabled(self) -> bool:
        return self.enabled

    def is_active(self) -> bool:
        return self.enabled and self._initialized and self._client is not None

    def is_remote_tts_stream_enabled(self) -> bool:
        return self.is_active() and self.use_remote_tts_stream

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
                    "Unitree G1 机器人音频已初始化%s，远端TTS流模式: %s",
                    f"，网卡: {interface}" if interface else "",
                    self.use_remote_tts_stream,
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

        return self._enqueue_command({"type": "tts", "text": text})

    def start_remote_tts_stream(self, input_sample_rate: int) -> bool:
        if not self.is_remote_tts_stream_enabled():
            return False

        with self._lock:
            self._remote_stream_id = str(uuid.uuid4())
            self._remote_stream_input_rate = int(input_sample_rate)

            if self._remote_stream_input_rate != self.ROBOT_PCM_SAMPLE_RATE:
                self._remote_stream_resampler = soxr.ResampleStream(
                    self._remote_stream_input_rate,
                    self.ROBOT_PCM_SAMPLE_RATE,
                    self.ROBOT_PCM_CHANNELS,
                    dtype="int16",
                    quality="QQ",
                )
            else:
                self._remote_stream_resampler = None

        logger.info(
            "开始机器人远端TTS流播放: stream_id=%s, input_rate=%sHz",
            self._remote_stream_id,
            self._remote_stream_input_rate,
        )
        return True

    def enqueue_pcm(self, pcm_data: bytes, sample_rate: int) -> bool:
        if not pcm_data or not self.is_remote_tts_stream_enabled():
            return False

        if self._remote_stream_id is None or self._remote_stream_input_rate != int(
            sample_rate
        ):
            self.start_remote_tts_stream(sample_rate)

        pcm_data = self._resample_pcm_for_robot(pcm_data, last=False)
        if not pcm_data:
            return False

        return self._enqueue_command(
            {
                "type": "pcm",
                "app_name": self.REMOTE_STREAM_APP_NAME,
                "stream_id": self._remote_stream_id,
                "pcm_data": pcm_data,
            }
        )

    def stop_remote_tts_stream(self) -> bool:
        if not self.is_remote_tts_stream_enabled():
            return False

        with self._lock:
            stream_id = self._remote_stream_id
            if stream_id is None:
                return False

        tail_pcm = self._resample_pcm_for_robot(b"", last=True)
        if tail_pcm:
            self._enqueue_command(
                {
                    "type": "pcm",
                    "app_name": self.REMOTE_STREAM_APP_NAME,
                    "stream_id": stream_id,
                    "pcm_data": tail_pcm,
                }
            )

        queued = self._enqueue_command(
            {
                "type": "stop_stream",
                "app_name": self.REMOTE_STREAM_APP_NAME,
                "stream_id": stream_id,
            }
        )

        with self._lock:
            self._remote_stream_id = None
            self._remote_stream_input_rate = None
            self._remote_stream_resampler = None

        return queued

    def start_music_stream(self, input_sample_rate: int) -> Optional[str]:
        if not self.is_active():
            return None

        with self._lock:
            self._music_stream_id = str(uuid.uuid4())
            self._music_stream_input_rate = int(input_sample_rate)

            if self._music_stream_input_rate != self.ROBOT_PCM_SAMPLE_RATE:
                self._music_stream_resampler = soxr.ResampleStream(
                    self._music_stream_input_rate,
                    self.ROBOT_PCM_SAMPLE_RATE,
                    self.ROBOT_PCM_CHANNELS,
                    dtype="int16",
                    quality="QQ",
                )
            else:
                self._music_stream_resampler = None

            stream_id = self._music_stream_id

        logger.info(
            "开始机器人音乐流播放: stream_id=%s, input_rate=%sHz",
            stream_id,
            self._music_stream_input_rate,
        )
        return stream_id

    def enqueue_music_pcm(self, pcm_data: bytes, sample_rate: int) -> bool:
        if not pcm_data or not self.is_active():
            return False

        if self._music_stream_id is None or self._music_stream_input_rate != int(
            sample_rate
        ):
            self.start_music_stream(sample_rate)

        pcm_data = self._resample_music_pcm_for_robot(pcm_data, last=False)
        if not pcm_data:
            return False

        return self._enqueue_command(
            {
                "type": "pcm",
                "app_name": self.MUSIC_STREAM_APP_NAME,
                "stream_id": self._music_stream_id,
                "pcm_data": pcm_data,
            }
        )

    def stop_music_stream(self) -> bool:
        if not self.is_active():
            return False

        with self._lock:
            stream_id = self._music_stream_id
            if stream_id is None:
                return False

        tail_pcm = self._resample_music_pcm_for_robot(b"", last=True)
        if tail_pcm:
            self._enqueue_command(
                {
                    "type": "pcm",
                    "app_name": self.MUSIC_STREAM_APP_NAME,
                    "stream_id": stream_id,
                    "pcm_data": tail_pcm,
                }
            )

        queued = self._enqueue_command(
            {
                "type": "stop_stream",
                "app_name": self.MUSIC_STREAM_APP_NAME,
                "stream_id": stream_id,
            }
        )

        with self._lock:
            self._music_stream_id = None
            self._music_stream_input_rate = None
            self._music_stream_resampler = None

        return queued

    def abort_music_stream(self) -> bool:
        if not self.is_active():
            return False

        with self._lock:
            stream_id = self._music_stream_id
            self._music_stream_id = None
            self._music_stream_input_rate = None
            self._music_stream_resampler = None

        cleared = 0
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
                cleared += 1
            except queue.Empty:
                break

        if self._client is not None and stream_id is not None:
            try:
                self._client.PlayStop(self.MUSIC_STREAM_APP_NAME)
                logger.info(
                    "已中止机器人音乐流播放: stream_id=%s, cleared=%s",
                    stream_id,
                    cleared,
                )
                return True
            except Exception as exc:
                logger.error(f"中止机器人音乐流失败: {exc}")
                return False

        return cleared > 0

    def abort_remote_tts_stream(self) -> bool:
        if not self.is_remote_tts_stream_enabled():
            return False

        with self._lock:
            stream_id = self._remote_stream_id
            self._remote_stream_id = None
            self._remote_stream_input_rate = None
            self._remote_stream_resampler = None

        cleared = 0
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
                cleared += 1
            except queue.Empty:
                break

        if self._client is not None and stream_id is not None:
            try:
                self._client.PlayStop(self.REMOTE_STREAM_APP_NAME)
                logger.info(
                    "已中止机器人远端TTS流播放: stream_id=%s, cleared=%s",
                    stream_id,
                    cleared,
                )
                return True
            except Exception as exc:
                logger.error(f"中止机器人远端TTS流失败: {exc}")
                return False

        return cleared > 0

    def wait_for_pending_audio(self, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.05)
        return self._queue.unfinished_tasks == 0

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
            command = self._queue.get()
            if command is None:
                self._queue.task_done()
                break

            try:
                command_type = command.get("type")

                if command_type == "tts":
                    text = command.get("text", "")
                    code = self._client.TtsMaker(text, self.speaker_id)
                    if code != 0:
                        logger.warning(
                            f"机器人TTS调用失败，返回码: {code}，文本: {text}"
                        )
                elif command_type == "pcm":
                    code, _ = self._client.PlayStream(
                        command["app_name"],
                        command["stream_id"],
                        command["pcm_data"],
                    )
                    if code != 0:
                        logger.warning(
                            "机器人PlayStream调用失败，返回码: %s, stream_id: %s",
                            code,
                            command["stream_id"],
                        )
                elif command_type == "stop_stream":
                    self._client.PlayStop(command["app_name"])
            except Exception as e:
                logger.error(f"机器人TTS播放失败: {e}")
            finally:
                self._queue.task_done()

    def _enqueue_command(self, command: dict) -> bool:
        try:
            self._queue.put_nowait(command)
            return True
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                pass

            try:
                self._queue.put_nowait(command)
                logger.warning("机器人音频队列已满，已丢弃最旧消息")
                return True
            except queue.Full:
                logger.warning("机器人音频队列仍然已满，忽略当前消息")
                return False

    def _resample_pcm_for_robot(self, pcm_data: bytes, last: bool) -> bytes:
        if self._remote_stream_input_rate is None:
            return b""

        if self._remote_stream_input_rate == self.ROBOT_PCM_SAMPLE_RATE:
            return pcm_data

        if self._remote_stream_resampler is None:
            return b""

        audio_array = (
            np.frombuffer(pcm_data, dtype=np.int16)
            if pcm_data
            else np.empty(0, dtype=np.int16)
        )
        resampled = self._remote_stream_resampler.resample_chunk(
            audio_array, last=last
        )
        if len(resampled) == 0:
            return b""
        return resampled.astype(np.int16).tobytes()

    def _resample_music_pcm_for_robot(self, pcm_data: bytes, last: bool) -> bytes:
        if self._music_stream_input_rate is None:
            return b""

        if self._music_stream_input_rate == self.ROBOT_PCM_SAMPLE_RATE:
            return pcm_data

        if self._music_stream_resampler is None:
            return b""

        audio_array = (
            np.frombuffer(pcm_data, dtype=np.int16)
            if pcm_data
            else np.empty(0, dtype=np.int16)
        )
        resampled = self._music_stream_resampler.resample_chunk(audio_array, last=last)
        if len(resampled) == 0:
            return b""
        return resampled.astype(np.int16).tobytes()

    def close(self):
        self._running = False

        if self.is_active():
            self.abort_music_stream()

        if self.is_remote_tts_stream_enabled():
            self.abort_remote_tts_stream()

        if self._worker_thread and self._worker_thread.is_alive():
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            self._worker_thread.join(timeout=1.0)

        self._worker_thread = None
        self._client = None
        self._initialized = False
