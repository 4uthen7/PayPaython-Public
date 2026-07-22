"""Discord ショップ Bot エントリポイント"""

import asyncio
import logging
import sys

import discord
from discord.ext import commands

import config
from database import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
log = logging.getLogger("shop-bot")


class ShopBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        intents.guilds = True

        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=commands.DefaultHelpCommand()
        )

    async def setup_hook(self) -> None:
        """Cog の読み込み"""
        init_db()
        log.info("Database initialized.")

        cogs = ["cogs.products", "cogs.tickets", "cogs.paypay"]
        for cog in cogs:
            try:
                await self.load_extension(cog)
                log.info(f"Loaded cog: {cog}")
            except Exception as e:
                log.error(f"Failed to load cog {cog}: {e}")

        await self.tree.sync()
        log.info("Slash commands synced.")

    async def on_ready(self) -> None:
        log.info(f"Logged in as {self.user} (ID: {self.user.id})")
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="商品を販売中 🛍️"
            )
        )


async def main() -> None:
    if not config.DISCORD_TOKEN:
        log.critical("DISCORD_TOKEN is not set in .env")
        sys.exit(1)

    bot = ShopBot()
    async with bot:
        await bot.start(config.DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
