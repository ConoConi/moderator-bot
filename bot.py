import asyncio
import html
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
    "чат": "chatlock", "чатвыкл": "chatlock", "чатвкл": "chatlock",
    "кто админ": "adminlist", "кто админы": "adminlist", "админы": "adminlist", "список админов": "adminlist",
    "доступность": "availability", "доступность команд": "availability", "доступ": "availability",
    "команды": "commands", "список команд": "commands", "все команды": "commands",
    "скрыть": "hidecreator", "скрыть создателя": "hidecreator",
    "показать": "showcreator", "показать создателя": "showcreator",
    "role": "role", "роль": "role", "роли": "role",
    "снять роль": "unrole", "снять права": "unrole", "убрать роль": "unrole", "разжаловать": "unrole",
}


def _match_alias(body, lower):
    """Return (canonical, args) for the longest known alias at the start of body."""
    best = None
    for alias, canonical in COMMAND_ALIASES.items():
        lal = alias.lower()
        if lower == lal:
            return canonical, ""
        if lower.startswith(lal + " ") and (best is None or len(lal) > len(best)):
            best = (canonical, (lal + " "))
            matched_alias_len = len(lal)
    if best:
        canon, _ = best
        args = body[matched_alias_len:].strip()
        return canon, args
    return None, None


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
        return _match_alias(body, body.lower())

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
    return _match_alias(body, body.lower())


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
    conn.execute(
        """CREATE TABLE IF NOT EXISTS roles (
            chat_id INTEGER,
            user_id INTEGER,
            level INTEGER,
            PRIMARY KEY (chat_id, user_id)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS chat_locks (
            chat_id INTEGER PRIMARY KEY,
            locked INTEGER
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS chat_flags (
            chat_id INTEGER PRIMARY KEY,
            hide_creator INTEGER
        )"""
    )
    return conn


async def record_user(user_id, username, full_name):
    username = (username or "").lower().lstrip("@")
    if USE_SUPABASE:
        try:
            ok = await _sb_users_upsert(user_id, username, full_name)
            if ok:
                return
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO users (user_id, username, full_name) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username = COALESCE(excluded.username, users.username),
                 full_name = COALESCE(excluded.full_name, users.full_name)""",
            (user_id, username, full_name),
        )
        conn.commit()


async def find_by_username(username):
    username = (username or "").lower().lstrip("@")
    if USE_SUPABASE:
        try:
            row = await _sb_users_by_username(username)
            if row:
                return row[0], row[1]
            return None
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT user_id, full_name FROM users WHERE username=?", (username,)
        ).fetchone()
        return row if row else None


async def get_user_info(user_id):
    """Return (full_name, username) for a known user, or None."""
    if USE_SUPABASE:
        try:
            nfo = await _sb_users_by_id(user_id)
            if nfo:
                return nfo
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT username, full_name FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        if not row:
            return None
        return row[1], row[0]


async def get_warn_count(chat_id, user_id):
    if USE_SUPABASE:
        try:
            c = await _sb_warn_count(chat_id, user_id)
            if c is not None:
                return c
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT count FROM warnings WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        ).fetchone()
        return row[0] if row else 0


async def add_warning(chat_id, user_id):
    if USE_SUPABASE:
        try:
            ok = await _sb_warn_add(chat_id, user_id)
            if ok:
                return await get_warn_count(chat_id, user_id)
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO warnings (chat_id, user_id, count) VALUES (?, ?, 1)
               ON CONFLICT(chat_id, user_id) DO UPDATE SET count = count + 1""",
            (chat_id, user_id),
        )
        conn.commit()
    return await get_warn_count(chat_id, user_id)


async def clear_warnings(chat_id, user_id):
    if USE_SUPABASE:
        try:
            ok = await _sb_warn_clear(chat_id, user_id)
            if ok:
                return
        except Exception:
            pass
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


async def _sb_users_upsert(user_id, username, full_name):
    import aiohttp
    payload = {"user_id": user_id, "username": username or "", "full_name": full_name or ""}
    async with aiohttp.ClientSession() as s:
        async with s.post(
            f"{SUPABASE_URL}/rest/v1/users",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
                     "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"},
            json=payload,
        ) as r:
            return r.status < 300


