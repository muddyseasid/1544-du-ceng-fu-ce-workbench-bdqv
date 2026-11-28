import pytest

from platebath.bath_lots.service import build_windows
from platebath.entry import app
from platebath.gauge_review.contracts import (GaugeCheck, RackSignoff, Remeasure, ReviewCase,
                                              VALID, PROBING, SUSPENDED, RESTORED, REJECTED,
                                              WINDOW_SUSPECT, WINDOW_CONFIRMED, WINDOW_CLEARED, WINDOW_AMBIENT)
from platebath.gauge_review.service import (parse_review, run_review, screen_fitting, assert_no_leak,
                                            investigation_keys, rack_disposition)
from platebath.gauge_review.windows import suspect_windows, qualified_at
from platebath.hanger_tickets.service import load_samples
from platebath.pipeline import open_fixture, open_review_fixture, preview_review

ROUTE = '/api/platebath/review'


def case(checks=(), signoffs=(), remeasures=()):
    return ReviewCase(tuple(checks), tuple(signoffs), tuple(remeasures))


def signoff(key, gauge='GM-2', tank='一槽', day=15, reading=3.0):
    return RackSignoff(key, gauge, tank, day, reading)


def two_zone_drift():
    """GM-2 在甲、乙两区同向偏厚, GM-9 全程合格且读数正常。"""
    checks = [GaugeCheck('GM-2', 10, True), GaugeCheck('GM-2', 20, False),
              GaugeCheck('GM-9', 19, True)]
    signoffs = [signoff('A1', 'GM-2', '甲槽', 12, 3.6), signoff('A2', 'GM-2', '甲槽', 13, 3.7),
                signoff('A3', 'GM-2', '甲槽', 14, 2.0),
                signoff('B1', 'GM-2', '乙槽', 15, 3.8), signoff('B2', 'GM-2', '乙槽', 16, 3.9),
                signoff('C1', 'GM-9', '丙槽', 15, 2.0)]
    bands = {key: (0.5, 3.0) for key in ('A1', 'A2', 'A3', 'B1', 'B2', 'C1')}
    cohorts = {'A1': '甲区', 'A2': '甲区', 'A3': '甲区', 'B1': '乙区', 'B2': '乙区', 'C1': '丙区'}
    return checks, signoffs, bands, cohorts


def states(report):
    return {item.key: item.state for item in report.dispositions}


def test_log_only_circles_suspect_window_without_confirmed_drift():
    # 校验日志只能圈出可能的时段: 跨区样本不足时不扣签, 也不整段扣留
    checks = [GaugeCheck('GM-2', 10, True), GaugeCheck('GM-2', 20, False)]
    signoffs = [signoff('A1', 'GM-2', '甲槽', 12, 3.9), signoff('A2', 'GM-2', '甲槽', 25, 3.9)]
    bands = {'A1': (0.5, 3.0), 'A2': (0.5, 3.0)}
    cohorts = {'A1': '甲区', 'A2': '甲区'}
    report = run_review(bands, cohorts, case(checks, signoffs))
    assert report.verdicts[0].verdict == WINDOW_SUSPECT
    assert states(report) == {'A1': PROBING, 'A2': VALID}
    assert not report.orders


def test_suspect_window_span_and_closure():
    windows = suspect_windows([GaugeCheck('GM-1', 5, True), GaugeCheck('GM-1', 9, False),
                               GaugeCheck('GM-1', 11, False), GaugeCheck('GM-1', 12, True),
                               GaugeCheck('GM-1', 15, False)])
    assert [(w.begin, w.end) for w in windows] == [(5, 11), (12, 15)]
    assert windows[0].covers(6) and windows[0].covers(11) and not windows[0].covers(5)
    assert qualified_at([GaugeCheck('GM-1', 5, True), GaugeCheck('GM-1', 9, False)], 'GM-1', 8)
    assert not qualified_at([GaugeCheck('GM-1', 5, True), GaugeCheck('GM-1', 9, False)], 'GM-1', 9)
    assert not qualified_at([], 'GM-1', 5)


