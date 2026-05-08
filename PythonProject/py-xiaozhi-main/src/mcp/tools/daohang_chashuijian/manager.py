from dataclasses import dataclass, field
from enum import Enum

from .tools import tea_room_navigation_function


class PropertyType(Enum):
    BOOLEAN = "boolean"
    INTEGER = "integer"
    STRING = "string"


@dataclass
class Property:
    name: str
    type: PropertyType
    description: str = ""
    default_value: any = None
    required: bool = False
    min_value: int = None
    max_value: int = None


@dataclass
class PropertyList:
    properties: list[Property] = field(default_factory=list)


class TeaRoomManager:
    def __init__(self):
        pass

    def init_tools(self, add_tool, PropertyList, Property, PropertyType):
        tool_props = PropertyList([])
        add_tool(
            (
                "self.tea_room.trigger",
                "响应茶水间/茶歇区/饮水区导航请求，调用指定脚本",
                tool_props,
                tea_room_navigation_function,
            )
        )


_manager = None


def get_tea_room_manager():
    global _manager
    if _manager is None:
        _manager = TeaRoomManager()
    return _manager
