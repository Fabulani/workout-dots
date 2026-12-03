"""Lean Telegram bot: one-tap daily workout check-ins, dot-matrix progress, body measurements."""
import calendar
import html
import logging
import os
import sqlite3
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

TZ = ZoneInfo(os.getenv("TIMEZONE", "Europe/Helsinki"))
PROMPT_AT = time.fromisoformat(os.getenv("PROMPT_AT", "19:00")).replace(tzinfo=TZ)
SUMMARY_AT = time.fromisoformat(os.getenv("SUMMARY_AT", "21:30")).replace(tzinfo=TZ)
DB_PATH = os.getenv("DB_PATH", "checkins.db")
DONE, MISS, LATER = "●", "·", "○"
MONTH_COLS = 3  # people side by side in the monthly view (keeps it phone-width)
MAX_MISSED = 7  # most days the startup catch-up will ask about in one message

db = sqlite3.connect(DB_PATH)
db.executescript("""
CREATE TABLE IF NOT EXISTS chats(chat_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members(chat_id INTEGER, user_id INTEGER, PRIMARY KEY(chat_id, user_id));
CREATE TABLE IF NOT EXISTS checkins(user_id INTEGER, day TEXT, PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS measurements(
  user_id INTEGER, day TEXT, kind TEXT, value REAL, PRIMARY KEY(user_id, day, kind));
CREATE TABLE IF NOT EXISTS prompts(chat_id INTEGER, day TEXT, PRIMARY KEY(chat_id, day));
""")


def today() -> date:
    return datetime.now(TZ).date()


# ---------- storage ----------

def seen(update: Update) -> None:
    """Remember the user's display name and that they belong to this chat."""
    u, c = update.effective_user, update.effective_chat
    db.execute("INSERT INTO users VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name",
               (u.id, u.first_name))
    db.execute("INSERT OR IGNORE INTO members VALUES(?,?)", (c.id, u.id))
    db.commit()


def people(chat_id: int) -> list[tuple[str, set[str]]]:
    """[(name, {iso days with a check-in})] for everyone seen in the chat."""
    rows = db.execute("SELECT u.user_id, u.name FROM members m JOIN users u USING(user_id) "
                      "WHERE m.chat_id=? ORDER BY u.name", (chat_id,)).fetchall()
    return [(name, {d for (d,) in db.execute("SELECT day FROM checkins WHERE user_id=?", (uid,))})
            for uid, name in rows]


def save(uid: int, kind: str, value: float) -> None:
    db.execute("INSERT OR REPLACE INTO measurements VALUES(?,?,?,?)",
               (uid, today().isoformat(), kind, value))
    db.commit()


def mark_sent(chat_id: int, d: date) -> None:
    db.execute("INSERT OR IGNORE INTO prompts VALUES(?,?)", (chat_id, d.isoformat()))
    db.commit()


def was_sent(chat_id: int, d: date) -> bool:
    return db.execute("SELECT 1 FROM prompts WHERE chat_id=? AND day=?",
                      (chat_id, d.isoformat())).fetchone() is not None


def missed_days(uid: int, now: date) -> list[date]:
    """The user's days without a check-in among the last MAX_MISSED days before `now`, oldest first."""
    done = {d for (d,) in db.execute("SELECT day FROM checkins WHERE user_id=?", (uid,))}
    days = [now - timedelta(i) for i in range(MAX_MISSED, 0, -1)]
    return [d for d in days if d.isoformat() not in done]


def avg(uid: int, kind: str, since: date, until: date) -> float | None:
    (v,) = db.execute("SELECT AVG(value) FROM measurements WHERE user_id=? AND kind=? AND day>? AND day<=?",
                      (uid, kind, since.isoformat(), until.isoformat())).fetchone()
    return v


# ---------- rendering ----------

def cell(d: date, done: set[str], now: date) -> str:
    return LATER if d > now else DONE if d.isoformat() in done else MISS


def pre(lines: list[str]) -> str:
    return "<pre>" + html.escape("\n".join(lines)) + "</pre>"


def render_week(ppl: list[tuple[str, set[str]]], now: date) -> str:
    start = now - timedelta(days=now.weekday())
    days = [start + timedelta(i) for i in range(7)]
    w = min(max([len(n) for n, _ in ppl] + [4]), 8)
    lines = [f"Week {start.isocalendar()[1]} · {start.day} {start:%b} – {days[-1].day} {days[-1]:%b}", "",
             " " * (w + 1) + " ".join("MTWTFSS")]
    for name, done in ppl:
        n = sum(d.isoformat() in done for d in days)
        lines.append(f"{name[:w]:<{w}} {' '.join(cell(d, done, now) for d in days)}  {n}")
    return pre(lines)


