# Discord Role Cleanup Bot

[![CI](https://github.com/YuriBrX/clean-server-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/YuriBrX/clean-server-bot/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.7%2B-5865F2?logo=discord&logoColor=white)](https://discordpy.readthedocs.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A focused Discord moderation bot that removes members carrying selected
blacklisted roles, while protecting anyone who carries at least one selected
whitelist role. Moderators configure each cleanup interactively through the
`/cleanroles` slash command and receive a counts-only after-action report.

> [!CAUTION]
> This bot performs real kick actions. Test it in a private server, verify role
> selections carefully, and keep the bot's role below roles that must be protected.

## Features

- Native `/cleanroles` command with Discord role selectors.
- Up to 25 blacklist and 25 whitelist roles per run.
- Set-based selection: blacklist members minus whitelist members.
- Permission and hierarchy checks before any kick begins.
- Protection for the owner, administrators, command invoker, bot, and members at
  or above the bot's highest role.
- One cleanup at a time per server to prevent overlapping runs.
- Sequential kicks with retries for transient Discord `5xx` failures.
- Public, counts-only summary with no member names or IDs.
- Components v2 report with an embed fallback.
- Optional guild-specific sync for fast development.
- Discloud configuration included.

## Requirements

- Python 3.11 or newer
- A Discord application with a bot user
- The privileged **Server Members Intent** enabled
- `Kick Members` permission in the target server
- A bot role above every non-protected role it may act on

## Quick start

### 1. Create the Discord bot

1. Open the [Discord Developer Portal](https://discord.com/developers/applications)
   and create an application.
2. Open **Bot**, create the bot user, and copy its token.
3. Under **Privileged Gateway Intents**, enable **Server Members Intent**.
4. Keep the token private. Never paste it into source code or commit `.env`.

### 2. Invite it

In **OAuth2 > URL Generator**, select the `bot` and `applications.commands`
scopes, then select the **Kick Members** bot permission. Open the generated URL
and invite the bot. In **Server Settings > Roles**, place its role above the
roles of members it may kick.

### 3. Install locally

```powershell
git clone https://github.com/YuriBrX/clean-server-bot.git
cd clean-server-bot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

On macOS or Linux, activate with `source .venv/bin/activate` and copy the example
with `cp .env.example .env`.

Edit `.env`:

```dotenv
DISCORD_TOKEN=replace_with_your_bot_token

# Optional: sync commands immediately to one development server.
DISCORD_GUILD_ID=replace_with_your_test_server_id
```

Run the bot:

```powershell
python bot.py
```

The log should show the bot identity and number of synced commands.

## Using `/cleanroles`

1. Run `/cleanroles` in a server channel. Only members with **Kick Members** may
   invoke it.
2. Choose zero or more **Whitelist roles**. Any matching member is protected.
3. Choose one or more **Blacklist roles**. Matching members become candidates.
4. Submit the modal. A role cannot be selected in both lists.
5. Review the report with candidate, kicked, skipped, failed, retry, and runtime
   totals.

The selection rule is:

```text
kick candidates = members in any blacklist role - members in any whitelist role
```

Whitelist membership wins even when a member has several blacklisted roles.

## Safety behavior

Before processing candidates, the bot verifies that it has **Kick Members** and
can populate the complete member cache. For every candidate it skips:

- the server owner;
- the bot itself;
- the moderator who invoked the command;
- anyone with Administrator permission; and
- anyone whose highest role is equal to or above the bot's highest role.

These checks reduce accidents but do not replace careful role selection. Kicked
members can rejoin with a valid invite because this bot does not ban them.

## Report fields

| Field | Meaning |
| --- | --- |
| Selected blacklist/whitelist roles | Number of roles chosen |
| Total blacklisted members found | Unique members with any blacklisted role |
| Whitelisted exclusions | Blacklisted members protected by a whitelist role |
| Final kick candidates | Set difference before individual safety checks |
| Successfully kicked | Completed Discord kick requests |
| Safe-skipped | Owner, bot, invoker, administrator, or hierarchy exclusions |
| Failed | Candidates Discord could not kick |
| Retries | Repeated transient HTTP requests |
| Runtime | Total processing time |

## Command synchronization

Set `DISCORD_GUILD_ID` to a development server ID for immediate guild command
sync. Without it, the command is registered globally and Discord may take time to
make it visible. Remove the guild ID in production if the bot serves multiple
servers. Enable **Developer Mode** in Discord and right-click a server to copy its
ID.

## Discloud deployment

The included `discloud.config` starts `bot.py` with 200 MB RAM and automatic
restart. Upload through the Discloud CLI or dashboard and configure
`DISCORD_TOKEN` as a platform secret/environment variable. Do not upload the
local `.env`; `discloud.ignore` excludes it.

## Troubleshooting

### The slash command does not appear

- Confirm the invite included `applications.commands`.
- Set `DISCORD_GUILD_ID` to the test server and restart during development.
- Verify that the bot belongs to that server and inspect startup sync logs.

### The bot cannot build the member cache

Enable **Server Members Intent** in the Developer Portal and restart the bot.

### Members are safe-skipped or kicks fail

- Grant the bot **Kick Members**.
- Move its role above the target members' highest roles.
- Discord prevents bots from kicking the owner or members at or above their role.
- Administrators are intentionally excluded by this project.

### `DISCORD_TOKEN is not set`

Create `.env` beside `bot.py`, ensure it contains `DISCORD_TOKEN=...`, and run the
bot from this directory. Rotate the token if it has ever been exposed publicly.

## Project structure

```text
.
├── .github/               # CI, Dependabot, and contribution templates
├── .env.example           # Safe configuration template
├── bot.py                 # Bot, command, cleanup logic, and reporting
├── discloud.config        # Discloud process configuration
├── discloud.ignore        # Deployment exclusions
├── requirements.txt       # Runtime dependency constraints
└── LICENSE                # MIT license
```

## Development

Use a dedicated test server and run the same validation used by CI:

```powershell
python -m compileall -q bot.py
```

Keep changes focused, update the documentation when behavior changes, and never
commit Discord tokens, member data, or other private server information.

## Privacy

The bot reads membership and role information in memory. It has no database,
writes no member data to disk, and posts only aggregate counts. Application logs
can include a member's display representation and numeric ID when a member is
skipped or a kick fails; operators should restrict and rotate hosting logs.

## License

Released under the [MIT License](LICENSE).
