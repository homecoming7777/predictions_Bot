# FPL Fixture Bot — MyPredictionWebsite

Automates the next Premier League gameweek for the existing PHP/MySQL prediction site.

## Exact rule

The **website's latest Premier League gameweek** is authoritative. If the website has GW5, the bot targets GW6, regardless of what FPL calls its current gameweek.

## Website file

Upload `bot_api.php` beside `connect.php` and replace the token with your own secret. The endpoint provides:

- `status`: latest Premier League GW and next GW
- `exists`: whether the target GW already exists
- `verify`: validates the imported rows

## Local setup

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
pytest -q
```

Create `.env` from `.env.example`.

Preview only:

```powershell
python -m bot.main
```

Execute:

```powershell
python -m bot.main --execute
```

`IMPORT_CONFIRM=true` is also required for execution.

## GitHub Actions

Create a GitHub repository and upload this project. Add these repository secrets:

- `WEBSITE_URL`
- `ADMIN_EMAIL`
- `ADMIN_PASSWORD`
- `ADMIN_LOGIN_PATH` = `/login.php`
- `ADMIN_PAGE_PATH` = `/myAdmin.php`
- `BOT_API_PATH` = `/bot_api.php`
- `BOT_API_TOKEN` = same token stored in `bot_api.php`
- `SITE_TIMEZONE` = `Africa/Casablanca`

Then Actions → FPL Fixture Sync → Run workflow → **preview**.

Only after preview is correct, run **execute**.

## SQL behavior

Every generated row has:

- team logo fields: `NULL`
- scores: `NULL`
- `deadline`: `NULL`
- `competition`: `Premier League`
- `gameweek`: target gameweek

The centralized deadline remains controlled by your existing `gameweek_deadlines` system.

## When the bot runs

The bot keeps itself running. At the end of every run, the `next-run`
job waits and then starts the next run:

- when the next match on the website ends (kickoff + 2h);
- 20 minutes later again if a finished match still has no result;
- at most one hour later otherwise (safety run: deadline emails,
  next-gameweek import).

Only one waiting run exists at a time (a newer one cancels an older one;
those "cancelled" runs are normal). GitHub's schedule (every 15 min) is
only a backup that restarts the chain if it ever stops: its quick gate
(`bot/gate.py`) runs the full bot when a match has ended without a
result or the last run is about an hour old. **Run workflow** always
runs the bot immediately.

## Admin automation

See `website/README.md` to install `bot_admin_api.php` on the site.

- **Kickoff sync** - matches moved before kickoff get their new time.
- **Stuck matches** - a postponed match, or a match with no automatic
  result 24h after kickoff (e.g. CAF / Botola, which no free source
  covers), stops blocking the next gameweek. The email report lists it
  under "ACTION NEEDED" so you can enter the score in myAdmin.
- **Other Leagues auto-pick** - a gameweek with 10 Premier League matches
  and no other matches gets 5 Other Leagues matches added automatically:
  3 Champions League matches (up to 24h before the next gameweek's
  deadline, so midweek UCL nights count) plus the 2 biggest league
  matches of the weekend (you can still edit them in
  manage_other_matches.php before the deadline). If you add your own
  matches first, the bot leaves the gameweek alone.

## Other Leagues results

Matches whose `competition` is not `Premier League` (Champions League,
LaLiga, Serie A, Bundesliga, Ligue 1, Botola, …) get their results from
**ESPN's free public scoreboard API** (no key needed), cross-checked with
Sportmonks when `SPORTMONKS_API_TOKEN` is set. They are saved through the
same `myAdmin.php` save_result form as Premier League matches, so points
are calculated the same way.

- If the competition name is known (e.g. `LaLiga`, `Serie A`), only that
  league is searched; otherwise (e.g. `Other Leagues`) the main European
  leagues and cups are searched.
- Both teams must match (home and away), kickoff within 36h of the site's
  kickoff, and only one ESPN event may match.
- Matches decided after extra time / penalties are **not** saved
  automatically; the email report lists them under "Need manual entry".
- Matches ESPN can't find are listed in the report under "not found on
  ESPN (check team names)". Add the spelling to `TEAM_ALIASES` in
  `bot/espn_results.py` if needed.
- Set `ESPN_ENABLED=false` to turn this off.

**Recommended: football-data.org (free key).** ESPN may refuse requests
coming from GitHub's servers (HTTP 403). football-data.org is an
official API whose free tier covers Champions League, LaLiga, Serie A,
Bundesliga, Ligue 1, Eredivisie, Primeira Liga and Championship:

1. Register at https://www.football-data.org/client/register (free).
2. Copy the API key from the email.
3. GitHub repo → Settings → Secrets and variables → Actions → New
   repository secret: `FOOTBALL_DATA_API_TOKEN` = your key.

When both ESPN and football-data.org have a result they must agree,
otherwise the match is blocked for safety (same as FPL vs Sportmonks).

## Safety

- No FPL account login.
- No DELETE/UPDATE/DROP SQL generated.
- Existing target gameweek stops the run.
- GW39 is impossible; GW38 is the season limit.
- A fixture count other than 10 is a safety stop.
- Post-import verification must pass.

## Upcoming gameweek feed (prediction suggestions)

Every run saves the matches of the website's upcoming gameweek
(Premier League + Other Leagues: teams, competition, kickoff, deadline -
no user data) to `feed/upcoming.json` and publishes it to the
`predictions-feed` branch. `matches_changed_at` only changes when the
gameweek or its set of matches changes. A scheduled Claude task reads
this branch and sends prediction suggestions as a phone notification;
it never logs in to the site or predicts on any account.

## WhatsApp group announcement

When a new gameweek is imported, the bot posts one message in the
players' WhatsApp group (gameweek, deadline, matches, site link) through
Green API (https://green-api.com, free Developer plan):

1. Create an instance at console.green-api.com and scan its QR code with
   the WhatsApp of a number that is in the group.
2. Add repository secrets `GREEN_API_ID_INSTANCE`,
   `GREEN_API_TOKEN_INSTANCE` and `GREEN_API_URL` (the apiUrl shown on
   the instance).
3. Actions -> **List WhatsApp groups** -> Run workflow, and copy your
   group's id (ends with `@g.us`) into the secret `WHATSAPP_GROUP_ID`.

Set `WHATSAPP_ANNOUNCE_ENABLED=false` to turn it off. A failed send never
affects the import; it is listed in the email report.