def test_confirmed_window_suspends_in_interval_readings():
    # 失准时段一经证实, 读数落在区间内的挂具也停用原签; 只追回超区间的单会漏掉同段失准读数
    checks, signoffs, bands, cohorts = two_zone_drift()
    report = run_review(bands, cohorts, case(checks, signoffs))
    assert report.verdicts[0].verdict == WINDOW_CONFIRMED
    assert states(report) == {'A1': SUSPENDED, 'A2': SUSPENDED, 'A3': SUSPENDED,
                              'B1': SUSPENDED, 'B2': SUSPENDED, 'C1': VALID}
    a3 = next(item for item in report.dispositions if item.key == 'A3')
    assert bands['A3'][0] <= a3.original <= bands['A3'][1]
    assert a3.order == 'RM-A3' and '区间内读数一并停用' in a3.basis
    assert {order.key for order in report.orders} == {'A1', 'A2', 'A3', 'B1', 'B2'}


def test_cross_region_drift_needs_two_zones():
    checks, signoffs, bands, cohorts = two_zone_drift()
    cohorts = {**cohorts, 'B1': '甲区', 'B2': '甲区'}
    report = run_review(bands, cohorts, case(checks, signoffs))
    assert report.verdicts[0].verdict == WINDOW_SUSPECT
    assert set(states(report).values()) == {PROBING, VALID}


def test_same_tank_qualified_gauge_same_direction_blocks_suspension():
    # 同槽的合格量具也同向偏时, 单凭偏移不扣签
    checks, signoffs, bands, cohorts = two_zone_drift()
    signoffs = signoffs + [signoff('P1', 'GM-9', '甲槽', 15, 3.8), signoff('P2', 'GM-9', '甲槽', 16, 3.9)]
    bands = {**bands, 'P1': (0.5, 3.0), 'P2': (0.5, 3.0)}
    cohorts = {**cohorts, 'P1': '甲区', 'P2': '甲区'}
    report = run_review(bands, cohorts, case(checks, signoffs))
    assert report.verdicts[0].verdict == WINDOW_AMBIENT
    assert '单凭偏移不扣签' in report.verdicts[0].basis
    for key in ('A1', 'A2', 'A3', 'B1', 'B2'):
        assert states(report)[key] == PROBING
    assert not report.orders


def test_unqualified_peer_does_not_block_confirmation():
    checks, signoffs, bands, cohorts = two_zone_drift()
    checks = [check for check in checks if check.gauge != 'GM-9']
    signoffs = signoffs + [signoff('P1', 'GM-9', '甲槽', 15, 3.8), signoff('P2', 'GM-9', '甲槽', 16, 3.9)]
    bands = {**bands, 'P1': (0.5, 3.0), 'P2': (0.5, 3.0)}
    cohorts = {**cohorts, 'P1': '甲区', 'P2': '甲区'}
    report = run_review(bands, cohorts, case(checks, signoffs))
    assert report.verdicts[0].verdict == WINDOW_CONFIRMED


def test_remeasure_restores_or_rejects_by_new_actual_and_keeps_original():
    checks, signoffs, bands, cohorts = two_zone_drift()
    remeasures = [Remeasure('A1', 'GM-9', 21, 1.8), Remeasure('B1', 'GM-9', 21, 3.4)]
    report = run_review(bands, cohorts, case(checks, signoffs, remeasures))
    found = states(report)
    assert found['A1'] == RESTORED and found['B1'] == REJECTED
    a1 = next(item for item in report.dispositions if item.key == 'A1')
    assert a1.original == 3.6 and a1.original_day == 12 and a1.remeasure == 1.8
    assert [state for state, _ in a1.history] == [PROBING, SUSPENDED, RESTORED]
    closed = {order.key: order.state for order in report.orders}
    assert closed['A1'] == closed['B1'] == '已闭环' and closed['A2'] == '待补测'


def test_remeasure_by_unqualified_gauge_is_not_accepted():
    checks, signoffs, bands, cohorts = two_zone_drift()
    remeasures = [Remeasure('A1', 'GM-2', 21, 1.8)]
    report = run_review(bands, cohorts, case(checks, signoffs, remeasures))
    a1 = next(item for item in report.dispositions if item.key == 'A1')
    assert a1.state == SUSPENDED and a1.remeasure is None
    assert '无合格校验' in a1.basis
    assert {order.key: order.state for order in report.orders}['A1'] == '待补测'


