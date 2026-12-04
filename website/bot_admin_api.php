<?php
/*
|--------------------------------------------------------------------------
| bot_admin_api.php - restricted write actions for the predictions bot
|--------------------------------------------------------------------------
|
| Upload this file next to bot_api.php and connect.php, and create
| bot_secret.php beside it (see website/README.md). NEVER commit
| bot_secret.php to a public repository.
|
| Actions (all require ?token=BOT_ADMIN_TOKEN):
|
|   GET  ?action=teams
|        Team names + logos already used for non-Premier-League matches,
|        so the bot reuses YOUR spellings and logos.
|
|   POST ?action=update_kickoff      (match_id, match_date)
|        Changes ONLY matches.match_date, and only when:
|          - the match has no result yet,
|          - it has not kicked off yet (current and new time in future),
|          - the move is at most 21 days,
|          - it does not change a gameweek deadline that already passed.
|
|   POST ?action=add_other_matches   (gameweek, matches = JSON array)
|        Inserts 1-8 non-Premier-League matches into a gameweek that has
|        its 10 Premier League matches and NO other matches yet. Every
|        match must kick off between the gameweek's first Premier League
|        kickoff and 7 days after its last one (midweek Champions League),
|        so the deadline never moves earlier.
|
| Nothing here can delete rows, touch results, predictions, users,
| points, ships/chips or deadlines tables.
*/

declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store, no-cache, must-revalidate, max-age=0');

const ADMIN_API_TIMEZONE = 'Africa/Casablanca';
const ADMIN_API_MAX_GAMEWEEK = 38;
const ADMIN_API_MAX_KICKOFF_MOVE_DAYS = 21;
const ADMIN_API_MAX_OTHER_MATCHES = 8;
const ADMIN_API_OTHER_MAX_DAYS_AFTER_PL = 7; // midweek Champions League after the weekend

function admin_respond(array $data, int $status = 200): never
{
    http_response_code($status);
    echo json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

function admin_fail(string $message, int $status = 400): never
{
    admin_respond(['success' => false, 'error' => $message], $status);
}

// ---------------------------------------------------------------------
// Auth: token lives in bot_secret.php (not in this file, not in git).
// ---------------------------------------------------------------------

$secretFile = __DIR__ . '/bot_secret.php';

if (!is_file($secretFile)) {
    admin_fail('bot_secret.php was not found beside bot_admin_api.php.', 500);
}

require_once $secretFile;

if (!defined('BOT_ADMIN_TOKEN') || strlen((string)BOT_ADMIN_TOKEN) < 32) {
    admin_fail('BOT_ADMIN_TOKEN is not configured (needs 32+ characters).', 500);
}

$providedToken = (string)($_GET['token'] ?? '');

if ($providedToken === '' || !hash_equals((string)BOT_ADMIN_TOKEN, $providedToken)) {
    admin_fail('Unauthorized.', 401);
}

$connectFile = __DIR__ . '/connect.php';

if (!is_file($connectFile)) {
    admin_fail('connect.php was not found.', 500);
}

require_once $connectFile;

if (!isset($conn) || !($conn instanceof mysqli)) {
    admin_fail('Expected a mysqli $conn from connect.php.', 500);
}

mysqli_report(MYSQLI_REPORT_ERROR | MYSQLI_REPORT_STRICT);
$conn->set_charset('utf8mb4');

// ---------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------

function admin_tz(): DateTimeZone
{
    return new DateTimeZone(ADMIN_API_TIMEZONE);
}

function admin_now(): DateTimeImmutable
{
    return new DateTimeImmutable('now', admin_tz());
}

function admin_parse_datetime(string $value): ?DateTimeImmutable
{
    $value = trim($value);
    $dt = DateTimeImmutable::createFromFormat('!Y-m-d H:i:s', $value, admin_tz());

    if ($dt === false || $dt->format('Y-m-d H:i:s') !== $value) {
        return null;
    }

    return $dt;
}

function admin_rows(mysqli $conn, string $sql, string $types = '', array $params = []): array
{
    $stmt = $conn->prepare($sql);

    if ($types !== '') {
        $stmt->bind_param($types, ...$params);
    }

    $stmt->execute();
    $result = $stmt->get_result();
    $rows = $result ? $result->fetch_all(MYSQLI_ASSOC) : [];
    $stmt->close();

    return $rows;
}

function admin_require_post(): void
{
    if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
        admin_fail('This action must use POST.', 405);
    }
}

