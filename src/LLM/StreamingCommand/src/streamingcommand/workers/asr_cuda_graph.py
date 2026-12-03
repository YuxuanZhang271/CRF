"""Portable PyTorch CUDA-graph decoder for legacy Qwen3-ASR.

No vLLM/Triton/compiler/quantization. Audio frontend/encoder and prefill stay
unchanged. Only batch-one greedy token steps are captured. A fresh prefill is
copied for every request, including after model weight-bank switches.
"""
import time
import threading
import torch


class DecodeGraph:
    def __init__(self, thinker, capacity, *, expose_logits=False):
        """Allocate fixed decode buffers and capture one token step against the static KV cache."""
        from transformers.cache_utils import StaticCache
        self.thinker=thinker;self.capacity=capacity
        self.expose_logits = expose_logits
        device=next(thinker.parameters()).device
        self.cache=StaticCache(config=thinker.model.config,max_cache_len=capacity)
        self.token=torch.zeros((1,1),dtype=torch.long,device=device)
        self.position=torch.zeros((1,),dtype=torch.long,device=device)
        self.delta=torch.zeros((1,1),dtype=torch.long,device=device)
        self.columns=torch.arange(capacity,device=device)
        self.graph=torch.cuda.CUDAGraph()
        stream=torch.cuda.Stream(device=device);stream.wait_stream(torch.cuda.current_stream(device))
        with torch.cuda.stream(stream),torch.inference_mode():
            for _ in range(3):self._step()
        torch.cuda.current_stream(device).wait_stream(stream)
        with torch.inference_mode(),torch.cuda.graph(self.graph):self._step()
        torch.cuda.synchronize(device)

    def _step(self):
        """Decode one buffered token and write the next-token prediction into persistent storage."""
        # Explicit mask avoids data-dependent mask construction and prevents
        # reading stale values outside this request's valid prefix.
        dtype=next(self.thinker.parameters()).dtype
        mask=torch.where(self.columns<=self.position,0.,torch.finfo(dtype).min).to(dtype)[None,None,None,:]
        positions=(self.position+self.delta).reshape(1,1,1).expand(3,1,1)
        output=self.thinker.model(input_ids=self.token,attention_mask=mask,
            position_ids=positions,past_key_values=self.cache,use_cache=True,
            cache_position=self.position)
        logits = self.thinker.lm_head(output.last_hidden_state)
        if self.expose_logits:
            self.logits = logits[:, -1]
        self.token.copy_(logits.argmax(-1))
        self.position.add_(1)

    @torch.inference_mode()
    def begin(self,prefill,first_token,delta):
        """Initialize static graph state from the current prefill cache, first token, and RoPE delta."""
        length=prefill.get_seq_length()
        if length>=self.capacity:raise ValueError('Static decoder capacity exceeded')
        for target,source in zip(self.cache.layers,prefill.layers):
            target.keys[:,:,:length].copy_(source.keys)
            target.values[:,:,:length].copy_(source.values)
            # Recent StaticLayer versions index writes through their own
            # counter instead of the model's cache_position.
            cache_length = getattr(target, 'cumulative_length', None)
            if torch.is_tensor(cache_length):
                cache_length.fill_(length)
        self.token.copy_(first_token.reshape(1,1));self.position.fill_(length)
        self.delta.copy_(delta)

    def step(self):
        """Replay one decode step and return its persistent token buffer."""
        self.graph.replay()
        return self.token


