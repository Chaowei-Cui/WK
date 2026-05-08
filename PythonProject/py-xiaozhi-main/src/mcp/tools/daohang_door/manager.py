from dataclasses import dataclass, field
from enum import Enum

from .tools import door_navigation_function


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


class DoorManager:
    def __init__(self):
        pass

    def init_tools(self, add_tool, PropertyList, Property, PropertyType):
        tool_props = PropertyList([])
        add_tool(
            (
                "self.door.trigger",
                "响应门口/大门/门导航请求，调用指定脚本",
                tool_props,
                door_navigation_function,
            )
        )


_manager = None


def get_door_manager():
    global _manager
    if _manager is None:
        _manager = DoorManager()
    return _manager
