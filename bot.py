"""Discord bot: /hotlaps posts the times, /autopost keeps one set updated daily."""
import asyncio
import datetime
import json
import os
import pathlib
import sys

import discord
from discord import app_commands
from discord.ext import tasks

HERE = pathlib.Path(__file__).resolve().parent
lock = asyncio.Lock()
SAVED = HERE / "autopost.json"  # which messages to edit
DAILY = datetime.time(hour=14, tzinfo=datetime.timezone.utc)


def chunks(text, limit=1900):
    """Split on line breaks so each message fits Discord's 2000 character limit."""
    block = ""
    for line in text.splitlines():
        if block and len(block) + len(line) + 1 > limit:
            yield block
            block = ""
        block += line[:limit] + "\n"
    if block.strip():
        yield block


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()
        daily_update.start()


bot = Bot()


async def get_messages():
    """Run hotlaps.py and return the message texts, or None if it failed."""
    async with lock:  # one scrape at a time
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(HERE / "hotlaps.py"), "--discord", cwd=HERE,
            stdout=asyncio.subprocess.PIPE, stderr=None)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=180)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            print("The lap time sites took too long")
            return None
    text = out.decode("utf-8", "replace")
    # no backtick means no lap times at all, so there is nothing worth posting
    if proc.returncode != 0 or "`" not in text:
        return None
    # each section starts with "## " and gets its own message
    return [block for part in ("\n" + text).split("\n## ")[1:]
            for block in chunks("## " + part)]


def stamped(blocks):
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    return blocks[:-1] + [f"{blocks[-1]}-# Updated <t:{now}:R>"]


async def publish(channel, old_ids, blocks):
    """Edit the old messages, or replace them if the number of messages changed."""
    blocks = stamped(blocks)
    if len(old_ids) == len(blocks):
        try:
            for message_id, block in zip(old_ids, blocks):
                await channel.get_partial_message(message_id).edit(content=block)
            return old_ids
        except discord.NotFound:
            pass  # someone deleted one, so post a fresh set
    for message_id in old_ids:
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.NotFound:
            pass
    return [(await channel.send(block)).id for block in blocks]


def save(channel_id, message_ids):
    SAVED.write_text(json.dumps({"channel": channel_id, "messages": message_ids}))


def load_saved():
    return json.loads(SAVED.read_text()) if SAVED.exists() else None


@tasks.loop(time=DAILY)
async def daily_update():
    saved = load_saved()
    if not saved:
        return
    try:
        blocks = await get_messages()
        if not blocks:
            print("Daily update skipped: no lap times")
            return
        channel = bot.get_channel(saved["channel"]) or await bot.fetch_channel(saved["channel"])
        save(channel.id, await publish(channel, saved["messages"], blocks))
        print("Daily update done")
    except Exception as exc:  # keep the schedule alive for tomorrow
        print("Daily update failed:", exc)


@bot.tree.command(description="This week's GT-Sprint and IMSA hotlaps")
async def hotlaps(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    blocks = await get_messages()
    if not blocks:
        await interaction.followup.send("Couldn't get lap times. Check the bot's log.")
        return
    for block in blocks:
        await interaction.followup.send(block)


@bot.tree.command(description="Post the hotlaps here and update them daily at 14:00 GMT")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def autopost(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    blocks = await get_messages()
    if not blocks:
        await interaction.followup.send("Couldn't get lap times. Check the bot's log.", ephemeral=True)
        return
    try:
        ids = await publish(interaction.channel, [], blocks)
    except discord.Forbidden:
        await interaction.followup.send("I can't send messages in this channel.", ephemeral=True)
        return
    save(interaction.channel_id, ids)
    await interaction.followup.send("Done. I'll update these daily at 14:00 GMT.", ephemeral=True)


if __name__ == "__main__":
    bot.run(os.environ["DISCORD_TOKEN"])