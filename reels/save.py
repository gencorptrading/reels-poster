"""Commit and push queue state to reels-queue without ever losing a post record.
If the branch moved meanwhile (another run, or a clip batch pushed by Claude), take the remote
queue.json and re-apply this run's post (from /tmp/last_post.json) on top, keep our insights.json only on an insights run (FULL)."""
import json, os, subprocess, sys, time

Q = os.environ.get("QUEUE_DIR", "queue")
FULL = os.environ.get("FULL") == "true"


def git(*a, check=True):
    return subprocess.run(["git", "-C", Q, *a], check=check, capture_output=True, text=True)


def reapply():
    lp = "/tmp/last_post.json"
    if not os.path.exists(lp):
        return
    rec = json.load(open(lp))
    qf = os.path.join(Q, "queue.json")
    q = json.load(open(qf))
    if any(p.get("media_id") == rec["media_id"] for p in q.get("posted", [])):
        return
    for i in q["items"]:
        if i["file"] == rec["file"]:
            i["status"] = "posted"
    q.setdefault("posted", []).append(rec)
    json.dump(q, open(qf, "w"), indent=1)


def commit():
    git("add", "-A", "queue.json", "insights.json", "insights_report.md", check=False)
    if FULL:
        git("add", "-A", "sources", check=False)
    if git("diff", "--cached", "--quiet", check=False).returncode:
        git("commit", "-m", "reels: update queue [skip netlify]")


git("config", "user.name", "reels-bot")
git("config", "user.email", "reels-bot@users.noreply.github.com")
commit()
for n in range(6):
    if git("push", "origin", "HEAD:reels-queue", check=False).returncode == 0:
        print("saved"); sys.exit(0)
    time.sleep(3 * (n + 1))
    keep = {f: open(os.path.join(Q, f)).read() for f in ("insights.json", "insights_report.md")
            if FULL and os.path.exists(os.path.join(Q, f))}
    git("fetch", "origin", "reels-queue")
    git("reset", "--soft", "FETCH_HEAD")          # keep our working files (incl. sources/)
    # post runs take the remote insights (Dec 16: a retry wrote back a day-old copy); insights runs keep theirs
    git("checkout", "FETCH_HEAD", "--", "queue.json")
    for f in ([] if FULL else ["insights.json", "insights_report.md"]):
        git("checkout", "FETCH_HEAD", "--", f, check=False)
    reapply()
    for f, txt in keep.items():
        open(os.path.join(Q, f), "w").write(txt)
    git("reset", "-q", check=False)
    commit()
sys.exit("could not save queue state")
