import asyncio
import gc
import time
from collections import deque
from typing import Optional

import numpy as np
import opuslib
import sounddevice as sd
import soxr

from src.constants.constants import AudioConfig
from src.utils.config_manager import ConfigManager
from src.utils.logging_config import get_logger

logger = get_logger(__name__)


class AudioCodec:
    """
    音频编解码器，负责录音编码和播放解码
    """

    def __init__(self, enable_output: bool = True):
        self.opus_encoder = None
        self.opus_decoder = None
        self.enable_output = enable_output
        self.config = ConfigManager.get_instance()
        self.audio_io_config = self.config.get_config("SYSTEM_OPTIONS.AUDIO_IO", {})
        self.input_enabled = bool(self.audio_io_config.get("ENABLE_INPUT", True))

        # 设备采样率信息
        self.input_device_index = None
        self.output_device_index = None
        self.device_input_sample_rate = None
        self.device_output_sample_rate = None

        # 输入重采样器
        self.input_resampler = None

        # 重采样缓冲区，用deque提高性能
        self._resample_input_buffer = deque()
        self._external_input_buffer = bytearray()
        self._external_input_sample_rate = None
        self._external_input_resampler = None

        # 输入帧大小缓存
        self._device_input_frame_size = None

        # 关闭状态标志
        self._is_closing = False

        # 音频流对象
        self.input_stream = None
        self.output_stream = None

        # 音频数据队列
        self._wakeword_buffer = asyncio.Queue(maxsize=100)  # 唤醒词检测
        self._output_buffer = asyncio.Queue(maxsize=500)  # 音频播放
        
        # 实时编码回调
        self._encoded_audio_callback = None

    async def initialize(self):
        """
        初始化音频设备和编解码器
        """
        try:
            # 解析输入/输出设备，避免系统默认设备无效时误判为初始化成功
            input_device_info, output_device_info = self._resolve_audio_devices()

            if input_device_info is not None:
                self.device_input_sample_rate = int(
                    input_device_info["default_samplerate"]
                )
            else:
                self.device_input_sample_rate = AudioConfig.INPUT_SAMPLE_RATE
            if output_device_info is not None:
                self.device_output_sample_rate = int(
                    output_device_info["default_samplerate"]
                )
            else:
                self.device_output_sample_rate = AudioConfig.OUTPUT_SAMPLE_RATE

            # 计算输入帧大小
            frame_duration_sec = AudioConfig.FRAME_DURATION / 1000
            self._device_input_frame_size = int(
                self.device_input_sample_rate * frame_duration_sec
            )

            logger.info(f"设备输入采样率: {self.device_input_sample_rate}Hz")
            logger.info(f"设备输出采样率: {self.device_output_sample_rate}Hz")
            logger.info(f"音频输出将使用固定24kHz采样率")

            # 创建重采样器
            await self._create_resamplers()

            # 设置SoundDevice默认参数
            sd.default.samplerate = None
            sd.default.channels = AudioConfig.CHANNELS
            sd.default.dtype = np.int16

            # 创建音频流
            await self._create_streams()

            # 初始化Opus编解码器
            # 编码器用于16kHz录音数据
            # 解码器用于24kHz播放数据
            self.opus_encoder = opuslib.Encoder(
                AudioConfig.INPUT_SAMPLE_RATE,
                AudioConfig.CHANNELS,
                opuslib.APPLICATION_AUDIO,
            )
            self.opus_decoder = opuslib.Decoder(
                AudioConfig.OUTPUT_SAMPLE_RATE, AudioConfig.CHANNELS
            )

            logger.info("音频设备和编解码器初始化成功")
        except Exception as e:
            logger.error(f"初始化音频设备失败: {e}")
            await self.close()
            raise

    def _resolve_audio_devices(self):
        """
        解析当前可用的输入/输出设备。

        当系统默认设备无效时，自动回退到首个可用设备；当系统完全没有可见
        音频设备时，直接抛出明确异常，避免后续流创建阶段产生误导性日志。
        """
        if not self.input_enabled and not self.enable_output:
            logger.info("已禁用本地音频输入和输出流，仅保留编解码能力")
            self.input_device_index = None
            self.output_device_index = None
            return None, None

        devices = sd.query_devices()
        if len(devices) == 0:
            raise RuntimeError(
                "未检测到任何可用音频设备。请检查 ALSA/PulseAudio/PipeWire 是否正常，"
                "并确认 /dev/snd 已挂载到当前运行环境。"
            )

        default_input = -1
        default_output = -1
        try:
            if sd.default.device and len(sd.default.device) >= 2:
                default_input, default_output = sd.default.device
        except Exception:
            pass

        input_device_info = None
        if self.input_enabled:
            self.input_device_index = self._pick_device(
                devices, default_input, "input", "输入"
            )

            input_device_info = devices[self.input_device_index]
            logger.info(
                f"使用输入设备[{self.input_device_index}]: {input_device_info['name']}"
            )
        else:
            self.input_device_index = None
            logger.info("已禁用本地音频输入流，将使用外部PCM输入")

        output_device_info = None
        if self.enable_output:
            self.output_device_index = self._pick_device(
                devices, default_output, "output", "输出"
            )
            output_device_info = devices[self.output_device_index]
            logger.info(
                f"使用输出设备[{self.output_device_index}]: {output_device_info['name']}"
            )
        else:
            self.output_device_index = None
            logger.info("已禁用本地音频输出流，播放将交由外部音频通道处理")

        return input_device_info, output_device_info

    def _pick_device(self, devices, preferred_index, direction, label):
        """
        选择一个可用设备。
        """
        channel_key = f"max_{direction}_channels"
        explicit_index = self.audio_io_config.get(f"{direction.upper()}_DEVICE_INDEX")
        explicit_name = self.audio_io_config.get(f"{direction.upper()}_DEVICE_NAME")
        preferred_keywords = [
            str(keyword).lower()
            for keyword in self.audio_io_config.get(
                f"{direction.upper()}_PREFERRED_KEYWORDS", []
            )
        ]
        avoid_keywords = [
            str(keyword).lower()
            for keyword in self.audio_io_config.get(
                f"{direction.upper()}_AVOID_KEYWORDS", []
            )
        ]
        if direction == "input" and not preferred_keywords:
            preferred_keywords = ["usb", "mic", "microphone", "headset", "webcam"]
        if direction == "input" and not avoid_keywords:
            avoid_keywords = ["ape", "hdmi", "monitor", "loopback", "null"]

        if (
            isinstance(explicit_index, int)
            and 0 <= explicit_index < len(devices)
            and devices[explicit_index].get(channel_key, 0) > 0
        ):
            logger.info(f"使用配置指定的{label}设备[{explicit_index}]")
            return explicit_index

        if explicit_name:
            explicit_name_lower = str(explicit_name).lower()
            for index, device in enumerate(devices):
                if (
                    device.get(channel_key, 0) > 0
                    and explicit_name_lower in device.get("name", "").lower()
                ):
                    logger.info(
                        f"按名称匹配到配置指定的{label}设备[{index}]: {device['name']}"
                    )
                    return index

            logger.warning(f"未找到配置指定的{label}设备名称: {explicit_name}")

        if (
            isinstance(preferred_index, int)
            and 0 <= preferred_index < len(devices)
            and devices[preferred_index].get(channel_key, 0) > 0
        ):
            return preferred_index

        candidates = []
        for index, device in enumerate(devices):
            if device.get(channel_key, 0) <= 0:
                continue

            name_lower = device.get("name", "").lower()
            score = 0

            if direction == "input" and self.audio_io_config.get(
                "PREFER_EXTERNAL_INPUT", True
            ):
                if any(keyword in name_lower for keyword in preferred_keywords):
                    score += 50
                if any(keyword in name_lower for keyword in avoid_keywords):
                    score -= 30

            candidates.append((score, index, device))

        if candidates:
            candidates.sort(key=lambda item: (-item[0], item[1]))
            best_score, best_index, best_device = candidates[0]

            if direction == "input":
                name_lower = best_device.get("name", "").lower()
                if best_score <= 0 and any(
                    keyword in name_lower for keyword in avoid_keywords
                ):
                    logger.warning(
                        f"当前选中的输入设备[{best_index}]可能不是实际麦克风: "
                        f"{best_device['name']}。建议在 config/config.json 中设置 "
                        "SYSTEM_OPTIONS.AUDIO_IO.INPUT_DEVICE_NAME"
                    )
                elif best_score > 0:
                    logger.info(
                        f"已优先选择更像麦克风的输入设备[{best_index}]: "
                        f"{best_device['name']}"
                    )

            if preferred_index in (-1, None):
                logger.warning(f"系统默认{label}设备无效，自动回退到设备[{best_index}]")
            else:
                logger.warning(
                    f"首选{label}设备[{preferred_index}]不可用，自动回退到设备[{best_index}]"
                )
            return best_index

        for index, device in enumerate(devices):
            if device.get(channel_key, 0) > 0:
                if preferred_index in (-1, None):
                    logger.warning(f"系统默认{label}设备无效，自动回退到设备[{index}]")
                else:
                    logger.warning(
                        f"首选{label}设备[{preferred_index}]不可用，自动回退到设备[{index}]"
                    )
                return index

        raise RuntimeError(f"未找到可用{label}设备，请检查系统音频配置")

    async def _create_resamplers(self):
        """
        创建输入重采样器，转换设备采样率到16kHz
        输出固定24kHz，不需要重采样
        """
        if (
            self.input_enabled
            and self.device_input_sample_rate != AudioConfig.INPUT_SAMPLE_RATE
        ):
            self.input_resampler = soxr.ResampleStream(
                self.device_input_sample_rate,
                AudioConfig.INPUT_SAMPLE_RATE,
                AudioConfig.CHANNELS,
                dtype="int16",
                quality="QQ",
            )
            logger.info(
                f"创建输入重采样器: {self.device_input_sample_rate}Hz -> "
                f"{AudioConfig.INPUT_SAMPLE_RATE}Hz"
            )

        logger.info(f"输出使用24kHz固定采样率")

    async def _create_streams(self):
        """
        创建音频输入输出流
        输入流使用设备原生采样率，输出流固定24kHz
        """
        try:
            # 录音流
            if self.input_enabled:
                self.input_stream = sd.InputStream(
                    samplerate=self.device_input_sample_rate,
                    channels=AudioConfig.CHANNELS,
                    dtype=np.int16,
                    blocksize=self._device_input_frame_size,
                    device=self.input_device_index,
                    callback=self._input_callback,
                    finished_callback=self._input_finished_callback,
                    latency="low",
                )

            # 播放流
            if self.enable_output:
                self.output_stream = sd.OutputStream(
                    samplerate=AudioConfig.OUTPUT_SAMPLE_RATE,
                    channels=AudioConfig.CHANNELS,
                    dtype=np.int16,
                    blocksize=AudioConfig.OUTPUT_FRAME_SIZE,
                    device=self.output_device_index,
                    callback=self._output_callback,
                    finished_callback=self._output_finished_callback,
                    latency="low",
                )

            # 启动音频流
            if self.input_stream:
                self.input_stream.start()
            if self.output_stream:
                self.output_stream.start()

        except Exception as e:
            logger.error(f"创建音频流失败: {e}")
            raise

    def _input_callback(self, indata, frames, time_info, status):
        """
        录音回调函数
        处理录音数据，重采样到16kHz并进行Opus编码
        """
        if status and "overflow" not in str(status).lower():
            logger.warning(f"输入流状态: {status}")

        if self._is_closing:
            return

        try:
            audio_data = indata.copy().flatten()

            # 重采样处理
            if self.input_resampler is not None:
                audio_data = self._process_input_resampling(audio_data)
                if audio_data is None:
                    return

            # 实时编码录音数据
            if self._encoded_audio_callback and len(audio_data) == AudioConfig.INPUT_FRAME_SIZE:
                try:
                    pcm_data = audio_data.astype(np.int16).tobytes()
                    encoded_data = self.opus_encoder.encode(pcm_data, AudioConfig.INPUT_FRAME_SIZE)
                    
                    if encoded_data:
                        self._encoded_audio_callback(encoded_data)
                        
                except Exception as e:
                    logger.warning(f"实时录音编码失败: {e}")

            # 提供数据给唤醒词检测
            self._put_audio_data_safe(self._wakeword_buffer, audio_data.copy())

        except Exception as e:
            logger.error(f"输入回调错误: {e}")

    def _process_input_resampling(self, audio_data):
        """
        输入音频重采样处理
        将设备采样率转换为16kHz
        """
        try:
            resampled_data = self.input_resampler.resample_chunk(audio_data, last=False)
            if len(resampled_data) > 0:
                # 添加到缓冲区
                self._resample_input_buffer.extend(resampled_data.astype(np.int16))

            # 检查是否有足够数据组成完整帧
            expected_frame_size = AudioConfig.INPUT_FRAME_SIZE
            if len(self._resample_input_buffer) < expected_frame_size:
                return None

            # 取出一帧数据
            frame_data = []
            for _ in range(expected_frame_size):
                frame_data.append(self._resample_input_buffer.popleft())

            return np.array(frame_data, dtype=np.int16)

        except Exception as e:
            logger.error(f"输入重采样失败: {e}")
            return None

    def _put_audio_data_safe(self, queue, audio_data):
        """
        安全地将音频数据放入队列
        """
        try:
            queue.put_nowait(audio_data)
        except asyncio.QueueFull:
            # 队列满时移除最旧数据
            try:
                queue.get_nowait()
                queue.put_nowait(audio_data)
            except asyncio.QueueEmpty:
                queue.put_nowait(audio_data)

    def _output_callback(self, outdata: np.ndarray, frames: int, time_info, status):
        """
        播放回调函数
        从缓冲区取出24kHz音频数据进行播放
        """
        if status:
            if "underflow" not in str(status).lower():
                logger.warning(f"输出流状态: {status}")

        try:
            try:
                # 从输出缓冲区获取音频数据
                audio_data = self._output_buffer.get_nowait()

                # 写入音频数据
                if len(audio_data) >= frames:
                    outdata[:] = audio_data[:frames].reshape(-1, AudioConfig.CHANNELS)
                else:
                    outdata[: len(audio_data)] = audio_data.reshape(-1, AudioConfig.CHANNELS)
                    outdata[len(audio_data) :] = 0

            except asyncio.QueueEmpty:
                # 无数据时输出静音
                outdata.fill(0)

        except Exception as e:
            logger.error(f"输出回调错误: {e}")
            outdata.fill(0)


    def _input_finished_callback(self):
        """
        输入流结束回调
        """
        logger.info("输入流已结束")

    def _output_finished_callback(self):
        """
        输出流结束回调
        """
        logger.info("输出流已结束")

    async def reinitialize_stream(self, is_input=True):
        """
        重新初始化音频流
        """
        if self._is_closing:
            return False if is_input else None

        try:
            if is_input:
                # 重建录音流
                if self.input_stream:
                    self.input_stream.stop()
                    self.input_stream.close()

                self.input_stream = sd.InputStream(
                    samplerate=self.device_input_sample_rate,
                    channels=AudioConfig.CHANNELS,
                    dtype=np.int16,
                    blocksize=self._device_input_frame_size,
                    device=self.input_device_index,
                    callback=self._input_callback,
                    finished_callback=self._input_finished_callback,
                    latency="low",
                )
                self.input_stream.start()
                logger.info("输入流重新初始化成功")
                return True
            else:
                # 重建播放流
                if not self.enable_output:
                    return None

                if self.output_stream:
                    self.output_stream.stop()
                    self.output_stream.close()

                self.output_stream = sd.OutputStream(
                    samplerate=AudioConfig.OUTPUT_SAMPLE_RATE,
                    channels=AudioConfig.CHANNELS,
                    dtype=np.int16,
                    blocksize=AudioConfig.OUTPUT_FRAME_SIZE,
                    device=self.output_device_index,
                    callback=self._output_callback,
                    finished_callback=self._output_finished_callback,
                    latency="low",
                )
                self.output_stream.start()
                logger.info("输出流重新初始化成功")
                return None
        except Exception as e:
            stream_type = "输入" if is_input else "输出"
            logger.error(f"{stream_type}流重建失败: {e}")
            if is_input:
                return False
            else:
                raise

    async def get_raw_audio_for_detection(self) -> Optional[bytes]:
        """
        获取唤醒词检测用的原始音频数据
        
        从专用队列获取数据，与录音编码独立运行，
        避免数据竞争问题。

        Returns:
            Optional[bytes]: PCM格式音频数据，无数据时返回None
        """
        try:
            if self._wakeword_buffer.empty():
                return None

            audio_data = self._wakeword_buffer.get_nowait()

            # 转换为bytes格式
            if hasattr(audio_data, "tobytes"):
                return audio_data.tobytes()
            elif hasattr(audio_data, "astype"):
                return audio_data.astype("int16").tobytes()
            else:
                return audio_data

        except asyncio.QueueEmpty:
            return None
        except Exception as e:
            logger.error(f"获取唤醒词音频数据失败: {e}")
            return None

    def clear_external_input_buffer(self):
        """
        清空外部PCM输入缓冲。
        """
        self._external_input_buffer.clear()

    def encode_external_pcm(self, pcm_data: bytes, sample_rate: Optional[int] = None):
        """
        将外部输入的PCM字节流编码为Opus帧。

        输入格式要求为单声道16-bit PCM。采样率默认16kHz；若不是16kHz，
        会在编码前先重采样到16kHz。
        """
        if self.opus_encoder is None or not pcm_data:
            return []

        sample_rate = int(sample_rate or AudioConfig.INPUT_SAMPLE_RATE)
        audio_array = np.frombuffer(pcm_data, dtype=np.int16)
        if audio_array.size == 0:
            return []

        if sample_rate != AudioConfig.INPUT_SAMPLE_RATE:
            if self._external_input_sample_rate != sample_rate:
                self._external_input_resampler = soxr.ResampleStream(
                    sample_rate,
                    AudioConfig.INPUT_SAMPLE_RATE,
                    AudioConfig.CHANNELS,
                    dtype="int16",
                    quality="QQ",
                )
                self._external_input_sample_rate = sample_rate

            audio_array = self._external_input_resampler.resample_chunk(
                audio_array, last=False
            ).astype(np.int16)

        self._external_input_buffer.extend(audio_array.tobytes())

        frame_bytes = AudioConfig.INPUT_FRAME_SIZE * np.dtype(np.int16).itemsize
        encoded_packets = []

        while len(self._external_input_buffer) >= frame_bytes:
            frame_pcm = bytes(self._external_input_buffer[:frame_bytes])
            del self._external_input_buffer[:frame_bytes]
            encoded_packets.append(
                self.opus_encoder.encode(frame_pcm, AudioConfig.INPUT_FRAME_SIZE)
            )

        return encoded_packets

    def set_encoded_audio_callback(self, callback):
        """
        设置编码后音频数据的回调函数
        
        启用实时编码模式，录音回调中直接编码并传递，
        消除轮询延迟，提升录音实时性。
        
        Args:
            callback: 回调函数，接收编码数据参数，None时禁用实时编码
        """
        self._encoded_audio_callback = callback
        
        if callback:
            logger.info("✓ 启用实时录音编码模式 - 录音回调直接编码传递")
        else:
            logger.info("✓ 禁用录音编码回调")

    async def write_audio(self, opus_data: bytes):
        """
        解码Opus音频数据并放入播放队列
        输出24kHz PCM数据，直接用于播放
        """
        if not self.enable_output:
            return

        try:
            audio_array = self.decode_opus_to_pcm(opus_data)
            if audio_array is None:
                return

            # 放入播放缓冲区
            self._put_audio_data_safe(self._output_buffer, audio_array)

        except opuslib.OpusError as e:
            logger.warning(f"Opus解码失败，丢弃此帧: {e}")
        except Exception as e:
            logger.warning(f"音频写入失败，丢弃此帧: {e}")

    def decode_opus_to_pcm(self, opus_data: bytes) -> Optional[np.ndarray]:
        """
        将单帧 Opus 音频解码为 PCM 数组。

        即使本地输出流被禁用，也允许调用这个接口把小智的远端 TTS
        音频转发到机器人本体扬声器。
        """
        if self.opus_decoder is None:
            logger.warning("Opus解码器未初始化")
            return None

        pcm_data = self.opus_decoder.decode(opus_data, AudioConfig.OUTPUT_FRAME_SIZE)
        audio_array = np.frombuffer(pcm_data, dtype=np.int16)

        expected_length = AudioConfig.OUTPUT_FRAME_SIZE * AudioConfig.CHANNELS
        if len(audio_array) != expected_length:
            logger.warning(
                f"解码音频长度异常: {len(audio_array)}, 期望: {expected_length}"
            )
            return None

        return audio_array

    async def wait_for_audio_complete(self, timeout=10.0):
        """
        等待音频播放完成
        """
        if not self.enable_output:
            return

        start = time.time()
        
        # 等待播放队列清空
        while not self._output_buffer.empty() and time.time() - start < timeout:
            await asyncio.sleep(0.05)
        
        # 额外等待确保最后的音频播放完成
        await asyncio.sleep(0.3)
        
        # 检查超时情况
        if not self._output_buffer.empty():
            output_remaining = self._output_buffer.qsize()
            logger.warning(
                f"音频播放超时，剩余队列 - 输出: {output_remaining} 帧"
            )

    async def clear_audio_queue(self):
        """
        清空音频队列
        """
        cleared_count = 0

        # 清空所有队列
        queues_to_clear = [
            self._wakeword_buffer,
            self._output_buffer,
        ]

        for queue in queues_to_clear:
            while not queue.empty():
                try:
                    queue.get_nowait()
                    cleared_count += 1
                except asyncio.QueueEmpty:
                    break

        # 清空重采样缓冲区
        if self._resample_input_buffer:
            cleared_count += len(self._resample_input_buffer)
            self._resample_input_buffer.clear()
        self._external_input_buffer.clear()

        # 等待正在处理的音频数据完成
        await asyncio.sleep(0.01)

        if cleared_count > 0:
            logger.info(f"清空音频队列，丢弃 {cleared_count} 帧音频数据")

        # 数据量大时执行垃圾回收
        if cleared_count > 100:
            gc.collect()
            logger.debug("执行垃圾回收以释放内存")

    async def start_streams(self):
        """
        启动音频输入输出流
        """
        try:
            if self.input_stream and not self.input_stream.active:
                try:
                    self.input_stream.start()
                except Exception as e:
                    logger.warning(f"启动输入流时出错: {e}")
                    await self.reinitialize_stream(is_input=True)

            if self.output_stream and not self.output_stream.active:
                try:
                    self.output_stream.start()
                except Exception as e:
                    logger.warning(f"启动输出流时出错: {e}")
                    await self.reinitialize_stream(is_input=False)

            logger.info("音频流已启动")
        except Exception as e:
            logger.error(f"启动音频流失败: {e}")

    async def stop_streams(self):
        """
        停止音频输入输出流
        """
        try:
            if self.input_stream and self.input_stream.active:
                self.input_stream.stop()
        except Exception as e:
            logger.warning(f"停止输入流失败: {e}")

        try:
            if self.output_stream and self.output_stream.active:
                self.output_stream.stop()
        except Exception as e:
            logger.warning(f"停止输出流失败: {e}")

    async def _cleanup_resampler(self, resampler, name):
        """
        清理重采样器资源
        """
        if resampler:
            try:
                # 处理完剩余数据
                if hasattr(resampler, "resample_chunk"):
                    empty_array = np.array([], dtype=np.int16)
                    resampler.resample_chunk(empty_array, last=True)
            except Exception as e:
                logger.warning(f"清理{name}重采样器失败: {e}")

    async def close(self):
        """
        关闭音频编解码器，释放所有资源
        """
        if self._is_closing:
            return

        self._is_closing = True
        logger.info("开始关闭音频编解码器...")

        try:
            # 清空队列
            await self.clear_audio_queue()

            # 关闭流
            if self.input_stream:
                try:
                    self.input_stream.stop()
                    self.input_stream.close()
                except Exception as e:
                    logger.warning(f"关闭输入流失败: {e}")
                finally:
                    self.input_stream = None

            if self.output_stream:
                try:
                    self.output_stream.stop()
                    self.output_stream.close()
                except Exception as e:
                    logger.warning(f"关闭输出流失败: {e}")
                finally:
                    self.output_stream = None

            # 清理重采样器
            await self._cleanup_resampler(self.input_resampler, "输入")
            self.input_resampler = None
            await self._cleanup_resampler(self._external_input_resampler, "外部输入")
            self._external_input_resampler = None
            self._external_input_sample_rate = None

            # 清理重采样缓冲区
            self._resample_input_buffer.clear()
            self._external_input_buffer.clear()

            # 清理编解码器
            self.opus_encoder = None
            self.opus_decoder = None

            gc.collect()  # 强制释放 nanobind 的 C++ 对象

            logger.info("音频资源已完全释放")
        except Exception as e:
            logger.error(f"关闭音频编解码器过程中发生错误: {e}")

    def __del__(self):
        """
        析构函数，检查资源是否正确释放
        """
        if not self._is_closing:
            # 在析构函数中不能使用asyncio.create_task，改为记录警告
            logger.warning("AudioCodec对象被销毁但未正确关闭，请确保调用close()方法")
