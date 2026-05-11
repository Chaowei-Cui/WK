from src.utils.logging_config import get_logger

logger = get_logger(__name__)


def _resolve_arrival_text(args: dict, default_text: str) -> str:
    text = str((args or {}).get("text", "")).strip()
    return text or default_text


async def door_arrival_announce_function(args: dict) -> str:
    text = _resolve_arrival_text(args, "已经到门口啦。")
    logger.info("门口到达播报工具输出: %s", text)
    return text


async def elevator_arrival_announce_function(args: dict) -> str:
    text = _resolve_arrival_text(args, "已经到电梯口啦。")
    logger.info("电梯到达播报工具输出: %s", text)
    return text


async def office_arrival_announce_function(args: dict) -> str:
    text = _resolve_arrival_text(args, "已经到办公室啦。")
    logger.info("办公室到达播报工具输出: %s", text)
    return text
