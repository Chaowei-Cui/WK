import time
import sys
from typing import Tuple, Callable, Any
from unitree_sdk2py.core.channel import ChannelFactoryInitialize
from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient
from unitree_sdk2py.g1.loco.g1_loco_client import LocoClient

# ================= 配置参数 =================
MAX_RETRIES = 3               # 最大重试次数
RETRY_DELAY = 1.0              # 重试间隔 (秒)
INIT_TIMEOUT = 10.0            # 客户端初始化超时
TTS_WAIT_EXTRA = 2.0           # TTS播报额外等待时间 (防止文本没读完就切走)

def retry_operation(
    func: Callable, 
    ret_check: Callable[[Any], bool] = lambda r: r[0] == 0,
    max_retries: int = MAX_RETRIES,
    delay: float = RETRY_DELAY,
    desc: str = "操作"
) -> Any:
    """
    带重试的操作封装器
    :param func: 要执行的函数
    :param ret_check: 检查返回值是否成功的函数 (默认检查 ret_code == 0)
    :param max_retries: 最大重试次数
    :param delay: 重试间隔
    :param desc: 操作描述 (用于日志)
    :return: 函数执行结果
    """
    for i in range(max_retries):
        try:
            print(f"[尝试 {i+1}/{max_retries}] 正在执行: {desc}")
            result = func()
            
            if ret_check(result):
                print(f"[成功] {desc} 执行成功")
                return result
            else:
                print(f"[失败] {desc} 返回值异常: {result}")
                
        except Exception as e:
            print(f"[异常] {desc} 发生错误: {str(e)}")
            
        if i < max_retries - 1:
            time.sleep(delay)
            
    print(f"[严重错误] {desc} 在 {max_retries} 次尝试后均失败")
    return None

def init_clients(network_interface: str) -> Tuple[AudioClient, LocoClient]:
    """初始化所有客户端"""
    print("=" * 50)
    print("1. 初始化通道与客户端")
    print("=" * 50)
    
    # 1. 初始化 DDS 通道
    ChannelFactoryInitialize(0, network_interface)
    print(f"通道初始化完成 (网口: {network_interface})")

    # 2. 初始化音频客户端
    audio_client = AudioClient()
    audio_client.SetTimeout(INIT_TIMEOUT)
    if not retry_operation(
        lambda: audio_client.Init(),
        ret_check=lambda r: True, # Init 通常无返回值或需视具体SDK版本而定
        desc="音频客户端初始化 (AudioClient.Init)"
    ):
        sys.exit(-1)

    # 3. 初始化运动客户端
    sport_client = LocoClient()
    sport_client.SetTimeout(INIT_TIMEOUT)
    if not retry_operation(
        lambda: sport_client.Init(),
        ret_check=lambda r: True,
        desc="运动客户端初始化 (LocoClient.Init)"
    ):
        sys.exit(-1)
        
    return audio_client, sport_client

def test_volume(audio_client: AudioClient):
    """测试音量设置 (带强制唤醒)"""
    print("\n" + "=" * 50)
    print("2. 音量设置与唤醒测试")
    print("=" * 50)

    # 1. 获取初始音量
    def get_vol(): return audio_client.GetVolume()
    vol_result = retry_operation(get_vol, desc="获取当前音量")
    if vol_result:
        print(f"初始音量状态: {vol_result}")

    # 2. 强制设置音量 (先归零，再拉满，清除缓存)
    def set_vol_0(): return audio_client.SetVolume(0)
    def set_vol_100(): return audio_client.SetVolume(100)
    
    retry_operation(set_vol_0, desc="音量复位 (SetVolume 0)")
    time.sleep(0.5)
    retry_operation(set_vol_100, desc="音量拉满 (SetVolume 100)")
    time.sleep(0.5)

    # 3. 验证最终音量
    final_vol = retry_operation(get_vol, desc="验证设置后音量")
    if final_vol:
        print(f"最终音量状态: {final_vol}")

def test_tts(audio_client: AudioClient, text: str, mode: int = 0, desc: str = "TTS播报"):
    """封装好的 TTS 测试函数 (带清嗓唤醒)"""
    print(f"\n[语音测试] {desc}")
    
    # 计算需要等待的时间 (按中文字数估算，约每秒3-4字)
    wait_time = len(text) / 3.5 + TTS_WAIT_EXTRA

    # 执行 TTS
    def tts_func(): return audio_client.TtsMaker(text, mode)
    
    # 注意：如果 TtsMaker 没有返回值，ret_check 可以设为始终 True
    success = retry_operation(
        tts_func, 
        ret_check=lambda r: True, # 视SDK版本调整，如果有返回码请改为 lambda r: r[0] == 0
        desc=f"播报: \"{text[:20]}...\""
    )
    
    if success:
        print(f"等待播报完成 ({wait_time:.1f}s)...")
        time.sleep(wait_time)

def test_led(audio_client: AudioClient):
    """测试 LED 灯带"""
    print("\n" + "=" * 50)
    print("4. LED 灯带测试")
    print("=" * 50)
    
    # 定义颜色序列 (R, G, B, 描述)
    colors = [
        (255, 0, 0, "红色"),
        (0, 255, 0, "绿色"),
        (0, 0, 255, "蓝色"),
        (0, 0, 0, "关闭")
    ]

    for r, g, b, name in colors:
        print(f"设置 LED: {name}")
        # 这里假设 LedControl 无返回值，如有需要可加上 retry_operation
        audio_client.LedControl(r, g, b)
        time.sleep(1.0)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: python3 {sys.argv[0]} networkInterface")
        print(f"Example: python3 {sys.argv[0]} eth0")
        sys.exit(-1)

    try:
        # --- 1. 初始化 ---
        audio, sport = init_clients(sys.argv[1])

        # --- 2. 音量测试 ---
        test_volume(audio)

        # --- 3. 动作测试 ---
        print("\n" + "=" * 50)
        print("3. 运动控制测试 (挥手)")
        print("=" * 50)
        retry_operation(lambda: sport.WaveHand(), desc="挥手动作", ret_check=lambda r: True)
        time.sleep(1.5)

        # --- 4. 核心 TTS 测试 (先清嗓) ---
        # "清嗓"操作：发送一个极短的空白文本或简单提示
        test_tts(audio, " ", mode=0, desc="音频通道唤醒 (清嗓)")
        
        # 正式开始
        test_tts(audio, "大家好，我是宇树科技人形机器人 G 1。语音系统现在开始测试。", mode=0, desc="开场介绍")
        test_tts(audio, "接下来，您将看到灯光变化。", mode=0, desc="LED预告")

        # --- 5. LED 测试 ---
        test_led(audio)

        # --- 6. 结束 ---
        test_tts(audio, "所有测试执行完毕，谢谢大家。", mode=0, desc="结束致辞")

        print("\n" + "=" * 50)
        print("✅ 所有测试流程结束")
        print("=" * 50)

    except KeyboardInterrupt:
        print("\n[用户中断] 程序停止")
    except Exception as e:
        print(f"\n[致命错误] 程序异常退出: {str(e)}")
        import traceback
        traceback.print_exc()