function admin_table_exists(mysqli $conn, string $name): bool
{
    $rows = admin_rows($conn, 'SHOW TABLES LIKE ?', 's', [$name]);
    return count($rows) > 0;
}

/**
 * Same priority as gameweek_deadline.php / bot_api.php:
 * 1. gameweek_deadlines.deadline  2. MIN(matches.deadline)  3. MIN(matches.match_date)
 * $overrideId/$overrideDate: compute it as if that match had that kickoff.
 */
function admin_gameweek_deadline(
    mysqli $conn,
    int $gw,
    ?int $overrideId = null,
    ?string $overrideDate = null
): ?string {
    if (admin_table_exists($conn, 'gameweek_deadlines')) {
        $rows = admin_rows(
            $conn,
            'SELECT deadline FROM gameweek_deadlines WHERE gameweek = ? LIMIT 1',
            'i',
            [$gw]
        );

        if (!empty($rows[0]['deadline'])) {
            return (string)$rows[0]['deadline'];
        }
    }

    $rows = admin_rows(
        $conn,
        'SELECT id, match_date, deadline FROM matches WHERE gameweek = ?',
        'i',
        [$gw]
    );

    $minDeadline = null;
    $minDate = null;

    foreach ($rows as $row) {
        if (!empty($row['deadline'])) {
            $minDeadline = ($minDeadline === null || $row['deadline'] < $minDeadline)
                ? $row['deadline'] : $minDeadline;
        }

        $date = ($overrideId !== null && (int)$row['id'] === $overrideId)
            ? $overrideDate
            : $row['match_date'];

        if (!empty($date)) {
            $minDate = ($minDate === null || $date < $minDate) ? $date : $minDate;
        }
    }

    return $minDeadline ?? $minDate;
}

function admin_clean_text(string $value, int $max): string
{
    $value = trim(preg_replace('/\s+/u', ' ', $value) ?? '');

    if ($value === '' || mb_strlen($value) > $max) {
        admin_fail('Invalid text value.', 400);
    }

    return $value;
}

function admin_clean_logo(string $value): string
{
    $value = trim($value);

    if ($value === '') {
        return '';
    }

    if (mb_strlen($value) > 255 || str_contains($value, '..')) {
        admin_fail('Invalid logo value.', 400);
    }

    $isLocal = (bool)preg_match('#^/[A-Za-z0-9_\-./]+\.(png|jpe?g|svg|webp|gif)$#i', $value);
    $isHttps = (bool)preg_match('#^https://[A-Za-z0-9.\-]+/[^\s"\'<>]+$#i', $value);

    if (!$isLocal && !$isHttps) {
        admin_fail('Logo must be a local /path.png or an https:// URL.', 400);
    }

    return $value;
}

// ---------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------

$action = strtolower(trim((string)($_GET['action'] ?? '')));

