"""Select a guarded Yue decode while reusing the original audio encoder result."""
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import torch
from safetensors.torch import load_file

try:
    from numba import njit
except ImportError:
    def njit(function):
        return function

import asr_windows_native
import portable_worker
import yue_pronunciation as short_word
from asr_supported_margins_v3 import supported_margin_pcm
from command_water import standalone_pool
from yue_recognition_rules import (accept_restored_transcript_review, cost, family, preference,
                                   protects_water_contrast, restored_transcript_review,
                                   short_squeeze, short_water_ambiguity, tokens)

ASSETS = Path(__file__).resolve().parents[1] / 'assets' / 'yue_recognition'
MARKER = '__PHONO_SAME_ENCODER_ARBITRATION__'
DOMAIN_CONTEXT = '內窺鏡操作，逐字轉寫廣東話，保留英文。常用詞：褪後、擠水、洗鏡頭。'
NEUTRAL_SCOPE_CONTEXT = '語境：內窺鏡、鏡頭、scope。'
WATER_CONTRAST_CONTEXT = '內窺鏡操作。擠水、積水、吸水、噴水。'
WATER_COMMAND_CONTEXT = '內窺鏡控制口令，逐字轉寫。擠水、唧水、吸水、噴水、洗鏡頭。'
WATER_TONE_CONTEXT = (
    '内窥镜操作。听清声调后逐字转写：'
    '挤水（jǐ shuǐ）、积水（jī shuǐ）、吸水（xī shuǐ）、喷水（pēn shuǐ）。'
)
TRANSCRIPTION_REVIEW_CONTEXT = '逐字轉寫，保留英粵原話。語音識別術語可能包括 recognition、transcription、rectification。'


def verify_assets(directory=ASSETS, filenames=None):
    expected = json.loads((directory / 'sha256.json').read_text())
    for filename in filenames or expected:
        actual = hashlib.sha256((directory / filename).read_bytes()).hexdigest()
        if actual != expected.get(filename):
            raise RuntimeError(f'Invalid Yue recognition resource: {filename}')


def load_domain_banks(asr, bank, assets=ASSETS):
    """Add the tested LoRA views to the same in-memory ASR engine."""
    spec = json.loads((assets / 'adapter_config.json').read_text())
    weights = load_file(assets / 'adapter_model.safetensors', device='cpu')
    if spec['use_rslora'] or spec['use_dora'] or spec['bias'] != 'none':
        raise ValueError('Unexpected Yue adapter configuration')
    params = dict(asr.model.hf_model.named_parameters())
    left, right = '.lora_A.weight', '.lora_B.weight'
    pairs = sorted(name.removesuffix(left) for name in weights if name.endswith(left))
    scale = spec['lora_alpha'] / spec['r']
    with torch.no_grad():
        deltas = {}
        for name in pairs:
            target = 'thinker.' + name.removeprefix('base_model.model.') + '.weight'
            live = params[target]
            delta = (weights[name + right].float() @ weights[name + left].float()) * scale
            if live.shape != delta.shape or not torch.isfinite(delta).all():
                raise ValueError(f'Invalid Yue adapter projection: {target}')
            if target not in bank.params:
                for values in bank.banks.values():
                    values[target] = live.detach().clone()
                bank.params[target] = live
            deltas[target] = delta
        for variant in ('v15', 'mix75'):
            source = bank.params if variant == bank.variant else bank.banks[variant]
            updated = {name: value.detach().clone() for name, value in source.items()}
            for target, delta in deltas.items():
                value = updated[target]
                value.copy_(value.float() + delta.to(value.device))
            bank.banks['domain-' + variant] = updated
    bank.inventory['bank_names'] = [bank.variant, *bank.banks]
    bank.inventory['adaptation'] = {'projection_count': len(pairs), 'bank_parameters': len(bank.params),
                                    'selected_epoch': 3, 'adapter_merged_at_load': True}


