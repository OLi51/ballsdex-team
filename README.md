# ballsdex-team

An RPG style team & leveling system for [Ballsdex](https://github.com/Ballsdex-Team/BallsDex-DiscordBot)
v3. Players hire collectibles into a team, catching disperses currency and XP to that team,
XP levels up a collectible's HP through training, and a stat reroll lets you gamble on a new ATK
roll. Built entirely as an external package — no core files are modified.

## Commands

- `/team hire <collectible> <slot>` — hire a collectible into a team slot. Locks it for trade, so it can't be
  one that is already in an open trade or donation.
- `/team fire <slot>` — fire whatever is in that slot. Unlocks it.
- `/team disband` — fire everything at once.
- `/team sacrifice <collectible>` — give up a collectible's accumulated XP (a % of it, back to
  the team members who can still level up) in exchange for reverting all HP gained from training.
  Does not delete the collectible, and firing happens automatically if it was a team member. Refused
  if nobody could use the XP, or during a trade or donation.
- `/team view` — see your team's slots, levels, and progress to the next level.
- `/team info <collectible>` — see the level/XP/training bonus of any of your collectibles, team
  member or not (core's card display can't be extended by a package, so this is the substitute).
- `/stats reroll <collectible>` — spend currency to reroll a collectible's attack stat within the
  configured bonus range. Refuses collectibles that are locked or in a team.

## How catching pays out

There is no core "catch" event to hook into, so this package listens for `BallInstance` creation
and reacts only when `spawned_time` is set — the same signal core itself uses internally to mean
"this was actually caught", as opposed to e.g. an admin `/balls give`. On every genuine catch:

- The catcher is credited a random currency amount (configurable drop table, weighted).
- XP (scaled down by the caught collectible's rarity) is split evenly across the catcher's team,
  leveling up members as thresholds are crossed. Leveling raises `health_bonus`, so training is
  visible right on the card — the exact amount added is tracked separately so it can be reverted
  exactly on sacrifice.

## Installation

Add this to your instance's `config/extra.toml`:

```toml
[[ballsdex.packages]]
location = "git+https://github.com/OLi51/ballsdex-team.git@v1.1.3"
path = "team"
enabled = true
```

Then `docker compose build` and run migrations as usual (they run automatically on `docker compose up`).

## Configuration

Everything lives under **Team settings** in the admin panel, including the currency drop table
(amount + relative weight, edited inline): team size, max level, XP curve base, HP gained per
level, catch XP range, sacrifice payout ratio, reroll cost, and toggles to disable catch currency
or catch XP independently. Nothing is required to start — sane defaults are used automatically
even before a settings row is created.

This package reuses Ballsdex's native currency (`Player.money`) — set `currency_name` in the
core Settings for it to show up in `/money balance`, etc. No separate currency model is created.

## License

MIT, see `LICENSE`.
