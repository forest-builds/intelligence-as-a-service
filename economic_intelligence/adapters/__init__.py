"""Thin adapters at integration boundaries (no forks, no vendored code).

- `archetype`: reads the JSON that archetype's capgraph CLI prints (`search --json`,
  `show --json`) and maps it to CapabilityDescriptor *claims* with
  `execution_mode=external`. archetype has no LICENSE, so nothing is imported from it;
  it is only ever run as an external program and its output parsed.
"""
from .archetype import (ARCHETYPE_DESC_MAX, ExternalProvider, load_archetype_results,
                        register_discovered)

__all__ = ["ARCHETYPE_DESC_MAX", "ExternalProvider", "load_archetype_results", "register_discovered"]
