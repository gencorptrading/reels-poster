"""Decide whether this run posts. Public repo = unlimited Actions minutes, so no budget check.

GitHub fires scheduled runs late (often by hours), so the workflow checks every 20 minutes and this gate
paces the day instead of trusting exact slot times: MAX_PER_DAY posts, evenly spaced between 7:00 and 23:00 ET.
A post is allowed when fewer posts went out today than slots have passed so far (late runs catch up),
and the last post was at least MIN_GAP minutes ago. Writes post=true|false to GITHUB_OUTPUT."""
import json, os, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MAX_PER_DAY = int(os.environ.get("MAX_PER_DAY", "10"))
MIN_GAP = int(os.environ.get("MIN_GAP_MIN", "45"))
START_H, END_H = 7, 23
ET = ZoneInfo("America/New_York")
QUEUE_REPO = os.environ.get("QUEUE_REPO", "gencorptrading/gencorptools")
TOKEN = os.environ.get("GH_TOKEN", "")


def out(post, why):
    print(("RUN: " if post else "SKIP: ") + why)
    with open(os.environ.get("GITHUB_OUTPUT", "/dev/null"), "a") as f:
        f.write(f"post={'true' if post else 'false'}\n")


def main():
    now = datetime.now(timezone.utc)
    if os.environ.get("FORCE") == "true":
        return out(True, "forced")
    et = now.astimezone(ET)
    if not (START_H <= et.hour < END_H):
        return out(False, f"outside window ({et:%H:%M} ET)")
    req = urllib.request.Request(f"https://api.github.com/repos/{QUEUE_REPO}/contents/queue.json?ref=reels-queue",
                                 headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github.raw+json"})
    q = json.loads(urllib.request.urlopen(req, timeout=60).read())
    if not any(i.get("status") == "pending" for i in q["items"]):
        return out(False, "queue empty")
    times = [datetime.fromisoformat(p["posted_at"]) for p in q.get("posted", [])]
    today = [t for t in times if t.astimezone(ET).date() == et.date()]
    step = (END_H - START_H) * 60 / MAX_PER_DAY
    mins = (et.hour - START_H) * 60 + et.minute
    due = min(MAX_PER_DAY, int(mins // step) + 1)
    if len(today) >= due:
        return out(False, f"{len(today)} posted today, {due} due by now (of {MAX_PER_DAY})")
    last = max(times) if times else now - timedelta(days=1)
    gap = (now - last).total_seconds() / 60
    if gap < MIN_GAP:
        return out(False, f"last post {gap:.0f} min ago (min gap {MIN_GAP})")
    out(True, f"{len(today)} posted today, {due} due by now; last post {gap:.0f} min ago")


if __name__ == "__main__":
    main()
