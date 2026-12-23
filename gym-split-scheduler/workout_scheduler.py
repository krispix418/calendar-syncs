#!/usr/bin/env python3
"""
Gym Workout Calendar Scheduler (Pilates x Strength)

Generates a month of morning gym sessions as Google Calendar events:
- Themes and exercises come from workout_plan.json
- Each week, the busiest days become rest days
- Sessions start around 8am and slide to the nearest free slot
- On Solidcore days a short core + mobility finisher is scheduled instead

Usage:
    python workout_scheduler.py --month YYYY-MM [--dry-run]
"""

import sys
import os
import json
import argparse
import logging
from datetime import datetime, timedelta, date, time
from calendar import monthrange
import pytz

# Add parent directory to path to import auth module
sys.path.append('..')

from googleapiclient.discovery import build


def authenticate():
    """
    Authenticate with Google Calendar API.
    Changes to parent directory to access credentials.json and token.json,
    then returns to original directory.

    Returns:
        credentials: Google API credentials object
    """
    original_dir = os.getcwd()

    try:
        parent_dir = os.path.dirname(original_dir)
        os.chdir(parent_dir)

        from auth import get_credentials
        return get_credentials()
    finally:
        os.chdir(original_dir)


EASTERN = pytz.timezone('US/Eastern')
CALENDAR_ID = 'primary'

# Private extended property stamped on every event this script creates
GYM_MARKER_KEY = 'gymScheduler'

# Titles from the previous program, so re-running replaces events it created
LEGACY_GYM_TITLES = {
    'Upper Push',
    'Upper Pull',
    'Lower Body - Hamstrings',
    'Lower Body - Quads',
    'Cardio Session - Post Solidcore',
}

WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('gym_sync.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


def load_json(filepath):
    """Load and parse a JSON file."""
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"File not found: {filepath}")

    with open(filepath, 'r') as f:
        return json.load(f)


def date_key(day):
    """Format a date as YYYY-MM-DD."""
    return day.strftime('%Y-%m-%d')


def at(day, clock):
    """Timezone-aware datetime for a date and a time of day."""
    return EASTERN.localize(datetime.combine(day, clock))


def parse_clock(value):
    """Parse 'HH:MM' into a time."""
    return datetime.strptime(value, '%H:%M').time()


def parse_event_dt(value):
    """Parse a Google Calendar dateTime string into Eastern time."""
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(EASTERN)


def get_month_calendar_events(service, year, month):
    """Fetch all calendar events for a given month."""
    _, last_day = monthrange(year, month)
    time_min = at(date(year, month, 1), time(0, 0)).isoformat()
    time_max = at(date(year, month, last_day), time(23, 59, 59)).isoformat()

    logger.info(f"Fetching calendar events from {time_min} to {time_max}")

    events_result = service.events().list(
        calendarId=CALENDAR_ID,
        timeMin=time_min,
        timeMax=time_max,
        singleEvents=True,
        orderBy='startTime',
        maxResults=2500
    ).execute()

    events = events_result.get('items', [])
    logger.info(f"Found {len(events)} total events in calendar for {year}-{month:02d}")
    return events


def is_gym_event(event):
    """True for events created by this scheduler (or by the previous program)."""
    private = event.get('extendedProperties', {}).get('private', {})
    return private.get(GYM_MARKER_KEY) == 'true' or event.get('summary', '') in LEGACY_GYM_TITLES


def is_solidcore_event(event, keywords):
    """True if the event title looks like a Solidcore class."""
    title = event.get('summary', '').lower()
    return any(keyword in title for keyword in keywords)


