"""Serializable configuration; independent of application paths and GPU UUIDs."""
from dataclasses import dataclass, field, fields
from pathlib import Path, PureWindowsPath
import re
import json
import copy
from ._runtime.asr_profiles import COMPACT_LORA_PROFILE, YUE_RECOGNITION_PROFILES

HYBRID_MODEL = "clarification-hybrid"
CALIBRATED_MODEL = "clarification-calibrated"
JOINT_MODEL = "clarification-joint-v621"


def _validate_candidates(value):
    """Copy an ordered I/T/P pool after checking uniqueness and the empty-P command restriction."""
    if not isinstance(value, dict) or set(value) != {"I", "T", "P"}:
        raise ValueError("candidates must contain independent I/T/P lists")
    for slot, values in value.items():
        if (not isinstance(values, list) or (not values and slot != "P") or
                any(not isinstance(v, str) or not v.strip() or v == "__unresolved__" for v in values) or
                len(set(values)) != len(values)):
            raise ValueError(f"Invalid {slot} candidate list")
    if not value["P"]:
        if not set(value["I"]) <= {"give", "stop", "reset"}:
            raise ValueError("Empty P requires give/stop/reset candidates")
    elif any("none" not in value[s] for s in ("T", "P")):
        raise ValueError("T/P candidate lists must include business value none")
    return copy.deepcopy(value)


@dataclass
class ASRConfig:
    backend: str = "native"
    device: str = "auto"
    profile: str | None = None
    python: str | None = None
    model_dir: str | None = None
    alternate_model_dir: str | None = None
    language_model_dir: str | None = None
    speech_model_dir: str | None = None
    expected_gpu_uuid: str | None = None
    warmup: bool = True
    num_workers: int = 4
    compatibility_lock_file: str | None = None
    lora_weights: str | None = None
    lora_sha256: str | None = None
    prompt_echo_guard: bool = True
    preview_mode: str = "standard"
    first_preview_ms: int = 520
    preview_interval_ms: int = 440
    preview_window_ms: int = 3200
    vad_relative_drop_db: float | None = None
    vad_relative_confirm_frames: int | None = None
    vad_highpass_hz: float | None = None
    adaptive_quiet_endpoint: bool = False
    vad_source: str = "webrtc"
    vad_silero_threshold: float = .4
    vad_relative_residual_onset: bool = False
    incomplete_pause_hold_ms: int = 0

    def __post_init__(self):
        """Check that the ASR backend exists and that the profile uses a single engine."""
        if type(self.num_workers) is not int or not 1 <= self.num_workers <= 32:
            raise ValueError("asr.num_workers must be an integer from 1 to 32")
        if self.backend not in {"native", "vllm", "vllm-builtin", "fake"}:
            raise ValueError("ASR backend must be native, vllm, vllm-builtin or fake")
        if self.profile == "v15-speech-aware-dual":
            raise ValueError("Parallel ASR engines are unsupported; use v15-speech-aware")
        if type(self.prompt_echo_guard) is not bool:
            raise ValueError("asr.prompt_echo_guard must be a boolean")
        if self.preview_mode not in ("standard", "off", "cpu_draft"):
            raise ValueError("asr.preview_mode must be standard, off or cpu_draft")
        if self.preview_mode == "cpu_draft" and self.profile and (
                self.profile != COMPACT_LORA_PROFILE or self.backend != "native"):
            raise ValueError("asr.preview_mode=cpu_draft requires native v25-compact-lora")
        for value, bounds, field_name in (
            (self.first_preview_ms, (20, 6000), "first_preview_ms"),
            (self.preview_interval_ms, (20, 6000), "preview_interval_ms"),
            (self.preview_window_ms, (1000, 6000), "preview_window_ms"),
        ):
            if type(value) is not int or not bounds[0] <= value <= bounds[1]:
                raise ValueError(f"Invalid asr.{field_name}")
        if self.vad_relative_drop_db is not None and (
                type(self.vad_relative_drop_db) not in (int, float) or not 0 < self.vad_relative_drop_db <= 40):
            raise ValueError("asr.vad_relative_drop_db must be in (0, 40]")
        if self.vad_relative_confirm_frames is not None and (
                type(self.vad_relative_confirm_frames) is not int or not 0 <= self.vad_relative_confirm_frames <= 20):
            raise ValueError("asr.vad_relative_confirm_frames must be in [0, 20]")
        if self.vad_highpass_hz is not None and (
                type(self.vad_highpass_hz) not in (int, float) or not 20 <= self.vad_highpass_hz <= 300):
            raise ValueError("asr.vad_highpass_hz must be in [20, 300]")
        if type(self.adaptive_quiet_endpoint) is not bool:
            raise ValueError("asr.adaptive_quiet_endpoint must be a boolean")
        if self.vad_source not in ("webrtc", "webrtc_silero", "silero"):
            raise ValueError("asr.vad_source must be webrtc, webrtc_silero or silero")
        if self.vad_source != "webrtc" and (
                self.backend != "native" or self.profile != COMPACT_LORA_PROFILE):
            raise ValueError("Streaming Silero requires native v25-compact-lora")
        if (type(self.vad_silero_threshold) not in (int, float)
                or not .15 <= self.vad_silero_threshold <= .95):
            raise ValueError("asr.vad_silero_threshold must be in [.15, .95]")
        if type(self.vad_relative_residual_onset) is not bool or (
                self.vad_relative_residual_onset and self.vad_relative_drop_db is None):
            raise ValueError("asr.vad_relative_residual_onset requires a relative energy drop")
        hold = self.incomplete_pause_hold_ms
        if type(hold) is not int or (hold != 0 and not 320 <= hold <= 900):
            raise ValueError("asr.incomplete_pause_hold_ms must be 0 or in [320, 900]")
        if hold and self.preview_mode != "cpu_draft":
            raise ValueError("asr.incomplete_pause_hold_ms requires cpu_draft")
        if self.lora_weights is not None or self.lora_sha256 is not None:
            if (not isinstance(self.lora_weights, str) or not self.lora_weights.strip()
                    or not isinstance(self.lora_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.lora_sha256)):
                raise ValueError("ASR LoRA requires both lora_weights and lora_sha256")


