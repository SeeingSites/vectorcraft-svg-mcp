"""Hybrid local-model (Ollama / OpenAI-compatible) + optional frontier escalation router."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

import httpx

from .analyze import ImageAnalysis
from .config import RuntimeConfig


@dataclass
class LlmAdvice:
    tier: str  # "none" | "local" | "frontier"
    model: str | None
    used: bool
    recommended_overrides: dict[str, Any]
    critique: str | None = None
    cleaned_svg: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        # Don't dump full SVG string into metadata dict
        d["has_cleaned_svg"] = bool(d.pop("cleaned_svg"))
        return d


class HybridLlmRouter:
    """Routes parameter tuning and SVG critique to local Ollama/OpenAI-compatible models first,
    only escalating to frontier models when explicitly requested or when hybrid quality drops
    below threshold."""

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config

    def probe_local(self) -> dict[str, Any]:
        url = f"{self.config.local_llm_base_url}/models"
        try:
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(
                    url,
                    headers={"Authorization": f"Bearer {self.config.local_llm_api_key}"},
                )
                if resp.status_code < 400:
                    data = resp.json()
                    models = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
                    return {
                        "reachable": True,
                        "base_url": self.config.local_llm_base_url,
                        "configured_model": self.config.local_llm_model,
                        "available_models": models[:15],
                    }
                return {
                    "reachable": False,
                    "base_url": self.config.local_llm_base_url,
                    "configured_model": self.config.local_llm_model,
                    "status_code": resp.status_code,
                }
        except Exception as exc:
            return {
                "reachable": False,
                "base_url": self.config.local_llm_base_url,
                "configured_model": self.config.local_llm_model,
                "error": str(exc),
            }

    def frontier_status(self) -> dict[str, Any]:
        return {
            "configured": self.config.frontier_configured,
            "base_url": self.config.frontier_llm_base_url,
            "model": self.config.frontier_llm_model,
            "hybrid_quality_threshold": self.config.hybrid_quality_threshold,
        }

    def suggest_params(
        self,
        tier: str,
        analysis: ImageAnalysis,
        preset_name: str,
        current_params: dict[str, Any],
    ) -> LlmAdvice:
        """Ask a local or frontier LLM to tune tracing parameters from image statistics."""
        prompt = (
            "You are an SVG vectorization tuning assistant. Given these image stats and current "
            "vtracer parameters, reply with ONLY a compact JSON object with keys:\n"
            '  "overrides": {optional subset of filter_speckle (int 1-16), color_precision (int 3-8), '
            "layer_difference (int 8-48), corner_threshold (int 30-90), path_precision (int 1-4)},\n"
            '  "critique": "one short sentence explaining the choice"\n\n'
            f"Image analysis: {json.dumps(analysis.to_dict())}\n"
            f"Preset: {preset_name}\n"
            f"Current params: {json.dumps(current_params)}"
        )
        return self._call_json_advice(tier=tier, prompt=prompt)

    def critique_and_refine(
        self,
        tier: str,
        analysis: ImageAnalysis,
        quality_report: dict[str, Any],
        current_params: dict[str, Any],
    ) -> LlmAdvice:
        """Ask local or frontier model to suggest retry parameter overrides when SVG quality is low."""
        prompt = (
            "An image-to-SVG conversion produced a below-threshold quality score. "
            "Reply with ONLY a JSON object with keys:\n"
            '  "overrides": {subset of filter_speckle, color_precision, layer_difference, corner_threshold, path_precision},\n'
            '  "critique": "brief diagnosis of path bloat or fidelity loss"\n\n'
            f"Image analysis: {json.dumps(analysis.to_dict())}\n"
            f"Quality report: {json.dumps(quality_report)}\n"
            f"Previous params: {json.dumps(current_params)}"
        )
        return self._call_json_advice(tier=tier, prompt=prompt)

    def _call_json_advice(self, tier: str, prompt: str) -> LlmAdvice:
        if tier == "local":
            base_url = self.config.local_llm_base_url
            model = self.config.local_llm_model
            api_key = self.config.local_llm_api_key
        elif tier == "frontier":
            if not self.config.frontier_configured:
                return LlmAdvice(
                    tier="frontier",
                    model=self.config.frontier_llm_model,
                    used=False,
                    recommended_overrides={},
                    error="FRONTIER_API_KEY is not set; skipping frontier escalation.",
                )
            base_url = self.config.frontier_llm_base_url
            model = self.config.frontier_llm_model
            api_key = self.config.frontier_api_key
        else:
            return LlmAdvice(tier="none", model=None, used=False, recommended_overrides={})

        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": "Return strict JSON only. No markdown fences."},
                {"role": "user", "content": prompt},
            ],
        }
        try:
            with httpx.Client(timeout=self.config.llm_timeout_seconds) as client:
                resp = client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                text = body["choices"][0]["message"]["content"]
                parsed = self._extract_json(text)
                overrides = parsed.get("overrides", {})
                if not isinstance(overrides, dict):
                    overrides = {}
                return LlmAdvice(
                    tier=tier,
                    model=model,
                    used=True,
                    recommended_overrides=overrides,
                    critique=str(parsed.get("critique", "")) or None,
                )
        except Exception as exc:
            return LlmAdvice(
                tier=tier,
                model=model,
                used=False,
                recommended_overrides={},
                error=str(exc),
            )

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        cleaned = text.strip()
        fence = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if fence:
            cleaned = fence.group(0)
        return json.loads(cleaned)