def identify_solidcore_classes(events, keywords):
    """
    Find timed Solidcore classes.

    Returns:
        dict: {date_string: {'start_time', 'end_time'}} using the first class of each day
    """
    solidcore_schedule = {}

    for event in events:
        if is_gym_event(event) or not is_solidcore_event(event, keywords):
            continue

        # All-day events (like a "cancel Solidcore" reminder) are not classes
        if 'dateTime' not in event['start'] or 'dateTime' not in event['end']:
            continue

        start_dt = parse_event_dt(event['start']['dateTime'])
        end_dt = parse_event_dt(event['end']['dateTime'])
        key = date_key(start_dt)

        if key not in solidcore_schedule:
            solidcore_schedule[key] = {'start_time': start_dt, 'end_time': end_dt}
            logger.info(f"Solidcore class found: {key} at {start_dt.strftime('%H:%M')}")

    logger.info(f"Total Solidcore classes identified: {len(solidcore_schedule)}")
    return solidcore_schedule


def identify_vacation_days(events, ignore_titles=()):
    """
    Find dates covered by multi-day all-day events (assumed to be vacation/travel).

    Returns:
        set: Date strings (YYYY-MM-DD) to skip when scheduling
    """
    vacation_days = set()
    ignored = {title.strip().lower() for title in ignore_titles}

    for event in events:
        start = event.get('start', {})
        end = event.get('end', {})

        if 'date' not in start or 'dateTime' in start:
            continue

        start_date = date.fromisoformat(start['date'])
        end_date = date.fromisoformat(end['date'])  # exclusive end in Google Calendar

        if (end_date - start_date).days <= 1:
            continue

        title = event.get('summary', 'Unknown')
        if title.strip().lower() in ignored:
            logger.info(f"Not treating as vacation: \"{title}\"")
            continue

        current = start_date
        while current < end_date:
            vacation_days.add(date_key(current))
            logger.info(f"Vacation day found: {date_key(current)} (event: \"{title}\")")
            current += timedelta(days=1)

    logger.info(f"Total vacation days identified: {len(vacation_days)}")
    return vacation_days


def build_day_index(events, solidcore_keywords):
    """
    Map each date to the timed events that occupy it.

    Returns:
        dict: {date_string: [(start, end, counts_as_busy), ...]}
              Gym events, all-day, declined, cancelled and "free" events are ignored.
              Solidcore classes block time but don't count toward how busy a day is.
    """
    index = {}

    for event in events:
        start = event.get('start', {})
        end = event.get('end', {})

        if 'dateTime' not in start or 'dateTime' not in end:
            continue
        if event.get('status') == 'cancelled' or event.get('transparency') == 'transparent':
            continue
        if is_gym_event(event):
            continue
        if any(a.get('self') and a.get('responseStatus') == 'declined'
               for a in event.get('attendees', [])):
            continue

        counts_as_busy = not is_solidcore_event(event, solidcore_keywords)
        event_start = parse_event_dt(start['dateTime'])
        event_end = parse_event_dt(end['dateTime'])

        # Clip to each calendar day the event touches
        day = event_start.date()
        while day <= event_end.date():
            seg_start = max(event_start, at(day, time(0, 0)))
            seg_end = min(event_end, at(day + timedelta(days=1), time(0, 0)))
            if seg_end > seg_start:
                index.setdefault(date_key(day), []).append((seg_start, seg_end, counts_as_busy))
            day += timedelta(days=1)

    return index


