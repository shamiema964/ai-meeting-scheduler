# Scheduling Chatbot (B2C)

Chatbot jo users se meeting ki details leta hai (slot fill), Google Calendar se free slots check karta hai,
meeting book karta hai, email invite bhejta hai, aur har LLM call ke tokens ke hisaab se user ko charge karta hai.

## Flow
User -> Chat UI -> FastAPI -> LLM (Claude + tools) -> Google Calendar (free slots / book) -> Email invite
                                   |
                                   +-> Billing (tokens x price x markup -> user balance)

## Setup
1. `.env.example` ko `.env` banao aur `ANTHROPIC_API_KEY` daalo (prices bhi verify karo).
2. Google Calendar:
   - console.cloud.google.com -> new project -> enable "Google Calendar API"
   - OAuth consent screen (External, apna email test user) -> Credentials -> Create OAuth client ID -> "Desktop app"
   - JSON download karke project folder me `credentials.json` naam se rakho
3. `.\run.ps1` chalao. Pehli baar browser khulega, Google login karo (token.json ban jayega).
4. Browser: http://localhost:8000

## API
- POST /api/register        {email, name}  -> user + free credit
- POST /api/chat            {email, message} -> reply + token usage + charge
- GET  /api/usage/{email}   total tokens / charge / balance
- GET  /api/bookings/{email}
- GET  /api/slots?date=YYYY-MM-DD
- POST /api/topup           header X-Admin-Key, {email, amount_usd}

## Files
- app/llm.py              LLM agent, slot filling, tool calling, token count
- app/calendar_service.py Google Calendar free slots + booking + Meet link
- app/billing.py          token cost, markup, balance, usage ledger
- app/email_service.py    optional SMTP confirmation
- app/db.py               SQLite (users, usage, bookings)
- static/index.html       chat UI