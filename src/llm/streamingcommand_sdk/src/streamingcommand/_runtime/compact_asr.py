"""V25 component wiring for one native ASR worker and its causal audio policy."""
import asyncio
from copy import copy
from dataclasses import replace
import os

from .acoustic_continuity import CausalContinuity
from .acoustic_speech import AcousticSpeechEvidence
from .acoustic_vad import DEFAULT_GATE_CONFIG
from .asr_backend import NativeASR
from .asr_profiles import ASR_PROFILE_VERSIONS, COMPACT_LORA_PROFILE
from .asr_yue_recognition import compact_request_policy
from .continuity_asr import decode_with_continuity
from .endpoint_mixed_pause import MIXED_PAUSE_LIMIT_MS
from .paths import model_path, worker_path
from .pooled_acoustic_language import PooledAcousticLanguageHint
from .temporal_asr import acoustic_language_for_window, condition_final_hint, final_language_hint
from .temporal_language import TemporalLanguage
from .temporal_stream_asr import decode_short_partial


class CompactASR(NativeASR):
    first_partial_ms = 800
    default_endpoint_ms = 240
    partial_compute_rest_fraction = 0
    final_strategy = 'single_pass_acoustic_duration_model_with_bounded_real_audio_prefix'
    allow_language_rescore = False
    vad_gate_config = replace(DEFAULT_GATE_CONFIG, absolute_floor_dbfs=-55, passthrough_before_calibration=False)
    prefetch_acoustic_language = True
    preserve_acoustic_native_prefix = True
    refresh_acoustic_language_on_new_voice = True
    long_final_prefix_tokens = 22
    allow_recent_english_hint = False
    language_rolling_samples = 80000
    parallel_language_queries = True
    final_request_policy = staticmethod(compact_request_policy)
    acoustic_language_for_window = acoustic_language_for_window
    decode_partial = decode_short_partial

    def __init__(self, *, device):
        super().__init__(device=device, model_dir=model_path("asr"), alternate_model_dir=model_path("asr-base"),
                         worker=worker_path("yue_recognition_worker.py"), cantonese_final_language=None,
                         gpu_memory_utilization=.24, kv_cache_memory_bytes=512 * 2**20, weight_bank_mode='swap',
                         worker_environment={
                             'PHONO_ASR_BLEND_FRACTIONS': '[0.75]',
                             'STREAMINGCOMMAND_ASR_RESTORE_AUDIO_POSITIONS': '1',
                             'STREAMINGCOMMAND_YUE_RESTORED_PROTOTYPES': '1',
                             'STREAMINGCOMMAND_ASR_COMPACT_LORA': '1',
                         })
        self._readiness_lock = asyncio.Lock()
        self.prefetch_final_bank = os.environ.get('PHONO_NATIVE_BANK_LOOKAHEAD') == '1'
        self._known_bank = None
        self.final_prefix_tokens = 5
        self._acoustic_language = PooledAcousticLanguageHint('cpu', condition_english=True,
            int8=True, feature_dither=0.0, workers=2, cache_size=64)
        self._speech_evidence = AcousticSpeechEvidence()
        self._temporal_language = TemporalLanguage()
        self._continuity = CausalContinuity(self, count=2, minimum_active_span_ms=200, attach=False)
        self._continuity.original_request = self._request_worker
        self._continuity.original_classifier = self._acoustic_language.classify
        self._continuity.maximum_previous_samples = 6 * 16000
        self._continuity.minimum_history_agreement = 2
        self._continuity.allow_weak_english = False
        self._continuity.reject_short_repetitions = True
        self._continuity.require_long_history_repetition = True
        self._continuity.fresh_short_transcribe = True
        self.status.update(
            asr_profile=COMPACT_LORA_PROFILE, profile_version=ASR_PROFILE_VERSIONS[COMPACT_LORA_PROFILE],
            worker=str(self.worker), asr_engine_count=1, memory_policy='single_engine_and_compact_domain_lora',
            kv_cache_memory_bytes=self.kv_cache_memory_bytes, max_model_len=self.max_model_len,
            weight_bank_mode=self.weight_bank_mode, quantization=None,
            first_partial_ms=self.first_partial_ms, default_endpoint_ms=self.default_endpoint_ms,
            partial_compute_rest_fraction=self.partial_compute_rest_fraction, final_strategy=self.final_strategy,
            final_language_policy='single_Qwen_pass_with_full_audio_acoustic_language_hint',
            final_audio_policy=dict(name='supported-margins-v3', minimum_existing_outer_quiet_ms=150,
                maximum_extension_ms=170, hop_tolerance_ms=10, canonical_leading_ms=160,
                canonical_trailing_ms=160, threshold_dbfs=-75, unsupported_margins='preserve_raw_pcm'),
            acoustic_language_helper=dict(model='SenseVoiceSmall', device='cpu', linear_dtype='dynamic_int8',
                minimum_language_probability=.95, conditioning='confident_English_or_Chinese_unless_matching_native_prefix_available',
                purpose='language_query_position_only', helper_words_used=False,
                model_dir=str(self._acoustic_language.model_dir), feature_dither=0.0,
                frontend_policy='deterministic_inference_no_random_dither',
                cpu_workers=2, threads_per_worker=2, exact_pcm_cache_entries=64,
                pair_queries='parallel_same_audio_and_same_model'),
            acoustic_speech_helper=dict(model='SileroVAD_ONNX', device='cpu', model_dir=str(self._speech_evidence.model_dir),
                threshold=.5, threads=1, purpose='language_conditioning_only_not_audio_rejection',
                short_audio_max_ms=2000, extra_audio_wait_ms=0),
            continuity_model_dir=str(self.alternate_model_dir), continuity_device=self.device,
            minimum_active_span_ms=200, maximum_current_audio_ms=2000, maximum_context_audio_ms=6000,
            maximum_previous_utterances=2, decoder_passes_per_final=1, gpu_memory_utilization_per_worker=.24,
            long_final_prefix_tokens=self.long_final_prefix_tokens, refresh_acoustic_language_on_new_voice=True,
            model_selection='acoustic_span_and_language_only_no_keyword_matching', maximum_previous_audio_ms=6000,
            minimum_previous_agreement=2, language_rolling_window_ms=5000, maximum_recent_english_gap_ms=1500,
            language_policy='current_and_causal_recent_acoustic_evidence',
            history_policy='two_actual_matching_hypotheses_before_prefix_reuse',
            short_partial_strategy='one_causal_snapshot_decode_without_committing_history',
            short_repeated_history_allowed=False, long_previous_must_contain_whole_phrase_repetition=True,
            short_final_prefix_policy='fresh_single_pass_no_current_sdk_body_prefix',
            short_partial_requires_agreed_english_history=True, other_partial_strategy='retained_native_incremental_decode',
            experimental_codeswitch_profile='fusion75', codeswitch_acceptance='exposed_regression_validated_v12_deployed_20261115',
            experimental_interpolation=True, original_checkpoint_files_modified=False, boundary_prior_guard=True,
            endpoint_lookahead_ms=60, endpoint_commit_policy='yue_observed_continuation_380ms',
            endpoint_continuation_gap_ms=380, mixed_pause_limit_ms=MIXED_PAUSE_LIMIT_MS,
            endpoint_closure_veto=True, mixed_pause_pending_evidence=True, yue_recognition=True,
            audio_position_policy='restored_globally')

    async def start(self):
        async with self._readiness_lock:
            if self.status.get('ready') and self._acoustic_language.is_loaded and self._speech_evidence.is_loaded:
                return self.status['worker_ready']
            try:
                self._acoustic_language.logs_dir = self.logs_dir
                if getattr(self, 'parallel_start', False):
                    from .startup import start_together
                    ready, _, _ = await start_together(
                        super().start(), self._acoustic_language.start(), self._speech_evidence.start())
                else:
                    ready = await super().start()
                    self._phase('warming')
                    await self._acoustic_language.start()
                    await self._speech_evidence.start()
                self._phase('ready')
                return ready
            except BaseException:
                await self.close()
                raise

    async def close(self):
        try:
            await self._speech_evidence.close()
        finally:
            try:
                await super().close()
            finally:
                try:
                    await self._acoustic_language.close()
                finally:
                    self._continuity.reset()

    def begin_audio_session(self):
        self._continuity.reset()
        self._temporal_language = TemporalLanguage()
        self._acoustic_language.clear_cache()

    def observe_audio(self, raw):
        self._continuity.observe(raw)

    async def acoustic_language_for_final(self, raw):
        return await self._acoustic_language.classify(raw)

    def try_cpu_preview(self, pcm):
        return self._acoustic_language.try_preview(pcm)

    def streaming_speech_vad(self, threshold, *, base_vad=None):
        return self._speech_evidence.stream(threshold, base_vad=base_vad)

    def predict_final_bank(self, pcm, start_sample, end_sample, hint, *, policy=None, context=None):
        """Estimate the bank without mutating the final's temporal language state."""
        state = copy(self._temporal_language if policy is None else policy)
        hint = condition_final_hint(state, pcm, start_sample, end_sample, hint)
        language = hint.get('requested_language')
        route = self.final_request_policy(pcm=pcm, acoustic_hint=hint, language=language,
                                         context=self.context if context is None else context)
        if route:
            language = route['language']
        if language == 'English' and self._continuity.current_eligible(pcm):
            return 'base'
        return route.get('model_variant', 'v15') if route else 'v15'

    async def preselect_final_bank(self, variant, segment_id):
        """Use the idle, serialized worker protocol for a weight-only request."""
        if variant == self._known_bank or self._request_lock.locked():
            return None
        result = await super().request('bank.select', model_variant=variant, segment_id=segment_id)
        self._known_bank = result['shared_engine']['variant']
        return result

    async def request(self, op, **request):
        return await self._continuity.request(op, **request)

    async def _request_worker(self, op, **request):
        """Select the existing base weights by request on the same owned worker."""
        if op != 'transcribe':
            return await super().request(op, **request)
        job = self._continuity.job
        short_english = (job is not None and request.get('language') == 'English'
                         and self._continuity.current_eligible(job.pcm))
        if short_english or request.get('previous_asr_text'):
            request.update(model_variant='base', reuse_stream_prefix=False)
        else:
            request.setdefault('reuse_stream_prefix', True)
            request['final_prefix_tokens'] = self.final_prefix_tokens
        response = await super().request(op, **request)
        variant = (response.get('shared_engine') or {}).get('variant', '')
        self._known_bank = variant
        if variant.startswith('mix'):
            response.update(selected_model_dir='runtime_FP16_interpolation_' + variant,
                            experimental_interpolated_bank=variant)
        else:
            response['selected_model_dir'] = str(self.alternate_model_dir if variant == 'base' else self.model_dir)
        return response

    async def decode_final(self, segment_id, pcm, *, start_sample, end_sample, prefetched_acoustic_hint=None, **kwargs):
        hint = await final_language_hint(self, pcm, start_sample=start_sample, end_sample=end_sample,
                                         prefetched_acoustic_hint=prefetched_acoustic_hint)
        return await decode_with_continuity(self, segment_id, pcm, start_sample=start_sample, end_sample=end_sample,
                                            prefetched_acoustic_hint=hint, **kwargs)
