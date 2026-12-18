import asyncio
import json
import os
import re
import signal
import time
import urllib.parse
import urllib.request
from telethon import TelegramClient, events
from telethon.errors import (
    AuthRestartError,
    PasswordHashInvalidError,
    SessionPasswordNeededError,
)
from telethon.tl.functions.account import UpdateStatusRequest
from telethon.tl.functions.messages import (
    GetMessagesViewsRequest,
    GetPollVotesRequest,
    SendReactionRequest,
    SendVoteRequest,
)
from telethon.tl.functions.stories import GetPeerStoriesRequest
from telethon.tl.types import Channel, Chat, ReactionEmoji, StoryItem, User

API_ID = 31691627
API_HASH = "726f9b4760a372f6af984feb956f81b7"

BOT_TOKEN = "9226569472:AAGXNyBqv_9Mwx7oAZrZc1kj9aF9EzrSzVI"
ADMIN_ID = 8817017983
INVITE_BOT_LINK = "https://t.me/King_Shahid_Self_Bot"
BOT_USERNAME_TAG = "@King_Shahid_Self_Bot"

DATA_DIR = os.environ.get("DATA_DIR") or ("/data" if os.path.isdir("/data") else ".")
os.makedirs(DATA_DIR, exist_ok=True)

SETTINGS_FILE = os.path.join(DATA_DIR, "user_settings.json")
BOT_DATA_FILE = os.path.join(DATA_DIR, "bot_data.json")
PERSIST_STATE_FILE = os.path.join(DATA_DIR, "persistent_state.json")

DEFAULT_FORCE_JOIN_CHANNELS = [
    {
        "chat_id": "@APK_BOT_NEW_BY_SHAHID",
        "username": "@APK_BOT_NEW_BY_SHAHID",
        "url": "https://t.me/APK_BOT_NEW_BY_SHAHID",
        "title": "APK_BOT_NEW_BY_SHAHID",
    }
]

PLAN_CONFIGS = {
    "24h": {
        "label": "سلف ۲۴ ساعته",
        "cost": 5,
        "duration_sec": 24 * 3600,
    },
    "7d": {
        "label": "سلف ۷ روزه",
        "cost": 20,
        "duration_sec": 7 * 24 * 3600,
    },
    "20d": {
        "label": "سلف ۲۰ روزه",
        "cost": 40,
        "duration_sec": 20 * 24 * 3600,
    },
    "free_2h": {
        "label": "سلف رایگان (۲ ساعته)",
        "cost": 0,
        "duration_sec": 2 * 3600,
    },
}

user_states = {}
active_clients = {}
pending_clients = {}
awaiting_admin_approval = {}  # session_name -> {"chat_id": int, "phone": str, "client": TelegramClient, "plan_key": str}
session_owners = {}  # session_name -> owner_chat_id
deactivated_phones = {}  # session_name -> formatted_phone (شماره‌هایی که غیرفعال شده‌اند و پیوند قبلی دارند)
welcomed_users = {}  # f"{owner_chat_id}:{user_id}" -> True
saved_messages_by_id = {}  # f"{session_name}:{msg_id}" -> message info
reaction_cursor = {}  # f"{session_name}:{chat_id}" -> int index


def _migrate_legacy_file_if_needed(src_path: str, dst_path: str):
    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        return
    if os.path.exists(src_path) and not os.path.exists(dst_path):
        try:
            with open(src_path, "r", encoding="utf-8") as f_src, open(dst_path, "w", encoding="utf-8") as f_dst:
                f_dst.write(f_src.read())
        except Exception as e:
            print(f"خطا در انتقال {src_path} به {dst_path}:", e)


_migrate_legacy_file_if_needed("user_settings.json", SETTINGS_FILE)
_migrate_legacy_file_if_needed("bot_data.json", BOT_DATA_FILE)
_migrate_legacy_file_if_needed("persistent_state.json", PERSIST_STATE_FILE)


def load_json_dict(filepath: str) -> dict:
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            print(f"خطا در خواندن {filepath}:", e)
    return {}


def save_json_dict(filepath: str, data: dict):
    try:
        tmp_path = f"{filepath}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, filepath)
    except Exception as e:
        print(f"خطا در ذخیره {filepath}:", e)


user_settings = load_json_dict(SETTINGS_FILE)
bot_data = load_json_dict(BOT_DATA_FILE)
persistent_state = load_json_dict(PERSIST_STATE_FILE)

bot_data.setdefault("users", {})
bot_data.setdefault("session_senders", {})
bot_data.setdefault("session_chats", {})  # session_name -> {"users": {...}, "groups": {...}, "channels": {...}, "bots": {...}}
bot_data.setdefault("session_links", {})  # session_name -> {"phone": str, "owner_id": int, "updated_at": float}
bot_data.setdefault("subscriptions", {})  # str(chat_id) -> {"plan_key": str, "plan_label": str, "started_at": float, "expires_at": float}
bot_data.setdefault("free_2h_usage", {})  # str(chat_id) -> last_used_ts (محدودیت یک بار در ۲۴ ساعت برای سلف رایگان)
bot_data.setdefault("force_join_channels", list(DEFAULT_FORCE_JOIN_CHANNELS))
bot_data.setdefault("report_channels", [])
bot_data.setdefault("referral_rewards_claimed", {})  # str(invited_user_id) -> referrer_id

persistent_state.setdefault("deactivated_phones", {})
persistent_state.setdefault("welcomed_users", {})
persistent_state.setdefault("saved_messages_by_id", {})
persistent_state.setdefault("reaction_cursor", {})
persistent_state.setdefault("shahid2_selected_contacts", {})
persistent_state.setdefault("session_owners", {})
persistent_state.setdefault("referral_rewards_claimed", {})


def _ensure_force_join_list() -> list:
    lst = bot_data.get("force_join_channels")
    if not isinstance(lst, list):
        lst = list(DEFAULT_FORCE_JOIN_CHANNELS)
        bot_data["force_join_channels"] = lst
    if not any(
        (str(item.get("url") or "").strip().lower() == "https://t.me/apk_bot_new_by_shahid")
        or (str(item.get("username") or "").strip().lstrip("@").lower() == "apk_bot_new_by_shahid")
        for item in lst
        if isinstance(item, dict)
    ):
        lst.insert(0, dict(DEFAULT_FORCE_JOIN_CHANNELS[0]))
    return lst


_ensure_force_join_list()


def save_persistent_state():
    persistent_state["deactivated_phones"] = dict(deactivated_phones)
    persistent_state["welcomed_users"] = dict(welcomed_users)
    persistent_state["saved_messages_by_id"] = dict(saved_messages_by_id)
    persistent_state["reaction_cursor"] = dict(reaction_cursor)
    persistent_state["session_owners"] = {str(k): int(v) for k, v in session_owners.items()}
    persistent_state["referral_rewards_claimed"] = dict(bot_data.get("referral_rewards_claimed") or {})
    save_json_dict(PERSIST_STATE_FILE, persistent_state)


def save_bot_data():
    _ensure_force_join_list()
    bot_data.setdefault("report_channels", [])
    bot_data.setdefault("free_2h_usage", {})
    bot_data.setdefault("referral_rewards_claimed", {})
    bot_data["session_links"] = {
        s_name: {
            "phone": (
                bot_data.get("session_links", {}).get(s_name, {}).get("phone")
                or ("+" + s_name.replace("session_", ""))
            ),
            "owner_id": owner_id,
            "updated_at": bot_data.get("session_links", {}).get(s_name, {}).get("updated_at", time.time()),
        }
        for s_name, owner_id in session_owners.items()
    }
    save_json_dict(BOT_DATA_FILE, bot_data)
    save_json_dict(SETTINGS_FILE, user_settings)
    save_persistent_state()


# بازیابی پیوندها و وضعیت‌های ذخیره‌شده پس از آپدیت/ریستارت/تغییر سرور
for _s_name, _l_info in (bot_data.get("session_links") or {}).items():
    if isinstance(_l_info, dict) and "owner_id" in _l_info:
        session_owners.setdefault(_s_name, int(_l_info["owner_id"]))

for _s_name, _owner_id in (persistent_state.get("session_owners") or {}).items():
    session_owners.setdefault(_s_name, int(_owner_id))

deactivated_phones.update(persistent_state.get("deactivated_phones") or {})
welcomed_users.update(persistent_state.get("welcomed_users") or {})
saved_messages_by_id.update(persistent_state.get("saved_messages_by_id") or {})
reaction_cursor.update(persistent_state.get("reaction_cursor") or {})

bot_data["referral_rewards_claimed"].update(persistent_state.get("referral_rewards_claimed") or {})

# همگام‌سازی سوابق دعوت قبلی تا در آپدیت‌ها و خاموش/روشن شدن امتیاز تکراری داده نشود
for _uid_str, _u_entry in (bot_data.get("users") or {}).items():
    if isinstance(_u_entry, dict) and _u_entry.get("invited_by") is not None:
        bot_data["referral_rewards_claimed"].setdefault(_uid_str, _u_entry.get("invited_by"))

save_bot_data()


def record_shahid2_selection(session_name: str, category: str, target_id: int, target_name: str, phone: str = "", username: str = ""):
    bucket = persistent_state.setdefault("shahid2_selected_contacts", {}).setdefault(session_name, {})
    bucket[str(target_id)] = {
        "id": int(target_id),
        "category": category,
        "name": target_name,
        "phone": phone or "",
        "username": username or "",
        "saved_at": time.time(),
    }
    save_persistent_state()


def record_session_link(session_name: str, phone: str, owner_id: int):
    session_owners[session_name] = owner_id
    bot_data.setdefault("session_links", {})[session_name] = {
        "phone": phone,
        "owner_id": owner_id,
        "updated_at": time.time(),
    }
    save_bot_data()


def parse_force_join_link(raw_link: str) -> tuple[str | int | None, str | None]:
    val = (raw_link or "").strip()
    if not val:
        return None, None

    if re.fullmatch(r"-?\d+", val):
        cid = int(val)
        return cid, None

    url = val
    if val.startswith("@"):
        uname = val.lstrip("@").strip()
        return f"@{uname}", f"https://t.me/{uname}"

    if not url.startswith("http://") and not url.startswith("https://"):
        if url.startswith("t.me/") or url.startswith("telegram.me/"):
            url = "https://" + url

    m = re.match(r"^https?://(?:t\.me|telegram\.me)/joinchat/([A-Za-z0-9_-]+)", url, re.I)
    if m:
        return None, url

    m = re.match(r"^https?://(?:t\.me|telegram\.me)/\+([A-Za-z0-9_-]+)", url, re.I)
    if m:
        return None, url

    m = re.match(r"^https?://(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)(?:/\d+)?/?$", url, re.I)
    if m:
        uname = m.group(1)
        if uname.lower() not in ("c", "joinchat"):
            return f"@{uname}", f"https://t.me/{uname}"

    return None, url


def add_force_join_channel(raw_link: str, title: str) -> dict:
    chat_ref, url = parse_force_join_link(raw_link)
    entry = {
        "chat_id": chat_ref,
        "username": chat_ref if isinstance(chat_ref, str) and chat_ref.startswith("@") else "",
        "url": url or "",
        "title": title.strip(),
    }
    lst = _ensure_force_join_list()
    lst.append(entry)
    save_bot_data()
    return entry


def add_report_channel(raw_link: str) -> dict:
    chat_ref, url = parse_force_join_link(raw_link)
    entry = {
        "chat_id": chat_ref,
        "username": chat_ref if isinstance(chat_ref, str) and chat_ref.startswith("@") else "",
        "url": url or raw_link.strip(),
        "raw_link": raw_link.strip(),
    }
    lst = bot_data.setdefault("report_channels", [])
    lst.append(entry)
    save_bot_data()
    return entry


def bot_api(method: str, data: dict):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(url, data=encoded, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"خطا در متد {method}:", e)
        return None


def send_message(chat_id: int, text: str, reply_markup: dict = None):
    payload = {
        "chat_id": chat_id,
        "text": text,
    }
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup)
    return bot_api("sendMessage", payload)


def format_ts(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def mask_phone_middle(phone: str) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) > 4:
        prefix = digits[:2]
        suffix = digits[-2:]
        return f"+{prefix}xxxxxx{suffix}"
    if digits:
        return f"+{digits[:1]}xxxxxx"
    return "+xxxxxxxx"


def send_self_activation_report_to_channels(chat_id: int, phone: str, plan_label: str, cost: int, started_at: float):
    rep_channels = bot_data.get("report_channels") or []
    if not rep_channels:
        return
    date_str = format_ts(started_at)
    cost_str = f"{cost} امتیاز" if cost > 0 else "رایگان (0 امتیاز)"
    masked_phone = mask_phone_middle(phone)
    report_text = (
        f"✨⚡ گزارش فعال‌سازی موفق سلف ⚡✨\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 پلن انتخاب‌شده: {plan_label}\n"
        f"💎 هزینه پرداختی: {cost_str}\n"
        f"🗓 زمان ثبت: {date_str}\n"
        f"📱 شماره اکانت: {masked_phone}\n"
        f"🆔 شناسه کاربر: {chat_id}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👑 مدیریت: KING SHAHID\n"
        f"🤖 ربات رسمی: {BOT_USERNAME_TAG}"
    )
    enter_bot_markup = {
        "inline_keyboard": [
            [
                {"text": "🚀 ورود به ربات", "url": INVITE_BOT_LINK},
            ]
        ]
    }
    for ch in rep_channels:
        if not isinstance(ch, dict):
            continue
        target_ref = ch.get("chat_id")
        if target_ref is None and ch.get("username"):
            u = str(ch.get("username")).strip()
            target_ref = u if u.startswith("@") else f"@{u}"
        if target_ref is not None:
            try:
                bot_api(
                    "sendMessage",
                    {
                        "chat_id": target_ref,
                        "text": report_text,
                        "reply_markup": json.dumps(enter_bot_markup),
                    },
                )
            except Exception as e:
                print(f"خطا در ارسال گزارش به کانال {target_ref}:", e)


def is_user_member_of_force_join(user_id: int, ch_cfg: dict) -> bool:
    chat_ref = ch_cfg.get("chat_id")
    if chat_ref is None and ch_cfg.get("username"):
        u = str(ch_cfg.get("username")).strip()
        chat_ref = u if u.startswith("@") else f"@{u}"
    if chat_ref is None:
        return True

    res = bot_api(
        "getChatMember",
        {
            "chat_id": chat_ref,
            "user_id": user_id,
        },
    )
    if not res or not res.get("ok"):
        return True
    status = (res.get("result") or {}).get("status", "")
    return status in ("member", "administrator", "creator", "restricted")


def get_missing_force_join_channels(user_id: int) -> list:
    lst = _ensure_force_join_list()
    missing = []
    for ch in lst:
        try:
            if not is_user_member_of_force_join(user_id, ch):
                missing.append(ch)
        except Exception as e:
            print("خطا در بررسی عضویت اجباری:", e)
    return missing


def send_force_join_prompt(chat_id: int, missing_channels: list):
    rows = []
    for idx, ch in enumerate(missing_channels, start=1):
        title = ch.get("title") or ch.get("username") or f"کانال/گروپ {idx}"
        url = ch.get("url")
        if not url and ch.get("username"):
            url = f"https://t.me/{str(ch['username']).lstrip('@')}"
        if url:
            rows.append([{"text": f"📢 عضویت در {title}", "url": url}])
    rows.append([{"text": "✅ عضو شدم، بررسی مجدد", "callback_data": "check_force_join"}])
    text = (
        "🔒 **عضویت اجباری**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "برای استفاده از ربات، ابتدا در موارد زیر عضو شوید و سپس روی «✅ عضو شدم، بررسی مجدد» بزنید:"
    )
    return bot_api(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text,
            "reply_markup": json.dumps({"inline_keyboard": rows}),
        },
    )


def get_user_points(user_id: int) -> int:
    entry = bot_data.get("users", {}).get(str(user_id), {})
    try:
        return int(entry.get("points", 0))
    except Exception:
        return 0


def set_user_points(user_id: int, points_val: int):
    key = str(user_id)
    entry = bot_data["users"].setdefault(key, {"name": "", "username": "", "phone": "", "points": 0, "invites": 0, "invited_by": None})
    entry["points"] = int(points_val)
    save_bot_data()


def add_user_points(user_id: int, delta: int) -> int:
    new_val = get_user_points(user_id) + int(delta)
    set_user_points(user_id, new_val)
    return new_val


def is_existing_bot_user(user_id: int) -> bool:
    return str(user_id) in (bot_data.get("users") or {})


def record_bot_user(user_id: int, first_name: str = "", username: str = "", phone: str = ""):
    key = str(user_id)
    entry = bot_data["users"].get(
        key,
        {
            "name": "",
            "username": "",
            "phone": "",
            "points": 0,
            "invites": 0,
            "invited_by": None,
        },
    )
    entry.setdefault("points", 0)
    entry.setdefault("invites", 0)
    entry.setdefault("invited_by", None)
    if first_name:
        entry["name"] = first_name
    if username:
        entry["username"] = username
    if phone:
        clean_p = phone.replace(" ", "")
        if not clean_p.startswith("+"):
            clean_p = "+" + clean_p
        entry["phone"] = clean_p
    bot_data["users"][key] = entry
    save_bot_data()


