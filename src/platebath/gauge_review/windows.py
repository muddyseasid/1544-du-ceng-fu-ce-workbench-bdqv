from collections import defaultdict

from .contracts import SuspectWindow


def suspect_windows(checks):
    """校验日志只能圈出可能的时段。

    失准校验与上一次合格校验之间是量具可能失准的时段; 再次合格后时段闭合,
    连续失准顺延时段终点。日志本身不能证实失准, 时段需经跨区偏移核查裁定。
    """
    by_gauge = defaultdict(list)
    for check in checks:
        by_gauge[check.gauge].append(check)
    found = []
    for gauge in sorted(by_gauge):
        ordered = sorted(by_gauge[gauge], key=lambda item: (item.day, item.passed))
        last_pass = -1
        open_window = None
        for check in ordered:
            if check.passed:
                if open_window is not None:
                    found.append(open_window)
                    open_window = None
                last_pass = check.day
            elif open_window is None:
                open_window = SuspectWindow(gauge, last_pass, check.day)
            else:
                open_window = SuspectWindow(gauge, open_window.begin, check.day)
        if open_window is not None:
            found.append(open_window)
    return tuple(found)


def qualified_at(checks, gauge, day):
    """量具在某工日是否持有合格校验: 当日或之前最近一次校验须为合格。"""
    history = [check for check in checks if check.gauge == gauge and check.day <= day]
    if not history:
        return False
    latest = max(check.day for check in history)
    return all(check.passed for check in history if check.day == latest)
