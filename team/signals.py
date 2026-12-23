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

from django.db.models import F, Max, Min
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from bd_models.models import Ball, BallInstance, Player

from .models import CurrencyDrop, TeamSettings
from .training import changed_recently, train_team

log = logging.getLogger("ballsdex.packages.team")


def _load_team_settings() -> TeamSettings:
    return TeamSettings.objects.first() or TeamSettings()


def _pick_currency_amount(team_settings: TeamSettings) -> int | None:
    drops = list(CurrencyDrop.objects.filter(settings=team_settings, weight__gt=0))
    if not drops:
        return None
    return random.choices(population=[d.amount for d in drops], weights=[d.weight for d in drops], k=1)[0]


def _rarity_multiplier(ball: Ball, team_settings: TeamSettings) -> float:
    """
    Scale catch XP by how rare `ball` is RELATIVE TO this instance's own enabled collectibles,
    rather than its raw rarity number. `Ball.rarity` is just a spawn weight with no fixed scale —
    different instances use wildly different conventions (whole numbers, 0-1 decimals, mixed
    ranges), so dividing by the raw value gives inconsistent, sometimes absurd results depending
    on which convention a self-hoster happens to use. Instead: the rarest enabled collectible on
    THIS instance always gets full XP (multiplier 1.0), the commonest gets the configured floor
    (min_rarity_xp_multiplier), and everything else is linearly interpolated between them.

    The reference range is taken over `rarity > 0` only. Some self-hosters keep a collectible
    `enabled=True` (still visible in completion) but set its rarity to 0 (or near-0) specifically
    so its spawn weight is zero and it can never actually be picked by the spawn algorithm. Such a
    ball can never be caught, so it should never define what "rarest catchable" means here — left
    in, it would drag the reference floor down and dilute the gradient for collectibles that can
    genuinely be caught.
    """
    bounds = Ball.enabled_objects.filter(rarity__gt=0).aggregate(max_r=Max("rarity"), min_r=Min("rarity"))
    max_r, min_r = bounds["max_r"], bounds["min_r"]
    if max_r is None or min_r is None or max_r <= min_r:
        # only one (or zero) distinct rarity value in use — nothing to scale relative to
        return 1.0

    floor = min(max(team_settings.min_rarity_xp_multiplier, 0.0), 1.0)
    rarity = ball.rarity if ball.rarity is not None else max_r  # unset -> treat as common
    rarity_fraction = (max_r - rarity) / (max_r - min_r)
    rarity_fraction = min(max(rarity_fraction, 0.0), 1.0)  # ball.rarity could be outside [min_r, max_r]
    return floor + (1.0 - floor) * rarity_fraction


def _handle_catch(instance: BallInstance) -> None:
    team_settings = _load_team_settings()
    if team_settings.pk is None:
        # No admin has ever saved a TeamSettings row — treat the package as unconfigured and
        # grant nothing automatically. Both reward types are gated on this uniformly; previously
        # only currency checked it, so XP was silently dispersed using hardcoded model defaults
        # on instances nobody had actually opted into this package's economy on.
        return

    if team_settings.enable_catch_currency:
        amount = _pick_currency_amount(team_settings)
        if amount:
            Player.objects.filter(pk=instance.player_id).update(money=F("money") + amount)

    if not team_settings.enable_catch_xp:
        return

    multiplier = _rarity_multiplier(instance.ball, team_settings)
    lowest, highest = sorted((team_settings.catch_xp_min, team_settings.catch_xp_max))
    total_xp = max(1, int(random.randint(lowest, highest) * multiplier))
    train_team(instance.player_id, total_xp, team_settings)


@receiver(pre_save, sender=BallInstance)
def keep_recent_stats(sender, instance: BallInstance, update_fields=None, **kwargs) -> None:
    """
    Keep training, a sacrifice or a reroll from being undone by an old copy of the collectible, see
    `training.RECENT_SECONDS`. Only saves of every field are concerned, and only in the bot: the
    admin panel is another process, where nothing is ever noted as changed.
    """
    if update_fields is not None or instance.pk is None or not changed_recently(instance.pk):
        return
    stats = BallInstance.all_objects.filter(pk=instance.pk).values("health_bonus", "attack_bonus").first()
    if stats:
        instance.health_bonus = stats["health_bonus"]
        instance.attack_bonus = stats["attack_bonus"]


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
