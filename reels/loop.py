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
INSIGHTS_EVERY = float(os.environ.get("INSIGHTS_EVERY_H", "12")) * 3600   # refresh insights + harvest this often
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


def fresh_queue(sources=False):
    shutil.rmtree(QDIR, ignore_errors=True)
    url = f"https://x-access-token:{PAT}@github.com/{QUEUE_REPO}.git"
    for cmd in (["git", "clone", "-q", "--filter=blob:none", "--no-checkout", "--depth", "1",
                 "--branch", "reels-queue", url, QDIR],
                ["git", "-C", QDIR, "sparse-checkout", "set", "--no-cone", "/*.json", "/*.md",
                 *(["/sources/"] if sources else [])],
                ["git", "-C", QDIR, "checkout", "-q", "reels-queue"]):
        subprocess.run(cmd, check=True, timeout=600)


def insights_due():
    """True when queue/insights.json is older than INSIGHTS_EVERY (read from the queue repo, nothing printed)."""
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{QUEUE_REPO}/contents/insights.json?ref=reels-queue",
                                     headers={"Authorization": f"Bearer {PAT}", "Accept": "application/vnd.github.raw+json"})
        upd = json.loads(urllib.request.urlopen(req, timeout=120).read()).get("updated", "")
        age = time.time() - datetime.fromisoformat(upd).timestamp()
        return age > INSIGHTS_EVERY, age / 3600
    except Exception as e:
        log("insights age check failed:", type(e).__name__)
        return True, -1


def run_quiet(name, cmd, env, timeout):
    """Run a private-repo script; this repo is public, so only its last output line is logged."""
    r = subprocess.run(cmd, env=env, cwd=WS, capture_output=True, text=True, timeout=timeout)
    lines = [l for l in (r.stdout + r.stderr).strip().splitlines() if "token" not in l.lower()]
    log(f"{name}: exit {r.returncode}", (lines[-1][:160] if lines else ""))
    return r.returncode


LAST_INSIGHTS_TRY = [0.0]


def insights_once():
    """Nightly insights + harvest, moved here from gencorptools (Dec 19, Dimitry: use the free minutes).
    The scripts stay in the private repo (main: reels/insights.py, reels/harvest.py) and are fetched at run time."""
    if time.time() - LAST_INSIGHTS_TRY[0] < 2 * 3600:   # at most one try every 2 h, even if it failed
        return
    due, age = insights_due()
    if not due:
        return
    LAST_INSIGHTS_TRY[0] = time.time()
    log(f"insights are {age:.1f} h old; refreshing insights + harvest")
    tools = "/tmp/gt"
    os.makedirs(tools, exist_ok=True)
    for f in ("reels/insights.py", "reels/harvest.py", "scripts/insights-blob.mjs"):
        req = urllib.request.Request(f"https://api.github.com/repos/{QUEUE_REPO}/contents/{f}?ref=main",
                                     headers={"Authorization": f"Bearer {PAT}", "Accept": "application/vnd.github.raw+json"})
        open(os.path.join(tools, os.path.basename(f)), "wb").write(urllib.request.urlopen(req, timeout=120).read())
    if os.path.exists("/tmp/last_post.json"):
        os.remove("/tmp/last_post.json")
    fresh_queue(sources=True)
    env = dict(os.environ, QUEUE_DIR=QDIR, FULL="true")
    run_quiet("insights", [sys.executable, os.path.join(tools, "insights.py")], env, 40 * 60)
    run_quiet("harvest", [sys.executable, os.path.join(tools, "harvest.py")], env, 30 * 60)
    if os.environ.get("NETLIFY_AUTH_TOKEN") and os.environ.get("NETLIFY_SITE_ID"):   # owner Scoreboard copy, if set
        if not os.path.exists(os.path.join(tools, "node_modules", "@netlify", "blobs")):
            subprocess.run(["npm", "i", "-s", "--no-audit", "--no-fund", "--prefix", tools, "@netlify/blobs"],
                           capture_output=True, timeout=600)
        run_quiet("scoreboard", ["node", os.path.join(tools, "insights-blob.mjs"), os.path.join(QDIR, "insights.json")],
                  env, 300)
    run_quiet("save", [sys.executable, os.path.join(HERE, "save.py")], env, 15 * 60)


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
            insights_once()
        except Exception as e:
            log("insights error:", type(e).__name__, str(e)[:120].replace(PAT, "***") if PAT else "")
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
