"""Token based charging: every LLM call is metered and charged to the user's balance."""
from . import config, db


class InsufficientCredit(Exception):
    pass


def provider_cost(input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * config.INPUT_COST_PER_MTOK + output_tokens * config.OUTPUT_COST_PER_MTOK
    ) / 1_000_000


def charge_for(input_tokens: int, output_tokens: int) -> float:
    return provider_cost(input_tokens, output_tokens) * (1 + config.MARKUP)


def ensure_credit(user: dict):
    fresh = db.get_user(user["email"])
    if not fresh or fresh["balance_usd"] <= 0:
        raise InsufficientCredit("Your credit is finished. Please top up to continue.")


def record_usage(user_id: int, input_tokens: int, output_tokens: int) -> dict:
    cost = provider_cost(input_tokens, output_tokens)
    charge = charge_for(input_tokens, output_tokens)
    with db.conn() as c:
        c.execute(
            "INSERT INTO usage(user_id,input_tokens,output_tokens,provider_cost,charge) VALUES(?,?,?,?,?)",
            (user_id, input_tokens, output_tokens, cost, charge),
        )
        c.execute("UPDATE users SET balance_usd = balance_usd - ? WHERE id=?", (charge, user_id))
        bal = c.execute("SELECT balance_usd FROM users WHERE id=?", (user_id,)).fetchone()[0]
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "charge_usd": round(charge, 6),
        "balance_usd": round(bal, 6),
    }


def usage_summary(user_id: int) -> dict:
    with db.conn() as c:
        r = c.execute(
            "SELECT COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o, "
            "COALESCE(SUM(charge),0) ch, COUNT(*) n FROM usage WHERE user_id=?",
            (user_id,),
        ).fetchone()
        bal = c.execute("SELECT balance_usd FROM users WHERE id=?", (user_id,)).fetchone()[0]
    return {
        "calls": r["n"],
        "input_tokens": r["i"],
        "output_tokens": r["o"],
        "total_tokens": r["i"] + r["o"],
        "total_charged_usd": round(r["ch"], 6),
        "balance_usd": round(bal, 6),
    }


def top_up(email: str, amount: float) -> dict:
    with db.conn() as c:
        c.execute("UPDATE users SET balance_usd = balance_usd + ? WHERE email=?", (amount, email.lower().strip()))
    return db.get_user(email)