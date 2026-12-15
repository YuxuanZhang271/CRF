"""Portable one-engine protocol, supporting native PyTorch and built-in vLLM.

The legacy vLLM0.14 backend retains its exact separate workers. This adapter
shares scheduling policies but makes no claim of identical backend numerics.
"""
import argparse
import base64
from contextlib import redirect_stdout
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time
import traceback
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def fixed_bias(tokenizer, context, *, domain_prior=None, arbitration=None):
    """Build bounded token weights from an explicit prior or an older request envelope."""
    if domain_prior is None:
        marker = "__PHONO_DOMAIN_TOKEN_PRIOR__"
        if not context.startswith(marker):
            return context, None
        spec = json.loads(context.removeprefix(marker))
    else:
        spec = {**domain_prior, 'context': context}
    from asr_fusion_priors import make_bias
    from asr_word_bias import whole_word_bias
    cjk = spec.pop("cjk_words", [])
    cjk_weight = float(spec.pop("cjk_weight", 0))
    def bounded(tok, words, weight):
        """Adapt the tokenizer's uniform-bias limit to the explicitly permitted per-word weight."""
        result = whole_word_bias(tok, words, min(float(weight), 3))
        return {key: value * float(weight) / 3 for key, value in result.items()} if float(weight) > 3 else result
    if "word_weights" not in spec:
        spec["word_weights"] = {}
    result = make_bias(tokenizer, spec, bounded)
    if cjk and (cjk != ["支", "個", "把"] or not 0 <= cjk_weight <= 2):
        raise ValueError("Invalid Cantonese classifier prior")
    for word in cjk:
        ids = tokenizer.encode(word, add_special_tokens=False)
        if len(ids) == 1 and tokenizer.decode(ids) == word:
            result[int(ids[0])] = cjk_weight
    return spec["context"], result