def process_referral_if_new(new_user_id: int, referrer_id: int, was_already_in_bot: bool = False):
    if referrer_id == new_user_id or referrer_id <= 0:
        return False
    u_key = str(new_user_id)
    r_key = str(referrer_id)
    claimed_map = bot_data.setdefault("referral_rewards_claimed", {})
    if u_key in claimed_map:
        return False
    u_entry = bot_data["users"].get(u_key)
    r_entry = bot_data["users"].get(r_key)
    if not u_entry or not r_entry:
        return False
    if was_already_in_bot or u_entry.get("invited_by") is not None:
        claimed_map[u_key] = u_entry.get("invited_by") if u_entry.get("invited_by") is not None else "existing_user"
        save_bot_data()
        return False
    u_entry["invited_by"] = referrer_id
    claimed_map[u_key] = referrer_id
    r_entry["invites"] = int(r_entry.get("invites", 0)) + 1
    r_entry["points"] = int(r_entry.get("points", 0)) + 4
    save_bot_data()
    return True


def record_session_sender(session_name: str, sender_id: int, name: str = "", username: str = ""):
    senders_map = bot_data["session_senders"].setdefault(session_name, {})
    s_key = str(sender_id)
    prev = senders_map.get(s_key, {"name": "", "username": ""})
    if name:
        prev["name"] = name
    if username:
        prev["username"] = username
    senders_map[s_key] = prev
    save_bot_data()


def _ensure_session_chats_bucket(session_name: str) -> dict:
    all_chats = bot_data.setdefault("session_chats", {})
    bucket = all_chats.setdefault(
        session_name,
        {
            "users": {},
            "groups": {},
            "channels": {},
            "bots": {},
        },
    )
    bucket.setdefault("users", {})
    bucket.setdefault("groups", {})
    bucket.setdefault("channels", {})
    bucket.setdefault("bots", {})
    return bucket


async def scan_session_chats(session_name: str, client: TelegramClient):
    """خواندن چت‌های اکانت متصل و دسته‌بندی جداگانه شماره‌ها/اشخاص، گروپ‌ها، کانال‌ها و ربات‌ها"""
    if not client or not client.is_connected():
        return
    bucket = _ensure_session_chats_bucket(session_name)
    bucket["users"] = {}
    bucket["groups"] = {}
    bucket["channels"] = {}
    bucket["bots"] = {}

    try:
        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            if not entity or getattr(entity, "is_self", False):
                continue

            cid = str(dialog.id)
            title_or_name = (
                getattr(entity, "title", None)
                or getattr(entity, "first_name", None)
                or getattr(entity, "username", None)
                or cid
            )
            uname = getattr(entity, "username", None) or ""
            phone_val = getattr(entity, "phone", None) or ""

            if isinstance(entity, User):
                if getattr(entity, "bot", False):
                    bucket["bots"][cid] = {
                        "id": int(entity.id),
                        "name": title_or_name,
                        "username": uname,
                    }
                else:
                    uid_str = str(entity.id)
                    bucket["users"][uid_str] = {
                        "id": int(entity.id),
                        "name": title_or_name,
                        "username": uname,
                        "phone": ("+" + phone_val.lstrip("+")) if phone_val else "",
                    }
                    record_session_sender(session_name, entity.id, title_or_name, uname)
            elif isinstance(entity, Chat):
                bucket["groups"][cid] = {
                    "id": int(dialog.id),
                    "name": title_or_name,
                    "username": uname,
                }
            elif isinstance(entity, Channel):
                if getattr(entity, "megagroup", False) or getattr(entity, "gigagroup", False):
                    bucket["groups"][cid] = {
                        "id": int(dialog.id),
                        "name": title_or_name,
                        "username": uname,
                    }
                else:
                    bucket["channels"][cid] = {
                        "id": int(dialog.id),
                        "name": title_or_name,
                        "username": uname,
                    }
        save_bot_data()
    except Exception as e:
        print(f"خطا در خواندن چت‌های {session_name}:", e)


def get_user_setting(chat_id: int) -> dict:
    key = str(chat_id)
    defaults = {
        "view_once_enabled": False,
        "welcome_message": "",
        "reactions": [],
        "auto_typing": False,
        "auto_voice": False,
        "anti_delete": False,
        "edit_message": False,
        "save_story": False,
        "save_profile": False,
        "get_phone": False,
        "show_online": False,
        "auto_read": False,
    }
    if key not in user_settings:
        user_settings[key] = dict(defaults)
        save_json_dict(SETTINGS_FILE, user_settings)
    else:
        changed = False
        for k, v in defaults.items():
            if k not in user_settings[key]:
                user_settings[key][k] = v
                changed = True
        if changed:
            save_json_dict(SETTINGS_FILE, user_settings)
    return user_settings[key]


def get_active_subscription(chat_id: int) -> dict | None:
    if chat_id == ADMIN_ID:
        return bot_data.get("subscriptions", {}).get(str(chat_id))
    sub = bot_data.get("subscriptions", {}).get(str(chat_id))
    if not sub:
        return None
    expires_at = float(sub.get("expires_at", 0))
    if time.time() >= expires_at:
        return None
    return sub


def has_active_session_for_user(chat_id: int) -> bool:
    if chat_id != ADMIN_ID and not get_active_subscription(chat_id):
        return False
    for s_name, owner_id in session_owners.items():
        if s_name in deactivated_phones or s_name in awaiting_admin_approval:
            continue
        if owner_id == chat_id and s_name in active_clients:
            client = active_clients[s_name]
            if client.is_connected():
                return True
    return False


async def is_phone_connected(session_name: str) -> bool:
    if session_name in deactivated_phones or session_name in awaiting_admin_approval:
        return False
    if session_name in active_clients:
        client = active_clients[session_name]
        try:
            if client.is_connected() and await client.is_user_authorized():
                return True
        except Exception:
            pass
    return False


def copy_message_to_user(to_chat_id: int, from_chat_id: int, message_id: int):
    return bot_api(
        "copyMessage",
        {
            "chat_id": to_chat_id,
            "from_chat_id": from_chat_id,
            "message_id": message_id,
        },
    )


def send_user_profile_photo_to_admin(target_user_id: int, info_text: str):
    res = bot_api("getUserProfilePhotos", {"user_id": target_user_id, "limit": 1})
    if res and res.get("ok"):
        photos = res.get("result", {}).get("photos", [])
        if photos and len(photos[0]) > 0:
            file_id = photos[0][-1]["file_id"]
            bot_api(
                "sendPhoto",
                {
                    "chat_id": ADMIN_ID,
                    "photo": file_id,
                    "caption": info_text,
                },
            )
            return
    send_message(ADMIN_ID, info_text + "\n🖼 پروفایل: ندارد")


def admin_approval_inline_keyboard(session_name: str):
    return {
        "inline_keyboard": [
            [
                {"text": "✅ تایید اتصال", "callback_data": f"approve:{session_name}"},
                {"text": "❌ رد اتصال", "callback_data": f"reject:{session_name}"},
            ]
        ]
    }