ACOUSTIC_STOP_BACKENDS = ("template", "zipformer")
ACOUSTIC_STOP_RESOURCE = "acoustic-stop"
ASR_LORA_RESOURCE = "asr-lora"
ASR_OUTPUT_RESOURCE = "asr-output"
ASR_YUE_ASSETS_RESOURCE = "asr-yue-assets"


@dataclass
class CommandConfig:
    enabled: bool = True
    num_workers: int = 4
    model: str | None = None
    device: str = "auto"
    python: str | None = None
    checkpoint: str | None = None
    base_model_dir: str | None = None
    candidates_file: str | None = None
    recognition_logic: str = "original"
    use_cuda_graphs: bool = True
    expected_gpu_uuid: str | None = None
    candidates: dict[str, list[str]] | None = None
    candidate_profiles_dir: str | None = None
    acoustic_stop: bool = True
    acoustic_stop_backend: str = "template"
    acoustic_stop_templates: str | None = None
    acoustic_stop_same_keyword_cooldown_ms: int = 0
    parse_partials: bool = True
    incomplete_turn_hold_ms: int = 0

    def __post_init__(self):
        """Validate inline candidates and require a single candidate source."""
        if type(self.num_workers) is not int or not 1 <= self.num_workers <= 32:
            raise ValueError("command.num_workers must be an integer from 1 to 32")
        if type(self.acoustic_stop) is not bool:
            raise ValueError("command.acoustic_stop must be a boolean")
        if type(self.parse_partials) is not bool:
            raise ValueError("command.parse_partials must be a boolean")
        hold = self.incomplete_turn_hold_ms
        if type(hold) is not int or not 0 <= hold <= 2500:
            raise ValueError("command.incomplete_turn_hold_ms must be in [0, 2500]")
        if self.acoustic_stop_backend not in ACOUSTIC_STOP_BACKENDS:
            raise ValueError("command.acoustic_stop_backend must be template or zipformer")
        cooldown = self.acoustic_stop_same_keyword_cooldown_ms
        if type(cooldown) is not int or cooldown < 0:
            raise ValueError("command.acoustic_stop_same_keyword_cooldown_ms must be a nonnegative integer")
        if self.candidates is not None and self.candidates_file is not None:
            raise ValueError("Choose either command.candidates or command.candidates_file")
        if self.candidates is not None:
            self.candidates = _validate_candidates(self.candidates)

    @property
    def acoustic_stop_mode(self):
        return self.acoustic_stop_backend if self.enabled and self.acoustic_stop else "off"


