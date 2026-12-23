from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models

from bd_models.models import BallInstance, Player


def xp_thresholds(max_level: int, base_xp: int) -> list[int]:
    """
    Total XP required to *reach* each level, index 0 is the threshold for level 2, etc.
    The last entry is the threshold for `max_level`. Levels double the XP requirement each
    step, starting at `base_xp`.
    """
    thresholds: list[int] = []
    total = 0
    for i in range(1, max(max_level, 1)):
        total += base_xp * (2 ** (i - 1))
        thresholds.append(total)
    return thresholds


def level_for_xp(xp: int, max_level: int, base_xp: int) -> int:
    thresholds = xp_thresholds(max_level, base_xp)
    for i, threshold in enumerate(thresholds, start=1):
        if xp < threshold:
            return i
    return max_level


def xp_progress_for(xp: int, max_level: int, base_xp: int) -> tuple[int, int]:
    """Return (xp earned since previous level, xp needed for the current level)."""
    thresholds = xp_thresholds(max_level, base_xp)
    level = level_for_xp(xp, max_level, base_xp)
    if level >= max_level:
        return (xp, 0)
    prev = thresholds[level - 2] if level > 1 else 0
    return (xp - prev, thresholds[level - 1] - prev)


class TeamSettings(models.Model):
    """
    Singleton configuration for the team package, editable from the admin panel instead of
    being hardcoded in the source.
    """

    team_size = models.PositiveSmallIntegerField(default=3, help_text="Number of slots in a player's team.")
    max_level = models.PositiveIntegerField(
        default=15, help_text="Maximum level a team member's training can reach."
    )
    base_xp = models.PositiveIntegerField(
        default=10,
        help_text="XP required for level 2. Each subsequent level doubles the requirement, so the "
        "cap is derived from this and max_level rather than hardcoded.",
    )
    hp_per_level = models.PositiveIntegerField(
        default=15, help_text="Health bonus (%) added to a collectible's card each time it levels up."
    )
    reroll_cost = models.PositiveIntegerField(
        default=1000, help_text="Currency cost of rerolling a collectible's attack stat via /stats reroll."
    )
    catch_xp_min = models.PositiveIntegerField(
        default=250, help_text="Minimum total XP awarded to the team on a catch (before rarity scaling)."
    )
    catch_xp_max = models.PositiveIntegerField(
        default=1500, help_text="Maximum total XP awarded to the team on a catch (before rarity scaling)."
    )
    min_rarity_xp_multiplier = models.FloatField(
        default=0.2,
        help_text="Rarity scaling is relative to THIS instance's own enabled collectibles, not the raw rarity "
        "number (whose scale varies wildly between instances). The rarest enabled collectible always grants "
        "full XP; this sets the floor fraction the commonest enabled collectible still grants (e.g. 0.2 = "
        "always at least 20% of a roll, so common catches still contribute something). 0-1.",
    )
    sacrifice_ratio = models.FloatField(
        default=0.8, help_text="Fraction (0-1) of a sacrificed collectible's XP given back to the team."
    )
    enable_catch_currency = models.BooleanField(
        default=True, help_text="Whether catching awards currency (via the configured Currency drops)."
    )
    enable_catch_xp = models.BooleanField(
        default=True, help_text="Whether catching disperses XP across the catcher's team."
    )

    class Meta:
        db_table = "team_config"
        verbose_name_plural = "Team settings"

    def __str__(self) -> str:
        return "Team settings"

    def clean(self) -> None:
        errors = {}
        if None not in (self.catch_xp_min, self.catch_xp_max) and self.catch_xp_min > self.catch_xp_max:
            errors["catch_xp_min"] = "The minimum can't be above the maximum."
        if self.sacrifice_ratio is not None and not 0 <= self.sacrifice_ratio <= 1:
            errors["sacrifice_ratio"] = "This must be between 0 and 1."
        if errors:
            raise ValidationError(errors)

    def level_for(self, xp: int) -> int:
        return level_for_xp(xp, self.max_level, self.base_xp)

    def xp_progress_for(self, xp: int) -> tuple[int, int]:
        return xp_progress_for(xp, self.max_level, self.base_xp)


