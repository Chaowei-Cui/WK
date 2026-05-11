
## 建图
### terminal 1 -- 建图
cd /home/unitree/auto_nav/WK/G1Nav2D

source devel/setup.bash

roslaunch fastlio mapping.launch

### terminal 2 -- 保存
rosrun map_server map_saver map:=/projected_map -f /home/unitree/auto_nav/map/map

### terminal 3 -- 修改地图

gimp


## 导航栈
## terminal 1
cd /home/unitree/auto_nav/WK/G1Nav2D

source devel/setup.bash

roslaunch fastlio navigation.launch

## terminal 2
cd /home/unitree/auto_nav/WK/G1Nav2D 

source devel/setup.bash 

rosservice call /slam_reloc "{pcd_path: '/home/unitree/auto_nav/WK/G1Nav2D/src/fastlio2/PCD/map.pcd', x: 0.0, y: 0.0, z: 0.0, roll: 0.0, pitch: 0.0, yaw: 0.0}"


##  机器人运控

cd /home/unitree/auto_nav/WK/unitree_sdk2_python/example/g1/high_level

```bash
#提供了多种可选择的运控

#基础的MPC控制
g1_control_mpc.py

#速度较快的mpc
g1_control_mpc_fast.py

#行走稳定的mpc
g1_control_mpc_stable.py

#自适应mpc
g1_control_mpc_stable_fast.py

#纯开环
g1_control_openloop.py

#闭环PID
g1_control_pid.py

#使用下方代码替换文件名和网口名即可
python3 g1_control_mpc.py eth0 # 或其他 g1_control_*.py

```


##  小智

cd /home/unitree/auto_nav/WK/PythonProject/py-xiaozhi-main-v2

python main.py