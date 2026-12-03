from types import SimpleNamespace

import torch
import pytest

from streamingcommand.workers.asr_cuda_graph import DecodeGraph
from streamingcommand.workers.portable_worker import NativeBanks


@pytest.mark.parametrize('host_variant', ('base', 'mix75'))
@pytest.mark.parametrize('swap_mode', ('clone', 'scratch'))
def test_reference_keeps_its_host_slot_after_switching_both_live_variants(host_variant, swap_mode):
    bank = NativeBanks.__new__(NativeBanks)
    live = torch.tensor([15.])
    bank.params = {'weight': live}
    bank.host_variant = host_variant
    bank.banks = {'base': {'weight': torch.tensor([1.])}, 'mix75': {'weight': torch.tensor([75.])}}
    bank.host_bank = bank.banks[host_variant]
    bank.measure_host_swap = False
    bank.host_swap_mode = swap_mode
    bank.scratch_bytes = live.numel() * live.element_size()
    original = bank.host_bank['weight'].item()
    bank.variant = 'v15'
    live_pointer = live.data_ptr()

    for variant, weight in [('base', 1), ('mix75', 75), ('base', 1), ('v15', 15), ('mix75', 75)]:
        previous = bank.variant
        selection = bank.select(variant)
        assert selection['changed']
        assert selection['host_swaps'] == int(host_variant in (previous, variant))
        assert bank.variant == variant and live.item() == weight
        assert live.data_ptr() == live_pointer
        if variant != host_variant:
            assert bank.banks[host_variant] is bank.host_bank and bank.host_bank['weight'].item() == original


def test_new_prefill_repositions_the_static_cache_for_every_request():
    decoder = DecodeGraph.__new__(DecodeGraph)
    decoder.capacity = 8
    decoder.token = torch.zeros((1, 1), dtype=torch.long)
    decoder.position = torch.zeros((1,), dtype=torch.long)
    decoder.delta = torch.zeros((1, 1), dtype=torch.long)
    layer = SimpleNamespace(keys=torch.zeros(1, 1, 8, 2), values=torch.zeros(1, 1, 8, 2),
                            cumulative_length=torch.tensor(6))
    decoder.cache = SimpleNamespace(layers=[layer])
    cache_cursor = layer.cumulative_length

    for length in (5, 2):
        source = SimpleNamespace(keys=torch.ones(1, 1, length, 2),
                                 values=torch.full((1, 1, length, 2), 3.))
        decoder.begin(SimpleNamespace(layers=[source], get_seq_length=lambda: length),
                      torch.tensor(7), torch.tensor([[1]]))

        assert cache_cursor is layer.cumulative_length
        assert decoder.position.item() == cache_cursor.item() == length
        assert torch.equal(layer.keys[:, :, :length], source.keys)
        assert torch.equal(layer.values[:, :, :length], source.values)
