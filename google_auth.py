"""Run once: opens browser, you log in to Google, token.json is saved."""
from app.calendar_service import authorize

authorize()
print("Google Calendar connected. token.json saved.")