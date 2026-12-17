"""Post the next queued clip to @dimitrytrades as an Instagram Trial Reel.

Runs in GitHub Actions. The queue lives on the `reels-queue` branch, checked out
at ./queue: queue/queue.json plus the mp4 files it names. The token comes from
the IG_REELS_TOKEN secret (app "Dimitry Trades Reels", separate from the Terminal).

queue.json: {"items": [{"file": "nb1.mp4", "caption": "...", "status": "pending"}, ...],
             "posted": [{"file": ..., "media_id": ..., "posted_at": ...}]}
"""
import json, os, subprocess, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone

API = "https://graph.facebook.com/v21.0"
IG_USER = os.environ.get("IG_USER_ID", "17841476329222624")   # @dimitrytrades
TOKEN = os.environ["IG_REELS_TOKEN"]
QDIR = os.environ.get("QUEUE_DIR", "queue")
QUEUE_REPO = os.environ.get("QUEUE_REPO", "gencorptrading/gencorptools")
# exit codes read by loop.py: a hosting outage is not the clip's fault, so it must never mark a clip as bad
EXIT_HOSTING, EXIT_NOTHING = 3, 4


def call(method, url, data=None, headers=None, body=None):
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {url.split('?')[0]} -> {e.code}: {e.read().decode()[:500]}")


def github_url(f):
    """Short-lived direct link (about 5 min to start the download) to this one file in the private queue repo.
    No third-party host involved. The link's token is masked so it never shows in this public repo's logs."""
    tok = os.environ.get("GH_TOKEN")
    if not tok:
        return None
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{QUEUE_REPO}/contents/{urllib.parse.quote(f)}?ref=reels-queue",
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            url = json.loads(r.read()).get("download_url")
        if not url:
            return None
        print("::add-mask::" + url, flush=True)
        for v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("token", []):
            print("::add-mask::" + v, flush=True)
        return url
    except Exception as e:
        print("github link failed:", type(e).__name__)
        return None


def tunnel_url(d, f, attempt):
    """Serve the clip from this runner through a temporary Cloudflare quick tunnel
    (no account, gone when the job ends), so Instagram can fetch it by URL.
    Resumable uploads are refused for this token type, video_url is the documented path.
    QUIC (UDP) is often blocked on runners, so force http2."""
    import re
    log_path = f"/tmp/tunnel{attempt}.log"
    log = open(log_path, "w")
    p = subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "http2",
                          "--url", "http://localhost:8765"], stdout=log, stderr=subprocess.STDOUT)
    for _ in range(45):
        time.sleep(2)
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", open(log_path).read())
        if m:
            url = f"{m.group(0)}/{urllib.parse.quote(f)}"
            for _ in range(30):             # wait until the tunnel answers from outside
                try:
                    urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10)
                    return url
                except Exception:
                    time.sleep(2)
            break
    p.kill()
    print(f"tunnel attempt {attempt} failed:", open(log_path).read()[-400:])
    return None


def litterbox_url(path):
    """Fallback: a temporary public file host (deletes the file after 24 h).
    The clip becomes public on Instagram anyway."""
    r = subprocess.run(["curl", "-sS", "--max-time", "240", "-F", "reqtype=fileupload", "-F", "time=24h",
                        "-F", f"fileToUpload=@{path}", "https://litterbox.catbox.moe/resources/internals/api.php"],
                       capture_output=True, text=True)
    url = r.stdout.strip()
    if url.startswith("https://"):
        return url
    print("litterbox failed:", r.stdout[:200], r.stderr[:200])
    return None


def public_urls(path):
    """Yield URLs Instagram can fetch the clip from, most reliable first."""
    d, f = os.path.split(os.path.abspath(path))
    u = github_url(f)
    if u:
        yield u
    subprocess.Popen([sys.executable, "-m", "http.server", "8765", "--directory", d],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for attempt in range(1, 3):             # Cloudflare answers 429 when asked too often: two tries, loop.py backs off
        u = tunnel_url(d, f, attempt)
        if u:
            yield u
    u = litterbox_url(path)
    if u:
        yield u


def create_container(item, path):
    rejected = False
    for url in public_urls(path):
        try:
            c = call("POST", f"{API}/{IG_USER}/media", {
                "media_type": "REELS", "video_url": url, "caption": item.get("caption", ""),
                "trial_params": json.dumps({"graduation_strategy": "MANUAL"}),
                "access_token": TOKEN})
        except SystemExit as e:
            print("container failed via", url.split("/")[2], e); continue
        cid = c["id"]
        for _ in range(60):                 # wait for Instagram to process the video
            st = call("GET", f"{API}/{cid}?fields=status_code,status&access_token={TOKEN}")
            if st.get("status_code") == "FINISHED":
                return cid
            if st.get("status_code") == "ERROR":
                print("processing failed via", url.split("/")[2], st.get("status_code")); rejected = True; break
            time.sleep(10)
    if rejected:
        raise SystemExit("Instagram could not process the clip")
    print("no host could serve the clip (github, tunnel, litterbox)", flush=True)
    sys.exit(EXIT_HOSTING)


def post(item):
    path = os.path.join(QDIR, item["file"])
    if not os.path.exists(path):            # sparse checkout: fetch just this clip's blob
        with open(path, "wb") as fh:
            subprocess.run(["git", "-C", QDIR, "show", f"HEAD:{item['file']}"], stdout=fh, check=True)
    cid = create_container(item, path)
    pub = call("POST", f"{API}/{IG_USER}/media_publish", {"creation_id": cid, "access_token": TOKEN})
    return pub["id"]


def main():
    qf = os.path.join(QDIR, "queue.json")
    q = json.load(open(qf))
    skip = set(filter(None, os.environ.get("SKIP_FILES", "").split(",")))
    pending = [i for i in q["items"] if i.get("status") == "pending" and i["file"] not in skip]
    if not pending:
        print("nothing left to try"); sys.exit(EXIT_NOTHING)
    item = pending[0]
    media_id = post(item)
    item["status"] = "posted"
    rec = {"file": item["file"], "media_id": media_id, "hook": item.get("hook"), "source": item.get("source"),
           "posted_at": datetime.now(timezone.utc).isoformat()}
    q.setdefault("posted", []).append(rec)
    json.dump(q, open(qf, "w"), indent=1)
    json.dump(rec, open("/tmp/last_post.json", "w"))   # reels/save.py re-applies it if the branch moved
    print("posted", item["file"], media_id)


if __name__ == "__main__":
    main()