def render_month(ppl: list[tuple[str, set[str]]], now: date) -> str:
    weeks = calendar.Calendar().monthdatescalendar(now.year, now.month)
    in_month = [d for wk in weeks for d in wk if d.month == now.month]
    blocks = []
    for name, done in ppl:
        n = sum(d.isoformat() in done for d in in_month)
        rows = [f"{name[:7]:<7}", "MTWTFSS"]
        rows += ["".join(cell(d, done, now) if d.month == now.month else " " for d in wk) for wk in weeks]
        rows += [f"{n}/{len(in_month)}".ljust(7), f"Σ {len(done)}".ljust(7)]
        blocks.append(rows)
    lines = [f"{calendar.month_name[now.month]} {now.year}", ""]
    for i in range(0, len(blocks), MONTH_COLS):
        lines += ["   ".join(r).rstrip() for r in zip(*blocks[i:i + MONTH_COLS])] + [""]
    return pre(lines)


def prompt(chat_id: int, d: date) -> tuple[str, InlineKeyboardMarkup]:
    names = [n for n, done in people(chat_id) if d.isoformat() in done]
    status = "✅ " + ", ".join(names) if names else "Any movement counts. Tap when done."
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Done", callback_data=f"done:{d.isoformat()}")]])
    return f"💪 Workout today? ({d:%a} {d.day} {d:%b})\n{status}", kb


# ---------- handlers ----------

async def on_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    seen(update)
    d = date.fromisoformat(q.data.split(":", 1)[1])
    key = (q.from_user.id, d.isoformat())
    if db.execute("SELECT 1 FROM checkins WHERE user_id=? AND day=?", key).fetchone():
        db.execute("DELETE FROM checkins WHERE user_id=? AND day=?", key)
        note = "Check-in removed"
    else:
        db.execute("INSERT INTO checkins VALUES(?,?)", key)
        note = "Nice! ✅"
    db.commit()
    await q.answer(note)
    text, kb = prompt(q.message.chat.id, d)
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except BadRequest:  # e.g. "message is not modified"
        pass


