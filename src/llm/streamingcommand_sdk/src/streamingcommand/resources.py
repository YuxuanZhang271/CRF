"""Pinned model downloads and offline checks; no model download during pip/import."""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from .config import ACOUSTIC_STOP_RESOURCE, ASR_LORA_RESOURCE, ASR_OUTPUT_RESOURCE, CHECKPOINTS, PUBLISHED_MODEL
from ._runtime.paths import ASSETS, CACHE


def sha256(path):
    """Hash a file incrementally so multi-gigabyte model weights need not fit in memory."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _matches(path, expected):
    """Check the manifest's size and hash for one resolved model file."""
    return path.is_file() and path.stat().st_size == expected["size"] and sha256(path) == expected["sha256"]


def _snapshot_root(path, filename):
    """Find the model directory containing a possibly nested manifest filename."""
    return Path(path).parents[len(PurePosixPath(filename).parts) - 1]


class ModelStore:
    def __init__(self, cache_dir=None, *, offline=False):
        """Read the bundled model manifest and record the cache root and offline policy."""
        root = Path(cache_dir or os.environ.get("STREAMINGCOMMAND_CACHE") or CACHE).expanduser().absolute()
        self.root = root / "models"
        self._hub_override = root / "hub" if cache_dir or os.environ.get("STREAMINGCOMMAND_CACHE") else None
        if cache_dir:
            os.environ["HF_HUB_CACHE"] = str(self._hub_override)
        self.offline = offline
        self.manifest = json.loads((ASSETS / "models.json").read_text(encoding="utf-8"))
        self._sources = {}

    @property
    def hub_cache_dir(self):
        """Return the effective Hugging Face cache, including any explicit package override."""
        from huggingface_hub.constants import HF_HUB_CACHE

        return self._hub_override or Path(HF_HUB_CACHE).expanduser().absolute()

    @classmethod
    def from_config(cls, config):
        """Use the same resource selection for startup, doctor and download."""
        store = cls(config.cache_dir, offline=config.offline)
        store._sources = {name: dict(entry) for name, entry in config.models.items()}
        asr, cmd = config.asr, config.command
        legacy_paths = {"asr": asr.model_dir, "asr-base": asr.alternate_model_dir,
                        "language": asr.language_model_dir, "speech": asr.speech_model_dir,
                        "llm-base": cmd.base_model_dir}
        if cmd.model is not None:
            legacy_paths[cmd.model] = cmd.checkpoint
        for name, path in legacy_paths.items():
            if path:
                if name in store._sources:
                    raise ValueError(f"Choose either models.{name} or its legacy local path")
                store._sources[name] = {"source": "local", "path": str(Path(path).absolute())}
        return store

    def source(self, name):
        """Return the configured source, or the pinned default for the optional stop model."""
        if name not in self._sources:
            if name == ACOUSTIC_STOP_RESOURCE:
                spec = self.manifest[name]
                source = {"source": "huggingface", "url": "https://huggingface.co/" + spec["repo_id"],
                          "revision": spec["revision"]}
                if prefix := spec.get("prefix"):
                    source["subfolder"] = prefix.rstrip("/")
                if variant := spec.get("variant"):
                    source["variant"] = variant
                return source
            raise ValueError(f"Missing model source in the recognition configuration: models.{name}")
        return dict(self._sources[name])

    def ensure(self, name, override=None):
        """Materialize a configured resource and check the required files and optional checkpoint step."""
        entry = self.source(name) if not override else {"source": "local", "path": override}
        path = self._resolve(name, entry)
        if name == ACOUSTIC_STOP_RESOURCE:
            files = self._manifest_spec(name, entry)["files"]
            if variant := entry.get("variant"):
                files = self.manifest[name]["local_variants"].get(variant)
                if files is None:
                    raise ValueError(f"Unknown local acoustic stop model variant: {variant}")
            for filename, expected in files.items():
                if not _matches(path / filename, expected):
                    raise ValueError(f"Acoustic stop model missing or checksum mismatch: {path / filename}")
        if name == ASR_OUTPUT_RESOURCE:
            filename = "asr-scrub-output.safetensors"
            if not _matches(path / filename, self.manifest[name]["files"][filename]):
                raise ValueError(f"ASR output adapter missing or checksum mismatch: {path / filename}")
        if name == ASR_LORA_RESOURCE:
            for filename, expected in self.manifest[name]["files"].items():
                if not _matches(path / filename, expected):
                    raise ValueError(f"ASR LoRA resource missing or checksum mismatch: {path / filename}")
        if name in CHECKPOINTS:
            files = ["experiment.json", "head.safetensors"]
            adapter = path if name == PUBLISHED_MODEL else path / "adapter"
            required = [adapter / "adapter_config.json", adapter / "adapter_model.safetensors"]
            if name != PUBLISHED_MODEL:
                files.append("clarify_head.pt")
            required.extend(path / filename for filename in files)
            for file in required:
                if not file.is_file():
                    raise FileNotFoundError(f"Incompatible checkpoint for {name}: missing {file}")
            if "expected_step" in entry:
                metadata = json.loads((path / "experiment.json").read_text(encoding="utf-8"))
                step = metadata.get("global_step" if name == PUBLISHED_MODEL else "step")
                if step != entry["expected_step"]:
                    raise ValueError(f"{name}: expected step {entry['expected_step']}, found {step} in {path}")
        return path

    def ensure_many(self, names, *, parallel=False):
        """Verify independent resources with bounded I/O concurrency and unchanged hash checks."""
        names = list(names)
        if parallel and len(names) > 1:
            # Hashing releases the GIL. Bound simultaneous reads and buffers, rather
            # than tying disk concurrency to Transformers' tensor-loading threads.
            with ThreadPoolExecutor(max_workers=min(4, len(names))) as pool:
                return dict(zip(names, pool.map(self.ensure, names)))
        return {name: self.ensure(name) for name in names}

    def _manifest_spec(self, name, entry):
        spec = self.manifest.get(name)
        if name != ACOUSTIC_STOP_RESOURCE or not spec:
            return spec
        revision = entry.get("revision")
        legacy = spec.get("legacy")
        if legacy and (revision == legacy["revision"] or entry["source"] == "local" and "variant" not in entry):
            return legacy
        return spec.get("published_revisions", {}).get(revision, spec)

    def _resolve(self, name, entry):
        """Resolve local or packaged files, or return a pinned Hugging Face model directory."""
        if entry["source"] == "local":
            path = Path(entry["path"]).expanduser().absolute()
            if not path.is_dir():
                raise FileNotFoundError(f"Model directory missing for {name}: {path}")
            return path
        if entry["source"] == "package":
            packaged = ASSETS / "models" / name
            manifest = packaged / "integrity.json"
            if not manifest.is_file():
                raise FileNotFoundError(f"Configure models.{name} with a local or Hugging Face checkpoint source")
            integrity = json.loads(manifest.read_text())
            for filename, expected in integrity["weights"].items():
                if sha256(packaged / filename) != expected:
                    raise ValueError(f"Packaged checkpoint checksum mismatch: {name}/{filename}")
            return packaged
        spec = self._manifest_spec(name, entry)
        if spec and (entry["url"], entry["revision"], entry.get("subfolder", "")) == (
            "https://huggingface.co/" + spec["repo_id"], spec["revision"], spec.get("prefix", "").rstrip("/")
        ):
            return self._verified_snapshot(name, spec)
        return self._custom_snapshot(name, entry)

    def _cached_hubs(self):
        """Prefer the configured cache and look for snapshots left by older installations."""
        preferred = self.hub_cache_dir
        legacy = self.root.parent / "hub"
        return (preferred, legacy) if legacy != preferred and legacy.is_dir() else (preferred,)

    def _custom_snapshot(self, name, entry):
        """Resolve a user-supplied pinned revision with the Hugging Face snapshot API."""
        from huggingface_hub import snapshot_download
        from huggingface_hub.errors import LocalEntryNotFoundError

        folder = entry.get("subfolder", "")
        options = dict(repo_id=entry["url"].removeprefix("https://huggingface.co/"),
                       revision=entry["revision"], allow_patterns=f"{folder}/*" if folder else None,
                       local_files_only=self.offline)
        caches = self._cached_hubs() if self.offline else (self.hub_cache_dir,)
        for cache in caches:
            try:
                path = Path(snapshot_download(**options, cache_dir=str(cache))) / folder
            except LocalEntryNotFoundError:
                if cache == caches[-1]:
                    raise
                continue
            if path.is_dir():
                return path
        raise FileNotFoundError(f"Missing {name} subfolder in pinned snapshot: {folder}")

    def _verified_snapshot(self, name, spec):
        """Verify pinned model files in place and reuse older complete caches when available."""
        from huggingface_hub import hf_hub_download, try_to_load_from_cache

        prefix = spec.get("prefix", "")
        files = spec["files"]
        first = next(iter(files))
        identity = dict(repo_id=spec["repo_id"], revision=spec["revision"])
        for cache in self._cached_hubs():
            source = try_to_load_from_cache(**identity, filename=prefix + first, cache_dir=str(cache))
            if isinstance(source, str):
                path = _snapshot_root(source, first)
                if all(_matches(path / filename, expected) for filename, expected in files.items()):
                    return path
        legacy = self.root / name
        if all(_matches(legacy / filename, expected) for filename, expected in files.items()):
            return legacy
        if self.offline:
            raise FileNotFoundError(f"Offline model is missing or corrupt: {name} in {self.hub_cache_dir}")
        for filename, expected in files.items():
            source = Path(hf_hub_download(**identity, filename=prefix + filename,
                                         cache_dir=str(self.hub_cache_dir)))
            if not _matches(source, expected):
                raise ValueError(f"Downloaded model checksum mismatch: {name}/{filename}")
        return _snapshot_root(source, filename)
