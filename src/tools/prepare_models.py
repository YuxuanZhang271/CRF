#!/usr/bin/env python3
"""Stage the local Gastro28 weights and download pinned voice model resources."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
SCOPE_MODELS = ROOT / "models" / "scope"
LLM_CACHE = ROOT / "models" / "llm"
LLM_HUB_CACHE = LLM_CACHE / "hub"
LLM_CONFIG = ROOT / "src" / "llm" / "settings.json"
LLM_SDK = ROOT / "src" / "llm" / "streamingcommand_sdk" / "src"
SCOPE_MANIFEST = ROOT / "src" / "scope" / "models.json"

SOURCE_FILES = {
    "gastro28_yolo26m_seg.pt":
        Path("vision_checkpoints/Gastro28/YOLO26/yolo26m-seg/fold0/train/weights/best.pt"),
    "YOLO26m_CausalMSTCN_fold0.pt":
        Path("temporal_checkpoints/Gastro28/YOLO26m_CausalMSTCN_fold0.pt"),
    "YOLO26m_TeCNO_fold0.pt":
        Path("temporal_checkpoints/Gastro28/YOLO26m_TeCNO_fold0.pt"),
}
REQUIRED_SCOPE_MODELS = ("gastro28_yolo26m_seg.pt",)
TEMPORAL_SCOPE_MODELS = (
    "YOLO26m_CausalMSTCN_fold0.pt",
    "YOLO26m_TeCNO_fold0.pt",
)


def sha256(path):
    """Hash a model incrementally so large checkpoints need not fit in memory."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_model(path, expected):
    """Check one Gastro28 file against the tracked size and digest manifest."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Model file is missing: {path}")
    if path.stat().st_size != expected["bytes"] or sha256(path) != expected["sha256"]:
        raise ValueError(f"Model does not match the Gastro28 manifest: {path}")


def stage_scope_models(source_root=None):
    """Copy optional handoff assets without replacing existing local checkpoints."""
    manifest = json.loads(SCOPE_MANIFEST.read_text(encoding="utf-8"))
    expected_by_name = {item["name"]: item for item in manifest["files"]}
    source_root = Path(source_root).expanduser().resolve() if source_root else None
    SCOPE_MODELS.mkdir(parents=True, exist_ok=True)

    for name, source_relative in SOURCE_FILES.items():
        destination = SCOPE_MODELS / name
        expected = expected_by_name[name]
        if destination.exists():
            verify_model(destination, expected)
            continue

        source = source_root / source_relative if source_root else None
        if source is None or not source.is_file():
            if name in REQUIRED_SCOPE_MODELS:
                hint = (f"Supply the handoff assets directory with --scope-source; "
                        f"expected {source_relative} there.")
                raise FileNotFoundError(f"Required scope model missing at {destination}. {hint}")
            continue

        verify_model(source, expected)
        with tempfile.NamedTemporaryFile(dir=SCOPE_MODELS, prefix=f".{name}.",
                                         suffix=".tmp", delete=False) as temporary:
            temporary_path = Path(temporary.name)
        try:
            shutil.copyfile(source, temporary_path)
            verify_model(temporary_path, expected)
            os.replace(temporary_path, destination)
        finally:
            temporary_path.unlink(missing_ok=True)
        print(f"Installed {destination.relative_to(ROOT)}", flush=True)

    for name in REQUIRED_SCOPE_MODELS:
        verify_model(SCOPE_MODELS / name, expected_by_name[name])
    temporal_models = []
    for name in TEMPORAL_SCOPE_MODELS:
        path = SCOPE_MODELS / name
        if path.exists():
            verify_model(path, expected_by_name[name])
            temporal_models.append(path)
    if not temporal_models:
        raise FileNotFoundError(
            f"Install one temporal checkpoint under {SCOPE_MODELS}: "
            f"{', '.join(TEMPORAL_SCOPE_MODELS)}"
        )


def _sdk_environment():
    """Use the vendored SDK and keep all Hugging Face downloads under models/llm."""
    env = os.environ.copy()
    sdk_path = str(LLM_SDK)
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (sdk_path, env.get("PYTHONPATH", "")) if part
    )
    env["HF_HUB_CACHE"] = str(LLM_HUB_CACHE)
    return env


def download_voice_models():
    """Download configured ASR/LLM resources and optional clarification speech weights."""
    env = _sdk_environment()
    command = [sys.executable, "-m", "streamingcommand.cli",
               "--config", str(LLM_CONFIG)]
    for operation in ("doctor", "download"):
        subprocess.run([*command, operation], cwd=ROOT, env=env, check=True)

    # Clarification TTS is an optional SDK worker, but its pinned weights belong
    # in the same project-local Hub cache when that feature is used.
    from huggingface_hub import hf_hub_download

    repo_id = "hexgrad/Kokoro-82M"
    revision = "f3ff3571791e39611d31c381e3a41a3af07b4987"
    for filename in ("config.json", "kokoro-v1_0.pth", "voices/af_heart.pt"):
        path = hf_hub_download(repo_id, filename, revision=revision,
                               cache_dir=str(LLM_HUB_CACHE))
        print(f"Prepared {Path(path).name} ({repo_id}@{revision})", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scope-source",
        type=Path,
        help="Handoff package's assets directory; used to stage missing Gastro28 files",
    )
    parser.add_argument("--skip-scope", action="store_true",
                        help="Do not stage or validate Gastro28 files")
    parser.add_argument("--skip-llm", action="store_true",
                        help="Do not download voice models")
    args = parser.parse_args(argv)
    if args.skip_scope and args.skip_llm:
        parser.error("at least one of scope preparation or voice downloads must be enabled")

    if not args.skip_scope:
        stage_scope_models(args.scope_source)
    if not args.skip_llm:
        download_voice_models()


if __name__ == "__main__":
    main()
