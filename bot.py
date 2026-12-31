import os
import json
import asyncio
import logging
from pathlib import Path
from typing import Final
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)

# Load environment variables from a local .env file (never commit .env)
load_dotenv()

# Logging Setup
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)

# --- CONFIGURATION & CONSTANTS ---
TOKEN: Final[str] = os.getenv("TELEGRAM_BOT_TOKEN", "")
BOT_USERNAME: Final[str] = os.getenv("BOT_USERNAME", "your_bot_username").lstrip("@")

_raw_chat_ids = os.getenv("ALLOWED_CHAT_IDS", "")
ALLOWED_CHAT_IDS: list[int] = [
    int(cid.strip()) for cid in _raw_chat_ids.split(",") if cid.strip()
]

DATA_FILE = Path(os.getenv("DATA_FILE", "bot_data.json"))

AVAILABLE_SPORTS = ["Pokemon Unite", "Overcooked", "Basketball", "Tennis", "Badminton", "Futsal", "Pickleball"]
AVAILABLE_HOUSES = ["Padang", "Istana", "Raffles", "Tamesek", "Esplanade"]

# State Machine Constants
(
    STATE_DORMANT,
    STATE_MAIN_MENU,
    STATE_CREATE_SPORT,
    STATE_CREATE_HOUSE,
    STATE_CREATE_NAME,
    STATE_LFT_SPORT,
    STATE_LFT_HOUSE,
    STATE_MANAGE_MENU,
    STATE_ADD_MEMBER,
    STATE_FIND_MEMBER_SELECT,
    STATE_REMOVE_MEMBER,
    STATE_VIEW_ALL_SPORT,
    STATE_VIEW_ALL_HOUSE
) = range(13)

# Global Session Memory (Bypasses context.user_data thread isolation)
USER_SESSIONS = {}

# Persistent DB structure
db = {
    "teams": [],       # [{ "team_name": str, "sport": str, "house": str, "owner": str, "members": [str] }]
    "lft_requests": [] # [{ "sport": str, "house": str, "username": str }]
}

# --- DATABASE STORAGE HELPERS ---
def load_data():
    global db
    if DATA_FILE.exists():
        try:
            with open(DATA_FILE, "r") as f:
                db = json.load(f)
        except Exception as e:
            logging.error(f"Error loading JSON data: {e}")

def save_data():
    try:
        with open(DATA_FILE, "w") as f:
            json.dump(db, f, indent=4)
    except Exception as e:
        logging.error(f"Error saving JSON data: {e}")

load_data()

# --- MESSAGE CLEANUP & TIMEOUT ENGINE ---
def get_user_session(update_or_context, user_id: int = None):
    """
    Guarantees session state stays identical between button clicks
    and text messages across group topics/threads.
    """
    if user_id is None:
        if isinstance(update_or_context, Update):
            # Extract user ID reliably from any Update type (Message or Callback)
            if update_or_context.effective_user:
                user_id = update_or_context.effective_user.id
            elif update_or_context.callback_query:
                user_id = update_or_context.callback_query.from_user.id

    # Fallback default if user_id still can't be resolved
    if user_id is None:
        user_id = 0

    if user_id not in USER_SESSIONS:
        USER_SESSIONS[user_id] = {
            "state": STATE_DORMANT,
            "messages": [],
            "temp_data": {},
            "timeout_task": None
        }
    return USER_SESSIONS[user_id]


async def track_msg(update_or_msg, context, user_id: int = None):
    if isinstance(update_or_msg, Update):
        session = get_user_session(update_or_msg)
        msg = update_or_msg.message or (
            update_or_msg.callback_query.message if update_or_msg.callback_query else None
        )
    else:
        if user_id is None:
            return  # never guess from chat_id
        session = get_user_session(context, user_id=user_id)
        msg = update_or_msg
    if msg is not None:
        session["messages"].append(msg.message_id)

