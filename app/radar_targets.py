"""Shared validation for bullish SAS PRO radar target plans."""
from __future__ import annotations

import math


def validate_bullish_plan(entry, targets, stop=None):
    """Validate long-only levels against the immutable live entry; never reorder levels."""
    try:
        entry_value = float(entry)
    except (TypeError, ValueError, OverflowError):
        entry_value = float("nan")
    if not math.isfinite(entry_value) or entry_value <= 0:
        return {"valid": False, "reason": "invalid_entry", "entry": None, "targets": [], "stop": None}

    if not isinstance(targets, (list, tuple)):
        targets = []
    normalized = []
    for value in targets[:5]:
        try:
            level = float(value)
        except (TypeError, ValueError, OverflowError):
            return {"valid": False, "reason": "invalid_target_value", "entry": entry_value, "targets": [], "stop": None}
        if not math.isfinite(level) or level <= entry_value:
            return {"valid": False, "reason": "target_not_above_entry", "entry": entry_value, "targets": [], "stop": None}
        if normalized and level <= normalized[-1]:
            return {"valid": False, "reason": "targets_not_strictly_increasing", "entry": entry_value, "targets": [], "stop": None}
        normalized.append(level)

    if not normalized:
        return {"valid": False, "reason": "missing_targets", "entry": entry_value, "targets": [], "stop": None}

    stop_value = None
    if stop is not None:
        try:
            stop_value = float(stop)
        except (TypeError, ValueError, OverflowError):
            return {"valid": False, "reason": "invalid_stop", "entry": entry_value, "targets": [], "stop": None}
        if not math.isfinite(stop_value) or stop_value <= 0 or stop_value >= entry_value:
            return {"valid": False, "reason": "stop_not_below_entry", "entry": entry_value, "targets": [], "stop": None}

    return {"valid": True, "reason": None, "entry": entry_value, "targets": normalized, "stop": stop_value}