PUBLISHED_MODEL = "phonocommand-llm-0.8b"
ASR_RESOURCES = ("asr", "asr-base", "language", "speech")
CLARIFICATION_MODELS = ("clarification-new", "clarification-latest", HYBRID_MODEL, CALIBRATED_MODEL, JOINT_MODEL)
BUNDLED_CHECKPOINTS = ("clarification-new", "clarification-latest", CALIBRATED_MODEL)
CHECKPOINTS = (*CLARIFICATION_MODELS, PUBLISHED_MODEL)


def _validate_sources(models):
    """Verify model names, source-specific fields, and pinned Hugging Face revisions."""
    valid_names = {*ASR_RESOURCES, ASR_LORA_RESOURCE, ASR_OUTPUT_RESOURCE, ASR_YUE_ASSETS_RESOURCE,
                   "llm-base", *CHECKPOINTS, ACOUSTIC_STOP_RESOURCE}
    if not isinstance(models, dict) or set(models) - valid_names:
        raise ValueError(f"models must map known resource names: {sorted(valid_names)}")
    for name, entry in models.items():
        if not isinstance(entry, dict):
            raise ValueError(f"models.{name} must be a source object")
        if "expected_step" in entry:
            step = entry["expected_step"]
            if name not in CHECKPOINTS or type(step) is not int or step < 0:
                raise ValueError(f"models.{name}: expected_step requires a nonnegative checkpoint step")
        kind = entry.get("source")
        if "variant" in entry and (name != ACOUSTIC_STOP_RESOURCE or kind not in ("local", "huggingface")
                                   or not isinstance(entry["variant"], str) or not entry["variant"].strip()):
            raise ValueError(f"models.{name}: variant requires an acoustic-stop source and a nonempty name")
        if kind in ("local", "package"):
            path = entry.get("path")
            if not isinstance(path, str) or not path.strip():
                raise ValueError(f"models.{name}: {kind} requires an explicit path")
            if set(entry) - {"source", "path", "expected_step", "variant"}:
                raise ValueError(f"models.{name}: unexpected {kind} source fields")
            if kind == "package" and (name not in BUNDLED_CHECKPOINTS or path != f"assets/models/{name}"):
                raise ValueError(f"models.{name}: no such bundled checkpoint")
        elif kind == "huggingface":
            url, revision = entry.get("url"), entry.get("revision")
            if not isinstance(url, str) or not re.fullmatch(r"https://huggingface\.co/[\w-][\w.-]*/[\w-][\w.-]*", url):
                raise ValueError(f"models.{name}: expected a Hugging Face model repository URL")
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise ValueError(f"models.{name}: revision must be a full commit SHA")
            folder = entry.get("subfolder", "")
            if not isinstance(folder, str) or (folder and (
                    PureWindowsPath(folder).drive or any(p in ("", ".", "..") for p in folder.split("/"))
                    or any(c in folder for c in "\\*?[]"))):
                raise ValueError(f"models.{name}: invalid repository subfolder")
            if set(entry) - {"source", "url", "revision", "subfolder", "expected_step", "variant"}:
                raise ValueError(f"models.{name}: unexpected Hugging Face source fields")
        else:
            raise ValueError(f"models.{name}: choose local, huggingface or package")


@dataclass
class RecordingConfig:
    """Control event archives and single-channel input recordings independently."""
    enabled: bool = False
    events: bool = True
    root_dir: str | None = None

    def __post_init__(self):
        """Reject ambiguous JSON toggles and empty archive paths."""
        if type(self.enabled) is not bool or type(self.events) is not bool:
            raise ValueError("recording.enabled and recording.events must be booleans")
        if self.root_dir is not None and (not isinstance(self.root_dir, (str, Path))
                                         or not str(self.root_dir).strip()):
            raise ValueError("recording.root_dir must be a directory path")


