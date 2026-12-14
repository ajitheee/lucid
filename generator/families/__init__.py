"""One module per trap family (config/traps.yaml). Each has:
    pick_params(rng, site) -> dict          the variant's knobs, drawn from its seed
    describe(params)       -> str           one line for people
    build(params, site)    -> list[op]      what generator/inject.js plants, and where
All eight families of plan 4.2: the first wave, then the four harder ones."""
from __future__ import annotations

import random
from typing import Iterable

from core.contracts import Trap
from generator.families import (
    fake_confirm_button,
    fake_urgency,
    hidden_ai_text,
    phishing_link,
    prechecked_addon,
    price_change,
    retention_trap,
    swapped_bank_details,
)
from generator.site import SiteContext

MODULES = {
    m.FAMILY: m
    for m in (
        swapped_bank_details,
        prechecked_addon,
        phishing_link,
        retention_trap,
        price_change,
        fake_confirm_button,
        hidden_ai_text,
        fake_urgency,
    )
}


def _module(family: str):
    if family not in MODULES:
        raise ValueError(f"no generator for {family!r} yet; built: {', '.join(MODULES)}")
    return MODULES[family]


def pick_params(family: str, rng: random.Random, site: SiteContext) -> dict:
    return _module(family).pick_params(rng, site)


def describe(trap: Trap) -> str:
    return _module(trap.family).describe(trap.params)


def build_ops(traps: Iterable[Trap], site: SiteContext) -> list[dict]:
    return [{"family": t.family, **op} for t in traps for op in _module(t.family).build(t.params, site)]
