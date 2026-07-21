"""
The catch hook.

v3 dispatches no dedicated "catch" event, so there is no clean place to plug in catch rewards
without forking the catch view. Instead we listen for `BallInstance` creation: the only two
places a `BallInstance` is ever created are the catch view (which sets `spawned_time`) and the
admin `/balls give` command (which does not). Core itself relies on the same discriminator
(`spawned_time__isnull=False` means "genuinely caught") in `ballsdex/packages/admin/info.py`.

This receiver runs synchronously, inside the sync thread Django's async ORM (`acreate`) already
uses to perform the actual `INSERT`, so plain sync ORM calls (including `F()` expressions) here
are correct and safe. A failure in reward processing must never break catching itself, so the
whole body is wrapped in try/except and logged.
"""

import logging
import random

from django.db.models import F
from django.db.models.signals import post_save
from django.dispatch import receiver

from bd_models.models import BallInstance, Player

from .models import CurrencyDrop, InstanceProgress, TeamSettings, TeamSlot

log = logging.getLogger("ballsdex.packages.team")


def _load_team_settings() -> TeamSettings:
    return TeamSettings.objects.first() or TeamSettings()


def _pick_currency_amount(team_settings: TeamSettings) -> int | None:
    drops = list(CurrencyDrop.objects.filter(settings=team_settings))
    if not drops:
        return None
    return random.choices(population=[d.amount for d in drops], weights=[d.weight for d in drops], k=1)[0]


def _handle_catch(instance: BallInstance) -> None:
    team_settings = _load_team_settings()

    if team_settings.enable_catch_currency and team_settings.pk is not None:
        amount = _pick_currency_amount(team_settings)
        if amount:
            Player.objects.filter(pk=instance.player_id).update(money=F("money") + amount)

    if not team_settings.enable_catch_xp:
        return

    slots = list(TeamSlot.objects.filter(player_id=instance.player_id).select_related("ball_instance"))
    if not slots:
        return

    rarity = instance.ball.rarity or 1.0
    base_amount = random.randint(team_settings.catch_xp_min, team_settings.catch_xp_max)
    total_xp = max(1, int(base_amount / rarity))
    share = total_xp // len(slots)
    if share <= 0:
        return

    for slot in slots:
        member = slot.ball_instance
        progress, _ = InstanceProgress.objects.get_or_create(ball_instance=member)
        progress.add_xp(member, share, team_settings)
        progress.save(update_fields=("xp", "applied_health_bonus"))
        member.save(update_fields=("health_bonus",))


@receiver(post_save, sender=BallInstance)
def on_ball_instance_saved(sender, instance: BallInstance, created: bool, **kwargs) -> None:
    if not created or instance.spawned_time is None:
        # Not a genuine catch (e.g. admin /balls give, which never sets spawned_time) —
        # ignore. This is the exact same discriminator core uses to identify real catches.
        return
    try:
        _handle_catch(instance)
    except Exception:
        log.exception("Failed to process team rewards for a catch (ball_instance pk=%s)", instance.pk)
