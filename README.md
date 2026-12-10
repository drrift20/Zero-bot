# Zero — AI Discord Server Architect

Zero is a Discord bot that designs a whole server with AI, then builds it for you.
You describe a theme. Zero returns a blueprint of categories, channels and roles.
You can preview it, change it, and apply it. Every destructive step saves a backup first.

- One prefix: `$` (`zero ` still works)
- No slash commands. The blueprint flow uses buttons instead.
- Data is stored in MongoDB, so a restart does not lose your blueprint or backups.

---

## Features

### 1. AI blueprint design
`$design Gaming` or `$design Anime Aesthetic`

- Four styles: **Architect** (rich, default), **Minimal** (lean), **Aesthetic** (emoji heavy), **Pro** (no emoji, business names).
- Zero always adds an Info/Rules category and a Bot-Commands category.
- The result is saved as a draft, so you can close Discord and come back later.
- `$design` with no theme asks you a question in chat. Reply with the theme only.

### 2. Buttons for the whole flow
The design embed, the preview and the modify result carry three buttons:

| Button | What it does |
|---|---|
| 📐 Preview | Shows the full channel tree and the role list. |
| ✏️ Modify | Opens a small form. Type the change in words. |
| 🔨 Build | Opens the build question (see below). |

Only the person who ran the command can use the buttons.

### 3. AI modify with a diff
`$modify add a music-bot-commands channel to Events`

Zero sends the current blueprint and your request to the AI, keeps everything else the same, and shows what changed (`+` added, `-` removed, `~` changed).

### 4. Build asks first
`$build` never guesses. It shows the preview and asks:

| Button | Result |
|---|---|
| ➕ Keep Old & Add New | Adds only missing channels and roles. Existing names are skipped. An existing category is reused, never duplicated. |
| 🔁 Replace Everything | Saves a full backup, deletes every channel, category and role, then builds the blueprint. |
| ❌ Cancel | Nothing changes. |

In replace mode the private `#zero-control` channel and its category are kept, and the progress plus the final report are posted there. A bot role and `@everyone` are never deleted.

### 5. Private owner channel
When Zero joins a server it creates `#zero-control`:

- Only the server owner can see it.
- The first message mentions the owner and holds the command list.
- Zero never deletes it, not even during `$wipe` or a replace build.
- `$authorize @member` lets a member see it and talk there. `$deauthorize` hides it again.
- Authorized users and roles can also run the owner-level builder commands.

### 6. Backup, undo and restore
- A backup is saved automatically before a replace build and before `$wipe`.
- `$backup [name]` saves one on demand.
- `$undo` puts back the newest backup and asks for confirmation.
- `$restore` lists the 5 newest backups and recreates one.
- Restore is non-destructive: it recreates missing channels and roles and skips names that already exist.
- Each server keeps at most 5 auto backups and 5 manual backups. The oldest are pruned.

### 7. Export and import
- `$export` sends the blueprint as a `.json` file.
- `$import` with a `.json` file attached loads it as the current blueprint.

### 8. Bot integrator
- `$setup MEE6` creates a dedicated channel (or two) for a bot.
- Zero also reacts to natural language: `Zero, I added MEE6`.
- `$bots` lists the bots Zero has set up in the server.

### 9. AI provider fallback
Zero uses REVOLVER-SYSTEM. It tries providers in order and switches on error:

1. OpenRouter (`OPENROUTER_KEY`)
2. Gemini (`GEMINI_KEY_1`, `GEMINI_KEY_2`)
3. Groq (`GROQ_KEY`)

If one provider is down, rate limited, or has no quota, the next one answers.

---

## Commands

### Utility — everyone
| Command | What it does |
|---|---|
| `$ping` | Shows the bot latency. |
| `$help` | Shows all commands. |

