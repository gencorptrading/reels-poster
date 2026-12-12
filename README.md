# reels-poster
Posts queued Trial Reels to Instagram, up to 10 a day between 7:00 and 23:00 ET.
The queue lives in a private repo; this repo only runs the job (public repo, so Actions minutes are free).

Each run stays alive about 5.5 hours, checks every 5 minutes whether a post is due (`reels/gate.py`),
posts when it is, then starts the next run itself. GitHub's own cron is only a safety net, because it
fires too rarely here to drive the schedule. To pause, disable the "Post trial reel" workflow in Actions.

Secrets: `IG_REELS_TOKEN` (Instagram), `GENCORP_PAT` (fine-grained token, Contents read/write on the queue repo).
