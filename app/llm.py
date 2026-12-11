"""LLM agent with tools, token limits, automatic LLM switching, and UI hints (buttons, time dropdown, card).

WHERE TO CHANGE THINGS
  - Click-through booking steps (calendar, dropdown, Yes/No) ... guided.py (no LLM, no tokens)
  - What the LLM says when the user TYPES ..... system_prompt() below
  - What the LLM is allowed to do (tools) ...... TOOLS below
  - Fixed messages ............................. NO_BOOKING_MSG, BUSY_MSG below
  - Menu buttons ............................... MENU_BUTTONS below (and MENU in static/index.html)
  - Working hours / off days / token limits .... .env
"""
import re
import json
import datetime as dt
from zoneinfo import ZoneInfo

from . import config, db, billing, calendar_service, email_service, llm_router, date_utils, guided

SESSIONS: dict[int, list] = {}
CHAT_TOKENS: dict[int, int] = {}
LAST_SLOTS: dict[int, dict] = {}
KEEP_MESSAGES = 14  # how much history is sent to the LLM (keeps token use low)

MENU_BUTTONS = ["Schedule an appointment", "Update my appointment", "Cancel my appointment", "Something else"]
FINISH_BUTTONS = ["I'm finished", "I need help with something else"]
# Only these labels may ever become buttons (the LLM cannot invent others, e.g. times or dates)
ALLOWED_BUTTONS = {b.lower(): b for b in MENU_BUTTONS + FINISH_BUTTONS + ["Yes", "No", "Start new chat"]}
BTN_RE = re.compile(r"BUTTONS:[^\n]*", re.IGNORECASE)
CHOOSE_RE = re.compile(r"^i choose (\d{1,2}:\d{2}) on (\d{4}-\d{2}-\d{2})$", re.IGNORECASE)

NO_BOOKING_MSG = {
    "update my appointment": "You don't have any upcoming appointments to update.",
    "cancel my appointment": "You don't have any upcoming appointments to cancel.",
}

BUSY_MSG = "The AI service is busy right now (all LLMs are rate limited). Please wait about a minute and try again."


class RateLimited(Exception):
    pass


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_free_slots",
            "description": (
                "Look up free times on a date. Pass the date EXACTLY as the user wrote it "
                "(e.g. 'tomorrow', 'next tuesday', 'next month 1st tuesday', '20 Nov'). "
                "The tool works out the real date itself. Never convert dates yourself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date_text": {"type": "string", "description": "The user's own words for the date"},
                    "duration_minutes": {"type": "integer"},
                },
                "required": ["date_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_meeting",
            "description": "Book a meeting. Only after the user confirmed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": "YYYY-MM-DDTHH:MM"},
                    "duration_minutes": {"type": "integer"},
                    "name": {"type": "string"},
                    "email": {"type": "string"},
                    "purpose": {"type": "string"},
                },
                "required": ["start", "duration_minutes", "name", "email"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_my_bookings",
            "description": "List the user's upcoming meetings with booking_id.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_meeting",
            "description": "Cancel a meeting. Only after the user confirmed.",
            "parameters": {
                "type": "object",
                "properties": {"booking_id": {"type": "integer"}},
                "required": ["booking_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_meeting",
            "description": "Move a meeting to a new time. Only after the user confirmed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_id": {"type": "integer"},
                    "new_start": {"type": "string", "description": "YYYY-MM-DDTHH:MM"},
                    "duration_minutes": {"type": "integer"},
                },
                "required": ["booking_id", "new_start"],
            },
        },
    },
]