async def _sb_users_by_id(user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/users?user_id=eq.{user_id}&select=username,full_name",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                if isinstance(data, list) and data:
                    row = data[0]
                    return (row.get("full_name") or None, row.get("username") or None)
            return None


async def _sb_users_by_username(username):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/users?username=eq.{username}&select=user_id,full_name",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                if isinstance(data, list) and data:
                    row = data[0]
                    return (row.get("user_id"), row.get("full_name"))
            return None


async def _sb_warn_count(chat_id, user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/warnings?chat_id=eq.{chat_id}&user_id=eq.{user_id}&select=count",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                if isinstance(data, list) and data:
                    return int(data[0].get("count") or 0)
            return None


async def _sb_warn_add(chat_id, user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        # read current count
        cur = None
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/warnings?chat_id=eq.{chat_id}&user_id=eq.{user_id}&select=count",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                if isinstance(data, list) and data:
                    cur = int(data[0].get("count") or 0)
        next_count = (cur or 0) + 1
        payload = {"chat_id": chat_id, "user_id": user_id, "count": next_count}
        async with s.post(
            f"{SUPABASE_URL}/rest/v1/warnings",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
                     "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"},
            json=payload,
        ) as r:
            return r.status < 300


async def _sb_warn_clear(chat_id, user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.delete(
            f"{SUPABASE_URL}/rest/v1/warnings?chat_id=eq.{chat_id}&user_id=eq.{user_id}",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            return r.status < 300


async def _sb_role_get(chat_id, user_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/roles?chat_id=eq.{chat_id}&user_id=eq.{user_id}&select=level",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                if isinstance(data, list) and data:
                    return int(data[0].get("level") or 0)
            return None


async def _sb_role_set(chat_id, user_id, level):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        if level <= 0:
            async with s.delete(
                f"{SUPABASE_URL}/rest/v1/roles?chat_id=eq.{chat_id}&user_id=eq.{user_id}",
                headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
            ) as r:
                return r.status < 300
        payload = {"chat_id": chat_id, "user_id": user_id, "level": level}
        async with s.post(
            f"{SUPABASE_URL}/rest/v1/roles",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
                     "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"},
            json=payload,
        ) as r:
            return r.status < 300


async def _sb_roles_all(chat_id):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/roles?chat_id=eq.{chat_id}&select=user_id,level",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                return [(int(d.get("user_id")), int(d.get("level") or 0)) for d in (data or [])]
            return None


async def _sb_chat_setting(chat_id, table, column):
    import aiohttp
    async with aiohttp.ClientSession() as s:
        async with s.get(
            f"{SUPABASE_URL}/rest/v1/{table}?chat_id=eq.{chat_id}&select={column}",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        ) as r:
            if r.status < 300:
                data = await r.json()
                if isinstance(data, list) and data:
                    return data[0].get(column)
            return None


async def _sb_chat_upsert(chat_id, table, column, value):
    import aiohttp
    payload = {"chat_id": chat_id, column: 1 if value else 0}
    async with aiohttp.ClientSession() as s:
        async with s.post(
            f"{SUPABASE_URL}/rest/v1/{table}",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
                     "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"},
            json=payload,
        ) as r:
            return r.status < 300


async def get_chat_surf_only(chat_id):
    """Return Surf-only mode for a chat. Falls back to the global SURF_ONLY default."""
    if USE_SUPABASE:
        try:
            v = await _sb_chat_setting(chat_id, "chat_settings", "surf_only")
            if v is not None:
                return bool(v)
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT surf_only FROM chat_settings WHERE chat_id=?", (chat_id,)
        ).fetchone()
    if row is not None:
        return bool(row[0])
    return SURF_ONLY


async def set_chat_surf_only(chat_id, enabled):
    if USE_SUPABASE:
        try:
            ok = await _sb_chat_upsert(chat_id, "chat_settings", "surf_only", enabled)
            if ok:
                return
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO chat_settings (chat_id, surf_only) VALUES (?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET surf_only=excluded.surf_only""",
            (chat_id, 1 if enabled else 0),
        )
        conn.commit()


# Admin hierarchy levels (independent from Telegram's own admin rights and rank).
ROLE_OWNER = 4      # создатель
ROLE_SENIOR = 3     # старший админ
ROLE_ADMIN = 2      # админ
ROLE_JUNIOR = 1     # младший админ
ROLE_NONE = 0       # обычный участник
ROLE_LEVELS = {"owner": ROLE_OWNER, "создатель": ROLE_OWNER, "создательница": ROLE_OWNER,
               "senior": ROLE_SENIOR, "старший": ROLE_SENIOR,
               "admin": ROLE_ADMIN, "админ": ROLE_ADMIN,
               "junior": ROLE_JUNIOR, "младший": ROLE_JUNIOR}


async def get_role(chat_id, user_id):
    if USE_SUPABASE:
        try:
            v = await _sb_role_get(chat_id, user_id)
            if v is not None:
                return v
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT level FROM roles WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        ).fetchone()
        return row[0] if row else ROLE_NONE


async def set_role(chat_id, user_id, level):
    if USE_SUPABASE:
        try:
            ok = await _sb_role_set(chat_id, user_id, level)
            if ok:
                return
        except Exception:
            pass
    if level <= ROLE_NONE:
        with db_connect() as conn:
            conn.execute("DELETE FROM roles WHERE chat_id=? AND user_id=?", (chat_id, user_id))
            conn.commit()
        return
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO roles (chat_id, user_id, level) VALUES (?, ?, ?)
               ON CONFLICT(chat_id, user_id) DO UPDATE SET level=excluded.level""",
            (chat_id, user_id, level),
        )
        conn.commit()


async def get_roles(chat_id):
    """All bot-assigned roles in a chat: {user_id: level}."""
    if USE_SUPABASE:
        try:
            data = await _sb_roles_all(chat_id)
            if data is not None:
                return {int(u): int(l) for u, l in data}
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS roles (
                chat_id INTEGER, user_id INTEGER, level INTEGER,
                PRIMARY KEY (chat_id, user_id))"""
        )
        rows = conn.execute(
            "SELECT user_id, level FROM roles WHERE chat_id=?", (chat_id,)
        ).fetchall()
    return {u: lvl for u, lvl in rows}


async def user_level(message, user_id=None):
    """Bot-internal admin level of a user in this chat (4=создатель ... 0=никто)."""
    uid = user_id if user_id is not None else (message.from_user.id if message.from_user else 0)
    if uid == OWNER_ID:
        return ROLE_OWNER
    role = await get_role(message.chat.id, uid)
    if role >= ROLE_JUNIOR:
        return role
    if message.chat.type in ("supergroup", "group"):
        try:
            member = await message.bot.get_chat_member(message.chat.id, uid)
        except Exception:
            return ROLE_NONE
        if member.status == ChatMemberStatus.CREATOR:
            return ROLE_OWNER
        if member.status == ChatMemberStatus.ADMINISTRATOR:
            return ROLE_SENIOR
    return ROLE_NONE


async def is_user_admin(message):
    """Any of the bot's admin ranks (internal hierarchy), the owner, or Telegram admin."""
    return (await user_level(message)) >= ROLE_JUNIOR


async def get_chat_locked(chat_id):
    if USE_SUPABASE:
        try:
            v = await _sb_chat_setting(chat_id, "chat_locks", "locked")
            if v is not None:
                return bool(v)
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT locked FROM chat_locks WHERE chat_id=?", (chat_id,)
        ).fetchone()
        return bool(row[0]) if row else False


async def set_chat_locked(chat_id, locked):
    if USE_SUPABASE:
        try:
            ok = await _sb_chat_upsert(chat_id, "chat_locks", "locked", locked)
            if ok:
                return
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO chat_locks (chat_id, locked) VALUES (?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET locked=excluded.locked""",
            (chat_id, 1 if locked else 0),
        )
        conn.commit()


async def get_chat_hide_creator(chat_id):
    if USE_SUPABASE:
        try:
            v = await _sb_chat_setting(chat_id, "chat_flags", "hide_creator")
            if v is not None:
                return bool(v)
        except Exception:
            pass
    with db_connect() as conn:
        row = conn.execute(
            "SELECT hide_creator FROM chat_flags WHERE chat_id=?", (chat_id,)
        ).fetchone()
        return bool(row[0]) if row else False


async def set_chat_hide_creator(chat_id, hidden):
    if USE_SUPABASE:
        try:
            ok = await _sb_chat_upsert(chat_id, "chat_flags", "hide_creator", hidden)
            if ok:
                return
        except Exception:
            pass
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO chat_flags (chat_id, hide_creator) VALUES (?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET hide_creator=excluded.hide_creator""",
            (chat_id, 1 if hidden else 0),
        )
        conn.commit()


# ---------------------------------------------------------------- utils

async def should_delete_locked(message):
    """In anti-raid mode ('чат выкл'), a non-admin's message must be removed."""
    if message.chat.type not in ("supergroup", "group"):
        return False
    if not await get_chat_locked(message.chat.id):
        return False
    if not message.from_user or message.from_user.is_bot:
        return False
    return (await user_level(message)) < ROLE_JUNIOR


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
            await record_user(u.id, u.username, u.full_name)
            return u.id, u.full_name

    fwd_user = None
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        fwd_user = getattr(origin, "sender_user", None)
    elif getattr(message, "forward_from", None) is not None:
        fwd_user = message.forward_from
    if fwd_user is not None and not fwd_user.is_bot:
        await record_user(fwd_user.id, fwd_user.username, fwd_user.full_name)
        return fwd_user.id, fwd_user.full_name

    tokens = (args or "").split()
    for token in tokens:
        if token.lstrip("-").isdigit():
            return int(token), f"id {token}"

    for e in (message.entities or []):
        if e.type == "text_mention" and e.user and not e.user.is_bot:
            await record_user(e.user.id, e.user.username, e.user.full_name)
            return e.user.id, e.user.full_name

    for token in tokens:
        if token.startswith("@"):
            found = await find_by_username(token)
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
    surf_now = await get_chat_surf_only(message.chat.id)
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
        "Я — бот-антирейдер, созданный для того, чтобы предотвращать нежелательный спам сообщениями в чатах.\n\n"
        f"{mode_note}"
        "Префиксы: / . ! или серф — например /ban, .ban, !варн, серф бан\n"
        "Цель команды можно задать как:\n"
        "  • ответ на сообщение человека\n"
        "  • @юзер (бот запомнит тех, кто писал в чат)\n"
        "  • числовой id пользователя\n\n"
        "Полный список команд — «!команды».\n"
        "Кому какая команда доступна — «!доступность команд».\n"
        f"Автонаказания: {WARN_LIMIT_MUTE}+ предупреждений → мут на {MUTE_DURATION_MIN} мин, "
        f"{WARN_LIMIT_BAN}+ → бан."
    )
    await message.answer(text)


