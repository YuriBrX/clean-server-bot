from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import discord
from discord import app_commands
from discord.ext import commands


LOGGER = logging.getLogger("role_cleanup")
MAX_ROLE_SELECT_VALUES = 25
TRANSIENT_HTTP_STATUSES = {500, 502, 503, 504}


def load_dotenv(path: str = ".env") -> None:
    env_path = Path(path)
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(slots=True)
class CleanupReport:
    status: str = "Completed"
    selected_blacklist_roles: int = 0
    selected_whitelist_roles: int = 0
    blacklisted_members_found: int = 0
    whitelisted_exclusions: int = 0
    final_kick_candidates: int = 0
    kicked: int = 0
    safe_skipped: int = 0
    failed: int = 0
    retried: int = 0
    runtime_seconds: float = 0.0
    abort_reason: str | None = None


class RoleCleanupBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True

        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.cleanup_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def setup_hook(self) -> None:
        guild_id = os.getenv("DISCORD_GUILD_ID")
        if guild_id:
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            LOGGER.info("Synced %s guild command(s) to %s", len(synced), guild_id)
            return

        synced = await self.tree.sync()
        LOGGER.info("Synced %s global command(s)", len(synced))

    async def on_ready(self) -> None:
        if self.user is not None:
            LOGGER.info("Logged in as %s (%s)", self.user, self.user.id)


