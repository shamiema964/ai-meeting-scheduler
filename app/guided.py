"""Guided booking flow: the user clicks (menu buttons, calendar date picker, time dropdown, Yes/No)
instead of typing full sentences. It runs in plain code, so it needs no LLM call and uses no tokens.
Anything the user types that does not fit a step is passed on to the LLM (see llm.py)."""
import os
import re
import datetime as dt
from zoneinfo import ZoneInfo

from . import config, db, calendar_service, email_service, date_utils

STATE: dict[int, dict] = {}
DAYS_AHEAD = int(os.getenv("BOOKING_DAYS_AHEAD", "60"))  # how far ahead the calendar lets people pick

MENU = ["Schedule an appointment", "Update my appointment", "Cancel my appointment", "Something else"]
FINISH = ["I'm finished", "I need help with something else"]

PICK_DATE_RE = re.compile(r"^i pick date (\d{4}-\d{2}-\d{2})$", re.IGNORECASE)
CHOOSE_RE = re.compile(r"^i choose (\d{1,2}:\d{2}) on (\d{4}-\d{2}-\d{2})$", re.IGNORECASE)
SELECT_RE = re.compile(r"^i select booking (\d+)$", re.IGNORECASE)
TIME_RE = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", re.IGNORECASE)
YES = {"yes", "y", "yep", "yeah", "ok", "okay", "confirm", "sure"}
NO = {"no", "n", "nope"}


def clear(user: dict):
    STATE.pop(user["id"], None)


# ---------------------------------------------------------------- helpers
def _today() -> dt.date:
    return dt.datetime.now(ZoneInfo(config.TIMEZONE)).date()


def _t12(hhmm: str) -> str:
    h, m = (int(x) for x in hhmm.split(":"))
    return f"{(h + 11) % 12 + 1}:{m:02d} {'PM' if h >= 12 else 'AM'}"


def _nice(iso: str) -> str:
    d = dt.datetime.fromisoformat(iso)
    return f"{d.strftime('%A, %d %b')} at {_t12(d.strftime('%H:%M'))}"


def _short(iso: str) -> str:
    d = dt.datetime.fromisoformat(iso)
    return f"{d.strftime('%a, %d %b')} at {_t12(d.strftime('%H:%M'))}"


