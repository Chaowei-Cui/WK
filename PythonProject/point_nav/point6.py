#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

import actionlib
import rospy
import tf.transformations as tft
from move_base_msgs.msg import MoveBaseAction, MoveBaseGoal


class NavPointPlayer:
    def __init__(
        self,
        target_x,
        target_y,
        target_theta,
        audio_file,
        threshold=0.5,
        network_interface="eth0",
        volume=100,
    ):
        self.target_x = target_x
        self.target_y = target_y
        self.target_theta = target_theta
        self.audio_file = audio_file
        self.threshold = threshold
        self.network_interface = network_interface
        self.volume = volume
        self.reached = False
        self.audio_played = False
        self.audio_client = None
        self.stream_app_name = "point_nav_player"

        self.client = actionlib.SimpleActionClient("/move_base", MoveBaseAction)

        rospy.loginfo("等待 move_base 服务器...")
        self.client.wait_for_server(timeout=rospy.Duration(30))
        rospy.loginfo("move_base 服务器已连接")

        self._init_robot_audio()
        self.send_goal()

    def _resolve_sdk_path(self):
        candidates = [
            Path("/home/unitree/auto_nav/WK/unitree_sdk2_python"),
            Path(__file__).resolve().parents[2] / "unitree_sdk2_python",
            Path(__file__).resolve().parents[1] / "unitree_sdk2_python",
        ]

        for candidate in candidates:
            if candidate.is_dir():
                return candidate

        raise FileNotFoundError("未找到 unitree_sdk2_python SDK 目录")

    def _ensure_unitree_python_paths(self, sdk_path):
        paths = [sdk_path]
        python_version = f"python{sys.version_info.major}.{sys.version_info.minor}"
        candidate_site_packages = [
            Path("/home/unitree/miniconda3/envs/auto_nav/lib")
            / python_version
            / "site-packages",
            Path("/home/unitree/miniconda3/envs/py-xiaozhi/lib")
            / python_version
            / "site-packages",
            Path("/home/unitree/miniconda3/envs/vln/lib")
            / python_version
            / "site-packages",
        ]
        paths.extend(path for path in candidate_site_packages if path.is_dir())

        for path in reversed(paths):
            path_str = str(path)
            if path_str not in sys.path:
                sys.path.insert(0, path_str)

    def _init_robot_audio(self):
        try:
            sdk_path = self._resolve_sdk_path()
            self._ensure_unitree_python_paths(sdk_path)

            from unitree_sdk2py.core.channel import ChannelFactoryInitialize
            from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

            ChannelFactoryInitialize(0, self.network_interface)
            self.audio_client = AudioClient()
            self.audio_client.SetTimeout(10.0)
            self.audio_client.Init()

            if self.volume is not None:
                try:
                    self.audio_client.SetVolume(int(self.volume))
                except Exception as exc:
                    rospy.logwarn(f"设置机器人音量失败: {exc}")

            rospy.loginfo("Unitree G1 本体音频初始化成功")
        except Exception as exc:
            self.audio_client = None
            rospy.logerr(f"Unitree G1 本体音频初始化失败: {exc}", exc_info=True)
            rospy.logerr(
                "请确认运行在 auto_nav/py-xiaozhi 等已安装 cyclonedds 的环境，"
                "或已安装 unitree_sdk2_python 依赖。"
            )

    def send_goal(self):
        goal = MoveBaseGoal()
        goal.target_pose.header.frame_id = "map"
        goal.target_pose.header.stamp = rospy.Time.now()
        goal.target_pose.pose.position.x = self.target_x
        goal.target_pose.pose.position.y = self.target_y

        q = tft.quaternion_from_euler(0, 0, self.target_theta)
        q = q / math.sqrt(sum(qi**2 for qi in q))
        goal.target_pose.pose.orientation.x = q[0]
        goal.target_pose.pose.orientation.y = q[1]
        goal.target_pose.pose.orientation.z = q[2]
        goal.target_pose.pose.orientation.w = q[3]

        rospy.loginfo(
            f"[导航目标] x={self.target_x}, y={self.target_y}, θ={self.target_theta:.4f}"
        )
        self.client.send_goal(
            goal,
            done_cb=self.done_callback,
            active_cb=self.active_callback,
            feedback_cb=self.feedback_callback,
        )

    def active_callback(self):
        rospy.loginfo("[状态] 导航目标已激活，机器人开始移动")

    def feedback_callback(self, feedback):
        if self.reached:
            return

        current_pose = feedback.base_position.pose
        dx = current_pose.position.x - self.target_x
        dy = current_pose.position.y - self.target_y
        dist = math.hypot(dx, dy)

        rospy.loginfo_throttle(
            2,
            f"[当前位置] ({current_pose.position.x:.2f}, {current_pose.position.y:.2f}) -> 距离目标 {dist:.2f} m",
        )

    def done_callback(self, state, result):
        if state == actionlib.GoalStatus.SUCCEEDED:
            rospy.loginfo("[到达目标] 导航成功，播放到达音频...")
            self.reached = True
            self.play_audio()
        else:
            rospy.logwarn(f"[导航失败] 状态码: {state}, 原因: {result}")

    def play_audio(self):
        if self.audio_played:
            return
        self.audio_played = True

        def _play():
            abs_path = os.path.abspath(self.audio_file)
            try:
                if not os.path.exists(abs_path):
                    rospy.logerr(f"[错误] 音频文件不存在: {abs_path}")
                    return

                if self.audio_client is None:
                    rospy.logerr("[错误] Unitree G1 本体音频未初始化，无法播放")
                    return

                pcm_data = self._decode_audio_to_pcm(abs_path)
                self._play_pcm_via_unitree(pcm_data)
                rospy.loginfo("[完成] 音频播放结束，退出程序。")
            except Exception as exc:
                rospy.logerr(f"[错误] 音频播放失败: {exc}", exc_info=True)
            finally:
                rospy.signal_shutdown("任务完成")

        thread = threading.Thread(target=_play, daemon=True)
        thread.start()

    def _decode_audio_to_pcm(self, audio_path):
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            audio_path,
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-",
        ]
        result = subprocess.run(cmd, capture_output=True, check=True)
        if not result.stdout:
            raise RuntimeError("ffmpeg 未输出 PCM 数据")
        return result.stdout

    def _play_pcm_via_unitree(self, pcm_data):
        stream_id = str(uuid4())
        chunk_size = 32000
        bytes_per_second = 16000 * 2

        offset = 0
        while offset < len(pcm_data) and not rospy.is_shutdown():
            chunk = pcm_data[offset : offset + chunk_size]
            ret_code, _ = self.audio_client.PlayStream(
                self.stream_app_name,
                stream_id,
                chunk,
            )
            if ret_code != 0:
                raise RuntimeError(f"Unitree PlayStream 调用失败，返回码: {ret_code}")

            offset += len(chunk)
            time.sleep(len(chunk) / bytes_per_second)

        self.audio_client.PlayStop(self.stream_app_name)


if __name__ == "__main__":
    try:
        rospy.init_node("nav_point_player_5")

        # ===== 茶水间目标点 =====
        target_x = -1.37
        target_y = -0.04
        target_theta = 0
        audio_file = "/home/unitree/auto_nav/WK/PythonProject/yinping/茶水间.mp3"
        threshold = 0.5
        network_interface = os.environ.get("UNITREE_NETWORK_INTERFACE", "eth0")
        volume = 100

        node = NavPointPlayer(
            target_x,
            target_y,
            target_theta,
            audio_file,
            threshold,
            network_interface=network_interface,
            volume=volume,
        )
        rospy.spin()

    except rospy.ROSInterruptException:
        rospy.loginfo("程序被中断")
    except Exception as e:
        rospy.logerr(f"程序异常: {e}", exc_info=True)
