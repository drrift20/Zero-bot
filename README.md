<div align="center">

<img src="./zero-logo-v3.jpg" alt="Zero Logo" width="140" />

# Zero

**AI Discord Server Architect**

*Describe a theme. Preview the blueprint. Build a complete Discord server in one click.*

<p>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.11%2B-0d1117?style=for-the-badge&logo=python&logoColor=38bdf8" alt="Python 3.11+" /></a>
  <a href="https://discordpy.readthedocs.io/"><img src="https://img.shields.io/badge/discord.py-2.3%2B-0d1117?style=for-the-badge&logo=discord&logoColor=5865F2" alt="discord.py 2.3+" /></a>
  <a href="https://www.mongodb.com/"><img src="https://img.shields.io/badge/MongoDB-Atlas-0d1117?style=for-the-badge&logo=mongodb&logoColor=47A248" alt="MongoDB" /></a>
  <a href="https://render.com/"><img src="https://img.shields.io/badge/Deploy-Render-0d1117?style=for-the-badge&logo=render&logoColor=46E3B7" alt="Render" /></a>
</p>

[Features](#-features) · [Workflow](#-workflow) · [Commands](#-commands) · [Setup](#-setup) · [Architecture](#-architecture) · [Notes](#-notes)

</div>

---

## ✨ Features

Zero turns a single prompt into a structured Discord server—complete with categories, text/voice channels, topics, and roles—while keeping every destructive action reversible.

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🎨 AI Blueprint Designer</h3>
      Generate full server layouts from one sentence across four distinct styles:
      <code>Architect</code> (default), <code>Minimal</code>, <code>Aesthetic</code>, and <code>Pro</code>.
    </td>
    <td width="50%" valign="top">
      <h3>✏️ Natural-Language Edits</h3>
      Refine blueprints conversationally (e.g. <code>$modify add a music channel to Events</code>) and inspect a live diff before applying changes.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🔨 One-Click Safe Build</h3>
      Preview the full tree first, then click to build. Zero asks whether to <strong>keep &amp; merge</strong> existing channels or <strong>replace</strong> everything.
    </td>
    <td width="50%" valign="top">
      <h3>💾 Snapshots, Undo &amp; JSON</h3>
      Auto-backups run before every destructive step. Use <code>$backup</code>, <code>$restore</code>, <code>$undo</code>, <code>$export</code>, and <code>$import</code> anytime.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🤝 Smart Bot Integrator</h3>
      Run <code>$setup MEE6</code> or simply say <code>Zero, I added MEE6</code>—Zero automatically provisions tailored channels for it.
    </td>
    <td width="50%" valign="top">
      <h3>🔒 Protected Control &amp; Access</h3>
      Maintains a private <code>#zero-control</code> owner channel that survives wipes, with granular <code>$authorize</code> controls for trusted admins.
    </td>
  </tr>
</table>

---

## 🔄 Workflow

```text
  $design <theme> [style]       ──▶   AI generates & saves blueprint
             │
             ▼
         $preview               ──▶   Inspect categories, channels & roles
             │
             ▼
     $modify <request>          ──▶   Edit in plain English + review diff
             │
             ▼
          $build                ──▶   Auto-backup ──▶ Keep or Replace ──▶ Live Server
```

> [!TIP]
> Design, preview, and modify messages include **interactive Discord buttons**, so you can run the entire workflow without typing follow-up commands.

---

## 🎮 Commands

**Prefixes:** `$` (primary) or `zero ` (case-insensitive)

### 🏗️ Server Builder *(owner or authorized)*

| Command | Description |
| :--- | :--- |
| `$design <theme> [style]` | Generate and save a blueprint (`Architect`, `Minimal`, `Aesthetic`, `Pro`). |
| `$preview` | Display the currently saved blueprint tree and roles. |
| `$modify <request>` | Edit the saved blueprint with AI and show a diff. |
| `$build` | Prompt to keep or replace the current server, then build the blueprint. |
| `$export` | Download the saved blueprint as a `.json` file. |
| `$import` | Load a blueprint from an attached `.json` file. |
| `$create` | Legacy alias for `$design`. |

### 🗄️ Backup & Safety *(owner / authorized)*

| Command | Description |
| :--- | :--- |
| `$backup [name]` | Save a snapshot of the current server structure. |
| `$restore` | List saved backups and recreate one (non-destructive). |
| `$undo` | Revert to the previous structure from the latest backup. |
| `$wipe` | *(Owner only)* Auto-backup, then wipe channels, categories, and roles. Keeps `#zero-control`. |

### 🤖 Bot Integration & Access

| Command | Description |
| :--- | :--- |
| `$setup <bot>` | Create dedicated channels for a bot *(requires Manage Channels)*. |
| `Zero, I added <bot>` | Natural-language trigger (no prefix needed) to auto-provision bot channels. |
| `$bots` | List all bots Zero has integrated in the server. |
| `$authorize @user/@role` | *(Owner only)* Grant permission to run Zero builder commands. |
| `$deauthorize @user/@role` | *(Owner only)* Revoke builder command access. |
| `$authorized` | *(Owner only)* List authorized users and roles. |
| `$help` · `$ping` | Show the command reference and check bot latency. |

---

## 🛠️ Setup

### 1. Create the Discord Application

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and create a new application.
2. Under the **Bot** tab:
   - Copy the **Bot Token**.
   - Enable **Message Content Intent**.
   - Set the bot as **Public** (if inviting to multiple servers).
3. Invite the bot using only the permissions it actually needs (no `Administrator` required):

```text
https://discord.com/oauth2/authorize?client_id=<APP_ID>&permissions=268553232&scope=bot
```

> **Included permissions (`268553232`):** View Channels, Send Messages, Manage Channels, Embed Links, Attach Files, Read Message History, Manage Roles.

### 2. Configure Environment Variables

Set these in your `.env` file or hosting dashboard (never commit secrets):

| Variable | Required | Purpose |
| :--- | :---: | :--- |
| `DISCORD_TOKEN` | Yes | Discord bot token. |
| `MONGO_URI` | Yes *(for persistence)* | MongoDB connection string for blueprints, backups, and auth. |
| `PORT` | No | Flask health-check server port (defaults to `5001`). |
| AI Provider Keys | At least one | Required for AI blueprint generation, edits, and bot setup. |

> [!NOTE]
> Without `MONGO_URI`, Zero still boots and responds to commands, but blueprints and backups will not persist across restarts.

### 3. Run Locally

```bash
cd discord-bot
pip install -r requirements.txt
python main.py
```

### 4. Deploy on Render

A ready-to-use [`render.yaml`](./render.yaml) is included in the repository root:

- **Service type:** Background Worker (`python`)
- **Build command:** `pip install -r discord-bot/requirements.txt`
- **Start command:** `cd discord-bot && python main.py`
- **Health endpoints:** `GET /` and `GET /health`

Add your environment variables in the Render dashboard and deploy.

---

## 📁 Architecture

```text
discord-bot/
├── main.py                  # Entry point, dual prefix ($ / zero ), error handling & Flask health server
├── db.py                    # Async MongoDB (Motor) persistence layer
├── zero_revolver.py         # AI provider orchestration
├── conversation_manager.py  # Multi-step interactive conversation state
└── cogs/
    ├── general.py           # $ping, $help
    ├── server_architect.py  # $design, $preview, $modify, $build, $wipe, $backup, $restore, $undo, $export, $import
    ├── bot_integrator.py    # $setup & natural-language "Zero, I added <bot>"
    └── admin.py             # $authorize, $deauthorize, $authorized, $bots
```

---

## ⚠️ Notes

- **Role Hierarchy:** Place Zero's role near the top of your server's role list so it has permission to create and manage lower roles.
- **Anti-Nuke / Security Bots:** Because Zero rapidly creates or removes channels and roles during builds and wipes, whitelist Zero in any anti-raid/anti-nuke bot to prevent false-positive kicks.
- **Test Safely:** Always test **Replace** mode and `$wipe` on a spare server first.
- **Permission Checks:** If invited without channel/role permissions, `$help` and `$ping` still respond while builder commands return a clear permission message.
- **Privacy & Secrets:** `.env` is gitignored, Zero never logs secrets, and internal AI provider/model configurations are intentionally kept private.
