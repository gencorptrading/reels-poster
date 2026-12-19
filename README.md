# reels-poster
Posts queued Trial Reels to Instagram, up to 10 a day between 7:00 and 23:00 ET.
The queue lives in a private repo; this repo only runs the job (public repo, so Actions minutes are free).

Each run stays alive about 5.5 hours, checks every 5 minutes whether a post is due (`reels/gate.py`),
posts when it is, then starts the next run itself. GitHub's own cron is only a safety net, because it
fires too rarely here to drive the schedule. To pause, disable the "Post trial reel" workflow in Actions.

Secrets: `IG_REELS_TOKEN` (Instagram), `GENCORP_PAT` (fine-grained token, Contents read/write on the queue repo).

How Instagram gets the clip: a short-lived direct GitHub link to that one file (masked in the logs). If that fails,
a temporary Cloudflare tunnel, then litterbox. If no host works, the loop waits 5, 10, 20, then 30 min and tries the
same clip again. (Dec 15-16: Cloudflare returned 429 and litterbox 500, every clip got marked as failed, and the run
then spun on an empty list until the next one started.)

Insights + harvest (since Dec 19, moved here from the private repo to stop spending its Actions minutes): every
12 h the loop pulls the reel numbers into `insights.json` / `insights_report.md` and harvests Dimitry's own reels into
`sources/` on the queue branch. The scripts stay private and are fetched at run time; only a one-line summary is
logged. Optional secrets `NETLIFY_AUTH_TOKEN` + `NETLIFY_SITE_ID` also copy the insights to the owner Scoreboard.