class CompactDomainAdapter:
    """Apply the existing LoRA factors to the same model on the domain route."""

    def __init__(self, asr, bank, weights_path=None, checksum=None, *, assets=ASSETS):
        self.bank = bank
        self.adapter_active = False
        config = weights_path.with_name('adapter_config.json') if weights_path is not None else None
        if config is None or not config.is_file():
            config = assets / 'adapter_config.json'
        spec = json.loads(config.read_text())
        weights = load_file(weights_path or assets / 'adapter_model.safetensors', device='cpu')
        if spec['use_rslora'] or spec['use_dora'] or spec['bias'] != 'none':
            raise ValueError('Unexpected Yue adapter configuration')
        modules = dict(asr.model.hf_model.named_modules())
        down_suffix, up_suffix = '.lora_A.weight', '.lora_B.weight'
        pairs = sorted(key.removesuffix(down_suffix) for key in weights if key.endswith(down_suffix))
        bytes_loaded = 0
        scale = spec['lora_alpha'] / spec['r']
        for prefix in pairs:
            module = modules['thinker.' + prefix.removeprefix('base_model.model.')]
            down = weights[prefix + down_suffix].to(module.weight)
            up = weights[prefix + up_suffix].to(module.weight)
            if down.shape != (spec['r'], module.in_features) or up.shape != (module.out_features, spec['r']):
                raise ValueError(f'Invalid Yue LoRA projection: {prefix}')
            module.register_forward_hook(self._projection(down, up, scale))
            bytes_loaded += down.nbytes + up.nbytes
        self.inventory = bank.inventory
        self.inventory['adaptation'] = {
            'projection_count': len(pairs), 'lora_bytes': bytes_loaded,
            'adapter_merged_at_load': False, 'dense_domain_banks': 0,
        }
        if weights_path is None:
            self.inventory['adaptation']['selected_epoch'] = 3
        else:
            self.inventory['adaptation'].update(lora_weights=str(weights_path), lora_sha256=checksum)
        self.inventory['inactive_bank_bytes'] = sum(
            t.nbytes for values in bank.banks.values() for t in values.values() if t.device.type == 'cuda')
        self.inventory['host_reference_bytes'] = sum(
            t.nbytes for values in bank.banks.values() for t in values.values() if t.device.type == 'cpu')

    def _projection(self, down, up, scale):
        def apply(module, args, output):
            if self.adapter_active:
                hidden = torch.nn.functional.linear(args[0], down)
                return output + torch.nn.functional.linear(hidden, up) * scale
            return output
        return apply

    @property
    def variant(self):
        return ('domain-' if self.adapter_active else '') + self.bank.variant

    def select(self, variant):
        active = variant.startswith('domain-')
        base = variant.removeprefix('domain-')
        if active and base not in ('v15', 'mix75'):
            raise ValueError('Unknown domain model bank')
        changed = variant != self.variant
        selection = self.bank.select(base)
        self.adapter_active = active
        return {**selection, 'variant': variant, 'changed': changed, 'cache_invalidated': changed}


CHECKS = ('擠水', '褪後', '洗洗鏡頭', 'put scope', '停')
STATE = {}


@njit
def dtw(costs, local):
    n, m = costs.shape
    matrix = np.full((n + 1, m + 1), np.inf, dtype=np.float32)
    matrix[0, 0] = 0
    if local:
        matrix[0, :m] = 0
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            matrix[i, j] = costs[i - 1, j - 1] + min(
                matrix[i - 1, j - 1], matrix[i - 1, j] + .10, matrix[i, j - 1] + .10)
    return (matrix[n, 1:].min() / n) if local else matrix[n, m] / max(n, m)


class Anchors:
    def __init__(self, path, device):
        targets, normalized = [], []
        cursor = 0
        with np.load(path, allow_pickle=False) as archive:
            for key in archive.files:
                panel = archive[key].astype(np.float32)
                targets.append((key.split('_')[1], cursor, cursor + len(panel)))
                normalized.append(short_word.unit(panel))
                cursor += len(panel)
        self.targets = targets
        self.matrix = torch.from_numpy(np.concatenate(normalized, axis=0)).to(device, dtype=torch.float32).T.contiguous()

    def nearest(self, panel, audio):
        a, b = short_word.voiced_bounds(audio)
        step = len(panel) / len(audio)
        a, b = round(a * step), round(b * step)
        view = torch.nn.functional.normalize(panel[a:max(a + 1, b)].float(), dim=1)
        n = len(view)
        if not n:
            return {'neighbors': {}, 'subsequence_neighbors': {}}
        costs = (1 - view @ self.matrix).clamp_min_(0).cpu().numpy()
        complete, local = {}, {}
        for name, start, end in self.targets:
            m = end - start
            if n > 3.5 * m or m > 2.2 * n:
                continue
            distance = costs[:, start:end]
            value = dtw(distance, False)
            complete[name] = min(complete.get(name, 2.), value)
            if n >= m:
                local[name] = min(local.get(name, 2.), dtw(distance.T, True))
        return {'neighbors': {key: [{'distance': float(value)}] for key, value in complete.items()},
                'subsequence_neighbors': {key: [{'subsequence': float(value)}] for key, value in local.items()}}