def system_prompt(user: dict) -> str:
    now = dt.datetime.now(ZoneInfo(config.TIMEZONE))
    return f"""You are a friendly appointment-scheduling assistant.
Today is {now.strftime('%A, %Y-%m-%d')}, {now.strftime('%H:%M')} ({config.TIMEZONE}). Hours {config.WORK_START}:00-{config.WORK_END}:00, {config.SLOT_MINUTES}-min slots.
User: {user['name']} <{user['email']}> (name and email already known).
Menu: "Schedule an appointment"=new booking; "Update my appointment"=reschedule; "Cancel my appointment"=cancel; "Something else"=ask what they need; "I'm finished"=short goodbye; "I need help with something else"=ask what they need.
DATES: NEVER work out or guess a date or weekday yourself. As soon as the user gives a date in ANY form (tomorrow, Tuesday, next month 1st tuesday, 20 Nov ...), call get_free_slots with date_text = their exact words. The tool finds the real date and the screen shows the times, so write nothing after it. If the tool returns an error, ask the user for a clearer date.
BOOKING: need date, time, duration (default {config.SLOT_MINUTES}). Never ask for a purpose. Ask only what is missing, one short question. If the date is missing ask: Which date would you like? (e.g. tomorrow, Tuesday, 20 Nov). Never say "please pick a time" before calling get_free_slots. When the user says "I choose HH:MM on <date>", repeat that exact date and weekday, summarise date, time, duration, ask to confirm, then call book_meeting after they say yes.
CANCEL/RESCHEDULE: first call list_my_bookings (none -> say so and stop). If several, ask which one. Cancel: state the meeting, ask to confirm, then cancel_meeting. Reschedule: ask the new date, call get_free_slots, user picks a time, confirm old->new, then reschedule_meeting. Use only booking_id values from list_my_bookings.
BUTTONS: only when your reply is a question asking for confirmation, end with a final line: BUTTONS: Yes | No. Never use buttons for dates or times. Never write BUTTONS anywhere else.
Plain text only, no markdown. Short replies. Reply in the user's language."""


