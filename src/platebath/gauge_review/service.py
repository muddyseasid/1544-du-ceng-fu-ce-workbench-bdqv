from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from math import isfinite
from unicodedata import normalize

from ..retest_bench.contracts import RISK_CUTOFF
from .contracts import (GaugeCheck, RackSignoff, Remeasure, ReviewCase, ReviewReport,
                        RemeasureOrder, Disposition, DIRECTION_WORD,
                        VALID, PROBING, SUSPENDED, RESTORED, REJECTED,
                        WINDOW_SUSPECT, WINDOW_CONFIRMED, WINDOW_CLEARED, WINDOW_AMBIENT)
from .drift import confirm_window
from .windows import suspect_windows, qualified_at

# 拟合 [0,40) 与校准 [42,62) 的右端; 排查实绩不得进入这两个窗
FIT_HORIZON = 62


def _text(value, field):
    if not isinstance(value, str):
        raise ValueError(f'{field} 须为文本')
    result = normalize('NFKC', value).strip()
    if not result or len(result) > 64 or not result.isprintable():
        raise ValueError(f'{field} 文本无效')
    return result


def _day(value, field='day'):
    if type(value) is not int or not 0 <= value <= 3650:
        raise ValueError(f'{field} 应为 0 至 3650 的整数工日')
    return value


