"""Vectorization backends: VectorCraft MCP bridge, vtracer, and potrace."""

from .base import BackendResult, VectorizerBackend
from .potrace_backend import PotraceBackend
from .vectorcraft_mcp import VectorCraftMcpBackend
from .vtracer_backend import VTracerBackend

__all__ = [
    "BackendResult",
    "VectorizerBackend",
    "VectorCraftMcpBackend",
    "VTracerBackend",
    "PotraceBackend",
]
