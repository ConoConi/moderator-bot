import asyncio
import sqlite3
import os
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.types import Message, ChatPermissions
from aiogram.enums import ChatMemberStatus
from aiogram.fsm.storage.memory import MemoryStorage

try:  # local config.py (gitignored, absent on GitHub)
    import config as _config
except Exception:
    _config = None

BOT_TOKEN = os.environ.get("TOKEN") or (getattr(_config, "TOKEN", "") if _config else "")
DB_PATH = os.environ.get("DB_PATH", "warnings.db")

# Warning accumulation limits
WARN_LIMIT_MUTE = 3      # warnings after which the user is muted
WARN_LIMIT_BAN = 5       # warnings after which the user is banned
MUTE_DURATION_MIN = 60   # mute duration in minutes

ADMIN_IDS = []  # Extra admins (comma-separated ids). Empty = chat admins only.

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()

PREFIXES = ("/", ".", "!")

# Command variants -> canonical name
COMMAND_ALIASES = {
    "help": "help", "start": "help", "помощь": "help", "хелп": "help",
    "ban": "ban", "бан": "ban",
    "unban": "unban", "разбан": "unban",
    "kick": "kick", "кик": "kick",
    "mute": "mute", "мут": "mute",
    "unmute": "unmute", "размут": "unmute",
    "warn": "warn", "варн": "warn",
    "warns": "warns", "варны": "warns",
    "clearwarns": "clearwarns", "очистить": "clearwarns",
}


def parse_command(text):
    """Parse text, return (canonical_name, args) or (None, None)."""
    if not text:
        return None, None
    stripped = text.strip()
    if not stripped or stripped[0] not in PREFIXES:
        return None, None
    body = stripped[1:].strip()
    if not body:
        return None, None
    parts = body.split(maxsplit=1)
    word = parts[0]
    if "@" in word:
        word = word.split("@")[0]
    args = parts[1] if len(parts) > 1 else ""
    canonical = COMMAND_ALIASES.get(word.lower())
    return (canonical, args) if canonical else (None, None)


# ---------------------------------------------------------------- database

def _ensure_db_dir():
    d = os.path.dirname(os.path.abspath(DB_PATH))
    if d and not os.path.exists(d):
        os.makedirs(d, exist_ok=True)


def db_connect():
    _ensure_db_dir()
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS warnings (
            chat_id INTEGER,
            user_id INTEGER,
            count INTEGER,
            PRIMARY KEY (chat_id, user_id)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT
        )"""
    )
    return conn


def record_user(user_id, username, full_name):
    username = (username or "").lower().lstrip("@")
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO users (user_id, username, full_name) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username = COALESCE(excluded.username, users.username),
                 full_name = COALESCE(excluded.full_name, users.full_name)""",
            (user_id, username, full_name),
        )
        conn.commit()


def find_by_username(username):
    username = (username or "").lower().lstrip("@")
    with db_connect() as conn:
        row = conn.execute(
            "SELECT user_id, full_name FROM users WHERE username=?", (username,)
        ).fetchone()
        return row if row else None


