"""Tracing presets for logo, icon, illustration, and photo conversion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TracePreset:
    name: str
    description: str
    vtracer: dict[str, Any]
    potrace: dict[str, Any]
    vectorcraft: dict[str, Any]
    scour_digits: int
    max_recommended_paths: int


PRESETS: dict[str, TracePreset] = {
    "logo": TracePreset(
        name="logo",
        description="Crisp flat shapes and clean Bézier curves for brand marks and logos.",
        vtracer={
            "colormode": "color",
            "hierarchical": "stacked",
            "mode": "spline",
            "filter_speckle": 6,
            "color_precision": 6,
            "layer_difference": 24,
            "corner_threshold": 60,
            "length_threshold": 4.0,
            "max_iterations": 10,
            "splice_threshold": 45,
            "path_precision": 3,
        },
        potrace={"turdsize": 4, "alphamax": 1.0, "opttolerance": 0.25},
        vectorcraft={"preset": "logo", "colors": 8, "noise": 8},
        scour_digits=3,
        max_recommended_paths=250,
    ),
    "icon": TracePreset(
        name="icon",
        description="Compact, minimal-path geometry for UI icons and badges.",
        vtracer={
            "colormode": "color",
            "hierarchical": "stacked",
            "mode": "spline",
            "filter_speckle": 8,
            "color_precision": 5,
            "layer_difference": 32,
            "corner_threshold": 55,
            "length_threshold": 4.5,
            "max_iterations": 10,
            "splice_threshold": 45,
            "path_precision": 2,
        },
        potrace={"turdsize": 6, "alphamax": 0.9, "opttolerance": 0.3},
        vectorcraft={"preset": "icon", "colors": 6, "noise": 10},
        scour_digits=2,
        max_recommended_paths=150,
    ),
    "illustration": TracePreset(
        name="illustration",
        description="Balanced color fidelity and smooth splines for vector art and posters.",
        vtracer={
            "colormode": "color",
            "hierarchical": "stacked",
            "mode": "spline",
            "filter_speckle": 4,
            "color_precision": 7,
            "layer_difference": 16,
            "corner_threshold": 60,
            "length_threshold": 3.5,
            "max_iterations": 12,
            "splice_threshold": 45,
            "path_precision": 3,
        },
        potrace={"turdsize": 2, "alphamax": 1.1, "opttolerance": 0.2},
        vectorcraft={"preset": "illustration", "colors": 24, "noise": 4},
        scour_digits=3,
        max_recommended_paths=900,
    ),
    "photo": TracePreset(
        name="photo",
        description="High-color posterized vectorization for photographs or complex gradients.",
        vtracer={
            "colormode": "color",
            "hierarchical": "stacked",
            "mode": "spline",
            "filter_speckle": 10,
            "color_precision": 6,
            "layer_difference": 16,
            "corner_threshold": 70,
            "length_threshold": 5.0,
            "max_iterations": 10,
            "splice_threshold": 55,
            "path_precision": 2,
        },
        potrace={"turdsize": 8, "alphamax": 1.2, "opttolerance": 0.35},
        vectorcraft={"preset": "photo", "colors": 32, "noise": 12},
        scour_digits=2,
        max_recommended_paths=2500,
    ),
}


def get_preset(name: str) -> TracePreset:
    key = name.strip().lower()
    if key not in PRESETS:
        raise ValueError(f"Unknown preset {name!r}. Valid presets: {', '.join(PRESETS)}")
    return PRESETS[key]
