import logging
import random
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks
from django.db import IntegrityError
from django.db.models import F

from ballsdex.core.utils.buttons import ConfirmChoiceView
from ballsdex.core.utils.transformers import BallInstanceTransform
from bd_models.models import Player
from settings.models import settings as bd_settings
from settings.utils import format_currency

from ..models import InstanceProgress, TeamSettings, TeamSlot

if TYPE_CHECKING:
    from ballsdex.core.bot import BallsDexBot

log = logging.getLogger("ballsdex.packages.team")

# Loose upper bound for the slot argument. The real, admin-configurable limit
# (TeamSettings.team_size) is enforced at runtime since app_commands.Range needs a static bound.
MAX_POSSIBLE_TEAM_SIZE = 20


async def get_team_settings() -> TeamSettings:
    return await TeamSettings.objects.afirst() or TeamSettings()


class Team(commands.GroupCog, group_name="team"):
    """
    Manage your team of trained collectibles.
    """

    def __init__(self, bot: "BallsDexBot"):
        self.bot = bot
        self.refresh_locks.start()

    def cog_unload(self):
        self.refresh_locks.cancel()

    @tasks.loop(minutes=15)
    async def refresh_locks(self):
        # Core's trade lock (BallInstance.is_locked()) expires after 30 minutes. team_hire
        # only locks a collectible once, at hire time, so without this it would become
        # tradeable again after 30 minutes while still shown as a team member. Refreshing
        # well inside that window (15 min) keeps every hired collectible permanently locked
        # for as long as it stays on a team.
        async for slot in TeamSlot.objects.select_related("ball_instance").all():
            try:
                await slot.ball_instance.lock_for_trade()
            except Exception:
                log.exception("Failed to refresh trade lock for team slot %s", slot.pk)

    @refresh_locks.before_loop
    async def before_refresh_locks(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="hire")
    @app_commands.checks.cooldown(1, 10, key=lambda i: i.user.id)
    async def team_hire(
        self,
        interaction: discord.Interaction,
        collectible: BallInstanceTransform,
        slot: app_commands.Range[int, 1, MAX_POSSIBLE_TEAM_SIZE],
    ):
        """
        Hire a collectible into your team in a specific slot.

        Parameters
        ----------
        collectible: BallInstance
            The collectible to hire.
        slot: int
            Which slot you're hiring into.
        """
        team_settings = await get_team_settings()
        if not (1 <= slot <= team_settings.team_size):
            await interaction.response.send_message(
                f"Slot must be between 1 and {team_settings.team_size}.", ephemeral=True
            )
            return

        player, _ = await Player.objects.aget_or_create(discord_id=interaction.user.id)

        if await TeamSlot.objects.filter(ball_instance=collectible).aexists():
            await interaction.response.send_message(
                f"This {bd_settings.collectible_name} is already in a team.", ephemeral=True
            )
            return

        if await TeamSlot.objects.filter(player=player, slot=slot).aexists():
            await interaction.response.send_message(
                f"Slot {slot} is already occupied — fire it first.", ephemeral=True
            )
            return

        try:
            await TeamSlot.objects.acreate(player=player, slot=slot, ball_instance=collectible)
        except IntegrityError:
            await interaction.response.send_message(
                f"This {bd_settings.collectible_name} could not be hired (it may already be in a team).",
                ephemeral=True,
            )
            return

        await collectible.lock_for_trade()
        await interaction.response.send_message(f"Hired **{collectible}** into slot {slot}.", ephemeral=True)

    @app_commands.command(name="fire")
    @app_commands.checks.cooldown(1, 10, key=lambda i: i.user.id)
    async def team_fire(
        self,
        interaction: discord.Interaction,
        slot: app_commands.Range[int, 1, MAX_POSSIBLE_TEAM_SIZE],
    ):
        """
        Fire the collectible from a specific slot in your team.

        Parameters
        ----------
        slot: int
            Which slot you're firing from.
        """
        player, _ = await Player.objects.aget_or_create(discord_id=interaction.user.id)
        team_slot = await TeamSlot.objects.filter(player=player, slot=slot).select_related("ball_instance").afirst()
        if not team_slot:
            await interaction.response.send_message("No collectible in this slot.", ephemeral=True)
            return

        member = team_slot.ball_instance
        await team_slot.adelete()
        await member.unlock()

        await interaction.response.send_message(f"Fired **{member}** from slot {slot}.", ephemeral=True)

    @app_commands.command(name="disband")
    @app_commands.checks.cooldown(1, 30, key=lambda i: i.user.id)
    async def team_disband(self, interaction: discord.Interaction):
        """
        Fire every collectible from your team.
        """
        player, _ = await Player.objects.aget_or_create(discord_id=interaction.user.id)
        team_slots = [s async for s in TeamSlot.objects.filter(player=player).select_related("ball_instance")]
        if not team_slots:
            await interaction.response.send_message("Your team is already empty.", ephemeral=True)
            return

        for team_slot in team_slots:
            await team_slot.ball_instance.unlock()
        await TeamSlot.objects.filter(player=player).adelete()

        await interaction.response.send_message("Fired every collectible from your team.", ephemeral=True)

    @app_commands.command(name="sacrifice")
    @app_commands.checks.cooldown(1, 20, key=lambda i: i.user.id)
    async def team_sacrifice(
        self,
        interaction: discord.Interaction,
        collectible: BallInstanceTransform,
    ):
        """
        Sacrifice a collectible to give your team a share of its experience. Does not delete it.

        Parameters
        ----------
        collectible: BallInstance
            The collectible to sacrifice.
        """
        team_settings = await get_team_settings()
        player, _ = await Player.objects.aget_or_create(discord_id=interaction.user.id)

        progress = await InstanceProgress.objects.filter(ball_instance=collectible).afirst()
        current_xp = progress.xp if progress else 0
        if current_xp < 10:
            await interaction.response.send_message(
                f"This {bd_settings.collectible_name} doesn't have enough experience to sacrifice.",
                ephemeral=True,
            )
            return

        team_slot = await TeamSlot.objects.filter(ball_instance=collectible).afirst()
        is_team_member = team_slot is not None
        if is_team_member:
            team_count = await TeamSlot.objects.filter(player=player).acount()
            if team_count == 1:
                await interaction.response.send_message(
                    "You cannot sacrifice your only team member.", ephemeral=True
                )
                return

        view = ConfirmChoiceView(interaction, cancel_message="This request has been cancelled.")
        prompt = (
            f"This {bd_settings.collectible_name} is in your team — sacrificing it will fire it. "
            "Are you sure?"
            if is_team_member
            else f"Are you sure you want to sacrifice this {bd_settings.collectible_name}?"
        )
        await interaction.response.send_message(prompt, view=view, ephemeral=True)
        await view.wait()
        if not view.value:
            return
        interaction = view.interaction_response

        # Re-read after the confirmation wait: the player could have caught something else
        # while the prompt was up, crediting this same team member more XP via the catch
        # signal. Using the pre-wait value here would silently discard that XP instead of
        # paying it out to the rest of the team below.
        if progress:
            await progress.arefresh_from_db()
            current_xp = progress.xp

        gained_xp = int(current_xp * team_settings.sacrifice_ratio)

        if progress:
            progress.revert(collectible)
            await collectible.asave(update_fields=("health_bonus",))
            await progress.adelete()

        if is_team_member and team_slot is not None:
            await collectible.unlock()
            await team_slot.adelete()

        remaining_slots = [s async for s in TeamSlot.objects.filter(player=player).select_related("ball_instance")]
        if remaining_slots and gained_xp > 0:
            share = gained_xp // len(remaining_slots)
            if share > 0:
                for remaining in remaining_slots:
                    member = remaining.ball_instance
                    member_progress, _ = await InstanceProgress.objects.aget_or_create(ball_instance=member)
                    member_progress.add_xp(member, share, team_settings)
                    await member_progress.asave(update_fields=("xp", "applied_health_bonus"))
                    await member.asave(update_fields=("health_bonus",))

        await interaction.followup.send(
            f"Sacrificed **{collectible}** and dispersed {gained_xp} experience to your team.", ephemeral=False
        )

    @app_commands.command(name="view")
    @app_commands.checks.cooldown(1, 20, key=lambda i: i.user.id)
    async def team_view(self, interaction: discord.Interaction):
        """
        View your current team.
        """
        player, _ = await Player.objects.aget_or_create(discord_id=interaction.user.id)
        team_settings = await get_team_settings()
        team_slots = [
            s
            async for s in TeamSlot.objects.filter(player=player)
            .select_related("ball_instance", "ball_instance__ball")
            .order_by("slot")
        ]
        if not team_slots:
            await interaction.response.send_message("Your team is empty.", ephemeral=True)
            return

        description = ""
        for team_slot in team_slots:
            member = team_slot.ball_instance
            emoji = self.bot.get_emoji(member.ball.emoji_id) or ""
            progress = await InstanceProgress.objects.filter(ball_instance=member).afirst()
            xp = progress.xp if progress else 0
            level = team_settings.level_for(xp)

            if level >= team_settings.max_level:
                level_display = "MAX"
                xp_info = ""
            else:
                xp_now, xp_required = team_settings.xp_progress_for(xp)
                level_display = str(level)
                xp_info = f" - {xp_required - xp_now} XP to next level"

            description += (
                f"**Slot {team_slot.slot}**: {emoji} `#{member.pk:0X}` {member.ball.country} "
                f"(Level {level_display}{xp_info})\n"
            )

        embed = discord.Embed(
            title=f"{interaction.user.name}'s Team", description=description, color=discord.Color.blue()
        )
        await interaction.response.send_message(embed=embed, ephemeral=False)

    @app_commands.command(name="info")
    @app_commands.checks.cooldown(1, 10, key=lambda i: i.user.id)
    async def team_info(
        self,
        interaction: discord.Interaction,
        collectible: BallInstanceTransform,
    ):
        """
        View the level and experience of any of your collectibles.

        Parameters
        ----------
        collectible: BallInstance
            The collectible to inspect.
        """
        team_settings = await get_team_settings()
        progress = await InstanceProgress.objects.filter(ball_instance=collectible).afirst()
        xp = progress.xp if progress else 0
        applied_bonus = progress.applied_health_bonus if progress else 0
        level = team_settings.level_for(xp)
        is_member = await TeamSlot.objects.filter(ball_instance=collectible).aexists()

        if level >= team_settings.max_level:
            level_display = "MAX"
            xp_line = ""
        else:
            xp_now, xp_required = team_settings.xp_progress_for(xp)
            level_display = str(level)
            xp_line = f"\n{xp_required - xp_now} XP to next level"

        embed = discord.Embed(
            title=str(collectible),
            description=(
                f"Level: {level_display}{xp_line}\n"
                f"Total XP: {xp}\n"
                f"Health bonus from training: +{applied_bonus}%\n"
                f"In team: {'Yes' if is_member else 'No'}"
            ),
            color=discord.Color.blue(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class Stats(commands.GroupCog, group_name="stats"):
    """
    Reroll a collectible's genetics.
    """

    def __init__(self, bot: "BallsDexBot"):
        self.bot = bot

    @app_commands.command(name="reroll")
    @app_commands.checks.cooldown(1, 25, key=lambda i: i.user.id)
    async def stats_reroll(
        self,
        interaction: discord.Interaction,
        collectible: BallInstanceTransform,
    ):
        """
        Reroll the attack stat of a collectible.

        Parameters
        ----------
        collectible: BallInstance
            The collectible you want to reroll the stat of.
        """
        team_settings = await get_team_settings()
        player, _ = await Player.objects.aget_or_create(discord_id=interaction.user.id)

        if await collectible.is_locked():
            await interaction.response.send_message(
                f"This {bd_settings.collectible_name} is locked for trade, or is in your team.", ephemeral=True
            )
            return

        attack_bonus = random.randint(-bd_settings.max_attack_bonus, bd_settings.max_attack_bonus)

        # Atomic conditional decrement instead of a can_afford() check + remove_money(): the two
        # steps used to be separable by other awaits, so a concurrent spend on the same player
        # (another reroll, a trade, anything touching money) could race between the check and
        # the deduction. This can only ever succeed once per available balance.
        updated = await Player.objects.filter(pk=player.pk, money__gte=team_settings.reroll_cost).aupdate(
            money=F("money") - team_settings.reroll_cost
        )
        if not updated:
            await interaction.response.send_message(
                f"You do not have enough {bd_settings.currency_display_plural(self.bot)} to reroll this stat. "
                f"(Costs {format_currency(team_settings.reroll_cost, shortened=False, bot=self.bot)}.)",
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True)

        collectible.attack_bonus = attack_bonus
        await collectible.asave(update_fields=("attack_bonus",))

        log.debug(f"{interaction.user} rerolled attack stat of {collectible} to {attack_bonus}")
        emoji = self.bot.get_emoji(collectible.ball.emoji_id) or ""
        await interaction.followup.send(
            f"{emoji} `#{collectible.pk:0X}` {collectible.ball.country}'s stat is now {attack_bonus:+}% ATK!",
            ephemeral=True,
        )
