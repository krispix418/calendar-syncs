# Gym Workout Calendar Scheduler

Schedules a light, Pilates-meets-strength routine as morning Google Calendar events, around your Solidcore classes and your busiest days.

## How it works

- **4 sessions a week to start (set `sessions_per_week` to 5 to ramp up), about 40 min each.** Each session is warm-up, a main block, a Stairmaster finish and a cooldown.
- **Mornings.** Sessions start at 8:00am. If something is booked, the session moves to the nearest free slot between 7:30 and 10:00am (ties go to the later start). If nothing fits, that day is skipped and listed in the run summary.
- **Rest days are your busiest days.** Each week, the days with the most booked hours become rest days (7 minus `sessions_per_week`, so 3). All-day, declined and "free" events don't count, and neither do gym or Solidcore events. A partial week gets a proportional share (4 days left means 1 rest day). When days tie, the weekday order in `rest_day_tiebreak` decides, which also covers months you schedule before your calendar fills up. Re-run closer to the month to re-pick rest days from what's actually booked.
- **Solidcore days get a short Stairmaster finisher.** They are never picked as rest days. 20 min: a quick warm-up, 15 min on the Stairmaster and a stretch. For an evening or midday class it goes in the morning slot. For a morning class (starts before noon) it goes 30 min after class ends.
- **Vacation days are skipped.** Any multi-day all-day event counts as a vacation, including reminders, unless its exact title is listed in `not_vacation_titles`.
- **Themes rotate by date.** The theme is picked from the calendar date, so re-running never reshuffles your week, and two back-to-back days never repeat a theme.
- **Nothing is tracked.** Pick whatever load feels like a 5-6 out of 10. There is no weight progression and no deload.

## Themes

| Theme | Feel | Stairmaster |
|---|---|---|
| Core + Glutes | Goblet squats, dumbbell hip thrusts, bridges, Pilates core | 15 min |
| Legs + Hamstrings | Kettlebell and dumbbell lower body with Romanian deadlifts | 10 min |
| Back + Shoulders | Rows, shoulder press, lateral raises, easy triceps | 15 min |
| Flow + Mobility | Easy day: mobility flow plus beginner dragon squats | 20 min |
| Pilates Burn | Slow-tempo legs, hamstring bridges, crunches and planks | 15 min |

Exercises use dumbbells, kettlebells and bodyweight (no bands, no barbell squats). Every exercise lists swaps in the event description ("Swap if busy: ...") that never need a machine, so a taken machine just means switching moves.

## Usage

```bash
cd gym-split-scheduler
source ../venv/bin/activate

# Preview without touching the calendar
python workout_scheduler.py --month 2026-12 --dry-run

# Schedule the month
python workout_scheduler.py --month 2026-12
```

Re-running a month deletes the gym events the scheduler created from now onward and recreates them. Sessions that have already started are never deleted. `run_gym_sync.sh` schedules next month and can be used from cron.

Events created by this scheduler carry a private marker (`gymScheduler`), so cleanup never touches anything else. Events from the previous program (Upper Push, Upper Pull, Lower Body - Hamstrings, Lower Body - Quads, Cardio Session - Post Solidcore) are recognized by exact title and replaced too.

## Configuration

Everything lives in `workout_plan.json`.

| Key | What it does |
|---|---|
| `schedule.sessions_per_week` | Target sessions per week; the rest become rest days |
| `schedule.preferred_start` / `earliest_start` / `latest_start` | The morning window (`HH:MM`) |
| `schedule.slot_step_minutes` | Granularity when sliding to a free slot |
| `schedule.solidcore_buffer_minutes` | Gap between a morning class and the finisher |
| `schedule.solidcore_search_minutes` | How far after a class the finisher may slide |
| `schedule.location` | Event location (the building gym) |
| `schedule.rest_day_tiebreak` | Weekday order used when days are equally busy |
| `schedule.not_vacation_titles` | Multi-day all-day event titles that should not block workouts |
| `schedule.solidcore_keywords` | Title words that mark an event as a Solidcore class |
| `theme_order` | Rotation order of the themes |
| `themes` / `solidcore_day_finisher` | Exercises, swaps, cues and timings. Session length is the sum of its section minutes |

Event titles read like "Core + Glutes · 40 min" and are color-coded per theme.

## Troubleshooting

- **A Solidcore class isn't being detected:** add a word from its title to `solidcore_keywords`.
- **Authentication errors:** the scripts share `../credentials.json` and `../token.json`. Delete `../token.json` to re-authenticate.
- **A day has no session:** check the summary at the end of the run. Rest days list their booked hours, and skipped days list the reason.
- **A day is missing because of a reminder:** multi-day all-day events are treated as vacations.
- **Logs:** `gym_sync.log`.

## Dependencies

Shared with the parent project: google-auth, google-auth-oauthlib, google-auth-httplib2, google-api-python-client, pytz.
