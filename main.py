import asyncio
import json
import os
import random
import re
import sys
import time
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

try:
    import python_socks
except ImportError:
    print("=" * 60)
    print("ERROR: python-socks is NOT installed.")
    print("Fix:  pip install --user \"python-socks[asyncio]\"")
    print("=" * 60)
    sys.exit(1)

from telethon import TelegramClient, errors, functions, types as tl_types
from telethon.sessions import StringSession
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest
from telethon.tl.functions.account import ReportPeerRequest
from telethon.tl.functions.auth import ResendCodeRequest
from telethon.tl.functions.help import GetConfigRequest
from telethon.network import ConnectionTcpMTProxyRandomizedIntermediate

BOT_TOKEN = "7177283454:AAFtIMdZrZCw9QKbfD9Ah_fLQsbF-y-aA9k"
ADMIN_IDS = [9156503142]
API_ID = 37254127
API_HASH = "dfc2b43830c79522ea1cd1695056c057"

DATA_DIR = "data"
USERS_FILE = os.path.join(DATA_DIR, "users.json")
PROXIES_FILE = os.path.join(DATA_DIR, "proxies.json")
ACCOUNTS_FILE = os.path.join(DATA_DIR, "accounts.json")
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
PROXY_TEST_DIR = os.path.join(DATA_DIR, "proxy_test")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(SESSIONS_DIR, exist_ok=True)
os.makedirs(PROXY_TEST_DIR, exist_ok=True)

bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

CONNECTION_TIMEOUT = 30
PROXY_TEST_TIMEOUT = 20
PROXY_WATCH_INTERVAL = 60
REQUEST_RETRIES = 3
DEBUG_PROXY = True

DEVICE_KW = dict(
    device_model="Desktop",
    system_version="Windows 10",
    app_version="4.16.8 x64",
    lang_code="en",
    system_lang_code="en-US",
)


class Form(StatesGroup):
    add_account_phone = State()
    add_account_otp = State()
    add_account_2fa = State()
    add_proxy = State()
    report_target = State()
    report_reason = State()
    report_text = State()
    report_proxy_mode = State()
    report_count = State()


def load_json(path, default=None):
    if default is None:
        default = {}
    if not os.path.exists(path):
        with open(path, "w") as f:
            json.dump(default, f)
        return default
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def get_user_data(uid):
    uid = str(uid)
    data = load_json(USERS_FILE)
    if uid not in data:
        data[uid] = {
            "accounts": [],
            "proxies": [],
            "approved": False,
            "stats": {"total_reports": 0, "total_joins": 0}
        }
        save_json(USERS_FILE, data)
    else:
        if "approved" not in data[uid]:
            data[uid]["approved"] = True
            save_json(USERS_FILE, data)
    return data[uid]


def save_user_data(uid, user_data):
    uid = str(uid)
    data = load_json(USERS_FILE)
    data[uid] = user_data
    save_json(USERS_FILE, data)


def main_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Start Report", callback_data="menu_report", style="primary")],
        [InlineKeyboardButton(text="Add Proxy", callback_data="menu_add_proxy", style="success"),
         InlineKeyboardButton(text="All Proxies", callback_data="menu_all_proxies", style="primary")],
        [InlineKeyboardButton(text="Add Account", callback_data="menu_add_account", style="success"),
         InlineKeyboardButton(text="Remove Account", callback_data="menu_remove_account", style="danger")],
        [InlineKeyboardButton(text="All Accounts", callback_data="menu_all_accounts", style="primary")],
        [InlineKeyboardButton(text="Help", callback_data="menu_help", style="primary")]
    ])


def back_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Back to Menu", callback_data="menu_main", style="primary")]
    ])


def resend_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Resend OTP", callback_data="resend_otp", style="primary")],
        [InlineKeyboardButton(text="Back to Menu", callback_data="menu_main", style="danger")]
    ])


def proxy_mode_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="With Proxy", callback_data="proxy_mode_with", style="success")],
        [InlineKeyboardButton(text="Without Proxy", callback_data="proxy_mode_without", style="primary")],
        [InlineKeyboardButton(text="Back to Menu", callback_data="menu_main", style="danger")]
    ])


def parse_proxy(proxy_str):
    parts = proxy_str.strip().split(":")
    if len(parts) != 3:
        return None
    host, port, secret = parts
    try:
        port = int(port)
    except Exception:
        return None
    return host, port, secret


def parse_proxy_input(raw_line):
    line = raw_line.strip()
    if not line:
        return []

    if line.startswith("tg://proxy") or "t.me/proxy" in line or "/proxy?" in line:
        normalized = line.replace("tg://proxy", "https://t.me/proxy")
        if not normalized.startswith("http"):
            if "?" in normalized:
                normalized = "https://t.me/proxy?" + normalized.split("?", 1)[1]
            else:
                normalized = "https://t.me/proxy"
        try:
            parsed = urlparse(normalized)
            qs = parse_qs(parsed.query)
            server = qs.get("server", [None])[0]
            port = qs.get("port", [None])[0]
            secret = qs.get("secret", [None])[0]
            if server and port and secret:
                secret = unquote(secret)
                return [f"{server}:{port}:{secret}"]
        except Exception:
            pass
        return []

    parts = line.split(":")
    if len(parts) == 3:
        return [line]
    return []


async def tcp_check(host, port, timeout=5):
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


