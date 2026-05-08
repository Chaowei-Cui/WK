# G1 对接小智音色的改动原理说明

## 1. 改动目标

本次改动的目标不是让 G1 继续使用本地 `TtsMaker` 合成语音，而是让 G1 直接播放小智服务端返回的 TTS 音频。

这样做的原因很直接：

- G1 原有本地接口 `TtsMaker(text, speaker_id)` 只能在机器人本地音色范围内切换。
- 小智设定的音色、音色风格、说话人参数，实际是在小智服务端生成的。
- 如果还走本地 `TtsMaker`，最终播出来的仍然是 G1 自己的本地音色，不会是小智配置的音色。

因此，当前有效方案是：

- 保留 G1 原有音频服务接口。
- 不迁移到 `vui_service`。
- 改为使用旧接口中的 `PlayStream` 播放小智远端返回的音频流。

## 2. 改动前后的差异

### 改动前

音频播放链路是：

1. 用户说话。
2. 小智服务端返回 TTS 文本和 Opus 音频。
3. 如果启用了机器人音频，代码只取文本内容。
4. 文本通过 G1 本地 `TtsMaker` 再合成一次。
5. G1 播放的是本地音色，不是小智音色。

这个方案的问题是二次合成。

### 改动后

音频播放链路变成：

1. 用户说话。
2. 小智服务端返回 TTS 生命周期消息和 Opus 音频帧。
3. 程序在本地把 Opus 解码成 PCM。
4. 如果采样率不是 G1 所需格式，则重采样。
5. PCM 数据通过 G1 旧音频接口 `PlayStream` 直接送入机器人扬声器。
6. G1 播放的是小智服务端生成的音频，因此音色与小智设定一致。

核心变化只有一句话：

`文本转本地TTS` 改成了 `远端音频直通机器人扬声器`。

## 3. 当前整体架构

当前运行时分成两条链路：

### 3.1 输入链路

G1 的语音识别结果由 `scripts/g1_asr_chat.py` 通过 `UnitreeAsrClient` 获取，然后桥接到小智现有文本输入流程。

链路如下：

1. G1 ASR 识别出一句文本。
2. `g1_asr_chat.py` 调用 `app._send_text_tts(text)`。
3. 小智协议层把文本发给服务端。
4. 服务端返回回答文本和 TTS 音频。

### 3.2 输出链路

输出链路才是本次改动重点：

1. 小智服务端返回 Opus 编码音频。
2. `Application._on_incoming_audio()` 收到音频帧。
3. `AudioCodec.decode_opus_to_pcm()` 解码成 PCM。
4. `UnitreeAudioSpeaker.enqueue_pcm()` 接收 PCM。
5. 如果小智输出采样率不是 16k，则用 `soxr.ResampleStream` 转成 G1 所需的 16k 单声道 16-bit PCM。
6. 后台工作线程调用 `AudioClient.PlayStream()` 发送给 G1 音频服务。
7. TTS 结束时调用 `PlayStop()` 收尾。

## 4. 关键设计点

## 4.1 为什么继续用旧 G1 音频接口

当前实现没有把项目整体切到 `vui_service >= 2.0.3.8`。

原因是本次需求的关键不在“升级服务版本”，而在“让 G1 播放小智服务端已经生成好的音色音频”。

旧接口里已经有两种能力：

- `TtsMaker`：本地文本转语音。
- `PlayStream`：直接播放外部送入的 PCM 流。

其中真正能保留小智音色的是 `PlayStream`，不是 `TtsMaker`。

所以当前方案最稳妥：

- 不改机器人系统服务版本。
- 不依赖新的 VUI 模块。
- 直接复用现有 `AudioClient.PlayStream()`。

## 4.2 为什么要解码 Opus

小智服务端返回的不是裸 PCM，而是 Opus 音频帧。

G1 旧接口 `PlayStream` 需要的是 PCM 字节流，因此必须先做一次本地解码：

- 输入格式：Opus
- 中间格式：PCM `int16`
- 输出到 G1：16kHz、单声道、16-bit PCM