def day_label(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


async def on_missed(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Record a back-filled day from the catch-up message and drop its button."""
    q = update.callback_query
    seen(update)
    iso = q.data.split(":", 1)[1]
    date.fromisoformat(iso)  # validate
    db.execute("INSERT OR IGNORE INTO checkins VALUES(?,?)", (q.from_user.id, iso))
    db.commit()
    await q.answer("Recorded ✅")
    rows = [r for r in q.message.reply_markup.inline_keyboard if r[0].callback_data != q.data]
    try:
        if rows:
            await q.edit_message_reply_markup(InlineKeyboardMarkup(rows))
        else:
            await q.edit_message_text("All caught up 💪")
    except BadRequest:
        pass


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    db.execute("INSERT OR IGNORE INTO chats VALUES(?)", (update.effective_chat.id,))
    db.commit()
    await update.message.reply_text(
        f"I'll ask here every day at {PROMPT_AT:%H:%M} ({TZ.key}). Tap ✅ when you've worked out (tap again to undo).\n"
        "/week · /month — progress\n/w 72.4 · /bf 18 · /m waist 70 — measurements\n/me — your numbers\n"
        "Tip: send measurements in a private chat with me if you'd rather keep them out of the group.")
    text, kb = prompt(update.effective_chat.id, today())
    await update.message.reply_text(text, reply_markup=kb)
    mark_sent(update.effective_chat.id, today())


async def cmd_missed(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    days = missed_days(update.effective_user.id, today())
    if not days:
        await update.message.reply_text(f"Nothing to catch up on: you're covered for the last {MAX_MISSED} days 💪")
        return
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(day_label(m), callback_data=f"missed:{m.isoformat()}")]
                               for m in days])
    await update.message.reply_text("Worked out on any of these days? Tap to record.", reply_markup=kb)


async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    db.execute("DELETE FROM chats WHERE chat_id=?", (update.effective_chat.id,))
    db.commit()
    await update.message.reply_text("Stopped daily prompts here. /start to resume.")


async def cmd_week(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    await update.message.reply_html(render_week(people(update.effective_chat.id), today()))


async def cmd_month(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    await update.message.reply_html(render_month(people(update.effective_chat.id), today()))


def parse(args: list[str], lo: float, hi: float) -> float:
    v = float(args[-1].replace(",", "."))  # accept 72,4 as well as 72.4
    if not lo <= v <= hi:
        raise ValueError
    return v


async def cmd_weight(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    try:
        v = parse(ctx.args, 20, 400)
    except (IndexError, ValueError):
        await update.message.reply_text("Usage: /w 72.4  (kg)")
        return
    uid, now = update.effective_user.id, today()
    save(uid, "weight", v)
    await update.message.reply_text(f"⚖️ {v:.1f} kg · 7-day avg {avg(uid, 'weight', now - timedelta(7), now):.1f} kg")


async def cmd_bodyfat(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    try:
        v = parse(ctx.args, 2, 70)
    except (IndexError, ValueError):
        await update.message.reply_text("Usage: /bf 18.5  (%)")
        return
    save(update.effective_user.id, "bodyfat", v)
    await update.message.reply_text(f"Body fat {v:.1f}% saved")


async def cmd_tape(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    try:
        part = ctx.args[0].lower()
        if len(ctx.args) != 2 or not part.isalpha() or len(part) > 12:
            raise ValueError
        v = parse(ctx.args, 5, 300)
    except (IndexError, ValueError):
        await update.message.reply_text("Usage: /m waist 70  (cm; any body part: biceps, thigh, chest…)")
        return
    save(update.effective_user.id, f"tape:{part}", v)
    await update.message.reply_text(f"📏 {part} {v:.1f} cm saved")


async def cmd_me(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    seen(update)
    uid, now = update.effective_user.id, today()
    lines = []
    last = db.execute("SELECT kind, value FROM measurements m WHERE user_id=? AND day=("
                      "SELECT MAX(day) FROM measurements WHERE user_id=m.user_id AND kind=m.kind) "
                      "ORDER BY kind", (uid,)).fetchall()
    latest = dict(last)
    if "weight" in latest:
        line = f"⚖️ {latest['weight']:.1f} kg"
        a7 = avg(uid, "weight", now - timedelta(7), now)
        if a7:
            line += f" · 7-day avg {a7:.1f}"
        a30 = avg(uid, "weight", now - timedelta(37), now - timedelta(30))
        if a7 and a30:
            line += f" · {a7 - a30:+.1f} vs a month ago"
        lines.append(line)
    if "bodyfat" in latest:
        lines.append(f"Body fat {latest['bodyfat']:.1f}%")
    lines += [f"📏 {k[5:]} {v:.1f} cm" for k, v in last if k.startswith("tape:")]
    (total,) = db.execute("SELECT COUNT(*) FROM checkins WHERE user_id=?", (uid,)).fetchone()
    (month,) = db.execute("SELECT COUNT(*) FROM checkins WHERE user_id=? AND day>=?",
                          (uid, now.replace(day=1).isoformat())).fetchone()
    lines.append(f"💪 {month} workouts this month · {total} all-time")
    await update.message.reply_text("\n".join(lines))


# ---------- scheduled jobs ----------

async def send_all(ctx: ContextTypes.DEFAULT_TYPE, make) -> None:
    for (chat_id,) in db.execute("SELECT chat_id FROM chats").fetchall():
        try:
            await make(chat_id)
        except Forbidden:  # bot was removed from the chat
            db.execute("DELETE FROM chats WHERE chat_id=?", (chat_id,))
            db.commit()
        except Exception:  # one bad chat shouldn't stop the others
            logging.exception("send failed for chat %s", chat_id)


async def daily_prompt(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    d = today()

    async def make(chat_id):
        if was_sent(chat_id, d):  # e.g. already sent by the startup catch-up
            return
        text, kb = prompt(chat_id, d)
        await ctx.bot.send_message(chat_id, text, reply_markup=kb)
        mark_sent(chat_id, d)
    await send_all(ctx, make)


async def catch_up(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """On startup: send today's prompt if its time already passed and it hasn't gone out."""
    d = today()
    late = datetime.now(TZ).timetz().replace(tzinfo=None) >= PROMPT_AT.replace(tzinfo=None)

    async def make(chat_id):
        if late and not was_sent(chat_id, d):
            text, kb = prompt(chat_id, d)
            await ctx.bot.send_message(chat_id, text, reply_markup=kb)
            mark_sent(chat_id, d)
    await send_all(ctx, make)


async def summaries(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    d = today()
    if d.weekday() == 6:  # Sunday
        await send_all(ctx, lambda c: ctx.bot.send_message(c, render_week(people(c), d), parse_mode="HTML"))
    if (d + timedelta(1)).day == 1:  # last day of the month
        await send_all(ctx, lambda c: ctx.bot.send_message(c, render_month(people(c), d), parse_mode="HTML"))


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("start", "Daily check-ins in this chat"), BotCommand("week", "This week's dots"),
        BotCommand("month", "This month's dots"), BotCommand("missed", "Check in on days you missed"),
        BotCommand("w", "Log weight in kg"),
        BotCommand("bf", "Log body fat %"), BotCommand("m", "Log a tape measurement in cm"),
        BotCommand("me", "Your numbers"), BotCommand("stop", "Stop daily prompts here")])


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = Application.builder().token(os.environ["BOT_TOKEN"]).post_init(post_init).build()
    for name, fn in [("start", cmd_start), ("stop", cmd_stop), ("week", cmd_week), ("month", cmd_month),
                     ("missed", cmd_missed), ("w", cmd_weight), ("bf", cmd_bodyfat), ("m", cmd_tape), ("me", cmd_me)]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(on_done, pattern=r"^done:"))
    app.add_handler(CallbackQueryHandler(on_missed, pattern=r"^missed:"))
    app.job_queue.run_once(catch_up, 0)
    app.job_queue.run_daily(daily_prompt, PROMPT_AT)
    app.job_queue.run_daily(summaries, SUMMARY_AT)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
