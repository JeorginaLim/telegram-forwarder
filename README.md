# Telegram Forwarder

Standalone Python 3.10+ project with no package dependencies.

## Setup

Create a bot with @BotFather and get your numeric Telegram user ID. In PowerShell 7, open this project directory and run:

```powershell
$env:TELEGRAM_OWNER_ID = 'YOUR_NUMERIC_ID'
$env:TELEGRAM_BOT_TOKEN = Read-Host 'Bot token' -MaskInput
python bot.py
```

Run one process per token. To run alongside another Telegram bot project, use a separate token. The default SQLite database is data/bot.sqlite3 inside this project. Set TELEGRAM_BOT_DB to use another database path.

## Choose destinations and schedule a message

1. Open the bot privately and send /start to open the menu. Tap **Invite bot** to add it to any group where you have permission to add bots. If the group restricts this, ask a group admin to use the link and allow the bot to send messages.
2. Return to the private chat and tap **Select group** once per destination. Telegram lists eligible groups the bot has joined. If the picker is unavailable, send /register@YourBotUsername alias in the group.
3. Send or forward a message to the bot. To reopen a checklist for an earlier message, reply to it with /compose.
4. Tick groups individually or tap **All groups**. To reuse the selection, tap **Save folder** and type a folder name. Tap a folder to load its saved checklist. Saving under the same name updates the folder.
5. Choose **Start now** or **Set start time**. Enter Manila time in YYYY-MM-DD HH:MM format when prompted. Choose **Once**, **Every 5 min**, **Every 15 min**, **Hourly**, **Daily**, or **Weekly**, then tap **Confirm delivery**.
6. Tap **Schedules** to see upcoming deliveries and use /cancel ID to cancel one. Tap **Discard draft** to close an unconfirmed delivery.

The first delivery uses the chosen start time. Recurring deliveries repeat from that time. The **All groups** option uses the registered groups at each run. Individual and folder selections are saved as the selected group IDs at confirmation. Keep the bot running for scheduled deliveries. On restart, missed recurring deliveries are coalesced into one run. Unconfirmed drafts reset when the process restarts.
