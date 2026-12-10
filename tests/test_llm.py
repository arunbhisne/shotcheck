"""Tests for engine.llm: money stop, cache, fail closed, fixed order. No real AI calls."""

import json
import threading
import time
from dataclasses import replace

import pytest

from engine.config import Settings
from engine.llm import LLM, Budget, BudgetStop, CouldntCheck, Image, Request, cache_key, cost_of


def make_settings(tmp_path, budget=10.0):
    return Settings(
        project="test", location="global", private_dir=tmp_path, budget_usd=budget,
        model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen",
    )


class FakeTransport:
    """Answers from a list; each answer is text, or an Exception to raise."""

    def __init__(self, answers, usage=None, delay=0.0):
        self.answers = list(answers)
        self.calls = 0
        self.usage = usage or {"prompt_token_count": 1000, "candidates_token_count": 100, "thoughts_token_count": 0}
        self.delay = delay
        self.lock = threading.Lock()
        self.extra_texts = []

    def send(self, req, extra_text=None):
        with self.lock:
            self.calls += 1
            ans = self.answers.pop(0) if self.answers else '{"word": "OK"}'
            self.extra_texts.append(extra_text)
        if self.delay:
            time.sleep(self.delay)
        if isinstance(ans, Exception):
            raise ans
        if callable(ans):
            return ans(req), dict(self.usage)
        return ans, dict(self.usage)


def req(**kw):
    base = dict(
        purpose="t", model="gemini-4-carbon", prompt_name="p", prompt_version="v1", system="s",
        parts=["hello"], schema={"type": "object"},
    )
    base.update(kw)
    return Request(**base)


def test_cost_counts_thinking_as_output_and_cached_input_cheaper():
    prices = {"m": {"input": 4.0, "output": 20.0, "cached_input": 0.2}}
    usage = {"prompt_token_count": 1_000_000, "cached_content_token_count": 500_000,
             "candidates_token_count": 100_000, "thoughts_token_count": 100_000}
    # 500k fresh input * 4 + 500k cached * 0.2 + 200k output * 20, per million
    assert cost_of(usage, "m", prices) == pytest.approx(2.0 + 0.1 + 4.0)


def test_regional_endpoint_is_counted_dearer():
    prices = {"m": {"input": 4.0, "output": 20.0, "cached_input": 0.2}}
    base = {"prompt_token_count": 1_000_000, "candidates_token_count": 0}
    assert cost_of(dict(base, location="us"), "m", prices) == pytest.approx(4.4)
    assert cost_of(dict(base, location="global"), "m", prices) == pytest.approx(4.0)


def test_cost_unknown_model_is_an_error():
    with pytest.raises(KeyError):
        cost_of({}, "nope", {})


def test_call_is_logged_in_ledger_and_cached(tmp_path):
    s = make_settings(tmp_path)
    t = FakeTransport(['{"word": "OK"}'])
    llm = LLM(s, transport=t)
    r1 = llm.generate(req())
    assert r1.parsed == {"word": "OK"} and not r1.cache_hit
    # 1000 in * 4 + 100 out * 20 = 6000 per million = $0.006
    assert r1.cost_usd == pytest.approx(0.006)
    assert llm.budget.spent() == pytest.approx(0.006)
    r2 = llm.generate(req())
    assert r2.cache_hit and t.calls == 1
    # a cache hit is charged the full original cost and time, but isn't real spend
    assert r2.cost_usd == pytest.approx(0.006)
    assert llm.budget.spent() == pytest.approx(0.006)


def test_cache_key_changes_with_prompt_version_model_and_image():
    a = req(parts=["x", Image(b"123")])
    assert cache_key(a) != cache_key(replace(a, prompt_version="v2"))
    assert cache_key(a) != cache_key(replace(a, model="gemini-4-hydrogen"))
    assert cache_key(a) != cache_key(replace(a, parts=["x", Image(b"124")]))
    assert cache_key(a) == cache_key(replace(a))