async def check_proxy(proxy_str):
    parsed = parse_proxy(proxy_str)
    if not parsed:
        return False
    host, port, secret = parsed

    if not await tcp_check(host, port, timeout=5):
        print(f"[PROXY-TCP-DEAD] {host}:{port}")
        return False

    session_file = os.path.join(
        PROXY_TEST_DIR,
        f"pt_{int(time.time() * 1000)}_{random.randint(1000, 9999)}.session"
    )
    client = None
    try:
        client = TelegramClient(
            session_file, API_ID, API_HASH,
            connection=ConnectionTcpMTProxyRandomizedIntermediate,
            proxy=(host, port, secret),
            connection_retries=1,
            retry_delay=1,
            timeout=PROXY_TEST_TIMEOUT,
            request_retries=1,
            auto_reconnect=False,
            use_ipv6=False,
        )

        await asyncio.wait_for(client.connect(), timeout=PROXY_TEST_TIMEOUT)
        if not client.is_connected():
            print(f"[PROXY-NO-CONNECT] {host}:{port}")
            return False

        await asyncio.sleep(1.0)

        cfg = await asyncio.wait_for(
            client(GetConfigRequest()),
            timeout=PROXY_TEST_TIMEOUT
        )
        if cfg is None or not hasattr(cfg, "this_dc"):
            print(f"[PROXY-BAD-CONFIG] {host}:{port}")
            return False

        print(f"[PROXY-OK] {host}:{port}")
        return True

    except asyncio.TimeoutError:
        print(f"[PROXY-TIMEOUT] {host}:{port}")
        return False
    except Exception as e:
        print(f"[PROXY-FAIL] {host}:{port} -> {type(e).__name__}: {e}")
        return False
    finally:
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
        try:
            if os.path.exists(session_file):
                os.remove(session_file)
        except Exception:
            pass


async def proxy_watcher():
    while True:
        try:
            data = load_json(USERS_FILE)
            changed = False
            for uid, udata in data.items():
                proxies = udata.get("proxies", [])
                if not proxies:
                    continue
                valid = []
                for p in proxies:
                    ok = await check_proxy(p)
                    if ok:
                        valid.append(p)
                    else:
                        changed = True
                        print(f"[WATCHER] removed dead proxy for {uid}: {p}")
                if len(valid) != len(proxies):
                    udata["proxies"] = valid
                    data[uid] = udata
                    changed = True
            if changed:
                save_json(USERS_FILE, data)
        except Exception as e:
            print(f"[WATCHER-ERR] {e}")
        await asyncio.sleep(PROXY_WATCH_INTERVAL)


def make_client(session_file, proxy=None):
    kwargs = dict(
        connection_retries=5,
        retry_delay=2,
        timeout=CONNECTION_TIMEOUT,
        request_retries=5,
        auto_reconnect=True,
        **DEVICE_KW,
    )
    if proxy:
        parsed = parse_proxy(proxy)
        if parsed:
            host, port, secret = parsed
            kwargs["connection"] = ConnectionTcpMTProxyRandomizedIntermediate
            kwargs["proxy"] = (host, port, secret)
    return TelegramClient(session_file, API_ID, API_HASH, **kwargs)


async def resolve_peer(client, target):
    target = target.strip()
    if target.startswith("https://t.me/+"):
        invite = target.replace("https://t.me/+", "")
        try:
            from telethon.tl.functions.messages import CheckChatInviteRequest
            info = await client(CheckChatInviteRequest(invite))
            if hasattr(info, "chat"):
                return info.chat
            return None
        except Exception as e:
            return None

    if target.startswith("https://t.me/") or target.startswith("t.me/"):
        username = target.replace("https://t.me/", "").replace("t.me/", "").rstrip("/")
        if username.startswith("+") or username.startswith("joinchat/"):
            invite = username.replace("joinchat/", "").replace("+", "")
            try:
                from telethon.tl.functions.messages import CheckChatInviteRequest
                info = await client(CheckChatInviteRequest(invite))
                if hasattr(info, "chat"):
                    return info.chat
                if hasattr(info, "peer"):
                    return info.peer
                return None
            except Exception as e:
                return None
        if username.startswith("c/"):
            parts = username.replace("c/", "").split("/")
            if parts and parts[0].isdigit():
                try:
                    return await client.get_entity(int(f"-100{parts[0]}"))
                except Exception as e:
                    return None
        try:
            return await client.get_entity(username)
        except Exception as e:
            return None

    if target.startswith("@"):
        try:
            return await client.get_entity(target)
        except Exception as e:
            return None

    if target.lstrip("-").isdigit():
        try:
            return await client.get_entity(int(target))
        except Exception as e:
            return None

    try:
        return await client.get_entity(target)
    except Exception as e:
        return None


def detect_target_type(t):
    t = t.strip()
    if t.startswith("https://t.me/+"):
        return ("private", t.replace("https://t.me/+", "").rstrip("/"))
    if t.startswith("t.me/+"):
        return ("private", t.replace("t.me/+", "").rstrip("/"))
    if t.startswith("https://t.me/joinchat/"):
        return ("private", t.replace("https://t.me/joinchat/", "").rstrip("/"))
    if t.startswith("https://t.me/c/"):
        return ("internal", t)
    if t.startswith("t.me/c/"):
        return ("internal", "https://" + t)
    if t.startswith("https://t.me/"):
        username = t.replace("https://t.me/", "").rstrip("/")
        if "/" in username:
            username = username.split("/")[0]
        return ("public", username)
    if t.startswith("t.me/"):
        username = t.replace("t.me/", "").rstrip("/")
        if "/" in username:
            username = username.split("/")[0]
        return ("public", username)
    if t.startswith("@"):
        return ("public", t[1:])
    if t.lstrip("-").isdigit():
        return ("id", t)
    return ("unknown", t)


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    uid = message.from_user.id
    udata = get_user_data(uid)
    
    if uid not in ADMIN_IDS and not udata.get("approved", False):
        await message.answer("Your account is pending approval from the Admin.\nPlease wait for the Admin to approve your access.")
        
        for admin_id in ADMIN_IDS:
            try:
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="Approve", callback_data=f"appr_{uid}", style="success"),
                     InlineKeyboardButton(text="Disapprove", callback_data=f"disappr_{uid}", style="danger")]
                ])
                await bot.send_message(
                    admin_id,
                    f"New User Request:\nID: {uid}\nName: {message.from_user.first_name}\nUsername: @{message.from_user.username or 'None'}",
                    reply_markup=kb
                )
            except Exception:
                pass
        return
        
    await message.answer(
        "SYSTEM AUTHORIZATION: LEVEL 4\n"
        "-----------------------------------------\n"
        f"OPERATOR: {message.from_user.first_name}\n"
        "// NODE: ACTIVE\n"
        "-----------------------------------------\n\n"
        "WELCOME TO REPORT BOT\n\n"
        "Secure tunnel established. Transmit diagnostics and reports for unauthorized entities, "
        "anomalous spam traffic, or malicious exploit vectors.\n\n"
        "SYSTEM STATUS: ONLINE AND SECURE\n"
        "PING STATUS: 200 OK ALL SUBSYSTEMS NOMINAL\n\n"
        "Select target parameter for execution:",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data.startswith("appr_"))