def _minutes(start_iso: str, end_iso: str) -> int:
    return int((dt.datetime.fromisoformat(end_iso) - dt.datetime.fromisoformat(start_iso)).total_seconds() // 60)


def _upcoming(user: dict) -> list:
    now = dt.datetime.now(ZoneInfo(config.TIMEZONE))
    out = []
    for b in db.list_active_bookings(user["id"]):
        try:
            if dt.datetime.fromisoformat(b["start"]) >= now:
                out.append(b)
        except Exception:
            continue
    return out


def _datepicker() -> dict:
    today = _today()
    return {
        "min": today.isoformat(),
        "max": (today + dt.timedelta(days=DAYS_AHEAD)).isoformat(),
        "off_days": list(config.OFF_DAYS),
    }


def _res(reply: str, ui: dict | None = None) -> dict:
    return {"reply": reply, "ui": ui or {}}


def _ask_date(text: str) -> dict:
    return _res(text, {"datepicker": _datepicker()})


def _parse_time(text: str):
    m = TIME_RE.match(text.strip())
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if mi > 59 or h > 23:
        return None
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if not ap and 1 <= h < config.WORK_START:
        h += 12  # "3" means 3 PM during working hours
    return f"{h:02d}:{mi:02d}"


# ---------------------------------------------------------------- flow starts
def _start_book(uid: int) -> dict:
    STATE[uid] = {"flow": "book", "step": "date"}
    return _ask_date("Which date would you like? Please pick a date below.")


def _start_update(user: dict) -> dict:
    ups = _upcoming(user)
    if not ups:
        STATE.pop(user["id"], None)
        return _res("You don't have any upcoming appointments to update. Would you like to schedule one?",
                    {"buttons": ["Schedule an appointment"]})
    if len(ups) == 1:
        b = ups[0]
        STATE[user["id"]] = {"flow": "resched", "step": "date", "booking_id": b["id"]}
        return _ask_date(f"Your appointment is on {_nice(b['start'])}. Which new date would you like?")
    STATE[user["id"]] = {"flow": "resched", "step": "pick"}
    return _res("Which appointment would you like to update?", {"options": _options(ups)})


def _start_cancel(user: dict) -> dict:
    ups = _upcoming(user)
    if not ups:
        STATE.pop(user["id"], None)
        return _res("You don't have any upcoming appointments to cancel. Would you like to schedule one?",
                    {"buttons": ["Schedule an appointment"]})
    if len(ups) == 1:
        b = ups[0]
        STATE[user["id"]] = {"flow": "cancel", "step": "confirm", "booking_id": b["id"]}
        return _res(f"Do you want to cancel your appointment on {_nice(b['start'])}?", {"buttons": ["Yes", "No"]})
    STATE[user["id"]] = {"flow": "cancel", "step": "pick"}
    return _res("Which appointment would you like to cancel?", {"options": _options(ups)})


def _options(ups: list) -> list:
    return [{"label": _short(b["start"]), "value": f"I select booking {b['id']}"} for b in ups[:8]]


# ---------------------------------------------------------------- steps
def _show_slots(user: dict, st: dict, d: dt.date) -> dict:
    today = _today()
    if d < today:
        return _ask_date("That date has already passed. Please pick another date.")
    if d > today + dt.timedelta(days=DAYS_AHEAD):
        return _ask_date(f"I can only book up to {DAYS_AHEAD} days ahead. Please pick an earlier date.")

    duration = config.SLOT_MINUTES
    if st["flow"] == "resched":
        b = db.get_booking(user["id"], st.get("booking_id", 0))
        if not b:
            STATE.pop(user["id"], None)
            return _res("I can't find that appointment any more.", {"buttons": FINISH})
        duration = _minutes(b["start"], b["end"])

    pretty = date_utils.pretty(d)
    try:
        slots = calendar_service.get_free_slots(d.isoformat(), duration)
    except Exception as e:
        return _res(f"Sorry, I couldn't check the calendar right now: {e}")

    st["step"] = "date"
    if not slots:
        what = "We are closed on" if d.weekday() in config.OFF_DAYS else "There are no free times on"
        return _ask_date(f"{what} {pretty}. Please pick another date.")

    st.update(step="time", date=d.isoformat(), times=slots)
    return _res(f"Here are the available times for {pretty}. Please pick one.",
                {"slots": {"date": d.isoformat(), "pretty": pretty, "times": slots}})


def _confirm(user: dict, st: dict, hhmm: str) -> dict:
    if hhmm not in st.get("times", []):
        return _res("That time is not free. Please pick one of the available times.",
                    {"slots": {"date": st["date"], "pretty": date_utils.pretty(dt.date.fromisoformat(st["date"])),
                               "times": st["times"]}})
    st["time"] = hhmm
    st["step"] = "confirm"
    pretty = date_utils.pretty(dt.date.fromisoformat(st["date"]))
    if st["flow"] == "book":
        return _res(f"Please confirm your appointment:\n{pretty} at {_t12(hhmm)} ({config.SLOT_MINUTES} minutes).\n\nShall I book it?",
                    {"buttons": ["Yes", "No"]})
    b = db.get_booking(user["id"], st.get("booking_id", 0))
    if not b:
        STATE.pop(user["id"], None)
        return _res("I can't find that appointment any more.", {"buttons": FINISH})
    return _res(f"Move your appointment from {_nice(b['start'])}\nto {pretty} at {_t12(hhmm)}?",
                {"buttons": ["Yes", "No"]})


def _do_confirm(user: dict, st: dict) -> dict:
    uid = user["id"]
    flow = st["flow"]
    try:
        if flow == "book":
            ev = calendar_service.book_meeting(
                f"{st['date']}T{st['time']}", config.SLOT_MINUTES, user["name"], user["email"], "Appointment")
            db.save_booking(uid, ev)
            email_service.send_confirmation(user["email"], user["name"], ev)
            STATE.pop(uid, None)
            return _res("Done.", {"card": {"title": "Your appointment is confirmed!", "start": ev["start"],
                                           "end": ev["end"], "meet_link": ev.get("meet_link")},
                                  "buttons": FINISH})

        b = db.get_booking(uid, st.get("booking_id", 0))
        if not b:
            STATE.pop(uid, None)
            return _res("I can't find that appointment any more.", {"buttons": FINISH})

        if flow == "resched":
            ev = calendar_service.reschedule_event(
                b["event_id"], f"{st['date']}T{st['time']}", _minutes(b["start"], b["end"]))
            db.update_booking_time(b["id"], ev["start"], ev["end"])
            STATE.pop(uid, None)
            return _res("Done.", {"card": {"title": "Your appointment is rescheduled!", "start": ev["start"],
                                           "end": ev["end"], "meet_link": ev.get("meet_link")},
                                  "buttons": FINISH})

        # cancel
        calendar_service.cancel_event(b["event_id"])
        db.mark_cancelled(b["id"])
        STATE.pop(uid, None)
        return _res(f"Your appointment on {_nice(b['start'])} has been cancelled. "
                    "A cancellation email has been sent.\n\nIs there anything else I can help you with?",
                    {"buttons": FINISH})
    except ValueError as e:  # slot taken in the meantime, time in the past, ...
        st["step"] = "date"
        return _ask_date(f"{e} Please pick another date.")
    except Exception as e:
        STATE.pop(uid, None)
        return _res(f"Sorry, something went wrong: {e}", {"buttons": FINISH})


# ---------------------------------------------------------------- entry point
def handle(user: dict, text: str):
    """Returns {"reply", "ui"} when this message belongs to the guided flow, otherwise None
    (then the LLM answers)."""
    uid = user["id"]
    key = text.strip().lower()
    st = STATE.get(uid)

    # menu / finish buttons (also work if typed exactly)
    if key == "schedule an appointment":
        return _start_book(uid)
    if key == "update my appointment":
        return _start_update(user)
    if key == "cancel my appointment":
        return _start_cancel(user)
    if key == "something else":
        STATE.pop(uid, None)
        return _res("Sure! Type your question below, or choose one of these options:",
                    {"buttons": MENU[:3]})
    if key == "i'm finished":
        STATE.pop(uid, None)
        return _res("Thank you! Have a great day.", {"buttons": ["Start new chat"]})
    if key == "i need help with something else":
        STATE.pop(uid, None)
        return _res("How can I assist you today? Please choose one of the options below:", {"buttons": MENU})

    if st:
        step = st.get("step")

        m = SELECT_RE.match(text.strip())
        if m and step == "pick":
            bid = int(m.group(1))
            b = db.get_booking(uid, bid)  # must belong to this user
            if not b:
                STATE.pop(uid, None)
                return _res("I can't find that appointment.", {"buttons": FINISH})
            st["booking_id"] = bid
            if st["flow"] == "cancel":
                st["step"] = "confirm"
                return _res(f"Do you want to cancel your appointment on {_nice(b['start'])}?",
                            {"buttons": ["Yes", "No"]})
            st["step"] = "date"
            return _ask_date(f"Your appointment is on {_nice(b['start'])}. Which new date would you like?")

        m = PICK_DATE_RE.match(text.strip())
        if m and st["flow"] in ("book", "resched") and step in ("date", "time", "confirm"):
            try:
                d = dt.date.fromisoformat(m.group(1))
            except ValueError:
                return _ask_date("That is not a valid date. Please pick another date.")
            return _show_slots(user, st, d)

        m = CHOOSE_RE.match(text.strip())
        if m and step == "time" and m.group(2) == st.get("date"):
            return _confirm(user, st, m.group(1).zfill(5))

        if step == "confirm":
            if key in YES:
                return _do_confirm(user, st)
            if key in NO:
                if st["flow"] == "cancel":
                    STATE.pop(uid, None)
                    return _res("No problem, your appointment has not been cancelled.\n\nIs there anything else I can help you with?",
                                {"buttons": FINISH})
                st["step"] = "date"
                return _ask_date("No problem. Please pick another date.")

        if step == "date" and st["flow"] in ("book", "resched"):  # typed date, e.g. "tomorrow"
            try:
                return _show_slots(user, st, date_utils.parse_date(text, _today()))
            except ValueError:
                pass

        if step == "time":  # typed time, e.g. "3pm"
            hhmm = _parse_time(text)
            if hhmm:
                return _confirm(user, st, hhmm)

    STATE.pop(uid, None)  # something else was typed: leave the guided flow, the LLM takes over
    return None