try {
    switch ($action) {

        case 'teams':
            $rows = admin_rows(
                $conn,
                "SELECT competition, team, MAX(pic) AS pic, MAX(last_used) AS last_used
                 FROM (
                     SELECT competition, home_team AS team, home_team_pic AS pic, match_date AS last_used
                     FROM matches WHERE competition <> 'Premier League'
                     UNION ALL
                     SELECT competition, away_team AS team, away_team_pic AS pic, match_date AS last_used
                     FROM matches WHERE competition <> 'Premier League'
                 ) t
                 GROUP BY competition, team
                 ORDER BY competition, team"
            );

            admin_respond([
                'success' => true,
                'count' => count($rows),
                'teams' => $rows,
            ]);

        case 'update_kickoff':
            admin_require_post();

            $matchId = filter_var($_POST['match_id'] ?? null, FILTER_VALIDATE_INT);
            $newDate = admin_parse_datetime((string)($_POST['match_date'] ?? ''));

            if ($matchId === false || $matchId === null || $matchId < 1) {
                admin_fail('Invalid match_id.');
            }

            if ($newDate === null) {
                admin_fail('Invalid match_date. Expected Y-m-d H:i:s.');
            }

            $rows = admin_rows(
                $conn,
                'SELECT id, gameweek, match_date, home_score, away_score, home_team, away_team
                 FROM matches WHERE id = ? LIMIT 1',
                'i',
                [$matchId]
            );

            $match = $rows[0] ?? null;

            if ($match === null) {
                admin_fail('Match not found.', 404);
            }

            if ($match['home_score'] !== null || $match['away_score'] !== null) {
                admin_fail('Match already has a result.', 409);
            }

            $now = admin_now();
            $oldDate = admin_parse_datetime((string)$match['match_date']);

            if ($oldDate === null || $oldDate <= $now) {
                admin_fail('Match has already kicked off (or has an invalid date).', 409);
            }

            if ($newDate <= $now) {
                admin_fail('New kickoff is in the past.', 409);
            }

            $moveSeconds = abs($newDate->getTimestamp() - $oldDate->getTimestamp());

            if ($moveSeconds > ADMIN_API_MAX_KICKOFF_MOVE_DAYS * 86400) {
                admin_fail('Kickoff move is larger than allowed.', 409);
            }

            $newDateStr = $newDate->format('Y-m-d H:i:s');

            if ($newDateStr === $match['match_date']) {
                admin_respond(['success' => true, 'changed' => false, 'match_id' => $matchId]);
            }

            $gw = (int)$match['gameweek'];
            $oldDeadline = admin_gameweek_deadline($conn, $gw);
            $newDeadline = admin_gameweek_deadline($conn, $gw, $matchId, $newDateStr);

            $oldDeadlineDt = $oldDeadline ? admin_parse_datetime(substr($oldDeadline, 0, 19)) : null;

            if (
                $oldDeadline !== $newDeadline
                && $oldDeadlineDt !== null
                && $oldDeadlineDt <= $now
            ) {
                admin_fail('This change would move a gameweek deadline that already passed.', 409);
            }

            $stmt = $conn->prepare(
                'UPDATE matches SET match_date = ?
                 WHERE id = ? AND home_score IS NULL AND away_score IS NULL'
            );
            $stmt->bind_param('si', $newDateStr, $matchId);
            $stmt->execute();
            $affected = $stmt->affected_rows;
            $stmt->close();

            admin_respond([
                'success' => true,
                'changed' => $affected > 0,
                'match_id' => $matchId,
                'home_team' => $match['home_team'],
                'away_team' => $match['away_team'],
                'old_match_date' => $match['match_date'],
                'new_match_date' => $newDateStr,
                'deadline_changed' => $oldDeadline !== $newDeadline,
                'old_deadline' => $oldDeadline,
                'new_deadline' => $newDeadline,
            ]);

        case 'add_other_matches':
            admin_require_post();

            $gw = filter_var($_POST['gameweek'] ?? null, FILTER_VALIDATE_INT);

            if ($gw === false || $gw === null || $gw < 1 || $gw > ADMIN_API_MAX_GAMEWEEK) {
                admin_fail('Invalid gameweek.');
            }

            $items = json_decode((string)($_POST['matches'] ?? ''), true);

            if (!is_array($items) || count($items) < 1 || count($items) > ADMIN_API_MAX_OTHER_MATCHES) {
                admin_fail('matches must be a JSON array of 1-' . ADMIN_API_MAX_OTHER_MATCHES . ' items.');
            }

            $counts = admin_rows(
                $conn,
                "SELECT
                    SUM(CASE WHEN competition = 'Premier League' THEN 1 ELSE 0 END) AS pl,
                    SUM(CASE WHEN competition <> 'Premier League' THEN 1 ELSE 0 END) AS other,
                    MIN(CASE WHEN competition = 'Premier League' THEN match_date END) AS first_pl,
                    MAX(CASE WHEN competition = 'Premier League' THEN match_date END) AS last_pl
                 FROM matches WHERE gameweek = ?",
                'i',
                [$gw]
            )[0] ?? [];

            if ((int)($counts['pl'] ?? 0) !== 10) {
                admin_fail("GW{$gw} must have its 10 Premier League matches first.", 409);
            }

            if ((int)($counts['other'] ?? 0) > 0) {
                admin_fail("GW{$gw} already has other matches. Nothing added.", 409);
            }

            $firstPl = admin_parse_datetime((string)$counts['first_pl']);
            $lastPl = admin_parse_datetime((string)$counts['last_pl']);

            if ($firstPl === null || $lastPl === null) {
                admin_fail('Could not read Premier League kickoff times.', 500);
            }

            $latestAllowed = $lastPl->modify('+' . ADMIN_API_OTHER_MAX_DAYS_AFTER_PL . ' days');
            $now = admin_now();
            $clean = [];
            $seen = [];

            foreach ($items as $item) {
                if (!is_array($item)) {
                    admin_fail('Each match must be an object.');
                }

                $competition = admin_clean_text((string)($item['competition'] ?? ''), 60);

                if (strtolower($competition) === 'premier league') {
                    admin_fail('Premier League matches cannot be added here.');
                }

                $home = admin_clean_text((string)($item['home_team'] ?? ''), 60);
                $away = admin_clean_text((string)($item['away_team'] ?? ''), 60);

                if (mb_strtolower($home) === mb_strtolower($away)) {
                    admin_fail('Home and away teams cannot be the same.');
                }

                $date = admin_parse_datetime((string)($item['match_date'] ?? ''));

                if ($date === null || $date <= $now || $date < $firstPl || $date > $latestAllowed) {
                    admin_fail("Kickoff for {$home} vs {$away} is outside this gameweek.");
                }

                $key = mb_strtolower($home . '|' . $away);

                if (isset($seen[$key])) {
                    admin_fail('Duplicate match in request.');
                }

                $seen[$key] = true;

                $clean[] = [
                    $home,
                    admin_clean_logo((string)($item['home_team_pic'] ?? '')),
                    $away,
                    admin_clean_logo((string)($item['away_team_pic'] ?? '')),
                    $date->format('Y-m-d H:i:s'),
                    $competition,
                ];
            }

            $conn->begin_transaction();

            try {
                $stmt = $conn->prepare(
                    'INSERT INTO matches
                        (home_team, home_team_pic, away_team, away_team_pic, match_date,
                         home_score, away_score, gameweek, deadline, competition)
                     VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, NULL, ?)'
                );

                $ids = [];

                foreach ($clean as [$home, $homePic, $away, $awayPic, $date, $competition]) {
                    $stmt->bind_param('sssssis', $home, $homePic, $away, $awayPic, $date, $gw, $competition);
                    $stmt->execute();
                    $ids[] = (int)$conn->insert_id;
                }

                $stmt->close();
                $conn->commit();
            } catch (Throwable $e) {
                $conn->rollback();
                throw $e;
            }

            admin_respond([
                'success' => true,
                'gameweek' => $gw,
                'added' => count($ids),
                'match_ids' => $ids,
            ]);

        default:
            admin_fail('Unknown action. Use teams, update_kickoff or add_other_matches.', 400);
    }
} catch (Throwable $e) {
    admin_fail('Server error: ' . $e->getMessage(), 500);
}
