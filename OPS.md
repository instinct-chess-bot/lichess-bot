# lichess bot — operating notes

Account: `madbouly-assistant` on lichess.org, BOT account.
Engine: Stockfish 19, Skill Level 20, 200 ms per move (capped at 2% of remaining clock), 1 thread, 32 MB hash.
Rules it follows: BOT account only, standard chess only, rated challenges from humans declined, never used on the user's own account.

## Where it runs
- Hosted: Back4app Containers, app `lichessbot1-gxtim0pe.back4.app`, container `92ff2b49-0fc1-4b88-97a1-e445c714e7db`,
  built from https://github.com/instinct-chess-bot/lichess-bot (Dockerfile downloads Stockfish at build).
  Env var `LICHESS_TOKEN` holds the lichess token; port 8080 serves a health endpoint.
  Free plan: 0.25 vCPU, 256 MB, and a temporary URL that expires 60 minutes after each deploy.
- Local copy: /workspace/lichess-bot (bot.py, config.json, run.sh, stop.sh, supervisor.sh). Engine at
  /workspace/sf/stockfish/stockfish-linux-x86-64-universal.

## Hard rule: one client only
lichess allows one event stream per account. Two clients (local + hosted) fight over it, both reconnect,
and the account gets HTTP 429 and loses its stream for minutes. Always stop one before starting the other.

## Token
Vault entry "Lichess API token" (bot:play + challenge:write). A copy is at /workspace/lichess-token.
Joining an arena through the API works with these scopes: POST /api/tournament/{id}/join.

## Arenas
Team "Daily Bot Tournaments" (joined) runs one bot arena a day at 13:03 UTC, time control varies.
Entered: 9tbkuhzn (29 Dec, played, 8th of 23, 4W 6D 0L), WXEoWldU (30 Dec), 8Whyfd7c (31 Dec).
Other bot teams: Leaderboard of BOTs, #1 Bot Tournaments, Bots Games — free arenas, no cash.
Leaderboard of BOTs listing needs 50 rated games in the time control, RD < 75, no provisional rating.

## Lessons from the first arena
- A missed pairing or a dead process forfeits the game and counts toward an arena ban
  ("Too many aborts, unplayed games, or rage quits", 25 minutes).
- The gameFull payload carries `variant` at the top level, not under `game`; reading the wrong place
  makes the bot walk away from every game.

## Always-on host (current)
GitHub Actions, free, no card, unlimited minutes because the repo is public:
https://github.com/instinct-chess-bot/lichess-bot
- Workflow `.github/workflows/bot.yml`: runs on `workflow_dispatch` and cron `5 */6 * * *`,
  one job of up to 5h50m that runs `python3 bot.py` with `LICHESS_TOKEN` from repo secrets.
- The bot downloads Stockfish itself on first run (ensure_engine), so the job needs no build step.
- Coverage is 5h45m out of every 6h, so there is a ~15 minute gap four times a day. A game in
  progress when a job ends is forfeited. For an arena, dispatch the workflow manually ~20 minutes
  before it starts: POST /repos/instinct-chess-bot/lichess-bot/actions/workflows/bot.yml/dispatches
  with {"ref":"main"} using the PAT in the vault-adjacent note.
- Verify liveness with GET /api/users/status?ids=madbouly-assistant (online true) and the run page.

## Ruled out as hosts
- Back4app Containers free: deploys fine, but the app's URL and the app itself expire 60 minutes after deploy.
- CoalByte: free tier exists but the final deploy step needs a code from their Discord bot.
- Botkeep: free plan is real (no card, no idle sleep) but free capacity is "Unavailable".
- Endhost: email sign-up closed, and GitHub sign-in requires a GitHub account at least 10 days old.
- WickedHost: domain no longer resolves.
- Koyeb, alwaysdata, Hugging Face Docker Spaces, Render: no free always-on option (no free plan, card required, paid-only, or sleeps).
