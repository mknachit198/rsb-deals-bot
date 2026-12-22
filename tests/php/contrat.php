<?php
// Banc d'essai hors WordPress : applique la validation réelle de l'extension
// (validation.php) au lot JSON produit par radar.py.
// Usage : php contrat.php /chemin/validation.php /chemin/lot.json horodatage
define('ABSPATH', __DIR__.'/');
define('DAY_IN_SECONDS', 86400);
define('HOUR_IN_SECONDS', 3600);

// Reproduction fidèle de _sanitize_text_fields() de WordPress pour une ligne.
function sanitize_text_field($str) {
    if (is_object($str) || is_array($str)) return '';
    $str = (string)$str;
    if (!preg_match('//u', $str)) return '';
    if (strpos($str, '<') !== false) {
        $str = preg_replace_callback('%<[^>]*?((?=<)|>|$)%', fn($m) => strpos($m[0], '>') === false ? htmlspecialchars($m[0]) : $m[0], $str);
        $str = trim(strip_tags($str));
    }
    $str = preg_replace('/[\r\n\t ]+/', ' ', $str);
    $str = trim($str);
    while (preg_match('/%[a-f0-9]{2}/i', $str, $m)) $str = str_replace($m[0], '', $str);
    return trim(preg_replace('/ +/', ' ', $str));
}
function wp_parse_url($url, $component = -1) { return parse_url($url, $component); }

require $argv[1];
$batch = json_decode(file_get_contents($argv[2]), true);
$now = (int)$argv[3];
$ids = [];
foreach ($batch['checked'] as $p) $ids[rsb6_pair($p)] = true;
$ok = [];
$rejected = [];
foreach ($batch['offers'] as $i => $raw) {
    try {
        $v = rsb6_quote($raw, $now);
        if (!isset($ids[$v['id']])) throw new Exception('offre absente de checked');
        $ok[] = $v['id'];
    } catch (Throwable $e) {
        $rejected[] = ['index' => $i, 'raison' => $e->getMessage()];
    }
}
$history_ok = true;
try {
    rsb6_require(count($batch['history']) <= 500);
    foreach ($batch['history'] as $key => $row) {
        rsb6_require(preg_match('/^[A-Z]{3}-[A-Z]{3}$/D', $key) && is_array($row) && count($row) === 3);
        rsb6_int($row[0], 1, 1000000);
        rsb6_int($row[1], 1, $row[0]);
        rsb6_int($row[2], 3, 400);
    }
} catch (Throwable $e) {
    $history_ok = false;
}
// Dans la version 6.0.1, une seule offre invalide fait refuser tout le lot (HTTP 422).
echo json_encode(['offers' => $ok, 'rejected' => $rejected, 'history_ok' => $history_ok,
                  'batch_ok' => !$rejected && $history_ok]);