class RoleCleanupModal(discord.ui.Modal):
    def __init__(self, bot: RoleCleanupBot, invoker: discord.Member) -> None:
        super().__init__(
            title="Role Cleanup",
            timeout=300,
            custom_id=f"role_cleanup:{invoker.id}",
        )
        self.bot = bot
        self.invoker = invoker

        self.whitelist_select = discord.ui.RoleSelect(
            custom_id=f"role_cleanup_whitelist:{invoker.id}",
            placeholder="Roles that protect members from being kicked",
            min_values=0,
            max_values=MAX_ROLE_SELECT_VALUES,
            required=False,
        )
        self.blacklist_select = discord.ui.RoleSelect(
            custom_id=f"role_cleanup_blacklist:{invoker.id}",
            placeholder="Roles whose members should be kicked",
            min_values=1,
            max_values=MAX_ROLE_SELECT_VALUES,
            required=True,
        )

        self.add_item(
            discord.ui.Label(
                text="Whitelist roles",
                description="Members with any of these roles are excluded.",
                component=self.whitelist_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Blacklist roles",
                description="Members with any of these roles are candidates.",
                component=self.blacklist_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        if interaction.user.id != self.invoker.id:
            await interaction.response.send_message(
                "Only the user who opened this modal can submit it.",
                ephemeral=True,
            )
            return

        whitelist_roles = list(self.whitelist_select.values)
        blacklist_roles = list(self.blacklist_select.values)
        overlap = {role.id for role in whitelist_roles} & {role.id for role in blacklist_roles}
        if overlap:
            await interaction.response.send_message(
                "A role cannot be both whitelisted and blacklisted. Remove the overlap and run the command again.",
                ephemeral=True,
            )
            return

        report = CleanupReport(
            selected_blacklist_roles=len(blacklist_roles),
            selected_whitelist_roles=len(whitelist_roles),
        )
        await interaction.response.defer(thinking=True, ephemeral=False)

        lock = self.bot.cleanup_locks[interaction.guild.id]
        if lock.locked():
            report.status = "Aborted"
            report.abort_reason = "Another cleanup is already running in this server."
            await edit_report(interaction, report)
            return

        async with lock:
            start = time.monotonic()
            try:
                report = await run_cleanup(
                    interaction=interaction,
                    invoker=interaction.user,
                    whitelist_roles=whitelist_roles,
                    blacklist_roles=blacklist_roles,
                    report=report,
                )
            except Exception:
                LOGGER.exception("Unhandled cleanup failure")
                report.status = "Aborted"
                report.abort_reason = "Unexpected error. Check the bot logs for details."
            finally:
                report.runtime_seconds = time.monotonic() - start

            await edit_report(interaction, report)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        LOGGER.exception("Modal submission failed", exc_info=error)
        if interaction.response.is_done():
            await interaction.followup.send(
                "Cleanup failed before it could start. Check the bot logs for details.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "Cleanup failed before it could start. Check the bot logs for details.",
            ephemeral=True,
        )


async def run_cleanup(
    *,
    interaction: discord.Interaction,
    invoker: discord.Member,
    whitelist_roles: list[discord.Role],
    blacklist_roles: list[discord.Role],
    report: CleanupReport,
) -> CleanupReport:
    guild = interaction.guild
    if guild is None:
        report.status = "Aborted"
        report.abort_reason = "Missing guild context."
        return report

    bot_member = guild.me
    if bot_member is None and interaction.client.user is not None:
        bot_member = guild.get_member(interaction.client.user.id)

    if bot_member is None:
        report.status = "Aborted"
        report.abort_reason = "The bot member could not be resolved from the guild cache."
        return report

    if not bot_member.guild_permissions.kick_members:
        report.status = "Aborted"
        report.abort_reason = "The bot is missing the Kick Members permission."
        return report

    try:
        await guild.chunk(cache=True)
    except discord.Forbidden:
        report.status = "Aborted"
        report.abort_reason = "The bot could not build the member cache. Enable the privileged Server Members Intent."
        return report
    except discord.ClientException as exc:
        report.status = "Aborted"
        report.abort_reason = f"The bot could not build the member cache: {exc}."
        return report
    except asyncio.TimeoutError:
        report.status = "Aborted"
        report.abort_reason = "Timed out while building the member cache."
        return report
    except discord.HTTPException as exc:
        report.status = "Aborted"
        report.abort_reason = f"Discord rejected the member cache request: HTTP {exc.status}."
        return report

    blacklisted_members = members_from_roles(blacklist_roles)
    whitelisted_members = members_from_roles(whitelist_roles)
    targets = blacklisted_members - whitelisted_members

    report.blacklisted_members_found = len(blacklisted_members)
    report.whitelisted_exclusions = len(blacklisted_members & whitelisted_members)
    report.final_kick_candidates = len(targets)

    for member in sorted(targets, key=lambda item: item.id):
        skip_reason = safe_skip_reason(member, invoker, bot_member)
        if skip_reason is not None:
            LOGGER.info("Skipping %s (%s): %s", member, member.id, skip_reason)
            report.safe_skipped += 1
            continue

        result = await kick_with_retries(member)
        report.retried += result.retries
        if result.kicked:
            report.kicked += 1
        else:
            report.failed += 1

    if report.failed:
        report.status = "Completed with failures"
    else:
        report.status = "Completed"

    return report


def members_from_roles(roles: Iterable[discord.Role]) -> set[discord.Member]:
    members: set[discord.Member] = set()
    for role in roles:
        members.update(role.members)
    return members


def safe_skip_reason(
    member: discord.Member,
    invoker: discord.Member,
    bot_member: discord.Member,
) -> str | None:
    if member.guild.owner_id == member.id:
        return "server owner"

    if member.id == bot_member.id:
        return "bot itself"

    if member.id == invoker.id:
        return "command invoker"

    if member.guild_permissions.administrator:
        return "administrator"

    if member.top_role >= bot_member.top_role:
        return "role hierarchy"

    return None


@dataclass(slots=True)
class KickResult:
    kicked: bool
    retries: int = 0


async def kick_with_retries(member: discord.Member, *, max_attempts: int = 3) -> KickResult:
    retries = 0
    for attempt in range(1, max_attempts + 1):
        try:
            await member.kick(reason="Role cleanup: member had blacklisted role and no whitelisted role")
            return KickResult(kicked=True, retries=retries)
        except discord.NotFound:
            LOGGER.info("Member %s (%s) disappeared before kick", member, member.id)
            return KickResult(kicked=False, retries=retries)
        except discord.Forbidden:
            LOGGER.warning("Forbidden while kicking %s (%s)", member, member.id)
            return KickResult(kicked=False, retries=retries)
        except discord.HTTPException as exc:
            if exc.status not in TRANSIENT_HTTP_STATUSES or attempt >= max_attempts:
                LOGGER.warning("HTTP failure while kicking %s (%s): %s", member, member.id, exc)
                return KickResult(kicked=False, retries=retries)

            retries += 1
            await asyncio.sleep(1.5 * attempt)

    return KickResult(kicked=False, retries=retries)


def build_report_lines(report: CleanupReport) -> list[str]:
    lines = [
        f"Status: {report.status}",
        f"Selected blacklist roles: {report.selected_blacklist_roles}",
        f"Selected whitelist roles: {report.selected_whitelist_roles}",
        f"Total blacklisted members found: {report.blacklisted_members_found}",
        f"Whitelisted exclusions: {report.whitelisted_exclusions}",
        f"Final kick candidates: {report.final_kick_candidates}",
        f"Successfully kicked: {report.kicked}",
        f"Safe-skipped: {report.safe_skipped}",
        f"Failed: {report.failed}",
        f"Retries: {report.retried}",
        f"Runtime: {report.runtime_seconds:.2f}s",
    ]
    if report.abort_reason:
        lines.append(f"Abort reason: {report.abort_reason}")
    return lines


def build_report_view(report: CleanupReport) -> discord.ui.LayoutView | None:
    required = ("LayoutView", "Container", "TextDisplay", "Separator")
    if not all(hasattr(discord.ui, name) for name in required):
        return None

    try:
        colour = discord.Colour.red() if report.status == "Aborted" else discord.Colour.green()
        if report.status == "Completed with failures":
            colour = discord.Colour.orange()

        view = discord.ui.LayoutView(timeout=None)
        body = "\n".join(f"- {line}" for line in build_report_lines(report))
        container = discord.ui.Container(
            discord.ui.TextDisplay("## Role Cleanup After-Action Report"),
            discord.ui.Separator(),
            discord.ui.TextDisplay(body),
            accent_colour=colour,
        )
        view.add_item(container)
        return view
    except Exception:
        LOGGER.exception("Failed to build Components v2 report; falling back to embed")
        return None


def build_report_embed(report: CleanupReport) -> discord.Embed:
    colour = discord.Colour.red() if report.status == "Aborted" else discord.Colour.green()
    if report.status == "Completed with failures":
        colour = discord.Colour.orange()

    embed = discord.Embed(
        title="Role Cleanup After-Action Report",
        colour=colour,
    )
    for line in build_report_lines(report):
        name, value = line.split(": ", 1)
        embed.add_field(name=name, value=value, inline=True)
    return embed


async def edit_report(interaction: discord.Interaction, report: CleanupReport) -> None:
    view = build_report_view(report)
    if view is not None:
        await interaction.edit_original_response(content=None, embeds=[], view=view)
        return

    await interaction.edit_original_response(content=None, embed=build_report_embed(report), view=None)


bot = RoleCleanupBot()


@bot.tree.command(name="cleanroles", description="Kick members with blacklisted roles unless whitelisted.")
@app_commands.guild_only()
@app_commands.default_permissions(kick_members=True)
@app_commands.checks.has_permissions(kick_members=True)
async def cleanroles(interaction: discord.Interaction) -> None:
    if interaction.guild is None or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used inside a server.",
            ephemeral=True,
        )
        return

    bot_member = interaction.guild.me
    if bot_member is None and bot.user is not None:
        bot_member = interaction.guild.get_member(bot.user.id)

    if bot_member is None or not bot_member.guild_permissions.kick_members:
        await interaction.response.send_message(
            "I need the Kick Members permission before I can run this cleanup.",
            ephemeral=True,
        )
        return

    await interaction.response.send_modal(RoleCleanupModal(bot, interaction.user))


@cleanroles.error
async def cleanroles_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    if isinstance(error, app_commands.MissingPermissions):
        message = "You need the Kick Members permission to run this command."
    elif isinstance(error, app_commands.NoPrivateMessage):
        message = "This command can only be used inside a server."
    else:
        LOGGER.exception("Slash command failed", exc_info=error)
        message = "The command failed before opening the modal. Check the bot logs for details."

    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    load_dotenv()

    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN is not set. Add it to your environment or .env file.")

    bot.run(token)


if __name__ == "__main__":
    main()
