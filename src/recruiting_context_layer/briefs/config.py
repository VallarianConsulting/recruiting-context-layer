"""Brief configuration and the spend tracker. Everything tunable lives here."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class SpendCapExceeded(RuntimeError):
    """The next model call would start with the spend cap already reached. Nothing is called."""


@dataclass(frozen=True)
class BriefConfig:
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    window_hours: float = 24.0          # a meeting this many hours ahead (or fewer) gets a fresh brief
    max_chunks: int = 40                # most recent chunks shown to the model
    max_chunk_chars: int = 1200         # each chunk is cut to this many characters before it is shown
    max_output_tokens: int = 3500
    max_retries: int = 1                # extra attempts after a malformed model answer
    spend_cap_usd: float = 3.0
    max_lines_per_section: int = 6
    top_candidates: int = 10            # playbook: matched candidates shown

    @classmethod
    def from_env(cls) -> "BriefConfig":
        e = os.environ
        return cls(
            model=e.get("RCL_BRIEFS_MODEL", DEFAULT_MODEL),
            base_url=e.get("RCL_BRIEFS_BASE_URL", DEFAULT_BASE_URL),
            window_hours=float(e.get("RCL_BRIEFS_WINDOW_HOURS", 24)),
            spend_cap_usd=float(e.get("RCL_BRIEFS_SPEND_CAP_USD", 3.0)),
            top_candidates=int(e.get("RCL_BRIEFS_TOP_CANDIDATES", 10)),
        )


@dataclass
class SpendTracker:
    """Running total of model spend. `check` raises before a call once the cap is reached; every call is
    appended to a JSON-lines log (tokens and cost) when `log_path` is set. Never logs prompts or keys."""

    cap_usd: float = 3.0
    spent_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    log_path: Path | None = None
    entries: list[dict] = field(default_factory=list)

    def check(self) -> None:
        if self.spent_usd >= self.cap_usd:
            raise SpendCapExceeded(f"spend cap reached: {self.spent_usd:.4f} of {self.cap_usd:.2f} USD")

    def add(self, usage, label: str = "") -> None:
        self.spent_usd += usage.cost_usd
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.calls += 1
        entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "label": label,
                 "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                 "cost_usd": round(usage.cost_usd, 6), "total_usd": round(self.spent_usd, 6)}
        self.entries.append(entry)
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")

    def summary(self) -> str:
        return (f"{self.calls} calls, {self.prompt_tokens} prompt + {self.completion_tokens} completion tokens, "
                f"{self.spent_usd:.4f} USD of {self.cap_usd:.2f} USD cap")