def test_bad_json_is_retried_once_then_fails_closed(tmp_path):
    s = make_settings(tmp_path)
    t = FakeTransport(["not json", "still not json"])
    llm = LLM(s, transport=t)
    with pytest.raises(CouldntCheck):
        llm.generate(req())
    assert t.calls == 2
    # both paid calls are in the ledger
    lines = (tmp_path / "spend" / "ledger.jsonl").read_text().splitlines()
    assert len(lines) == 2


def test_retry_succeeds_and_can_include_the_problem(tmp_path):
    s = make_settings(tmp_path)
    t = FakeTransport(['{"word": 1}', '{"word": "OK"}'])
    llm = LLM(s, transport=t)
    check = lambda p: [] if isinstance(p.get("word"), str) else ["word must be text"]
    r = llm.generate(req(validate=check, retry_with_errors=True))
    assert r.parsed == {"word": "OK"} and r.attempts == 2
    assert t.extra_texts[1] and "word must be text" in t.extra_texts[1]


def test_network_error_then_success(tmp_path):
    s = make_settings(tmp_path)
    t = FakeTransport([RuntimeError("429 quota"), '{"word": "OK"}'])
    r = LLM(s, transport=t).generate(req())
    assert r.attempts == 2


def test_two_errors_fail_closed(tmp_path):
    s = make_settings(tmp_path)
    t = FakeTransport([RuntimeError("down"), RuntimeError("down")])
    with pytest.raises(CouldntCheck):
        LLM(s, transport=t).generate(req())


def test_money_stop_refuses_a_call_that_could_pass_the_limit(tmp_path):
    s = make_settings(tmp_path, budget=1.0)
    ledger = tmp_path / "spend" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"cost_usd": 0.95}) + "\n")
    t = FakeTransport(['{"word": "OK"}'])
    with pytest.raises(BudgetStop):
        LLM(s, transport=t).generate(req())
    assert t.calls == 0


def test_money_stop_counts_calls_in_flight(tmp_path):
    b = Budget(tmp_path / "ledger.jsonl", limit_usd=0.40)
    b.reserve(0.15)
    b.reserve(0.15)
    with pytest.raises(BudgetStop):
        b.reserve(0.15)
    b.release(0.15)
    b.reserve(0.15)


def test_cache_hit_needs_no_money(tmp_path):
    s = make_settings(tmp_path, budget=10.0)
    llm = LLM(s, transport=FakeTransport(['{"word": "OK"}']))
    llm.generate(req())
    llm.budget.limit = 0.0  # even with no money left, a cached answer is free
    assert llm.generate(req()).cache_hit


def test_generate_many_keeps_order_and_caps_at_four(tmp_path):
    s = make_settings(tmp_path)
    running = {"now": 0, "max": 0}
    lock = threading.Lock()

    def answer(r):
        with lock:
            running["now"] += 1
            running["max"] = max(running["max"], running["now"])
        time.sleep(0.05)
        with lock:
            running["now"] -= 1
        return json.dumps({"word": r.parts[0]})

    t = FakeTransport([answer] * 7)
    llm = LLM(s, transport=t)
    out = llm.generate_many([req(parts=[f"w{i}"]) for i in range(7)])
    assert [o.parsed["word"] for o in out] == [f"w{i}" for i in range(7)]
    assert running["max"] <= 4


def test_generate_many_returns_failures_in_their_slot(tmp_path):
    s = make_settings(tmp_path)

    def answer(r):
        if r.parts[0] == "bad":
            return "not json"
        return '{"word": "OK"}'

    llm = LLM(s, transport=FakeTransport([answer] * 4))
    out = llm.generate_many([req(parts=["a"]), req(parts=["bad"]), req(parts=["c"])])
    assert isinstance(out[1], CouldntCheck)
    assert out[0].parsed == {"word": "OK"} and out[2].parsed == {"word": "OK"}


