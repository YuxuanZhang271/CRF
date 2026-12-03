"""Effective endpoint policy, shared by recordings and the WebSocket session."""


def endpoint_policy(asr, endpoint_ms):
    """Describe whether the requested silence threshold fits the ASR profile's continuation bound."""
    lookahead = asr.status.get('endpoint_lookahead_ms', 0)
    if lookahead and endpoint_ms == asr.status.get('default_endpoint_ms'):
        return dict(name='fixed_vad_lookahead', continuation_enabled=False, continuation_gap_ms=None,
                    decoder_tail_ms=endpoint_ms, endpoint_lookahead_ms=lookahead, extra_wait_ms=lookahead)
    requested = asr.status.get('endpoint_commit_policy')
    enabled = requested == 'yue_observed_continuation_380ms' and endpoint_ms <= 380
    policy = dict(name=requested if enabled else 'native_segment_final',
                  continuation_enabled=enabled, continuation_gap_ms=380 if enabled else None,
                  extra_wait_ms=0,
                  native_reason='endpoint_exceeds_continuation_bound' if requested and not enabled else None)
    limit = asr.status.get('mixed_pause_limit_ms')
    if enabled and limit is not None and endpoint_ms < limit:
        policy.update(mixed_pause_limit_ms=limit, max_conditional_wait_ms=limit - endpoint_ms)
    if enabled and asr.status.get('endpoint_closure_veto'):
        policy['endpoint_closure_veto'] = True
    return policy
