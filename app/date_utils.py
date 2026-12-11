"""Date understanding done in code. LLMs are unreliable at calendar math
(e.g. 'first Tuesday of next month'), so the bot passes the user's words here."""
import re
import calendar
import datetime as dt

WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "last": -1,
}


def pretty(d: dt.date) -> str:
    return d.strftime("%A, %d %b %Y")


def _safe(y: int, m: int, d: int) -> dt.date:
    try:
        return dt.date(y, m, d)
    except ValueError:
        raise ValueError(f"{d}/{m}/{y} is not a valid date.")


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    last_day = calendar.monthrange(year, month)[1]
    if n == -1:
        d = dt.date(year, month, last_day)
        return d - dt.timedelta(days=(d.weekday() - weekday) % 7)
    first = dt.date(year, month, 1)
    day = 1 + (weekday - first.weekday()) % 7 + 7 * (n - 1)
    if day > last_day:
        raise ValueError(f"There is no such {calendar.day_name[weekday]} in {calendar.month_name[month]} {year}.")
    return dt.date(year, month, day)


def _roll_year(today: dt.date, month: int, day: int) -> dt.date:
    d = _safe(today.year, month, day)
    if d < today:
        d = _safe(today.year + 1, month, day)
    return d


def parse_date(text: str, today: dt.date | None = None) -> dt.date:
    """Turns phrases like 'tomorrow', 'next tuesday', 'next month 1st tuesday', '20 Nov',
    '2026-12-01' into a date. Raises ValueError with a helpful message if it cannot."""
    today = today or dt.date.today()
    t = (text or "").lower().strip()
    if not t:
        raise ValueError("No date was given.")
    tokens = re.findall(r"[a-z0-9]+", t)

    # 1. ISO date
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        return _safe(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # 2. relative words
    if "day after tomorrow" in t:
        return today + dt.timedelta(days=2)
    if "tomorrow" in tokens or "tmrw" in tokens or "tmr" in tokens:
        return today + dt.timedelta(days=1)
    if "today" in tokens:
        return today
    m = re.search(r"\bin (\d+) (day|days|week|weeks)\b", t)
    if m:
        n = int(m.group(1)) * (7 if m.group(2).startswith("week") else 1)
        return today + dt.timedelta(days=n)

    wd = next((WEEKDAYS[w] for w in tokens if w in WEEKDAYS), None)
    ordn = next((ORDINALS[w] for w in tokens if w in ORDINALS), None)
    mth = next((MONTHS[w] for w in tokens if w in MONTHS), None)
    year = next((int(w) for w in tokens if re.fullmatch(r"20\d\d", w)), None)

    # 3. 'first tuesday of next month', 'next month 1st tuesday', 'last friday of december'
    if wd is not None and ordn is not None:
        spec = True
        if re.search(r"\bnext month\b", t):
            y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        elif re.search(r"\bthis month\b", t):
            y, mo = today.year, today.month
        elif mth is not None:
            mo = mth
            y = year or (today.year if mth >= today.month else today.year + 1)
        else:
            spec = False
            y, mo = today.year, today.month
        d = _nth_weekday(y, mo, wd, ordn)
        if not spec and d <= today:
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
            d = _nth_weekday(y, mo, wd, ordn)
        return d

    # 4. '20 nov', 'nov 20th', '20th november 2026'
    if mth is not None:
        nums = [w for w in tokens if re.fullmatch(r"\d{1,2}(st|nd|rd|th)?", w)]
        if nums:
            day = int(re.match(r"\d+", nums[0]).group())
            if year:
                return _safe(year, mth, day)
            return _roll_year(today, mth, day)

    # 5. numeric 'dd/mm' or 'dd/mm/yyyy'
    m = re.search(r"\b(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?\b", t)
    if m:
        day, mo = int(m.group(1)), int(m.group(2))
        if m.group(3):
            y = int(m.group(3))
            y = y + 2000 if y < 100 else y
            return _safe(y, mo, day)
        return _roll_year(today, mo, day)

    # 6. weekday names
    if wd is not None:
        if re.search(r"\bnext\b", t):  # the weekday in the next calendar week (Mon-Sun)
            start = today + dt.timedelta(days=7 - today.weekday())
            return start + dt.timedelta(days=wd)
        delta = (wd - today.weekday()) % 7 or 7  # next upcoming one (never today)
        return today + dt.timedelta(days=delta)

    if "week" in tokens or "weekend" in tokens:
        raise ValueError("That is not a specific day. Ask for a day like 'next Tuesday' or '20 Nov'.")
    raise ValueError("Could not understand that date. Ask for a clear date like 'tomorrow', 'Tuesday' or '20 Nov'.")
