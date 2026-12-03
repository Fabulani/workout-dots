# workout-dots

A tiny Telegram bot for a group chat. Every evening it asks "Workout today?" with one ✅ button.
Any movement counts: lifting, running, cycling, calisthenics. Progress is shown as dot matrices,
one dot per day, everyone side by side.

```
Week 49 · 30 Nov – 6 Dec
        M T W T F S S
Yasmina · ● ● · ○ ○ ○  2
Alex    ● · · ● ○ ○ ○  2
```

● workout · missed ○ still to come

## Commands

| Command | What it does |
|---|---|
| `/start` | Turn on daily prompts in this chat (and post today's) |
| `/stop` | Turn them off |
| `/week`, `/month` | Dot grids for this week / this month |
| `/missed` | Lists your unchecked days from the last 7; tap to record them |
| `/w 72.4` | Log weight (kg; `72,4` works too) |
| `/bf 18.5` | Log body fat % (optional) |
| `/m waist 70` | Log a tape measurement in cm, any body part (optional) |
| `/me` | Your latest numbers, 7-day weight average and trend |

Tapping ✅ again undoes it. Old prompts still work, so a missed day can be filled in later.
Measurements can be sent in a private chat with the bot to keep them out of the group.
A weekly summary posts on Sundays and a monthly one on the last day of the month.

## Run

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. `cp .env.example .env` and put the token in `.env` (`BOT_TOKEN=123:abc`, no quotes). It's git-ignored.
3. Add the bot to your group and send `/start`.

```sh
docker build -t workout-dots .
docker run -d --restart unless-stopped --env-file .env -v workout-dots:/data workout-dots
```

Or without Docker: `pip install -r requirements.txt && set -a && . ./.env && set +a && python bot.py`

| Env var | Default |
|---|---|
| `BOT_TOKEN` | required |
| `TIMEZONE` | `Europe/Helsinki` |
| `PROMPT_AT` | `19:00` |
| `SUMMARY_AT` | `21:30` |
| `DB_PATH` | `checkins.db` (`/data/checkins.db` in Docker) |

All data lives in one SQLite file. Tests: `pip install pytest && pytest`.
