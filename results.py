"""Compare what the application was told is saved with what was restored."""
import re

ROW = re.compile(r"(\d+)\|(\d+(?:\.\d+)?)")


def confirmed_rows(log):
    """Read {id: saved time} from the writer's log, ignoring a cut-off last line."""
    complete = log[:log.rfind("\n") + 1]
    matches = (ROW.fullmatch(line.strip()) for line in complete.splitlines())
    return {int(m[1]): float(m[2]) for m in matches if m}


def compare(confirmed, restored):
    """Count lost rows. lost_seconds is the time between the last restored and last saved row."""
    lost = confirmed.keys() - restored
    kept = confirmed.keys() & restored
    newest = max(confirmed.values())
    newest_kept = max((confirmed[number] for number in kept), default=min(confirmed.values()))
    return {"confirmed": len(confirmed), "lost_rows": len(lost),
            "lost_seconds": round(newest - newest_kept, 1) if lost else 0.0,
            "gap_in_middle": bool(lost and kept and min(lost) < max(kept))}
