from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MARKET_TZ = ZoneInfo("America/New_York")
DISPLAY_TZ = ZoneInfo("Asia/Riyadh")

PREMARKET_START = (4, 0)
REGULAR_START = (9, 30)
REGULAR_END = (16, 0)
AFTERHOURS_END = (20, 0)
NIGHT_SESSION_START = (21, 0)
NIGHT_SESSION_END = (3, 55)
TRADING_23X5_START = date(2026, 12, 6)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(days=7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        d = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        d = date(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def easter_sunday(year: int) -> date:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def us_market_holidays(year: int) -> set[date]:
    easter = easter_sunday(year)
    return {
        _observed(date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        easter - timedelta(days=2),
        _last_weekday(year, 5, 0),
        _observed(date(year, 6, 19)),
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4),
        _observed(date(year, 12, 25)),
    }


def early_close_time(local_date: date):
    if local_date == _day_after_thanksgiving(local_date.year):
        return (13, 0)
    if local_date.month == 12 and local_date.day == 24 and local_date.weekday() < 5:
        return (13, 0)
    if local_date.month == 7 and local_date.day == 3 and local_date.weekday() < 5:
        return (13, 0)
    return REGULAR_END


def _day_after_thanksgiving(year: int) -> date:
    return _nth_weekday(year, 11, 3, 4) + timedelta(days=1)


def _dt_at(local: datetime, hour: int, minute: int) -> datetime:
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _riyadh_hm(value: datetime) -> str:
    return value.astimezone(DISPLAY_TZ).strftime("%H:%M")


def _next_premarket(local: datetime) -> datetime:
    """Return the next 04:00 ET pre-market start, skipping weekends/holidays."""
    candidate = _dt_at(local, PREMARKET_START[0], PREMARKET_START[1])
    if local >= candidate:
        candidate += timedelta(days=1)
    while candidate.weekday() >= 5 or candidate.date() in us_market_holidays(candidate.year):
        candidate += timedelta(days=1)
    return candidate


def _minutes_between(a: datetime, b: datetime) -> int:
    return max(0, int((b - a).total_seconds() // 60))


def market_status(now: datetime | None = None) -> dict:
    """Return the US equity session using New York exchange time.

    Nasdaq's 23/5 Global Trading Hours are scheduled to start on 2026-12-06.
    The new overnight window is 21:00–03:55 ET, with a daily 20:00–21:00
    maintenance pause. Actual execution remains dependent on the exchange,
    symbol eligibility, broker routing and market-data coverage.
    """
    now = now or datetime.now(MARKET_TZ)
    local = now.astimezone(MARKET_TZ)
    d = local.date()
    t = (local.hour, local.minute)
    holidays = us_market_holidays(d.year)
    is_holiday = d in holidays

    def night_result(start_date: date, end_date: date, *, starts_tonight: bool) -> dict:
        start_dt = datetime.combine(start_date, datetime.min.time(), MARKET_TZ).replace(
            hour=21, minute=0
        )
        end_dt = datetime.combine(end_date, datetime.min.time(), MARKET_TZ).replace(
            hour=3, minute=55
        )
        return {
            "open": False,
            "radar_active": True,
            "holiday": False,
            "session": "night",
            "label_ar": "جلسة التداول العالمية / الليلية 🟣",
            "short_ar": "التداول الليلي",
            "reason": "Nasdaq 23/5 overnight session",
            "date": d.isoformat(),
            "local_time": local.isoformat(),
            "night_session_et": "21:00–03:55",
            "night_session_riyadh": f"{_riyadh_hm(start_dt)}–{_riyadh_hm(end_dt)}",
            "night_open_riyadh": _riyadh_hm(start_dt),
            "night_close_riyadh": _riyadh_hm(end_dt),
            "broker_dependent": True,
            "symbol_eligibility_required": True,
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    # 23/5 overnight session: Sunday 21:00 through Thursday 03:55 ET.
    # A holiday's overnight session starts at 21:00 on the holiday itself;
    # therefore the preceding night's session is not carried into a holiday.
    if d >= TRADING_23X5_START:
        if t >= (21, 0) and local.weekday() in (6, 0, 1, 2, 3):
            return night_result(d, d + timedelta(days=1), starts_tonight=True)
        if t < NIGHT_SESSION_END and local.weekday() in (0, 1, 2, 3, 4):
            previous = d - timedelta(days=1)
            if previous >= TRADING_23X5_START and previous.weekday() in (6, 0, 1, 2, 3) and not is_holiday:
                return night_result(previous, d, starts_tonight=False)

    # Before the 23/5 launch, preserve the existing broker-dependent overnight
    # status rather than prematurely showing the new exchange session.
    if d < TRADING_23X5_START:
        legacy_night = (
            (local.weekday() == 6 and t >= NIGHT_SESSION_START) or
            (local.weekday() in (0, 1, 2, 3) and (t >= NIGHT_SESSION_START or t < (4, 0))) or
            (local.weekday() == 4 and t < (4, 0))
        )
        if legacy_night and not is_holiday:
            return {
                "open": False, "radar_active": True, "holiday": False, "session": "night",
                "label_ar": "تداول ليلي عبر وسطاء داعمين 🟣", "short_ar": "تداول ليلي",
                "reason": "broker-supported overnight ATS session", "date": d.isoformat(),
                "local_time": local.isoformat(), "night_session_et": "21:00–04:00",
                "broker_dependent": True,
                "trading_23x5_effective": TRADING_23X5_START.isoformat(),
            }

    if is_holiday:
        return {
            "open": False, "radar_active": False, "holiday": True, "session": "holiday",
            "label_ar": "مغلق — عطلة السوق 🇺🇸", "short_ar": "عطلة",
            "reason": "US market holiday", "date": d.isoformat(),
            "local_time": local.isoformat(),
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    # Daily industry maintenance pause introduced with the 23/5 schedule.
    if d >= TRADING_23X5_START and (20, 0) <= t < (21, 0) and local.weekday() in (6, 0, 1, 2, 3, 4):
        next_open = _dt_at(local, 21, 0) if local.weekday() in (6, 0, 1, 2, 3) else None
        return {
            "open": False, "radar_active": False, "holiday": False, "session": "maintenance",
            "label_ar": "توقف يومي للصيانة والتسوية ⏸️", "short_ar": "توقف صيانة",
            "reason": "23/5 daily maintenance pause", "date": d.isoformat(),
            "local_time": local.isoformat(),
            "minutes_to_night": _minutes_between(local, next_open) if next_open else None,
            "maintenance_et": "20:00–21:00",
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    # Five-minute transition between the overnight and pre-market sessions.
    if d >= TRADING_23X5_START and local.weekday() in (0, 1, 2, 3, 4) and (3, 55) <= t < (4, 0):
        return {
            "open": False, "radar_active": False, "holiday": False, "session": "session_transition",
            "label_ar": "انتقال بين الجلسات — يفتح ما قبل السوق عند 04:00 ET",
            "short_ar": "انتقال جلسات", "reason": "overnight-to-premarket transition",
            "date": d.isoformat(), "local_time": local.isoformat(),
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    if local.weekday() >= 5:
        return {
            "open": False, "radar_active": False, "holiday": False, "session": "weekend",
            "label_ar": "مغلق — عطلة نهاية الأسبوع", "short_ar": "نهاية الأسبوع",
            "reason": "weekend", "date": d.isoformat(), "local_time": local.isoformat(),
            "next_premarket_riyadh": _riyadh_hm(_next_premarket(local)),
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    regular_end_h, regular_end_m = early_close_time(d)
    pre_start = _dt_at(local, *PREMARKET_START)
    regular_start = _dt_at(local, *REGULAR_START)
    regular_end = _dt_at(local, regular_end_h, regular_end_m)
    after_end = _dt_at(local, *AFTERHOURS_END)

    if pre_start <= local < regular_start:
        return {
            "open": False, "radar_active": True, "holiday": False, "session": "premarket",
            "label_ar": "قبل الافتتاح 🟡", "short_ar": "قبل الافتتاح",
            "reason": "premarket", "date": d.isoformat(), "local_time": local.isoformat(),
            "minutes_to_open": _minutes_between(local, regular_start),
            "open_time_et": "09:30", "close_time_et": f"{regular_end_h:02d}:{regular_end_m:02d}",
            "regular_open_riyadh": _riyadh_hm(regular_start),
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    if regular_start <= local < regular_end:
        return {
            "open": True, "radar_active": True, "holiday": False, "session": "regular",
            "label_ar": "السوق مفتوح الآن — الجلسة الرئيسية 🟢", "short_ar": "مفتوح الآن",
            "reason": "regular session" if (regular_end_h, regular_end_m) == REGULAR_END else "early close",
            "date": d.isoformat(), "local_time": local.isoformat(),
            "close_time_et": f"{regular_end_h:02d}:{regular_end_m:02d}",
            "minutes_to_close": _minutes_between(local, regular_end),
            "regular_close_riyadh": _riyadh_hm(regular_end),
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    if regular_end <= local < after_end:
        return {
            "open": False, "radar_active": True, "holiday": False, "session": "afterhours",
            "label_ar": "الجلسة العالمية — ما بعد الإغلاق 🟠", "short_ar": "ما بعد الإغلاق",
            "reason": "after hours", "date": d.isoformat(), "local_time": local.isoformat(),
            "minutes_to_afterhours_close": _minutes_between(local, after_end),
            "afterhours_close_riyadh": _riyadh_hm(after_end),
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    if d >= TRADING_23X5_START and local.weekday() in (6, 0, 1, 2, 3) and (20, 0) <= t < (21, 0):
        night_open = _dt_at(local, 21, 0)
        return {
            "open": False, "radar_active": False, "holiday": False, "session": "maintenance",
            "label_ar": "توقف يومي للصيانة والتسوية ⏸️", "short_ar": "توقف صيانة",
            "reason": "23/5 daily maintenance pause", "date": d.isoformat(),
            "local_time": local.isoformat(), "minutes_to_night": _minutes_between(local, night_open),
            "maintenance_et": "20:00–21:00",
            "trading_23x5_effective": TRADING_23X5_START.isoformat(),
        }

    return {
        "open": False, "radar_active": False, "holiday": False, "session": "overnight",
        "label_ar": "مغلق — خارج ساعات التداول الأسبوعية 🌙", "short_ar": "مغلق",
        "reason": "outside trading hours", "date": d.isoformat(),
        "local_time": local.isoformat(),
        "next_premarket_et": "04:00",
        "trading_23x5_effective": TRADING_23X5_START.isoformat(),
    }


def is_market_open(now: datetime | None = None) -> bool:
    return market_status(now)["open"]


def display_now() -> datetime:
    return datetime.now(DISPLAY_TZ)
