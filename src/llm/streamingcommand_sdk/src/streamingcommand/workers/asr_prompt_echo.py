"""Recognize high-confidence copies of an ASR prompt in a short decode."""

from difflib import SequenceMatcher
import re


_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")


def prompt_echo(text, context, samples, language):
    """Return alignment evidence for a long ordered prompt copy in at most two seconds."""
    if language != "English" or not 0 < samples <= 32000:
        return None
    words = _WORD.findall(text.casefold())
    if len(words) < 24:
        return None
    prompt = _WORD.findall(context.casefold())
    if len(prompt) < 24:
        return None
    blocks = SequenceMatcher(None, words, prompt, autojunk=False).get_matching_blocks()
    matched = sum(block.size for block in blocks)
    longest = max(block.size for block in blocks)
    if matched * 100 < 95 * len(words) or longest < 24:
        return None
    return {"words": len(words), "prompt_matched_words": matched, "longest_ordered_match": longest,
            "input_samples": samples}


def generated_prompt_echo(tokenizer, tokens, context, samples):
    """Detect copied text in generated tokens at the same cadence on either decoder."""
    if len(tokens) < 32 or len(tokens) % 8:
        return False
    text = tokenizer.decode(tokens, skip_special_tokens=True)
    return prompt_echo(text, context, samples, "English") is not None


def stop_on_prompt_echo(tokenizer, input_tokens, context, samples):
    """Adapt prompt-echo detection to the Transformers stopping protocol."""
    from transformers import StoppingCriteria

    class PromptEchoStoppingCriteria(StoppingCriteria):
        def __call__(self, input_ids, scores, **kwargs):
            count = input_ids.shape[-1] - input_tokens
            if count < 32 or count % 8:
                return False
            return generated_prompt_echo(tokenizer, input_ids[0, input_tokens:].tolist(), context, samples)

    return PromptEchoStoppingCriteria()
