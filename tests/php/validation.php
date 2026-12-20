<?php
defined('ABSPATH') || exit;

function rsb6_require($valid) {
    if (!$valid) throw new InvalidArgumentException('Données incomplètes ou incohérentes.');
}
function rsb6_date($v) {
    return is_string($v) && preg_match('/^\d{4}-\d\d-\d\d$/D', $v) && gmdate('Y-m-d', strtotime($v.' UTC')) === $v;
}
function rsb6_code($v) {
    return is_string($v) && preg_match('/^[A-Z]{3}$/D', $v);
}
function rsb6_pair($p) {
    rsb6_require(is_array($p) && count($p) === 4 && isset($p[0], $p[1], $p[2], $p[3]));
    rsb6_require(in_array($p[0], explode(' ', 'CMN RAK RBA TNG AGA FEZ OUD NDR'), true) && rsb6_code($p[1]));
    rsb6_require(rsb6_date($p[2]) && rsb6_date($p[3]));
    $delta = strtotime($p[3].' UTC') - strtotime($p[2].' UTC');
    rsb6_require($delta >= 3*DAY_IN_SECONDS && $delta <= 21*DAY_IN_SECONDS);
    return implode('_', $p);
}
function rsb6_int($n, $min, $max) {
    rsb6_require(is_int($n) && $min <= $n && $n <= $max);
    return $n;
}
function rsb6_label($s) {
    rsb6_require(is_string($s) && strlen($s) <= 160 && trim($s) !== '' && sanitize_text_field($s) === $s);
    return $s;
}
function rsb6_quote($v, $now) {
    foreach (['o','d','out','back','city','total','mad','rate','fxdate','observed','legs','groups','market',
              'currency','compared','deal','previous','reference','days','record'] as $key) rsb6_require(isset($v[$key]));
    $id = rsb6_pair([$v['o'],$v['d'],$v['out'],$v['back']]);
    rsb6_label($v['city']);
    rsb6_int($v['observed'], $now-3000, $now+60);
    rsb6_int($v['compared'], 1, 10);
    foreach (['reference','previous','days'] as $field) rsb6_int($v[$field], 0, 2000000);
    rsb6_require(is_bool($v['deal']) && is_bool($v['record']));
    if ($v['record']) rsb6_require($v['days'] >= 7 && $v['mad'] <= .80*$v['reference']
        && $v['previous']-$v['mad'] >= max(30, .01*$v['previous']));
    if ($v['market'] === 'MA') {
        rsb6_require($v['currency'] === 'MAD' && $v['rate'] === '1' && $v['fxdate'] === '');
    } else {
        rsb6_require($v['market'] === 'FR' && $v['currency'] === 'EUR' && rsb6_date($v['fxdate']));
        rsb6_require(is_string($v['rate']) && preg_match('/^\d{1,2}(\.\d{1,14})?$/D', $v['rate'])
            && (float)$v['rate'] > 5 && (float)$v['rate'] < 20);
        rsb6_require($v['fxdate'] <= gmdate('Y-m-d', $now) && $v['fxdate'] >= gmdate('Y-m-d', $now-5*DAY_IN_SECONDS));
    }
    rsb6_require(is_array($v['legs']) && count($v['legs']) === 2);
    $last = $now;
    foreach (['outbound'=>[$v['o'],$v['d'],$v['out']], 'inbound'=>[$v['d'],$v['o'],$v['back']]] as $k=>$expect) {
        rsb6_require(isset($v['legs'][$k][0]) && count($v['legs'][$k]) <= 2);
        $from = $expect[0];
        foreach ($v['legs'][$k] as $i=>$s) {
            rsb6_require(isset($s['origin'],$s['to'],$s['depart'],$s['land'],$s['start'],$s['end'],$s['flight']));
            rsb6_require($from === $s['origin'] && rsb6_code($s['to']) && $s['to'] !== $from);
            rsb6_int($s['start'], $last+1, $now+345*DAY_IN_SECONDS);
            rsb6_int($s['end'], $s['start']+1, $s['start']+DAY_IN_SECONDS);
            if ($i === 0) rsb6_require(substr($s['depart'],0,10) === $expect[2]);
            foreach (['depart'=>'start','land'=>'end'] as $field=>$utc) {
                rsb6_require(preg_match('/^\d{4}-\d\d-\d\dT\d\d:\d\d$/D', $s[$field]));
                rsb6_require(abs(strtotime($s[$field].' UTC')-$s[$utc]) <= 50500);
            }
            rsb6_require(preg_match('/^[A-Z0-9]{2,3} [A-Z0-9]{1,8}$/D', $s['flight']));
            $from = $s['to'];
            $last = $s['end'];
        }
        rsb6_require($from === $expect[1]);
    }
    rsb6_require(is_array($v['groups']) && count($v['groups']) >= 1 && count($v['groups']) <= 2);
    $sum = 0;
    $seen = [];
    foreach ($v['groups'] as $g) {
        rsb6_require(isset($g['url'],$g['name'],$g['cents'],$g['legs'],$g['specificity'],$g['airline']));
        rsb6_label($g['name']);
        rsb6_require(is_bool($g['airline']) && in_array($g['specificity'], ['unknown','exact_flight','search_results'], true));
        rsb6_require(is_string($g['url']) && strlen($g['url']) <= 4096
            && preg_match('~^https://(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,24}(?:[/?#]|$)~D', $g['url'])
            && !preg_match('~[\s\\\\<>"\x00-\x1f]~', $g['url'])
            && !preg_match('/\.(local|internal|localhost)$/i', wp_parse_url($g['url'], PHP_URL_HOST)));
        rsb6_require(!empty($g['legs']) && is_array($g['legs']));
        $seen = array_merge($seen, $g['legs']);
        $sum += rsb6_int($g['cents'], 1, 100000000);
    }
    rsb6_require($seen === ['outbound','inbound'] && $v['total'] === $sum);
    rsb6_require($v['mad'] === (int)ceil($sum*(float)$v['rate']/100 - 1e-8));
    // Sans horaire de la source, l'heure est celle de la réception par le robot.
    // Une donnée issue d'un ancien robot n'autorise pas implicitement la publication.
    if (!array_key_exists('dated',$v)) $v['dated'] = false;
    rsb6_require(is_bool($v['dated']));
    if (!$v['dated']) { $v['record'] = $v['deal'] = false; }
    $v['expires'] = min($v['observed']+8*HOUR_IN_SECONDS, $v['legs']['outbound'][0]['start']-3600);
    rsb6_require($v['expires'] > $now);
    $v['id'] = $id;
    return $v;
}
