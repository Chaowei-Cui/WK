import json
import queue
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Optional

from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger
from src.utils.resource_finder import resource_finder

logger = get_logger(__name__)


@dataclass
class UnitreeAsrMessage:
    text: str
    raw: str
    is_final: bool = False
    confidence: Optional[float] = None
    language: Optional[str] = None
    index: Optional[int] = None


class UnitreeAsrClient:
    """
    Subscribe to G1 ASR result topic.

    Based on the published Unitree G1 examples, ASR text is emitted on the DDS
    topic `rt/audio_msg` as `std_msgs/String`, while the `voice` service client
    mainly exposes TTS/playback RPCs.
    """

    AUDIO_TOPIC = "rt/audio_msg"

    def __init__(
        self,
        network_interface: Optional[str] = None,
        timeout: Optional[float] = None,
        sdk_path: Optional[str] = None,
        settle_time: float = 0.6,
    ):
        self.config = ConfigManager.get_instance()
        self.network_interface = network_interface or self.config.get_config(
            "SYSTEM_OPTIONS.ROBOT_AUDIO.NETWORK_INTERFACE"
        )
        self.timeout = float(
            timeout
            if timeout is not None
            else self.config.get_config("SYSTEM_OPTIONS.ROBOT_AUDIO.RPC_TIMEOUT", 8.0)
        )
        self.sdk_path = sdk_path or self.config.get_config(
            "SYSTEM_OPTIONS.ROBOT_AUDIO.SDK_PATH", "../../unitree_sdk2_python"
        )
        self.settle_time = max(0.0, float(settle_time))

        self._subscriber = None
        self._initialized = False
        self._message_queue: "queue.Queue[UnitreeAsrMessage]" = queue.Queue(maxsize=100)
        self._pending: Deque[UnitreeAsrMessage] = deque()

    def initialize(self) -> None:
        if self._initialized:
            return

        self._bootstrap_sdk(self.sdk_path)

        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_

        ChannelFactoryInitialize(0, self.network_interface)

        self._subscriber = ChannelSubscriber(self.AUDIO_TOPIC, String_)
        self._subscriber.Init(self._on_message, 20)
        self._initialized = True

        logger.info(
            "G1 ASR订阅初始化成功，主题: %s%s",
            self.AUDIO_TOPIC,
            f"，网卡: {self.network_interface}" if self.network_interface else "",
        )

    def close(self) -> None:
        if self._subscriber is not None:
            try:
                self._subscriber.Close()
            except Exception:
                pass
        self._subscriber = None
        self._initialized = False

    def recognize_once(self, timeout: Optional[float] = None) -> Optional[str]:
        """
        Wait for one ASR utterance from `rt/audio_msg`.

        We keep a short settle window so partial updates for the same utterance
        can collapse into one final text before forwarding to Xiaozhi.
        """
        self.initialize()

        deadline = time.monotonic() + (
            self.timeout if timeout is None else max(0.0, float(timeout))
        )
        current: Optional[UnitreeAsrMessage] = None

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return current.text if current else None

            wait_timeout = remaining
            if current is not None and self.settle_time > 0:
                wait_timeout = min(wait_timeout, self.settle_time)

            message = self._next_message(wait_timeout)
            if message is None:
                return current.text if current else None

            if current is None:
                current = message
                if current.is_final:
                    return current.text
                continue

            if self._same_utterance(current, message):
                current = self._prefer_message(current, message)
                if current.is_final:
                    return current.text
                continue

            self._pending.appendleft(message)
            return current.text

    def _on_message(self, sample) -> None:
        raw_text = (getattr(sample, "data", "") or "").strip()
        if not raw_text:
            return

        message = self._parse_message(raw_text)
        if message is None or not message.text:
            return

        try:
            self._message_queue.put_nowait(message)
        except queue.Full:
            try:
                self._message_queue.get_nowait()
            except queue.Empty:
                pass

            try:
                self._message_queue.put_nowait(message)
            except queue.Full:
                logger.warning("G1 ASR消息队列已满，丢弃最新识别结果: %s", message.text)

    def _next_message(self, timeout: float) -> Optional[UnitreeAsrMessage]:
        if self._pending:
            return self._pending.popleft()

        try:
            return self._message_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    @staticmethod
    def _parse_message(raw_text: str) -> Optional[UnitreeAsrMessage]:
        parsed = None
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            text = raw_text.strip()
            return UnitreeAsrMessage(text=text, raw=raw_text, is_final=True) if text else None

        if isinstance(parsed, dict):
            if "play_state" in parsed and len(parsed) == 1:
                return None

            text = UnitreeAsrClient._extract_text(parsed)
            if not text:
                return None

            return UnitreeAsrMessage(
                text=text,
                raw=raw_text,
                is_final=bool(UnitreeAsrClient._extract_value(parsed, "is_final", False)),
                confidence=UnitreeAsrClient._extract_float(parsed, "confidence"),
                language=UnitreeAsrClient._extract_value(parsed, "language"),
                index=UnitreeAsrClient._extract_int(parsed, "index"),
            )

        if isinstance(parsed, str):
            text = parsed.strip()
            return UnitreeAsrMessage(text=text, raw=raw_text, is_final=True) if text else None

        return None

    @staticmethod
    def _extract_text(payload) -> Optional[str]:
        queue_ = [payload]
        while queue_:
            current = queue_.pop(0)
            if isinstance(current, dict):
                for key in ("text", "result", "transcript", "sentence", "content", "message"):
                    value = current.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
                queue_.extend(current.values())
            elif isinstance(current, list):
                queue_.extend(current)
            elif isinstance(current, str) and current.strip():
                return current.strip()
        return None

    @staticmethod
    def _extract_value(payload, key: str, default=None):
        queue_ = [payload]
        while queue_:
            current = queue_.pop(0)
            if isinstance(current, dict):
                if key in current:
                    return current[key]
                queue_.extend(current.values())
            elif isinstance(current, list):
                queue_.extend(current)
        return default

    @staticmethod
    def _extract_float(payload, key: str) -> Optional[float]:
        value = UnitreeAsrClient._extract_value(payload, key)
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _extract_int(payload, key: str) -> Optional[int]:
        value = UnitreeAsrClient._extract_value(payload, key)
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _same_utterance(first: UnitreeAsrMessage, second: UnitreeAsrMessage) -> bool:
        if first.index is not None and second.index is not None:
            return first.index == second.index

        if first.text == second.text:
            return True

        return first.text in second.text or second.text in first.text

    @staticmethod
    def _prefer_message(first: UnitreeAsrMessage, second: UnitreeAsrMessage) -> UnitreeAsrMessage:
        if second.is_final and not first.is_final:
            return second
        if len(second.text) >= len(first.text):
            return second
        return first

    @staticmethod
    def _bootstrap_sdk(sdk_path: str) -> None:
        project_root = resource_finder.get_project_root()
        candidates = [Path(sdk_path)]
        candidates.append(project_root.parent.parent / "unitree_sdk2_python")
        candidates.append(project_root.parent / "unitree_sdk2_python")

        resolved_path = None
        for candidate in candidates:
            candidate_path = (
                candidate if candidate.is_absolute() else (project_root / candidate).resolve()
            )
            if candidate_path.is_dir():
                resolved_path = candidate_path
                break

        if resolved_path is None:
            raise FileNotFoundError(f"未找到 unitree_sdk2_python SDK 目录: {sdk_path}")

        resolved_str = str(resolved_path)
        if resolved_str not in sys.path:
            sys.path.insert(0, resolved_str)