def busy_minutes(day_index, key):
    """Minutes of non-Solidcore timed events on a date."""
    return sum(
        int((end - start).total_seconds() // 60)
        for start, end, counts in day_index.get(key, [])
        if counts
    )


def choose_rest_days(candidate_days, day_index, rest_per_week, tiebreak_order, protected=()):
    """
    Pick the busiest days of each week as rest days.

    A partial week gets a proportional share of rest days. Ties go to
    whichever weekday comes first in tiebreak_order. Dates in `protected`
    (Solidcore days) are never picked.

    Returns:
        dict: {date_string: busy_minutes} for the chosen rest days
    """
    weeks = {}
    for day in candidate_days:
        weeks.setdefault(day - timedelta(days=day.weekday()), []).append(day)

    def tiebreak_rank(day):
        name = WEEKDAYS[day.weekday()]
        return tiebreak_order.index(name) if name in tiebreak_order else len(tiebreak_order)

    rest_days = {}
    for _, days in sorted(weeks.items()):
        quota = (rest_per_week * len(days)) // 7
        eligible = [d for d in days if date_key(d) not in protected]
        ranked = sorted(eligible, key=lambda d: (-busy_minutes(day_index, date_key(d)), tiebreak_rank(d)))
        for day in ranked[:quota]:
            rest_days[date_key(day)] = busy_minutes(day_index, date_key(day))

    return rest_days


def find_slot(duration, preferred, earliest, latest, step, busy, now):
    """
    Find the free start time closest to `preferred` (later wins ties).

    Returns:
        tuple: (start_datetime or None, reason or None)
    """
    starts = []
    cursor = earliest
    while cursor <= latest:
        starts.append(cursor)
        cursor += timedelta(minutes=step)

    starts.sort(key=lambda s: (abs((s - preferred).total_seconds()), -s.timestamp()))

    upcoming = [s for s in starts if s > now]
    if not upcoming:
        return None, 'window already passed'

    for start in upcoming:
        end = start + timedelta(minutes=duration)
        if not any(start < b_end and b_start < end for b_start, b_end, _ in busy):
            return start, None

    return None, 'no free slot'


def session_minutes(definition):
    """Total length of a session: warm-up + main + Stairmaster + cooldown."""
    return sum(
        definition[part]['minutes']
        for part in ('warmup', 'main', 'stairmaster', 'cooldown')
        if part in definition
    )


def build_schedule(year, month, start_day, plan, solidcore_schedule, vacation_days, day_index, now):
    """
    Build the month's sessions.

    Returns:
        tuple: (sessions, rest_days, skipped)
            sessions: list of dicts with date, kind, definition, start_time, duration_minutes
            rest_days: {date_string: busy_minutes}
            skipped: list of (date_string, reason)
    """
    cfg = plan['schedule']
    order = plan['theme_order']
    step = cfg['slot_step_minutes']
    buffer = timedelta(minutes=cfg['solidcore_buffer_minutes'])
    search = timedelta(minutes=cfg['solidcore_search_minutes'])

    _, last_day = monthrange(year, month)
    all_days = [date(year, month, d) for d in range(start_day, last_day + 1)]

    candidate_days = []
    for day in all_days:
        if date_key(day) in vacation_days:
            logger.info(f"Skipping vacation day: {date_key(day)}")
        else:
            candidate_days.append(day)

    rest_days = choose_rest_days(
        candidate_days,
        day_index,
        7 - cfg['sessions_per_week'],
        cfg['rest_day_tiebreak'],
        protected=set(solidcore_schedule)
    )

    sessions = []
    skipped = []

    for day in candidate_days:
        key = date_key(day)

        if key in rest_days:
            logger.info(f"Rest day: {key} ({rest_days[key] / 60:.1f}h booked)")
            continue

        busy = day_index.get(key, [])
        solidcore = solidcore_schedule.get(key)

        if solidcore:
            kind = 'finisher'
            definition = plan['solidcore_day_finisher']
        else:
            kind = 'theme'
            definition = plan['themes'][order[day.toordinal() % len(order)]]

        duration = session_minutes(definition)

        if solidcore and solidcore['start_time'].hour < 12:
            # Morning class: finisher goes right after it
            earliest = solidcore['end_time'] + buffer
            start, reason = find_slot(duration, earliest, earliest, earliest + search, step, busy, now)
        else:
            start, reason = find_slot(
                duration,
                at(day, parse_clock(cfg['preferred_start'])),
                at(day, parse_clock(cfg['earliest_start'])),
                at(day, parse_clock(cfg['latest_start'])),
                step,
                busy,
                now
            )

        if start is None:
            logger.info(f"Skipped {key}: {reason}")
            skipped.append((key, reason))
            continue

        sessions.append({
            'date': day,
            'kind': kind,
            'definition': definition,
            'start_time': start,
            'duration_minutes': duration
        })
        logger.info(f"Scheduled {definition['name']} on {key} at {start.strftime('%H:%M')} ({duration} min)")

    return sessions, rest_days, skipped


def format_description(definition, effort_note):
    """Build the multiline calendar description for a session."""
    total = session_minutes(definition)

    lines = [
        f"🔥 {definition['name'].upper()}",
        f"Focus: {definition['focus']}",
        f"Total: {total} min",
        f"Effort: {effort_note}",
        ""
    ]

    warmup = definition['warmup']
    lines.append(f"⏱️ WARM-UP ({warmup['minutes']} min):")
    lines.extend(f"• {step}" for step in warmup['steps'])
    lines.append("")

    if 'main' in definition:
        main = definition['main']
        lines.append(f"💪 MAIN BLOCK ({main['minutes']} min):")
        lines.append("")
        for i, exercise in enumerate(main['exercises'], 1):
            lines.append(f"{i}. {exercise['name']}: {exercise['prescription']}")
            lines.append(f"   Swap if busy: {' | '.join(exercise['swaps'])}")
            lines.append(f"   → {exercise['cue']}")
            lines.append("")

    if 'stairmaster' in definition:
        stairs = definition['stairmaster']
        lines.append(f"🏃 STAIRMASTER ({stairs['minutes']} min):")
        lines.append(stairs['note'])
        lines.append("")

    cooldown = definition['cooldown']
    lines.append(f"🧘 COOLDOWN ({cooldown['minutes']} min):")
    lines.extend(f"• {step}" for step in cooldown['steps'])

    return '\n'.join(lines)


def delete_gym_events(service, events, cutoff, dry_run=False):
    """
    Delete gym events that start at or after `cutoff`.

    Returns:
        int: Number of events deleted (or that would be deleted)
    """
    to_delete = []

    for event in events:
        if not is_gym_event(event) or 'dateTime' not in event['start']:
            continue

        if parse_event_dt(event['start']['dateTime']) < cutoff:
            continue

        to_delete.append(event)
        prefix = "[DRY RUN] Would delete" if dry_run else "Deleting"
        logger.info(f"{prefix}: {event.get('summary')} on {event['start']['dateTime']}")

    if not dry_run:
        for event in to_delete:
            try:
                service.events().delete(calendarId=CALENDAR_ID, eventId=event['id']).execute()
            except Exception as e:
                logger.error(f"Error deleting event {event.get('summary')}: {e}")

    logger.info(f"{'[DRY RUN] Would delete' if dry_run else 'Deleted'} {len(to_delete)} gym events")
    return len(to_delete)


def create_calendar_event(service, session, plan, dry_run=False):
    """Create one session as a Google Calendar event."""
    definition = session['definition']
    title = f"{definition['name']} · {session['duration_minutes']} min"
    start = session['start_time']

    if dry_run:
        logger.info(f"[DRY RUN] Would create event: {title} on {start.strftime('%Y-%m-%d %H:%M')}")
        return None

    event = {
        'summary': title,
        'description': format_description(definition, plan['program_info']['effort_note']),
        'location': plan['schedule']['location'],
        'colorId': definition['color_id'],
        'start': {'dateTime': start.isoformat(), 'timeZone': 'America/New_York'},
        'end': {
            'dateTime': (start + timedelta(minutes=session['duration_minutes'])).isoformat(),
            'timeZone': 'America/New_York',
        },
        'extendedProperties': {'private': {GYM_MARKER_KEY: 'true'}},
    }

    try:
        created = service.events().insert(calendarId=CALENDAR_ID, body=event).execute()
        logger.info(f"Created event: {title} on {start.strftime('%Y-%m-%d %H:%M')}")
        return created
    except Exception as e:
        logger.error(f"Error creating event {title}: {e}")
        return None


def main():
    parser = argparse.ArgumentParser(
        description='Generate gym workout calendar events for a month'
    )
    parser.add_argument(
        '--month',
        required=True,
        help='Target month in YYYY-MM format (e.g., 2026-12)'
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Preview what would be created without changing the calendar'
    )
    args = parser.parse_args()

    try:
        year, month = map(int, args.month.split('-'))
        if not (1 <= month <= 12):
            raise ValueError("Month must be between 1 and 12")
    except ValueError:
        logger.error(f"Invalid month format: {args.month}. Use YYYY-MM format (e.g., 2026-12)")
        sys.exit(1)

    dry_run = args.dry_run

    logger.info("=" * 70)
    logger.info(f"GYM WORKOUT CALENDAR SCHEDULER - {year}-{month:02d}")
    if dry_run:
        logger.info("[DRY RUN MODE - No changes will be made]")
    logger.info("=" * 70)

    try:
        logger.info("\n1. SETUP")
        logger.info("-" * 70)
        service = build('calendar', 'v3', credentials=authenticate())
        plan = load_json('workout_plan.json')
        logger.info(f"Program: {plan['program_info']['name']}")

        logger.info("\n2. CALENDAR ANALYSIS")
        logger.info("-" * 70)
        events = get_month_calendar_events(service, year, month)
        keywords = plan['schedule']['solidcore_keywords']
        solidcore_schedule = identify_solidcore_classes(events, keywords)
        vacation_days = identify_vacation_days(events, plan['schedule'].get('not_vacation_titles', []))
        day_index = build_day_index(events, keywords)

        now = datetime.now(EASTERN)
        if year == now.year and month == now.month:
            start_day = now.day
            logger.info(f"Current month detected — scheduling from day {start_day} onwards")
        else:
            start_day = 1
            logger.info("Future month — scheduling full month from day 1")

        logger.info("\n3. GENERATE SCHEDULE")
        logger.info("-" * 70)
        sessions, rest_days, skipped = build_schedule(
            year, month, start_day, plan, solidcore_schedule, vacation_days, day_index, now
        )

        logger.info("\n4. DELETE EXISTING GYM EVENTS")
        logger.info("-" * 70)
        # Never delete a session that has already started
        cutoff = max(at(date(year, month, start_day), time(0, 0)), now)
        deleted_count = delete_gym_events(service, events, cutoff, dry_run)

        logger.info("\n5. CREATE CALENDAR EVENTS")
        logger.info("-" * 70)
        created_count = 0
        for session in sessions:
            event = create_calendar_event(service, session, plan, dry_run)
            if event or dry_run:
                created_count += 1

        finisher_count = sum(1 for s in sessions if s['kind'] == 'finisher')

        logger.info("\n6. SUMMARY")
        logger.info("=" * 70)
        logger.info(f"Month: {year}-{month:02d}")
        logger.info(f"Solidcore classes found: {len(solidcore_schedule)}")
        logger.info(f"Vacation days skipped: {len(vacation_days)}")
        logger.info(f"Gym events deleted: {deleted_count}")
        logger.info(f"Sessions created: {created_count} "
                    f"({created_count - finisher_count} themed, {finisher_count} Solidcore-day finishers)")
        if rest_days:
            rest_text = ', '.join(f"{k} ({m / 60:.1f}h)" for k, m in sorted(rest_days.items()))
            logger.info(f"Rest days (busiest of each week): {rest_text}")
        if skipped:
            skipped_text = ', '.join(f"{k} ({reason})" for k, reason in skipped)
            logger.info(f"Skipped days: {skipped_text}")
        if dry_run:
            logger.info("\n[DRY RUN] No changes were made to the calendar")
        else:
            logger.info(f"\n✓ Successfully scheduled {created_count} events!")
        logger.info("=" * 70)

    except FileNotFoundError as e:
        logger.error(f"File not found: {e}")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