class GreedyAccelerator:
    def __init__(self, model, mode='graph', capacity=1024, *, last_logit_only=False, bias_graph=False):
        """Store the thinker model, decoding mode, and static cache capacity."""
        if mode not in ('greedy','graph'):raise ValueError(mode)
        self.model=model;self.mode=mode;self.capacity=capacity;self.graph=None
        self.last_logit_only = last_logit_only
        self.bias_graph = bias_graph
        self.warmup_seconds=0.;self.calls=0;self.fallbacks=0;self.last_timing={}
        self._lock=threading.RLock()

    @torch.inference_mode()
    def warmup(self):
        """Capture a fixed-capacity token decode graph once when graph mode is enabled."""
        if self.mode=='graph' and self.graph is None:
            started=time.perf_counter()
            self.graph=DecodeGraph(self.model.thinker,self.capacity,expose_logits=self.bias_graph)
            self.warmup_seconds=time.perf_counter()-started

    @torch.inference_mode()
    def generate(self,inputs,max_new_tokens, *, stop=None, logits_processor=None):
        """Run request generation in inference mode using the configured decoding path."""
        with self._lock:
            return self._generate(inputs, max_new_tokens, stop, logits_processor)

    def _generate(self, inputs, max_new_tokens, stop=None, logits_processor=None):
        """Prefill the multimodal input, then decode tokens until the configured stop or capacity
        condition.
        """
        if max_new_tokens<1:raise ValueError('max_new_tokens must be positive')
        if inputs['input_ids'].shape[0]!=1:raise ValueError('ASR graph requires batch size one')
        if logits_processor is not None and self.mode != 'greedy' and not self.bias_graph:
            raise ValueError('ASR logit processors require eager decoding or a logit-output graph')
        thinker=self.model.thinker
        size=inputs['input_ids'].shape[1]
        prefill_options = {'logits_to_keep': 1} if self.last_logit_only else {}
        if self.mode=='graph' and size+max_new_tokens>self.capacity:
            self.fallbacks+=1
            self.last_timing = {'graph_steps': 0}
            options = dict(prefill_options)
            if logits_processor is not None:
                options['logits_processor'] = [logits_processor]
            if stop is not None:
                def stop_fallback(input_ids, scores, **kwargs):
                    count = input_ids.shape[-1] - size
                    return count >= 32 and count % 8 == 0 and stop(input_ids[0, size:].tolist())
                options['stopping_criteria'] = [stop_fallback]
            return self.model.generate(**inputs,max_new_tokens=max_new_tokens,do_sample=False,use_cache=True,
                                       **options).sequences[:,size:]
        self.warmup()
        started=time.perf_counter()
        output = thinker(**inputs, use_cache=True, return_dict=True, **prefill_options)

        def next_token(logits, generated):
            if logits_processor is not None:
                # GenerationMixin runs processors on a detached float32 copy
                # and supplies the complete current sequence.
                logits = logits.to(dtype=torch.float32, copy=True)
                token_sequence = torch.cat((inputs['input_ids'], inputs['input_ids'].new_tensor([generated])), dim=1)
                logits = logits_processor(token_sequence, logits)
            return logits.argmax(-1, keepdim=True)

        token = next_token(output.logits[:, -1], [])
        delta=thinker.rope_deltas.clone()
        prefill_ms=(time.perf_counter()-started)*1000
        cache=output.past_key_values
        del output
        value=token.item();eos={151643,151645}
        generated=[value]
        bank_ms=0.
        if value not in eos and max_new_tokens>1:
            if self.mode=='graph':
                t=time.perf_counter();self.graph.begin(cache,token,delta)
                bank_ms=(time.perf_counter()-t)*1000
            for index in range(1,max_new_tokens):
                if self.mode=='graph':
                    token = self.graph.step()
                    if logits_processor is not None:
                        token.copy_(next_token(self.graph.logits, generated))
                else:
                    position=torch.tensor([size+index-1],device=token.device)
                    positions=(position+delta).reshape(1,1,1).expand(3,1,1)
                    result=thinker.model(input_ids=token,past_key_values=cache,use_cache=True,
                        cache_position=position,position_ids=positions)
                    token = next_token(thinker.lm_head(result.last_hidden_state)[:, -1], generated)
                generated.append(token.item())
                if generated[-1] in eos or (stop is not None and stop(generated)):break
        self.calls+=1
        decoder_mode = 'graph_bias' if self.mode == 'graph' and logits_processor is not None else self.mode
        self.last_timing={'prefill_enqueue_ms':prefill_ms,'cache_copy_enqueue_ms':bank_ms,
            'generated_tokens':len(generated),'mode':decoder_mode,
            'graph_steps':len(generated)-1 if self.mode=='graph' else 0}
        return inputs['input_ids'].new_tensor([generated])
