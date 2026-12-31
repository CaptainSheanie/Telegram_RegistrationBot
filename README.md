# Event Team Registration Telegram Bot

Built between August and October 2026, this Python Telegram bot automated team registration, teammate matchmaking, roster management, and chat cleanup for an internal company event spanning seven sports and five houses totaling 3,000 staff. As developer and co-organizer, I designed, built, debugged, and deployed the bot.

## Features
- **Team Creation:** Assigns creators as Team Leaders (one team per leader) across selectable sports and houses via inline button menus.
- **Looking for Team (LFT):** Allows solo participants to post LFT requests by sport and house.
- **Team Management:** Enables Team Leaders to add members, match and recruit players from the LFT list, view rosters, and remove members.
- **Directory View:** Lets participants browse registered teams and open LFT requests by sport and house.
- **Access Control & Auto-Cleanup:** Restricts bot usage to allowlisted chat IDs, tracks per-user session state across group topics/threads, and clears bot/session messages after a 3-minute inactivity timeout or `/reset` / `/end` command.
- **Lightweight Persistence:** Stores team rosters and LFT requests locally in JSON format.

## Setup (Local)
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
