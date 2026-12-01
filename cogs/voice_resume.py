"""Rebind Discord voice after gateway resume so 24/7 DAVE sessions do not go silent."""

import asyncio

import voicelink
from discord.ext import commands
from function import logger


class VoiceResume(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._rebind_lock = asyncio.Lock()
        self.description = "Internal: refresh voice/DAVE after Discord gateway resume."

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        async with self._rebind_lock:
            await self._rebind_voice()

    async def _rebind_voice(self) -> None:
        for player in list(self.bot.voice_clients):
            if not isinstance(player, voicelink.Player):
                continue
            channel = player.channel
            if channel is None:
                continue
            try:
                logger.info(
                    "Gateway resumed; rebinding voice in %s (%s)",
                    player.guild,
                    channel.id,
                )
                # Same channel: Discord issues a new VOICE_SERVER_UPDATE without a leave.
                # Do not send channel=None — Player.on_voice_state_update would teardown.
                await player.guild.change_voice_state(
                    channel=channel, self_deaf=True, self_mute=False
                )
            except Exception:
                logger.exception(
                    "Failed to rebind voice after resume in guild %s",
                    getattr(player, "guild", None),
                )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VoiceResume(bot))
