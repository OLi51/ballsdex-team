from typing import TYPE_CHECKING

from .cog import Stats, Team

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot


async def setup(bot: "BallsDexBot"):
    await bot.add_cog(Team(bot))
    await bot.add_cog(Stats(bot))
