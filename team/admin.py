from django.contrib import admin

from .models import CurrencyDrop, InstanceProgress, TeamSettings, TeamSlot


class CurrencyDropInline(admin.TabularInline):
    model = CurrencyDrop
    extra = 1


@admin.register(TeamSettings)
class TeamSettingsAdmin(admin.ModelAdmin):
    inlines = (CurrencyDropInline,)
    fieldsets = (
        (None, {"fields": ("team_size", "max_level", "base_xp", "hp_per_level")}),
        (
            "Catching",
            {
                "fields": (
                    "enable_catch_currency",
                    "enable_catch_xp",
                    "catch_xp_min",
                    "catch_xp_max",
                    "min_rarity_xp_multiplier",
                )
            },
        ),
        ("Sacrifice & reroll", {"fields": ("sacrifice_ratio", "reroll_cost")}),
    )

    def has_add_permission(self, request):
        # singleton: only allow adding if no instance exists yet
        return not TeamSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TeamSlot)
class TeamSlotAdmin(admin.ModelAdmin):
    list_display = ("player", "slot", "ball_instance")
    list_filter = ("slot",)
    search_fields = ("player__discord_id",)
    autocomplete_fields = ("player", "ball_instance")


@admin.register(InstanceProgress)
class InstanceProgressAdmin(admin.ModelAdmin):
    list_display = ("ball_instance", "xp", "applied_health_bonus")
    search_fields = ("ball_instance__id",)
    autocomplete_fields = ("ball_instance",)
