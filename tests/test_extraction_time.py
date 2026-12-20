"""Probe tests for 12-hour clock spellings after a numeric date. A misread "12:00 AM" used to land 12 hours late,
after the real deadline, so the "due" reminder fired too late."""
import pytest

from academic_os.extraction import extract_date_nodes


@pytest.mark.parametrize('text, expected', [
    ('Due: 2026-12-19 12:00 AM', '2026-12-19T00:00:00+08:00'),
    ('Due: 2026-12-19 12:30 am', '2026-12-19T00:30:00+08:00'),
    ('Due: 2026-12-18 12:00 PM', '2026-12-18T12:00:00+08:00'),
    ('Due: 2026-12-18 12:45 p.m.', '2026-12-18T12:45:00+08:00'),
    ('Due: 2026-12-18 11:59 PM', '2026-12-18T23:59:00+08:00'),
    ('Due: 2026-12-18 5:00pm', '2026-12-18T17:00:00+08:00'),
    ('Due: 2026-12-18 11:59 p.m.', '2026-12-18T23:59:00+08:00'),
    ('Due: 2026-12-18 11:59 P.M. sharp', '2026-12-18T23:59:00+08:00'),
    ('Due: 2026-12-18 9:30 a.m.', '2026-12-18T09:30:00+08:00'),
    ('Due: 2026-12-18 09:30 A.M.', '2026-12-18T09:30:00+08:00'),
    ('Due: 2026/12/18 11:59PM', '2026-12-18T23:59:00+08:00'),
    ('截止：2026年12月18日 11:59 PM', '2026-12-18T23:59:00+08:00'),
    ('Due: 2026-12-18 23:59', '2026-12-18T23:59:00+08:00'),
    ('Due: 2026-12-18 17:00 PM', '2026-12-18T17:00:00+08:00'),  # already 24-hour: left as written
    ('Due: 2026-12-18 10:00 Amsterdam time', '2026-12-18T10:00:00+08:00'),  # "Am..." is a word, not a.m.
    ('Due: 2026-12-18 10:00 pmc building', '2026-12-18T10:00:00+08:00'),
])
def test_am_pm_after_the_time(text, expected):
    nodes = extract_date_nodes(text, 'Asia/Hong_Kong')
    assert [n['due_at'] for n in nodes] == [expected]


def test_date_without_time_stays_date_only():
    node = extract_date_nodes('Submit by 2026-12-18 PM', 'Asia/Hong_Kong')[0]
    assert node['due_at'] is None and node['all_day'] and node['date'] == '2026-12-18'