@dataclass
class StreamingConfig:
    asr: ASRConfig = field(default_factory=ASRConfig)
    command: CommandConfig = field(default_factory=CommandConfig)
    interval_ms: int = 800
    endpoint_ms: int = 240
    max_segment_ms: int = 16000
    event_queue_size: int = 256
    max_pending_audio_ms: int = 30000
    cache_dir: str | None = None
    logs_dir: str | None = None
    offline: bool = False
    parallel_start: bool = False
    models: dict[str, dict[str, str | int]] = field(default_factory=dict)
    recording: RecordingConfig = field(default_factory=RecordingConfig)

    def __post_init__(self):
        """Check model and recognition-logic compatibility along with segment and queue capacities."""
        _validate_sources(self.models)
        if type(self.parallel_start) is not bool:
            raise ValueError("parallel_start must be a boolean")
        if ASR_LORA_RESOURCE in self.models and self.asr.lora_weights is not None:
            raise ValueError("Choose either models.asr-lora or asr.lora_weights")
        if self.command.enabled and self.command.model is not None and self.command.model not in CHECKPOINTS:
            raise ValueError(f"Unknown command.model: {self.command.model}")
        if self.command.enabled and self.command.model == PUBLISHED_MODEL and self.command.recognition_logic != "original":
            raise ValueError("The published candidate ranker requires original recognition logic")
        if self.interval_ms < 20 or self.endpoint_ms < 20 or self.max_segment_ms < self.interval_ms:
            raise ValueError("Invalid streaming intervals")
        if self.event_queue_size < 1 or self.max_pending_audio_ms < self.max_segment_ms:
            raise ValueError("Queue capacities must be positive and cover one maximum segment")

    def _required_model_resources(self):
        """Require model choices for the active stages and list their resource keys."""
        names = []
        if self.asr.backend != "fake":
            if not self.asr.profile:
                raise ValueError("Missing asr.profile in the recognition configuration")
            names.extend(ASR_RESOURCES)
            if self.asr.profile == COMPACT_LORA_PROFILE and ASR_LORA_RESOURCE in self.models:
                names.append(ASR_LORA_RESOURCE)
            if ASR_OUTPUT_RESOURCE in self.models:
                if self.asr.profile != COMPACT_LORA_PROFILE or self.asr.backend != "native":
                    raise ValueError("models.asr-output requires native v25-compact-lora")
                names.append(ASR_OUTPUT_RESOURCE)
            if self.asr.profile in YUE_RECOGNITION_PROFILES and ASR_YUE_ASSETS_RESOURCE in self.models:
                names.append(ASR_YUE_ASSETS_RESOURCE)
        if self.command.enabled:
            if not self.command.model:
                raise ValueError("Missing command.model in the recognition configuration")
            names.extend(("llm-base", self.command.model))
            if self.command.acoustic_stop_mode == "zipformer":
                names.append(ACOUSTIC_STOP_RESOURCE)
        return names

    @classmethod
    def load(cls, path):
        """Read a JSON config and anchor local resource paths to that file's directory."""
        path = Path(path)
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON configuration object")
        allowed = {f.name for f in fields(cls)}
        if set(value) - allowed:
            raise ValueError(f"Unknown configuration keys: {sorted(set(value)-allowed)}")
        value["asr"] = ASRConfig(**value.get("asr", {}))
        value["command"] = CommandConfig(**value.get("command", {}))
        recording = value.get("recording", {})
        if not isinstance(recording, dict) or set(recording) - {f.name for f in fields(RecordingConfig)}:
            raise ValueError("recording must contain only enabled, events and root_dir")
        value["recording"] = RecordingConfig(**recording)
        if value["recording"].root_dir is not None:
            value["recording"].root_dir = str((path.parent / Path(value["recording"].root_dir).expanduser()).absolute())
        # User paths are relative to their config, never to the current cwd.
        for obj, names in [(value["asr"], ("python", "model_dir", "alternate_model_dir", "language_model_dir", "speech_model_dir", "compatibility_lock_file", "lora_weights")),
                           (value["command"], ("python", "checkpoint", "base_model_dir", "candidates_file",
                                               "candidate_profiles_dir", "acoustic_stop_templates"))]:
            for name in names:
                item = getattr(obj, name)
                if item and not Path(item).is_absolute():
                    setattr(obj, name, str((path.parent / item).absolute()))
        for name in ("cache_dir", "logs_dir"):
            if value.get(name) and not Path(value[name]).is_absolute():
                value[name] = str((path.parent / value[name]).absolute())
        config = cls(**value)
        for entry in config.models.values():
            if entry["source"] == "local":
                entry["path"] = str((path.parent / Path(entry["path"]).expanduser()).absolute())
        return config