如果不先解码，G1 无法直接播放。

## 4.3 为什么要重采样

小智输出采样率不总是和 G1 要求一致。

当前项目里的输出采样率由小智配置决定，常见是：

- 官方服务：24kHz
- 其他场景：可能是 16kHz

而 G1 播放链路这里统一要求：

- 16kHz
- 单声道
- 16-bit PCM

所以增加了重采样逻辑，保证无论服务端返回 24k 还是 16k，最终都能稳定送入 G1。

## 4.4 为什么要保留本地 TTS 回退能力

远端 TTS 直通虽然能保留小智音色，但它依赖更多环节：

- 小智服务端 TTS 正常返回
- Opus 解码正常
- 重采样正常
- G1 `PlayStream` 正常

只要其中一环出问题，就可能影响播报。

因此保留回退能力是必要的。当前回退方式有两种：

1. 启动脚本加 `--use-local-tts`
2. 把运行时模式切回 `USE_REMOTE_TTS_STREAM = false`

回退后重新走 G1 的 `TtsMaker`。

## 5. 具体改动文件说明

## 5.1 `src/utils/unitree_audio.py`

这是机器人扬声器适配层，也是本次最核心的改动文件。

新增能力如下：

- 同时支持两种模式：
  - 本地文本 TTS
  - 远端 PCM 音频流播放
- 增加远端流状态管理：
  - `start_remote_tts_stream()`
  - `enqueue_pcm()`
  - `stop_remote_tts_stream()`
  - `abort_remote_tts_stream()`
  - `wait_for_pending_audio()`
- 增加重采样逻辑：
  - 使用 `soxr.ResampleStream`
- 增加后台队列工作线程：
  - `tts` 命令走 `TtsMaker`
  - `pcm` 命令走 `PlayStream`
  - `stop_stream` 命令走 `PlayStop`

这个文件的职责可以理解成：

把“小智返回的音频”翻译成“G1 音频服务能吃进去的格式和调用方式”。

## 5.2 `src/audio_codecs/audio_codec.py`

这里补了 `decode_opus_to_pcm()`，作用是把单帧 Opus 音频解码成 PCM 数组。

这样一来，音频不一定非要走本地声卡播放，也可以只做解码，然后转交给机器人扬声器。

这个改动让 `AudioCodec` 从“本地播放组件”扩展成了“远端音频解码组件”。

## 5.3 `src/application.py`

这里负责把协议层收到的音频真正分发到正确出口。

主要逻辑变化：

- 在 `_on_incoming_audio()` 中判断：
  - 如果启用了机器人扬声器且开启远端流模式，则把收到的 Opus 帧解码后送到 `enqueue_pcm()`
  - 否则维持原逻辑，走本地音频输出
- 在 `_handle_tts_message()` 中避免双播报：
  - 远端流模式下不再把句子文本送给 `enqueue_tts()`
- 在 `_handle_tts_start()` 中启动一轮远端流
- 在 `_handle_tts_stop()` 中停止流并等待队列播完
- 在 `abort_speaking()` 中支持中止当前远端音频流

这个文件解决的是“什么时候开始播、播什么、什么时候停”的问题。

## 5.4 `src/utils/config_manager.py`

这里增加了默认配置项：

- `SYSTEM_OPTIONS.ROBOT_AUDIO.USE_REMOTE_TTS_STREAM`

作用是给机器人音频增加一个显式模式开关。

## 5.5 `config/config.json`

当前配置里已经把下面这个开关设成了 `true`：

```json
"ROBOT_AUDIO": {
  "ENABLED": true,
  "SDK_PATH": "../../unitree_sdk2_python",
  "NETWORK_INTERFACE": null,
  "SPEAKER_ID": 0,
  "RPC_TIMEOUT": 10.0,
  "SET_VOLUME": 100.0,
  "USE_REMOTE_TTS_STREAM": true
}
```

这里的 `NETWORK_INTERFACE` 仍然是 `null`，但你现在实际是通过启动脚本在运行时注入网卡参数，所以不会被这个 `null` 卡住。

