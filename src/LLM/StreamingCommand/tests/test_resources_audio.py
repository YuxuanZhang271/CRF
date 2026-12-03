import json
import numpy as np
import pytest
from streamingcommand.audio import audio_file
from streamingcommand.config import StreamingConfig
from streamingcommand._runtime.paths import ASSETS
from streamingcommand import resources
from streamingcommand.resources import ModelStore, sha256


@pytest.mark.asyncio
async def test_resampling_preserves_duration_across_blocks(tmp_path):
    """Check that asynchronous file resampling keeps the full duration across small blocks."""
    import soundfile as sf
    rate = 44100
    audio = np.sin(np.arange(rate * 2) * 2 * np.pi * 440 / rate).astype(np.float32) * .2
    source = tmp_path / "stereo.wav"
    sf.write(source, np.column_stack([audio, audio]), rate)
    chunks = [chunk async for chunk in audio_file(source, realtime=False, block_ms=17)]
    result = np.frombuffer(b"".join(chunks), dtype="<i2")
    assert len(result) == 32000
    assert result.max() > 5000


def test_offline_rejects_corrupt_resources(tmp_path):
    """Require a valid local cache when the model store runs in offline mode."""
    config = StreamingConfig.load(ASSETS / "presets/huggingface-release.json")
    config.cache_dir = str(tmp_path)
    config.offline = True
    store = ModelStore.from_config(config)
    with pytest.raises(FileNotFoundError, match="Offline"):
        store.ensure("asr")


@pytest.mark.parametrize("name", ("clarification-new", "clarification-latest"))
def test_packaged_adapters_are_complete_and_verified(tmp_path, monkeypatch, local_checkpoint, name):
    """Verify the legacy package source against its integrity file using temporary assets."""
    assets = tmp_path / "assets"
    checkpoint = assets / "models" / name
    checkpoint.parent.mkdir(parents=True)
    local_checkpoint.rename(checkpoint)
    (assets / "models.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(resources, "ASSETS", assets)
    weights = {path.relative_to(checkpoint).as_posix(): sha256(path)
               for path in checkpoint.rglob("*") if path.is_file()}
    (checkpoint / "integrity.json").write_text(json.dumps({"weights": weights}), encoding="utf-8")
    config = StreamingConfig(offline=True, models={name: {
        "source": "package", "path": f"assets/models/{name}",
    }})
    store = ModelStore.from_config(config)
    assert store.ensure(name) == checkpoint
    (checkpoint / "head.safetensors").write_bytes(b"broken")
    with pytest.raises(ValueError, match="Packaged checkpoint checksum mismatch"):
        store.ensure(name)


def test_config_paths_and_unknown_fields(tmp_path):
    """Resolve relative paths against the config directory and reject unknown top-level fields."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"asr": {"model_dir": "models/asr"}, "command": {"candidates_file": "scrub.json"}}))
    config = StreamingConfig.load(path)
    assert config.asr.model_dir == str(tmp_path / "models/asr")
    assert config.command.candidates_file == str(tmp_path / "scrub.json")
    path.write_text('{"unknown": true}')
    with pytest.raises(ValueError, match="Unknown"):
        StreamingConfig.load(path)
