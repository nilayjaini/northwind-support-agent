"""Realtime (voice) cost accounting.

Voice audio never passes through our server — the browser peers directly with OpenAI
— so the client reports the usage block and the server prices it. These tests pin the
pricing maths, because a blended per-token rate would be badly wrong: Realtime bills
audio input at 8x text input and audio output at 4x text output."""
from __future__ import annotations

import pytest

from app.llm import estimate_realtime_cost

MODEL = "gpt-realtime"


def usage(text_in=0, audio_in=0, text_out=0, audio_out=0,
          cached_text=0, cached_audio=0) -> dict:
    return {
        "input_tokens": text_in + audio_in,
        "output_tokens": text_out + audio_out,
        "input_token_details": {
            "text_tokens": text_in, "audio_tokens": audio_in,
            "cached_tokens": cached_text + cached_audio,
            "cached_tokens_details": {"text_tokens": cached_text, "audio_tokens": cached_audio},
        },
        "output_token_details": {"text_tokens": text_out, "audio_tokens": audio_out},
    }


def test_audio_output_costs_four_times_text_output():
    text = estimate_realtime_cost(MODEL, usage(text_out=1000))["cost_usd"]
    audio = estimate_realtime_cost(MODEL, usage(audio_out=1000))["cost_usd"]
    assert audio == pytest.approx(text * 4, rel=1e-6)


def test_audio_input_costs_eight_times_text_input():
    text = estimate_realtime_cost(MODEL, usage(text_in=1000))["cost_usd"]
    audio = estimate_realtime_cost(MODEL, usage(audio_in=1000))["cost_usd"]
    assert audio == pytest.approx(text * 8, rel=1e-6)


def test_cached_input_is_billed_at_the_discounted_rate_and_not_twice():
    """`cached_tokens` is a SUBSET of the input tokens, not an extra charge. Billing
    the full count plus the cached count would overstate cost on every long call."""
    full = estimate_realtime_cost(MODEL, usage(audio_in=1000))["cost_usd"]
    half_cached = estimate_realtime_cost(MODEL, usage(audio_in=1000, cached_audio=1000))
    # All 1000 were cached, so none bill at the full audio rate.
    assert half_cached["tokens"]["audio_in"] == 0
    assert half_cached["tokens"]["cached_in"] == 1000
    assert half_cached["cost_usd"] < full


def test_breakdown_sums_to_the_total():
    priced = estimate_realtime_cost(
        MODEL, usage(text_in=1200, audio_in=2780, text_out=60, audio_out=170,
                     cached_text=500, cached_audio=300))
    assert sum(priced["breakdown"].values()) == pytest.approx(priced["cost_usd"], abs=1e-9)


def test_breakdown_identifies_the_dominant_cost():
    """The point of the breakdown: on a real call, audio dominates — and that is the
    first thing anyone needs to see when a voice turn looks expensive."""
    priced = estimate_realtime_cost(
        MODEL, usage(text_in=1200, audio_in=2780, text_out=60, audio_out=170))
    top = max(priced["breakdown"], key=lambda k: priced["breakdown"][k])
    assert top == "audio_in"
    assert priced["breakdown"]["audio_in"] / priced["cost_usd"] > 0.5


def test_empty_usage_is_free_not_an_error():
    """A cancelled turn (barge-in) can report no usage; it must not blow up."""
    assert estimate_realtime_cost(MODEL, {})["cost_usd"] == 0.0
    assert estimate_realtime_cost(MODEL, {"input_token_details": {}})["cost_usd"] == 0.0


def test_unknown_model_falls_back_rather_than_pricing_at_zero():
    """Silently pricing an unrecognised model at $0 would hide spend."""
    priced = estimate_realtime_cost("some-future-realtime-model", usage(audio_out=1000))
    assert priced["cost_usd"] > 0


def test_real_api_payload_prices_correctly():
    """Captured verbatim from a live response.done."""
    observed = {
        "total_tokens": 113, "input_tokens": 22, "output_tokens": 91,
        "input_token_details": {"text_tokens": 22, "audio_tokens": 0, "image_tokens": 0,
                                "cached_tokens": 0,
                                "cached_tokens_details": {"text_tokens": 0, "audio_tokens": 0,
                                                          "image_tokens": 0}},
        "output_token_details": {"text_tokens": 25, "audio_tokens": 66},
    }
    priced = estimate_realtime_cost(MODEL, observed)
    assert priced["cost_usd"] == pytest.approx(
        (22 * 4.0 + 25 * 16.0 + 66 * 64.0) / 1_000_000, abs=1e-9)
    assert priced["tokens"]["audio_out"] == 66
