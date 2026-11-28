from dataclasses import dataclass

REVIEW_POLICY = 'platebath.gaugereview.20261128.v1'

# 每挂处置状态
VALID = '有效'
PROBING = '待排查'
SUSPENDED = '停用原签'
RESTORED = '恢复'
REJECTED = '驳回'

# 疑似时段裁定
WINDOW_SUSPECT = '疑似待查'
WINDOW_CONFIRMED = '失准证实'
WINDOW_CLEARED = '排查排除'
WINDOW_AMBIENT = '槽液同向'

# 偏移方向
HIGH = 1
LOW = -1

DIRECTION_WORD = {HIGH: '偏厚', LOW: '偏薄', 0: '—'}


@dataclass(frozen=True, slots=True)
class GaugeCheck:
    """校验日志条目: 量具在某工日的校验结论"""
    gauge: str
    day: int
    passed: bool


@dataclass(frozen=True, slots=True)
class RackSignoff:
    """镀层签认: 挂具由某量具在某工日测厚签认"""
    key: str
    gauge: str
    tank: str
    day: int
    reading: float


@dataclass(frozen=True, slots=True)
class Remeasure:
    """排查实绩: 补测回传的新读数"""
    key: str
    gauge: str
    day: int
    value: float


@dataclass(frozen=True, slots=True)
class ReviewCase:
    checks: tuple[GaugeCheck, ...]
    signoffs: tuple[RackSignoff, ...]
    remeasures: tuple[Remeasure, ...]


@dataclass(frozen=True, slots=True)
class SuspectWindow:
    """校验日志圈出的可能时段: 末次合格(不含)到失准校验(含)"""
    gauge: str
    begin: int
    end: int

    def __post_init__(self):
        if self.begin >= self.end:
            raise ValueError('疑似时段边界应为递增整数日')

    def covers(self, day):
        return self.begin < day <= self.end


@dataclass(frozen=True, slots=True)
class WindowVerdict:
    window: SuspectWindow
    verdict: str
    basis: str
    direction: int
    racks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RemeasureOrder:
    order: str
    key: str
    state: str

    def evidence(self):
        return {'补测单': self.order, '单号': self.key, '状态': self.state}


@dataclass(frozen=True, slots=True)
class Disposition:
    """每挂的处置和依据, 原签留查"""
    key: str
    state: str
    basis: str
    gauge: str
    tank: str
    original: float
    original_day: int
    order: str | None
    remeasure: float | None
    history: tuple[tuple[str, str], ...]

    def evidence(self):
        return {'单号': self.key, '处置': self.state, '依据': self.basis,
                '原测量具': self.gauge, '槽位': self.tank,
                '原签读数': self.original, '原签工日': self.original_day,
                '补测单': self.order, '新实绩': self.remeasure,
                '留痕': [{'状态': state, '依据': basis} for state, basis in self.history]}


@dataclass(frozen=True, slots=True)
class ReviewReport:
    verdicts: tuple[WindowVerdict, ...]
    dispositions: tuple[Disposition, ...]
    orders: tuple[RemeasureOrder, ...]
    ignored: tuple[dict, ...]