def _measure(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or not 0 <= value <= 10000:
        raise ValueError(f'{field} 须为 0 至 10000 的有限读数')
    return float(value)


def _rows(document, field):
    rows = document.get(field, ())
    if not isinstance(rows, (list, tuple)):
        raise ValueError(f'{field} 须为数组')
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError(f'{field} 条目须为 JSON 对象')
    return rows


def parse_review(document):
    if not isinstance(document, Mapping):
        raise ValueError('复核请求须为 JSON 对象')
    if set(document) - {'checks', 'signoffs', 'remeasures'}:
        raise ValueError('复核字段未登记')
    checks = []
    for row in _rows(document, 'checks'):
        passed = row.get('passed')
        if type(passed) is not bool:
            raise ValueError('passed 须为布尔值')
        checks.append(GaugeCheck(_text(row.get('gauge'), 'gauge'), _day(row.get('day')), passed))
    signoffs = []
    for row in _rows(document, 'signoffs'):
        signoffs.append(RackSignoff(_text(row.get('key'), 'key'), _text(row.get('gauge'), 'gauge'),
                                    _text(row.get('tank'), 'tank'), _day(row.get('day')),
                                    _measure(row.get('reading'), 'reading')))
    if not signoffs:
        raise ValueError('复核至少需要一条签认')
    if len({item.key for item in signoffs}) != len(signoffs):
        raise ValueError('签认单号重复')
    remeasures = []
    for row in _rows(document, 'remeasures'):
        remeasures.append(Remeasure(_text(row.get('key'), 'key'), _text(row.get('gauge'), 'gauge'),
                                    _day(row.get('day')), _measure(row.get('value'), 'value')))
    return ReviewCase(tuple(checks), tuple(signoffs), tuple(remeasures))


def investigation_keys(case):
    """排查实绩单号: 这些单据的实绩不得进入训练和校准。"""
    return frozenset(item.key for item in case.remeasures)


def screen_fitting(entries, keys):
    """排查实绩不进训练和校准: 屏蔽可能落入拟合/校准窗的排查实绩。

    排查中的单号一旦带着实绩进入拟合或校准窗, 模型会吸收调查结论,
    构成标签泄漏。屏蔽后单据以缺实绩身份落在窗口之外, 缘由留在窗口隔离。
    """
    kept = []
    masked = []
    for entry in entries:
        if entry.key in keys and entry.day < FIT_HORIZON and entry.outcome is not None:
            masked.append(entry.key)
            kept.append(replace(entry, outcome=None, result_day=None, observed=True))
        else:
            kept.append(entry)
    return tuple(kept), tuple(sorted(masked))


def assert_no_leak(windows, keys):
    for name in ('train', 'calibration'):
        leaked = sorted(item.key for item in getattr(windows, name) if item.key in keys and item.outcome is not None)
        if leaked:
            raise ValueError(f'排查实绩流入{name}窗: ' + '、'.join(leaked))


def run_review(bands, cohorts, case, limit=RISK_CUTOFF):
    """按疑似时段裁定每挂处置。

    时段未证实前挂具只标记待排查, 不整段扣留; 失准时段一经证实,
    落在独立校准区间内的读数同样停用原签; 补测单按挂具去重, 重试不重复发单。
    """
    verdicts = tuple(confirm_window(window, case.signoffs, bands, cohorts, case.checks)
                     for window in suspect_windows(case.checks))
    by_gauge = defaultdict(list)
    for verdict in verdicts:
        by_gauge[verdict.window.gauge].append(verdict)
    stages = {}
    orders = {}
    for item in sorted(case.signoffs, key=lambda row: (row.day, row.key)):
        covering = [verdict for verdict in by_gauge.get(item.gauge, ()) if verdict.window.covers(item.day)]
        if not covering:
            stages[item.key] = [(VALID, '量具校验未见失准，原签有效')]
            continue
        chosen = max(covering, key=lambda verdict: verdict.window.end)
        window = chosen.window
        trail = [(PROBING, f'校验日志圈出疑似时段 ({window.begin},{window.end}]')]
        if chosen.verdict == WINDOW_CONFIRMED:
            trail.append((SUSPENDED, chosen.basis + '；失准时段一经证实，区间内读数一并停用原签'))
            orders[item.key] = RemeasureOrder(f'RM-{item.key}', item.key, '待补测')
        elif chosen.verdict == WINDOW_AMBIENT:
            trail.append((PROBING, chosen.basis))
        elif chosen.verdict == WINDOW_CLEARED:
            trail.append((VALID, chosen.basis))
        else:
            trail.append((PROBING, chosen.basis))
        stages[item.key] = trail
    ignored = []
    remeasured = {}
    for item in sorted(case.remeasures, key=lambda row: (row.day, row.key)):
        trail = stages.get(item.key)
        if trail is None:
            ignored.append({'单号': item.key, '原因': '无对应签认，补测实绩未受理'})
            continue
        state = trail[-1][0]
        if state in (RESTORED, REJECTED):
            ignored.append({'单号': item.key, '原因': '已有补测结论，重试不重复发补测单'})
            continue
        if state != SUSPENDED:
            ignored.append({'单号': item.key, '原因': '原签未停用，无需补测'})
            continue
        if not qualified_at(case.checks, item.gauge, item.day):
            trail.append((SUSPENDED, f'补测量具 {item.gauge} 当日无合格校验，实绩不予受理'))
            continue
        restored = item.value <= limit
        state = RESTORED if restored else REJECTED
        action = '恢复原签' if restored else '驳回原签'
        word = '未超' if restored else '超出'
        trail.append((state, f'合格量具 {item.gauge} 补测实绩 {item.value:.2f}μm {word}限值 {limit}，按新实绩{action}'))
        remeasured[item.key] = item.value
        orders[item.key] = replace(orders[item.key], state='已闭环')
    signoff_by_key = {item.key: item for item in case.signoffs}
    dispositions = []
    for key in sorted(stages):
        item = signoff_by_key[key]
        trail = tuple(stages[key])
        state, basis = trail[-1]
        order = orders.get(key)
        dispositions.append(Disposition(key, state, basis, item.gauge, item.tank, item.reading, item.day,
                                        order.order if order else None, remeasured.get(key), trail))
    return ReviewReport(verdicts, tuple(dispositions),
                        tuple(sorted(orders.values(), key=lambda row: row.order)), tuple(ignored))


def window_evidence(report):
    return [{'量具': verdict.window.gauge,
             '疑似时段': f'({verdict.window.begin},{verdict.window.end}]',
             '裁定': verdict.verdict, '方向': DIRECTION_WORD[verdict.direction],
             '涉及挂具': len(verdict.racks), '依据': verdict.basis}
            for verdict in report.verdicts]


def disposition_evidence(report):
    return [item.evidence() for item in report.dispositions]


def rack_disposition(report, key):
    for item in report.dispositions:
        if item.key == key:
            return item.evidence()
    return None
