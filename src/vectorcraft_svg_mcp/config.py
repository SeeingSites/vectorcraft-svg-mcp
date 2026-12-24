"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


def discover_vectorcraft_cli() -> str | None:
    """Locate storytold/vectorcraft's vectorcraft-cli binary if installed."""
    env_path = os.environ.get("VECTORCRAFT_CLI_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return str(Path(env_path).resolve())

    on_path = shutil.which("vectorcraft-cli")
    if on_path:
        return on_path

    candidates = [
        Path.home() / ".cargo" / "bin" / "vectorcraft-cli",
        Path("/usr/local/bin/vectorcraft-cli"),
        Path("/usr/bin/vectorcraft-cli"),
        Path("/Applications/VectorCraft.app/Contents/MacOS/vectorcraft-cli"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    return None


def _number(name: str, default: float) -> float:
    """A number from the environment. Unset, blank (common in MCP client configs) or not a
    number means the default, so a typo there can't stop the server from starting."""
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class RuntimeConfig:
    vectorcraft_cli_path: str | None
    vectorcraft_mode: str  # "headless" | "open-window"
    local_llm_base_url: str
    local_llm_model: str
    local_llm_api_key: str
    frontier_llm_base_url: str
    frontier_llm_model: str
    frontier_api_key: str
    hybrid_quality_threshold: float
    llm_timeout_seconds: float
    vectorcraft_timeout_seconds: float = 120.0

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        return cls(
            vectorcraft_cli_path=discover_vectorcraft_cli(),
            vectorcraft_mode=os.environ.get("VECTORCRAFT_MODE", "headless").strip().lower(),
            local_llm_base_url=os.environ.get("LOCAL_LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/"),
            local_llm_model=os.environ.get("LOCAL_LLM_MODEL", "qwen2.5-vl:7b").strip(),
            local_llm_api_key=os.environ.get("LOCAL_LLM_API_KEY", "ollama").strip(),
            frontier_llm_base_url=os.environ.get("FRONTIER_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            frontier_llm_model=os.environ.get("FRONTIER_LLM_MODEL", "gpt-4.1-mini").strip(),
            frontier_api_key=os.environ.get("FRONTIER_API_KEY", "").strip(),
            hybrid_quality_threshold=_number("HYBRID_QUALITY_THRESHOLD", 0.8),
            llm_timeout_seconds=_number("LLM_TIMEOUT_SECONDS", 30.0),
            vectorcraft_timeout_seconds=_number("VECTORCRAFT_TIMEOUT_SECONDS", 120.0),
        )

    @property
    def frontier_configured(self) -> bool:
        return bool(self.frontier_api_key)