## 5.6 `scripts/g1_asr_chat.py`

这是你当前实际使用的启动入口，所以我对它补了两点：

### 第一，运行时注入机器人音频配置

脚本启动时会根据命令行参数，把这些值同步进当前进程的配置对象：

- `NETWORK_INTERFACE`
- `SDK_PATH`
- `USE_REMOTE_TTS_STREAM`

这样你运行：

```bash
python3 scripts/g1_asr_chat.py eth0 --mode cli --protocol websocket
```

就等价于在当前进程里告诉应用：

- G1 音频和 ASR 都走 `eth0`
- 机器人播报默认走远端 TTS 音频流

### 第二，增加本地 TTS 回退参数

脚本增加了：

```bash
--use-local-tts
```

加上这个参数后，当前进程会关闭远端 TTS 直通，重新使用 G1 本地 `TtsMaker`。

## 6. 当前真实运行路径

你现在的实际启动命令建议如下：

```bash
cd /home/unitree/auto_nav/WK/PythonProject/py-xiaozhi-main
python3 scripts/g1_asr_chat.py eth0 --mode cli --protocol websocket
```

这条命令会触发以下完整流程：

1. `g1_asr_chat.py` 启动。
2. 运行时把 `NETWORK_INTERFACE=eth0` 写入当前进程配置。
3. 同时把 `USE_REMOTE_TTS_STREAM=true` 写入当前进程配置。
4. 初始化 G1 ASR 客户端。
5. 启动 `Application.run()`。
6. `Application` 初始化 G1 机器人音频。
7. 你按下 G1 语音触发按键。
8. G1 ASR 返回文本。
9. 文本发到小智服务端。
10. 小智返回回答文本和 Opus 音频。
11. 本地解码 Opus。
12. 必要时重采样到 16k。
13. 用 `PlayStream` 送给 G1。
14. G1 播放小智设定的音色。

## 7. 回退方式

## 7.1 最简单的回退

如果你怀疑远端流链路有问题，直接这样启动：

```bash
cd /home/unitree/auto_nav/WK/PythonProject/py-xiaozhi-main
python3 scripts/g1_asr_chat.py eth0 --mode cli --protocol websocket --use-local-tts
```

这样会回退到原来的 G1 本地播报方式。

## 7.2 脚本备份

为了不直接覆盖不可回退状态，脚本已备份到：

`/home/unitree/auto_nav/WK/PythonProject/backup/g1_asr_chat_20260331_171832/g1_asr_chat.py.bak`

如果你之后想完全恢复脚本本体，也可以直接从这里还原。

## 8. 日志上应该看到什么

如果当前链路工作正常，日志里通常应该看到下面这些关键信息：

- `机器人音频运行时配置: interface=eth0, remote_tts_stream=True`
- `Unitree G1 机器人音频已初始化`
- `开始机器人远端TTS流播放`

如果使用本地回退模式，则 `remote_tts_stream=False`，后续会重新走 `TtsMaker` 路线。

## 9. 当前方案的边界

这套方案解决的是“让 G1 播放小智音色”这个问题，但它也有明确边界：

- 它依赖小智服务端确实返回你想要的音色音频。
- 它不是在 G1 本地修改说话人模型。
- 它没有把 G1 系统级音频服务升级到新的 `vui_service`。
- 它本质上是“远端生成音频，本地只负责转码和播放”。

换句话说：

G1 现在不是“学会了小智音色”，而是“播放了小智已经生成好的音色音频”。

## 10. 为什么这个方案是当前最合适的

从工程上看，这个方案有几个优点：

- 改动集中在应用层，不需要升级机器人系统服务。
- 兼容原有 G1 音频接口，风险比直接切换新服务低。
- 能保留小智服务端真实音色。
- 有明确回退开关，不会把原有能力彻底打掉。

因此，当前方案的本质是：

在不动机器人底层语音服务版本的前提下，把 G1 从“本地重新合成”改成“远端音频直通播放”。

