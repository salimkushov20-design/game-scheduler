from collections import defaultdict
from datetime import timedelta


def merged_windows(windows):
    """Combine overlapping or adjacent windows for one player."""
    merged = []
    for window in sorted(windows, key=lambda w: w.start):
        if merged and window.start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], window.end))
        else:
            merged.append((window.start, window.end))
    return merged


def find_slots(availability, duration_minutes, min_people=2,
               step_minutes=30, limit=5):
    if min(duration_minutes, min_people, step_minutes) <= 0:
        raise ValueError("duration, minimum players and step must be positive")
    origin = min((w.start for windows in availability.values() for w in windows),
                 default=None)
    if origin is None or limit <= 0:
        return []

    duration = timedelta(minutes=duration_minutes)
    step = timedelta(minutes=step_minutes)
    changes = defaultdict(list)
    for user, windows in availability.items():
        for start, end in merged_windows(windows):
            # Inclusive grid indices at which the whole game fits.
            first = -((origin - start) // step)
            last = (end - origin - duration) // step
            if first <= last:
                changes[first].append((user, True))
                changes[last + 1].append((user, False))

    # Between changes every candidate has the same attendance.
    active = set()
    ranked = []
    boundaries = sorted(changes)
    for first, stop in zip(boundaries, boundaries[1:]):
        for user, enters in changes[first]:
            if enters:
                active.add(user)
            else:
                active.discard(user)
        if len(active) >= min_people:
            ranked.append((-len(active), first, stop, active.copy()))

    results = []
    for _, first, stop, free in sorted(ranked):
        for index in range(first, min(stop, first + limit - len(results))):
            start = origin + index * step
            results.append({"start": start, "end": start + duration,
                            "free": [u for u in availability if u in free],
                            "busy": [u for u in availability if u not in free]})
        if len(results) == limit:
            break
    return results