def test_raw_request_and_answer_are_saved(tmp_path):
    s = make_settings(tmp_path)
    raw = tmp_path / "raw"
    LLM(s, transport=FakeTransport(['{"word": "OK"}'])).generate(req(raw_dir=raw, parts=["hi", Image(b"img", label="full photo")]))
    files = list(raw.glob("*.json"))
    assert len(files) == 1
    rec = json.loads(files[0].read_text())
    assert rec["prompt"] == "p.v1" and rec["answer_text"] == '{"word": "OK"}'
    assert rec["parts"][1]["label"] == "full photo" and "image_sha256" in rec["parts"][1]


def test_busy_endpoints_are_tried_in_order_and_the_one_that_answers_is_remembered():
    from engine.llm import GeminiTransport

    class Busy(Exception):
        code = 429

    class FakeModels:
        def __init__(self, name, log, busy):
            self.name, self.log, self.busy = name, log, busy

        def generate_content(self, **kw):
            self.log.append(self.name)
            if self.busy:
                raise Busy("429 RESOURCE_EXHAUSTED")
            class R:
                text = '{"word": "OK"}'
                usage_metadata = None
            return R()

    class C:
        def __init__(self, name, log, busy):
            self.models = FakeModels(name, log, busy)

    log = []
    t = GeminiTransport.__new__(GeminiTransport)
    t.location, t.client = "global", C("global", log, True)
    t.fallbacks = [("us", C("us", log, True)), ("eu", C("eu", log, False))]
    t.fallback, t.pause, t.sticky_until, t.sticky_location = t.fallbacks[0][1], 0.0, 0.0, None
    text, usage = t.send(req(schema=None, parts=["hi"]))
    assert log == ["global", "us", "eu"] and usage["location"] == "eu"
    log.clear()
    t.send(req(schema=None, parts=["again"]))
    assert log == ["eu"]  # remembered for 10 minutes


def test_a_slow_or_unavailable_endpoint_counts_as_busy():
    # some calls hung 5 to 10 minutes and ended "503 UNAVAILABLE"; a call now has a time limit, and a
    # time-out or a 503 sends it to the backup endpoints like a 429 does
    from engine.llm import CALL_TIMEOUT_MS, GeminiTransport, busy

    class Unavailable(Exception):
        code = 503

    class ReadTimeout(Exception):
        pass

    class Deadline(Exception):
        code = 504  # in one run, 20 look checks ended "504 DEADLINE_EXCEEDED"

    assert busy(Unavailable("503")) and busy(ReadTimeout("timed out")) and busy(Deadline("504"))
    assert not busy(ValueError("bad schema"))
    assert 60_000 <= CALL_TIMEOUT_MS <= 300_000
    seen = {}

    class M:
        def __init__(self, name, err):
            self.name, self.err = name, err

        def generate_content(self, **kw):
            seen.setdefault("timeout", kw["config"].http_options.timeout)
            if self.err:
                raise self.err

            class R:
                text = '{"word": "OK"}'
                usage_metadata = None
            return R()

    class C:
        def __init__(self, name, err=None):
            self.models = M(name, err)

    t = GeminiTransport.__new__(GeminiTransport)
    t.location, t.client = "global", C("global", ReadTimeout("timed out"))
    t.fallbacks = [("us", C("us", Unavailable("503"))), ("eu", C("eu"))]
    t.fallback, t.pause, t.sticky_until, t.sticky_location = t.fallbacks[0][1], 0.0, 0.0, None
    _, usage = t.send(req(schema=None, parts=["hi"]))
    assert usage["location"] == "eu" and seen["timeout"] == CALL_TIMEOUT_MS


def test_a_model_with_no_price_is_refused_before_any_paid_call(tmp_path):
    """A paid answer used to arrive first and then fail on the price, so its spend never reached the ledger."""
    s = make_settings(tmp_path)
    t = FakeTransport([])
    llm = LLM(s, transport=t)
    with pytest.raises(CouldntCheck, match="no price"):
        llm.generate(Request(purpose="t", model="gemini-unpriced", prompt_name="p", prompt_version="v1",
                             system="s", parts=["x"], schema={"type": "object"}))
    assert t.calls == 0 and llm.budget.spent() == 0 and llm.budget._reserved == 0
