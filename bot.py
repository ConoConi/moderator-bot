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
_cfg_owner = (getattr(_config, "OWNER_ID", None) if _config else None)
OWNER_ID = int(os.environ.get("OWNER_ID", _cfg_owner) or 0)  # your numeric Telegram id (set on Railway)
# If "1", commands work only with the "серф" prefix (e.g. "серф бан 123").
# If "0" (default), the "серф" prefix still works alongside / . !
SURF_ONLY = (os.environ.get("SURF_ONLY", "0") or "0").strip() in ("1", "true", "yes")

# Optional Supabase storage for global bans (survives redeploys).
# Set SUPABASE_URL and SUPABASE_KEY to enable cloud storage; otherwise local sqlite is used.
SUPABASE_URL = (os.environ.get("SUPABASE_URL", "") or "").strip().rstrip("/")
if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[: -len("/rest/v1")]
SUPABASE_KEY = (os.environ.get("SUPABASE_KEY", "") or "").strip()
USE_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY)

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
    "gban": "gban", "гбан": "gban",
    "ungban": "ungban", "разгбан": "ungban",
    "gbanlist": "gbanlist", "гбанлист": "gbanlist",
    "myid": "myid", "мой id": "myid", "мойид": "myid",
    "id": "id", "ид": "id", "getid": "id", "userid": "id", "кто это": "id",
}


def parse_text(text, surf_only=False):
    """Parse text, return (canonical_name, args) or (None, None)."""
    if not text:
        return None, None
    stripped = text.strip()
    if not stripped:
        return None, None
    lower = stripped.lower()

    # "серф <command>" prefix (works always; the only way when surf_only is enabled)
    if lower.startswith("серф "):
        body = stripped[4:].strip()
        if not body:
            return None, None
        parts = body.split(maxsplit=1)
        word = parts[0]
        if "@" in word:
            word = word.split("@")[0]
        args = parts[1] if len(parts) > 1 else ""
        canonical = COMMAND_ALIASES.get(word.lower())
        return (canonical, args) if canonical else (None, None)

    # режим серф / mode серф toggle (always recognized)
    if lower in ("режим серф", "режим серф вкл", "mode серф", "mode серф on"):
        return "modesurf", "on"
    if lower in ("режим выкл", "режим серф выкл", "режим серф off", "mode off", "mode серф off"):
        return "modesurf", "off"

    if surf_only:
        return None, None

    # regular prefixes
    if stripped[0] not in PREFIXES:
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
    conn.execute(
        """CREATE TABLE IF NOT EXISTS global_bans (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS chat_settings (
            chat_id INTEGER PRIMARY KEY,
            surf_only INTEGER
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


async def add_global_ban(user_id, username, full_name):
    if USE_SUPABASE:
        try:
            ok = await _sb_insert(user_id, username, full_name)
            if ok:
                return True
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO global_bans (user_id, username, full_name) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username = COALESCE(excluded.username, global_bans.username),
                 full_name = COALESCE(excluded.full_name, global_bans.full_name)""",
            (user_id, username or "", full_name or ""),
        )
        conn.commit()
    return True


async def remove_global_ban(user_id):
    if USE_SUPABASE:
        try:
            ok = await _sb_delete(user_id)
            if ok:
                return True
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute("DELETE FROM global_bans WHERE user_id=?", (user_id,))
        conn.commit()
    return True


async def is_global_banned(user_id):
    if USE_SUPABASE:
        try:
            return await _sb_exists(user_id)
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM global_bans WHERE user_id=?", (user_id,)
        ).fetchone()
        return row is not None


async def _sb_insert(user_id, username, full_name):
    import aiohttp
    payload = {"user_id": user_id, "username": username or "", "full_name": full_name or ""}
    async with aiohttp.ClientSession() as s:
        async with s.post(
            f"{SUPABASE_URL}/rest/v1/global_bans",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
                     "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"},
            json=payload,
        ) as r:
            return r.status < 300


