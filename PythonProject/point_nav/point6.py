#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import math
import os
import threading

import actionlib
import rospy
import tf.transformations as tft
from move_base_msgs.msg import MoveBaseAction, MoveBaseGoal
from playsound import playsound


class NavPointPlayer:
    def __init__(
        self,
        target_x,
        target_y,
        target_theta,
        audio_file,
        threshold=0.5,
    ):
        self.target_x = target_x
        self.target_y = target_y
        self.target_theta = target_theta
        self.audio_file = audio_file
        self.threshold = threshold
        self.reached = False

        self.client = actionlib.SimpleActionClient("/move_base", MoveBaseAction)

        rospy.loginfo("等待 move_base 服务器...")
        self.client.wait_for_server(timeout=rospy.Duration(30))
        rospy.loginfo("move_base 服务器已连接")

        self.send_goal()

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
        def _play():
            abs_path = os.path.abspath(self.audio_file)
            try:
                playsound(abs_path)
                rospy.loginfo("[完成] 音频播放结束，退出程序。")
            except Exception as exc:
                rospy.logerr(f"[错误] 音频播放失败: {exc}")
            finally:
                rospy.signal_shutdown("任务完成")

        thread = threading.Thread(target=_play, daemon=True)
        thread.start()


if __name__ == "__main__":
    try:
        rospy.init_node("nav_point_player_5")

        # ===== 茶水间目标点 =====
        target_x = 1.69
        target_y = -1.3
        target_theta = 0
        audio_file = "/home/unitree/auto_nav/WK/PythonProject/yinping/茶水间.mp3"
        threshold = 0.5

        node = NavPointPlayer(
            target_x,
            target_y,
            target_theta,
            audio_file,
            threshold,
        )
        rospy.spin()

    except rospy.ROSInterruptException:
        rospy.loginfo("程序被中断")
    except Exception as e:
        rospy.logerr(f"程序异常: {e}", exc_info=True)
