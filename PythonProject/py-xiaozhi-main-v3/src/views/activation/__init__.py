"""设备激活视图包.

避免在包导入阶段就加载 GUI 模块，否则 CLI 模式下即使只导入
`cli_activation`，也会因为 `activation_window` 依赖 `PyQt5` 而失败。
"""

__all__ = ["ActivationWindow", "CLIActivation"]


def __getattr__(name):
    if name == "ActivationWindow":
        from .activation_window import ActivationWindow

        return ActivationWindow
    if name == "CLIActivation":
        from .cli_activation import CLIActivation

        return CLIActivation
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
