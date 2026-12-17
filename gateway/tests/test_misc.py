from pathlib import Path

import pytest
from pydantic import ValidationError

from gatekeeper.auth import generate_key, hash_key
from gatekeeper.errors import GatewayError
from gatekeeper.models_catalog import expand_env, load_catalog, parse_catalog
from gatekeeper.prompts import content_hash, render
from gatekeeper.providers.base import UpstreamRequest
from gatekeeper.providers.bedrock import inference_config, to_converse
from gatekeeper.schemas import ChatRequest

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


# ----------------------------------------------------------------------------- catalog

def test_expand_env():
    assert expand_env("${A:-fallback}", {}) == "fallback"
    assert expand_env("${A:-fallback}", {"A": "set"}) == "set"
    assert expand_env("${A}", {}) == ""
    assert expand_env("http://${H:-h}:${P:-1}/v1", {"P": "9"}) == "http://h:9/v1"


def test_parse_catalog_validation():
    good = {"id": "m", "provider": "openai_compat", "upstream_model": "x", "base_url": "http://x/v1/"}
    assert "m" in parse_catalog({"models": [good]})
    with pytest.raises(ValueError):
        parse_catalog({"models": [{**good, "provider": "nope"}]})
    with pytest.raises(ValueError):
        parse_catalog({"models": [{**good, "quality": 9}]})
    with pytest.raises(ValueError):
        parse_catalog({"models": [good, good]})
    with pytest.raises(ValueError):
        parse_catalog({"models": [{**good, "id": "auto"}]})
    with pytest.raises(ValueError):
        parse_catalog({"models": []})


@pytest.mark.parametrize("name", ["models.local.yaml", "models.ollama.yaml", "models.aws.yaml", "models.loadtest.yaml"])
def test_shipped_catalogs_load(name):
    catalog = load_catalog(CONFIG_DIR / name)
    assert catalog and all(s.price_out_per_mtok >= 0 for s in catalog.values())


def test_model_cost():
    spec = load_catalog(CONFIG_DIR / "models.local.yaml")["nova-mock-pro"]
    assert spec.cost(1_000_000, 1_000_000) == pytest.approx(0.80 + 3.20)


# ----------------------------------------------------------------------------- auth keys

def test_generated_key_hash_roundtrip():
    token, prefix, digest = generate_key()
    assert token.startswith("gk_") and token.startswith(prefix)
    assert digest == hash_key(token) and token not in digest


# ----------------------------------------------------------------------------- prompts

def test_render_substitutes_variables_once():
    out = render("Hello {{ name }}, ticket: {{input}}", {"name": "Ada", "input": "{{name}} is not expanded again"})
    assert out == "Hello Ada, ticket: {{name}} is not expanded again"


def test_render_missing_variable():
    with pytest.raises(GatewayError) as exc:
        render("{{input}}", {})
    assert exc.value.code == "missing_variable"


def test_content_hash_is_stable_and_sensitive():
    a = content_hash("s", "u", {"temperature": 0}, None)
    assert a == content_hash("s", "u", {"temperature": 0}, None)
    assert a != content_hash("s", "u2", {"temperature": 0}, None)


# ----------------------------------------------------------------------------- schemas

def test_content_parts_are_flattened():
    req = ChatRequest.model_validate(
        {"messages": [{"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}]}
    )
    assert req.messages[0].content == "a\nb"


def test_image_parts_are_rejected():
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}]})


def test_unsupported_fields_and_helpers():
    req = ChatRequest.model_validate(
        {"messages": [{"role": "user", "content": "hi"}], "tools": [{"type": "function"}], "stop": "END",
         "max_completion_tokens": 50, "stream_options": {"include_usage": True}}
    )
    assert req.unsupported_fields() == ["tools"]
    assert req.stop_list() == ["END"]
    assert req.effective_max_tokens() == 50
    assert req.include_usage()


def test_temperature_bounds():
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"messages": [], "temperature": 5})


# ----------------------------------------------------------------------------- bedrock mapping

def test_to_converse_merges_and_extracts_system():
    system, msgs = to_converse([
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "a"},
        {"role": "user", "content": "b"},
        {"role": "assistant", "content": "c"},
    ])
    assert system == [{"text": "be brief"}]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == [{"text": "a"}, {"text": "b"}]


def test_to_converse_starts_with_user_turn():
    _, msgs = to_converse([{"role": "assistant", "content": "hello"}])
    assert msgs[0]["role"] == "user"


def test_inference_config_mapping():
    cfg = inference_config(UpstreamRequest(messages=[], temperature=0.2, max_tokens=64, top_p=0.9, stop=["END"]))
    assert cfg == {"maxTokens": 64, "temperature": 0.2, "topP": 0.9, "stopSequences": ["END"]}
    assert inference_config(UpstreamRequest(messages=[])) == {}