def _minutes_between(start_iso: str, end_iso: str) -> int:
    return int((dt.datetime.fromisoformat(end_iso) - dt.datetime.fromisoformat(start_iso)).total_seconds() // 60)


def _nice(iso: str) -> str:
    try:
        return dt.datetime.fromisoformat(iso).strftime("%A, %d %b at %H:%M")
    except Exception:
        return iso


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


def run_tool(user: dict, name: str, args: dict, ui: dict):
    try:
        if name == "get_free_slots":
            today = dt.datetime.now(ZoneInfo(config.TIMEZONE)).date()
            raw = args.get("date_text") or args.get("date") or ""
            d = date_utils.parse_date(raw, today)  # date math is done in code, not by the LLM
            if d < today:
                return json.dumps({"error": f"{date_utils.pretty(d)} is in the past. Ask for a future date."})
            pretty = date_utils.pretty(d)
            slots = calendar_service.get_free_slots(d.isoformat(), args.get("duration_minutes"))
            ui.pop("slots", None)
            ui.pop("no_slots", None)
            if slots:
                ui["slots"] = {"date": d.isoformat(), "pretty": pretty, "times": slots}
                return json.dumps({"date": d.isoformat(), "pretty": pretty, "free_times": len(slots)})
            ui["no_slots"] = {"pretty": pretty, "closed": d.weekday() in config.OFF_DAYS}
            return json.dumps({"date": d.isoformat(), "pretty": pretty, "free_times": 0})

        if name == "book_meeting":
            ev = calendar_service.book_meeting(
                args["start"],
                int(args.get("duration_minutes") or config.SLOT_MINUTES),
                args["name"],
                args["email"],
                args.get("purpose") or "Appointment",
            )
            db.save_booking(user["id"], ev)
            ev["email_sent"] = email_service.send_confirmation(args["email"], args["name"], ev)
            ui.pop("slots", None)
            LAST_SLOTS.pop(user["id"], None)
            ui["card"] = {"title": "Your appointment is confirmed!", "start": ev["start"],
                          "end": ev["end"], "meet_link": ev.get("meet_link")}
            ui["buttons"] = FINISH_BUTTONS
            ui["final"] = "Done."
            return json.dumps(ev)

        if name == "list_my_bookings":
            items = [
                {"booking_id": b["id"], "start": b["start"], "end": b["end"]}
                for b in _upcoming(user)
            ]
            if not items:
                ui["buttons"] = ["Schedule an appointment"]
                return json.dumps({"upcoming_bookings": [],
                                   "note": "No upcoming appointments. Tell the user; do not ask for a date."})
            return json.dumps({"upcoming_bookings": items})

        if name == "cancel_meeting":
            b = db.get_booking(user["id"], int(args["booking_id"]))
            if not b:
                return json.dumps({"error": "Booking not found for this user."})
            calendar_service.cancel_event(b["event_id"])
            db.mark_cancelled(b["id"])
            LAST_SLOTS.pop(user["id"], None)
            ui["buttons"] = FINISH_BUTTONS
            ui["final"] = (f"Your appointment on {_nice(b['start'])} has been cancelled. "
                           "A cancellation email has been sent.\n\nIs there anything else I can help you with?")
            return json.dumps({"cancelled": True})

        if name == "reschedule_meeting":
            b = db.get_booking(user["id"], int(args["booking_id"]))
            if not b:
                return json.dumps({"error": "Booking not found for this user."})
            duration = int(args.get("duration_minutes") or _minutes_between(b["start"], b["end"]))
            ev = calendar_service.reschedule_event(b["event_id"], args["new_start"], duration)
            db.update_booking_time(b["id"], ev["start"], ev["end"])
            ui.pop("slots", None)
            LAST_SLOTS.pop(user["id"], None)
            ui["card"] = {"title": "Your appointment is rescheduled!", "start": ev["start"],
                          "end": ev["end"], "meet_link": ev.get("meet_link")}
            ui["buttons"] = FINISH_BUTTONS
            ui["final"] = "Done."
            return json.dumps({"rescheduled": True})

        return json.dumps({"error": "unknown tool"})
    except Exception as e:
        return json.dumps({"error": str(e)})


def _trim(history: list):
    """Keeps only the recent messages, starting at a plain user message so tool pairs stay valid."""
    if len(history) <= KEEP_MESSAGES:
        return history
    for i in range(len(history) - KEEP_MESSAGES + 2, len(history)):
        m = history[i]
        if m["role"] == "user" and isinstance(m.get("content"), str):
            return history[i:]
    return history


def _call_llm(messages: list) -> dict:
    """Goes through the LLM chain (see llm_router.py): if one LLM is used up or rate limited,
    the next one answers."""
    try:
        data, _name = llm_router.call(messages, TOOLS)
    except llm_router.AllBusy:
        raise RateLimited()
    return data


def extract_buttons(reply: str):
    """Removes any 'BUTTONS: ...' text (even mid-sentence) and returns only allowed labels."""
    reply = reply or ""
    labels = []
    for m in BTN_RE.finditer(reply):
        for part in m.group(0).split(":", 1)[1].split("|"):
            label = ALLOWED_BUTTONS.get(part.strip().lower())
            if label and label not in labels:
                labels.append(label)
    clean = BTN_RE.sub("", reply)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, labels[:4]


def reset(user: dict):
    SESSIONS.pop(user["id"], None)
    CHAT_TOKENS.pop(user["id"], None)
    LAST_SLOTS.pop(user["id"], None)
    guided.clear(user)


def chat(user: dict, text: str) -> dict:
    text = (text or "").strip()[: config.MAX_USER_MESSAGE_CHARS]
    if not text:
        return {"reply": "Please type a message.", "usage": {}, "ui": {}}

    # Click-through steps (menu, calendar, time dropdown, Yes/No) are handled in code: no LLM, no tokens
    g = guided.handle(user, text)
    if g is not None:
        gh = _trim(SESSIONS.setdefault(user["id"], []))
        SESSIONS[user["id"]] = gh
        gh.append({"role": "user", "content": text})
        gh.append({"role": "assistant", "content": g["reply"]})
        return {"reply": g["reply"], "usage": {}, "ui": g["ui"]}

    billing.ensure_credit(user)
    if CHAT_TOKENS.get(user["id"], 0) >= config.MAX_TOKENS_PER_CHAT:
        return {
            "reply": "This chat has reached its token limit. Please start a new chat.",
            "usage": {},
            "ui": {"buttons": ["Start new chat"]},
        }

    history = _trim(SESSIONS.setdefault(user["id"], []))
    SESSIONS[user["id"]] = history

    # Update / Cancel with nothing booked: answer directly (no LLM call, no tokens)
    key = text.lower()
    if key in NO_BOOKING_MSG and not _upcoming(user):
        reply = NO_BOOKING_MSG[key] + " Would you like to schedule one?"
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "usage": {}, "ui": {"buttons": ["Schedule an appointment"]}}

    # Time picked from the dropdown: give the LLM the real weekday so it never has to guess it
    m = CHOOSE_RE.match(text)
    if m:
        try:
            d = dt.date.fromisoformat(m.group(2))
            text = f"I choose {m.group(1)} on {date_utils.pretty(d)} ({m.group(2)})"
        except ValueError:
            pass

    base_len = len(history)  # everything after this belongs to the current turn
    history.append({"role": "user", "content": text})

    tin = tout = 0
    reply = ""
    ui: dict = {}
    empty_retries = 0
    nudge: list = []
    try:
        for _ in range(6):
            if tin + tout >= config.MAX_TOKENS_PER_MESSAGE:
                del history[base_len:]
                reply = "That took too many steps. Please try a shorter request."
                ui = {}
                break

            messages = [{"role": "system", "content": system_prompt(user)}] + history + nudge
            data = _call_llm(messages)
            u = data.get("usage", {})
            tin += u.get("prompt_tokens", 0)
            tout += u.get("completion_tokens", 0)

            msg = data["choices"][0]["message"]
            tool_calls = msg.get("tool_calls") or []
            assistant = {"role": "assistant", "content": msg.get("content") or ""}
            if tool_calls:
                assistant["tool_calls"] = tool_calls
            history.append(assistant)

            if not tool_calls:
                reply = msg.get("content") or ""
                if not reply.strip() and empty_retries < 1:
                    # LLM returned nothing: drop the empty message and ask once more
                    empty_retries += 1
                    history.pop()
                    nudge = [{"role": "user", "content": "Reply to my last message in one short sentence."}]
                    continue
                break
            nudge = []

            for tc in tool_calls:
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except Exception:
                    args = {}
                out = run_tool(user, tc["function"]["name"], args, ui)
                history.append({"role": "tool", "tool_call_id": tc["id"], "content": out})

            # book / cancel / reschedule succeeded: reply from code, no extra LLM call
            if "final" in ui:
                reply = ui.pop("final")
                history.append({"role": "assistant", "content": reply})
                break

            # times found (or none): the reply is written by code, so the date can never be wrong
            if "slots" in ui or "no_slots" in ui:
                if "slots" in ui:
                    reply = f"Here are the available times for {ui['slots']['pretty']}. Please pick one."
                else:
                    ns = ui.pop("no_slots")
                    what = "We are closed on" if ns["closed"] else "There are no free times on"
                    reply = f"{what} {ns['pretty']}. Please choose another date."
                history.append({"role": "assistant", "content": reply})
                break
    except RateLimited:
        del history[base_len:]  # clean undo: the user can simply tap the same button again
        reply = BUSY_MSG
        ui = {}
    except Exception as e:
        del history[base_len:]
        reply = f"Sorry, something went wrong: {e}"
        ui = {}
    finally:
        usage = billing.record_usage(user["id"], tin, tout)
        CHAT_TOKENS[user["id"]] = CHAT_TOKENS.get(user["id"], 0) + tin + tout

    reply, labels = extract_buttons(reply)
    # Yes/No (and other) buttons only when the reply really is a question
    if "buttons" not in ui and labels and "slots" not in ui and "?" in reply:
        ui["buttons"] = labels

    if "slots" in ui:
        LAST_SLOTS[user["id"]] = ui["slots"]
    elif ("buttons" not in ui and "card" not in ui and user["id"] in LAST_SLOTS and "?" not in reply
          and re.search(r"available|pick|choose a time|select a time", reply, re.IGNORECASE)):
        ui["slots"] = LAST_SLOTS[user["id"]]  # user typed a time that is not free: show the dropdown again

    return {"reply": reply or "Sorry, something went wrong. Please try again.", "usage": usage, "ui": ui}
