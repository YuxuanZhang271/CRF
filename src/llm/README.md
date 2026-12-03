# Voice commands

CRF recognizes speech in the background after the app starts. **LISTEN** or `Alt+L` enables voice commands to trigger tasks; it does not start or stop recognition. LISTEN starts off. Turning it off does not stop a task that is already running—use **INTERRUPT** or `I`.

With LISTEN on, three independent paths request Task 0:

1. **Audio:** the CPU Zipformer detector recognizes “stop” or “停” directly from microphone audio, without waiting for ASR or the LLM.
2. **Text:** streaming ASR text containing the standalone English word “stop” or the Cantonese character “停” triggers Stop without waiting for the LLM.
3. **LLM:** a resolved, executable Stop from the command model triggers Stop even when the text detector did not match.

Every accepted Stop invalidates older pending voice commands and uses the shared task coordinator's stop acknowledgement. Text and LLM observations from the same stopped utterance are suppressed. Each distinct acoustic detection can request Stop, including before the first transcript. All three paths require LISTEN to be on; text and LLM results also require that their utterance began in the current LISTEN generation.

The LLM panel gives each Stop detection its own **Audio**, **Text**, or **LLM** row, including when no transcript exists. A detection is separate from task triggering: the row shows a Task 0 request and its acknowledgement, or the reason it did not trigger (for example, LISTEN is off or another path already handled the utterance). Distinct audio detections retain separate outcomes even if they share an ASR segment. **Last voice trigger** shows the recognition path and task of the most recent successful voice request; later suppressed detections do not replace it.

## Prepare voice models

From the repository root, activate the Conda environment prepared using [the project setup instructions](../../README.md#1-create-the-environment). Python dependencies are declared in the root `pyproject.toml` and the vendored SDK's own `pyproject.toml`:

```powershell
conda activate crf
python src/tools/prepare_models.py --skip-scope
```

This downloads the configured ASR, language, VAD, and command models, plus optional clarification-speech models, into `models/llm/`. The default release uses V25 compact LoRA ASR, the calibrated step 336 command model, and the CPU `timing-blend-25` Stop detector. Allow about 12 GB for the complete model setup. Prepare models before starting the app; model downloads are not needed during normal operation.

To carry prepared models to another computer, copy the complete project together with `models/`, including the full `models/llm/hub/` directory structure. The cache path is relative to `settings.json`, so changing the project location or drive letter does not require a cache-path change. Keep model files on that drive rather than links to another computer's user cache. Downloaded models are ignored by Git and must be copied separately from a fresh checkout. Install the Python environment on the destination computer before running CRF.

To check the voice environment without downloading models:

```powershell
python -m streamingcommand.cli --config src/llm/settings.json doctor
```

## Configure

The default settings are in `src/llm/settings.json`. The `asr.device` and `command.device` settings default to `auto`. If loading both models at once uses too much memory, set `parallel_start` to `false` and restart the app. You can lower `asr.num_workers` and `command.num_workers` if model loading strains the computer; both default to four.

The supported CRF actions and Test/Full detector targets are retained. Instrument handover (`give`) is not enabled. Command CUDA graphs remain disabled by default.

## Voice archives

CRF saves voice archives by default whenever the microphone recognition service runs, including while **RECORD** or **LISTEN** is off. Each `logs/llm/archives/session-<ID>/` directory contains `audio.wav` (the complete 16 kHz mono input), `events.jsonl`, and `manifest.json`. The LLM panel shows the session path when recognition starts. The event file includes SDK recognition events and CRF application events, including the Stop path, task dispatch results, and suppressed commands.

Set `recording.enabled` to `false` in the selected voice settings and restart CRF to disable the independent WAV. `recording.events` controls the event file. Dashboard **RECORD** controls the separate synchronized camera, state, and audio recording under `recordings/`.

Use `--llm-config PATH` to select another SDK configuration and `--microphone NAME` to select an input device by name. Otherwise, CRF uses the server PC's system microphone. Camera-only mode also starts the voice service.

## Troubleshooting

- If models are missing, run `python src/tools/prepare_models.py --skip-scope` again, then restart CRF.
- If the microphone is unavailable or the transcript is empty, check the selected input device and the operating system's microphone permission.
- If a voice command is rejected, read the transcript and task result in the LLM panel. Check device readiness and the requirements for that task.
- Voice commands use the same task and target requirements as the dashboard. Tracking a surgical category requires Full perception mode; tracking a Test-mode object requires Test mode.

## Source layout

`service.py` integrates the vendored SDK with CRF; `mapping.py` and `fast_stop.py` handle task vocabulary and transcript Stop matching. `settings.json` selects the current voice models. Downloaded checkpoints live under `models/llm/`, outside the source tree.

The vendored SDK keeps its [API and integration documentation](streamingcommand_sdk/docs/API.md) in `streamingcommand_sdk/docs/` and runnable samples in `streamingcommand_sdk/examples/`. See [CRF integration](streamingcommand_sdk/CRF_INTEGRATION.md) for local extensions and upstream provenance.

## Source layout

`service.py` integrates the vendored SDK with CRF; `mapping.py` and `fast_stop.py` handle task vocabulary and transcript Stop matching. `settings.json` selects the current voice models. Downloaded checkpoints live under `models/llm/`, outside the source tree.

The vendored SDK keeps its [API and integration documentation](streamingcommand_sdk/docs/API.md) in `streamingcommand_sdk/docs/` and runnable samples in `streamingcommand_sdk/examples/`. See [CRF integration](streamingcommand_sdk/CRF_INTEGRATION.md) for local extensions and upstream provenance.