def get_warn_count(chat_id, user_id):
    with db_connect() as conn:
        row = conn.execute(
            "SELECT count FROM warnings WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        ).fetchone()
        return row[0] if row else 0


def add_warning(chat_id, user_id):
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO warnings (chat_id, user_id, count) VALUES (?, ?, 1)
               ON CONFLICT(chat_id, user_id) DO UPDATE SET count = count + 1""",
            (chat_id, user_id),
        )
        conn.commit()
    return get_warn_count(chat_id, user_id)


def clear_warnings(chat_id, user_id):
    with db_connect() as conn:
        conn.execute(
            "DELETE FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        )
        conn.commit()


# ---------------------------------------------------------------- utils

async def is_bot_admin(message):
    me = await message.bot.get_chat_member(message.chat.id, message.bot.id)
    return me.status == ChatMemberStatus.ADMINISTRATOR and me.can_restrict_members


async def extract_target(message: Message, args: str):
    """Return (user_id, name). Supports: reply, numeric id, @username."""
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        if not u.is_bot:
            record_user(u.id, u.username, u.full_name)
            return u.id, u.full_name

    tokens = (args or "").split()
    for token in tokens:
        if token.lstrip("-").isdigit():
            return int(token), f"id {token}"

    for e in (message.entities or []):
        if e.type == "text_mention" and e.user and not e.user.is_bot:
            record_user(e.user.id, e.user.username, e.user.full_name)
            return e.user.id, e.user.full_name

    for token in tokens:
        if token.startswith("@"):
            found = find_by_username(token)
            if found:
                return found[0], found[1]
            return "not_found", token

    return None, None


# ---------------------------------------------------------------- handlers

async def cmd_help(message: Message, args: str):
    text = (
        "Я — модератор-бот. Команды (для админов):\n\n"
        "Префиксы: / . ! — например /ban, .ban, !варн\n"
        "Команды есть на английском и русском:\n\n"
        "Цель команды можно задать как:\n"
        "  • ответ на сообщение человека (реплай)\n"
        "  • @юзер (бот запомнит тех, кто писал в чат)\n"
        "  • числовой id пользователя\n\n"
        "/ban · /бан <цель> — забанить\n"
        "/unban · /разбан <цель> — разбанить\n"
        "/kick · /кик <цель> — кикнуть\n"
        "/mute · /мут [минуты] <цель> — лишить возможности писать\n"
        "/unmute · /размут <цель> — вернуть право писать\n"
        "/warn · /варн <цель> — выдать предупреждение\n"
        "/warns · /варны <цель> — показать предупреждения\n"
        "/clearwarns · /очистить <цель> — обнулить предупреждения\n\n"
        f"Автонахказания: {WARN_LIMIT_MUTE}+ предупреждений → мут на {MUTE_DURATION_MIN} мин, "
        f"{WARN_LIMIT_BAN}+ → бан."
    )
    await message.answer(text)


async def cmd_ban(message: Message, args: str):
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников в настройках группы.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого забанить: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Он должен хоть раз написать в чат, или используй его числовой id.")
    try:
        await message.bot.ban_chat_member(message.chat.id, user_id)
        await message.answer(f"Пользователь {name} забанен.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_unban(message: Message, args: str):
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай, кого разбанить.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    try:
        await message.bot.unban_chat_member(message.chat.id, user_id)
        await message.answer(f"Пользователь {name} разбанен.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_kick(message: Message, args: str):
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого кикнуть: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Он должен написать в чат или укажи числовой id.")
    try:
        await message.bot.ban_chat_member(message.chat.id, user_id)
        await message.bot.unban_chat_member(message.chat.id, user_id)
        await message.answer(f"Пользователь {name} кикнут.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_mute(message: Message, args: str):
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников.")
    tokens = (args or "").split()
    minutes = MUTE_DURATION_MIN
    # if the first argument is a number, it is the duration in minutes
    if tokens and tokens[0].lstrip("-").isdigit():
        minutes = int(tokens[0])
        tokens = tokens[1:]
    user_id, name = await extract_target(message, " ".join(tokens))
    if user_id is None:
        return await message.answer("Укажи, кого замутить: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Он должен написать в чат или укажи числовой id.")
    until = datetime.now() + timedelta(minutes=minutes)
    mute_permissions = ChatPermissions(can_send_messages=False, can_send_media_messages=False)
    try:
        await message.bot.restrict_chat_member(
            message.chat.id, user_id,
            permissions=mute_permissions,
            until_date=until,
        )
        await message.answer(f"{name} замучен на {minutes} мин.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_unmute(message: Message, args: str):
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого размутить: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    try:
        await message.bot.restrict_chat_member(
            message.chat.id, user_id,
            permissions=ChatPermissions(),
            until_date=datetime.now() + timedelta(seconds=30),
        )
        await message.answer(f"{name} снова может писать.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_warn(message: Message, args: str):
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого предупредить: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Он должен написать в чат, или используй числовой id.")
    count = add_warning(message.chat.id, user_id)
    await message.answer(f"{name}: предупреждение {count}.")
    if count >= WARN_LIMIT_BAN:
        try:
            await message.bot.ban_chat_member(message.chat.id, user_id)
            clear_warnings(message.chat.id, user_id)
            await message.answer(f"{name} забанен (достигнут лимит {WARN_LIMIT_BAN}).")
        except Exception as e:
            await message.answer(f"Не удалось забанить: {e}")
    elif count >= WARN_LIMIT_MUTE:
        until = datetime.now() + timedelta(minutes=MUTE_DURATION_MIN)
        try:
            mute_permissions = ChatPermissions(can_send_messages=False, can_send_media_messages=False)
            await message.bot.restrict_chat_member(
                message.chat.id, user_id, permissions=mute_permissions, until_date=until
            )
            await message.answer(f"{name} замучен на {MUTE_DURATION_MIN} мин.")
        except Exception as e:
            await message.answer(f"Не удалось замутить: {e}")


async def cmd_warns(message: Message, args: str):
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    count = get_warn_count(message.chat.id, user_id)
    await message.answer(f"У {name} предупреждений: {count} / {WARN_LIMIT_BAN}.")


async def cmd_clearwarns(message: Message, args: str):
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    clear_warnings(message.chat.id, user_id)
    await message.answer(f"Предупреждения {name} обнулены.")


HANDLERS = {
    "help": cmd_help,
    "ban": cmd_ban,
    "unban": cmd_unban,
    "kick": cmd_kick,
    "mute": cmd_mute,
    "unmute": cmd_unmute,
    "warn": cmd_warn,
    "warns": cmd_warns,
    "clearwarns": cmd_clearwarns,
}


@router.message(F.new_chat_member)
async def on_join(message: Message):
    me = await message.bot.get_chat_member(message.chat.id, message.bot.id)
    for user in message.new_chat_members:
        if user.is_bot and user.id == message.bot.id:
            if not (me.status == ChatMemberStatus.ADMINISTRATOR and me.can_restrict_members):
                await message.answer("Выдайте мне права администратора, чтобы я мог модерировать.")
            continue
        record_user(user.id, user.username, user.full_name)
        count = get_warn_count(message.chat.id, user.id)
        if count >= WARN_LIMIT_BAN:
            try:
                await message.bot.ban_chat_member(message.chat.id, user.id)
            except Exception:
                pass


@router.message(F.text)
async def route_commands(message: Message):
    if message.from_user and not message.from_user.is_bot:
        record_user(message.from_user.id, message.from_user.username, message.from_user.full_name)

    canonical, args = parse_command(message.text or "")
    if not canonical:
        return
    handler = HANDLERS[canonical]
    await handler(message, args)


@router.message()
async def catch_all_messages(message: Message):
    # Remember everyone who writes (non-text messages / commands outside routing)
    if message.from_user and not message.from_user.is_bot:
        record_user(message.from_user.id, message.from_user.username, message.from_user.full_name)


dp.include_router(router)


async def main():
    if not BOT_TOKEN:
        print("ERROR: TOKEN is not set. Add TOKEN to Railway Variables and redeploy.")
        return
    print("Bot started. Waiting for commands...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())