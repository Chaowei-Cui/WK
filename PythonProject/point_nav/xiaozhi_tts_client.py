import json
import os
import socket


DEFAULT_SOCKET_PATH = "/tmp/py_xiaozhi_tts_bridge.sock"


def send_text_to_xiaozhi(text: str, timeout: float = 5.0, socket_path: str = None):
    """
    把文本发给正在运行中的 py-xiaozhi 实例，由它继续走服务端音色播报链路。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("text is required")

    target_socket = socket_path or os.environ.get(
        "XIAOZHI_TTS_BRIDGE_SOCKET", DEFAULT_SOCKET_PATH
    )
    payload = (json.dumps({"text": text}, ensure_ascii=False) + "\n").encode("utf-8")

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(target_socket)
        client.sendall(payload)

        response = b""
        while not response.endswith(b"\n"):
            chunk = client.recv(4096)
            if not chunk:
                break
            response += chunk

    if not response:
        raise RuntimeError("xiaozhi bridge returned empty response")

    result = json.loads(response.decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result.get("error", "xiaozhi bridge request failed"))

    return True