class NativeBanks:
    """One loaded model; bank only differing parameters, preserve parameter addresses."""
    def __init__(self, generator, primary, alternate, *, host_variant=None):
        """Verify both checkpoints and build the exact base and mix75 banks for differing live parameters."""
        import torch
        from safetensors import safe_open
        from asr_shared_weight_bank import verify_model_compatibility
        self.compatibility = verify_model_compatibility(primary, alternate)
        model = generator.hf_model
        self.params = {}
        self.banks = {"base": {}, "mix75": {}}
        self.host_variant = host_variant if host_variant and model.device.type == "cuda" else None
        self.host_bank = self.banks[self.host_variant] if self.host_variant else None
        indexes = [json.loads((Path(p) / "model.safetensors.index.json").read_text())["weight_map"] for p in (primary, alternate)]
        for name, param in model.named_parameters():
            if name not in indexes[0] or name not in indexes[1]:
                continue
            values = []
            for directory, index in zip((primary, alternate), indexes):
                with safe_open(str(Path(directory) / index[name]), framework="pt", device="cpu") as file:
                    values.append(file.get_tensor(name).to(torch.float16))
            if torch.equal(values[0].view(torch.int16), values[1].view(torch.int16)):
                continue
            self.params[name] = param
            mixed = torch.lerp(values[1].float(), values[0].float(), .75).to(torch.float16)
            for variant, value in (("base", values[1]), ("mix75", mixed)):
                self.banks[variant][name] = (value.to(dtype=param.dtype).pin_memory() if variant == self.host_variant
                                             else value.to(device=param.device, dtype=param.dtype))
        self.variant = "v15"
        self.host_swap_mode = os.environ.get('PHONO_NATIVE_HOST_SWAP_MODE', 'overlap')
        if self.host_swap_mode not in ('clone', 'scratch', 'overlap'):
            raise ValueError('PHONO_NATIVE_HOST_SWAP_MODE must be clone, scratch or overlap')
        self.measure_host_swap = os.environ.get('PHONO_NATIVE_MEASURE_HOST_SWAP') == '1'
        self.scratch_bytes = max((param.numel() * param.element_size() for param in self.params.values()), default=0)
        self._host_return_stream = None
        self.inventory = {"engine_count": 1, "bank_names": ["v15", "base", "mix75"], "different_tensors": len(self.params),
                          "cache_policy": "new KV cache per generation", "compatibility": self.compatibility,
                          "host_variant": self.host_variant, "host_swap_mode": self.host_swap_mode,
                          "host_bank_bytes": sum(v.numel() * v.element_size() for v in (self.host_bank or {}).values()),
                          "host_scratch_bytes": self.scratch_bytes if self.host_variant and self.host_swap_mode != 'clone' else 0}

    def select(self, variant):
        """Swap one bank in place, preserving parameter addresses for the resident engine."""
        if variant != self.variant and variant not in self.banks:
            raise ValueError("Unknown model bank")
        changed = variant != self.variant
        swaps = host_swaps = 0
        host_timing = None
        if changed:
            if self.variant == self.host_variant and self.banks[variant] is not self.host_bank:
                # Restore the pinned host placement before exchanging GPU variants.
                previous = next(name for name, values in self.banks.items() if values is self.host_bank)
                host_timing = self._swap(previous)
                swaps += 1
                host_swaps += 1
            host_swaps += int(self.banks[variant] is self.host_bank)
            host_timing = self._swap(variant) or host_timing
            swaps += 1
        return {"variant": variant, "changed": changed, "cache_invalidated": changed,
                "physical_swaps": swaps, "host_swaps": host_swaps, **(host_timing or {})}

    def _swap(self, variant):
        import torch
        values = self.banks[variant]
        host = values is self.host_bank
        timed = host and self.measure_host_swap
        if timed:
            first = torch.cuda.Event(enable_timing=True)
            last = torch.cuda.Event(enable_timing=True)
            first.record()
            first.synchronize()
            started = time.perf_counter()
        with torch.no_grad():
            if host and self.host_swap_mode == 'overlap' and self.params:
                self._swap_host_overlapped(values)
            else:
                scratch = None
                if host and self.host_swap_mode == 'scratch' and self.params:
                    device = next(iter(self.params.values())).device
                    scratch = torch.empty(self.scratch_bytes, device=device, dtype=torch.uint8)
                for name, parameter in self.params.items():
                    if scratch is None:
                        temporary = parameter.detach().clone()
                    else:
                        size = parameter.numel() * parameter.element_size()
                        temporary = scratch[:size].view(parameter.dtype).view(parameter.shape)
                        temporary.copy_(parameter)
                    # Both DMA operations and the next reuse of scratch are ordered on this stream.
                    parameter.copy_(values[name], non_blocking=host)
                    values[name].copy_(temporary, non_blocking=host)
        self.banks[self.variant] = self.banks.pop(variant)
        self.variant = variant
        if timed:
            submit_ms = (time.perf_counter() - started) * 1000
            last.record()
            last.synchronize()
            return {"host_swap_submit_ms": submit_ms, "host_swap_ms": (time.perf_counter() - started) * 1000,
                    "host_swap_cuda_ms": first.elapsed_time(last)}

    def _swap_host_overlapped(self, values):
        """Overlap directions using two slices of one bounded CUDA scratch allocation."""
        import torch
        device = next(iter(self.params.values())).device
        current = torch.cuda.current_stream(device)
        if self._host_return_stream is None:
            self._host_return_stream = torch.cuda.Stream(device=device)
        return_stream = self._host_return_stream
        # Align both slice offsets for reinterpretation as the parameter dtype.
        slot_bytes = self.scratch_bytes // 16 * 8
        if slot_bytes == 0 or any(not weight.is_contiguous() or not weight.is_pinned() or
                                 not self.params[name].is_contiguous() for name, weight in values.items()):
            raise ValueError('Overlapped host swap requires contiguous pinned banks and CUDA parameters')
        scratch = torch.empty(2 * slot_bytes, device=device, dtype=torch.uint8)
        incoming = [torch.cuda.Event(), torch.cuda.Event()]
        outgoing = [torch.cuda.Event(), torch.cuda.Event()]
        chunk = 0
        for name, parameter in self.params.items():
            live = parameter.view(-1)
            stored = values[name].view(-1)
            item_bytes = parameter.element_size()
            items = slot_bytes // item_bytes
            for offset in range(0, live.numel(), items):
                slot = chunk % 2
                if chunk >= 2:
                    current.wait_event(outgoing[slot])
                part = live[offset:offset + items]
                pinned = stored[offset:offset + items]
                first = slot * slot_bytes
                temporary = scratch[first:first + part.numel() * item_bytes].view(parameter.dtype)
                temporary.copy_(part)
                part.copy_(pinned, non_blocking=True)
                incoming[slot].record(current)
                with torch.cuda.stream(return_stream):
                    return_stream.wait_event(incoming[slot])
                    pinned.copy_(temporary, non_blocking=True)
                    outgoing[slot].record(return_stream)
                chunk += 1
        scratch.record_stream(return_stream)
        current.wait_stream(return_stream)


