import subprocess

from src.utils.logging_config import get_logger

logger = get_logger(__name__)


async def door_navigation_function(args: dict) -> str:
    """
    响应“门口”“大门”指令，调用指定脚本执行导航
    :param args: 工具调用参数（无参数）
    :return: 执行结果文本
    """
    try:
        python_path = r"/home/unitree/miniconda3/envs/auto_nav/bin/python3"
        script_path = r"/home/unitree/auto_nav/WK/PythonProject/daohang/daohang_door.py"

        if not script_path.strip():
            return "错误：脚本路径未设置，请先配置门口导航脚本路径"

        result = subprocess.run(
            [python_path, script_path],
            capture_output=True,
            text=True,
            check=True,
            encoding="utf-8",
            errors="ignore",
        )

        print(f"[{script_path} 输出] {result.stdout.strip()}")
        logger.info(f"门口导航脚本执行输出: {result.stdout.strip()}")

        output = result.stdout.strip() or "门口导航操作执行成功（无输出）"
        return f"已开始导航到门口：{output}"

    except subprocess.CalledProcessError as e:
        error_msg = f"脚本执行失败（状态码：{e.returncode}）：{e.stderr.strip()}"
        logger.error(error_msg)
        return error_msg
    except FileNotFoundError:
        error_msg = f"未找到文件，请检查路径：Python=/home/unitree/miniconda3/envs/auto_nav/bin/python3，脚本=/home/unitree/auto_nav/WK/PythonProject/daohang/daohang_door.py"
        logger.error(error_msg)
        return error_msg
    except Exception as e:
        error_msg = f"门口导航工具异常：{str(e)}"
        logger.error(error_msg)
        return error_msg