async def cmd_commands(message: Message, args: str):
    text = (
        "Список команд (работают с префиксами / . ! или «серф»):\n\n"
        "📋 Информация:\n"
        "!help | !помощь | !хелп — помощь\n"
        "!команды — этот список\n"
        "!id <цель> | !ид | !getid — узнать id человека\n"
        "!мой id | !myid | !мойид — свой id\n"
        "!кто админ | !админы — список админов группы\n"
        "!доступность команд | !доступность <ранг> — что доступно рангу\n\n"
        "🛑 Наказания (цель: реплай / @юзер / числовой id):\n"
        "!мут [минуты] <цель> | !mute — запретить писать\n"
        "!размут <цель> | !unmute — вернуть право писать\n"
        "!варн <цель> | !warn — предупреждение\n"
        "!варны <цель> | !warns — показать предупреждения\n"
        "!бан <цель> | !ban — забанить\n"
        "!разбан <цель> | !unban — разбанить\n"
        "!кик <цель> | !kick — кикнуть\n"
        "!очистить <цель> | !clearwarns — обнулить предупреждения\n\n"
        "⚙️ Управление группой:\n"
        "!чат выкл / !чат вкл — запретить/разрешить писать всем, кроме админов\n"
        "!роль <цель> <уровень> | !role — назначить роль\n"
        "!снять роль <цель> | !разжаловать — снять роль\n"
        "!скрыть создателя / !показать создателя — скрыть/показать себя в списке\n\n"
        "🌐 Глобальный бан (только владелец бота, в личке):\n"
        "!гбан <цель> | !gban | !ungban | !разгбан | !гбанлист | !gbanlist\n\n"
        "Уровни ролей: создатель, старший, админ, младший, снять.\n"
        "Спецрежим: «режим серф» / «режим выкл»."
    )
    await message.answer(text)