async def _sb_delete(user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.delete(
            f"{SUPABASE_URL}/rest/v1/global_bans?user_id=eq.{user_id}",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            return r.status < 300


async def _sb_exists(user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/global_bans?user_id=eq.{user_id}&select=user_id",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                return isinstance(data, list) and len(data) > 0
            return False


async def _sb_list():
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/global_bans?select=user_id,username,full_name&order=user_id",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                return data or []
            return []


def get_chat_surf_only(chat_id):
    """Return Surf-only mode for a chat. Falls back to the global SURF_ONLY default."""
    with db_connect() as conn:
        row = conn.execute(
            "SELECT surf_only FROM chat_settings WHERE chat_id=?", (chat_id,)
        ).fetchone()
    if row is not None:
        return bool(row[0])
    return SURF_ONLY


def set_chat_surf_only(chat_id, enabled):
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO chat_settings (chat_id, surf_only) VALUES (?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET surf_only=excluded.surf_only""",
            (chat_id, 1 if enabled else 0),
        )
        conn.commit()


# ---------------------------------------------------------------- utils

async def is_bot_admin(message):
    me = await message.bot.get_chat_member(message.chat.id, message.bot.id)
    return me.status == ChatMemberStatus.ADMINISTRATOR and me.can_restrict_members


async def is_user_admin(message):
    """Check that the sender is the owner, a chat admin, or in ADMIN_IDS."""
    if message.from_user:
        if message.from_user.id in ADMIN_IDS:
            return True
        if OWNER_ID and message.from_user.id == OWNER_ID:
            return True
    if message.chat.type not in ("supergroup", "group"):
        return False
    member = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
    return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)


async def extract_target(message: Message, args: str):
    """Return (user_id, name). Supports: reply, forwarded message, numeric id, @username."""
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        if not u.is_bot:
            record_user(u.id, u.username, u.full_name)
            return u.id, u.full_name

    fwd_user = None
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        fwd_user = getattr(origin, "sender_user", None)
    elif getattr(message, "forward_from", None) is not None:
        fwd_user = message.forward_from
    if fwd_user is not None and not fwd_user.is_bot:
        record_user(fwd_user.id, fwd_user.username, fwd_user.full_name)
        return fwd_user.id, fwd_user.full_name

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

async def cmd_myid(message: Message, args: str):
    uid = message.from_user.id if message.from_user else "?"
    await message.answer(f"Твой числовой id: {uid}")


async def cmd_getid(message: Message, args: str):
    """Anyone can look up the id of another user (reply / forward / @username)."""
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer(
            "Чей id нужен? Способы:\n"
            "  • ответь на сообщение человека и напиши /id\n"
            "  • перешли его сообщение и напиши /id\n"
            "  • напиши /id @юзер (если он писал в чатах, где есть бот)"
        )
    if user_id == "not_found":
        return await message.answer(
            f"Такого @юзер я не знаю. Перешли его сообщение и напиши /id или укажи числовой id."
        )
    if isinstance(name, str) and name.startswith("id "):
        return await message.answer(f"id: {user_id}")
    return await message.answer(f"id: {user_id}\nИмя: {name}")


async def cmd_help(message: Message, args: str):
    surf_now = get_chat_surf_only(message.chat.id)
    if surf_now:
        mode_note = (
            "В этом чате включён режим «только серф» — команды работают только через "
            "префикс «серф», например: серф бан 123. Обычные префиксы / . ! отключены.\n\n"
        )
    else:
        mode_note = (
            "Режим «только серф» выключен — работают префиксы / . ! и «серф». "
            "Включить/выключить может админ командой «режим серф» / «mode серф».\n\n"
        )
    text = (
        "Я — бот-антирейдер, созданный для того, чтобы предотвращать нежелательный спам сообщениями в чатах. Мои команды:\n\n"
        "Префиксы: / . ! или серф — например /ban, .ban, !варн, серф бан\n"
        "Для избежания путаницы с другими чат-ботами, включите «режим серф». Бот будет реагировать только на префикс серф\n\n"
        f"{mode_note}"
        "Команды есть на английском и русском:\n\n"
        "Цель команды можно задать как:\n"
        "  • ответ на сообщение человека\n"
        "  • @юзер (бот запомнит тех, кто писал в чат)\n"
        "  • числовой id пользователя\n\n"
        "!id <цель> — узнать id человека (доступно всем)\n"
        "!мой id · /myid — узнать свой id\n\n"
        "!бан <цель> · /бан <цель> — забанить\n"
        "!разбан <цель> · /unban <цель> — разбанить\n"
        "!кик <цель> · /kick <цель> — кикнуть\n"
        "!мут [минуты] <цель> · /mute — лишить возможности писать\n"
        "!размут <цель> · /unmute — вернуть право писать\n"
        "!варн <цель> · /warn — выдать предупреждение\n"
        "!варны <цель> · /warns — показать предупреждения\n"
        "!очистить <цель> · /clearwarns — обнулить все предупреждения\n\n"
        f"Автонаказания: {WARN_LIMIT_MUTE}+ предупреждений → мут на {MUTE_DURATION_MIN} мин, "
        f"{WARN_LIMIT_BAN}+ → бан."
    )
    )
    await message.answer(text)


async def cmd_ban(message: Message, args: str):
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников в настройках группы.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого забанить: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Перешли его сообщение в чат или укажи числовой id.")
    try:
        await message.bot.ban_chat_member(message.chat.id, user_id)
        await message.answer(f"Пользователь {name} забанен.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_unban(message: Message, args: str):
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай, кого разбанить.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Перешли его сообщение в чат или укажи числовой id.")
    try:
        await message.bot.unban_chat_member(message.chat.id, user_id)
        await message.answer(f"Пользователь {name} разбанен.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_kick(message: Message, args: str):
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого кикнуть: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Перешли его сообщение в чат или укажи числовой id.")
    try:
        await message.bot.ban_chat_member(message.chat.id, user_id)
        await message.bot.unban_chat_member(message.chat.id, user_id)
        await message.answer(f"Пользователь {name} кикнут.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


async def cmd_mute(message: Message, args: str):
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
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
        return await message.answer(f"Не знаю пользователя {name}. Он должен написать в чат, либо используйте числовой id.")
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
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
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
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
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
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    count = get_warn_count(message.chat.id, user_id)
    await message.answer(f"У {name} предупреждений: {count} / {WARN_LIMIT_BAN}.")


async def cmd_clearwarns(message: Message, args: str):
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    clear_warnings(message.chat.id, user_id)
    await message.answer(f"Предупреждения {name} обнулены.")


async def _is_owner(message):
    return OWNER_ID and message.from_user and message.from_user.id == OWNER_ID


async def cmd_gban(message: Message, args: str):
    if not (await _is_owner(message)):
        return await message.answer("Доступно только владельцу бота.")
    if message.chat.type != "private":
        return await message.answer("Глобальный бан можно выдать только в личных сообщениях с ботом.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или ответь на сообщение.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}.")
    await add_global_ban(user_id, name, name)
    await message.answer(f"Пользователь {name} добавлен в глобальный бан. Он больше не сможет зайти в чаты с ботом.")


async def cmd_ungban(message: Message, args: str):
    if not (await _is_owner(message)):
        return await message.answer("Доступно только владельцу бота.")
    if message.chat.type != "private":
        return await message.answer("Снять глобальный бан можно только в личных сообщениях с ботом.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или ответь на сообщение.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}.")
    await remove_global_ban(user_id)
    await message.answer(f"Глобальный бан снят с {name}.")


async def cmd_gbanlist(message: Message, args: str):
    if not (await _is_owner(message)):
        return await message.answer("Доступно только владельцу бота.")
    if message.chat.type != "private":
        return await message.answer("Список доступен только в личных сообщениях с ботом.")
    if USE_SUPABASE:
        data = await _sb_list()
        rows = [(r.get("user_id"), r.get("username"), r.get("full_name")) for r in data]
    else:
        with db_connect() as conn:
            rows = conn.execute(
                "SELECT user_id, username, full_name FROM global_bans ORDER BY user_id"
            ).fetchall()
    if not rows:
        return await message.answer("Глобальный бан пуст.")
    lines = [f"{u} — {f or u}" for u, un, f in rows]
    await message.answer("Глобально забанены:\n" + "\n".join(lines))


async def cmd_modesurf(message: Message, args: str):
    if not (await is_user_admin(message)):
        return await message.answer("Только администраторы чата могут использовать эту команду.")
    enable = args != "off"
    set_chat_surf_only(message.chat.id, enable)
    if enable:
        await message.answer(
            "Режим «только серф» включён. Команды работают только с префиксом «серф» "
            "(например: серф бан 123). Чтобы выключить — напиши «режим серф выкл»."
        )
    else:
        await message.answer(
            "Режим «только серф» выключен. Работают обычные префиксы / . ! и «серф»."
        )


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
    "gban": cmd_gban,
    "ungban": cmd_ungban,
    "gbanlist": cmd_gbanlist,
    "myid": cmd_myid,
    "id": cmd_getid,
    "modesurf": cmd_modesurf,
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
        # global ban: block new joiners from any chat with the bot
        if await is_global_banned(user.id):
            try:
                await message.bot.ban_chat_member(message.chat.id, user.id)
                await message.bot.unban_chat_member(message.chat.id, user.id)
                await message.answer(
                    f"Пользователь {user.full_name or user.id} в глобальном бане и не допущен в чат."
                )
            except Exception:
                pass
            continue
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

    surf_only = get_chat_surf_only(message.chat.id)
    canonical, args = parse_text(message.text or "", surf_only)
    if not canonical:
        return
    handler = HANDLERS[canonical]
    try:
        await handler(message, args)
    except Exception as e:
        try:
            await message.answer(f"Ошибка выполнения команды: {e}")
        except Exception:
            pass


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
    if USE_SUPABASE:
        print(f"Global bans storage: Supabase ({SUPABASE_URL})")
    else:
        print("Global bans storage: local sqlite (SUPABASE_URL/SUPABASE_KEY not set)")
    print("Bot started. Waiting for commands...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
