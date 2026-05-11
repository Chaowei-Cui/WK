import asyncio
import json
import os
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from src.utils.logging_config import get_logger

logger = get_logger(__name__)


DEFAULT_SOCKET_PATH = "/tmp/py_xiaozhi_tts_bridge.sock"


class LocalTtsBridgeServer:
    """
    提供一个本地 Unix Socket 桥接入口。

    支持两种请求：
    1. 直接发送文本，由当前运行中的 py-xiaozhi 实例继续走 `_send_text_tts()`
    2. 发送 MCP 工具名，由 py-xiaozhi 先执行本地工具，再播报工具结果
    """

    def __init__(
        self,
        send_text_callback: Callable[[str], Awaitable[None]],
        execute_tool_callback: Optional[
            Callable[[str, dict[str, Any]], Awaitable[None]]
        ] = None,
        socket_path: Optional[str] = None,
    ):
        self._send_text_callback = send_text_callback
        self._execute_tool_callback = execute_tool_callback
        self.socket_path = socket_path or os.environ.get(
            "XIAOZHI_TTS_BRIDGE_SOCKET", DEFAULT_SOCKET_PATH
        )
        self._server = None

    async def start(self):
        if self._server is not None:
            return

        socket_file = Path(self.socket_path)
        socket_file.parent.mkdir(parents=True, exist_ok=True)

        if socket_file.exists():
            socket_file.unlink()

        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=self.socket_path,
        )
        logger.info("本地TTS桥接服务已启动: %s", self.socket_path)

    async def close(self):
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

        socket_file = Path(self.socket_path)
        if socket_file.exists():
            socket_file.unlink()

        logger.info("本地TTS桥接服务已关闭")

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            raw = await reader.readline()
            if not raw:
                await self._write_response(writer, ok=False, error="empty request")
                return

            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                await self._write_response(writer, ok=False, error="invalid json")
                return

            request_type = str(payload.get("type", "text")).strip().lower()
            if request_type == "tool":
                tool_name = str(payload.get("tool_name", "")).strip()
                arguments = payload.get("arguments", {})
                if not tool_name:
                    await self._write_response(
                        writer, ok=False, error="tool_name is required"
                    )
                    return
                if not isinstance(arguments, dict):
                    await self._write_response(
                        writer, ok=False, error="arguments must be an object"
                    )
                    return
                if self._execute_tool_callback is None:
                    await self._write_response(
                        writer, ok=False, error="tool bridge is not available"
                    )
                    return

                await self._execute_tool_callback(tool_name, arguments)
                await self._write_response(writer, ok=True)
                logger.info("本地桥接已触发MCP工具到小智: %s", tool_name)
                return

            text = str(payload.get("text", "")).strip()
            if not text:
                await self._write_response(writer, ok=False, error="text is required")
                return

            await self._send_text_callback(text)
            await self._write_response(writer, ok=True)
            logger.info("本地TTS桥接已转发文本到小智: %s", text)

        except Exception as exc:
            logger.error("处理本地TTS桥接请求失败: %s", exc, exc_info=True)
            await self._write_response(writer, ok=False, error=str(exc))
        finally:
            writer.close()
            await writer.wait_closed()

    async def _write_response(self, writer: asyncio.StreamWriter, ok: bool, error: str = ""):
        response = {"ok": ok}
        if error:
            response["error"] = error
        writer.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        await writer.drain()
