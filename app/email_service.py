"""Optional SMTP confirmation email. Google Calendar already emails the invite to the attendee."""
import smtplib
from email.message import EmailMessage
from . import config


def send_confirmation(to_email: str, name: str, event: dict) -> bool:
    if not (config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASSWORD):
        return False
    msg = EmailMessage()
    msg["Subject"] = "Your meeting is confirmed"
    msg["From"] = config.SMTP_FROM
    msg["To"] = to_email
    msg.set_content(
        f"Hi {name},\n\nYour meeting is booked.\n"
        f"Start: {event['start']}\nEnd: {event['end']}\n"
        f"Google Meet: {event.get('meet_link') or 'n/a'}\n"
        f"Calendar: {event.get('link')}\n\nSee you there!"
    )
    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
            s.starttls()
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)
        return True
    except Exception as e:  # never break booking because of email
        print("email error:", e)
        return False