def build_engine(args):
    """Initialize the selected native or built-in vLLM engine after checking the visible GPU identity."""
    import torch
    from asr_windows_native import NativeWindowsASR
    backend = os.environ.get("STREAMINGCOMMAND_ASR_BACKEND", "native")
    requested = os.environ.get("STREAMINGCOMMAND_DEVICE", "cpu")
    device = "cuda:0" if requested.startswith("cuda:") else "cpu"
    expected = os.environ.get("PHONO_ASR_GPU_UUID")
    actual_uuid = None
    if device.startswith("cuda:"):
        actual_uuid = str(torch.cuda.get_device_properties(0).uuid)
        if expected and actual_uuid.lower().removeprefix("gpu-") != expected.lower().removeprefix("gpu-"):
            raise RuntimeError("ASR GPU UUID mismatch")
    torch.set_num_threads(4)
    if backend == "native":
        position_setting = os.environ.get("STREAMINGCOMMAND_ASR_RESTORE_AUDIO_POSITIONS")
        asr = NativeWindowsASR(
            args.model_dir, args.max_new_tokens, args.max_model_len, device=device,
            restore_audio_positions=position_setting == "1",
            switch_audio_positions=position_setting == "english",
        )
        host_variant = (os.environ.get('PHONO_NATIVE_HOST_BANK', 'base')
                        if os.environ.get('STREAMINGCOMMAND_ASR_COMPACT_LORA') == '1' else None)
        if host_variant not in (None, 'base', 'mix75'):
            raise ValueError('PHONO_NATIVE_HOST_BANK must be base or mix75')
        bank = (NativeBanks(asr.model, args.model_dir, args.alternate_model_dir, host_variant=host_variant)
                if args.alternate_model_dir else None)
    elif backend == "vllm-builtin":
        os.environ["VLLM_ENABLE_V1_MULTIPROCESSING"] = "0"
        os.environ["VLLM_USE_FLASHINFER_SAMPLER"] = "0"
        from vllm import LLM, SamplingParams, ModelRegistry
        from transformers import AutoTokenizer
        import asr_modern_weight_bank
        sys.modules["asr_shared_weight_bank"] = asr_modern_weight_bank
        from asr_blended_weight_bank import BlendedEngineController
        if "Qwen3ASRForConditionalGeneration" not in ModelRegistry.get_supported_archs():
            raise RuntimeError("This vLLM wheel has no built-in Qwen3-ASR model")
        tokenizer = AutoTokenizer.from_pretrained(args.model_dir, local_files_only=True)
        template = Path(args.model_dir) / "chat_template.json"
        if template.exists():
            tokenizer.chat_template = json.loads(template.read_text())["chat_template"]
        asr = NativeWindowsASR.__new__(NativeWindowsASR)
        asr.processor = SimpleNamespace(tokenizer=tokenizer, apply_chat_template=tokenizer.apply_chat_template)
        options = dict(dtype="float16", model_impl="vllm", max_model_len=args.max_model_len,
            max_num_seqs=1, tensor_parallel_size=1, distributed_executor_backend="uni",
            gpu_memory_utilization=args.gpu_memory_utilization, enable_prefix_caching=True,
            worker_extension_cls="asr_blended_weight_bank.BlendedWeightBankExtension",
            limit_mm_per_prompt={"audio": 1})
        if args.kv_cache_memory_bytes:
            options["kv_cache_memory_bytes"] = args.kv_cache_memory_bytes
        # Audit and install the same EOS/punctuation protection inside the real engine.
        from asr_boundary_prior_guard import install
        install()
        asr.model = LLM(model=args.model_dir, **options)
        asr.sampling_params = SamplingParams(temperature=0, max_tokens=args.max_new_tokens,
                                            stop_token_ids=[151643, 151645], seed=0)
        bank = BlendedEngineController(asr.model, args.model_dir, args.alternate_model_dir, bank_mode="swap")
    else:
        raise ValueError("Unknown portable backend")
    return asr, bank, backend, actual_uuid


