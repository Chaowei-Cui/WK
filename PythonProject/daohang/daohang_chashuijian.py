import os
import subprocess
import sys

# 告诉用户正在前往茶水间
print("告诉用户茶水间路线已确认，这就带你去茶水间。")
sys.stdout.flush()

python_path = r"/home/unitree/miniconda3/envs/auto_nav/bin/python3"
script_path = r"/home/unitree/auto_nav/WK/PythonProject/point_nav/point6.py"
log_path = r"/tmp/point6_nav.log"

if not script_path:
    print("错误：请先填写要执行的脚本路径(script_path)")
else:
    try:
        log_file = open(log_path, "a", encoding="utf-8")
        subprocess.Popen(
            [python_path, script_path],
            stdout=log_file,
            stderr=log_file,
            preexec_fn=os.setsid,
        )
        log_file.close()
    except FileNotFoundError:
        print("错误：找不到Python解释器或脚本文件，请检查路径是否正确")
