# StreamingCommand API 索引

| 你想做什么 | 从这里开始 |
| --- | --- |
| 用系统默认麦克风实时识别 | [麦克风识别](#麦克风识别) |
| 识别已有录音，或直接解析一句文字 | [录音与文字](#录音与文字) |
| 从结果里取出转写或命令 | [识别事件](#识别事件) |
| 保存识别事件和单端录音以供复盘 | [识别归档](#识别归档) |
| 选择 Hugging Face 或本地模型 | [指定模型来源](#指定模型来源) |
| 修改模型能识别的动作、目标和方向 | [更换候选](#更换候选) |
| 查模型下载到哪里，或切到离线 | [缓存和离线使用](#缓存和离线使用) |
| 把应用采集的音频送给识别器 | [自有音频](#自有音频) |
| 手动启动、关闭或切换模型 | [管理识别器](#管理识别器) |
| 查配置字段、候选文件或澄清朗读 | [配置字段](#配置字段) · [候选文件](#候选文件) · [澄清朗读](#澄清朗读) |

## 麦克风识别

按 [README](../README.md#用默认麦克风开始识别) 安装后，在仓库根目录运行 `python examples/live_recognize.py`。脚本会读取 `examples/settings.json`，打开系统默认麦克风并持续输出结果。按 Ctrl+C 停止。

接入到自己的 Python 应用时，核心代码如下。示例只打印定稿。完整样板也打印识别中的预览与命令结果。 [麦克风样板](../examples/live_recognize.py)

```python
import asyncio
from streamingcommand import StreamingCommand


async def main():
    async with StreamingCommand(config_path="examples/settings.json") as recognizer:
        async for event in recognizer.listen():
            if event["type"] == "transcript.final":
                print(event["text"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
```

`recognizer.listen(*, device=None, candidates=None, history=None)` 返回事件异步迭代器。省略 `device` 使用系统默认输入，指定时可传设备编号或名称。用 `python -m sounddevice` 查看设备。只需要语音转写时，把 `StreamingCommand` 换成 `StreamingASR`。

## 录音与文字

| 接入方式 | Python 调用 | 返回 |
| --- | --- | --- |
| 识别已有录音 | `async for event in recognizer.transcribe_file(path)` | 连续的转写和命令事件 |
| 直接解析一句文字 | `result = await recognizer.parse(text)` | 一个包含 `status`、`slots`、`resolved` 和 `execute` 的字典 |

`transcribe_file(path, *, realtime=True, candidates=None, history=None)` 自动解码、下混并重采样。默认按录音时长输入，也可以设 `realtime=False`。执行 `python examples/recognize.py /path/to/audio.wav` 可回放自己的录音。 [录音样板](../examples/recognize.py)

`parse(text, *, candidates=None, history=None)` 需要启用命令模型，并在识别器空闲时调用。传入非空文字，例如 `await recognizer.parse("Bend up.")`。每次独立调用的历史由应用传入。

## 识别事件

| 事件 | 应用怎么用 |
| --- | --- |
| `transcript.partial` | 读取 `text` 显示预览，按 `segment_id` 替换同一段的旧预览。 |
| `transcript.final` | 保存本段定稿，文字在 `text`。 |
| `command.partial` | 显示命令预览。 |
| `command.final` | 读取 `status` 和 `slots`。应用需要消费动作时，先检查 `resolved` 与 `execute`。 |
| `command.error` | 读取 `message` 了解本次解析失败的原因。 |
| `command.feedback` | 读取 [澄清回答](#逐块输入音频) 的处理结果。 |
| `session.started`、`session.completed` | 识别开始和输入正常结束时的生命周期事件。 |

启用命令解析时，`command.acoustic_stop` 默认开启。CPU 直接从 PCM 匹配英文 `stop` 和粤语「停」，首次命中即优先发出 `command.final`，其中 `source=acoustic_stop`、`slots.I=stop`、`execute=true`。`audio_end_ms` 是触发帧在输入中的结束位置，`interrupted_through_segment_id` 标明已经失效的片段范围。应用如果另有动作队列，收到此事件应立即处理停止并清除该范围内的待执行动作。

发布配置使用 Zipformer。旧版 `template` 模式需要通过 `command.acoustic_stop_templates` 指定外部模板文件。每种停止词使用两条声音参考，比较一段发音的频谱和相对能量变化。`acoustic_match.distance` 是两条参考中较大的归一化距离，触发时至多为 1。

安装 `streamingcommand[zipformer-stop]` 后，可设置 `command.acoustic_stop_backend="zipformer"`。发布配置使用 `endoscope-320r`。SDK 按 `models.acoustic-stop` 查找模型，校验大小和 SHA-256 后加载到 CPU。每次录音使用独立的流式缓存。输入为 16 kHz 单声道 PCM16，每 20 ms 接收一次，Zipformer 每 160 ms 输出一次分数。英文 `stop` 阈值为 0.35，中文「停」为 0.95。此模式的事件包含 `acoustic_stop_backend="zipformer"` 与 `acoustic_match` 中的标签、分数、阈值和模型 ID。模型提供触发时刻，事件不填写估计的起音时间。

声音急停会丢弃包里的旧命令请求和晚到结果，并保留此前已发出的命令历史。ASR 转写仍可用于显示和诊断。所有停止命令都不写入 H1。需要关闭声音触发时，在 JSON 中设置 `"command": {"acoustic_stop": false}`，并保留原有 command 配置字段。

会话空闲时可调用 `await sdk.switch_acoustic_stop("zipformer")` 切换后续会话的检测器，也接受 `"template"` 和 `"off"`。当前模式由 `sdk.acoustic_stop_backend` 返回。首次切换到 Zipformer 时加载模型，随后复用已加载的模型。

每次打开 `session = sdk.session(...)`，只读属性 `session.acoustic_stop_inhibited` 初始为 `False`。外部控制系统可在会话的事件循环上同步调用 `session.set_acoustic_stop_inhibited(True)` 暂停声学急停派发。检测器继续接收 PCM。调用 `session.set_acoustic_stop_inhibited(False)` 后，若双麦门控也已放行，下一次达到阈值的出分可立即抢占。Zipformer 的可选配置 `command.acoustic_stop_same_keyword_cooldown_ms` 默认是 0，正整数只抑制同词首触发之后、冷却期内的重复上升沿。

[发布配置](../src/streamingcommand/assets/presets/huggingface-release.json)已填写权重仓库和固定提交。在线时可在首次启用 Zipformer 时自动下载，也可用下方命令提前下载这一项。已有缓存可以离线使用。本地 `endoscope-320r` 可配置为 `{"source":"local","path":"模型所在目录","variant":"endoscope-320r"}`，目录内应有 `zipformer-start-tail.onnx`。`timing-blend-25` 和 `crf-full-corpus-1000` 也可显式选用，模型清单保留其本地和 Hugging Face 版本的校验记录。

```bash
streaming-command --config src/streamingcommand/assets/presets/huggingface-release.json download acoustic-stop
```

录音、麦克风和自有音频都支持传入初始历史 `history={"H1": "I=bend;T=none;P=left"}`。省略时从空历史开始。每段连续音频保留最近一条已确定的命令作为 H1。

## 识别归档

自动归档适用于 `listen()`、`transcribe_file()`、`stream()`、`session()` 和 `parse()`。事件默认归档。打开 `recording.enabled` 后，每场音频会话也会增量保存 WAV。迁移时沿用 SDK 的会话与关闭流程，并按 README 配置归档。 [迁移要求](../README.md#迁移必需的复盘记录)

| 内容 | 文件与查询方式 |
| --- | --- |
| 识别器启动、模型或急停切换、文字解析输入及结果 | `runtime-<id>/events.jsonl`，路径见 `recognizer.info()["archive"]`。 |
| 音频输入分包、SDK 发出的原始识别事件、候选更新、澄清输入及会话结束 | `session-<id>/events.jsonl`，路径见 `session.archive`。每行有 `sequence`、`utc`、`elapsed_ms`、`origin` 和原始 `event`。 |
| 送入 SDK 的单声道 PCM16，16 kHz | `session-<id>/audio.wav`，需开启 `recording.enabled`。麦克风和文件输入保存转换后的 PCM。 |
| 按识别段复盘 | 同时开启事件与 WAV 后，会话关闭时生成 `segments/segment-<id>.wav`、同名结果 JSON 和 `segments/index.jsonl`。索引路径见 `session.archive["segments"]`。 |
| 结束状态、文件路径、输入字节数和分包数 | 各目录的 `manifest.json`。完成会话标为 `completed`，提前关闭为 `interrupted`，失败为 `error`。 |

每次 ASR 定稿调用前记录输入的采样边界和 PCM 哈希。片段索引的 `start_sample` 和 `end_sample` 是原始 `audio.wav` 中的半开采样区间。续接定稿分别保留每次 ASR 的输入音窗，用 `result_segment_id` 关联共同的结果。`asr_input_sequence`、`transcript_sequence` 和 `event_sequences` 对应归档事件的 `sequence`。收尾时未定稿的片段标为 `unfinalized`。

SDK 在排队前归档 `origin="emitted"` 的事件。被急停过滤的排队命令另有 `event.discarded` 记录，复盘时可按段号和版本号对应。识别和归档错误可分别查看。写盘失败时记录警告，归档状态显示 `error`，识别继续运行。

## 指定模型来源

| 配置范例 | 适合谁 |
| --- | --- |
| [示例 settings.json](../examples/settings.json) | 用两个 Python 样板直接运行。固定 Hugging Face 上的 V25 ASR、V6.2.1 step 1631 和 `endoscope-320r` 急停。 |
| [本地最新测试版](../src/streamingcommand/assets/presets/local-latest.json) | 权重已在本地。复制后把各项 `path` 改成自己的实际目录。 |
| [Hugging Face 发布版](../src/streamingcommand/assets/presets/huggingface-release.json) | 从远端加载到其他项目。JSON 列出每项资源的 URL 和 40 位提交 SHA。 |
| [随包默认配置](../src/streamingcommand/assets/settings.json) | 与示例配置相同，资源全部外置。将配置路径显式传给识别器。 |

`asr.profile` 选择语音处理策略。`command.model` 选择命令模型和 `models` 中的同名权重项。可以为 ASR 主模型 `asr`、参考模型 `asr-base`、语种模型 `language`、语音活动检测 `speech`、声音急停 `acoustic-stop`、命令基座 `llm-base` 和选中的命令模型分别设置来源。未填写可选的 `models.acoustic-stop` 时，使用包清单锁定的 Hugging Face 版本。

识别器启动时要求显式配置。每个启用的识别阶段都需要填写模型选择和对应的来源，转写模式只需语音资源。缺少的字段会在下载或启动 worker 前报错。

| `models.<资源名>.source` | 同一项中填写的字段 |
| --- | --- |
| `huggingface` | `url` 为模型仓库链接，`revision` 为完整提交 SHA，`subfolder` 可指定仓库子目录。 |
| `local` | `path` 为模型目录，可以是绝对路径或相对配置文件的路径。 |
| `package` | 仅供仍保留旧权重的历史开发目录使用。独立安装请使用 `huggingface` 或 `local`。 |

命令权重可加 `expected_step`，启动时检查 `experiment.json` 中的步数。每个资源选用 `models` 条目或下方的旧式路径字段之一。旧候选排序器需要根目录里的 PEFT 适配器、`head.safetensors` 和 `experiment.json`。澄清模型的 PEFT 权重位于 `adapter/`，根目录还需要 `head.safetensors`、`clarify_head.pt` 和 `experiment.json`。

| `command.model` | 权重 |
| --- | --- |
| `clarification-joint-v621` | 发布配置，step 1631，14 个动作候选、31 个目标候选和 7 个方向候选 |
| `clarification-calibrated` | 旧版 step 336 或外部 V5.1 step 522 |
| `clarification-hybrid` | step 1392 |
| `clarification-new` | step 3003 |
| `clarification-latest` | step 936 |
| `phonocommand-llm-0.8b` | 旧候选排序器 |

发布配置中的 `models.asr-lora` 为 `v25-compact-lora` 指定下载并校验的低秩权重。使用自己的本地适配器时，配置 `asr.lora_weights` 和 `asr.lora_sha256`。 [V25 ASR 发布记录](https://huggingface.co/humoiww/PhonoCommand-ASR/blob/a306e206577dbf074e745974478b277999658eba/releases/20261130-v25/asr-lora/ASR_PROFILE.json)

V25 发布配置通过 `models.asr-yue-assets` 自动下载并校验粤语短词复核所需的两份声学原型和 `sha256.json`。使用已有本地副本时，可以把这项改成 `{"source": "local", "path": "/path/to/v25-yue-assets"}`，指向包含这三个文件的目录。

`models.asr-output` 为原生 V25 启用英文器械词复核和 `asr-scrub-output.safetensors`。SDK 在启动时核对文件哈希，worker 加载时再检查哈希、行号和尺寸。复核复用同一段音频的编码结果，覆盖 `needle holder` 等器械名和 `reset endoscope`、`reset scrub nurse`。切到其他 ASR 档位前需移除此项。旧版配置不含该项时保留原行为。

## 更换候选

编辑 JSON 的 `command.candidates`，或用 `command.candidates_file` 指向一份只含 I、T、P 的 JSON。从包的默认候选开始时，省略这两个字段。I 是意图，T 是目标，P 是方向或位置。

器械护士场景可以从完整的配置范例开始，替换 `command` 部分并为所选模型填写 `models` 来源。以下候选只允许递交、停止和复位，方向结果为 `null`。

```json
{
  "command": {
    "model": "clarification-latest",
    "candidates": {
      "I": ["give", "stop", "reset"],
      "T": ["grasper", "gauze", "needle holder"],
      "P": []
    }
  }
}
```

I 和 T 至少各含一个值，每组里的名称应非空、唯一。P 非空时，T 和 P 都需要业务值 `"none"`。P 可在澄清模型的器械护士场景中留空，此时 I 只能取 `give`、`stop`、`reset`。内窥镜自转用 `self rotate`。示例配置的 `endoscope-hybrid` 还包含 `zoom in`、`zoom out`、`spray water` 和 `spray air`。

`listen`、`transcribe_file`、`parse`、`stream` 和 `session` 接受 `candidates=...`，只覆盖这次输入对应的候选。

## 缓存和离线使用

默认使用 Hugging Face 的共享 Hub 缓存，通常是 `~/.cache/huggingface/hub`。环境变量 `HF_HUB_CACHE` 或 `HF_HOME` 可以改变位置。要单独存放，优先设 JSON 的 `cache_dir`，也可设 `STREAMINGCOMMAND_CACHE`，Hub 快照将放在指定目录下的 `hub/`。环境变量应在启动 Python 前设置。 [Hugging Face 缓存布局](https://huggingface.co/docs/huggingface_hub/en/guides/manage-cache)

用同一份配置联网初始化一次，再将 JSON 顶层的 `offline` 改为 `true`。包会从完整共享快照或经校验的旧缓存读取固定版本，缺少所需文件时在启动阶段报错。配置为 `local` 的资源直接从目录加载。自定义提交在离线模式下也会尝试读取旧 Hub 快照。

下面的工具通过 `streamingcommand.resources` 导入。

| 调用 | 用途 |
| --- | --- |
| `ModelStore(cache_dir=None, *, offline=False)` | 手动管理模型资源。 |
| `store = ModelStore.from_config(config)` | 使用识别器的来源、缓存和离线设置。 |
| `store.hub_cache_dir` | 查看新下载的目的地。 |
| `store.source(name)` | 查看指定资源的生效来源。 |
| `store.ensure(name, override=None)` | 返回资源的实际本地路径，需要时下载。包清单内的远端文件按大小和 SHA-256 校验。`override` 可指定调用方的本地目录。 |
| `sha256(path)` | 计算一个文件的 SHA-256。 |

## 自有音频

如果应用已经有异步音频源，直接使用 `async for event in recognizer.stream(source)`。`stream(source, *, candidates=None, history=None)` 接收含静音的 16 kHz、单声道、小端 PCM16 字节块，返回与麦克风接口相同的事件。

需要原始 PCM 时，可以从 `streamingcommand` 导入下面两个函数。

| 调用 | 返回 |
| --- | --- |
| `microphone(device=None, *, sample_rate=None, block_ms=20, queue_seconds=5)` | 异步迭代录音字节。默认按输入设备采样率采集，再转换到 16 kHz。缓冲溢出会抛出 `streamingcommand.audio.AudioOverflowError`。 |
| `audio_file(path, *, realtime=True, block_ms=20)` | 异步迭代录音文件解码后的单声道 16 kHz PCM16。 |

### 逐块输入音频

需要从回调或网络接收 PCM、动态更新候选或回复澄清时，用 `session = recognizer.session(...)` 创建一次音频会话。会话负责本次输入、事件、H1 和待答澄清。识别器负责加载模型，可以顺序复用来开启下一次会话。

`session(*, candidates=None, history=None, vad=None, interval_ms=None, endpoint_ms=None, max_segment_ms=None, recognition_logic=None, dual_mic=False)` 中的参数覆盖本次会话。自定义 VAD 需要实现 `is_speech(frame, rate)`。每个识别器支持一个活动会话，发送音频和读取事件在两个 asyncio 任务里并行进行。

| 调用 | 什么时候用 |
| --- | --- |
| `async with session` 或 `await session.start()` | 开始处理本次输入。推荐用上下文管理器自动关闭。 |
| `await session.feed(pcm)` | 送入一个 PCM 块。字节数必须为偶数，缓冲超限时抛出 `BufferError`。 |
| `async for event in session.events()` | 读取本次事件，支持一个消费者。 |
| `await session.finish()` | 输入结束后调用。保持消费事件，直到末尾定稿处理完、收到 `session.completed`。 |
| `await session.close()` | 结束会话并释放识别器，也可用于提前中断。 |
| `await session.fail(exc)` | 把音频源异常传给事件消费者，再关闭会话。 |
| `session.configure_candidates(candidates)` | 更新本次候选，返回候选和版本。更新后，之前的待答澄清失效。 |
| `await session.feedback(text, clarification_id)` | 使用先前事件的澄清 ID 提交回答。结果从 `command.feedback` 读取。 |
| `await session.clear_memory()` | 清除待答澄清与模型临时状态，后续处理仍可使用 H1。 |

### 双麦输入

用 `session(dual_mic=True)` 开启 v3。两路各自提供 16 kHz 单声道、小端有符号 PCM16，每包 20 ms（640 字节）。`timestamp_ms` 来自同一单调采集时钟，按实际到包顺序调用。离线回放可用 `arrival_ms` 传入原始到包时间，实时接入时默认使用事件循环时钟。只有主麦推进转写和急停检测。下面的 `packets` 是应用提供的异步迭代器。

```python
import asyncio

async def recognize_pair(recognizer, packets):
    async with recognizer.session(dual_mic=True) as session:
        async def consume():
            async for event in session.events():
                print(event)

        reader = asyncio.create_task(consume())
        try:
            async for track, timestamp_ms, pcm in packets:
                if track == "reference":
                    session.feed_reference(pcm, timestamp_ms=timestamp_ms)
                elif track == "reference_ended":
                    await session.end_reference()
                else:
                    await session.feed(pcm, timestamp_ms=timestamp_ms)
            await session.finish()
            await reader
            return session.dual_mic_summary
        finally:
            if not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
```

参考麦连续 3 帧 ≤ −96 dBFS 时发出 `dual_mic.reference_dead`，`dead=True`。旁路期间主麦继续工作，双麦对急停的抑制解除。连续 3 帧 > −90 dBFS 后发出 `dead=False` 并重新校准。短暂缺包时持续送入主麦，永久断开时调用 `end_reference()`。外部应用独立设置的急停抑制仍然生效。`session.dual_mic_summary` 提供校准统计与回退帧数，单麦时为 `None`。

## 管理识别器

| 调用 | 用途 |
| --- | --- |
| `StreamingCommand(config=None, *, config_path=None, asr_backend=None, command_backend=None)` | 创建识别器。必须提供配置对象、位置参数 JSON 路径或 `config_path` 其中一种。注入自定义 ASR 后端时，也由应用提供需要的命令后端。 |
| `StreamingASR(config=None, **kwargs)` | 只加载转写所需模型，音频接口相同。 |
| `async with StreamingCommand(...) as recognizer` | 进入时启动，退出时关闭。`StreamingASR` 也支持。 |
| `await StreamingCommand.initialize(config_path=None, *, config=None)` | 按传入的 JSON 文件或显式配置对象启动识别器，由调用方关闭。转写可用 `StreamingASR.initialize(...)`。 |
| `await recognizer.start()` | 启动已有实例，返回实例自身，可重复调用。 |
| `recognizer.info()` | 查看就绪状态、实际模型和候选。ASR 的 `model_sources` 记录资源路径，命令后端的 `model_id`、`checkpoint_source`、`checkpoint_step` 和 `default_candidates` 记录权重和候选。 |
| `await recognizer.switch_model(model)` | 在空闲时切换到配置中已声明来源的命令模型，返回新状态并继续复用 ASR。 |
| `await recognizer.close()` | 关闭活动音频和已加载的后端，可重复调用。关闭后可创建新的识别器。 |

直接管理后端的应用可以使用 `await streamingcommand.backends.build_backends(config)` 获取待启动的 `(asr, command)`。禁用命令时，第二项为 `None`。

## 配置字段

`StreamingConfig.load(path)` 把 UTF-8 JSON 读成配置对象。也可以用 `StreamingConfig(asr=ASRConfig(...), command=CommandConfig(...), ...)` 构造配置。JSON 内的相对路径从该文件所在目录解析。

| 字段 | 默认值及作用 |
| --- | --- |
| `models` | 为每项资源选择远端仓库、本地目录或打包权重，见[模型来源](#指定模型来源)。 |
| `asr.backend`、`asr.device` | 默认 `native`、`auto`。`auto` 选择第一张可见 CUDA 卡（`cuda:0`），CUDA 不可用时选择 CPU。可用 `cpu` 或 `cuda:N` 显式指定设备，N 按调用进程的 CUDA 可见列表编号。也支持需要兼容 CUDA 环境的 `vllm`、`vllm-builtin` 和用于协议测试的 `fake`。 [Windows 与 vLLM](../docs/VLLM_WINDOWS.md) |
| `asr.profile` | 启用真实 ASR 时必填。示例和发布配置使用 `v25-compact-lora`。旧版可选档位见 `ASR_PROFILES`。 |
| `asr.python`、`asr.expected_gpu_uuid`、`asr.warmup` | 可指定 ASR worker 的解释器和预期 GPU，默认在启动时预热。 |
| `asr.model_dir`、`asr.alternate_model_dir`、`asr.language_model_dir`、`asr.speech_model_dir` | 直接指定 ASR 主模型、参考基座、语种模型和 VAD 的本地目录。 |
| `asr.compatibility_lock_file` | 与已有 POSIX 部署共用的额外 ASR 锁路径，可选。 |
| `asr.prompt_echo_guard` | V25 native 默认启用，可设为 `false` 做对照。检测强制英语短音窗中按原顺序大段复读提示词的输出。命中时对外转写为空，已生成的原始解码和 `prompt_echo` 证据保留在事件中。 |
| `asr.preview_mode` | V25 发布配置使用 `cpu_draft`，复用 CPU SenseVoice 的空闲 worker 发送草稿。草稿事件为 `transcript.partial`，`is_draft=true`、`preview_source="cpu_sensevoice_draft"`。`standard` 使用流式预览，`off` 只在端点提交定稿。 |
| `asr.first_preview_ms`、`asr.preview_interval_ms`、`asr.preview_window_ms` | CPU 草稿默认在检测到说话 520 ms 后尝试，间隔 440 ms，音频窗最长 3200 ms。 |
| `asr.vad_source` | 默认为 `webrtc`。V25 native 可显式试用 CPU `silero` 或 `webrtc_silero`。 |
| `asr.vad_relative_drop_db`、`asr.vad_highpass_hz` | 发布配置使用 14 dB 近场相对电平门控，可设为 `null` 关闭。因果高通默认关闭，只处理 VAD 侧链。Qwen 和声音急停接收原始 PCM。 |
| `asr.vad_relative_confirm_frames` | 近场门控启用时所需的弱声确认帧数，每帧 20 ms。省略或设为 `null` 时使用 16 帧，在最近 18 帧内确认。可设为 0–20，0 直接应用相对门槛。 |
| `asr.vad_relative_residual_onset` | 可选的背景残留起声门控，要求启用相对电平门控。默认 `false`。 |
| `asr.adaptive_quiet_endpoint` | V25 固定端点的可选早提交。跨度 1.1–1.6 s 且有连续清晰静音的段可提前 60 ms 提交，仍保留 240 ms 原始尾音。默认 `false`。 |
| `asr.incomplete_pause_hold_ms` | V25 `cpu_draft` 固定端点下的可选声学短停顿保护。默认 `0`，可设为 320–900 ms。 |
| `command.parse_partials` | V25 配置设为 `false`，只解析定稿。CPU 草稿只用于展示。已启用的声音急停由独立检测器触发。 |
| `command.incomplete_turn_hold_ms` | 发布配置为 `2000`。在 `original` 模式中，短语形态和模型判定都满足续接条件时，保留一次跨 ASR 定稿的命令续接机会。ASR 按原端点定稿。可设为 `0` 关闭，`CommandConfig()` 和 `semantic-pair` 会话的生效值为 `0`。 |
| `command.enabled`、`command.model`、`command.device` | 命令解析默认启用，模型 ID 必填。设备默认 `auto`，与 ASR 使用相同规则。 |
| `command.candidates`、`command.candidates_file`、`command.candidate_profiles_dir` | 内嵌候选、候选文件、或候选配置目录，见[更换候选](#更换候选)。 |
| `command.recognition_logic` | 默认 `original`。澄清模型可选 `semantic-pair`，比较本段与相邻未执行片段拼接后的命令。 |
| `command.python`、`command.base_model_dir`、`command.checkpoint` | 可指定命令 worker 解释器、模型基座和 checkpoint 目录。 |
| `command.use_cuda_graphs`、`command.expected_gpu_uuid` | CUDA 图默认启用，预期 GPU 身份可选。 |
| `interval_ms`、`endpoint_ms`、`max_segment_ms` | 默认 800、240、16000 毫秒，分别是流式更新间隔、解码尾窗和单段最长时长。V25 固定端点加 60 ms 观察窗，共等待 300 ms 静音。 |
| V25 默认端点 | 额外观察 60 ms，连续静音达到 300 ms 时提交 240 ms 尾窗。观察阶段仍逐帧运行配置的声音急停检测器。 |
| `event_queue_size`、`max_pending_audio_ms` | 默认 256 个事件、30000 毫秒音频，对积压设置上限。 |
| `cache_dir`、`logs_dir`、`offline` | 用于改变缓存位置、日志目录和离线模式，`offline` 默认为 `false`。 |
| `recording.events`、`recording.enabled` | 分别控制事件归档和输入 WAV，默认 `true`、`false`。也可用 `RecordingConfig(events=..., enabled=...)`。 |
| `recording.root_dir` | 归档根目录，默认在日志目录下的 `recordings` 中。 |

V25 native CUDA 默认仅投影 prefill 末位、在静音期预选权重库，并用 CUDA Graph 解码仅带词表 prior 的请求。设定 `PHONO_NATIVE_LAST_LOGIT_ONLY=0`、`PHONO_NATIVE_BANK_LOOKAHEAD=0` 或 `PHONO_NATIVE_BIAS_GRAPH=0` 可关闭对应优化。带 prior 的 Graph 依赖末位投影和已启用的 CUDA Graph。通用 eager 兜底默认关闭，可用 `PHONO_NATIVE_EAGER_FALLBACK=1` 做对照。

`v18-yue-mixed-pause` 使用 V15 的 ASR 解码。在近期有粤语声学证据、短片段符合粤英混说条件时，静音端点最多延到 360 ms。设为默认 240 ms 时，触发段的额外静音等待上限为 120 ms。等候期间继续收音，接上后以同一个音频窗做一次定稿解码。`session.started.endpoint_commit` 会报告条件等待上限。

`v19-yue-pause-closure` 继承同样的条件等待。已切开的片段在准备拼接时，如果第一段已经定稿、有明确句尾标点，且该段当前声学语言置信度至少为 0.97 并与转写语言一致，则分别发布两个定稿。触发事件包含 `endpoint_join_veto`。这项判断复用原有定稿和语种查询。

`v20-yue-recognition` 继承 V19 切分，并通过原声学编码结果辅助识别「褪後少少」「擠水」「洗鏡頭」等粤语。仅在当前声学语种和时长满足条件时启用词面判断。一个 ASR 引擎共用一次音频编码，部分片段会比较两次解码结果。此 profile 使用 `asr.backend=native`，包内含经过校验的适配器及声学参考。语音急停仍由 PCM 匹配独立触发。

## 候选文件

用 `CandidateProfiles(directory=..., registry=None)` 管理多份具名 I/T/P 配置。省略目录时使用包的用户配置目录。

| 调用 | 用途 |
| --- | --- |
| `CandidateProfiles.filename(name)` | 校验名称，返回带 `.json` 的文件名。 |
| `profiles.list()` | 列出文件、校验错误和模型默认映射，键为 `configs`、`errors`、`defaults`。 |
| `profiles.read(name)` | 返回 `name` 和 `candidates`。 |
| `profiles.save(name, candidates, *, create=False)` | 保存候选。用 `create=True` 新建或另存为。 |
| `profiles.rename(name, new_name)` | 重命名并更新模型默认映射。 |
| `profiles.default_path(model, fallback)` | 返回模型的默认候选路径，缺少映射时使用备用路径。 |

## 澄清朗读

需要朗读模型的澄清提问时，额外安装 `python -m pip install -e ".[speech]"`。从 `streamingcommand.speech` 导入 `ClarificationSpeech`。

| 调用 | 用途 |
| --- | --- |
| `ClarificationSpeech(logs_root=None, *, offline=False)` | 创建澄清朗读器。 |
| `await speech.speak(text)` | 将文字合成为 WAV 字节。 |
| `await speech.start()` | 提前启动 CPU worker。 |
| `await speech.close()` | 释放朗读 worker。 |
