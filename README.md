<div align="center">

# 🤖 Zero — AI Discord Server Architect

**Describe a theme. Get a full Discord server.**

Zero designs categories, channels and roles with AI, lets you preview and change them in plain words, then builds the server with one click.

[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.3%2B-5865F2?logo=discord&logoColor=white)](https://discordpy.readthedocs.io/)
[![MongoDB](https://img.shields.io/badge/database-MongoDB-47A248?logo=mongodb&logoColor=white)](https://www.mongodb.com/)
[![License](https://img.shields.io/badge/license-MIT-green)](#license)

</div>

---

## ✨ What Zero does

- 🎨 **Designs a whole server** from one sentence. Four styles: Architect, Minimal, Aesthetic, Pro.
- 👀 **Previews** the full channel tree and roles before anything is created.
- ✏️ **Changes in words** — `add a music channel to Events` — and shows a diff.
- 🔨 **Builds with one click**, after asking: keep the old structure, or replace everything.
- 💾 **Saves a backup** before every destructive step.
- ⏪ **Undo, restore, export, import** — your blueprint is never lost.
- 🔒 **Private owner channel** `#zero-control`, never deleted.
- 🤝 **Bot setup** — `Zero, I added MEE6` and Zero makes the channels for it.

---

## 🎮 Commands

Prefix: `$` (or `zero `). Only the owner or authorized users can run builder commands.

| Command | What it does |
|---|---|
| `$help` · `$ping` | Help and latency. |
| `$design [theme] [style]` | Creates and saves a blueprint. |
| `$preview` | Shows the saved blueprint. |
| `$modify <request>` | AI change with a diff. |
| `$build` | Asks keep-or-replace, then builds. |
| `$export` · `$import` | Blueprint as a JSON file. |
| `$undo` · `$backup` · `$restore` | Backup and restore. |
| `$wipe` | Saves a backup, then wipes channels, categories and roles. Keeps `#zero-control`. |
| `$setup <bot>` | Creates channels for a bot. |
| `$authorize` · `$deauthorize` · `$authorized` | Access control. |
| `$bots` | Lists integrated bots. |

Buttons on the design, preview and modify messages do the same flow without typing.

---

## 🛠️ Setup

### 1. Discord application
1. Create an app at <https://discord.com/developers/applications>.
2. Bot tab: copy the token. Turn on **Message Content Intent**.
3. Make the bot **public**.
4. Invite it with only the permissions it uses:
   ```
   https://discord.com/oauth2/authorize?client_id=<APP_ID>&permissions=268553232&scope=bot
   ```
   That number means: View Channels, Send Messages, Manage Channels, Embed Links, Attach Files, Read Message History, Manage Roles. Administrator is not needed.

### 2. Environment variables
Set these in your hosting panel. Never commit them.

| Variable | Required | What it is |
|---|---|---|
| `DISCORD_TOKEN` | yes | Bot token. |
| `MONGO_URI` | yes (to save) | MongoDB connection string. |
| `PORT` | no | Health server port (default 5001). |
| AI provider keys | at least one | Used for design and modify. |

Without a database the bot starts, but nothing is saved.

### 3. Run locally
```bash
cd discord-bot
pip install -r requirements.txt
python main.py
```

### 4. Deploy on Render
`render.yaml` is ready: worker, `pip install -r discord-bot/requirements.txt`, start `cd discord-bot && python main.py`. Set the variables above in the Render dashboard.

---

## 📁 Project layout

```
discord-bot/
  main.py                  entry point, prefix, error handling, health server
  db.py                    database layer
  zero_revolver.py          AI provider setup
  conversation_manager.py   multi-step chats
  cogs/general.py           $ping, $help
  cogs/server_architect.py  design, preview, modify, build, wipe, backup, restore, undo, export, import
  cogs/bot_integrator.py    $setup and "Zero, I added X"
  cogs/admin.py             authorization commands
```

---

## 🔒 Secrets

- Keep all tokens and keys in environment variables. `.env` is gitignored.
- Zero never prints or logs secrets.
- The AI provider list and model names are kept internal on purpose.

---

## ⚠️ Notes

- Zero needs **Manage Channels** and **Manage Roles**. It works without Administrator.
- Put Zero's role near the top of the role list, or it cannot assign the roles it creates.
- Security and anti-nuke bots sometimes treat a bot that creates many channels and roles as a raid. Whitelist Zero, or it can be kicked.
- Test on a spare server first. Replace mode and `$wipe` delete content.
- Reviewers and automated tests invite the bot without permissions. `$help` and `$ping` still work; builder commands show a clear permission error.

---

## 📄 License

Not specified yet.