def fixed_bias(tokenizer, context, *, domain_prior=None, arbitration=None):
    if arbitration is not None:
        STATE['incoming'] = arbitration
        return portable_worker.fixed_bias(tokenizer, context, domain_prior=domain_prior)
    if not context.startswith(MARKER):
        return portable_worker.fixed_bias(tokenizer, context, domain_prior=domain_prior)
    config = json.loads(context[len(MARKER):])
    STATE['incoming'] = config
    return portable_worker.fixed_bias(tokenizer, config['baseline_context'])


def final_selection():
    return STATE.pop('selection', (0, {}))


def early_family(middle, projected, audio_frames):
    stop_m = cost(middle, 'stop')
    stop_p = cost(projected, 'stop')
    stop_competitor = min(cost(projected, group) for group in ('water', 'wash', 'mixed', 'retract', 'negative'))
    if audio_frames <= 8 and stop_m <= .31 and stop_p <= .27 and stop_competitor - stop_p >= .065:
        return 'stop'
    if min(cost(projected, 'stop'), cost(projected, 'stop', 'local')) <= .31:
        return None
    neg_middle = min(cost(middle, group) for group in ('stop', 'negative'))
    neg_final = min(cost(projected, group) for group in ('stop', 'negative'))
    neg_local = min(cost(projected, group, 'local') for group in ('stop', 'negative'))
    water_middle = cost(middle, 'water')
    water_final = cost(projected, 'water')
    if (5 <= audio_frames <= 10 and water_middle <= .31 and water_final <= .26
            and neg_middle - water_middle >= .008 and neg_final - water_final >= .008):
        return 'water'
    local_water = cost(projected, 'water', 'local')
    mid_local = cost(middle, 'water', 'local')
    local_mid_competitor = min(cost(middle, group, 'local') for group in ('stop', 'negative'))
    if (10 <= audio_frames <= 20 and local_water <= .265 and neg_local - local_water >= .035
            and mid_local <= .42 and local_mid_competitor > mid_local):
        return 'water'
    local_retract = cost(projected, 'retract', 'local')
    if local_retract <= .19 and neg_local - local_retract >= .085:
        return 'retract'
    wash = cost(projected, 'wash')
    if wash <= .37 and neg_final - wash >= .04 and neg_middle - cost(middle, 'wash') >= -.015:
        return 'wash'
    return None


