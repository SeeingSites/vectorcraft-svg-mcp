"""Base interface for image-to-SVG vectorization backends."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class BackendResult:
    backend: str
    svg: str
    params_used: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


class VectorizerBackend:
    name: str = "base"

    def is_available(self) -> bool:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        raise NotImplementedError

    def convert(
        self,
        image_path: Path,
        preset_params: dict[str, Any],
        overrides: dict[str, Any] | None = None,
    ) -> BackendResult:
        raise NotImplementedError
