import os
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, billing, llm, calendar_service

app = FastAPI(title="Scheduling Chatbot")
db.init()

STATIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class RegisterIn(BaseModel):
    email: str
    name: str


class ChatIn(BaseModel):
    email: str
    message: str


class TopUpIn(BaseModel):
    email: str
    amount_usd: float


def _user(email: str):
    u = db.get_user(email)
    if not u:
        raise HTTPException(404, "User not found. Register first.")
    return u


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


@app.post("/api/register")
def register(body: RegisterIn):
    u = db.get_user(body.email) or db.create_user(body.email, body.name, config.FREE_CREDIT_USD)
    return u


@app.post("/api/chat")
def chat(body: ChatIn):
    u = _user(body.email)
    try:
        return llm.chat(u, body.message)
    except billing.InsufficientCredit as e:
        raise HTTPException(402, str(e))


@app.get("/api/usage/{email}")
def usage(email: str):
    u = _user(email)
    return billing.usage_summary(u["id"])


@app.get("/api/bookings/{email}")
def bookings(email: str):
    u = _user(email)
    return db.list_bookings(u["id"])


@app.get("/api/slots")
def slots(date: str, duration: int | None = None):
    """Direct slot lookup, e.g. /api/slots?date=2026-11-17"""
    return {"date": date, "free_slots": calendar_service.get_free_slots(date, duration)}


@app.post("/api/topup")
def topup(body: TopUpIn, x_admin_key: str = Header(default="")):
    if x_admin_key != config.ADMIN_KEY:
        raise HTTPException(403, "Bad admin key")
    _user(body.email)
    return billing.top_up(body.email, body.amount_usd)



class EmailIn(BaseModel):
    email: str


@app.post("/api/reset")
def reset_chat(body: EmailIn):
    u = _user(body.email)
    llm.reset(u)
    return {"ok": True}



from . import llm_router


@app.get("/api/llm")
def llm_status():
    return llm_router.status()