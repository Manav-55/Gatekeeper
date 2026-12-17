import math

from gatekeeper.cache import HashingEmbedder, make_key
from gatekeeper.cache.semantic import vector_literal


def cos(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))   # vectors are L2-normalised


async def test_embedding_is_deterministic_and_normalised():
    e = HashingEmbedder(256)
    a1 = await e.embed("What is your refund policy?")
    a2 = await e.embed("What is your refund policy?")
    assert a1 == a2
    assert len(a1) == 256
    assert math.isclose(math.sqrt(sum(v * v for v in a1)), 1.0, rel_tol=1e-9)


async def test_case_and_punctuation_do_not_matter():
    e = HashingEmbedder(256)
    a = await e.embed("What is your refund policy?")
    b = await e.embed("  what is   your REFUND policy ")
    assert cos(a, b) > 0.999


async def test_minor_rewording_scores_far_above_unrelated_text():
    e = HashingEmbedder(256)
    a = await e.embed("What is your refund policy?")
    b = await e.embed("what's your refund policy")
    c = await e.embed("How do I reset my password on the mobile app?")
    assert cos(a, b) > 0.7
    assert cos(a, b) > cos(a, c) + 0.25


async def test_empty_text_still_returns_a_unit_vector():
    v = await HashingEmbedder(256).embed("")
    assert math.isclose(sum(x * x for x in v), 1.0)


def test_cache_key_context_ignores_last_user_message_only():
    sys_msg = {"role": "system", "content": "You are helpful."}
    k1 = make_key([sys_msg, {"role": "user", "content": "refund policy?"}], "auto", 0.0, 100)
    k2 = make_key([sys_msg, {"role": "user", "content": "return policy?"}], "auto", 0.0, 100)
    assert k1.context_hash == k2.context_hash
    assert k1.query_text != k2.query_text


def test_cache_key_context_changes_with_system_prompt_model_or_history():
    user = {"role": "user", "content": "refund policy?"}
    base = make_key([{"role": "system", "content": "A"}, user], "auto", 0.0, 100).context_hash
    assert make_key([{"role": "system", "content": "B"}, user], "auto", 0.0, 100).context_hash != base
    assert make_key([{"role": "system", "content": "A"}, user], "mid", 0.0, 100).context_hash != base
    assert make_key([{"role": "system", "content": "A"}, user], "auto", 0.0, 200).context_hash != base
    history = [{"role": "system", "content": "A"}, {"role": "user", "content": "hi"},
               {"role": "assistant", "content": "hello"}, user]
    assert make_key(history, "auto", 0.0, 100).context_hash != base


def test_vector_literal_format():
    assert vector_literal([0.5, -1.0]) == "[0.500000,-1.000000]"
