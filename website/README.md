# Website files for the bot

## bot_admin_api.php

Lets the bot do the admin's routine work:

- **Kickoff sync**: when FPL or football-data.org moves a match (TV picks,
  etc.) before it kicks off, the bot updates `matches.match_date`.
- **Other Leagues auto-pick**: when a gameweek has its 10 Premier League
  matches and no other matches yet, the bot adds 5 Other Leagues matches:
  3 Champions League matches (including the midweek UCL nights before the
  next gameweek's deadline) and the 2 biggest league matches of the
  weekend (LaLiga, Serie A, Bundesliga, Ligue 1), reusing your team names
  and logos. Weeks without UCL get 5 league matches.

It can only do exactly that: it cannot delete anything or touch results,
predictions, users, points, ships/chips or the deadlines table. It refuses
to change a match that already started or has a result, and refuses any
change that would move a gameweek deadline that already passed.

### Install (InfinityFree file manager / FTP)

1. Upload `bot_admin_api.php` into the same folder as `bot_api.php` and
   `connect.php` (usually `htdocs/`).
2. Upload `bot_secret.php` into the same folder. It only contains:

   ```php
   <?php
   define('BOT_ADMIN_TOKEN', 'the long random token');
   ```

   The same token must be in the GitHub secret `BOT_ADMIN_TOKEN` of the
   bot repository.
3. **Never commit `bot_secret.php` to a public repository.**

If the file is somewhere else, set the GitHub secret `BOT_ADMIN_API_PATH`
(default `/bot_admin_api.php`).

### Settings (optional GitHub secrets / env)

| Name | Default | Meaning |
| --- | --- | --- |
| `OTHER_LEAGUES_AUTO` | `true` | Auto-add Other Leagues matches |
| `OTHER_LEAGUES_COUNT` | `5` | How many (max 8) |
| `OTHER_LEAGUES_COMPETITIONS` | `CL,PD,SA,BL1,FL1` | football-data.org codes |
| `OTHER_LEAGUES_MAX_PER_COMPETITION` | `2` | Max per league |
| `OTHER_LEAGUES_UCL_COUNT` | `3` | Champions League matches per gameweek (from the gameweek's first match until 24h before the next gameweek's deadline) |
| `KICKOFF_SYNC` | `true` | Keep kickoff times in sync |
| `STUCK_MATCH_HOURS` | `24` | Stop blocking the next GW after this |