def main(*, engine_builder=None, context_bias=None, final_selection=None):
    """Serve portable ASR load, streaming, final decode, and shutdown operations over JSON lines."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--alternate-model-dir")
    parser.add_argument("--max-new-tokens", type=int, default=96)
    parser.add_argument("--max-model-len", type=int, default=4096)
    parser.add_argument("--gpu-memory-utilization", type=float, default=.35)
    parser.add_argument("--kv-cache-memory-bytes", type=int)
    parser.add_argument("--weight-bank-mode", default="swap")
    args = parser.parse_args()
    # Native libraries can print to fd1; keep the protocol on its own descriptor.
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    def emit(value):
        """Write and flush a worker event to the original protocol descriptor."""
        print(json.dumps(value, ensure_ascii=False), file=protocol, flush=True)
    try:
        import numpy as np
        asr, bank, backend, device_uuid = (engine_builder or build_engine)(args)
        native_finalization = {}
        if backend == 'native':
            native_finalization = {"last_logit_only": bool(getattr(asr.model, "last_logit_only", False)),
                                   "eager_fallback": getattr(asr.model, "eager_decoder", None) is not None,
                                   "bias_graph": bool(getattr(asr.model, "bias_graph", False)),
                                   "bank_lookahead": os.environ.get('PHONO_NATIVE_BANK_LOOKAHEAD') == '1'}
        emit({"ok": True, "event": "ready", "backend": backend,
              "versions": {name: importlib.metadata.version(name) for name in ("torch", "transformers", "numpy")},
              "engine_count": 1, "banks": bank.inventory if bank else None, "device_uuid": device_uuid,
              "audio_position_mode": getattr(asr, "active_audio_positions", None),
              **({"native_finalization": native_finalization} if native_finalization else {})})
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        emit({"ok": False, "event": "startup_error", "error": str(exc)})
        return 1
    from qwen_native_prefix_final_stream_server import temporary_safe_finish_prefix
    from asr_supported_margins_v3 import supported_margin_pcm
    from asr_prompt_echo import prompt_echo

    guard_prompt_echo = os.environ.get("STREAMINGCOMMAND_ASR_PROMPT_ECHO_GUARD") == "1"
    profile_stages = os.environ.get('PHONO_NATIVE_PROFILE_STAGES') == '1'
    bank_lookahead = os.environ.get('PHONO_NATIVE_BANK_LOOKAHEAD') == '1'
    state = None
    segment = None
    state_variant = None
    generations = []
    original = asr.model.generate
    operation = None
    def measured(prompts, sampling_params, use_tqdm=False):
        """Wrap generation and retain timing and text metadata for the current ASR request."""
        started = time.perf_counter()
        results = original(prompts, sampling_params=sampling_params, use_tqdm=use_tqdm)
        for result in results:
            generations.append({"decode_ms": (time.perf_counter() - started) * 1000,
                "generated_texts": [output.text for output in result.outputs],
                "generated_token_ids": [list(output.token_ids) for output in result.outputs],
                "generated_tokens": sum(len(output.token_ids) for output in result.outputs),
                "prompt_tokens": len(getattr(result, "prompt_token_ids", ()) or ()),
                "graph_steps": getattr(result, "graph_steps", 0),
                "num_cached_tokens": getattr(result, "num_cached_tokens", 0), "on_final": operation == "transcribe",
                **({"native_decoder_path": result.native_decoder_path,
                    "logit_bias": bool(getattr(sampling_params, "logit_bias", None)),
                    "compact_lora_active": bool(getattr(bank, "adapter_active", False))}
                   if hasattr(result, "native_decoder_path") else {}),
                **({"native_timing": result.native_timing} if getattr(result, 'native_timing', None) else {})})
        return results
    asr.model.generate = measured
    for line in sys.stdin:
        try:
            received = time.perf_counter() if profile_stages else None
            request = json.loads(line)
            operation = request["op"]
            if operation == "close":
                emit({"ok": True, "op": "close"})
                break
            if operation == 'bank.select':
                variant = request['model_variant']
                if not bank_lookahead or backend != 'native' or bank is None or variant not in ('base', 'v15', 'mix75'):
                    raise ValueError('Native final-bank lookahead is unavailable')
                emit({'ok': True, 'op': operation, 'segment_id': request['segment_id'],
                      'shared_engine': bank.select(variant)})
                continue
            position_mode = request.get("audio_position_mode", "legacy")
            switch_positions = getattr(asr, "audio_position_tables", None) is not None
            if switch_positions:
                asr.select_audio_positions(position_mode)
            variant = request.get("model_variant", "v15")
            select_started = time.perf_counter() if profile_stages else None
            selected = bank.select(variant) if bank else {"variant": "v15"}
            select_ms = (time.perf_counter() - select_started) * 1000 if profile_stages else None
            generations.clear()
            reuse = False
            final_audit = {}
            if operation == "start":
                state = asr.init_streaming_state(context=request.get("context", ""), language=request.get("language"),
                    chunk_size_sec=request.get("chunk_size_sec", .8), unfixed_chunk_num=request.get("unfixed_chunk_num", 2),
                    unfixed_token_num=request.get("unfixed_token_num", 5))
                segment, state_variant = request["segment_id"], variant
                text, language, raw, processed = "", None, "", 0
            elif operation in ("transcribe", "update", "finish"):
                unpack_started = time.perf_counter() if profile_stages else None
                raw_audio = base64.b64decode(request.get("audio_float32_b64", ""), validate=True)
                if len(raw_audio) % 4:
                    raise ValueError("Audio must contain float32 samples")
                audio = np.frombuffer(raw_audio, dtype="<f4").copy()
                if not np.isfinite(audio).all():
                    raise ValueError("Nonfinite audio")
                if profile_stages:
                    final_audit["worker_timing"] = {
                        "bank_select_enqueue_ms": select_ms,
                        "audio_unpack_ms": (time.perf_counter() - unpack_started) * 1000}
                if operation in ("update", "finish"):
                    if state is None or segment != request.get("segment_id") or state_variant != variant:
                        raise ValueError("No compatible streaming state")
                    if operation == "update":
                        asr.streaming_transcribe(audio, state)
                    else:
                        with temporary_safe_finish_prefix(asr.processor.tokenizer, state):
                            asr.finish_streaming_transcribe(state)
                    text, language, raw, processed = state.text, state.language, state._raw_decoded, len(state.audio_accum)
                else:
                    context, bias = (context_bias or fixed_bias)(
                        asr.processor.tokenizer, request.get("context", ""),
                        domain_prior=request.get("domain_prior"), arbitration=request.get("arbitration"))
                    prefix = request.get("previous_asr_text")
                    echo_context = context + " " + prefix if prefix else context
                    original_sampling = asr.sampling_params
                    asr.sampling_params = original_sampling.clone()
                    asr.sampling_params.logit_bias = bias
                    if backend == 'native' and os.environ.get('PHONO_YUE_GRAPH') == 'main':
                        asr.sampling_params.allow_main_graph = True
                    if guard_prompt_echo and request.get("language") == "English" and 0 < len(audio) <= 32000:
                        asr.sampling_params.prompt_echo_context = echo_context
                    try:
                        reuse = bool(position_mode == "legacy" and request.get("reuse_stream_prefix") and state is not None and segment == request.get("segment_id")
                            and state_variant == variant and request.get("context", "") == state.context and request.get("language") == state.force_language)
                        if reuse:
                            pcm = np.rint(audio * 32768).clip(-32768, 32767).astype(np.int16)
                            normalized, _ = supported_margin_pcm(pcm)
                            state.audio_accum = np.zeros(0, np.float32)
                            state.buffer = normalized.astype(np.float32) / 32768
                            rollback = state.unfixed_token_num
                            state.unfixed_token_num = int(request.get("final_prefix_tokens", 5))
                            try:
                                with temporary_safe_finish_prefix(asr.processor.tokenizer, state):
                                    asr.finish_streaming_transcribe(state)
                            finally:
                                state.unfixed_token_num = rollback
                            result = state
                        else:
                            options = {"previous_asr_text": prefix} if prefix is not None else {}
                            result = asr.transcribe((audio, 16000), context=context,
                                                    language=request.get("language"), **options)[0]
                    finally:
                        asr.sampling_params = original_sampling
                    index = 0
                    if final_selection is not None and not reuse:
                        index, selection_audit = final_selection()
                        final_audit.update(selection_audit)
                        if not 1 <= len(generations) <= 2 or not 0 <= index < len(generations):
                            raise AssertionError("Invalid final selection for the recorded ASR generations")
                    elif len(generations) != 1:
                        raise AssertionError("Final ASR must use exactly one generation")
                    text, language = result.text, result.language
                    raw = state._raw_decoded if reuse else "".join(generations[index]["generated_texts"])
                    processed = len(audio)
                    if guard_prompt_echo:
                        evidence = prompt_echo(text, echo_context, processed, request.get("language"))
                        if evidence is not None:
                            final_audit["prompt_echo"] = evidence
                            text = ""
            else:
                raise ValueError("Unknown operation")
            ids = asr.processor.tokenizer.encode(raw)
            if 'worker_timing' in final_audit:
                final_audit['worker_timing']['worker_wall_ms'] = (time.perf_counter() - received) * 1000
            emit({"ok": True, "op": operation, "segment_id": request.get("segment_id"), "text": text,
                  "detected_language": language, "raw_decoded": raw, "audio_processed_samples": processed,
                  "audio_received_samples": processed, "audio_buffered_samples": 0, "generations": list(generations),
                  "shared_engine": selected, "final_stream_state_reused": reuse,
                  **({"audio_position_mode": asr.active_audio_positions}
                     if hasattr(asr, "active_audio_positions") else {}),
                  **final_audit,
                  "next_prefix_tokens": max(0, len(ids) - state.unfixed_token_num)
                  if state and state.chunk_id >= state.unfixed_chunk_num and "prompt_echo" not in final_audit else 0})
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            emit({"ok": False, "error": str(exc)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
