"""
Everything that changes a trained collectible, kept in one place.

These functions are synchronous so each one can run in a single transaction: from the bot, call
them through `sync_to_async`. They lock the `BallInstance` rows they touch and work on fresh copies,
never on an object that was loaded before a player answered a prompt.
"""

import time
from collections.abc import Iterable
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from bd_models.models import BallInstance
from settings.models import settings as bd_settings

from .models import InstanceProgress, TeamSettings, TeamSlot

# How long core's trade lock lasts, see `BallInstance.is_locked`
LOCK_DURATION = timedelta(minutes=30)
MIN_SACRIFICE_XP = 10

# Core's donation prompts load a collectible, wait for an answer, then save every field of that old
# copy, which would undo a change made here in the meantime. `signals.keep_recent_stats` stops that,
# for as long as such a prompt can stay open and a bit more.
RECENT_SECONDS = 15 * 60
_recently_changed: dict[int, float] = {}


class Refusal(Exception):
    """The action isn't possible. The text is meant for the player."""


def note_change(ball_instance_id: int) -> None:
    now = time.monotonic()
    for pk in [pk for pk, when in _recently_changed.items() if now - when > RECENT_SECONDS]:
        del _recently_changed[pk]
    _recently_changed[ball_instance_id] = now


def changed_recently(ball_instance_id: int) -> bool:
    when = _recently_changed.get(ball_instance_id)
    return when is not None and time.monotonic() - when <= RECENT_SECONDS


def unlocked() -> Q:
    """Filter for collectibles that aren't locked for a trade, a donation, a drop or a team."""
    return Q(locked=None) | Q(locked__lte=timezone.now() - LOCK_DURATION)


def forget_lost_members(*filters: Q) -> int:
    """
    Remove team slots whose collectible now belongs to someone else. The team lock stops trades and
    donations, but an admin can still transfer a collectible.
    """
    return TeamSlot.objects.filter(*filters).exclude(ball_instance__player=F("player")).delete()[0]


def share_xp(members: Iterable[BallInstance], total: int, team_settings: TeamSettings) -> int:
    """
    Split XP evenly between `members`, which must be locked by the caller's transaction. Returns how
    much was handed out.
    """
    members = list(members)
    share = total // len(members) if members else 0
    if share <= 0:
        return 0
    for member in members:
        progress, _ = InstanceProgress.objects.get_or_create(ball_instance=member)
        progress.add_xp(member, share, team_settings)
        progress.save(update_fields=("xp", "applied_health_bonus"))
        member.save(update_fields=("health_bonus",))
        note_change(member.pk)
    return share * len(members)


@transaction.atomic
def train_team(player_id: int, total: int, team_settings: TeamSettings) -> int:
    """Split XP between everyone in a player's team."""
    members = BallInstance.objects.select_for_update(of=("self",)).filter(
        team_slot__player_id=player_id, player_id=player_id
    )
    return share_xp(members.order_by("pk"), total, team_settings)


def _prepare_sacrifice(
    ball_instance_id: int, player_id: int, team_settings: TeamSettings
) -> tuple[BallInstance, InstanceProgress, TeamSlot | None, list[BallInstance]]:
    name = bd_settings.collectible_name
    rows = {
        x.pk: x
        for x in BallInstance.objects.select_for_update(of=("self",))
        .filter(Q(pk=ball_instance_id) | Q(team_slot__player_id=player_id), player_id=player_id)
        .order_by("pk")
    }
    ball_instance = rows.pop(ball_instance_id, None)
    if ball_instance is None:
        raise Refusal(f"This {name} isn't yours anymore.")

    slot = TeamSlot.objects.filter(ball_instance=ball_instance, player_id=player_id).first()
    locked = ball_instance.locked
    if slot is None and locked is not None and locked + LOCK_DURATION > timezone.now():
        raise Refusal(f"This {name} is currently locked for a trade. Please try again later.")

    progress = InstanceProgress.objects.filter(ball_instance=ball_instance).first()
    if progress is None or progress.xp < MIN_SACRIFICE_XP:
        raise Refusal(f"This {name} doesn't have enough experience to sacrifice.")

    if not rows:
        if slot is not None:
            raise Refusal("You cannot sacrifice your only team member.")
        raise Refusal("Your team is empty, so nobody would receive the experience.")

    maxed = {
        x.ball_instance_id
        for x in InstanceProgress.objects.filter(ball_instance__in=rows)
        if x.level(team_settings) >= team_settings.max_level
    }
    learners = [x for x in rows.values() if x.pk not in maxed]
    if not learners:
        raise Refusal("Everyone else in your team is at the maximum level, so the experience would be lost.")
    return ball_instance, progress, slot, learners


@transaction.atomic
def check_sacrifice(ball_instance_id: int, player_id: int, team_settings: TeamSettings) -> bool:
    """Raise `Refusal` if this can't be sacrificed. Returns whether it is in the player's team."""
    return _prepare_sacrifice(ball_instance_id, player_id, team_settings)[2] is not None


@transaction.atomic
def sacrifice(ball_instance_id: int, player_id: int, team_settings: TeamSettings) -> int:
    """
    Revert a collectible's training and share its XP between the team members who can still level up.
    Checks everything again, since the player may have caught, traded or fired something while the
    prompt was up. Returns how much XP the team received.
    """
    ball_instance, progress, slot, learners = _prepare_sacrifice(ball_instance_id, player_id, team_settings)

    ratio = min(max(team_settings.sacrifice_ratio, 0.0), 1.0)
    given = share_xp(learners, int(progress.xp * ratio), team_settings)

    progress.revert(ball_instance)
    progress.delete()
    if slot is not None:
        slot.delete()
        ball_instance.locked = None
    ball_instance.save(update_fields=("health_bonus", "locked"))
    note_change(ball_instance.pk)
    return given