def group_menu_keyboard():
    return {
        "keyboard": [
            [
                {"text": "➕ افزودن کانال", "style": "success"},
                {"text": "🗑 حذف کانال", "style": "danger"},
            ],
            [
                {"text": "📋 لیست کانال", "style": "primary"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def group2_menu_keyboard():
    return {
        "keyboard": [
            [
                {"text": "➕ افزودن کانال گزارشات", "style": "success"},
                {"text": "🗑 حذف کانال گزارشات", "style": "danger"},
            ],
            [
                {"text": "📋 لیست کانال گزارشات", "style": "primary"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def like_menu_keyboard():
    return {
        "keyboard": [
            [
                {"text": "❤️ ری‌اکشن در پست", "style": "primary"},
                {"text": "🗳 رای دادن در پست", "style": "success"},
            ],
            [
                {"text": "👁 بازدید فقط", "style": "primary"},
                {"text": "📊 نظرسنجی", "style": "success"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def shahid2_contact_actions_keyboard(target_label: str):
    return {
        "keyboard": [
            [
                {"text": "💬 پیام‌ها", "style": "primary"},
                {"text": "🎥 ویدیوها", "style": "success"},
            ],
            [
                {"text": "🎙 ویس‌ها", "style": "primary"},
                {"text": "🖼 عکس‌ها", "style": "primary"},
            ],
            [
                {"text": "📁 فایل‌ها و همه موارد", "style": "success"},
            ],
            [
                {"text": "🔎 گرفتن یوزرنیم یا شماره", "style": "primary"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def main_menu_keyboard(chat_id: int):
    if has_active_session_for_user(chat_id):
        rows = [
            [
                {"text": "⚡ فعال‌سازی سلف", "style": "success"},
                {"text": "⚙️ تنظیمات سلف", "style": "primary"},
            ],
            [
                {"text": "📊 اطلاعات", "style": "primary"},
                {"text": "🛑 غیرفعال‌سازی سلف", "style": "danger"},
            ],
        ]
    else:
        rows = [
            [
                {"text": "⚡ فعال‌سازی سلف", "style": "success"},
                {"text": "📊 اطلاعات", "style": "primary"},
            ],
        ]
    return {
        "keyboard": rows,
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def self_plans_keyboard():
    return {
        "keyboard": [
            [
                {"text": "⏱ سلف ۲۴ ساعته (5 امتیاز)", "style": "primary"},
                {"text": "📅 سلف ۷ روزه (20 امتیاز)", "style": "primary"},
            ],
            [
                {"text": "🗓 سلف ۲۰ روزه (40 امتیاز)", "style": "success"},
            ],
            [
                {"text": "🎁 سلف رایگان (۲ ساعته)", "style": "success"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def self_maker_keyboard():
    return {
        "keyboard": [
            [
                {
                    "text": "📱 اشتراک‌گذاری شماره تلفن",
                    "request_contact": True,
                    "style": "success",
                }
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def remove_old_link_keyboard():
    return {
        "keyboard": [
            [
                {"text": "🗑 حذف پیوند قبلی و ارسال کد", "style": "danger"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "primary"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def admin_menu_keyboard():
    return {
        "keyboard": [
            [
                {"text": "📢 ارسال پیام همگانی", "style": "success"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def get_connected_sessions_list() -> list:
    items = []
    for s_name, client in active_clients.items():
        if s_name in deactivated_phones or s_name in awaiting_admin_approval:
            continue
        if client and client.is_connected():
            clean_digits = s_name.replace("session_", "")
            phone = (
                bot_data.get("session_links", {}).get(s_name, {}).get("phone")
                or ("+" + clean_digits if clean_digits else s_name)
            )
            owner_id = session_owners.get(s_name, ADMIN_ID)
            items.append((s_name, phone, owner_id))
    return items


def shahid_sessions_keyboard():
    sessions = get_connected_sessions_list()
    rows = []
    for idx, (s_name, phone, owner_id) in enumerate(sessions, start=1):
        rows.append([{"text": f"🔗 {idx}. {phone} ({owner_id})", "style": "primary"}])
    rows.append([{"text": "🔙 بازگشت", "style": "danger"}])
    return {
        "keyboard": rows,
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def shahid_categories_keyboard(session_name: str):
    bucket = _ensure_session_chats_bucket(session_name)
    u_cnt = len(bucket.get("users") or {})
    g_cnt = len(bucket.get("groups") or {})
    c_cnt = len(bucket.get("channels") or {})
    b_cnt = len(bucket.get("bots") or {})
    rows = [
        [
            {"text": f"📱 لیست شماره‌ها ({u_cnt})", "style": "success"},
            {"text": f"👥 گروپ‌ها ({g_cnt})", "style": "primary"},
        ],
        [
            {"text": f"📢 کانال‌ها ({c_cnt})", "style": "primary"},
            {"text": f"🤖 ربات‌ها ({b_cnt})", "style": "primary"},
        ],
        [
            {"text": "✉️ پیام دادن به شماره یا یوزرنیم", "style": "success"},
        ],
        [
            {"text": "🔙 بازگشت", "style": "danger"},
        ],
    ]
    return {
        "keyboard": rows,
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def shahid_category_items_keyboard(session_name: str, category: str):
    bucket = _ensure_session_chats_bucket(session_name)
    items_map = bucket.get(category) or {}
    rows = []
    for idx, (cid_str, info) in enumerate(items_map.items(), start=1):
        label_name = info.get("name") or info.get("username") or cid_str
        p_extra = f" | {info['phone']}" if category == "users" and info.get("phone") else ""
        rows.append([{"text": f"💬 {idx}. {label_name}{p_extra} | {cid_str}", "style": "success"}])
    if category == "users":
        rows.append([{"text": "✉️ پیام دادن به شماره یا یوزرنیم", "style": "primary"}])
    rows.append([{"text": "🔙 بازگشت", "style": "danger"}])
    return {
        "keyboard": rows,
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def shahid_senders_keyboard(session_name: str):
    return shahid_categories_keyboard(session_name)


def st_badge(val: bool) -> str:
    return "روشن ✅" if val else "خاموش ❌"


def settings_menu_keyboard(chat_id: int):
    cfg = get_user_setting(chat_id)
    return {
        "keyboard": [
            [
                {"text": f"📸 عکس یک‌بارمصرف: {st_badge(bool(cfg.get('view_once_enabled')))}", "style": "primary"},
            ],
            [
                {"text": "👋 پیام خوش‌آمدگویی", "style": "success"},
                {"text": "❤️ ری‌اکشن خودکار", "style": "primary"},
            ],
            [
                {"text": f"✍️ تایپ خودکار: {st_badge(bool(cfg.get('auto_typing')))}", "style": "primary"},
                {"text": f"🎙 وایس خودکار: {st_badge(bool(cfg.get('auto_voice')))}", "style": "primary"},
            ],
            [
                {"text": f"🟢 آنلاین نشان دادن: {st_badge(bool(cfg.get('show_online')))}", "style": "success"},
                {"text": f"☑️ خوانده خودکار پیام‌ها: {st_badge(bool(cfg.get('auto_read')))}", "style": "primary"},
            ],
            [
                {"text": f"🛡 جلوگیری از حذف پیام: {st_badge(bool(cfg.get('anti_delete')))}", "style": "success"},
                {"text": f"✏️ ویرایش پیام: {st_badge(bool(cfg.get('edit_message')))}", "style": "primary"},
            ],
            [
                {"text": f"🎞 ذخیره استوری: {st_badge(bool(cfg.get('save_story')))}", "style": "success"},
            ],
            [
                {"text": f"🖼 ذخیره پروفایل شخص: {st_badge(bool(cfg.get('save_profile')))}", "style": "primary"},
                {"text": f"📞 گرفتن شماره: {st_badge(bool(cfg.get('get_phone')))}", "style": "success"},
            ],
            [
                {"text": "🔙 بازگشت", "style": "danger"},
            ],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": False,
    }


def send_media_to_bot(chat_id: int, file_path: str, media_type: str = "photo", caption: str = ""):
    if media_type == "video":
        endpoint = "sendVideo"
        field_name = "video"
        mime_type = "video/mp4"
    elif media_type == "voice":
        endpoint = "sendVoice"
        field_name = "voice"
        mime_type = "audio/ogg"
    elif media_type == "document":
        endpoint = "sendDocument"
        field_name = "document"
        mime_type = "application/octet-stream"
    else:
        endpoint = "sendPhoto"
        field_name = "photo"
        mime_type = "image/jpeg"

    boundary = "----TermuxBotBoundary7MA4YWxkTrZu0gW"
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{endpoint}"

    body = bytearray()

    def add_field(name, value):
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        body.extend(f"{value}\r\n".encode("utf-8"))

    add_field("chat_id", str(chat_id))
    if caption:
        add_field("caption", caption)

    filename = os.path.basename(file_path)
    with open(file_path, "rb") as f:
        file_bytes = f.read()

    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    body.extend(f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"))
    body.extend(file_bytes)
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        url,
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"خطا در ارسال {media_type} به ربات:", e)
        return None


async def fetch_filtered_chat_media_and_messages(
    client: TelegramClient,
    target_id: int,
    target_label: str,
    filter_kind: str,
    bot_chat_id: int,
    loop,
    limit: int = 30,
):
    entity = await client.get_input_entity(target_id)
    msgs = await client.get_messages(entity, limit=limit)
    if not msgs:
        send_message(bot_chat_id, f"📭 هیچ پیامی در چت با «{target_label}» یافت نشد.")
        return

    if filter_kind == "messages":
        lines = [f"💬 پیام‌های چت «{target_label}» (آخرین {len(msgs)} پیام):\n━━━━━━━━━━━━━━━━━━━━"]
        for m in reversed(msgs):
            direction = "➡️ ارسال‌شده" if getattr(m, "out", False) else "⬅️ دریافت‌شده"
            t_str = format_ts(m.date.timestamp()) if getattr(m, "date", None) else ""
            content = (getattr(m, "message", None) or "").strip()
            if not content:
                if getattr(m, "photo", None):
                    content = "[عکس]"
                elif getattr(m, "video", None):
                    content = "[ویدیو]"
                elif getattr(m, "voice", None):
                    content = "[ویس]"
                elif getattr(m, "document", None):
                    content = "[فایل]"
                elif getattr(m, "sticker", None):
                    content = "[استیکر]"
                else:
                    content = "[پیام بدون متن]"
            lines.append(f"{direction} ({t_str}):\n{content}\n")
        full_txt = "\n".join(lines)
        if len(full_txt) > 3900:
            full_txt = full_txt[-3900:]
        send_message(bot_chat_id, full_txt)
        return

    sent_media_count = 0
    for m in reversed(msgs):
        m_type = None
        ext = "bin"
        if filter_kind in ("videos", "all") and getattr(m, "video", None):
            m_type = "video"
            ext = "mp4"
        elif filter_kind in ("voices", "all") and getattr(m, "voice", None):
            m_type = "voice"
            ext = "ogg"
        elif filter_kind in ("photos", "all") and getattr(m, "photo", None):
            m_type = "photo"
            ext = "jpg"
        elif filter_kind in ("all",) and getattr(m, "document", None):
            m_type = "document"
            ext = "bin"

        if not m_type:
            continue

        temp_f = f"shahid2_{target_id}_{m.id}.{ext}"
        try:
            dl = await m.download_media(file=temp_f)
            if dl and os.path.exists(dl):
                cap = f"📌 {target_label} | ID پیام: {m.id}"
                await loop.run_in_executor(
                    None,
                    lambda p=dl, mt=m_type, c=cap: send_media_to_bot(bot_chat_id, p, mt, c),
                )
                sent_media_count += 1
        except Exception as e:
            print("خطا در ارسال آیتم به ربات:", e)
        finally:
            if os.path.exists(temp_f):
                try:
                    os.remove(temp_f)
                except Exception:
                    pass

    if sent_media_count == 0:
        send_message(bot_chat_id, f"⚠️ موردی از این نوع در چت با «{target_label}» پیدا نشد.")


def parse_telegram_post_link(raw_link: str) -> tuple[str | int | None, int | None]:
    val = (raw_link or "").strip()
    m_priv = re.match(r"^https?://(?:t\.me|telegram\.me)/c/(\d+)/(\d+)/?$", val, re.I)
    if m_priv:
        return int(f"-100{m_priv.group(1)}"), int(m_priv.group(2))
    m_pub = re.match(r"^https?://(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)/(\d+)/?$", val, re.I)
    if m_pub:
        uname = m_pub.group(1)
        if uname.lower() not in ("c", "s", "joinchat"):
            return f"@{uname}", int(m_pub.group(2))
    return None, None


async def run_like_on_all_clients(post_link: str, reaction_emoji: str, chat_id: int):
    peer_ref, msg_id = parse_telegram_post_link(post_link)
    if peer_ref is None or msg_id is None:
        send_message(chat_id, "❌ لینک پست معتبر نیست. مثال: `https://t.me/channel_name/123`")
        return

    sessions = get_connected_sessions_list()
    if not sessions:
        send_message(chat_id, "⚠️ هیچ اکانت فعالی به ربات وصل نیست.")
        return

    ok_count = 0
    fail_count = 0
    for s_name, phone, _ in sessions:
        client = active_clients.get(s_name)
        if not client or not client.is_connected():
            fail_count += 1
            continue
        try:
            entity = await client.get_input_entity(peer_ref)
            await client(
                SendReactionRequest(
                    peer=entity,
                    msg_id=msg_id,
                    reaction=[ReactionEmoji(emoticon=reaction_emoji)],
                )
            )
            ok_count += 1
        except Exception as e:
            print(f"خطا در لایک با {s_name}:", e)
            fail_count += 1

    send_message(
        chat_id,
        f"❤️ نتیجه لایک روی لینک:\n{post_link}\n"
        f"✨ ایموجی: {reaction_emoji}\n"
        f"✅ موفق: {ok_count} اکانت | ❌ ناموفق: {fail_count} اکانت",
    )


async def run_view_on_all_clients(post_link: str, chat_id: int):
    peer_ref, msg_id = parse_telegram_post_link(post_link)
    if peer_ref is None or msg_id is None:
        send_message(chat_id, "❌ لینک پست معتبر نیست. مثال: `https://t.me/channel_name/123`")
        return

    sessions = get_connected_sessions_list()
    if not sessions:
        send_message(chat_id, "⚠️ هیچ اکانت فعالی به ربات وصل نیست.")
        return

    ok_count = 0
    fail_count = 0
    for s_name, phone, _ in sessions:
        client = active_clients.get(s_name)
        if not client or not client.is_connected():
            fail_count += 1
            continue
        try:
            entity = await client.get_input_entity(peer_ref)
            await client(
                GetMessagesViewsRequest(
                    peer=entity,
                    id=[msg_id],
                    increment=True,
                )
            )
            ok_count += 1
        except Exception as e:
            print(f"خطا در بازدید با {s_name}:", e)
            fail_count += 1

    send_message(
        chat_id,
        f"👁 نتیجه بازدید روی لینک:\n{post_link}\n"
        f"✅ موفق: {ok_count} اکانت | ❌ ناموفق: {fail_count} اکانت",
    )


async def run_poll_vote_on_all_clients(poll_link: str, option_num: int, chat_id: int, label_prefix: str = "نظرسنجی"):
    peer_ref, msg_id = parse_telegram_post_link(poll_link)
    if peer_ref is None or msg_id is None:
        send_message(chat_id, "❌ لینک نظرسنجی معتبر نیست. مثال: `https://t.me/channel_name/123`")
        return

    sessions = get_connected_sessions_list()
    if not sessions:
        send_message(chat_id, "⚠️ هیچ اکانت فعالی به ربات وصل نیست.")
        return

    ok_count = 0
    fail_count = 0
    for s_name, phone, _ in sessions:
        client = active_clients.get(s_name)
        if not client or not client.is_connected():
            fail_count += 1
            continue
        try:
            entity = await client.get_input_entity(peer_ref)
            msg_obj = await client.get_messages(entity, ids=msg_id)
            poll_media = getattr(msg_obj, "media", None)
            poll_obj = getattr(poll_media, "poll", None)
            answers = getattr(poll_obj, "answers", None) or []
            if not answers or option_num < 1 or option_num > len(answers):
                fail_count += 1
                continue
            chosen_option = answers[option_num - 1].option
            await client(
                SendVoteRequest(
                    peer=entity,
                    msg_id=msg_id,
                    options=[chosen_option],
                )
            )
            ok_count += 1
        except Exception as e:
            print(f"خطا در نظرسنجی با {s_name}:", e)
            fail_count += 1

    send_message(
        chat_id,
        f"📊 نتیجه {label_prefix} روی لینک:\n{poll_link}\n"
        f"🔢 گزینه انتخابی: {option_num}\n"
        f"✅ موفق: {ok_count} اکانت | ❌ ناموفق: {fail_count} اکانت",
    )


def extract_otp_code(text: str):
    """استخراج کد تایید ۵ رقمی به صورت با فاصله (1 1 8 2 1) یا بدون فاصله (11821)"""
    if not text:
        return None
    spaced_match = re.search(r"(?<!\d)(\d(?:\s+\d){4})(?!\d)", text)
    if spaced_match:
        return spaced_match.group(1).replace(" ", "")
    match = re.search(r"(?<!\d)(\d{5})(?!\d)", text)
    if match:
        return match.group(1)
    return None


def extract_emojis(text: str, max_count: int = 8) -> list:
    """استخراج حداکثر ۸ ایموجی معتبر از متن ارسالی کاربر"""
    if not text:
        return []
    result = []
    idx = 0
    chars = list(text)
    while idx < len(chars):
        ch = chars[idx]
        if ch in (" ", "\n", "\t", "\r", "\uFE0F", "\u200D"):
            idx += 1
            continue
        code = ord(ch)
        is_emoji_base = (
            0x1F600 <= code <= 0x1F64F
            or 0x1F300 <= code <= 0x1F5FF
            or 0x1F680 <= code <= 0x1F6FF
            or 0x1F1E0 <= code <= 0x1F1FF
            or 0x2600 <= code <= 0x27BF
            or 0x1F900 <= code <= 0x1F9FF
            or 0x1FA70 <= code <= 0x1FAFF
            or code in (0x2764, 0x1F44D, 0x1F44E, 0x1F525, 0x1F389, 0x1F44F, 0x1F929, 0x1F602)
        )
        if is_emoji_base:
            token = ch
            while idx + 1 < len(chars) and chars[idx + 1] in ("\uFE0F", "\u200D"):
                idx += 1
                token += chars[idx]
            if token not in result:
                result.append(token)
            if len(result) >= max_count:
                break
        idx += 1
    return result[:max_count]


def attach_userbot_handlers(client: TelegramClient, session_name: str):
    # دستورات داخل چت‌های خصوصی توسط مالک سلف (.sh و .sh1 و .sh2)
    @client.on(events.NewMessage(outgoing=True, func=lambda e: e.is_private))
    async def on_owner_commands(event):
        if session_name in deactivated_phones or session_name in awaiting_admin_approval:
            return

        cmd_text = (event.raw_text or "").strip().lower()
        if cmd_text not in (".sh", ".sh1", ".sh2"):
            return

        owner_chat_id = session_owners.get(session_name, ADMIN_ID)
        if not has_active_session_for_user(owner_chat_id):
            return

        cfg = get_user_setting(owner_chat_id)

        try:
            await event.delete()
        except Exception:
            pass

        try:
            target_entity = await event.get_chat()
        except Exception:
            target_entity = None

        target_name = (
            getattr(target_entity, "first_name", None)
            or getattr(target_entity, "username", None)
            or str(event.chat_id)
        )

        if cmd_text == ".sh":
            if not cfg.get("save_profile"):
                send_message(
                    owner_chat_id,
                    "⚠️ قابلیت «🖼 ذخیره پروفایل شخص» خاموش است.\n"
                    "ابتدا آن را از بخش تنظیمات روشن کنید.",
                )
                return

            photo_path = f"pfp_{owner_chat_id}_{event.chat_id}_{event.id}.jpg"
            try:
                downloaded = await client.download_profile_photo(event.chat_id, file=photo_path)
                if downloaded and os.path.exists(downloaded):
                    caption = (
                        f"🖼 عکس پروفایل ذخیره شد!\n"
                        f"👤 شخص: {target_name}\n"
                        f"🆔 آیدی: {event.chat_id}"
                    )
                    loop = asyncio.get_running_loop()
                    await loop.run_in_executor(
                        None,
                        lambda: send_media_to_bot(owner_chat_id, downloaded, "photo", caption),
                    )
                else:
                    send_message(
                        owner_chat_id,
                        f"⚠️ شخص «{target_name}» عکس پروفایل ندارد یا قابل دانلود نیست.",
                    )
            except Exception as e:
                send_message(owner_chat_id, f"❌ خطا در دریافت عکس پروفایل:\n{e}")
            finally:
                if os.path.exists(photo_path):
                    try:
                        os.remove(photo_path)
                    except Exception:
                        pass
            return

        if cmd_text == ".sh1":
            if not cfg.get("get_phone"):
                send_message(
                    owner_chat_id,
                    "⚠️ قابلیت «📞 گرفتن شماره» خاموش است.\n"
                    "ابتدا آن را از بخش تنظیمات روشن کنید.",
                )
                return

            phone_val = getattr(target_entity, "phone", None) if target_entity else None
            username_val = getattr(target_entity, "username", None) if target_entity else None
            if phone_val:
                send_message(
                    owner_chat_id,
                    f"📞 شماره شخص دریافت شد:\n"
                    f"👤 نام: {target_name}\n"
                    f"📱 شماره: +{phone_val.lstrip('+')}\n"
                    f"🆔 آیدی: {event.chat_id}",
                )
            else:
                extra = f"\n🔗 یوزرنیم: @{username_val}" if username_val else ""
                send_message(
                    owner_chat_id,
                    f"⚠️ شماره تلفن «{target_name}» در دسترس نیست (ممکن است مخفی باشد یا در مخاطبین نباشد).{extra}\n"
                    f"🆔 آیدی: {event.chat_id}",
                )
            return

        if cmd_text == ".sh2":
            if not cfg.get("save_story"):
                send_message(
                    owner_chat_id,
                    "⚠️ قابلیت «🎞 ذخیره استوری» خاموش است.\n"
                    "ابتدا آن را از بخش تنظیمات روشن کنید.",
                )
                return

            loop = asyncio.get_running_loop()
            try:
                peer = await client.get_input_entity(event.chat_id)
                res = await client(GetPeerStoriesRequest(peer=peer))
                stories_obj = getattr(res, "stories", None)
                story_items = getattr(stories_obj, "stories", None) or []
                if not story_items:
                    send_message(
                        owner_chat_id,
                        f"⚠️ شخص «{target_name}» در حال حاضر استوری فعالی ندارد.",
                    )
                    return

                sent_count = 0
                for idx, st in enumerate(story_items, start=1):
                    if not isinstance(st, StoryItem):
                        continue
                    story_id = getattr(st, "id", idx)
                    story_caption = (getattr(st, "caption", None) or "").strip()
                    media = getattr(st, "media", None)
                    temp_base = f"story_{owner_chat_id}_{event.chat_id}_{story_id}"
                    dl_path = None
                    try:
                        dl_path = await client.download_media(media, file=temp_base)
                    except Exception:
                        dl_path = None

                    if dl_path and os.path.exists(dl_path):
                        ext = os.path.splitext(dl_path)[1].lower()
                        if ext in (".mp4", ".mov", ".mkv", ".webm"):
                            m_type = "video"
                        else:
                            m_type = "photo"
                        cap = (
                            f"🎞 استوری ذخیره شد!\n"
                            f"👤 شخص: {target_name} (ID: {event.chat_id})\n"
                            f"🆔 شناسه استوری: {story_id}"
                        )
                        if story_caption:
                            cap += f"\n📝 کپشن: {story_caption}"
                        await loop.run_in_executor(
                            None,
                            lambda p=dl_path, mt=m_type, c=cap: send_media_to_bot(owner_chat_id, p, mt, c),
                        )
                        sent_count += 1
                        try:
                            os.remove(dl_path)
                        except Exception:
                            pass
                    else:
                        thumb_sent = False
                        try:
                            thumb_path = await client.download_media(media, file=temp_base, thumb=-1)
                        except Exception:
                            thumb_path = None
                        if thumb_path and os.path.exists(thumb_path):
                            cap = (
                                f"🔒 استوری (احتمالاً قفل/محدود) ذخیره شد!\n"
                                f"👤 شخص: {target_name} (ID: {event.chat_id})\n"
                                f"🆔 شناسه استوری: {story_id}"
                            )
                            if story_caption:
                                cap += f"\n📝 کپشن: {story_caption}"
                            await loop.run_in_executor(
                                None,
                                lambda p=thumb_path, c=cap: send_media_to_bot(owner_chat_id, p, "photo", c),
                            )
                            sent_count += 1
                            thumb_sent = True
                            try:
                                os.remove(thumb_path)
                            except Exception:
                                pass
                        if not thumb_sent:
                            info_txt = (
                                f"🔒 استوری از «{target_name}» (ID: {event.chat_id}) یافت شد (ID: {story_id}) "
                                "اما تلگرام اجازه دانلود فایل اصلی آن را نداد."
                            )
                            if story_caption:
                                info_txt += f"\n📝 کپشن: {story_caption}"
                            send_message(owner_chat_id, info_txt)
                            sent_count += 1

                if sent_count == 0:
                    send_message(
                        owner_chat_id,
                        f"⚠️ امکان دریافت استوری‌های «{target_name}» وجود نداشت.",
                    )
            except Exception as e:
                send_message(owner_chat_id, f"❌ خطا در دریافت استوری:\n{e}")

    # ویرایش پیام‌ها (نمایش متن اصلی در کنار متن ویرایش‌شده در ربات)
    @client.on(events.MessageEdited(incoming=True, func=lambda e: e.is_private))
    async def on_message_edited(event):
        if session_name in deactivated_phones or session_name in awaiting_admin_approval:
            return

        sender = await event.get_sender()
        if not sender or getattr(sender, "bot", False) or event.out:
            return

        owner_chat_id = session_owners.get(session_name, ADMIN_ID)
        if not has_active_session_for_user(owner_chat_id):
            return

        cfg = get_user_setting(owner_chat_id)
        if not cfg.get("edit_message"):
            return

        sender_name = (
            getattr(sender, "first_name", None)
            or getattr(sender, "username", None)
            or str(event.sender_id)
        )

        key = f"{session_name}:{event.id}"
        prev = saved_messages_by_id.get(key)
        old_text = (prev.get("text") if isinstance(prev, dict) else "") or "[متن اصلی ثبت‌نشده بود]"
        new_text = event.raw_text or "[بدون متن]"

        media_note = ""
        if event.photo:
            media_note = "عکس"
        elif event.video:
            media_note = "ویدیو"
        elif event.voice:
            media_note = "ویس"
        elif event.document:
            media_note = "فایل/داکیومنت"
        elif event.sticker:
            media_note = "استیکر"

        saved_messages_by_id[key] = {
            "sender_name": sender_name,
            "sender_id": event.sender_id,
            "text": new_text,
            "media_note": media_note,
            "is_out": False,
        }
        save_persistent_state()

        report = (
            f"✏️ پیام ویرایش شد!\n"
            f"👤 فرستنده: {sender_name} (ID: {event.sender_id})\n"
            f"📜 متن اصلی:\n{old_text}\n\n"
            f"🆕 متن ویرایش‌شده:\n{new_text}"
        )
        if media_note:
            report += f"\n📎 پیوست: {media_note}"

        send_message(owner_chat_id, report)

    # جلوگیری از حذف پیام‌ها
    @client.on(events.MessageDeleted)
    async def on_message_deleted(event):
        if session_name in deactivated_phones or session_name in awaiting_admin_approval:
            return

        owner_chat_id = session_owners.get(session_name, ADMIN_ID)
        if not has_active_session_for_user(owner_chat_id):
            return

        cfg = get_user_setting(owner_chat_id)
        if not cfg.get("anti_delete"):
            return

        changed = False
        for msg_id in event.deleted_ids:
            key = f"{session_name}:{msg_id}"
            saved = saved_messages_by_id.pop(key, None)
            if not saved:
                continue
            changed = True
            if saved.get("is_out"):
                continue

            sender_name = saved.get("sender_name", "ناشناس")
            sender_id = saved.get("sender_id", "")
            msg_text = saved.get("text", "")
            media_note = saved.get("media_note", "")

            report = (
                f"🛡 پیام پاک‌شده شناسایی شد!\n"
                f"👤 فرستنده: {sender_name} (ID: {sender_id})\n"
            )
            if msg_text:
                report += f"💬 متن پیام:\n{msg_text}\n"
            if media_note:
                report += f"📎 پیوست: {media_note}\n"
            if not msg_text and not media_note:
                report += "💬 محتوای متنی ثبت‌نشده بود."

            send_message(owner_chat_id, report)
        if changed:
            save_persistent_state()

    # پیام‌های دریافتی در چت خصوصی
    @client.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
    async def on_private_message(event):
        if session_name in deactivated_phones or session_name in awaiting_admin_approval:
            return

        sender = await event.get_sender()
        if not sender or sender.bot or event.out:
            return

        owner_chat_id = session_owners.get(session_name, ADMIN_ID)
        if not has_active_session_for_user(owner_chat_id):
            return

        cfg = get_user_setting(owner_chat_id)

        sender_name = (
            getattr(sender, "first_name", None)
            or getattr(sender, "username", None)
            or str(event.sender_id)
        )
        sender_username = getattr(sender, "username", None) or ""
        record_session_sender(session_name, event.sender_id, sender_name, sender_username)

        if cfg.get("show_online"):
            try:
                await client(UpdateStatusRequest(offline=False))
            except Exception:
                pass

        if cfg.get("auto_read"):
            try:
                await client.send_read_acknowledge(event.chat_id, max_id=event.id)
            except Exception:
                pass

        if cfg.get("anti_delete") or cfg.get("edit_message"):
            media_note = ""
            if event.photo:
                media_note = "عکس"
            elif event.video:
                media_note = "ویدیو"
            elif event.voice:
                media_note = "ویس"
            elif event.document:
                media_note = "فایل/داکیومنت"
            elif event.sticker:
                media_note = "استیکر"

            saved_messages_by_id[f"{session_name}:{event.id}"] = {
                "sender_name": sender_name,
                "sender_id": event.sender_id,
                "text": event.raw_text or "",
                "media_note": media_note,
                "is_out": False,
            }
            save_persistent_state()

        ttl = getattr(event.media, "ttl_seconds", None)
        is_view_once = ttl is not None
        if cfg.get("view_once_enabled") and is_view_once and (event.photo or event.video):
            if event.video:
                media_type = "video"
                ext = "mp4"
                label = "ویدیو یک‌بارمصرف"
            else:
                media_type = "photo"
                ext = "jpg"
                label = "عکس یک‌بارمصرف"

            temp_path = f"media_{owner_chat_id}_{event.chat_id}_{event.id}.{ext}"
            try:
                downloaded = await event.download_media(file=temp_path)
                if downloaded and os.path.exists(downloaded):
                    caption = (
                        f"📥 {label} دریافت شد!\n"
                        f"👤 فرستنده: {sender_name} (ID: {event.sender_id})"
                    )
                    loop = asyncio.get_running_loop()
                    await loop.run_in_executor(
                        None,
                        lambda: send_media_to_bot(owner_chat_id, downloaded, media_type, caption),
                    )
                else:
                    send_message(
                        owner_chat_id,
                        f"⚠️ یک {label} از {sender_name} آمد اما امکان دانلود فایل وجود نداشت.",
                    )
            except Exception as e:
                print(f"خطا در دریافت {label}:", e)
                send_message(owner_chat_id, f"❌ خطا در ذخیره {label}:\n{e}")
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except Exception:
                        pass

        reactions_list = (cfg.get("reactions") or [])[:8]
        if reactions_list:
            cursor_key = f"{session_name}:{event.chat_id}"
            idx = reaction_cursor.get(cursor_key, 0) % len(reactions_list)
            chosen_emoji = reactions_list[idx]
            reaction_cursor[cursor_key] = idx + 1
            save_persistent_state()
            try:
                peer = await client.get_input_entity(event.chat_id)
                await client(
                    SendReactionRequest(
                        peer=peer,
                        msg_id=event.id,
                        reaction=[ReactionEmoji(emoticon=chosen_emoji)],
                    )
                )
            except Exception as e:
                print("خطا در زدن ری‌اکشن:", e)

        if cfg.get("auto_typing"):
            try:
                async with client.action(event.chat_id, "typing"):
                    await asyncio.sleep(2)
            except Exception:
                pass

        if cfg.get("auto_voice"):
            try:
                async with client.action(event.chat_id, "record-voice"):
                    await asyncio.sleep(2)
            except Exception:
                pass

        welcome_msg = (cfg.get("welcome_message") or "").strip()
        welcome_key = f"{owner_chat_id}:{event.sender_id}"
        if welcome_msg and not welcomed_users.get(welcome_key):
            try:
                await event.reply(welcome_msg)
                welcomed_users[welcome_key] = True
                save_persistent_state()
            except Exception as e:
                print("خطا در ارسال پیام خوش‌آمدگویی:", e)


async def send_client_message_payload(client: TelegramClient, target_entity, msg: dict, loop):
    """ارسال متن، عکس، ویدیو، ویس یا داکیومنت از طریق سشن متصل تلگرام"""
    raw_text = msg.get("text")
    temp_file = None
    try:
        if msg.get("photo"):
            file_id = msg["photo"][-1]["file_id"]
            f_info = await loop.run_in_executor(
                None, lambda fid=file_id: bot_api("getFile", {"file_id": fid})
            )
            f_path = f_info["result"]["file_path"]
            temp_file = f"admin_send_{msg['message_id']}.jpg"
            await loop.run_in_executor(
                None,
                lambda fp=f_path, tf=temp_file: urllib.request.urlretrieve(
                    f"https://api.telegram.org/file/bot{BOT_TOKEN}/{fp}", tf
                ),
            )
            await client.send_file(target_entity, temp_file, caption=msg.get("caption") or "")
            return True
        elif msg.get("video"):
            file_id = msg["video"]["file_id"]
            f_info = await loop.run_in_executor(
                None, lambda fid=file_id: bot_api("getFile", {"file_id": fid})
            )
            f_path = f_info["result"]["file_path"]
            temp_file = f"admin_send_{msg['message_id']}.mp4"
            await loop.run_in_executor(
                None,
                lambda fp=f_path, tf=temp_file: urllib.request.urlretrieve(
                    f"https://api.telegram.org/file/bot{BOT_TOKEN}/{fp}", tf
                ),
            )
            await client.send_file(target_entity, temp_file, caption=msg.get("caption") or "")
            return True
        elif msg.get("voice"):
            file_id = msg["voice"]["file_id"]
            f_info = await loop.run_in_executor(
                None, lambda fid=file_id: bot_api("getFile", {"file_id": fid})
            )
            f_path = f_info["result"]["file_path"]
            temp_file = f"admin_send_{msg['message_id']}.ogg"
            await loop.run_in_executor(
                None,
                lambda fp=f_path, tf=temp_file: urllib.request.urlretrieve(
                    f"https://api.telegram.org/file/bot{BOT_TOKEN}/{fp}", tf
                ),
            )
            await client.send_file(target_entity, temp_file, voice_note=True, caption=msg.get("caption") or "")
            return True
        elif msg.get("document"):
            doc = msg["document"]
            file_id = doc["file_id"]
            ext = os.path.splitext(doc.get("file_name") or ".bin")[1] or ".bin"
            f_info = await loop.run_in_executor(
                None, lambda fid=file_id: bot_api("getFile", {"file_id": fid})
            )
            f_path = f_info["result"]["file_path"]
            temp_file = f"admin_send_{msg['message_id']}{ext}"
            await loop.run_in_executor(
                None,
                lambda fp=f_path, tf=temp_file: urllib.request.urlretrieve(
                    f"https://api.telegram.org/file/bot{BOT_TOKEN}/{fp}", tf
                ),
            )
            await client.send_file(target_entity, temp_file, caption=msg.get("caption") or "")
            return True
        elif isinstance(raw_text, str) and raw_text.strip():
            await client.send_message(target_entity, raw_text.strip())
            return True
        return False
    finally:
        if temp_file and os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except Exception:
                pass


async def fetch_chat_messages_history(client: TelegramClient, target_id: int, target_label: str, limit: int = 25) -> str:
    """دریافت پیام‌های ردوبدل‌شده در چت انتخاب‌شده"""
    entity = await client.get_input_entity(target_id)
    msgs = await client.get_messages(entity, limit=limit)
    if not msgs:
        return f"📭 هیچ پیامی در چت با «{target_label}» یافت نشد."

    lines = [f"💬 پیام‌های چت «{target_label}» (آخرین {len(msgs)} پیام):\n━━━━━━━━━━━━━━━━━━━━"]
    for m in reversed(msgs):
        direction = "➡️ ارسال‌شده" if getattr(m, "out", False) else "⬅️ دریافت‌شده"
        t_str = format_ts(m.date.timestamp()) if getattr(m, "date", None) else ""
        content = (getattr(m, "message", None) or "").strip()
        if not content:
            if getattr(m, "photo", None):
                content = "[عکس]"
            elif getattr(m, "video", None):
                content = "[ویدیو]"
            elif getattr(m, "voice", None):
                content = "[ویس]"
            elif getattr(m, "document", None):
                content = "[فایل]"
            elif getattr(m, "sticker", None):
                content = "[استیکر]"
            else:
                content = "[پیام بدون متن]"
        lines.append(f"{direction} ({t_str}):\n{content}\n")
    full_txt = "\n".join(lines)
    if len(full_txt) > 3900:
        full_txt = full_txt[-3900:]
    return full_txt


async def safe_disconnect(client: TelegramClient):
    if not client:
        return
    try:
        if client.is_connected():
            await client.disconnect()
    except Exception:
        pass


def delete_session_files(session_name: str):
    """حذف فایل‌های سشن از پوشه"""
    for suffix in (".session", ".session-journal", ".session-wal", ".session-shm"):
        for base in (session_name, os.path.join(DATA_DIR, session_name)):
            fpath = f"{base}{suffix}"
            if os.path.exists(fpath):
                try:
                    os.remove(fpath)
                except Exception as e:
                    print(f"خطا در حذف {fpath}:", e)


def activate_subscription_record(chat_id: int, plan_key: str) -> dict:
    p_cfg = PLAN_CONFIGS.get(plan_key, PLAN_CONFIGS["24h"])
    now_ts = time.time()
    exp_ts = now_ts + float(p_cfg["duration_sec"])
    sub_obj = {
        "plan_key": plan_key,
        "plan_label": p_cfg["label"],
        "started_at": now_ts,
        "expires_at": exp_ts,
    }
    bot_data.setdefault("subscriptions", {})[str(chat_id)] = sub_obj
    if plan_key == "free_2h" and chat_id != ADMIN_ID:
        bot_data.setdefault("free_2h_usage", {})[str(chat_id)] = now_ts
    save_bot_data()
    return sub_obj


async def activate_client_for_user(chat_id: int, phone: str, session_name: str, client: TelegramClient, plan_key: str):
    p_cfg = PLAN_CONFIGS.get(plan_key, PLAN_CONFIGS["24h"])
    cost = int(p_cfg["cost"])
    if chat_id != ADMIN_ID and cost > 0:
        cur_pts = get_user_points(chat_id)
        if cur_pts < cost:
            await safe_disconnect(client)
            delete_session_files(session_name)
            send_message(
                chat_id,
                f"❌ امتیاز شما کافی نیست! نیاز به {cost} امتیاز است و امتیاز فعلی شما {cur_pts} امتیاز می‌باشد.",
                reply_markup=main_menu_keyboard(chat_id),
            )
            return
        add_user_points(chat_id, -cost)

    if plan_key == "free_2h" and chat_id != ADMIN_ID:
        last_free_ts = float(bot_data.get("free_2h_usage", {}).get(str(chat_id), 0))
        if last_free_ts > 0 and (time.time() - last_free_ts) < 24 * 3600:
            await safe_disconnect(client)
            delete_session_files(session_name)
            next_free_str = format_ts(last_free_ts + 24 * 3600)
            send_message(
                chat_id,
                f"⚠️ «سلف رایگان (۲ ساعته)» در هر روز فقط یک بار قابل استفاده است.\n"
                f"🕒 زمان فعال‌سازی بعدی: `{next_free_str}`",
                reply_markup=main_menu_keyboard(chat_id),
            )
            return

    sub_obj = activate_subscription_record(chat_id, plan_key)
    attach_userbot_handlers(client, session_name)
    active_clients[session_name] = client
    record_session_link(session_name, phone, chat_id)

    started_str = format_ts(sub_obj["started_at"])
    expires_str = format_ts(sub_obj["expires_at"])
    rem_pts = get_user_points(chat_id)

    send_message(
        chat_id,
        f"✅ **سلف‌بات برای شماره {phone} فعال شد!**\n"
        f"📦 پلن: **{sub_obj['plan_label']}**\n"
        f"🕒 زمان دقیق فعال شدن: `{started_str}`\n"
        f"⏳ زمان پایان / انقضا: `{expires_str}`\n"
        f"💎 امتیاز باقی‌مانده: **{rem_pts}**",
        reply_markup=main_menu_keyboard(chat_id),
    )

    send_self_activation_report_to_channels(
        chat_id=chat_id,
        phone=phone,
        plan_label=sub_obj["plan_label"],
        cost=cost,
        started_at=float(sub_obj["started_at"]),
    )


async def finalize_auth_for_approval(chat_id: int, phone: str, session_name: str, client: TelegramClient, plan_key: str):
    """پس از تایید کد و دو مرحله‌ای، سلف بلافاصله بدون نیاز به تایید مالک فعال می‌شود"""
    deactivated_phones.pop(session_name, None)
    pending_clients.pop(session_name, None)
    awaiting_admin_approval.pop(session_name, None)
    record_session_link(session_name, phone, chat_id)
    await activate_client_for_user(chat_id, phone, session_name, client, plan_key)


async def deactivate_user_self(chat_id: int, reason_text: str = ""):
    """غیرفعال کردن کامل سلف کاربر و قطع اتصال"""
    user_states.pop(chat_id, None)
    bot_data.setdefault("subscriptions", {}).pop(str(chat_id), None)
    save_bot_data()

    target_sessions = [
        s_name for s_name, owner_id in list(session_owners.items()) if owner_id == chat_id
    ]
    for s_name in target_sessions:
        clean_digits = s_name.replace("session_", "")
        formatted = "+" + clean_digits if clean_digits else s_name
        deactivated_phones[s_name] = formatted
        awaiting_admin_approval.pop(s_name, None)

        old_client = active_clients.pop(s_name, None)
        if old_client:
            await safe_disconnect(old_client)

        old_pending = pending_clients.pop(s_name, None)
        if old_pending:
            await safe_disconnect(old_pending)

        delete_session_files(s_name)

    save_persistent_state()

    msg_body = reason_text or (
        "🛑 **سلف‌بات شما غیرفعال شد!**\n"
        "هیچ‌یک از بخش‌های سلف دیگر برای شما کار نمی‌کند.\n"
        "برای اتصال مجدد، از بخش «⚡ فعال‌سازی سلف» اقدام کنید."
    )
    send_message(
        chat_id,
        msg_body,
        reply_markup=main_menu_keyboard(chat_id),
    )


async def expiration_watcher_loop():
    """بررسی مداوم پایان زمان پلن‌های فعال و غیرفعال‌سازی خودکار پس از اتمام مهلت"""
    while True:
        try:
            now_ts = time.time()
            subs = dict(bot_data.get("subscriptions", {}))
            for uid_str, sub in subs.items():
                uid = int(uid_str)
                if uid == ADMIN_ID:
                    continue
                exp_ts = float(sub.get("expires_at", 0))
                if exp_ts > 0 and now_ts >= exp_ts:
                    p_label = sub.get("plan_label") or "سلف"
                    exp_str = format_ts(exp_ts)
                    await deactivate_user_self(
                        uid,
                        f"⏰ **مهلت «{p_label}» به پایان رسید!**\n"
                        f"🕒 زمان انقضا: `{exp_str}`\n"
                        "سلف شما خودکار غیرفعال شد؛ برای فعال‌سازی مجدد از بخش «⚡ فعال‌سازی سلف» اقدام کنید.",
                    )
        except Exception as e:
            print("خطا در بررسی انقضای سلف‌ها:", e)
        await asyncio.sleep(15)


async def start_existing_sessions():
    now_ts = time.time()
    search_dirs = [DATA_DIR] if os.path.abspath(DATA_DIR) == os.path.abspath(".") else [DATA_DIR, "."]
    seen_sessions = set()
    for folder in search_dirs:
        if not os.path.isdir(folder):
            continue
        for filename in os.listdir(folder):
            if filename.startswith("session_") and filename.endswith(".session"):
                session_name = filename.replace(".session", "")
                if session_name in seen_sessions:
                    continue
                seen_sessions.add(session_name)
                if (
                    session_name in active_clients
                    or session_name in deactivated_phones
                    or session_name in awaiting_admin_approval
                ):
                    continue
                session_path = os.path.join(folder, session_name)
                client = TelegramClient(session_path, API_ID, API_HASH)
                try:
                    await client.connect()
                    if await client.is_user_authorized():
                        owner_id = session_owners.setdefault(session_name, ADMIN_ID)
                        if owner_id != ADMIN_ID:
                            sub = bot_data.get("subscriptions", {}).get(str(owner_id))
                            if not sub or float(sub.get("expires_at", 0)) <= now_ts:
                                await safe_disconnect(client)
                                delete_session_files(session_name)
                                continue
                        clean_digits = session_name.replace("session_", "")
                        p_fmt = (
                            bot_data.get("session_links", {}).get(session_name, {}).get("phone")
                            or ("+" + clean_digits if clean_digits else session_name)
                        )
                        record_session_link(session_name, p_fmt, owner_id)
                        attach_userbot_handlers(client, session_name)
                        active_clients[session_name] = client
                        print(f"سشن فعال شد: {session_name}")
                    else:
                        await safe_disconnect(client)
                except Exception as e:
                    print(f"خطا در بارگذاری {session_name}:", e)
                    await safe_disconnect(client)


async def send_new_otp_after_cleanup(chat_id: int, phone: str, session_name: str, plan_key: str):
    """حذف کامل پیوند قبلی و ارسال کد تایید جدید"""
    deactivated_phones.pop(session_name, None)
    awaiting_admin_approval.pop(session_name, None)
    save_persistent_state()

    old_active = active_clients.pop(session_name, None)
    if old_active:
        await safe_disconnect(old_active)

    old_pending = pending_clients.pop(session_name, None)
    if old_pending:
        await safe_disconnect(old_pending)

    old_state = user_states.pop(chat_id, None)
    if old_state and old_state.get("client"):
        await safe_disconnect(old_state["client"])

    delete_session_files(session_name)

    session_path = os.path.join(DATA_DIR, session_name)
    client = TelegramClient(session_path, API_ID, API_HASH)
    pending_clients[session_name] = client

    try:
        await client.connect()
        try:
            sent = await client.send_code_request(phone)
        except AuthRestartError:
            await safe_disconnect(client)
            client = TelegramClient(session_path, API_ID, API_HASH)
            pending_clients[session_name] = client
            await client.connect()
            sent = await client.send_code_request(phone)

        record_session_link(session_name, phone, chat_id)
        user_states[chat_id] = {
            "step": "wait_code",
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
            "client": client,
            "session_name": session_name,
            "plan_key": plan_key,
        }
        p_label = PLAN_CONFIGS.get(plan_key, PLAN_CONFIGS["24h"])["label"]
        send_message(
            chat_id,
            f"🗑 پیوند قبلی حذف شد و **کد تایید جدید** برای شماره {phone} ({p_label}) ارسال گردید.\n\n"
            "✍️ پیام کد تایید با فاصله باشد (مثلاً: 5 2 9 9 7) و همین‌جا بفرستید.",
            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
        )
        if chat_id != ADMIN_ID:
            send_message(ADMIN_ID, f"🔔 کاربر {chat_id} ({p_label}) پس از حذف پیوند قبلی، درخواست کد برای {phone} داد.")
    except Exception as e:
        pending_clients.pop(session_name, None)
        await safe_disconnect(client)
        send_message(
            chat_id,
            f"❌ خطا در ارسال کد تایید به {phone}:\n{e}",
            reply_markup=self_maker_keyboard(),
        )


async def check_and_send_otp(chat_id: int, phone: str, plan_key: str):
    """ابتدا چک می‌کند شماره وصل است یا خیر؛ اگر قبلاً وصل بوده و غیرفعال شده، اول پیام حذف پیوند قبلی می‌دهد"""
    clean_phone = phone.replace("+", "").replace(" ", "")
    formatted_phone = "+" + clean_phone
    session_name = f"session_{clean_phone}"
    record_bot_user(chat_id, phone=formatted_phone)

    if session_name in awaiting_admin_approval:
        send_message(
            chat_id,
            f"⏳ شماره {formatted_phone} هم‌اکنون در انتظار **تایید مالک ربات** است.",
            reply_markup=main_menu_keyboard(chat_id),
        )
        return

    if session_name in deactivated_phones or os.path.exists(f"{session_name}.session") or os.path.exists(os.path.join(DATA_DIR, f"{session_name}.session")):
        record_session_link(session_name, formatted_phone, chat_id)
        deactivated_phones[session_name] = formatted_phone
        save_persistent_state()
        user_states[chat_id] = {
            "step": "wait_remove_old_link",
            "phone": formatted_phone,
            "session_name": session_name,
            "plan_key": plan_key,
        }
        send_message(
            chat_id,
            f"⚠️ برای شماره {formatted_phone} یک **پیوند قبلی** وجود دارد.\n"
            "ابتدا **پیوند قبلی باید حذف شود** تا کد تایید جدید ارسال گردد.\n\n"
            "روی دکمه «🗑 حذف پیوند قبلی و ارسال کد» بزنید:",
            reply_markup=remove_old_link_keyboard(),
        )
        return

    if await is_phone_connected(session_name):
        record_session_link(session_name, formatted_phone, chat_id)
        send_message(
            chat_id,
            f"✅ شماره {formatted_phone} هم‌اکنون وصل و فعال است.",
            reply_markup=main_menu_keyboard(chat_id),
        )
        return

    await send_new_otp_after_cleanup(chat_id, formatted_phone, session_name, plan_key)


def start_plan_selection(chat_id: int, plan_key: str):
    p_cfg = PLAN_CONFIGS[plan_key]
    cost = int(p_cfg["cost"])
    cur_pts = get_user_points(chat_id)

    if chat_id != ADMIN_ID and cost > 0 and cur_pts < cost:
        send_message(
            chat_id,
            f"❌ امتیاز شما برای «{p_cfg['label']}» کافی نیست!\n"
            f"💎 امتیاز مورد نیاز: **{cost}**\n"
            f"💰 امتیاز فعلی شما: **{cur_pts}**\n\n"
            "از بخش «📊 اطلاعات» لینک دعوت خود را بردارید و با هر دعوت **۴ امتیاز** بگیرید.",
            reply_markup=self_plans_keyboard(),
        )
        return

    if plan_key == "free_2h" and chat_id != ADMIN_ID:
        last_free_ts = float(bot_data.get("free_2h_usage", {}).get(str(chat_id), 0))
        prev_sub = bot_data.get("subscriptions", {}).get(str(chat_id))
        if prev_sub and prev_sub.get("plan_key") == "free_2h":
            last_free_ts = max(last_free_ts, float(prev_sub.get("started_at", 0)))
        if last_free_ts > 0 and (time.time() - last_free_ts) < 24 * 3600:
            next_free_str = format_ts(last_free_ts + 24 * 3600)
            send_message(
                chat_id,
                f"⚠️ «سلف رایگان (۲ ساعته)» در یک روز فقط یک بار قابل استفاده است.\n"
                f"🕒 زمان فعال‌سازی بعدی: `{next_free_str}`",
                reply_markup=self_plans_keyboard(),
            )
            return

    user_states[chat_id] = {"step": "wait_phone", "plan_key": plan_key}
    send_message(
        chat_id,
        f"⚡ پلن انتخاب‌شده: **{p_cfg['label']}** (هزینه: {cost} امتیاز)\n\n"
        "دکمه «📱 اشتراک‌گذاری شماره تلفن» را بزنید تا شماره به اشتراک گذاشته شود (یا شماره را با + بفرستید):",
        reply_markup=self_maker_keyboard(),
    )


async def handle_bot_updates():
    offset = 0
    print("ربات با تمام قابلیت‌ها آماده است...")

    while True:
        try:
            loop = asyncio.get_running_loop()
            updates = await loop.run_in_executor(
                None,
                lambda: bot_api("getUpdates", {"offset": offset, "timeout": 10}),
            )

            if not updates or not updates.get("ok"):
                await asyncio.sleep(2)
                continue

            for item in updates.get("result", []):
                offset = item["update_id"] + 1

                cb_query = item.get("callback_query")
                if cb_query:
                    cb_id = cb_query.get("id")
                    cb_from = cb_query.get("from", {})
                    cb_from_id = cb_from.get("id")
                    cb_data = cb_query.get("data") or ""
                    cb_msg = cb_query.get("message") or {}
                    cb_chat_id = cb_msg.get("chat", {}).get("id") or cb_from_id
                    cb_msg_id = cb_msg.get("message_id")

                    if cb_data == "check_force_join":
                        missing = get_missing_force_join_channels(cb_from_id)
                        if missing:
                            bot_api(
                                "answerCallbackQuery",
                                {
                                    "callback_query_id": cb_id,
                                    "text": "❌ هنوز در همه کانال‌ها/گروپ‌ها عضو نشده‌اید!",
                                    "show_alert": True,
                                },
                            )
                            continue
                        bot_api(
                            "answerCallbackQuery",
                            {
                                "callback_query_id": cb_id,
                                "text": "✅ عضویت شما تایید شد!",
                            },
                        )
                        if cb_chat_id and cb_msg_id:
                            bot_api(
                                "deleteMessage",
                                {
                                    "chat_id": cb_chat_id,
                                    "message_id": cb_msg_id,
                                },
                            )
                        first_name = cb_from.get("first_name") or "دوست عزیز"
                        welcome_text = (
                            f"✨🌸 سلام و درود {first_name} عزیز 🌸✨\n"
                            "━━━━━━━━━━━━━━━━━━━━\n"
                            "به ربات **KING SHAHID SELF MAKER** خوش آمدید! 🌟\n\n"
                            "لطفاً گزینه مورد نظر را انتخاب کنید 👇"
                        )
                        send_message(cb_chat_id, welcome_text, reply_markup=main_menu_keyboard(cb_chat_id))
                        continue

                    if cb_from_id == ADMIN_ID and (
                        cb_data.startswith("approve:") or cb_data.startswith("reject:")
                    ):
                        action, s_name = cb_data.split(":", 1)
                        req_info = awaiting_admin_approval.pop(s_name, None)
                        if not req_info:
                            bot_api(
                                "answerCallbackQuery",
                                {"callback_query_id": cb_id, "text": "این درخواست قبلاً بررسی شده است."},
                            )
                            continue

                        target_user_id = req_info["chat_id"]
                        target_phone = req_info["phone"]
                        target_client: TelegramClient = req_info["client"]
                        plan_key = req_info.get("plan_key", "24h")

                        if action == "approve":
                            bot_api(
                                "answerCallbackQuery",
                                {"callback_query_id": cb_id, "text": "✅ اتصال تایید شد."},
                            )
                            if cb_msg_id:
                                bot_api(
                                    "editMessageText",
                                    {
                                        "chat_id": cb_chat_id,
                                        "message_id": cb_msg_id,
                                        "text": f"✅ اتصال شماره {target_phone} (کاربر {target_user_id}) توسط مالک تایید و فعال شد.",
                                    },
                                )
                            await activate_client_for_user(
                                target_user_id, target_phone, s_name, target_client, plan_key
                            )
                        else:
                            await safe_disconnect(target_client)
                            delete_session_files(s_name)
                            bot_api(
                                "answerCallbackQuery",
                                {"callback_query_id": cb_id, "text": "❌ اتصال رد شد."},
                            )
                            if cb_msg_id:
                                bot_api(
                                    "editMessageText",
                                    {
                                        "chat_id": cb_chat_id,
                                        "message_id": cb_msg_id,
                                        "text": f"❌ اتصال شماره {target_phone} (کاربر {target_user_id}) توسط مالک رد شد.",
                                    },
                                )
                            send_message(
                                target_user_id,
                                f"❌ اتصال شماره {target_phone} توسط مالک ربات تایید نشد.",
                                reply_markup=main_menu_keyboard(target_user_id),
                            )
                    continue

                msg = item.get("message")
                if not msg:
                    continue

                chat_id = msg["chat"]["id"]
                from_info = msg.get("from", {})
                user_id = from_info.get("id") or chat_id
                first_name = from_info.get("first_name") or "دوست عزیز"
                username = from_info.get("username") or ""
                raw_text = msg.get("text")
                text = raw_text.strip() if isinstance(raw_text, str) else ""
                contact = msg.get("contact")

                was_already_in_bot = is_existing_bot_user(user_id)
                record_bot_user(chat_id, first_name=first_name, username=username)

                if user_id != ADMIN_ID:
                    missing_fj = get_missing_force_join_channels(user_id)
                    if missing_fj:
                        send_force_join_prompt(chat_id, missing_fj)
                        continue

                # دستور /like برای لایک، رای دادن، بازدید و نظرسنجی از تمام اکانت‌های وصل‌شده
                if text == "/like" or text.startswith("/like "):
                    user_states[chat_id] = {"step": "like_menu"}
                    send_message(
                        chat_id,
                        "❤️ **بخش تعامل همگانی (از تمام اکانت‌های وصل‌شده)**\n"
                        "━━━━━━━━━━━━━━━━━━━━\n"
                        "یک گزینه را انتخاب کنید 👇",
                        reply_markup=like_menu_keyboard(),
                    )
                    continue

                if text == "/group2" and chat_id == ADMIN_ID:
                    user_states[chat_id] = {"step": "group2_menu"}
                    send_message(
                        chat_id,
                        "📣 **مدیریت کانال‌های گزارشات**\n"
                        "━━━━━━━━━━━━━━━━━━━━\n"
                        "یک گزینه را انتخاب کنید 👇",
                        reply_markup=group2_menu_keyboard(),
                    )
                    continue

                if text == "/group" and chat_id == ADMIN_ID:
                    user_states[chat_id] = {"step": "group_menu"}
                    send_message(
                        chat_id,
                        "🔒 **مدیریت کانال‌های عضویت اجباری**\n"
                        "━━━━━━━━━━━━━━━━━━━━\n"
                        "یک گزینه را انتخاب کنید 👇",
                        reply_markup=group_menu_keyboard(),
                    )
                    continue

                if text == "/start" or text.startswith("/start "):
                    parts = text.split(maxsplit=1)
                    if len(parts) == 2 and parts[1].startswith("ref_"):
                        try:
                            ref_uid = int(parts[1].replace("ref_", "").strip())
                            if process_referral_if_new(chat_id, ref_uid, was_already_in_bot=was_already_in_bot):
                                send_message(
                                    ref_uid,
                                    f"🎉 یک کاربر جدید با لینک دعوت شما وارد ربات شد!\n"
                                    f"💎 **+۴ امتیاز** به حساب شما اضافه شد (امتیاز فعلی: {get_user_points(ref_uid)}).",
                                )
                        except Exception:
                            pass

                    old_state = user_states.pop(chat_id, None)
                    if old_state and old_state.get("client"):
                        await safe_disconnect(old_state["client"])
                    welcome_text = (
                        f"✨🌸 سلام و درود {first_name} عزیز 🌸✨\n"
                        "━━━━━━━━━━━━━━━━━━━━\n"
                        "به ربات **KING SHAHID SELF MAKER** خوش آمدید! 🌟\n\n"
                        "لطفاً گزینه مورد نظر را انتخاب کنید 👇"
                    )
                    send_message(chat_id, welcome_text, reply_markup=main_menu_keyboard(chat_id))

                    if chat_id != ADMIN_ID and not was_already_in_bot:
                        u_entry = bot_data.get("users", {}).get(str(chat_id), {})
                        phone_show = u_entry.get("phone") or "ثبت نشده"
                        uname_show = f"@{username}" if username else "ندارد"
                        info_msg = (
                            f"🆕 کاربر جدید ربات را استارت زد!\n"
                            f"👤 نام: {first_name}\n"
                            f"🔗 یوزرنیم: {uname_show}\n"
                            f"🆔 آیدی: {chat_id}\n"
                            f"📱 شماره: {phone_show}"
                        )
                        await loop.run_in_executor(
                            None,
                            lambda cid=chat_id, txt=info_msg: send_user_profile_photo_to_admin(cid, txt),
                        )
                    continue

                if text.startswith("/add") and chat_id == ADMIN_ID:
                    parts = text.split()
                    if len(parts) != 3:
                        send_message(
                            chat_id,
                            "⚠️ فرمت صحیح دستور:\n`/add <آیدی_کاربر> <مقدار_امتیاز>`\nمثال: `/add 123456789 20`",
                        )
                        continue
                    try:
                        target_uid = int(parts[1])
                        delta_pts = int(parts[2])
                        record_bot_user(target_uid)
                        updated_pts = add_user_points(target_uid, delta_pts)
                        send_message(
                            chat_id,
                            f"✅ امتیاز کاربر `{target_uid}` به‌روزرسانی شد.\n"
                            f"💎 تغییر: `{delta_pts:+d}` | امتیاز فعلی: **{updated_pts}**",
                        )
                        send_message(
                            target_uid,
                            f"💎 **{delta_pts:+d} امتیاز** توسط مدیریت به حساب شما اعمال شد!\n"
                            f"💰 امتیاز فعلی شما: **{updated_pts}**",
                        )
                    except ValueError:
                        send_message(chat_id, "⚠️ آیدی کاربر و مقدار امتیاز باید عدد صحیح باشند.")
                    continue

                if text == "/admin" and chat_id == ADMIN_ID:
                    user_states.pop(chat_id, None)
                    total_users = len(bot_data.get("users", {}))
                    send_message(
                        chat_id,
                        f"👑 **پنل مدیریت**\n"
                        f"👥 تعداد کل کاربران ربات: **{total_users}** نفر\n\n"
                        "برای ارسال پیام همگانی روی دکمه «📢 ارسال پیام همگانی» بزنید.\n"
                        "برای دادن امتیاز از دستور `/add آیدی مقدار` استفاده کنید.",
                        reply_markup=admin_menu_keyboard(),
                    )
                    continue

                if text in ("/shahid", "/shahid2") and chat_id == ADMIN_ID:
                    mode = "history" if text == "/shahid2" else "send"
                    user_states.pop(chat_id, None)
                    sessions = get_connected_sessions_list()
                    if not sessions:
                        send_message(
                            chat_id,
                            "⚠️ در حال حاضر هیچ سلفی وصل نیست.",
                            reply_markup=main_menu_keyboard(chat_id),
                        )
                        continue

                    lines = ["🔗 **لیست اکانت‌های وصل‌شده به ربات:**\n"]
                    for idx, (_, phone, owner_id) in enumerate(sessions, start=1):
                        lines.append(f"{idx}. 📱 شماره: {phone} | 🆔 آیدی: {owner_id}")
                    lines.append("\nروی شماره مورد نظر بزنید:")
                    user_states[chat_id] = {
                        "step": "shahid_select_session",
                        "sessions": sessions,
                        "mode": mode,
                    }
                    send_message(chat_id, "\n".join(lines), reply_markup=shahid_sessions_keyboard())
                    continue

                if text == "📢 ارسال پیام همگانی" and chat_id == ADMIN_ID:
                    user_states[chat_id] = {"step": "admin_broadcast"}
                    send_message(
                        chat_id,
                        "📢 پیام همگانی خود را (متن، عکس، ویدیو، ویس، فایل و...) همین‌جا بفرستید تا برای همه کاربران ارسال شود:",
                        reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                    )
                    continue

                if text == "📊 اطلاعات":
                    u_entry = bot_data.get("users", {}).get(str(chat_id), {})
                    pts = get_user_points(chat_id)
                    inv_count = int(u_entry.get("invites", 0))
                    ref_link = f"{INVITE_BOT_LINK}?start=ref_{chat_id}"
                    active_sub = get_active_subscription(chat_id)
                    if active_sub:
                        sub_line = (
                            f"📦 پلن فعال: **{active_sub.get('plan_label')}**\n"
                            f"🕒 شروع: `{format_ts(float(active_sub.get('started_at', 0)))}`\n"
                            f"⏳ پایان: `{format_ts(float(active_sub.get('expires_at', 0)))}`"
                        )
                    else:
                        sub_line = "📦 وضعیت سلف: **غیرفعال**"

                    info_text = (
                        f"📊 **اطلاعات حساب شما**\n"
                        "━━━━━━━━━━━━━━━━━━━━\n"
                        f"🆔 آیدی عددی: `{chat_id}`\n"
                        f"💎 امتیاز فعلی: **{pts}**\n"
                        f"👥 تعداد دعوت‌ها: **{inv_count}** نفر (هر دعوت = ۴ امتیاز)\n"
                        f"{sub_line}\n\n"
                        f"🔗 لینک دعوت شما:\n`{ref_link}`\n"
                        f"🌐 لینک ربات: {INVITE_BOT_LINK}"
                    )
                    send_message(chat_id, info_text, reply_markup=main_menu_keyboard(chat_id))
                    continue

                if text == "🔙 بازگشت":
                    state = user_states.get(chat_id)
                    if state and state.get("step") in ("like_wait_link", "like_wait_action", "like_wait_emoji", "like_wait_poll_option"):
                        user_states[chat_id] = {"step": "like_menu"}
                        send_message(chat_id, "❤️ بخش /like:", reply_markup=like_menu_keyboard())
                        continue

                    if state and state.get("step") == "like_menu":
                        user_states.pop(chat_id, None)
                        send_message(chat_id, "🏠 به منوی اصلی بازگشتید:", reply_markup=main_menu_keyboard(chat_id))
                        continue

                    if chat_id == ADMIN_ID and state and state.get("step") in (
                        "group_wait_link",
                        "group_wait_name",
                        "group_remove_wait",
                        "group_list_view",
                    ):
                        user_states[chat_id] = {"step": "group_menu"}
                        send_message(
                            chat_id,
                            "🔒 **مدیریت کانال‌های عضویت اجباری**\nیک گزینه را انتخاب کنید 👇",
                            reply_markup=group_menu_keyboard(),
                        )
                        continue

                    if chat_id == ADMIN_ID and state and state.get("step") in (
                        "group2_add_wait_link",
                        "group2_remove_wait",
                        "group2_list_view",
                    ):
                        user_states[chat_id] = {"step": "group2_menu"}
                        send_message(
                            chat_id,
                            "📣 **مدیریت کانال‌های گزارشات**\nیک گزینه را انتخاب کنید 👇",
                            reply_markup=group2_menu_keyboard(),
                        )
                        continue

                    if chat_id == ADMIN_ID and state and state.get("step") == "shahid2_contact_menu":
                        s_name = state.get("session_name")
                        phone = state.get("phone") or ""
                        category = state.get("category") or "users"
                        mode = state.get("mode") or "history"
                        user_states[chat_id] = {
                            "step": "shahid_select_item",
                            "session_name": s_name,
                            "phone": phone,
                            "category": category,
                            "mode": mode,
                        }
                        send_message(
                            chat_id,
                            f"📋 لیست موارد انتخاب‌شده برای {phone or s_name}:",
                            reply_markup=shahid_category_items_keyboard(s_name, category),
                        )
                        continue

                    if chat_id == ADMIN_ID and state and state.get("step") in (
                        "shahid_send_message",
                        "shahid_wait_target",
                        "shahid_send_custom_target",
                        "shahid_view_history",
                    ):
                        s_name = state.get("session_name")
                        phone = state.get("phone") or ""
                        category = state.get("category") or "users"
                        mode = state.get("mode") or "send"
                        user_states[chat_id] = {
                            "step": "shahid_select_item",
                            "session_name": s_name,
                            "phone": phone,
                            "category": category,
                            "mode": mode,
                        }
                        send_message(
                            chat_id,
                            f"📋 لیست موارد انتخاب‌شده برای {phone or s_name}:",
                            reply_markup=shahid_category_items_keyboard(s_name, category),
                        )
                        continue

                    if chat_id == ADMIN_ID and state and state.get("step") == "shahid_select_item":
                        s_name = state.get("session_name")
                        phone = state.get("phone") or ""
                        mode = state.get("mode") or "send"
                        user_states[chat_id] = {
                            "step": "shahid_select_sender",
                            "session_name": s_name,
                            "phone": phone,
                            "mode": mode,
                        }
                        send_message(
                            chat_id,
                            f"📂 بخش مورد نظر برای {phone or s_name} را انتخاب کنید:",
                            reply_markup=shahid_categories_keyboard(s_name),
                        )
                        continue

                    if chat_id == ADMIN_ID and state and state.get("step") == "shahid_select_sender":
                        sessions = get_connected_sessions_list()
                        mode = state.get("mode") or "send"
                        user_states[chat_id] = {
                            "step": "shahid_select_session",
                            "sessions": sessions,
                            "mode": mode,
                        }
                        send_message(
                            chat_id,
                            "🔗 لیست اکانت‌های وصل‌شده:",
                            reply_markup=shahid_sessions_keyboard(),
                        )
                        continue

                    if state and state.get("step") == "wait_phone":
                        old_client = state.get("client")
                        if old_client:
                            await safe_disconnect(old_client)
                        user_states[chat_id] = {"step": "select_self_plan"}
                        send_message(
                            chat_id,
                            "⚡ یکی از گزینه‌های فعال‌سازی سلف را انتخاب کنید:",
                            reply_markup=self_plans_keyboard(),
                        )
                        continue

                    old_state = user_states.pop(chat_id, None)
                    if old_state and old_state.get("client"):
                        await safe_disconnect(old_state["client"])
                    send_message(chat_id, "🏠 به منوی اصلی بازگشتید:", reply_markup=main_menu_keyboard(chat_id))
                    continue

                if text == "🛑 غیرفعال‌سازی سلف":
                    await deactivate_user_self(chat_id)
                    continue

                if text == "🗑 حذف پیوند قبلی و ارسال کد":
                    state = user_states.get(chat_id)
                    if state and state.get("phone") and state.get("session_name"):
                        p_key = state.get("plan_key") or "24h"
                        await send_new_otp_after_cleanup(chat_id, state["phone"], state["session_name"], p_key)
                    else:
                        send_message(
                            chat_id,
                            "⚠️ ابتدا شماره خود را از بخش «⚡ فعال‌سازی سلف» بفرستید.",
                            reply_markup=main_menu_keyboard(chat_id),
                        )
                    continue

                if text == "⚡ فعال‌سازی سلف":
                    user_states[chat_id] = {"step": "select_self_plan"}
                    cur_pts = get_user_points(chat_id)
                    send_message(
                        chat_id,
                        f"⚡ **انتخاب پلن فعال‌سازی سلف**\n"
                        f"💎 امتیاز فعلی شما: **{cur_pts}**\n\n"
                        "• سلف ۲۴ ساعته: **5 امتیاز**\n"
                        "• سلف ۷ روزه: **20 امتیاز**\n"
                        "• سلف ۲۰ روزه: **40 امتیاز**\n"
                        "• سلف رایگان: **فقط برای ۲ ساعت**\n\n"
                        "یک گزینه را انتخاب کنید 👇",
                        reply_markup=self_plans_keyboard(),
                    )
                    continue

                if text == "⏱ سلف ۲۴ ساعته (5 امتیاز)":
                    start_plan_selection(chat_id, "24h")
                    continue

                if text == "📅 سلف ۷ روزه (20 امتیاز)":
                    start_plan_selection(chat_id, "7d")
                    continue

                if text == "🗓 سلف ۲۰ روزه (40 امتیاز)":
                    start_plan_selection(chat_id, "20d")
                    continue

                if text == "🎁 سلف رایگان (۲ ساعته)":
                    start_plan_selection(chat_id, "free_2h")
                    continue

                if text == "⚙️ تنظیمات سلف":
                    if not has_active_session_for_user(chat_id):
                        send_message(
                            chat_id,
                            "⚠️ سلف شما غیرفعال است یا منقضی شده یا هنوز توسط مالک تایید نشده است.",
                            reply_markup=main_menu_keyboard(chat_id),
                        )
                        continue

                    user_states.pop(chat_id, None)
                    send_message(
                        chat_id,
                        "⚙️ منوی تنظیمات سلف‌بات\n"
                        "━━━━━━━━━━━━━━━━━━━━\n"
                        "گزینه مورد نظر را انتخاب کنید:",
                        reply_markup=settings_menu_keyboard(chat_id),
                    )
                    continue

                if text.startswith("📸 عکس یک‌بارمصرف"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["view_once_enabled"] = not bool(cfg.get("view_once_enabled"))
                    save_bot_data()
                    if cfg["view_once_enabled"]:
                        msg_out = (
                            "✅ **عکس یک‌بارمصرف فعال شد**\n"
                            "📌 نحوه استفاده: هر وقت کسی در چت خصوصی عکس یا ویدیوی یک‌بارمصرف بفرستد، "
                            "به‌صورت خودکار در همین ربات برای شما ارسال می‌شود."
                        )
                    else:
                        msg_out = "❌ **عکس یک‌بارمصرف خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text == "👋 پیام خوش‌آمدگویی":
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    old_welcome = (cfg.get("welcome_message") or "").strip()
                    user_states[chat_id] = {"step": "wait_welcome_text"}
                    if old_welcome:
                        prompt_text = (
                            f"👋 پیام خوش‌آمدگویی قبلی شما:\n"
                            f"«{old_welcome}»\n\n"
                            "آیا تغییر می‌دهید یا همین درست است؟\n"
                            "اگر تغییر می‌دهید متن جدید را بفرستید؛ اگر همین درست است روی «🔙 بازگشت» بزنید."
                        )
                    else:
                        prompt_text = (
                            "👋 **تنظیم پیام خوش‌آمدگویی**\n"
                            "📌 نحوه استفاده: متن خوش‌آمدگویی خود را بفرستید؛ هر شخص در چت خصوصی فقط **یک بار** این پیام را دریافت می‌کند:"
                        )
                    send_message(
                        chat_id,
                        prompt_text,
                        reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                    )
                    continue

                if text == "❤️ ری‌اکشن خودکار":
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    old_reactions = cfg.get("reactions") or []
                    user_states[chat_id] = {"step": "wait_reactions"}
                    if old_reactions:
                        prompt_text = (
                            f"❤️ ری‌اکشن‌های قبلی شما:\n"
                            f"{' '.join(old_reactions)}\n\n"
                            "آیا تغییر می‌دهید یا همین درست است؟\n"
                            "اگر تغییر می‌دهید ایموجی‌های جدید را بفرستید (حداکثر ۸ ایموجی)؛ اگر همین درست است روی «🔙 بازگشت» بزنید."
                        )
                    else:
                        prompt_text = (
                            "❤️ **تنظیم ری‌اکشن خودکار**\n"
                            "📌 نحوه استفاده: حداکثر **۸ ایموجی** بفرستید (مثلاً: ❤️ 👍 🔥 😂 😍 👏 🎉 🤩)؛ "
                            "در پیام‌های دریافتی روی هر پیام ری‌اکشن متفاوت زده می‌شود:"
                        )
                    send_message(
                        chat_id,
                        prompt_text,
                        reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                    )
                    continue

                if text.startswith("✍️ تایپ خودکار"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["auto_typing"] = not bool(cfg.get("auto_typing"))
                    save_bot_data()
                    if cfg["auto_typing"]:
                        msg_out = (
                            "✅ **تایپ خودکار فعال شد**\n"
                            "📌 نحوه استفاده: هنگام دریافت پیام در چت خصوصی، وضعیت «در حال تایپ...» به‌صورت خودکار نمایش داده می‌شود."
                        )
                    else:
                        msg_out = "❌ **تایپ خودکار خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("🎙 وایس خودکار"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["auto_voice"] = not bool(cfg.get("auto_voice"))
                    save_bot_data()
                    if cfg["auto_voice"]:
                        msg_out = (
                            "✅ **وایس خودکار فعال شد**\n"
                            "📌 نحوه استفاده: هنگام دریافت پیام در چت خصوصی، وضعیت ضبط/ارسال ویس به‌صورت خودکار نمایش داده می‌شود."
                        )
                    else:
                        msg_out = "❌ **وایس خودکار خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("🟢 آنلاین نشان دادن"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["show_online"] = not bool(cfg.get("show_online"))
                    save_bot_data()
                    if cfg["show_online"]:
                        msg_out = (
                            "✅ **آنلاین نشان دادن فعال شد**\n"
                            "📌 نحوه استفاده: وضعیت اکانت شما آنلاین نمایش داده می‌شود."
                        )
                    else:
                        msg_out = "❌ **آنلاین نشان دادن خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("☑️ خوانده خودکار پیام‌ها"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["auto_read"] = not bool(cfg.get("auto_read"))
                    save_bot_data()
                    if cfg["auto_read"]:
                        msg_out = (
                            "✅ **خوانده خودکار پیام‌ها فعال شد**\n"
                            "📌 نحوه استفاده: پیام‌های دریافتی به‌صورت خودکار خوانده می‌شوند و دو تیک می‌خورند."
                        )
                    else:
                        msg_out = "❌ **خوانده خودکار پیام‌ها خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("🛡 جلوگیری از حذف پیام"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["anti_delete"] = not bool(cfg.get("anti_delete"))
                    save_bot_data()
                    if cfg["anti_delete"]:
                        msg_out = (
                            "✅ **جلوگیری از حذف پیام فعال شد**\n"
                            "📌 نحوه استفاده: هر زمان شخصی در چت خصوصی پیام خود را برای همه پاک کند، متن پیام در همین ربات برای شما ارسال می‌شود."
                        )
                    else:
                        msg_out = "❌ **جلوگیری از حذف پیام خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("✏️ ویرایش پیام"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["edit_message"] = not bool(cfg.get("edit_message"))
                    save_bot_data()
                    if cfg["edit_message"]:
                        msg_out = (
                            "✅ **ویرایش پیام فعال شد**\n"
                            "📌 نحوه استفاده: هر زمان شخصی در چت خصوصی پیامی را ویرایش کند، متن اصلی در کنار متن ویرایش‌شده در همین ربات برای شما ارسال می‌شود."
                        )
                    else:
                        msg_out = "❌ **ویرایش پیام خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("🎞 ذخیره استوری"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["save_story"] = not bool(cfg.get("save_story"))
                    save_bot_data()
                    if cfg["save_story"]:
                        msg_out = (
                            "✅ **ذخیره استوری فعال شد**\n"
                            "📌 نحوه استفاده: وارد چت خصوصی همان شخص شوید و دستور `.sh2` را بفرستید تا استوری‌هایش (حتی در صورت قفل بودن/محدودیت) در همین ربات برای شما ارسال شود."
                        )
                    else:
                        msg_out = "❌ **ذخیره استوری خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("🖼 ذخیره پروفایل شخص"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["save_profile"] = not bool(cfg.get("save_profile"))
                    save_bot_data()
                    if cfg["save_profile"]:
                        msg_out = (
                            "✅ **ذخیره پروفایل شخص فعال شد**\n"
                            "📌 نحوه استفاده: وارد چت خصوصی همان شخص شوید و دستور `.sh` را بفرستید تا عکس پروفایلش در ربات برایتان ارسال شود."
                        )
                    else:
                        msg_out = "❌ **ذخیره پروفایل شخص خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text.startswith("📞 گرفتن شماره"):
                    if not has_active_session_for_user(chat_id):
                        send_message(chat_id, "⚠️ سلف شما غیرفعال است یا تایید نشده است.", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["get_phone"] = not bool(cfg.get("get_phone"))
                    save_bot_data()
                    if cfg["get_phone"]:
                        msg_out = (
                            "✅ **گرفتن شماره فعال شد**\n"
                            "📌 نحوه استفاده: وارد چت خصوصی همان شخص شوید و دستور `.sh1` را بفرستید تا شماره تلفن او در ربات برایتان ارسال شود."
                        )
                    else:
                        msg_out = "❌ **گرفتن شماره خاموش شد**."
                    send_message(chat_id, msg_out, reply_markup=settings_menu_keyboard(chat_id))
                    continue

                if text == "🔄 ارسال مجدد کد":
                    state = user_states.get(chat_id)
                    if state and state.get("phone"):
                        p_key = state.get("plan_key") or "24h"
                        await check_and_send_otp(chat_id, state["phone"], p_key)
                    continue

                state = user_states.get(chat_id)

                if state and state.get("step") == "like_menu":
                    action_map = {
                        "❤️ ری‌اکشن در پست": "reaction",
                        "🗳 رای دادن در پست": "vote_post",
                        "👁 بازدید فقط": "view",
                        "📊 نظرسنجی": "poll",
                    }
                    chosen = action_map.get(text)
                    if not chosen:
                        send_message(chat_id, "⚠️ یکی از ۴ دکمه را انتخاب کنید:", reply_markup=like_menu_keyboard())
                        continue
                    user_states[chat_id] = {"step": "like_wait_link", "action": chosen}
                    send_message(
                        chat_id,
                        "🔗 لینک پست یا نظرسنجی را بفرستید:",
                        reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                    )
                    continue

                if state and state.get("step") == "like_wait_link":
                    if not text or ("t.me/" not in text and "telegram.me/" not in text):
                        send_message(chat_id, "⚠️ لطفاً لینک معتبر پست یا نظرسنجی را بفرستید:")
                        continue
                    action = state.get("action")
                    if action == "view":
                        user_states.pop(chat_id, None)
                        await run_view_on_all_clients(text, chat_id)
                        send_message(chat_id, "🏠 به منوی اصلی بازگشتید:", reply_markup=main_menu_keyboard(chat_id))
                    elif action == "reaction":
                        user_states[chat_id] = {"step": "like_wait_emoji", "post_link": text}
                        send_message(chat_id, "❤️ ایموجی ری‌اکشن را بفرستید (مثلاً: ❤️ یا 👍):")
                    elif action in ("vote_post", "poll"):
                        user_states[chat_id] = {"step": "like_wait_poll_option", "post_link": text, "action": action}
                        send_message(chat_id, "🔢 شماره گزینه را بفرستید (مثلاً: 1 یا 2):")
                    else:
                        user_states[chat_id] = {"step": "like_wait_action", "post_link": text}
                        send_message(
                            chat_id,
                            "کدام کار را انجام دهم؟\n"
                            "1️⃣ لایک\n"
                            "2️⃣ بازدید\n"
                            "3️⃣ نظر دادن در نظرسنجی\n\n"
                            "عدد 1، 2 یا 3 را بفرستید:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                    continue

                if state and state.get("step") == "like_wait_action":
                    post_link = state.get("post_link") or ""
                    if text == "1":
                        user_states[chat_id] = {"step": "like_wait_emoji", "post_link": post_link}
                        send_message(chat_id, "❤️ ایموجی لایک را بفرستید (مثلاً: ❤️ یا 👍):")
                        continue
                    if text == "2":
                        user_states.pop(chat_id, None)
                        await run_view_on_all_clients(post_link, chat_id)
                        send_message(chat_id, "🏠 به منوی اصلی بازگشتید:", reply_markup=main_menu_keyboard(chat_id))
                        continue
                    if text == "3":
                        user_states[chat_id] = {"step": "like_wait_poll_option", "post_link": post_link, "action": "poll"}
                        send_message(chat_id, "📊 کدام گزینه باید نظر داده شود؟ عدد گزینه را بفرستید (مثلاً: 2):")
                        continue
                    send_message(chat_id, "⚠️ فقط عدد 1 (لایک)، 2 (بازدید) یا 3 (نظرسنجی) را بفرستید:")
                    continue

                if state and state.get("step") == "like_wait_emoji":
                    post_link = state.get("post_link") or ""
                    emojis = extract_emojis(raw_text or "", max_count=1)
                    emoji_to_use = emojis[0] if emojis else (text or "❤️")
                    user_states.pop(chat_id, None)
                    await run_like_on_all_clients(post_link, emoji_to_use, chat_id)
                    send_message(chat_id, "🏠 به منوی اصلی بازگشتید:", reply_markup=main_menu_keyboard(chat_id))
                    continue

                if state and state.get("step") == "like_wait_poll_option":
                    post_link = state.get("post_link") or ""
                    if not text.isdigit() or int(text) <= 0:
                        send_message(chat_id, "⚠️ عدد گزینه باید مثبت باشد (مثلاً: 2):")
                        continue
                    option_num = int(text)
                    prefix = "رای دادن در پست" if state.get("action") == "vote_post" else "نظرسنجی"
                    user_states.pop(chat_id, None)
                    await run_poll_vote_on_all_clients(post_link, option_num, chat_id, label_prefix=prefix)
                    send_message(chat_id, "🏠 به منوی اصلی بازگشتید:", reply_markup=main_menu_keyboard(chat_id))
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group_menu":
                    if text == "➕ افزودن کانال":
                        user_states[chat_id] = {"step": "group_wait_link"}
                        send_message(
                            chat_id,
                            "🔗 لینک گروپ یا کانال را (هر شکل که باشد) بفرستید:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                        continue
                    if text == "🗑 حذف کانال":
                        fj_list = _ensure_force_join_list()
                        if not fj_list:
                            send_message(chat_id, "⚠️ هیچ کانال عضویت اجباری ثبت نشده است.", reply_markup=group_menu_keyboard())
                            continue
                        lines = ["🗑 **شماره کانال عضویت اجباری که می‌خواهید حذف شود را بفرستید:**\n"]
                        for idx, ch in enumerate(fj_list, start=1):
                            t_lbl = ch.get("title") or ch.get("username") or ch.get("url") or str(ch.get("chat_id"))
                            u_lbl = ch.get("url") or ch.get("username") or ""
                            lines.append(f"{idx}. {t_lbl} ({u_lbl})")
                        user_states[chat_id] = {"step": "group_remove_wait"}
                        send_message(
                            chat_id,
                            "\n".join(lines),
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                        continue
                    if text == "📋 لیست کانال":
                        fj_list = _ensure_force_join_list()
                        if not fj_list:
                            send_message(chat_id, "📭 لیست کانال‌های عضویت اجباری خالی است.", reply_markup=group_menu_keyboard())
                        else:
                            lines = ["📋 **لیست کانال‌های عضویت اجباری:**\n"]
                            for idx, ch in enumerate(fj_list, start=1):
                                t_lbl = ch.get("title") or ch.get("username") or ch.get("url") or str(ch.get("chat_id"))
                                u_lbl = ch.get("url") or ch.get("username") or ""
                                lines.append(f"{idx}. {t_lbl} — {u_lbl}")
                            send_message(chat_id, "\n".join(lines), reply_markup=group_menu_keyboard())
                        continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group_remove_wait":
                    fj_list = _ensure_force_join_list()
                    t_str = (raw_text or "").strip()
                    removed_item = None
                    if t_str.isdigit():
                        idx_del = int(t_str) - 1
                        if 0 <= idx_del < len(fj_list):
                            removed_item = fj_list.pop(idx_del)
                    else:
                        for i, ch in enumerate(fj_list):
                            combined = f"{ch.get('title') or ''} {ch.get('url') or ''} {ch.get('username') or ''} {ch.get('chat_id') or ''}"
                            if t_str and t_str in combined:
                                removed_item = fj_list.pop(i)
                                break
                    if removed_item is not None:
                        save_bot_data()
                        user_states[chat_id] = {"step": "group_menu"}
                        rem_lbl = removed_item.get("title") or removed_item.get("url") or str(removed_item.get("chat_id"))
                        send_message(
                            chat_id,
                            f"✅ کانال حذف شد:\n📌 {rem_lbl}",
                            reply_markup=group_menu_keyboard(),
                        )
                    else:
                        send_message(
                            chat_id,
                            "⚠️ موردی پیدا نشد. شماره ردیف یا نام/لینک کانال را صحیح بفرستید:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group2_menu":
                    if text == "➕ افزودن کانال گزارشات":
                        user_states[chat_id] = {"step": "group2_add_wait_link"}
                        send_message(
                            chat_id,
                            "لینک کانال گزارشات را برایم ارسال کن:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                        continue
                    if text == "🗑 حذف کانال گزارشات":
                        rep_list = bot_data.get("report_channels") or []
                        if not rep_list:
                            send_message(chat_id, "⚠️ هیچ کانال گزارشاتی ثبت نشده است.", reply_markup=group2_menu_keyboard())
                            continue
                        lines = ["🗑 **شماره کانال گزارشاتی که می‌خواهید حذف شود را بفرستید:**\n"]
                        for idx, ch in enumerate(rep_list, start=1):
                            lbl = ch.get("raw_link") or ch.get("url") or ch.get("username") or str(ch.get("chat_id"))
                            lines.append(f"{idx}. {lbl}")
                        user_states[chat_id] = {"step": "group2_remove_wait"}
                        send_message(
                            chat_id,
                            "\n".join(lines),
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                        continue
                    if text == "📋 لیست کانال گزارشات":
                        rep_list = bot_data.get("report_channels") or []
                        if not rep_list:
                            send_message(chat_id, "📭 لیست کانال گزارشات خالی است.", reply_markup=group2_menu_keyboard())
                        else:
                            lines = ["📋 **لیست کانال‌های گزارشات:**\n"]
                            for idx, ch in enumerate(rep_list, start=1):
                                lbl = ch.get("raw_link") or ch.get("url") or ch.get("username") or str(ch.get("chat_id"))
                                lines.append(f"{idx}. {lbl}")
                            send_message(chat_id, "\n".join(lines), reply_markup=group2_menu_keyboard())
                        continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group2_add_wait_link":
                    if not raw_text or not raw_text.strip():
                        send_message(chat_id, "لینک کانال گزارشات را برایم ارسال کن:")
                        continue
                    link_val = raw_text.strip()
                    add_report_channel(link_val)
                    user_states[chat_id] = {"step": "group2_menu"}
                    send_message(
                        chat_id,
                        f"✅ کانال گزارشات ذخیره شد:\n🔗 {link_val}",
                        reply_markup=group2_menu_keyboard(),
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group2_remove_wait":
                    rep_list = bot_data.get("report_channels") or []
                    t_str = (raw_text or "").strip()
                    removed_item = None
                    if t_str.isdigit():
                        idx_del = int(t_str) - 1
                        if 0 <= idx_del < len(rep_list):
                            removed_item = rep_list.pop(idx_del)
                    else:
                        for i, ch in enumerate(rep_list):
                            lbl = str(ch.get("raw_link") or ch.get("url") or ch.get("username") or ch.get("chat_id") or "")
                            if t_str and t_str in lbl:
                                removed_item = rep_list.pop(i)
                                break
                    if removed_item is not None:
                        save_bot_data()
                        user_states[chat_id] = {"step": "group2_menu"}
                        rem_lbl = removed_item.get("raw_link") or removed_item.get("url") or str(removed_item.get("chat_id"))
                        send_message(
                            chat_id,
                            f"✅ کانال گزارشات حذف شد:\n🔗 {rem_lbl}",
                            reply_markup=group2_menu_keyboard(),
                        )
                    else:
                        send_message(
                            chat_id,
                            "⚠️ موردی پیدا نشد. شماره ردیف یا لینک را صحیح بفرستید:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group_wait_link":
                    if not raw_text or not raw_text.strip():
                        send_message(chat_id, "⚠️ لینک گروپ یا کانال را بفرستید:")
                        continue
                    user_states[chat_id] = {
                        "step": "group_wait_name",
                        "link": raw_text.strip(),
                    }
                    send_message(
                        chat_id,
                        "📝 نام کانال یا گروپ را بفرستید:",
                        reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "group_wait_name":
                    if not raw_text or not raw_text.strip():
                        send_message(chat_id, "⚠️ نام کانال یا گروپ را بفرستید:")
                        continue
                    link_val = state.get("link") or ""
                    name_val = raw_text.strip()
                    user_states[chat_id] = {"step": "group_menu"}
                    add_force_join_channel(link_val, name_val)
                    send_message(
                        chat_id,
                        f"✅ عضویت اجباری ذخیره شد:\n📌 نام: {name_val}\n🔗 لینک: {link_val}",
                        reply_markup=group_menu_keyboard(),
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "admin_broadcast":
                    user_states.pop(chat_id, None)
                    all_uids = list(bot_data.get("users", {}).keys())
                    sent_count = 0
                    for uid_str in all_uids:
                        try:
                            res = copy_message_to_user(int(uid_str), chat_id, msg["message_id"])
                            if res and res.get("ok"):
                                sent_count += 1
                        except Exception:
                            pass
                    send_message(
                        chat_id,
                        f"✅ پیام همگانی به {sent_count} نفر از {len(all_uids)} کاربر ارسال شد.",
                        reply_markup=admin_menu_keyboard(),
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_select_session":
                    sessions = get_connected_sessions_list()
                    mode = state.get("mode") or "send"
                    chosen_session = None
                    chosen_phone = None
                    for idx, (s_name, phone, owner_id) in enumerate(sessions, start=1):
                        if text.startswith(f"🔗 {idx}. ") or phone in text:
                            chosen_session = s_name
                            chosen_phone = phone
                            break
                    if not chosen_session:
                        send_message(
                            chat_id,
                            "⚠️ لطفاً یکی از گزینه‌های لیست را انتخاب کنید:",
                            reply_markup=shahid_sessions_keyboard(),
                        )
                        continue

                    client = active_clients.get(chosen_session)
                    if client and client.is_connected():
                        send_message(chat_id, f"⏳ در حال خواندن چت‌های {chosen_phone}...")
                        await scan_session_chats(chosen_session, client)

                    user_states[chat_id] = {
                        "step": "shahid_select_sender",
                        "session_name": chosen_session,
                        "phone": chosen_phone,
                        "mode": mode,
                    }
                    send_message(
                        chat_id,
                        f"📂 بخش مورد نظر برای شماره {chosen_phone} را با دکمه انتخاب کنید:",
                        reply_markup=shahid_categories_keyboard(chosen_session),
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_select_sender":
                    s_name = state.get("session_name")
                    phone = state.get("phone") or ""
                    mode = state.get("mode") or "send"

                    if text == "✉️ پیام دادن به شماره یا یوزرنیم":
                        user_states[chat_id] = {
                            "step": "shahid_wait_target",
                            "session_name": s_name,
                            "phone": phone,
                            "category": "users",
                            "mode": mode,
                        }
                        send_message(
                            chat_id,
                            "📱 شماره تلفن (مثلاً: +93700000000) یا یوزرنیم (مثلاً: @username) شخص را بفرستید:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                        continue

                    selected_cat = None
                    if text.startswith("📱 لیست شماره‌ها"):
                        selected_cat = "users"
                    elif text.startswith("👥 گروپ‌ها"):
                        selected_cat = "groups"
                    elif text.startswith("📢 کانال‌ها"):
                        selected_cat = "channels"
                    elif text.startswith("🤖 ربات‌ها"):
                        selected_cat = "bots"

                    if not selected_cat:
                        send_message(
                            chat_id,
                            "⚠️ لطفاً یکی از دکمه‌های لیست شماره‌ها، گروپ‌ها، کانال‌ها یا ربات‌ها را بزنید:",
                            reply_markup=shahid_categories_keyboard(s_name),
                        )
                        continue

                    bucket = _ensure_session_chats_bucket(s_name)
                    cat_items = bucket.get(selected_cat) or {}
                    if not cat_items and selected_cat != "users":
                        send_message(
                            chat_id,
                            "⚠️ در این بخش موردی ثبت نشده است.",
                            reply_markup=shahid_categories_keyboard(s_name),
                        )
                        continue

                    user_states[chat_id] = {
                        "step": "shahid_select_item",
                        "session_name": s_name,
                        "phone": phone,
                        "category": selected_cat,
                        "mode": mode,
                    }
                    send_message(
                        chat_id,
                        f"👇 روی گزینه مورد نظر بزنید ({phone or s_name}):",
                        reply_markup=shahid_category_items_keyboard(s_name, selected_cat),
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_select_item":
                    s_name = state.get("session_name")
                    phone = state.get("phone") or ""
                    category = state.get("category") or "users"
                    mode = state.get("mode") or "send"

                    if text == "✉️ پیام دادن به شماره یا یوزرنیم":
                        user_states[chat_id] = {
                            "step": "shahid_wait_target",
                            "session_name": s_name,
                            "phone": phone,
                            "category": category,
                            "mode": mode,
                        }
                        send_message(
                            chat_id,
                            "📱 شماره تلفن (مثلاً: +93700000000) یا یوزرنیم (مثلاً: @username) شخص را بفرستید:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                        continue

                    bucket = _ensure_session_chats_bucket(s_name)
                    items_map = bucket.get(category) or {}
                    chosen_target_id = None
                    chosen_target_name = None
                    chosen_info = {}
                    for idx, (cid_str, info) in enumerate(items_map.items(), start=1):
                        s_label = info.get("name") or info.get("username") or cid_str
                        if text.startswith(f"💬 {idx}. ") or text.endswith(f"| {cid_str}"):
                            chosen_target_id = int(info.get("id") or cid_str)
                            chosen_target_name = s_label
                            chosen_info = info
                            break

                    if not chosen_target_id:
                        send_message(
                            chat_id,
                            "⚠️ لطفاً یکی از دکمه‌های لیست را انتخاب کنید:",
                            reply_markup=shahid_category_items_keyboard(s_name, category),
                        )
                        continue

                    record_shahid2_selection(
                        session_name=s_name,
                        category=category,
                        target_id=chosen_target_id,
                        target_name=chosen_target_name,
                        phone=chosen_info.get("phone") or "",
                        username=chosen_info.get("username") or "",
                    )

                    if mode == "history":
                        if category == "users":
                            user_states[chat_id] = {
                                "step": "shahid2_contact_menu",
                                "session_name": s_name,
                                "phone": phone,
                                "category": category,
                                "mode": mode,
                                "target_id": chosen_target_id,
                                "target_name": chosen_target_name,
                            }
                            send_message(
                                chat_id,
                                f"📱 گزینه مورد نظر برای «{chosen_target_name}» را انتخاب کنید 👇",
                                reply_markup=shahid2_contact_actions_keyboard(chosen_target_name),
                            )
                            continue

                        client = active_clients.get(s_name)
                        if not client or not client.is_connected():
                            send_message(chat_id, "❌ سشن انتخاب‌شده متصل نیست.")
                            continue
                        user_states[chat_id] = {
                            "step": "shahid_view_history",
                            "session_name": s_name,
                            "phone": phone,
                            "category": category,
                            "mode": mode,
                            "target_id": chosen_target_id,
                            "target_name": chosen_target_name,
                        }
                        try:
                            hist_text = await fetch_chat_messages_history(
                                client, chosen_target_id, chosen_target_name, limit=25
                            )
                            send_message(
                                chat_id,
                                hist_text,
                                reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                            )
                        except Exception as e:
                            send_message(chat_id, f"❌ خطا در دریافت پیام‌ها:\n{e}")
                        continue

                    user_states[chat_id] = {
                        "step": "shahid_send_message",
                        "session_name": s_name,
                        "phone": phone,
                        "category": category,
                        "mode": mode,
                        "target_id": chosen_target_id,
                        "target_name": chosen_target_name,
                    }
                    send_message(
                        chat_id,
                        f"✉️ هر پیام (متن، عکس، ویدیو، ویس، داکیومنت و...) که بفرستید مستقیماً برای «{chosen_target_name}» ارسال می‌شود:",
                        reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                    )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid2_contact_menu":
                    s_name = state.get("session_name")
                    t_id = state.get("target_id")
                    t_name = state.get("target_name") or "شخص"
                    client = active_clients.get(s_name)
                    if not client or not client.is_connected():
                        send_message(chat_id, "❌ سشن انتخاب‌شده متصل نیست.")
                        continue

                    if text == "🔎 گرفتن یوزرنیم یا شماره":
                        try:
                            entity = await client.get_entity(t_id)
                            u_val = getattr(entity, "username", None)
                            p_val = getattr(entity, "phone", None)
                            f_name = getattr(entity, "first_name", None) or t_name
                            uname_line = f"@{u_val}" if u_val else "ندارد"
                            phone_line = f"+{str(p_val).lstrip('+')}" if p_val else "مخفی یا ثبت‌نشده"
                            send_message(
                                chat_id,
                                f"🔎 **اطلاعات شخص انتخاب‌شده:**\n"
                                f"👤 نام: {f_name}\n"
                                f"🔗 یوزرنیم: {uname_line}\n"
                                f"📱 شماره: {phone_line}\n"
                                f"🆔 آیدی: {t_id}",
                                reply_markup=shahid2_contact_actions_keyboard(t_name),
                            )
                        except Exception as e:
                            send_message(chat_id, f"❌ خطا در دریافت یوزرنیم یا شماره:\n{e}")
                        continue

                    kind_map = {
                        "💬 پیام‌ها": "messages",
                        "🎥 ویدیوها": "videos",
                        "🎙 ویس‌ها": "voices",
                        "🖼 عکس‌ها": "photos",
                        "📁 فایل‌ها و همه موارد": "all",
                    }
                    f_kind = kind_map.get(text)
                    if not f_kind:
                        send_message(
                            chat_id,
                            "⚠️ یکی از دکمه‌های پیام‌ها، ویدیوها، ویس‌ها، عکس‌ها، فایل‌ها و همه موارد یا گرفتن یوزرنیم یا شماره را بزنید:",
                            reply_markup=shahid2_contact_actions_keyboard(t_name),
                        )
                        continue

                    try:
                        await fetch_filtered_chat_media_and_messages(
                            client, t_id, t_name, f_kind, chat_id, loop, limit=30
                        )
                    except Exception as e:
                        send_message(chat_id, f"❌ خطا در دریافت اطلاعات:\n{e}")
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_view_history":
                    client = active_clients.get(state.get("session_name"))
                    if client and client.is_connected():
                        try:
                            hist_text = await fetch_chat_messages_history(
                                client, state.get("target_id"), state.get("target_name") or "چت", limit=25
                            )
                            send_message(
                                chat_id,
                                hist_text,
                                reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                            )
                        except Exception as e:
                            send_message(chat_id, f"❌ خطا در دریافت پیام‌ها:\n{e}")
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_wait_target":
                    s_name = state.get("session_name")
                    phone = state.get("phone") or ""
                    category = state.get("category") or "users"
                    mode = state.get("mode") or "send"
                    client = active_clients.get(s_name)
                    if not client or not client.is_connected():
                        send_message(chat_id, "❌ سشن انتخاب‌شده متصل نیست.")
                        continue

                    target_raw = (raw_text or "").strip()
                    if not target_raw:
                        send_message(chat_id, "⚠️ لطفاً شماره تلفن یا یوزرنیم را به صورت متنی بفرستید:")
                        continue

                    if target_raw.startswith("+"):
                        digits = "".join(ch for ch in target_raw if ch.isdigit())
                        query_target = "+" + digits if digits else target_raw
                    elif target_raw.isdigit() and len(target_raw) >= 8:
                        query_target = "+" + target_raw
                    else:
                        query_target = target_raw if target_raw.startswith("@") else "@" + target_raw

                    try:
                        entity = await client.get_entity(query_target)
                        disp_name = (
                            getattr(entity, "first_name", None)
                            or getattr(entity, "username", None)
                            or query_target
                        )
                        user_states[chat_id] = {
                            "step": "shahid_send_custom_target",
                            "session_name": s_name,
                            "phone": phone,
                            "category": category,
                            "mode": mode,
                            "target_entity": entity,
                            "target_label": disp_name,
                        }
                        send_message(
                            chat_id,
                            f"✅ شخص «{disp_name}» پیدا شد.\n"
                            "اکنون هر پیام (متن، عکس، ویدیو، ویس، داکیومنت و...) که بفرستید برایش ارسال می‌شود:",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                    except Exception as e:
                        send_message(
                            chat_id,
                            f"❌ شخص مورد نظر پیدا نشد یا خطا رخ داد:\n{e}\n\n"
                            "شماره یا یوزرنیم صحیح را دوباره بفرستید:",
                        )
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_send_custom_target":
                    s_name = state.get("session_name")
                    target_entity = state.get("target_entity")
                    target_label = state.get("target_label") or "شخص"
                    client = active_clients.get(s_name)
                    if not client or not client.is_connected():
                        send_message(chat_id, "❌ سشن انتخاب‌شده متصل نیست.")
                        continue

                    try:
                        sent_ok = await send_client_message_payload(client, target_entity, msg, loop)
                        if not sent_ok:
                            send_message(chat_id, "⚠️ این نوع پیام پشتیبانی نمی‌شود.")
                            continue
                        send_message(
                            chat_id,
                            f"✅ پیام شما برای «{target_label}» ارسال شد. پیام دیگری بفرستید یا «🔙 بازگشت» بزنید.",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                    except Exception as e:
                        send_message(chat_id, f"❌ خطا در ارسال پیام:\n{e}")
                    continue

                if chat_id == ADMIN_ID and state and state.get("step") == "shahid_send_message":
                    s_name = state.get("session_name")
                    target_id = state.get("target_id")
                    target_name = state.get("target_name")
                    client = active_clients.get(s_name)
                    if not client or not client.is_connected():
                        send_message(chat_id, "❌ سشن انتخاب‌شده متصل نیست.")
                        continue

                    try:
                        peer = await client.get_input_entity(target_id)
                        sent_ok = await send_client_message_payload(client, peer, msg, loop)
                        if not sent_ok:
                            send_message(chat_id, "⚠️ این نوع پیام پشتیبانی نمی‌شود.")
                            continue

                        send_message(
                            chat_id,
                            f"✅ پیام شما برای «{target_name}» ارسال شد. می‌توانید پیام دیگری بفرستید یا «🔙 بازگشت» بزنید.",
                            reply_markup={"keyboard": [[{"text": "🔙 بازگشت", "style": "danger"}]], "resize_keyboard": True},
                        )
                    except Exception as e:
                        send_message(chat_id, f"❌ خطا در ارسال پیام:\n{e}")
                    continue

                if state and state.get("step") == "wait_remove_old_link":
                    send_message(
                        chat_id,
                        "⚠️ ابتدا باید پیوند قبلی حذف شود.\n"
                        "روی «🗑 حذف پیوند قبلی و ارسال کد» بزنید:",
                        reply_markup=remove_old_link_keyboard(),
                    )
                    continue

                if state and state.get("step") == "wait_welcome_text":
                    if not raw_text:
                        send_message(chat_id, "⚠️ لطفاً متن پیام خوش‌آمدگویی را به صورت متنی بفرستید.")
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["welcome_message"] = raw_text.strip()
                    save_bot_data()
                    user_states.pop(chat_id, None)
                    send_message(
                        chat_id,
                        "✅ پیام خوش‌آمدگویی ذخیره شد.\n"
                        "📌 نحوه استفاده: به هر شخص فقط یک بار در اولین پیامش ارسال می‌شود.",
                        reply_markup=settings_menu_keyboard(chat_id),
                    )
                    continue

                if state and state.get("step") == "wait_reactions":
                    emojis = extract_emojis(raw_text, max_count=8)
                    if not emojis:
                        send_message(
                            chat_id,
                            "⚠️ هیچ ایموجی معتبری پیدا نشد. حداکثر ۸ ایموجی بفرستید (مثلاً: ❤️ 👍 🔥 😂).",
                        )
                        continue
                    cfg = get_user_setting(chat_id)
                    cfg["reactions"] = emojis
                    save_bot_data()
                    user_states.pop(chat_id, None)
                    send_message(
                        chat_id,
                        f"✅ {len(emojis)} ری‌اکشن ذخیره شد: {' '.join(emojis)}\n"
                        "📌 نحوه استفاده: روی پیام‌های دریافتی ری‌اکشن‌های مختلف از همین لیست زده می‌شود.",
                        reply_markup=settings_menu_keyboard(chat_id),
                    )
                    continue

                plan_key = (state or {}).get("plan_key") or "24h"
                phone = None
                if contact and contact.get("phone_number"):
                    phone = contact["phone_number"]
                elif text.startswith("+"):
                    digits_only = "".join(ch for ch in text if ch.isdigit())
                    if len(digits_only) >= 8:
                        phone = "+" + digits_only

                if phone:
                    record_bot_user(chat_id, phone=phone)
                    await check_and_send_otp(chat_id, phone, plan_key)
                    continue

                if state and state.get("step") == "wait_phone":
                    digits_only = "".join(ch for ch in text if ch.isdigit())
                    if len(digits_only) >= 8:
                        await check_and_send_otp(chat_id, "+" + digits_only, plan_key)
                    else:
                        send_message(
                            chat_id,
                            "⚠️ روی «📱 اشتراک‌گذاری شماره تلفن» بزنید یا شماره را با + و کد کشور بفرستید.",
                            reply_markup=self_maker_keyboard(),
                        )
                    continue

                if state and state.get("step") == "wait_code":
                    code = extract_otp_code(text)
                    if not code:
                        send_message(
                            chat_id,
                            "⚠️ کد تایید ۵ رقمی پیدا نشد. پیام کد تایید با فاصله باشد (مثلاً: 5 2 9 9 7) و بفرستید.",
                        )
                        continue

                    send_message(chat_id, f"🔍 کد ({code}) خوانده شد. در حال تایید...")

                    client: TelegramClient = state["client"]
                    phone = state["phone"]
                    session_name = state["session_name"]
                    p_key = state.get("plan_key") or "24h"
                    try:
                        await client.sign_in(
                            phone=phone,
                            code=code,
                            phone_code_hash=state["phone_code_hash"],
                        )
                        user_states.pop(chat_id, None)
                        await finalize_auth_for_approval(chat_id, phone, session_name, client, p_key)
                    except SessionPasswordNeededError:
                        state["step"] = "wait_2fa"
                        send_message(
                            chat_id,
                            "✅ کد تایید قبول شد، اما این اکانت رمز دو مرحله‌ای (2FA) دارد.\n"
                            "لطفاً رمز عبور دقیق اکانت را (بدون فاصله اضافه) بفرستید:",
                        )
                    except Exception as e:
                        err_text = str(e)
                        retry_markup = {
                            "keyboard": [[{"text": "🔄 ارسال مجدد کد", "style": "primary"}]],
                            "resize_keyboard": True,
                            "one_time_keyboard": True,
                        }
                        send_message(
                            chat_id,
                            f"❌ خطا در قبول کد:\n{err_text}\n\n"
                            "روی «🔄 ارسال مجدد کد» بزنید و کد جدید را با فاصله بفرستید.",
                            reply_markup=retry_markup,
                        )
                    continue

                if state and state.get("step") == "wait_2fa":
                    if not raw_text:
                        send_message(chat_id, "⚠️ لطفاً رمز دو مرحله‌ای را به صورت متنی بفرستید.")
                        continue

                    password_val = raw_text.strip()
                    client: TelegramClient = state["client"]
                    phone = state["phone"]
                    session_name = state["session_name"]
                    p_key = state.get("plan_key") or "24h"
                    send_message(chat_id, "⏳ در حال بررسی رمز دو مرحله‌ای...")
                    try:
                        await client.sign_in(password=password_val)
                        user_states.pop(chat_id, None)
                        await finalize_auth_for_approval(chat_id, phone, session_name, client, p_key)
                    except PasswordHashInvalidError:
                        send_message(
                            chat_id,
                            "❌ رمز دو مرحله‌ای اشتباه است. مطمئن شوید فاصله اضافه ندارد و رمز صحیح اکانت را دوباره بفرستید:",
                        )
                    except Exception as e:
                        send_message(chat_id, f"❌ خطا در بررسی رمز دو مرحله‌ای:\n{e}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            print("خطا در حلقه دریافت آپدیت‌ها:", e)
            await asyncio.sleep(3)


async def cleanup_all_clients():
    save_bot_data()
    for s_name, client in list(active_clients.items()):
        await safe_disconnect(client)
    active_clients.clear()
    for s_name, client in list(pending_clients.items()):
        await safe_disconnect(client)
    pending_clients.clear()
    for req in list(awaiting_admin_approval.values()):
        if req.get("client"):
            await safe_disconnect(req["client"])
    awaiting_admin_approval.clear()


async def main():
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await start_existing_sessions()
    watcher_task = asyncio.create_task(expiration_watcher_loop())
    poller_task = asyncio.create_task(handle_bot_updates())
    stop_task = asyncio.create_task(stop_event.wait())

    done, pending = await asyncio.wait(
        {watcher_task, poller_task, stop_task},
        return_when=asyncio.FIRST_COMPLETED,
    )

    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    await cleanup_all_clients()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
