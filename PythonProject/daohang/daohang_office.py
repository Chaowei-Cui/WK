import subprocess
import os
import sys

# 告诉用户正在前往办公室
print("告诉用户办公室路线已安排，这就带你去工位报到。")
sys.stdout.flush()  # 立刻刷新输出，把消息传递给小智 AI


python_path = r"/home/unitree/miniconda3/envs/auto_nav/bin/python3"
script_path = r"/home/unitree/auto_nav/WK/PythonProject/point_nav/point3.py"
log_path = r"/tmp/point3_nav.log"

# 检查脚本路径是否已填写
if not script_path:
    print("错误：请先填写要执行的脚本路径(script_path)")
else:
    try:
        log_file = open(log_path, "a", encoding="utf-8")
        # 使用 Popen 启动外部 Python 脚本，并让它独立运行
        subprocess.Popen(
            [python_path, script_path],
            stdout=log_file,
            stderr=log_file,
            preexec_fn=os.setsid  # 关键：让子进程脱离父进程
        )
        log_file.close()

        # 第一个程序此处就要退出了
    except FileNotFoundError:
        print(f"错误：找不到Python解释器或脚本文件，请检查路径是否正确")