async def cmd_ban(message: Message, args: str):
    if (await user_level(message)) < ROLE_ADMIN:
        return await message.answer("Недостаточно прав. Бан доступен админам и выше.")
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
    if (await user_level(message)) < ROLE_ADMIN:
        return await message.answer("Недостаточно прав. Разбан доступен админам и выше.")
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
    if (await user_level(message)) < ROLE_ADMIN:
        return await message.answer("Недостаточно прав. Кик доступен админам и выше.")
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
    if (await user_level(message)) < ROLE_JUNIOR:
        return await message.answer("Недостаточно прав. Мут доступен младшим админам и выше.")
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
    if (await user_level(message)) < ROLE_JUNIOR:
        return await message.answer("Недостаточно прав. Размут доступен младшим админам и выше.")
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
    if (await user_level(message)) < ROLE_JUNIOR:
        return await message.answer("Недостаточно прав. Варн доступен младшим админам и выше.")
    if not (await is_bot_admin(message)):
        return await message.answer("Выдай мне право блокировать участников.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи, кого предупредить: реплай, @юзер или числовой id.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Он должен написать в чат, или используй числовой id.")
    count = await add_warning(message.chat.id, user_id)
    await message.answer(f"{name}: предупреждение {count}.")
    if count >= WARN_LIMIT_BAN:
        try:
            await message.bot.ban_chat_member(message.chat.id, user_id)
            await clear_warnings(message.chat.id, user_id)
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
    if (await user_level(message)) < ROLE_JUNIOR:
        return await message.answer("Недостаточно прав. Варны доступны младшим админам и выше.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    count = await get_warn_count(message.chat.id, user_id)
    await message.answer(f"У {name} предупреждений: {count} / {WARN_LIMIT_BAN}.")


async def cmd_clearwarns(message: Message, args: str):
    if (await user_level(message)) < ROLE_ADMIN:
        return await message.answer("Недостаточно прав. Очистка варнов доступна админам и выше.")
    user_id, name = await extract_target(message, args)
    if user_id is None:
        return await message.answer("Укажи @юзер, числовой id или реплай.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}. Используй числовой id.")
    await clear_warnings(message.chat.id, user_id)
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
    if (await user_level(message)) < ROLE_JUNIOR:
        return await message.answer("Недостаточно прав. Режим серф переключают админы.")
    enable = args != "off"
    await set_chat_surf_only(message.chat.id, enable)
    if enable:
        await message.answer(
            "Режим «только серф» включён. Команды работают только с префиксом «серф» "
            "(например: серф бан 123). Чтобы выключить — напиши «режим серф выкл»."
        )
    else:
        await message.answer(
            "Режим «только серф» выключен. Работают обычные префиксы / . ! и «серф»."
        )


async def cmd_chatlock(message: Message, args: str):
    if (await user_level(message)) < ROLE_SENIOR:
        return await message.answer("Недостаточно прав. Чат вкл/выкл доступен старшим админам и создателю.")
    chan = message.chat.type
    if chan not in ("supergroup", "group"):
        return await message.answer("Команда работает только в группах.")
    args = (args or "").strip().lower()
    if args in ("вкл", "on", "1"):
        locked = True
        txt = "включён (общение для всех, кроме админов, запрещено)"
    elif args in ("выкл", "off", "0"):
        locked = False
        txt = "выключен (все снова могут писать)"
    else:
        return await message.answer("Укажи режим: «чат вкл» или «чат выкл».")
    await set_chat_locked(message.chat.id, locked)
    await message.answer(f"Режим антирейдера {txt}.")


async def cmd_role(message: Message, args: str):
    if (await user_level(message)) < ROLE_OWNER:
        return await message.answer("Назначать роли может только создатель.")
    if message.chat.type not in ("supergroup", "group"):
        return await message.answer("Команда работает только в группах.")
    tokens = (args or "").split()
    if len(tokens) < 1:
        return await message.answer(
            "Формат: /role <цель> <уровень>\n"
            "Уровни: owner/создатель, senior/старший, admin/админ, junior/младший, none/снять."
        )
    target = " ".join(tokens[:-1])
    level_name = tokens[-1].lower()
    if level_name == "none" or level_name == "снять":
        level = ROLE_NONE
    else:
        level = ROLE_LEVELS.get(level_name)
        if level is None:
            return await message.answer(
                "Нет такого уровня. Допустимо: создатель, старший, админ, младший, снять."
            )
    user_id, name = await extract_target(message, target)
    if user_id is None:
        return await message.answer("Укажи цель: @юзер, числовой id или ответь на сообщение.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}.")
    await set_role(message.chat.id, user_id, level)
    if level == ROLE_NONE:
        await message.answer(f"Роль у {name} снята.")
    else:
        await message.answer(f"{name} теперь {level_name}.")


async def cmd_unrole(message: Message, args: str):
    if (await user_level(message)) < ROLE_OWNER:
        return await message.answer("Снимать роли может только создатель.")
    if message.chat.type not in ("supergroup", "group"):
        return await message.answer("Команда работает только в группах.")
    user_id, name = await extract_target(message, args or "")
    if user_id is None:
        return await message.answer("Укажи цель: @юзер, числовой id или ответь на сообщение.")
    if user_id == "not_found":
        return await message.answer(f"Не знаю пользователя {name}.")
    await set_role(message.chat.id, user_id, ROLE_NONE)
    await message.answer(f"Роль у {name} снята.")


async def cmd_adminlist(message: Message, args: str):
    if message.chat.type not in ("supergroup", "group"):
        return await message.answer("Список админов доступен только в группах.")
    hide = await get_chat_hide_creator(message.chat.id)

    # Who created the group (used only for "скрыть создателя").
    tg_creator = None
    try:
        for m in await message.bot.get_chat_administrators(message.chat.id):
            if m.user and m.status == ChatMemberStatus.CREATOR:
                tg_creator = m.user.id
                break
    except Exception:
        pass

    level_label = {
        ROLE_OWNER: "создатель",
        ROLE_SENIOR: "старший админ",
        ROLE_ADMIN: "админ",
        ROLE_JUNIOR: "младший админ",
    }
    lines = []
    roles = await get_roles(message.chat.id)
    if tg_creator is not None and tg_creator not in roles:
        if not (hide and tg_creator is not None):
            lines.append(f"создатель: {await _admin_mention(tg_creator)}")
    for uid, lvl in roles.items():
        if lvl < ROLE_JUNIOR:
            continue
        if hide and uid == tg_creator:
            continue
        lines.append(f"{level_label.get(lvl, 'роль')}: {await _admin_mention(uid)}")
    if hide and tg_creator is not None:
        lines.append("\n(создатель группы скрыт)")

    if not lines:
        lines.append("Админов, назначенных в боте, пока нет.")
    await message.answer(
        "Администраторы группы (назначены в боте):\n" + "\n".join(lines),
        parse_mode="HTML",
    )


async def _admin_mention(uid):
    """Mention a user by username without pinging them (no @-tag, no notification)."""
    name = await get_user_info(uid)
    if name and name[1]:
        uname = name[1]
        label = name[0] if name[0] else f"@{uname}"
        return f'<a href="https://t.me/{html.escape(uname)}">{html.escape(label)}</a>'
    if name:
        return f'<b>{html.escape(name[0])}</b> (id {uid})'
    return f"id {uid}"


async def cmd_hidecreator(message: Message, args: str):
    lvl = await user_level(message)
    if lvl < ROLE_OWNER:
        return await message.answer("Скрыть создателя может только он сам.")
    if message.chat.type not in ("supergroup", "group"):
        return await message.answer("Команда работает только в группах.")
    await set_chat_hide_creator(message.chat.id, True)
    await message.answer("Теперь создатель скрыт из списка админов.")


async def cmd_showcreator(message: Message, args: str):
    lvl = await user_level(message)
    if lvl < ROLE_OWNER:
        return await message.answer("Показать создателя может только он сам.")
    if message.chat.type not in ("supergroup", "group"):
        return await message.answer("Команда работает только в группах.")
    await set_chat_hide_creator(message.chat.id, False)
    await message.answer("Создатель снова виден в списке админов.")


# Commands available to every rank (display order matters).
AVAIL_ORDER = ["все", "младший админ", "админ", "старший админ", "создатель", "владелец бота"]
AVAIL = {
    "все": ["id", "мой id", "помощь/хелп", "кто админ", "доступность команд"],
    "младший админ": ["мут", "размут", "варн", "варны"],
    "админ": ["бан", "разбан", "кик", "очистка варнов"],
    "старший админ": ["чат вкл/выкл"],
    "создатель": ["назначение ролей", "снятие ролей", "скрыть/показать создателя"],
    "владелец бота": ["глобальный бан (в личке)"],
}


async def cmd_availability(message: Message, args: str):
    arg = (args or "").strip().lower().replace("команд", "").strip()
    if not arg:
        parts = []
        for key in AVAIL_ORDER:
            rows = AVAIL[key]
            title = "Доступно всем" if key == "все" else f"Ранг «{key}»"
            parts.append(title + ":\n" + "\n".join("  • " + r for r in rows))
        await message.answer("Доступность команд по рангам:\n\n" + "\n\n".join(parts))
        return

    level = ROLE_LEVELS.get(arg)
    key = _rank_name(level) if level is not None else None
    if key is None:
        for k in AVAIL_ORDER:
            if k.startswith(arg) or arg.startswith(k):
                key = k
                break
    if key is None:
        return await message.answer(
            "Нет такого ранга. Доступно: все, младший (админ), админ, старший (админ), создатель, владелец бота."
        )
    rows = AVAIL[key]
    title = "Доступно всем" if key == "все" else f"Ранг «{key}»"
    await message.answer(title + ":\n" + "\n".join("• " + r for r in rows))


def _rank_name(level):
    if level >= ROLE_OWNER:
        return "создатель"
    if level == ROLE_SENIOR:
        return "старший админ"
    if level == ROLE_ADMIN:
        return "админ"
    if level == ROLE_JUNIOR:
        return "младший админ"
    return "все"


HANDLERS = {
    "help": cmd_help,
    "commands": cmd_commands,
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
    "chatlock": cmd_chatlock,
    "role": cmd_role,
    "unrole": cmd_unrole,
    "adminlist": cmd_adminlist,
    "hidecreator": cmd_hidecreator,
    "showcreator": cmd_showcreator,
    "availability": cmd_availability,
}


@router.message(F.new_chat_member)
async def on_join(message: Message):
    me = await message.bot.get_chat_member(message.chat.id, message.bot.id)
    for user in message.new_chat_members:
        if user.is_bot and user.id == message.bot.id:
            if not (me.status == ChatMemberStatus.ADMINISTRATOR and me.can_restrict_members):
                await message.answer("Выдайте мне права администратора, чтобы я мог модерировать.")
            continue
        await record_user(user.id, user.username, user.full_name)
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
        count = await get_warn_count(message.chat.id, user.id)
        if count >= WARN_LIMIT_BAN:
            try:
                await message.bot.ban_chat_member(message.chat.id, user.id)
            except Exception:
                pass


@router.message(F.text)
async def route_commands(message: Message):
    if message.from_user and not message.from_user.is_bot:
        await record_user(message.from_user.id, message.from_user.username, message.from_user.full_name)

    # анти-рейдер: locked chat silenced for non-admins, commands included
    if await should_delete_locked(message):
        try:
            await message.delete()
        except Exception:
            pass
        return

    surf_only = await get_chat_surf_only(message.chat.id)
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
        await record_user(message.from_user.id, message.from_user.username, message.from_user.full_name)

    # анти-рейдер: when the chat is locked, delete non-admin messages
    if await should_delete_locked(message):
        try:
            await message.delete()
        except Exception:
            pass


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
