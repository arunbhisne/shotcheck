"""Settings for the engine, read once from the environment (and repo/.env).

This is a small helper beside the 8 engine modules: it only knows
where things live and what they cost, nothing about food or photos.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_DIR / "prompts"
DATA_DIR = Path(__file__).resolve().parent / "data"

# Prices in US dollars per 1 million tokens, Standard pay-as-you-go, location "global".
# Checked live on cloud.google.com/model-garden/pricing: Gemini 4 Carbon
# doubled to $4 input / $20 output. Thinking tokens are billed as output.
# Hydrogen's cached-input price was not on the page we read: assumed 10% of input.
PRICES_PER_MTOK: dict[str, dict[str, float]] = {
    "gemini-4-carbon": {"input": 4.00, "output": 20.00, "cached_input": 0.20},
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cached_input": 0.15},
    # Neon: $3 / $15, cached $0.15 (Google's blog "Introducing Gemini 4 Neon")
    "gemini-4-neon": {"input": 3.00, "output": 15.00, "cached_input": 0.15},
    # 3.8 Flash: introductory $0.75 / $3.75, cached $0.075, through 31 Dec 2026
    # (cloud.google.com/model-garden/pricing)
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75, "cached_input": 0.075},
}

# Regional endpoints cost more than "global". 10% is what a third-party price list (requesty.ai)
# shows for Carbon on "us" and "eu"; not yet confirmed on Google's page, so counted high.
LOCATION_PRICE_FACTOR: dict[str, float] = {"global": 1.0, "us": 1.1, "eu": 1.1}

# When "global" is out of shared capacity (HTTP 429), calls move here.
FALLBACK_LOCATION = "us"

# When the US endpoint is busy too, calls try these next, in order.
FALLBACK_CHAIN = ("us", "eu")

# n8n's Vertex chat model node has no fallback, so the Head QA's model uses this endpoint directly.
HEAD_QA_LOCATION = FALLBACK_LOCATION

# Money held back before each call starts, so calls running at the same time
# can't jointly pass the stop. Released when the real cost is known.
RESERVE_PER_CALL_USD = 0.15


@dataclass(frozen=True)
class Settings:
    project: str
    location: str
    private_dir: Path
    budget_usd: float
    model_vision: str
    model_recipe: str
    model_head_qa: str
    engine_host: str = "127.0.0.1"
    engine_port: int = 8787
    thinking_recipe: str = "low"
    prices: dict[str, dict[str, float]] = field(default_factory=lambda: dict(PRICES_PER_MTOK))

    @property
    def spend_ledger(self) -> Path:
        return self.private_dir / "spend" / "ledger.jsonl"

    @property
    def cache_dir(self) -> Path:
        return self.private_dir / "cache" / "llm"

    @property
    def runs_dir(self) -> Path:
        return self.private_dir / "runs"

    @property
    def test_set_dir(self) -> Path:
        return self.private_dir / "test-set"


def load_settings(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or REPO_DIR / ".env", override=False)
    private = os.environ.get("SHOTCHECK_PRIVATE_DIR")
    if not private:
        raise RuntimeError("SHOTCHECK_PRIVATE_DIR is not set (see .env.example)")
    return Settings(
        project=os.environ.get("GCP_PROJECT", ""),
        location=os.environ.get("GCP_LOCATION", "global"),
        private_dir=Path(private),
        budget_usd=float(os.environ.get("SHOTCHECK_BUDGET_USD", "10")),
        model_vision=os.environ.get("MODEL_VISION", "gemini-4-carbon"),
        model_recipe=os.environ.get("MODEL_RECIPE", "gemini-4-carbon"),
        model_head_qa=os.environ.get("MODEL_HEAD_QA", "gemini-4-hydrogen"),
        engine_host=os.environ.get("ENGINE_HOST", "127.0.0.1"),
        engine_port=int(os.environ.get("ENGINE_PORT", "8787")),
        thinking_recipe=os.environ.get("THINKING_RECIPE", "low"),
    )
