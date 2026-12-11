"""Google Calendar integration: free slots, booking (with Google Meet), cancel, reschedule."""
import os
import uuid
import datetime as dt
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import config

SCOPES = ["https://www.googleapis.com/auth/calendar"]
TZ = ZoneInfo(config.TIMEZONE)


def authorize():
    """Returns an authorized Calendar service. First run opens a browser for Google login."""
    creds = None
    if os.path.exists(config.TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(config.TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(config.CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(config.TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _parse(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ)


def _busy(service, start: dt.datetime, end: dt.datetime):
    """Busy periods from Google's free/busy API."""
    body = {
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "timeZone": config.TIMEZONE,
        "items": [{"id": config.CALENDAR_ID}],
    }
    res = service.freebusy().query(body=body).execute()
    cal = next(iter(res["calendars"].values()))
    return [(_parse(b["start"]), _parse(b["end"])) for b in cal.get("busy", [])]


def _busy_excluding(service, start, end, exclude_event_id):
    """Busy times in a window, ignoring one event (the meeting being moved)."""
    res = service.events().list(
        calendarId=config.CALENDAR_ID,
        timeMin=start.isoformat(),
        timeMax=end.isoformat(),
        singleEvents=True,
    ).execute()
    busy = []
    for ev in res.get("items", []):
        if ev.get("id") == exclude_event_id or ev.get("status") == "cancelled":
            continue
        if ev.get("transparency") == "transparent":
            continue
        s, e = ev["start"].get("dateTime"), ev["end"].get("dateTime")
        if not s or not e:  # all-day event -> treat the whole window as busy
            busy.append((start, end))
            continue
        busy.append((_parse(s), _parse(e)))
    return busy


def get_free_slots(date_str: str, duration_minutes: int | None = None):
    """Free start times (HH:MM) for a date inside working hours."""
    duration = duration_minutes or config.SLOT_MINUTES
    day = dt.date.fromisoformat(date_str)
    if day.weekday() in config.OFF_DAYS:
        return []
    start = dt.datetime.combine(day, dt.time(config.WORK_START), TZ)
    end = dt.datetime.combine(day, dt.time(config.WORK_END), TZ)
    busy = _busy(authorize(), start, end)
    now = dt.datetime.now(TZ)
    step = dt.timedelta(minutes=config.SLOT_MINUTES)
    dur = dt.timedelta(minutes=duration)
    slots, cur = [], start
    while cur + dur <= end:
        if cur > now and not any(cur < be and cur + dur > bs for bs, be in busy):
            slots.append(cur.strftime("%H:%M"))
        cur += step
    return slots


def book_meeting(start_str: str, duration_minutes: int, name: str, email: str, purpose: str = ""):
    """Creates the event, invites the attendee (Google sends the email) and adds a Meet link."""
    service = authorize()
    start = dt.datetime.fromisoformat(start_str)
    if start.tzinfo is None:
        start = start.replace(tzinfo=TZ)
    end = start + dt.timedelta(minutes=duration_minutes)

    if any(start < be and end > bs for bs, be in _busy(service, start, end)):
        raise ValueError("That slot is no longer free. Please choose another time.")

    event = {
        "summary": f"Meeting with {name}",
        "description": purpose or "Booked via scheduling chatbot",
        "start": {"dateTime": start.isoformat(), "timeZone": config.TIMEZONE},
        "end": {"dateTime": end.isoformat(), "timeZone": config.TIMEZONE},
        "attendees": [{"email": email, "displayName": name}],
        "conferenceData": {
            "createRequest": {
                "requestId": str(uuid.uuid4()),
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        },
        "reminders": {"useDefault": True},
    }
    created = (
        service.events()
        .insert(
            calendarId=config.CALENDAR_ID,
            body=event,
            sendUpdates="all",
            conferenceDataVersion=1,
        )
        .execute()
    )
    return {
        "event_id": created["id"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "attendee_email": email,
        "purpose": purpose,
        "link": created.get("htmlLink"),
        "meet_link": created.get("hangoutLink"),
    }


def cancel_event(event_id: str):
    """Deletes the event; Google emails a cancellation to the guest."""
    service = authorize()
    try:
        service.events().delete(
            calendarId=config.CALENDAR_ID, eventId=event_id, sendUpdates="all"
        ).execute()
    except HttpError as e:
        if e.resp.status not in (404, 410):  # already deleted is fine
            raise


def reschedule_event(event_id: str, start_str: str, duration_minutes: int):
    """Moves the event; Google emails an updated invite to the guest."""
    service = authorize()
    start = dt.datetime.fromisoformat(start_str)
    if start.tzinfo is None:
        start = start.replace(tzinfo=TZ)
    end = start + dt.timedelta(minutes=duration_minutes)

    if start < dt.datetime.now(TZ):
        raise ValueError("Cannot move a meeting to a time in the past.")
    if any(start < be and end > bs for bs, be in _busy_excluding(service, start, end, event_id)):
        raise ValueError("That new slot is not free. Please choose another time.")

    updated = service.events().patch(
        calendarId=config.CALENDAR_ID,
        eventId=event_id,
        body={
            "start": {"dateTime": start.isoformat(), "timeZone": config.TIMEZONE},
            "end": {"dateTime": end.isoformat(), "timeZone": config.TIMEZONE},
        },
        sendUpdates="all",
    ).execute()
    return {
        "event_id": event_id,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "link": updated.get("htmlLink"),
        "meet_link": updated.get("hangoutLink"),
    }