def build_engine(args):
    compact_adapter = os.environ.get('STREAMINGCOMMAND_ASR_COMPACT_LORA') == '1'
    weights = os.environ.get('STREAMINGCOMMAND_ASR_LORA_WEIGHTS') if compact_adapter else None
    weights_path = Path(weights) if weights else None
    checksum = os.environ.get('STREAMINGCOMMAND_ASR_LORA_SHA256')
    if weights_path is not None and hashlib.sha256(weights_path.read_bytes()).hexdigest() != checksum:
        raise ValueError(f'ASR LoRA checksum mismatch: {weights_path}')
    restored_profile = os.environ.get('STREAMINGCOMMAND_YUE_RESTORED_PROTOTYPES') == '1'
    configured_assets = os.environ.get('STREAMINGCOMMAND_ASR_YUE_ASSETS')
    prototypes = Path(configured_assets) if configured_assets else (
        ASSETS.with_name('yue_recognition_restored') if restored_profile else ASSETS)
    verify_assets(prototypes, ('mid_tower_short_prototypes.npz', 'projected_short_prototypes.npz'))
    legacy_assets = prototypes if (prototypes / 'adapter_model.safetensors').is_file() else ASSETS
    if weights_path is None:
        verify_assets(legacy_assets, ('adapter_config.json', 'adapter_model.safetensors'))
    asr, bank, backend, uuid = portable_worker.build_engine(args)
    if backend != 'native' or bank is None:
        raise RuntimeError('Yue recognition requires the native ASR backend with its reference bank')
    if compact_adapter:
        bank = CompactDomainAdapter(asr, bank, weights_path, checksum, assets=legacy_assets)
    else:
        load_domain_banks(asr, bank, legacy_assets)
    device = asr.model.hf_model.device
    mid = Anchors(prototypes / 'mid_tower_short_prototypes.npz', device)
    end = Anchors(prototypes / 'projected_short_prototypes.npz', device)
    short_word.STATE['prototypes'] = short_word.load_prototypes(prototypes / 'mid_tower_short_prototypes.npz')
    warm = np.zeros((5, 9), np.float32)
    for local in (False, True):
        for layout in (warm, warm.T, warm[:, :6], warm[:, :6].T):
            dtw(layout, local)

    thinker = asr.model.hf_model.thinker
    tower = thinker.audio_tower
    original_features = thinker.get_audio_features

    def capture(module, args, output):
        if STATE.get('measuring'):
            STATE['mid'] = output[0] if isinstance(output, (list, tuple)) else output
    tower.layers[len(tower.layers) // 2].register_forward_hook(capture)

    def features(*args, **kwargs):
        if STATE.get('reusing'):
            if torch.is_tensor(STATE.get('final')):
                STATE['reuse_count'] += 1
                return STATE['final']
            raise RuntimeError('ASR attempted to reuse absent audio features')
        value = original_features(*args, **kwargs)
        if STATE.get('measuring') or STATE.get('measure_audio_only'):
            STATE['final'] = value
            STATE['encoder_count'] = STATE.get('encoder_count', 0) + 1
        return value
    thinker.get_audio_features = features

    acceleration = None
    graph_mode = os.environ.get('PHONO_YUE_GRAPH', '1')
    if device.type == 'cuda' and graph_mode in ('1', 'main'):
        from asr_cuda_graph import GreedyAccelerator
        bias_graph = asr.model.last_logit_only and os.environ.get('PHONO_NATIVE_BIAS_GRAPH') == '1'
        acceleration = GreedyAccelerator(asr.model.hf_model, last_logit_only=asr.model.last_logit_only,
                                         bias_graph=bias_graph)
        acceleration.warmup()
        native_generate = asr.model.generate

        def generate(prompts, sampling_params, use_tqdm=False):
            main_decode = graph_mode == 'main' and getattr(sampling_params, 'allow_main_graph', False)
            can_accelerate = ((main_decode or STATE.get('measuring') or STATE.get('reusing'))
                              and (not sampling_params.logit_bias or bias_graph))
            # The graph was captured with the LoRA disabled.
            if compact_adapter and bank.adapter_active:
                can_accelerate = False
            asr.model.accelerator = acceleration if can_accelerate else None
            try:
                return native_generate(prompts, sampling_params, use_tqdm)
            finally:
                asr.model.accelerator = None

        asr.model.generate = generate
        asr.model.bias_graph = bias_graph
        bank.inventory['decode_graph'] = {'capacity': acceleration.capacity,
                                          'warmup_seconds': acceleration.warmup_seconds, 'mode': graph_mode}

    baseline_transcribe = asr.transcribe

    def review_water(original, audio, language, kwargs, command_pool=False, context=None):
        if STATE.get('encoder_count') != 1:
            raise RuntimeError('Short water-word review requires one audio encoder result')
        STATE.update(reusing=True, reuse_count=0)
        prompt = context or (WATER_COMMAND_CONTEXT if command_pool else WATER_CONTRAST_CONTEXT)
        if weights_path is not None:
            incoming_variant = bank.variant
            bank.select('domain-' + incoming_variant)
            try:
                alternative = baseline_transcribe(audio, context=prompt, language=language, **kwargs)
            finally:
                bank.select(incoming_variant)
        else:
            alternative = baseline_transcribe(audio, context=prompt, language=language, **kwargs)
        if STATE['reuse_count'] != 1:
            raise RuntimeError('Short water-word review did not reuse one audio encoder result')
        text = alternative[0].text
        index = int(short_squeeze(text) or (command_pool and tokens(text) == ['唧', '水']))
        STATE['selection'] = (index, {'final_arbitration': {
            'selected_generation_index': index, 'ran_alternative': True,
            'encoder_count': 1, 'encoder_reused': True, 'early_route': None,
            'baseline_text': original[0].text, 'alternative_text': text,
            'water_contrast': 'command-water-review' if command_pool else 'short-water-review',
        }})
        if weights_path is not None:
            STATE['selection'][1]['final_arbitration']['compact_lora_used'] = True
        return alternative if index else original

    def contrast_water(audio, context, language, kwargs, config):
        STATE['measure_audio_only'] = True
        command_water = config.get('water_command', False)
        try:
            original = baseline_transcribe(audio, context=context, language=language, **kwargs)
            text = original[0].text
            words = tokens(text)
            restored = config.get('restored_positions')
            added_ambiguity = restored and (words in (['脊', '髓'], ['汲', '水'])
                                            or weights_path is not None and words == ['肌', '髓'])
            if (not short_water_ambiguity(text) and not added_ambiguity
                    or (command_water and words == ['吸', '水'])):
                return original
            pool = standalone_pool(text)
            if restored and (pool or added_ambiguity):
                prompt = WATER_TONE_CONTEXT
                if pool and config.get('water_was_auto'):
                    prompt = WATER_CONTRAST_CONTEXT
                return review_water(original, audio, None if pool else language or 'Chinese',
                                    kwargs, command_pool=True, context=prompt)
            return review_water(original, audio, language or 'Chinese', kwargs, command_pool=command_water and pool)
        finally:
            for key in ('measure_audio_only', 'reusing', 'final', 'encoder_count', 'reuse_count'):
                STATE.pop(key, None)

    def restored_baseline(audio, context, language, kwargs):
        STATE['measure_audio_only'] = True
        try:
            original = baseline_transcribe(audio, context=context, language=language, **kwargs)
            text = original[0].text
            kind = restored_transcript_review(text, len(audio[0]))
            if kind is None:
                return original
            if STATE.get('encoder_count') != 1:
                raise RuntimeError('Transcript review requires one audio encoder result')
            STATE.update(reusing=True, reuse_count=0)
            prompt, forced = ('', 'English') if kind == 'english-direction' else (
                TRANSCRIPTION_REVIEW_CONTEXT, 'Cantonese')
            alternative = baseline_transcribe(audio, context=prompt, language=forced, **kwargs)
            if STATE['reuse_count'] != 1:
                raise RuntimeError('Transcript review did not reuse one audio encoder result')
            better = int(accept_restored_transcript_review(kind, text, alternative[0].text))
            STATE['selection'] = (better, {'final_arbitration': {
                'selected_generation_index': better, 'ran_alternative': True, 'encoder_count': 1,
                'encoder_reused': True, 'early_route': None, 'baseline_text': text,
                'alternative_text': alternative[0].text, 'transcript_review': kind,
            }})
            return alternative if better else original
        finally:
            for key in ('measure_audio_only', 'reusing', 'final', 'encoder_count', 'reuse_count'):
                STATE.pop(key, None)

    def transcribe(audio, context='', language=None, **kwargs):
        config = STATE.pop('incoming', None)
        if not config:
            if (restored_profile and not kwargs.get('previous_asr_text')
                    and not context.startswith('__PHONO_ACOUSTIC_PREFIX__')):
                return restored_baseline(audio, context, language, kwargs)
            return baseline_transcribe(audio, context=context, language=language, **kwargs)
        if config.get('water_only'):
            return contrast_water(audio, context, language, kwargs, config)
        STATE['measuring'] = True
        variant = bank.variant
        prior_graph_calls = acceleration.calls if acceleration else 0
        choice = 0
        extra = None
        try:
            pcm = np.rint(audio[0] * 32768).clip(-32768, 32767).astype(np.int16)
            normalized, _ = supported_margin_pcm(pcm)
            wav = normalized.astype(np.float32) / 32768
            direct = None
            original = None
            if config.get('early'):
                wave_features = asr.processor.feature_extractor([wav], padding=True, return_tensors='pt',
                                                               sampling_rate=16000)
                device = asr.model.hf_model.device
                dtype = asr.model.hf_model.dtype
                with torch.inference_mode():
                    features(wave_features['input_features'].to(device=device, dtype=dtype),
                             feature_attention_mask=wave_features['attention_mask'].to(device))
                STATE['measuring'] = False
                STATE['reusing'] = True
                STATE['reuse_count'] = 0
            else:
                original = baseline_transcribe(audio, context=context, language=language, **kwargs)
            if STATE.get('encoder_count') != 1 or 'mid' not in STATE:
                raise RuntimeError('An expected ASR audio encoder call did not occur')
            middle = mid.nearest(STATE['mid'].squeeze(0), wav)
            projected = end.nearest(STATE['final'].squeeze(0), wav)
            if config.get('early'):
                left, right = short_word.voiced_bounds(wav)
                direct = early_family(middle, projected, round((right - left) * len(STATE['final']) / len(wav)))
                if config['weak_short'] and direct != 'stop':
                    direct = None
            verify_water = config.get('protect_water_contrasts')
            water_was_direct = verify_water and direct == 'water'
            if water_was_direct:
                direct = None
            if original is None and direct is None:
                original = baseline_transcribe(audio, context=context, language=language, **kwargs)
            protected = bool(verify_water and original and protects_water_contrast(original[0].text))
            restored = config.get('restored_positions', False)
            alternatives = []
            if original and (not config.get('early') or family(original[0].text) is None):
                alternatives = [probe for probe in CHECKS if not (protected and family(probe) == 'water')
                                and preference(original[0].text, probe, middle, projected,
                                               restored_positions=restored)]
            if alternatives or direct:
                STATE['measuring'] = False
                STATE['reusing'] = True
                STATE['reuse_count'] = 0
                fallback_short = config['weak_short'] or direct == 'stop'
                prompt = NEUTRAL_SCOPE_CONTEXT if fallback_short else DOMAIN_CONTEXT
                forced = 'Cantonese' if fallback_short else None
                previous_sampling = asr.sampling_params
                if config['short'] and not fallback_short:
                    prior = short_word.pronunciation_bias(asr.processor.tokenizer, config['trace'])
                    short_word.STATE.update(encoded=STATE['mid'], wav=wav)
                else:
                    prior = None
                asr.sampling_params = previous_sampling.clone()
                asr.sampling_params.logit_bias = prior
                try:
                    bank.select('domain-' + variant)
                    extra = baseline_transcribe(audio, context=prompt, language=forced, **kwargs)
                    if STATE['reuse_count'] != 1:
                        raise RuntimeError('The alternative did not reuse exactly one encoder result')
                finally:
                    bank.select(variant)
                    asr.sampling_params = previous_sampling
                if direct is None:
                    choice = int(not (protected and family(extra[0].text) == 'water')
                                 and preference(original[0].text, extra[0].text, middle, projected,
                                                restored_positions=restored))
            audit = {'selected_generation_index': choice, 'ran_alternative': bool(extra and original),
                     'encoder_count': STATE['encoder_count'], 'encoder_reused': bool(STATE.get('reuse_count')),
                     'graph_decodes': acceleration.calls - prior_graph_calls if acceleration else 0,
                     'early_route': direct, 'baseline_text': original[0].text if original else None,
                     'alternative_text': extra[0].text if extra else None,
                     'water_acoustic_distances': {
                         'middle': cost(middle, 'water', 'local'),
                         'middle_competitor': min(cost(middle, group, 'local') for group in ('stop', 'negative')),
                         'projected': cost(projected, 'water', 'local'),
                         'projected_competitor': min(cost(projected, group, 'local') for group in ('stop', 'negative')),
                     }}
            if verify_water:
                audit.update(water_contrast_protected=protected, water_direct_required_baseline=water_was_direct)
            STATE['selection'] = (choice, {'final_arbitration': audit})
            return extra if choice or direct else original
        finally:
            short_word.STATE.pop('encoded', None)
            short_word.STATE.pop('wav', None)
            for key in ('measuring', 'reusing', 'mid', 'final', 'encoder_count', 'reuse_count'):
                STATE.pop(key, None)
    asr.transcribe = transcribe
    return asr, bank, backend, uuid

if __name__ == '__main__':
    asr_windows_native.NativePrior = short_word.ShortPronunciationPrior
    raise SystemExit(portable_worker.main(
        engine_builder=build_engine, context_bias=fixed_bias, final_selection=final_selection))
