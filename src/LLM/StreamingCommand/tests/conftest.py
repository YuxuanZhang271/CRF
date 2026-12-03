import pytest


@pytest.fixture
def local_checkpoint(tmp_path):
    """Provide the checkpoint file layout without loading or distributing weights."""
    checkpoint = tmp_path / "checkpoint"
    (checkpoint / "adapter").mkdir(parents=True)
    for name in ("adapter/adapter_model.safetensors", "head.safetensors", "clarify_head.pt"):
        (checkpoint / name).write_bytes(b"test weights")
    (checkpoint / "adapter/adapter_config.json").write_text("{}", encoding="utf-8")
    (checkpoint / "experiment.json").write_text('{"step":936}', encoding="utf-8")
    return checkpoint
