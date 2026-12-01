# StreamingCommand

在 Python 应用中实时转写语音，并把识别结果解析为命令。

源码包和 wheel 只包含代码、配置、文档和许可证。运行所需模型通过配置下载，或读取外部本地目录。

## 用默认麦克风开始识别

在有麦克风的电脑上打开终端，进入包根目录，用 Python 3.10–3.13 执行以下两条命令。第一条只需安装一次，首次启动会自动下载所需模型和声学资源。

```bash
python -m pip install -e ".[zipformer-stop]"
python example/live_recognize.py
```

脚本加载模型后，会自动打开这台电脑的系统默认麦克风。看到「正在打开系统默认麦克风」后，说一句「向上望少少」，再稍停一下。终端会边听边显示转写预览，随后打印定稿和解析出的命令。

```text
[transcript.final] 向上望少少。
[command.final] EXECUTE {'I': 'bend', 'T': 'none', 'P': 'up'}
```

按 Ctrl+C 停止。系统询问时请允许终端访问麦克风。Linux 需要 PortAudio，Debian/Ubuntu 上的包名是 `libportaudio2`。

## 接入你的 Python 应用

用 `StreamingCommand(config_path=...)` 加载你的配置，然后在 `async with` 里迭代 `recognizer.listen()`。省略 `device` 就会使用系统默认麦克风。包负责采集和分块，应用按需消费转写和命令事件。可以直接从 [麦克风样板](example/live_recognize.py) 开始，或查 [API 索引](doc/API.md)。

也可以运行 `python example/recognize.py /path/to/audio.wav` 回放自己的录音。

## 迁移必需的复盘记录

把 StreamingCommand 移植到其他应用时，**必须接入 SDK 的事件归档和单端录音**。迁移验收时同时开启两项，确认一场识别能留下输入录音和对应事件。把下面的字段合并到已有配置的顶层。

```json
{
  "recording": {
    "events": true,
    "enabled": true,
    "root_dir": "./recognition-recordings"
  }
}
```

`events` 默认开启，`enabled` 控制 WAV，默认关闭。相对目录从 JSON 配置所在位置解析。省略目录时，归档写到 `logs_dir/recordings` 或系统为 StreamingCommand 提供的日志目录下。

- 每场音频会话生成 `events.jsonl` 和 `manifest.json`。事件包含转写预览、定稿、命令、澄清、候选变更、急停、输入分包和错误。迁移后的应用可以只显示它需要的事件，SDK 仍会保存完整的会话事件。
- 开启 WAV 后，该会话另存 `audio.wav`，保留送入 SDK 的单声道 16 kHz PCM，包括静音和末尾短包。
- 同时开启事件和 WAV 时，会话关闭后生成 `segments/index.jsonl` 和逐段 WAV。每段另带一个同名 JSON，包含该段的转写、判令和已记录的执行事件。
- 识别器的运行记录包含模型启动、切换和直接文字解析的输入及结果。通过 `recognizer.info()["archive"]` 和 `session.archive` 可查路径和状态。中途结束会保留已记录内容。

[归档字段与复盘方式](doc/API.md#识别归档)

## 选择模型和候选

两个样板都显式读取 [example/settings.json](example/settings.json)，默认加载 V25 ASR、挤水 LoRA step 12 和粤语声学资源、Clarification step 336，以及 CPU 急停 `timing-blend-25`。首次空缓存需要下载约 **11.6 GB**，也可以提前下载并校验。 [从 Hugging Face 下载固定版本 JSON](https://huggingface.co/humoiww/PhonoCommand-ASR/resolve/d6316657f2832638692f3f04c591208bbb19e1d4/releases/20261130-v25/streamingcommand.json)

```bash
streaming-command --config example/settings.json download
```

接入自己的应用时，传入 JSON 路径或显式配置对象，并填写启用的模型及其来源。

要换模型或候选，修改示例 JSON，或把样板的 `CONFIG_PATH` 指向自己的 JSON。已有本地权重时，可以从[本地配置范例](src/streamingcommand/assets/presets/local-latest.json)复制一份，按实际目录填写各项 `path`。需要查看远端仓库和固定版本时，参见 [Hugging Face 配置范例](src/streamingcommand/assets/presets/huggingface-release.json)。

- [模型来源与版本](doc/API.md#指定模型来源)
- [候选动作、目标和方向](doc/API.md#更换候选)
- [缓存与离线用法](doc/API.md#缓存和离线使用)
- [vLLM 与 Windows 说明](docs/VLLM_WINDOWS.md)
- [测试与实测范围](docs/VALIDATION.md)