async def reset_timeout_timer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Resets the 3-minute idle timer."""
    session = get_user_session(update)
    if session["timeout_task"]:
        session["timeout_task"].cancel()

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    user_handle = f"@{update.effective_user.username}" if update.effective_user.username else update.effective_user.first_name

    session["timeout_task"] = asyncio.create_task(inactivity_timeout(chat_id, user_id, user_handle, context))

async def inactivity_timeout(chat_id: int, user_id: int, user_handle: str, context: ContextTypes.DEFAULT_TYPE):
    try:
        await asyncio.sleep(180) # 3 Minutes sleep timer
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=f"{user_handle} the bot has not received a message in 3 minutes and it will be reset. If you would like to use the bot again, please use /start @{BOT_USERNAME} ."
        )
        await asyncio.sleep(3)
        await context.bot.delete_message(chat_id=chat_id, message_id=msg.message_id)
        await execute_cleanup(chat_id, user_id, context)
    except asyncio.CancelledError:
        pass

async def execute_cleanup(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE):
    # Delete past session messages and resets bot state to dormant.
    session = get_user_session(context, user_id=user_id)

    if session["timeout_task"]:
        session["timeout_task"].cancel()
        session["timeout_task"] = None

    for msg_id in session["messages"]:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=msg_id)
        except Exception:
            pass

    session["messages"] = []
    session["temp_data"] = {}
    session["state"] = STATE_DORMANT

# --- SECURITY GATEKEEPER ---
async def is_authorized(update: Update) -> bool:
    chat_id = update.effective_chat.id
    user = update.effective_user
    if chat_id not in ALLOWED_CHAT_IDS:
        username = f"@{user.username}" if user.username else "No Username"
        full_name = user.full_name or "Unknown Name"

        logging.warning(
            f"🚫 UNAUTHORIZED ACCESS ATTEMPT | "
            f"Chat ID: {chat_id} | "
            f"User ID: {user.id} | "
            f"User: {full_name} ({username})"
        )
        if update.message:
            await update.message.reply_text("Sorry, I am not authorized to chat outside my intended group")
        return False
    return True

# --- COMMAND HANDLERS ---
async def start_or_help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_authorized(update):
        return

    text = update.message.text if update.message else ""

    if not text.startswith('/'):
        return

    if update.message.chat.type in ["group", "supergroup"]:
        if BOT_USERNAME.lower() not in text.lower():
            return

    await track_msg(update, context)
    await reset_timeout_timer(update, context)

    session = get_user_session(update)
    session["state"] = STATE_MAIN_MENU

    keyboard = [
        [InlineKeyboardButton("1️⃣ Create your Team", callback_data="opt_1")],
        [InlineKeyboardButton("2️⃣ Put up a Looking for Team Request", callback_data="opt_2")],
        [InlineKeyboardButton("3️⃣ Manage your Team (For Team Leaders)", callback_data="opt_3")],
        [InlineKeyboardButton("4️⃣ View Teams & LFT Requests", callback_data="opt_4")]
    ]

    msg = await update.message.reply_text("Olympics bot started, how can I help you?", reply_markup=InlineKeyboardMarkup(keyboard))
    await track_msg(msg, context)

async def reset_or_end_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_authorized(update):
        return

    user_id = update.effective_user.id
    await reset_timeout_timer(update, context)
    msg = await update.message.reply_text("Reset initiated, will delete all past messages in 1 minute")

    await asyncio.sleep(60)
    try:
        await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=msg.message_id)
    except Exception:
        pass

    await execute_cleanup(update.effective_chat.id, user_id, context)

# --- CALLBACK QUERY HANDLER (BUTTONS) ---
async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await reset_timeout_timer(update, context)

    session = get_user_session(update)
    data = query.data
    user_handle = query.from_user.username or query.from_user.first_name
    user_id = query.from_user.id

    if data == "opt_1":
        session["state"] = STATE_CREATE_SPORT
        keyboard = [[InlineKeyboardButton(s, callback_data=f"c_sport_{s}")] for s in AVAILABLE_SPORTS]
        msg = await query.edit_message_text("Select the sport you would like to form a team for, doing so will grant you the role of Team Leader.\nPlease note you can only be the Team Leader for one team.", reply_markup=InlineKeyboardMarkup(keyboard))

    elif data == "opt_2":
        session["state"] = STATE_LFT_SPORT
        keyboard = [[InlineKeyboardButton(s, callback_data=f"lft_sport_{s}")] for s in AVAILABLE_SPORTS]
        msg = await query.edit_message_text("Select the sport you would like to play for:", reply_markup=InlineKeyboardMarkup(keyboard))

    elif data == "opt_3":
        user_team = next((t for t in db["teams"] if t["owner"].lower() == user_handle.lower()), None)
        if not user_team:
            msg = await query.edit_message_text("Sorry, only Team Leaders can access this option, please start the bot again and select another option.")
            await asyncio.sleep(3)
            await execute_cleanup(update.effective_chat.id, user_id, context)
            return

        session["state"] = STATE_MANAGE_MENU
        keyboard = [
            [InlineKeyboardButton("Adding Members", callback_data="m_add")],
            [InlineKeyboardButton("Finding a Member", callback_data="m_find")],
            [InlineKeyboardButton("View Team", callback_data="m_view")],
            [InlineKeyboardButton("Removing Members", callback_data="m_remove")]
        ]
        msg = await query.edit_message_text("Managing your team options:", reply_markup=InlineKeyboardMarkup(keyboard))

    elif data == "opt_4":
        session["state"] = STATE_VIEW_ALL_SPORT
        keyboard = [[InlineKeyboardButton(s, callback_data=f"v_sport_{s}")] for s in AVAILABLE_SPORTS]
        msg = await query.edit_message_text(
            "Select a sport to view registered teams and LFT requests:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    elif data.startswith("v_sport_"):
        session["temp_data"]["sport"] = data.replace("v_sport_", "")
        session["state"] = STATE_VIEW_ALL_HOUSE
        keyboard = [[InlineKeyboardButton(h, callback_data=f"v_house_{h}")] for h in AVAILABLE_HOUSES]
        msg = await query.edit_message_text(
            f"Sport selected: {session['temp_data']['sport']}\nSelect house:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    elif data.startswith("v_house_"):
        selected_sport = session["temp_data"]["sport"]
        selected_house = data.replace("v_house_", "")

        # 1. Gather Matching Teams
        matching_teams = [
            t for t in db["teams"]
            if t["sport"] == selected_sport and t["house"] == selected_house
        ]

        # 2. Gather Matching LFT Requests
        matching_lft = [
            r["username"] for r in db["lft_requests"]
            if r["sport"] == selected_sport and r["house"] == selected_house
        ]

        # Format output message
        lines = [f"🏆 *{selected_sport}* — *{selected_house} House*\n"]

        lines.append("👥 *Registered Teams:*")
        if matching_teams:
            for team in matching_teams:
                members_val = 1 + len(team["members"]) if team["members"] else "1"
                lines.append(f"• *{team['team_name']}* (Leader: @{team['owner'].lstrip('@')})")
                lines.append(f"  Number of Members: {members_val}")
        else:
            lines.append("  _No teams formed yet._")

        lines.append("\n🙋‍♂️ *Looking for Team (LFT):*")
        if matching_lft:
            for user in matching_lft:
                lines.append(f"• @{user.lstrip('@')}")
        else:
            lines.append("  _No players looking for a team._")

        full_text = "\n".join(lines)

        await query.edit_message_text(full_text, parse_mode="Markdown")
        print(f"{user_handle} viewed teams & LFT requests for {selected_sport} - {selected_house}")

        # Cleanup after 30 seconds
        await asyncio.sleep(30)
        await execute_cleanup(update.effective_chat.id, user_id, context)

    elif data.startswith("c_sport_"):
        session["temp_data"]["sport"] = data.replace("c_sport_", "")
        session["state"] = STATE_CREATE_HOUSE
        keyboard = [[InlineKeyboardButton(h, callback_data=f"c_house_{h}")] for h in AVAILABLE_HOUSES]
        msg = await query.edit_message_text("Select your house:", reply_markup=InlineKeyboardMarkup(keyboard))

    elif data.startswith("c_house_"):
        session["temp_data"]["house"] = data.replace("c_house_", "")
        session["state"] = STATE_CREATE_NAME
        print(f"state is now at {session['state']}")
        msg = await query.edit_message_text("Create a name for your team:")

    elif data.startswith("lft_sport_"):
        session["temp_data"]["sport"] = data.replace("lft_sport_", "")
        session["state"] = STATE_LFT_HOUSE
        keyboard = [[InlineKeyboardButton(h, callback_data=f"lft_house_{h}")] for h in AVAILABLE_HOUSES]
        msg = await query.edit_message_text("Select your house:", reply_markup=InlineKeyboardMarkup(keyboard))

    elif data.startswith("lft_house_"):
        sport = session["temp_data"]["sport"]
        house = data.replace("lft_house_", "")

        db["lft_requests"].append({
            "sport": sport,
            "house": house,
            "username": user_handle
        })
        save_data()

        msg = await query.edit_message_text(f"Looking for Team request has been put up for {sport} from {house}")
        await asyncio.sleep(2)
        await execute_cleanup(update.effective_chat.id, user_id, context)

    elif data == "m_add":
        session["state"] = STATE_ADD_MEMBER
        msg = await query.edit_message_text("Please key in the name of the person you would like to add to your team:")

    elif data == "m_find":
        user_team = next(t for t in db["teams"] if t["owner"].lower() == user_handle.lower())
        matches = [req["username"] for req in db["lft_requests"] if req["sport"] == user_team["sport"] and req["house"] == user_team["house"]]
        print(f"{user_handle} looking for teammates") # For logging
        if not matches:
            msg = await query.edit_message_text("Currently there are no staff looking for a Team from your Sport & House.")
            print(f"{user_handle}, tried to find teammates") # For logging
            await asyncio.sleep(5)
            await execute_cleanup(update.effective_chat.id, user_id, context)
            return

        session["state"] = STATE_FIND_MEMBER_SELECT
        match_list = "\n".join([f"- @{m}" for m in matches])
        msg = await query.edit_message_text(f"Please select from the list of people looking for a Team!\n\nAvailable:\n{match_list}\n\nPlease key in their exact telegram username (e.g. username) if you would like to add them to your team:")

    elif data == "m_view":
        user_team = next(t for t in db["teams"] if t["owner"].lower() == user_handle.lower())
        members_str = ", ".join(user_team["members"]) if user_team["members"] else "None"
        text = (
            f"📋 **Team Details**\n"
            f"Team Name: {user_team['team_name']}\n"
            f"Sport: {user_team['sport']}\n"
            f"House: {user_team['house']}\n"
            f"Members: {members_str}"
        )
        msg = await query.edit_message_text(text)
        print(f"{user_handle}, opened their team details.") # For logging
        await asyncio.sleep(15) # Sleep after 15 seconds then cleanup
        await execute_cleanup(update.effective_chat.id, user_id, context)

    elif data == "m_remove":
        session["state"] = STATE_REMOVE_MEMBER
        msg = await query.edit_message_text("Please key in the name/username of the person you want to remove:")

# --- TEXT INPUT STATE ENGINE ---
async def handle_text_inputs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    print(f"📥 INCOMING TEXT: '{update.message.text}' from Chat ID: {update.effective_chat.id}")

    if not await is_authorized(update):
        return

    session = get_user_session(update)
    print(f"Current State: {session['state']}")

    if session["state"] == STATE_DORMANT:
        return

    await track_msg(update, context)
    await reset_timeout_timer(update, context)

    raw_text = update.message.text.strip()
    clean_text = raw_text.replace(f"@{BOT_USERNAME}", "").replace(BOT_USERNAME, "").strip()
    text = clean_text if clean_text else raw_text

    user_handle = update.effective_user.username or update.effective_user.first_name
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id

    if session["state"] == STATE_CREATE_NAME:
        print("State is STATE_CREATE_NAME, message received") # For logging
        team_name = text
        sport = session["temp_data"]["sport"]
        house = session["temp_data"]["house"]

        db["teams"].append({
            "team_name": team_name,
            "sport": sport,
            "house": house,
            "owner": user_handle,
            "members": [user_handle]
        })
        save_data()
        msg = await update.message.reply_text(f"Creation has been completed, team {team_name} has been formed")
        print(f"{user_handle} has made a team called {team_name}") # For logging
        await track_msg(msg, context)
        await asyncio.sleep(5)
        await execute_cleanup(chat_id, user_id, context)

    elif session["state"] == STATE_ADD_MEMBER:
        # Add to user's team database
        user_team = next(t for t in db["teams"] if t["owner"].lower() == user_handle.lower())
        user_team["members"].append(text)
        save_data() # Saves into external file

        msg = await update.message.reply_text(f"Person {text} has been added to your team")
        print(f"{user_handle} has added member called {text}") # For logging
        await asyncio.sleep(5)
        await execute_cleanup(chat_id, user_id, context)

    elif session["state"] == STATE_FIND_MEMBER_SELECT:
        target_user = text.replace("@", "").strip()
        user_team = next(t for t in db["teams"] if t["owner"].lower() == user_handle.lower())
        req = next((r for r in db["lft_requests"] if r["username"].lower() == target_user.lower() and r["sport"] == user_team["sport"] and r["house"] == user_team["house"]), None)

        if req:
            db["lft_requests"].remove(req)
            print(f"{req} has been removed from the LFT database")
            user_team["members"].append(req["username"])
            save_data()
            await asyncio.sleep(5)
            await execute_cleanup(chat_id, user_id, context)
            await context.bot.send_message(chat_id=chat_id, text=f"@{req['username']} has joined {user_team['team_name']}")
        else:
            msg = await update.message.reply_text("Username not found in matching LFT list. Please try again.")
            await track_msg(msg, context)

    elif session["state"] == STATE_REMOVE_MEMBER:
        user_team = next(t for t in db["teams"] if t["owner"].lower() == user_handle.lower())
        target = text.replace("@", "").strip()
        matched_member = next((m for m in user_team["members"] if m.lower().replace("@", "") == target.lower()), None)
        if matched_member:
            user_team["members"].remove(matched_member)
            msg = await update.message.reply_text(f"Person {matched_member} has been removed from your team")
            print(f"{matched_member} has been removed from {user_team}")
            save_data()

        await asyncio.sleep(5)
        await execute_cleanup(chat_id, user_id, context)

# --- APPLICATION INITIALIZATION ---
if __name__ == '__main__':
    if not TOKEN:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN environment variable.")
    if not ALLOWED_CHAT_IDS:
        raise ValueError("Missing ALLOWED_CHAT_IDS environment variable.")

    print('Starting bot...')
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler('start', start_or_help_command))
    app.add_handler(CommandHandler('help', start_or_help_command))
    app.add_handler(CommandHandler('reset', reset_or_end_command))
    app.add_handler(CommandHandler('end', reset_or_end_command))

    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_inputs))

    print('Polling...')
    app.run_polling(poll_interval=1)
