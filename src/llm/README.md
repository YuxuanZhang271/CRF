# Voice commands

CRF recognizes speech in the background after the app starts. **LISTEN** or `Alt+L` enables voice commands to trigger tasks; it does not start or stop recognition. LISTEN starts off. Turning it off does not stop a task that is already running—use **INTERRUPT** or `I`.

With LISTEN on, the standalone English word “stop” requests Task 0. The dashboard shows the transcript, command result, and voice status in the LLM panel.

## Prepare voice models

From the repository root, activate the Conda environment prepared using [the project setup instructions](../../README.md#1-create-the-environment). Python dependencies are declared in the root `pyproject.toml` and the vendored SDK's own `pyproject.toml`:

```powershell
conda activate crf
python src/tools/prepare_models.py --skip-scope
```

This downloads the configured ASR, language, VAD, and command models, plus optional clarification-speech models, into `models/llm/`. Allow about 12 GB for the complete model setup. Prepare models before starting the app; model downloads are not needed during normal operation.

To carry prepared models to another computer, copy the complete project together with `models/`, including the full `models/llm/hub/` directory structure. The cache path is relative to `settings.json`, so changing the project location or drive letter does not require a cache-path change. Keep model files on that drive rather than links to another computer's user cache. Downloaded models are ignored by Git and must be copied separately from a fresh checkout. Install the Python environment on the destination computer before running CRF.

To check the voice environment without downloading models:

```powershell
python -m streamingcommand.cli --config src/llm/settings.json doctor
```

## Configure

The default settings are in `src/llm/settings.json`. The `asr.device` and `command.device` settings default to `auto`. If loading both models at once uses too much memory, set `parallel_start` to `false` and restart the app. You can lower `asr.num_workers` and `command.num_workers` if model loading strains the computer; both default to four.

Use `--llm-config PATH` to select another SDK configuration and `--microphone NAME` to select an input device by name. Otherwise, CRF uses the server PC's system microphone. Camera-only mode also starts the voice service.

## Troubleshooting

- If models are missing, run `python src/tools/prepare_models.py --skip-scope` again, then restart CRF.
- If the microphone is unavailable or the transcript is empty, check the selected input device and the operating system's microphone permission.
- If a voice command is rejected, read the transcript and task result in the LLM panel. Check device readiness and the requirements for that task.
- Voice commands use the same task and target requirements as the dashboard. Tracking a surgical category requires Full perception mode; tracking a Test-mode object requires Test mode.