### Server builder — owner or authorized user
| Command | What it does |
|---|---|
| `$design [theme] [style]` | Creates and saves a blueprint. |
| `$create a server` | Old alias for `$design`. |
| `$preview` | Shows the saved blueprint. |
| `$modify <request>` | AI change with a diff. |
| `$build` | Asks keep-or-replace, then builds. |
| `$export` | Downloads the blueprint as JSON. |
| `$import` | Loads a blueprint from an attached JSON file. |
| `$undo` | Restores the newest backup. |

### Destructive — owner only
| Command | What it does |
|---|---|
| `$wipe` | Saves a backup, then deletes all channels, categories and roles. Keeps `#zero-control`. |
| `$restore` | Recreates a saved backup. |

### Backup — owner or authorized user
| Command | What it does |
|---|---|
| `$backup [name]` | Saves a snapshot of the current structure. |

### Bots — Manage Channels permission
| Command | What it does |
|---|---|
| `$setup <bot>` | Creates channels for that bot. |

### Authorization — owner only
| Command | What it does |
|---|---|
| `$authorize @user` / `@role` | Grants access. |
| `$deauthorize @user` / `@role` | Removes access. |
| `$authorized` | Lists authorized users and roles. |
| `$bots` | Lists integrated bots. |

---

## Setup

### 1. Discord application
1. Create an application at <https://discord.com/developers/applications>.
2. Bot tab: copy the token. Turn on **Message Content Intent**.
3. Invite the bot with only the permissions it uses:
   `https://discord.com/oauth2/authorize?client_id=<APP_ID>&permissions=268553232&scope=bot`

   That number means: View Channels, Send Messages, Manage Channels, Embed Links, Attach Files, Read Message History, Manage Roles. Administrator is not needed.

### 2. Environment variables
| Name | Needed | What it is |
|---|---|---|
| `DISCORD_TOKEN` | yes | Bot token. |
| `MONGO_URI` | yes for saving | MongoDB Atlas connection string. |
| `GROQ_KEY` | one AI key | Groq API key. |
| `GEMINI_KEY_1`, `GEMINI_KEY_2` | optional | Google Gemini keys. |
| `OPENROUTER_KEY` | optional | OpenRouter key. |
| `PORT` | optional | Port for the health web server (default 5001). |

Without `MONGO_URI` the bot starts, but nothing is saved and only the owner can run commands that read the database.

### 3. Run locally
```bash
cd discord-bot
pip install -r requirements.txt
export DISCORD_TOKEN="..." MONGO_URI="..." GROQ_KEY="..."
python main.py
```

### 4. Deploy on Render
`render.yaml` is ready:

- Type: worker
- Build: `pip install -r discord-bot/requirements.txt`
- Start: `cd discord-bot && python main.py`

The worker also starts a small Flask server on `PORT` with `/` and `/health`. On Render, set the bot as a Web Service if you want the health URL, or keep the worker and skip the health check.

---

## Project layout

```
discord-bot/
  main.py                  entry point, prefix, error handling, Flask health server
  db.py                    MongoDB layer (guild configs, backups, custom bots)
  zero_revolver.py         AI provider setup (OpenRouter, Gemini, Groq)
  conversation_manager.py  in-memory multi-step chats (design theme, Yua ask)
  cogs/general.py          $ping, $help, help embed
  cogs/server_architect.py design, preview, modify, build, wipe, backup, restore, undo, export, import, #zero-control
  cogs/bot_integrator.py   $setup and "Zero, I added X"
  cogs/admin.py            $authorize, $deauthorize, $authorized, $bots
```

MongoDB collections: `guild_configs`, `server_backups`, `custom_bots`.

---

## Notes

- The bot needs **Manage Channels** and **Manage Roles**. It works without Administrator.
- Zero can only create a role below its own highest role. Put Zero's role near the top of the role list.
- A build can be retried safely. A failed build keeps the blueprint so you can run `$build` again.
- Security and anti-nuke bots sometimes treat a bot that creates many channels and roles as a raid. Whitelist Zero, or it can be kicked.
- Test on a spare server first. Replace mode and `$wipe` delete content.