async def cb_approve_user(call: CallbackQuery):
    uid = call.data.split("_")[1]
    data = load_json(USERS_FILE)
    if uid in data:
        data[uid]["approved"] = True
        save_json(USERS_FILE, data)
        await call.message.edit_text(f"User {uid} has been APPROVED.", reply_markup=None)
        try:
            await bot.send_message(int(uid), "Your account has been approved! Send /start to begin.")
        except Exception:
            pass
    await call.answer()


@dp.callback_query(F.data.startswith("disappr_"))
async def cb_disapprove_user(call: CallbackQuery):
    uid = call.data.split("_")[1]
    data = load_json(USERS_FILE)
    if uid in data:
        data[uid]["approved"] = False
        save_json(USERS_FILE, data)
        await call.message.edit_text(f"User {uid} has been DISAPPROVED.", reply_markup=None)
        try:
            await bot.send_message(int(uid), "Your account has been disapproved by the Admin.")
        except Exception:
            pass
    await call.answer()


@dp.callback_query(F.data == "menu_main")
async def cb_main(call: CallbackQuery, state: FSMContext):
    uid = call.from_user.id
    udata = get_user_data(uid)
    
    if uid not in ADMIN_IDS and not udata.get("approved", False):
        await call.message.edit_text("Your account is pending approval from the Admin.\nPlease wait.", reply_markup=None)
        await call.answer()
        return
        
    await state.clear()
    await call.message.edit_text("Main Menu\n\nChoose an option:", reply_markup=main_menu())
    await call.answer()


@dp.callback_query(F.data == "menu_help")
async def cb_help(call: CallbackQuery):
    text = (
        "How This Bot Works\n\n"
        "1. Add Account\n"
        "Send phone number in +countrycode format.\n"
        "Bot asks for OTP and 2FA password if enabled.\n"
        "Session is stored locally.\n\n"
        "2. Add Proxy\n"
        "Accepted formats:\n"
        "  - host:port:secret\n"
        "  - https://t.me/proxy?server=HOST&port=PORT&secret=SECRET\n"
        "  - tg://proxy?server=HOST&port=PORT&secret=SECRET\n\n"
        "Every proxy is validated through a REAL MTProto handshake.\n"
        "Dead proxies are discarded immediately.\n"
        "Watcher runs every 60 seconds to remove dead proxies.\n\n"
        "3. Start Report\n"
        "Supported targets:\n"
        "  - User profile: @username or user ID\n"
        "  - Channel: https://t.me/channel or https://t.me/+invite\n"
        "  - Group: same format\n"
        "Bot automatically joins (if needed) and fetches report options.\n"
        "Choose report category from available options.\n"
        "If Telegram asks for explanation, send text.\n"
        "Choose With Proxy or Without Proxy.\n"
        "Enter report count.\n\n"
        "4. Report Sending\n"
        "All report sending is automatic.\n"
        "Proxy is rotated every 3 accounts."
    )
    await call.message.edit_text(text, reply_markup=back_menu())
    await call.answer()


@dp.callback_query(F.data == "menu_add_account")
async def cb_add_account(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.add_account_phone)
    await call.message.edit_text(
        "Add Account\n\nSend phone number with country code.\nExample: +919999999999\n\nSend /cancel to abort.",
        reply_markup=back_menu()
    )
    await call.answer()


@dp.message(Form.add_account_phone)
async def process_phone(message: types.Message, state: FSMContext):
    phone = message.text.strip()
    if not re.match(r"^\+\d{8,15}$", phone):
        await message.answer("Invalid phone number. Send with country code.\nExample: +919999999999")
        return
    await state.update_data(phone=phone)
    uid = message.from_user.id

    session_file = os.path.join(SESSIONS_DIR, f"{uid}_{phone}_{int(time.time())}.session")

    client = None
    last_err = None
    for attempt in range(REQUEST_RETRIES):
        try:
            client = make_client(session_file)
            await asyncio.wait_for(client.connect(), timeout=CONNECTION_TIMEOUT)

            if await client.is_user_authorized():
                await client.disconnect()
                udata = get_user_data(uid)
                if not any(a["phone"] == phone for a in udata["accounts"]):
                    udata["accounts"].append({
                        "phone": phone,
                        "added_at": datetime.now().isoformat(),
                        "proxy": None
                    })
                    save_user_data(uid, udata)
                await state.clear()
                await message.answer(
                    f"Account already authorized and added:\n{phone}",
                    reply_markup=back_menu()
                )
                return

            sent = None
            used_force = False
            try:
                sent = await client.send_code_request(phone, force_sms=True)
                used_force = True
            except TypeError:
                sent = await client.send_code_request(phone)
            except Exception as e1:
                print(f"[FORCE_SMS_FAIL] {type(e1).__name__}: {e1}")
                sent = await client.send_code_request(phone)

            code_type = type(sent.type).__name__
            next_type = type(sent.next_type).__name__ if getattr(sent, "next_type", None) else "None"
            print(f"[OTP] phone={phone} force_sms={used_force} type={code_type} next={next_type} timeout={sent.timeout}")

            await state.update_data(
                phone_code_hash=sent.phone_code_hash,
                code_type=code_type,
                session_file=session_file,
                used_force=used_force
            )
            await client.disconnect()

            if code_type == "SentCodeTypeApp":
                info = (
                    "OTP sent to Telegram APP.\n\n"
                    "Open Telegram app on that phone number.\n"
                    "Open the official 'Telegram' chat (BLUE TICK).\n"
                    "You'll find a 5-digit code there.\n\n"
                    f"Code type: {code_type}\n"
                    f"Force SMS: {used_force}\n"
                )
            elif code_type == "SentCodeTypeSms":
                info = f"OTP sent via SMS. Check your messages.\n\nCode type: {code_type}\n"
            elif code_type == "SentCodeTypeCall":
                info = f"OTP will arrive via call.\n\nCode type: {code_type}\n"
            elif code_type == "SentCodeTypeFlashCall":
                info = f"OTP will arrive via flash call.\n\nCode type: {code_type}\n"
            else:
                info = f"OTP request successful.\n\nCode type: {code_type}\n"

            info += (
                "\nSend the OTP code (you can space it: 1 2 3 4 5)\n"
                "If it doesn't arrive in 60 seconds, tap 'Resend OTP'.\n\n"
                "Send /cancel to abort."
            )

            await state.set_state(Form.add_account_otp)
            await message.answer(info, reply_markup=resend_menu())
            return

        except errors.FloodWaitError as e:
            if client:
                try: await client.disconnect()
                except Exception: pass
            await state.clear()
            await message.answer(f"FloodWait: wait {e.seconds} seconds and try again.", reply_markup=back_menu())
            return
        except errors.PhoneNumberInvalidError:
            if client:
                try: await client.disconnect()
                except Exception: pass
            await state.clear()
            await message.answer("Phone number invalid. Check country code and try again.", reply_markup=back_menu())
            return
        except errors.ApiIdInvalidError:
            if client:
                try: await client.disconnect()
                except Exception: pass
            await state.clear()
            await message.answer(
                "API_ID / API_HASH invalid or flagged.\n"
                "Create a new API_ID at my.telegram.org and update bot.py.",
                reply_markup=back_menu()
            )
            return
        except errors.PhoneNumberBannedError:
            if client:
                try: await client.disconnect()
                except Exception: pass
            await state.clear()
            await message.answer("This phone number is banned on Telegram.", reply_markup=back_menu())
            return
        except (asyncio.TimeoutError, ConnectionError, OSError) as e:
            last_err = e
            if client:
                try: await client.disconnect()
                except Exception: pass
            await asyncio.sleep(3)
            continue
        except Exception as e:
            last_err = e
            if client:
                try: await client.disconnect()
                except Exception: pass
            break

    await state.clear()
    await message.answer(
        f"Error after {REQUEST_RETRIES} attempts:\n{type(last_err).__name__}: {last_err}",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "resend_otp")