class CurrencyDrop(models.Model):
    """A possible currency reward on catch, picked at random weighted by `weight`."""

    settings = models.ForeignKey(TeamSettings, on_delete=models.CASCADE, related_name="currency_drops")
    amount = models.PositiveIntegerField(help_text="Currency amount awarded.")
    weight = models.PositiveIntegerField(help_text="Relative weight for random selection (higher = more common).")

    class Meta:
        db_table = "team_currency_drop"
        ordering = ("amount",)

    def __str__(self) -> str:
        return f"{self.amount} (weight {self.weight})"


class TeamSlot(models.Model):
    """
    One occupied slot in a player's team. The OneToOne on `ball_instance` makes it impossible,
    at the database level, for the same collectible to occupy two slots (whether for the same
    player or, since ownership is required to hire, any player).
    """

    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name="team_slots")
    slot = models.PositiveSmallIntegerField(help_text="Slot number (1-indexed).")
    ball_instance = models.OneToOneField(BallInstance, on_delete=models.CASCADE, related_name="team_slot")

    class Meta:
        db_table = "team_slot"
        unique_together = ("player", "slot")
        ordering = ("player", "slot")

    def __str__(self) -> str:
        return f"{self.player} slot {self.slot}: {self.ball_instance}"


class InstanceProgress(models.Model):
    """
    Leveling progress for a single `BallInstance`. `applied_health_bonus` records exactly how
    much was added to `BallInstance.health_bonus` via level-ups, so sacrificing (or otherwise
    resetting) a collectible can revert that bonus precisely instead of recomputing it.
    """

    ball_instance = models.OneToOneField(BallInstance, on_delete=models.CASCADE, related_name="team_progress")
    xp = models.PositiveIntegerField(default=0, help_text="Total accumulated experience.")
    applied_health_bonus = models.PositiveIntegerField(
        default=0, help_text="Total health_bonus added to the collectible via level-ups so far."
    )

    class Meta:
        db_table = "team_instance_progress"
        verbose_name_plural = "Instance progress"

    def __str__(self) -> str:
        return f"{self.ball_instance} ({self.xp} XP)"

    def level(self, settings: TeamSettings) -> int:
        return settings.level_for(self.xp)

    def xp_progress(self, settings: TeamSettings) -> tuple[int, int]:
        return settings.xp_progress_for(self.xp)

    def add_xp(self, ball_instance: BallInstance, amount: int, settings: TeamSettings) -> int:
        """
        Add XP, applying level-up effects (bumping `ball_instance.health_bonus` and recording
        exactly how much was applied) in memory. Does NOT save either object — the caller is
        responsible for persisting both `self` and `ball_instance` afterwards.

        `ball_instance` is taken explicitly rather than read off `self.ball_instance`: Django's
        FK descriptor silently returns a *different* Python object than whatever the caller
        already holds whenever the related object wasn't select_related (e.g. after
        `.filter(ball_instance=x).first()`, or after any `refresh_from_db()` on `self`), which
        would otherwise mutate a throwaway instance the caller never saves. Always pass the same
        object you intend to persist afterwards.

        Returns the number of levels gained (0 if none, e.g. already at max level).
        """
        if amount <= 0:
            return 0
        old_level = self.level(settings)
        if old_level >= settings.max_level:
            return 0
        self.xp += amount
        new_level = min(self.level(settings), settings.max_level)
        levels_gained = new_level - old_level
        if levels_gained > 0:
            gained_bonus = levels_gained * settings.hp_per_level
            self.applied_health_bonus += gained_bonus
            ball_instance.health_bonus += gained_bonus
        return levels_gained

    def revert(self, ball_instance: BallInstance) -> int:
        """
        Undo all training: subtract exactly what was applied from `ball_instance.health_bonus`
        and reset xp. Returns the health_bonus amount that was reverted. Does NOT save either
        object. See `add_xp` for why `ball_instance` must be passed explicitly rather than read
        off `self.ball_instance`.
        """
        reverted = self.applied_health_bonus
        ball_instance.health_bonus -= reverted
        self.xp = 0
        self.applied_health_bonus = 0
        return reverted