def test_retry_does_not_duplicate_remeasure_orders():
    checks, signoffs, bands, cohorts = two_zone_drift()
    remeasures = [Remeasure('A1', 'GM-9', 21, 1.8), Remeasure('A1', 'GM-9', 22, 1.9)]
    report = run_review(bands, cohorts, case(checks, signoffs, remeasures))
    assert [order.key for order in report.orders].count('A1') == 1
    assert states(report)['A1'] == RESTORED
    assert report.ignored == ({'单号': 'A1', '原因': '已有补测结论，重试不重复发补测单'},)
    again = run_review(bands, cohorts, case(checks, signoffs, remeasures))
    assert again == report


def test_investigation_actuals_never_enter_training_or_calibration():
    # 排查实绩不进训练和校准, 避免标签泄漏
    fixture = open_fixture()
    review = open_review_fixture()
    keys = investigation_keys(parse_review(review))
    intake = load_samples(fixture['records'], fixture['as_of'])
    kept, masked = screen_fitting(intake.entries, keys)
    assert_no_leak(build_windows(kept), keys)
    leaked = [dict(row, key='PL-1253', day=30, received=31, revision=2, result_day=33, outcome=2.5)
              for row in fixture['records'][:1]]
    intake = load_samples(leaked + fixture['records'], fixture['as_of'])
    with pytest.raises(ValueError, match='排查实绩'):
        assert_no_leak(build_windows(intake.entries), keys)
    kept, masked = screen_fitting(intake.entries, keys)
    assert masked == ('PL-1253',)
    assert_no_leak(build_windows(kept), keys)


def test_parse_review_rejects_bad_documents():
    with pytest.raises(ValueError, match='签认'):
        parse_review({'signoffs': []})
    with pytest.raises(ValueError, match='未登记'):
        parse_review({'signoffs': [{'key': 'A', 'gauge': 'G', 'tank': 'T', 'day': 1, 'reading': 1}], 'extra': 1})
    with pytest.raises(ValueError, match='重复'):
        parse_review({'signoffs': [{'key': 'A', 'gauge': 'G', 'tank': 'T', 'day': 1, 'reading': 1},
                                   {'key': 'A', 'gauge': 'G', 'tank': 'T', 'day': 2, 'reading': 2}]})


def test_preset_review_scenario_states():
    report = preview_review()
    verdicts = {item['量具']: item['裁定'] for item in report['windows']}
    assert verdicts == {'GM-2': WINDOW_CONFIRMED, 'GM-5': WINDOW_AMBIENT, 'GM-7': WINDOW_CLEARED}
    found = {item['单号']: item['处置'] for item in report['dispositions']}
    assert found['PL-1253'] == RESTORED and found['PL-1254'] == REJECTED
    assert found['PL-1262'] == SUSPENDED
    assert {key for key, state in found.items() if state == PROBING} == {'PL-1257', 'PL-1258', 'PL-1261', 'PL-1263'}
    assert {key for key, state in found.items() if state == VALID} == {'PL-1264', 'PL-1265', 'PL-1267', 'PL-1272'}
    assert len({order['补测单'] for order in report['orders']}) == len(report['orders']) == 5
    assert preview_review() == report


def test_workbench_queries_each_rack_disposition_and_basis():
    client = app.test_client()
    overview = client.get(ROUTE).get_json()
    assert overview['windows'] and overview['dispositions'] and overview['orders']
    row = client.get(ROUTE + '/PL-1262').get_json()
    assert row['处置'] == SUSPENDED and row['依据'] and row['补测单'] == 'RM-PL-1262'
    assert row['原签读数'] == 2.40 and row['留痕']
    assert client.get(ROUTE + '/PL-0000').status_code == 404


def test_workbench_review_post_and_validation():
    client = app.test_client()
    review = open_review_fixture()
    posted = client.post(ROUTE, json={'review': review})
    assert posted.status_code == 200
    assert posted.get_json()['run_id'] == preview_review()['run_id']
    assert client.post(ROUTE, json={'records': [{}], 'review': review}).status_code == 422
    assert client.post(ROUTE, json={'capacity': 3}).status_code == 422
    assert client.post(ROUTE, json={'review': {'signoffs': [{'key': 'PL-0000', 'gauge': 'G', 'tank': 'T', 'day': 90, 'reading': 1}]}}).status_code == 422