async def cb_resend_otp(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    phone = data.get("phone")
    phone_code_hash = data.get("phone_code_hash")
    session_file = data.get("session_file")
    uid = call.from_user.id
    if not phone or not phone_code_hash:
        await call.answer("Session expired. Start again.", show_alert=True)
        return

    if not session_file or not os.path.exists(session_file):
        session_file = os.path.join(SESSIONS_DIR, f"{uid}_{phone}_{int(time.time())}.session")

    client = make_client(session_file)
    try:
        await asyncio.wait_for(client.connect(), timeout=CONNECTION_TIMEOUT)

        result_text = ""
        current_hash = phone_code_hash
        got_sms = False

        for attempt in range(4):
            try:
                if attempt == 0:
                    new_sent = await client(ResendCodeRequest(
                        phone_number=phone,
                        phone_code_hash=current_hash
                    ))
                elif attempt == 1:
                    new_sent = await client.send_code_request(phone, force_sms=True)
                elif attempt == 2:
                    new_sent = await client.send_code_request(phone)
                else:
                    new_sent = await client(ResendCodeRequest(
                        phone_number=phone,
                        phone_code_hash=current_hash
                    ))

                code_type = type(new_sent.type).__name__
                next_type = type(new_sent.next_type).__name__ if getattr(new_sent, "next_type", None) else "None"
                current_hash = new_sent.phone_code_hash
                print(f"[RESEND {attempt+1}] type={code_type} next={next_type}")
                result_text += f"Attempt {attempt+1}: {code_type} (next={next_type})\n"

                if code_type == "SentCodeTypeSms":
                    got_sms = True
                    break
                await asyncio.sleep(3)
            except errors.FloodWaitError as e:
                result_text += f"Attempt {attempt+1}: FloodWait {e.seconds}s\n"
                break
            except Exception as e:
                result_text += f"Attempt {attempt+1}: {type(e).__name__}: {e}\n"
                break

        await state.update_data(phone_code_hash=current_hash, session_file=session_file)

        if got_sms:
            final = f"SMS sent.\n\n{result_text}\nCheck your messages now."
        else:
            final = (
                f"Resend results:\n\n{result_text}\n\n"
                f"Telegram is not forcing SMS.\n\n"
                f"FALLBACK:\n"
                f"1. Open Telegram app on that phone number\n"
                f"2. Search: 'Telegram'\n"
                f"3. Open the blue-tick official chat\n"
                f"4. The 5-digit code there IS your OTP\n"
                f"5. Send it to this bot"
            )

        await call.message.edit_text(final, reply_markup=resend_menu())
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    await call.answer()


@dp.message(Form.add_account_otp)
async def process_otp(message: types.Message, state: FSMContext):
    otp = message.text.strip().replace(" ", "")
    data = await state.get_data()
    phone = data.get("phone")
    phone_code_hash = data.get("phone_code_hash")
    session_file = data.get("session_file")
    uid = message.from_user.id

    if not session_file or not os.path.exists(session_file):
        await state.clear()
        await message.answer("Session lost. Start again.", reply_markup=back_menu())
        return

    client = make_client(session_file)
    try:
        await asyncio.wait_for(client.connect(), timeout=CONNECTION_TIMEOUT)
        try:
            await client.sign_in(phone=phone, code=otp, phone_code_hash=phone_code_hash)
        except errors.SessionPasswordNeededError:
            await state.set_state(Form.add_account_2fa)
            await client.disconnect()
            await message.answer("2FA password required. Send your 2FA password.")
            return
        await client.disconnect()
        udata = get_user_data(uid)
        if not any(a["phone"] == phone for a in udata["accounts"]):
            udata["accounts"].append({
                "phone": phone,
                "added_at": datetime.now().isoformat(),
                "proxy": None
            })
            save_user_data(uid, udata)
        await state.clear()
        await message.answer(f"Account added:\n{phone}", reply_markup=back_menu())
    except errors.PhoneCodeInvalidError:
        await state.clear()
        await message.answer("OTP invalid. Try again.", reply_markup=back_menu())
    except errors.PhoneCodeExpiredError:
        await state.clear()
        await message.answer("OTP expired. Start again.", reply_markup=back_menu())
    except errors.FloodWaitError as e:
        await state.clear()
        await message.answer(f"FloodWait: wait {e.seconds} seconds.", reply_markup=back_menu())
    except Exception as e:
        try: await client.disconnect()
        except Exception: pass
        await state.clear()
        await message.answer(f"Error: {str(e)}", reply_markup=back_menu())


@dp.message(Form.add_account_2fa)
async def process_2fa(message: types.Message, state: FSMContext):
    password = message.text.strip()
    data = await state.get_data()
    phone = data.get("phone")
    session_file = data.get("session_file")
    uid = message.from_user.id

    if not session_file or not os.path.exists(session_file):
        await state.clear()
        await message.answer("Session lost. Start again.", reply_markup=back_menu())
        return

    client = make_client(session_file)
    try:
        await asyncio.wait_for(client.connect(), timeout=CONNECTION_TIMEOUT)
        await client.sign_in(password=password)
        await client.disconnect()
        udata = get_user_data(uid)
        if not any(a["phone"] == phone for a in udata["accounts"]):
            udata["accounts"].append({
                "phone": phone,
                "added_at": datetime.now().isoformat(),
                "proxy": None
            })
            save_user_data(uid, udata)
        await state.clear()
        await message.answer(f"Account added with 2FA:\n{phone}", reply_markup=back_menu())
    except errors.FloodWaitError as e:
        await state.clear()
        await message.answer(f"FloodWait: wait {e.seconds} seconds.", reply_markup=back_menu())
    except errors.PasswordHashInvalidError:
        await state.clear()
        await message.answer("Wrong 2FA password. Start again.", reply_markup=back_menu())
    except Exception as e:
        try: await client.disconnect()
        except Exception: pass
        await state.clear()
        await message.answer(f"Error: {str(e)}", reply_markup=back_menu())


@dp.callback_query(F.data == "menu_all_accounts")
async def cb_all_accounts(call: CallbackQuery):
    uid = call.from_user.id
    udata = get_user_data(uid)
    accounts = udata.get("accounts", [])
    if not accounts:
        await call.message.edit_text("No accounts added.", reply_markup=back_menu())
        await call.answer()
        return
    lines = ["Your Accounts:\n"]
    for i, a in enumerate(accounts, 1):
        proxy = a.get("proxy") or "no proxy"
        lines.append(f"{i}. {a['phone']} | proxy: {proxy}")
    await call.message.edit_text("\n".join(lines), reply_markup=back_menu())
    await call.answer()


@dp.callback_query(F.data == "menu_remove_account")
async def cb_remove_account(call: CallbackQuery):
    uid = call.from_user.id
    udata = get_user_data(uid)
    accounts = udata.get("accounts", [])
    if not accounts:
        await call.message.edit_text("No accounts to remove.", reply_markup=back_menu())
        await call.answer()
        return
    buttons = []
    for i, a in enumerate(accounts):
        buttons.append([InlineKeyboardButton(text=f"Remove {a['phone']}", callback_data=f"rm_acc_{i}", style="danger")])
    buttons.append([InlineKeyboardButton(text="Back to Menu", callback_data="menu_main", style="primary")])
    await call.message.edit_text("Select account to remove:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await call.answer()


@dp.callback_query(F.data.startswith("rm_acc_"))
async def cb_remove_account_exec(call: CallbackQuery):
    uid = call.from_user.id
    idx = int(call.data.split("_")[-1])
    udata = get_user_data(uid)
    accounts = udata.get("accounts", [])
    if idx < 0 or idx >= len(accounts):
        await call.answer("Invalid")
        return
    phone = accounts[idx]["phone"]
    for f in os.listdir(SESSIONS_DIR):
        if phone in f:
            try: os.remove(os.path.join(SESSIONS_DIR, f))
            except Exception: pass
    accounts.pop(idx)
    udata["accounts"] = accounts
    save_user_data(uid, udata)
    await call.message.edit_text(f"Removed account: {phone}", reply_markup=back_menu())
    await call.answer()


@dp.callback_query(F.data == "menu_add_proxy")
async def cb_add_proxy(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.add_proxy)
    await call.message.edit_text(
        "Add Proxy\n\n"
        "Accepted formats:\n"
        "  - host:port:secret\n"
        "  - https://t.me/proxy?server=HOST&port=PORT&secret=SECRET\n"
        "  - tg://proxy?server=HOST&port=PORT&secret=SECRET\n\n"
        "You can send one per line, or multiple lines at once.\n"
        "You can also send a .txt or .json file.\n\n"
        "Each proxy is FULLY VALIDATED through a real MTProto handshake.\n"
        "Dead proxies are discarded immediately.\n"
        "Watcher runs every 60 seconds to remove dead proxies.\n\n"
        "Send /cancel to abort.",
        reply_markup=back_menu()
    )
    await call.answer()


@dp.message(Form.add_proxy)
async def process_add_proxy(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    raw_lines = []
    if message.document:
        try:
            file = await bot.get_file(message.document.file_id)
            content = await bot.download_file(file.file_path)
            text = content.read().decode("utf-8", errors="ignore")
            raw_lines = text.splitlines()
        except Exception as e:
            await message.answer(f"File read error: {str(e)}")
            return
    elif message.text:
        raw_lines = message.text.splitlines()
    else:
        await message.answer("Send proxy lines or a file.")
        return

    candidates = []
    for line in raw_lines:
        line = line.strip()
        if not line:
            continue

        if line.startswith("{") or line.startswith("["):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, str):
                            candidates.extend(parse_proxy_input(item))
                        elif isinstance(item, dict):
                            h = item.get("host") or item.get("server") or item.get("ip")
                            p = item.get("port")
                            s = item.get("secret")
                            if h and p and s:
                                candidates.append(f"{h}:{p}:{s}")
                elif isinstance(parsed, dict):
                    h = parsed.get("host") or parsed.get("server") or parsed.get("ip")
                    p = parsed.get("port")
                    s = parsed.get("secret")
                    if h and p and s:
                        candidates.append(f"{h}:{p}:{s}")
            except Exception:
                candidates.extend(parse_proxy_input(line))
            continue

        parsed_list = parse_proxy_input(line)
        if parsed_list:
            candidates.extend(parsed_list)

    if not candidates:
        await message.answer(
            "No valid proxy lines found.\n\n"
            "Accepted formats:\n"
            "  host:port:secret\n"
            "  https://t.me/proxy?server=HOST&port=PORT&secret=SECRET\n"
            "  tg://proxy?server=HOST&port=PORT&secret=SECRET"
        )
        return

    seen = set()
    unique_candidates = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            unique_candidates.append(c)

    status_msg = await message.answer(
        f"Validating {len(unique_candidates)} proxies (TCP + MTProto handshake)...\n\n"
        f"Check terminal for detailed logs."
    )

    valid = []
    invalid = 0
    for p in unique_candidates:
        ok = await check_proxy(p)
        if ok:
            valid.append(p)
        else:
            invalid += 1

    udata = get_user_data(uid)
    existing = set(udata.get("proxies", []))
    added = 0
    for p in valid:
        if p not in existing:
            udata["proxies"].append(p)
            existing.add(p)
            added += 1
    save_user_data(uid, udata)

    await status_msg.edit_text(
        f"Proxy validation complete.\n\n"
        f"Alive: {len(valid)}\n"
        f"Dead: {invalid}\n"
        f"Newly added: {added}\n"
        f"Total in list: {len(udata['proxies'])}",
        reply_markup=back_menu()
    )
    await state.clear()


@dp.callback_query(F.data == "menu_all_proxies")
async def cb_all_proxies(call: CallbackQuery):
    uid = call.from_user.id
    udata = get_user_data(uid)
    proxies = udata.get("proxies", [])
    if not proxies:
        await call.message.edit_text("No proxies added.", reply_markup=back_menu())
        await call.answer()
        return
    lines = [f"Your Proxies ({len(proxies)}):\n"]
    for i, p in enumerate(proxies, 1):
        lines.append(f"{i}. {p}")
    await call.message.edit_text("\n".join(lines), reply_markup=back_menu())
    await call.answer()


@dp.callback_query(F.data == "menu_report")
async def cb_report(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.report_target)
    await call.message.edit_text(
        "Start Report\n\n"
        "Send target:\n"
        "- User profile: @username or user ID\n"
        "- Channel: https://t.me/xxx or https://t.me/+xxx\n"
        "- Group: same format\n\n"
        "Send /cancel to abort.",
        reply_markup=back_menu()
    )
    await call.answer()


@dp.message(Form.report_target)
async def process_target(message: types.Message, state: FSMContext):
    target = message.text.strip()
    uid = message.from_user.id
    udata = get_user_data(uid)
    accounts = udata.get("accounts", [])

    if not accounts:
        await state.clear()
        await message.answer("No accounts added. Add accounts first.", reply_markup=back_menu())
        return

    await state.update_data(target=target)
    target_kind, target_ident = detect_target_type(target)

    status_msg = await message.answer("Joining target / resolving... (Please wait)")

    resolved = False
    for account in accounts:
        phone = account["phone"]
        matched_session = None
        for f in os.listdir(SESSIONS_DIR):
            if phone in f and f.endswith(".session"):
                matched_session = os.path.join(SESSIONS_DIR, f)
                break
        if not matched_session:
            continue

        client = None
        try:
            client = make_client(matched_session)
            await asyncio.wait_for(client.connect(), timeout=CONNECTION_TIMEOUT)
            if not await client.is_user_authorized():
                await client.disconnect()
                continue

            peer = await resolve_peer(client, target)
            
            if peer is None:
                print(f"[{phone}] Not joined, trying to join...")
                try:
                    if target_kind == "private":
                        await client(ImportChatInviteRequest(target_ident))
                    elif target_kind == "public":
                        await client(JoinChannelRequest(target_ident))
                    await asyncio.sleep(2)
                    peer = await resolve_peer(client, target)
                except errors.FloodWaitError as e:
                    print(f"[{phone}] Join FloodWait {e.seconds}s")
                    await asyncio.sleep(e.seconds + 3)
                    try:
                        if target_kind == "private":
                            await client(ImportChatInviteRequest(target_ident))
                        elif target_kind == "public":
                            await client(JoinChannelRequest(target_ident))
                        await asyncio.sleep(2)
                        peer = await resolve_peer(client, target)
                    except Exception as e2:
                        print(f"[{phone}] Join failed: {e2}")
                except Exception as e:
                    print(f"[{phone}] Join failed: {e}")

            if peer is None:
                print(f"[{phone}] could not resolve target")
                await client.disconnect()
                continue
                
            await client.disconnect()
            
            reasons = [
                ("Spam", "spam"),
                ("Violence", "violence"),
                ("Child Abuse", "child_abuse"),
                ("Illegal Drugs", "illegal_drugs"),
                ("Personal Details", "personal_details"),
                ("Pornography", "pornography"),
                ("Copyright", "copyright"),
                ("Fake/Scam", "fake"),
                ("Other", "other")
            ]
            
            buttons = []
            for name, val in reasons:
                buttons.append([InlineKeyboardButton(text=name, callback_data=f"rep_reason_{val}", style="primary")])
            buttons.append([InlineKeyboardButton(text="Back to Menu", callback_data="menu_main", style="danger")])
            
            await state.set_state(Form.report_reason)
            await status_msg.edit_text(
                f"Successfully Joined/Resolved Target: {target}\n\nSelect report reason:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
            )
            resolved = True
            break
        except Exception as e:
            print(f"[{phone}] resolve error: {type(e).__name__}: {e}")
            if client:
                try: await client.disconnect()
                except Exception: pass

    if not resolved:
        await state.clear()
        await status_msg.edit_text(
            "Could not join or resolve target.\n\n"
            "Possible reasons:\n"
            "- User not found / username does not exist\n"
            "- Invite link expired or invalid\n"
            "- Account joined too many channels\n"
            "- Account is banned from the target\n"
            "- Network issue\n\n"
            "Check terminal logs.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data.startswith("rep_reason_"))
async def cb_report_reason(call: CallbackQuery, state: FSMContext):
    reason_val = call.data.replace("rep_reason_", "")
    await state.update_data(reason=reason_val)
    await state.set_state(Form.report_text)
    await call.message.edit_text(
        f"Selected reason: {reason_val.replace('_', ' ').title()}\n\n"
        f"Send the report explanation message now (or send /skip to use default):\n"
        f"Send /cancel to abort."
    )
    await call.answer()


@dp.message(Form.report_text)
async def process_report_text(message: types.Message, state: FSMContext):
    text = message.text.strip()
    if text == "/skip":
        text = "Violation of terms"
    
    await state.update_data(message_text=text)
    await state.set_state(Form.report_proxy_mode)
    
    await message.answer(
        "Choose proxy mode:",
        reply_markup=proxy_mode_menu()
    )


@dp.callback_query(F.data == "proxy_mode_with")
async def cb_proxy_with(call: CallbackQuery, state: FSMContext):
    uid = call.from_user.id
    udata = get_user_data(uid)
    if not udata.get("proxies"):
        await call.message.edit_text("No proxies added. Add proxies first.", reply_markup=back_menu())
        await call.answer()
        return
    await state.update_data(proxy_mode="with")
    await state.set_state(Form.report_count)
    await call.message.edit_text(
        "Proxy mode: WITH PROXY\n\nSend report count (example: 12, 100, 1000, 10000).\n\nSend /cancel to abort."
    )
    await call.answer()


@dp.callback_query(F.data == "proxy_mode_without")
async def cb_proxy_without(call: CallbackQuery, state: FSMContext):
    await state.update_data(proxy_mode="without")
    await state.set_state(Form.report_count)
    await call.message.edit_text(
        "Proxy mode: WITHOUT PROXY\n\nSend report count (example: 12, 100, 1000, 10000).\n\nSend /cancel to abort."
    )
    await call.answer()


@dp.message(Form.report_count)
async def process_count(message: types.Message, state: FSMContext):
    text = message.text.strip()
    print(f"[DEBUG] Received count: {text}")
    
    if not text.isdigit():
        await message.answer("Send a number.")
        return
    count = int(text)
    if count < 1 or count > 100000:
        await message.answer("Count must be between 1 and 100000.")
        return

    data = await state.get_data()
    target = data.get("target")
    reason_val = data.get("reason", "spam")
    msg_text = data.get("message_text", "Violation of terms")
    proxy_mode = data.get("proxy_mode", "without")
    uid = message.from_user.id
    udata = get_user_data(uid)
    accounts = udata.get("accounts", [])
    proxies = udata.get("proxies", [])

    if not accounts:
        await state.clear()
        await message.answer("No accounts added. Add accounts first.", reply_markup=back_menu())
        return

    target_kind, target_ident = detect_target_type(target)
    
    reason_map = {
        "spam": tl_types.InputReportReasonSpam(),
        "violence": tl_types.InputReportReasonViolence(),
        "child_abuse": tl_types.InputReportReasonChildAbuse(),
        "illegal_drugs": tl_types.InputReportReasonIllegalDrugs(),
        "personal_details": tl_types.InputReportReasonPersonalDetails(),
        "pornography": tl_types.InputReportReasonPornography(),
        "copyright": tl_types.InputReportReasonCopyright(),
        "fake": tl_types.InputReportReasonFake(),
        "other": tl_types.InputReportReasonOther()
    }
    reason_obj = reason_map.get(reason_val, tl_types.InputReportReasonSpam())

    await state.clear()
    status_msg = await message.answer(
        f"Starting report session...\n"
        f"Target: {target}\n"
        f"Count: {count}\n"
        f"Proxy mode: {proxy_mode}\n\n"
        f"Please wait."
    )

    joined_count = 0
    flood_waits = 0
    reports_sent = 0
    reports_failed = 0

    def proxy_for_index(idx):
        if proxy_mode != "with" or not proxies:
            return None
        return proxies[(idx // 3) % len(proxies)]

    per_account = max(1, count // len(accounts))
    remaining = count

    for acc_idx, account in enumerate(accounts):
        phone = account["phone"]
        
        live_text = (
            f"Report Progress Live\n"
            f"----------------------\n"
            f"Account {acc_idx + 1}/{len(accounts)}: {phone}\n"
            f"Target: {target}\n"
            f"Progress: {reports_sent}/{count} sent\n"
            f"Failed: {reports_failed} | FloodWait: {flood_waits}\n"
            f"Connecting..."
        )
        try:
            await status_msg.edit_text(live_text)
        except Exception:
            pass

        matched_session = None
        for f in os.listdir(SESSIONS_DIR):
            if phone in f and f.endswith(".session"):
                matched_session = os.path.join(SESSIONS_DIR, f)
                break
        if not matched_session:
            print(f"[{phone}] session file not found")
            continue

        proxy = proxy_for_index(acc_idx)
        if proxy:
            account["proxy"] = proxy

        client = None
        try:
            client = make_client(matched_session, proxy=proxy)
            await asyncio.wait_for(client.connect(), timeout=CONNECTION_TIMEOUT)
            if not await client.is_user_authorized():
                print(f"[{phone}] account not authorized")
                await client.disconnect()
                continue

            peer = await resolve_peer(client, target)

            if peer is None:
                print(f"[{phone}] Not joined yet, joining for report...")
                try:
                    if target_kind == "private":
                        await client(ImportChatInviteRequest(target_ident))
                    elif target_kind == "public":
                        await client(JoinChannelRequest(target_ident))
                    joined_count += 1
                    await asyncio.sleep(2)
                    peer = await resolve_peer(client, target)
                except errors.FloodWaitError as e:
                    flood_waits += 1
                    print(f"[{phone}] Join FloodWait {e.seconds}s")
                    await asyncio.sleep(e.seconds + 3)
                    try:
                        if target_kind == "private":
                            await client(ImportChatInviteRequest(target_ident))
                        elif target_kind == "public":
                            await client(JoinChannelRequest(target_ident))
                        joined_count += 1
                        await asyncio.sleep(2)
                        peer = await resolve_peer(client, target)
                    except Exception as e2:
                        print(f"[{phone}] Join retry error: {e2}")
                except Exception as e2:
                    print(f"[{phone}] Join error: {e2}")

            if peer is None:
                print(f"[{phone}] could not resolve target even after join, skipping")
                await client.disconnect()
                continue

            this_acc_count = min(per_account, remaining)
            if acc_idx == len(accounts) - 1:
                this_acc_count = remaining

            for r_i in range(this_acc_count):
                if remaining <= 0:
                    break
                
                live_text = (
                    f"Report Progress Live\n"
                    f"----------------------\n"
                    f"Account {acc_idx + 1}/{len(accounts)}: {phone}\n"
                    f"Target: {target}\n"
                    f"Progress: {reports_sent}/{count} sent\n"
                    f"Failed: {reports_failed} | FloodWait: {flood_waits}\n"
                    f"Current Account Progress: {r_i + 1}/{this_acc_count}"
                )
                try:
                    await status_msg.edit_text(live_text)
                except Exception:
                    pass

                try:
                    await client(ReportPeerRequest(
                        peer=peer,
                        reason=reason_obj,
                        message=msg_text
                    ))
                    
                    reports_sent += 1
                    remaining -= 1
                    print(f"[{phone}] report sent successfully ({reports_sent}/{count})")
                    await asyncio.sleep(random.uniform(1.5, 3.5))
                except errors.FloodWaitError as e:
                    flood_waits += 1
                    print(f"[{phone}] Report FloodWait: {e.seconds}s")
                    
                    wait_text = (
                        f"Report Progress Live\n"
                        f"----------------------\n"
                        f"Account {acc_idx + 1}/{len(accounts)}: {phone}\n"
                        f"Target: {target}\n"
                        f"Progress: {reports_sent}/{count} sent\n"
                        f"Failed: {reports_failed} | FloodWait: {flood_waits}\n"
                        f"FloodWait triggered! Sleeping for {e.seconds} seconds..."
                    )
                    try:
                        await status_msg.edit_text(wait_text)
                    except Exception:
                        pass
                        
                    await asyncio.sleep(e.seconds + 5)
                    break
                except Exception as e:
                    print(f"[{phone}] report error: {type(e).__name__}: {e}")
                    reports_failed += 1
                    break

            await client.disconnect()
            if remaining <= 0:
                break
        except Exception as e:
            print(f"[{phone}] client error: {type(e).__name__}: {e}")
            if client:
                try: await client.disconnect()
                except Exception: pass
            continue

    udata["accounts"] = accounts
    udata["stats"]["total_reports"] += reports_sent
    udata["stats"]["total_joins"] += joined_count
    save_user_data(uid, udata)

    summary = (
        "Report Session Completed\n\n"
        f"Target: {target}\n"
        f"Proxy mode: {proxy_mode}\n"
        f"Requested count: {count}\n"
        f"Accounts used: {len(accounts)}\n"
        f"Groups/channels joined: {joined_count}\n"
        f"FloodWait handled: {flood_waits}\n"
        f"Reports sent: {reports_sent}\n"
        f"Reports failed: {reports_failed}"
    )
    await status_msg.edit_text(summary, reply_markup=back_menu())

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"User {uid} completed a report session.\n"
                f"Target: {target}\n"
                f"Requested: {count}\n"
                f"Sent: {reports_sent}\n"
                f"Failed: {reports_failed}\n"
                f"Joins: {joined_count}\n"
                f"FloodWaits: {flood_waits}"
            )
        except Exception:
            pass


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Cancelled.", reply_markup=back_menu())


@dp.message(Command("admin"))
async def cmd_admin(message: types.Message):
    uid = message.from_user.id
    if uid not in ADMIN_IDS:
        await message.answer("Not authorized.")
        return
    data = load_json(USERS_FILE)
    total_users = len(data)
    total_accounts = sum(len(u.get("accounts", [])) for u in data.values())
    total_proxies = sum(len(u.get("proxies", [])) for u in data.values())
    total_reports = sum(u.get("stats", {}).get("total_reports", 0) for u in data.values())
    total_joins = sum(u.get("stats", {}).get("total_joins", 0) for u in data.values())
    text = (
        "Admin Panel\n\n"
        f"Total users: {total_users}\n"
        f"Total accounts: {total_accounts}\n"
        f"Total proxies: {total_proxies}\n"
        f"Total reports: {total_reports}\n"
        f"Total joins: {total_joins}\n"
    )
    await message.answer(text)
    
    buttons = []
    for u_id, u_data in data.items():
        status = "✅" if u_data.get("approved") else "❌"
        buttons.append([InlineKeyboardButton(text=f"{status} User {u_id}", callback_data=f"toggle_{u_id}")])
        
    if buttons:
        await message.answer(
            "User Management (Click to toggle Approve/Disapprove):",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons[:90]) 
        )


@dp.callback_query(F.data.startswith("toggle_"))
async def cb_toggle_user(call: CallbackQuery):
    uid = call.data.split("_")[1]
    data = load_json(USERS_FILE)
    if uid in data:
        new_status = not data[uid].get("approved", False)
        data[uid]["approved"] = new_status
        save_json(USERS_FILE, data)
        
        status_str = "Approved" if new_status else "Disapproved"
        await call.answer(f"User {uid} is now {status_str}")
        
        buttons = []
        for u_id, u_data in data.items():
            status = "✅" if u_data.get("approved") else "❌"
            buttons.append([InlineKeyboardButton(text=f"{status} User {u_id}", callback_data=f"toggle_{u_id}")])
        
        try:
            await call.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons[:90]))
        except Exception:
            pass
            
        try:
            if new_status:
                await bot.send_message(int(uid), "Your account has been approved! Send /start to begin.")
            else:
                await bot.send_message(int(uid), "Your access has been revoked by the Admin.")
        except Exception:
            pass


async def main():
    asyncio.create_task(proxy_watcher())
    print("Bot starting...")
    print(f"Using API_ID: {API_ID}")
    print(f"Proxy watcher interval: {PROXY_WATCH_INTERVAL}s")
    print(f"Debug proxy mode: {DEBUG_PROXY}")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
