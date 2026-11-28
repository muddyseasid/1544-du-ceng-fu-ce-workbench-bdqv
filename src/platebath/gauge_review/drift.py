from collections import defaultdict

from .contracts import (HIGH, LOW, DIRECTION_WORD, WindowVerdict,
                        WINDOW_SUSPECT, WINDOW_CONFIRMED, WINDOW_CLEARED, WINDOW_AMBIENT)
from .windows import qualified_at


def classify(reading, band):
    """签认读数相对独立校准区间的位置; 区间缺失时无法分类。"""
    if band is None or band[0] is None or band[1] is None:
        return None
    lower, upper = band
    if reading > upper:
        return HIGH
    if reading < lower:
        return LOW
    return 0


def majority_drift(verdicts):
    """可核读数中同向超区间占多数时给出方向, 否则为零。"""
    usable = [item for item in verdicts if item is not None]
    if not usable:
        return 0
    high = usable.count(HIGH)
    low = usable.count(LOW)
    within = len(usable) - high - low
    if high + low <= within or high == low:
        return 0
    return HIGH if high > low else LOW


def confirm_window(window, signoffs, bands, cohorts, checks):
    """用拟合窗厚差回归树估计和独立校准区间核查跨区读数偏移。

    两个以上作业区同向超区间才证实量具失准; 同槽合格量具也同向偏时,
    偏移可由槽液解释, 单凭偏移不扣签。
    """
    racks = tuple(item for item in signoffs if item.gauge == window.gauge and window.covers(item.day))
    keys = tuple(item.key for item in racks)
    by_cohort = defaultdict(list)
    for item in racks:
        by_cohort[cohorts.get(item.key, '未建档')].append(classify(item.reading, bands.get(item.key)))
    drifted = {}
    for cohort in sorted(by_cohort):
        direction = majority_drift(by_cohort[cohort])
        if direction:
            drifted[cohort] = direction
    direction = 0
    for candidate in (HIGH, LOW):
        if sum(1 for found in drifted.values() if found == candidate) >= 2:
            direction = candidate
            break
    if not direction:
        classifiable = [cohort for cohort, verdicts in by_cohort.items() if any(item is not None for item in verdicts)]
        if len(classifiable) < 2:
            return WindowVerdict(window, WINDOW_SUSPECT, '跨区可核样本不足两个作业区，继续排查', 0, keys)
        return WindowVerdict(window, WINDOW_CLEARED, '未见两个以上作业区同向超区间，排除失准', 0, keys)
    word = DIRECTION_WORD[direction]
    for tank in sorted({item.tank for item in racks}):
        peers = [item for item in signoffs
                 if item.tank == tank and item.gauge != window.gauge
                 and window.covers(item.day) and qualified_at(checks, item.gauge, window.end)]
        if peers and majority_drift([classify(item.reading, bands.get(item.key)) for item in peers]) == direction:
            return WindowVerdict(window, WINDOW_AMBIENT,
                                 f'同槽 {tank} 的合格量具亦{word}，单凭偏移不扣签', direction, keys)
    zones = '、'.join(cohort for cohort, found in drifted.items() if found == direction)
    return WindowVerdict(window, WINDOW_CONFIRMED,
                         f'{zones} 多数读数{word}超独立校准区间，失准时段证实', direction, keys)
