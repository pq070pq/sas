"""Shared lifecycle rules for saved SAS PRO radar opportunities."""


def is_current_active_opportunity(payload):
    """Only a still-active, confirmed signal that passed the publish gate is saved as an opportunity."""
    if not isinstance(payload, dict):
        return False
    gate = payload.get("channel_gate")
    classification = payload.get("classification")
    if not isinstance(gate, dict) or not isinstance(classification, dict):
        return False
    return bool(
        payload.get("radar_active") is True
        and gate.get("passed") is True
        and classification.get("opportunity_status") == "confirmed"
        and classification.get("confirmation_ready") is True
    )


from datetime import date


def is_within_monitoring_window(session_date, today=None, max_age_days=7):
    """Reject old/future radar sessions instead of judging them with today's quote."""
    try:
        session_day = date.fromisoformat(str(session_date))
        current_day = today if isinstance(today, date) else date.fromisoformat(str(today)) if today else date.today()
    except (TypeError, ValueError):
        return False
    age_days = (current_day - session_day).days
    return 0 <= age_days <= max_age_days


from datetime import datetime, timezone


def is_fresh_quote_timestamp(value, *, max_age_seconds=300, now=None):
    """Require a parseable, recent provider timestamp before channel publication."""
    if value in (None, ""):
        return False
    try:
        if isinstance(value, (int, float)):
            stamp = float(value)
            if stamp > 1_000_000_000_000:
                stamp /= 1000.0
            observed = datetime.fromtimestamp(stamp, tz=timezone.utc)
        else:
            raw = str(value).strip()
            if raw.isdigit():
                stamp = float(raw)
                if stamp > 1_000_000_000_000:
                    stamp /= 1000.0
                observed = datetime.fromtimestamp(stamp, tz=timezone.utc)
            else:
                observed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
                observed = observed.astimezone(timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        age = (current.astimezone(timezone.utc) - observed).total_seconds()
        return -60 <= age <= max_age_seconds
    except (TypeError, ValueError, OverflowError, OSError):
        return False


def has_post_signal_reverse_split(session_date, corporate_actions):
    """Return True only for a verified reverse split on/after the signal session."""
    if not isinstance(corporate_actions, dict):
        return False
    if corporate_actions.get("verified") is not True or corporate_actions.get("reverse_split") is not True:
        return False
    try:
        signal_day = date.fromisoformat(str(session_date))
        split_day = date.fromisoformat(str(corporate_actions.get("reverse_split_date")))
    except (TypeError, ValueError):
        return False
    return split_day >= signal_day


_DAY_FIELDS = (
    "exchange", "name", "price", "change_pct", "volume", "live_price", "live_price_at", "live_change_pct",
    "live_price_source", "quote_updated_at", "data_source", "momentum_section", "momentum_label", "section",
    "entry_price", "stop_loss",
)
_TARGET_FIELDS = ("entry", "entry_price", "exit", "stop", "targets", "target")


def _score_number(value):
    if isinstance(value, dict):
        value = value.get("score")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def day_radar_stock(payload, symbol, detected_at=None, *, is_today=True):
    """Compact card for one stock the radar detected during a session.

    Only a signal that is still active today is reported as confirmed. Everything else the
    radar recorded is a watch item, so an old or cancelled signal never looks live.
    """
    if not isinstance(payload, dict):
        return None
    symbol = str(symbol or payload.get("symbol") or "").upper().strip()
    if not symbol:
        return None
    item = {key: payload[key] for key in _DAY_FIELDS if payload.get(key) is not None}
    item["symbol"] = symbol
    classification = payload.get("classification")
    classification = classification if isinstance(classification, dict) else {}
    item["classification"] = {
        key: classification[key] for key in ("momentum_section", "momentum_label", "score")
        if classification.get(key) is not None
    }
    score = _score_number(payload.get("quality_score"))
    if score is None:
        score = _score_number(payload.get("opening_opportunity_score"))
    if score is not None:
        item["quality_score"] = round(score, 1)
    targets = payload.get("targets")
    if isinstance(targets, list):
        targets = {"targets": targets}
    if isinstance(targets, dict):
        item["targets"] = {key: targets[key] for key in _TARGET_FIELDS if targets.get(key) is not None}
    confirmed = is_today and is_current_active_opportunity(payload)
    item["opportunity_status"] = "confirmed" if confirmed else "watch"
    item["detected_at"] = detected_at
    return item
