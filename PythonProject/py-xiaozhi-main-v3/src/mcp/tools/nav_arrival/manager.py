from .tools import (
    door_arrival_announce_function,
    elevator_arrival_announce_function,
    office_arrival_announce_function,
)


class NavArrivalManager:
    def init_tools(self, add_tool, PropertyList, Property, PropertyType):
        tool_props = PropertyList(
            [
                Property(
                    "text",
                    PropertyType.STRING,
                    default_value="",
                )
            ]
        )
        add_tool(
            (
                "self.arrival_door.trigger",
                "门口导航到达后播报",
                tool_props,
                door_arrival_announce_function,
            )
        )
        add_tool(
            (
                "self.arrival_elevator.trigger",
                "电梯导航到达后播报",
                tool_props,
                elevator_arrival_announce_function,
            )
        )
        add_tool(
            (
                "self.arrival_office.trigger",
                "办公室导航到达后播报",
                tool_props,
                office_arrival_announce_function,
            )
        )


_manager = None


def get_nav_arrival_manager():
    global _manager
    if _manager is None:
        _manager = NavArrivalManager()
    return _manager
