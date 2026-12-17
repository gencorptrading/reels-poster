"""Keep the poster running all day without relying on GitHub's cron.

GitHub's schedule for this repo fires rarely (once in ~20 h after it was created), so each run of the
workflow stays alive for ~5.5 h, asks reels/gate.py every few minutes whether a post is due, posts when it
is, and then the workflow starts its own next run (workflow_dispatch with GITHUB_TOKEN). The concurrency
group keeps exactly one run active; the cron entries only restart the chain if it ever breaks.

Public repo, so the runner time is free. Nothing here prints a secret."""
import json, os, shutil, subprocess, sys, time, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.environ.get("GITHUB_WORKSPACE", os.getcwd())
QDIR = os.path.join(WS, "queue")
PAT = os.environ.get("GH_TOKEN", "")
QUEUE_REPO = os.environ.get("QUEUE_REPO", "gencorptrading/gencorptools")
STOP_AFTER = int(os.environ.get("STOP_AFTER_MIN", "300")) * 60     # no new post attempt after this
CHECK_EVERY = int(os.environ.get("CHECK_EVERY_MIN", "5")) * 60
DRY = os.environ.get("DRY_RUN") == "true"
T0 = time.time()


def log(*a):
    print(datetime.now(timezone.utc).strftime("%H:%M:%SZ"), *a, flush=True)


def gate(force=False):
    outf = "/tmp/gate_out"
    open(outf, "w").close()
    env = dict(os.environ, GITHUB_OUTPUT=outf, FORCE="true" if force else "false")
    r = subprocess.run([sys.executable, os.path.join(HERE, "gate.py")], env=env, capture_output=True, text=True,
                       timeout=120)
    msg = (r.stdout + r.stderr).strip().splitlines()
    log("gate:", msg[-1] if msg else f"exit {r.returncode}")
    return "post=true" in open(outf).read()


def fresh_queue():
    shutil.rmtree(QDIR, ignore_errors=True)
    url = f"https://x-access-token:{PAT}@github.com/{QUEUE_REPO}.git"
    for cmd in (["git", "clone", "-q", "--filter=blob:none", "--no-checkout", "--depth", "1",
                 "--branch", "reels-queue", url, QDIR],
                ["git", "-C", QDIR, "sparse-checkout", "set", "--no-cone", "/*.json", "/*.md"],
                ["git", "-C", QDIR, "checkout", "-q", "reels-queue"]):
        subprocess.run(cmd, check=True, timeout=600)


def cleanup_processes():
    subprocess.run(["pkill", "-f", "cloudflared tunnel"], check=False)
    subprocess.run(["pkill", "-f", "http.server 8765"], check=False)


def post_once(skip):
    if os.path.exists("/tmp/last_post.json"):
        os.remove("/tmp/last_post.json")
    fresh_queue()
    env = dict(os.environ, QUEUE_DIR=QDIR, SKIP_FILES=",".join(sorted(skip)))
    r = subprocess.run([sys.executable, os.path.join(HERE, "post.py")], env=env, cwd=WS, timeout=45 * 60)
    s = subprocess.run([sys.executable, os.path.join(HERE, "save.py")], env=env, cwd=WS, timeout=10 * 60)
    cleanup_processes()
    if s.returncode:
        log("save failed")
    return r.returncode


def token_check():
    """Log only when the Instagram token expires (0 = never). Never prints the token."""
    tok = os.environ.get("IG_REELS_TOKEN")
    if not tok:
        return
    try:
        u = f"https://graph.facebook.com/v21.0/debug_token?input_token={tok}&access_token={tok}"
        d = json.loads(urllib.request.urlopen(u, timeout=30).read()).get("data", {})
        exp = d.get("expires_at", 0)
        when = "never" if not exp else datetime.fromtimestamp(exp, timezone.utc).date().isoformat()
        log(f"Instagram token valid={d.get('is_valid')} expires={when}")
        if exp and exp - time.time() < 10 * 86400:
            print(f"::warning::Instagram token expires on {when}; renew IG_REELS_TOKEN")
    except Exception as e:
        log("token check skipped:", type(e).__name__)


def main():
    token_check()
    force = os.environ.get("FORCE") == "true"
    fails = {}
    skip = set()
    outages = 0
    while True:
        elapsed = time.time() - T0
        if elapsed > STOP_AFTER:
            log(f"ran {elapsed / 3600:.1f} h; handing over to the next run")
            return
        try:
            if gate(force):
                if DRY:
                    log("dry run: would post now")
                    time.sleep(CHECK_EVERY)
                else:
                    rc = post_once(skip)
                    if rc == 0:
                        outages = 0
                    elif rc == 3:              # no host could serve the file: wait longer each time, same clip next
                        outages += 1
                        wait = min(30, 5 * 2 ** (outages - 1))
                        log(f"hosting outage #{outages}; trying the same clip again in {wait} min")
                        print(f"::warning::No host could serve the clip (outage #{outages})", flush=True)
                        time.sleep(wait * 60)
                    elif rc == 4:              # every pending clip was skipped: start over instead of spinning
                        log("every pending clip was skipped; clearing the skip list, next try in 30 min")
                        skip.clear(); fails.clear()
                        time.sleep(30 * 60)
                    else:
                        q = json.load(open(os.path.join(QDIR, "queue.json")))
                        nxt = next((i["file"] for i in q["items"]
                                    if i.get("status") == "pending" and i["file"] not in skip), None)
                        if nxt:
                            fails[nxt] = fails.get(nxt, 0) + 1
                            if fails[nxt] >= 2:
                                log(f"{nxt} failed twice; skipping it for this run")
                                skip.add(nxt)
                        time.sleep(120)
                force = False
                continue                       # check again right away; the gate enforces the gap
        except Exception as e:
            log("iteration error:", type(e).__name__, str(e)[:200])
            cleanup_processes()
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
