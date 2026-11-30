# Voice commands

CRF recognizes speech in the background after the app starts. **LISTEN** or `Alt+L` enables voice commands to trigger tasks; it does not start or stop recognition. LISTEN starts off. Turning it off does not stop a task that is already running—use **INTERRUPT** or `I`.

With LISTEN on, the standalone English word “stop” requests Task 0. The dashboard shows the transcript, command result, and voice status in the LLM panel.

## Prepare voice models

From the repository root, with `crf` activated:

```powershell
python -m pip install -r src/llm/requirements.txt
python src/tools/prepare_models.py --skip-scope
```

This downloads the configured ASR, language, VAD, and command models, plus optional clarification-speech models, into `models/llm/`. Allow about 12 GB for the complete model setup. Prepare models before starting the app; model downloads are not needed during normal operation.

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
