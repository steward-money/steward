"""What the setup window tells Steward (simple install, project 8): one JSON value of a fixed shape, at most 1024
bytes, read from one environment name. Anything else is stored nowhere, and no refusal repeats what arrived."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward.db.directory_models import DirectoryMeta
from steward.services.window_notice import ENV, KEY, MAX_BYTES, VERSION_RE, BadNotice, Notice, parse, read, store

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
GOOD = '{"v":1,"at":"2026-11-28T11:59:00Z","update":"0.3.0","phone_expires":"2027-05-20"}'


def test_the_names_and_the_limit_are_these():
    assert (ENV, MAX_BYTES, KEY) == ("STEWARD_WINDOW_NOTICE", 1024, "window_notice")


def test_a_notice_of_the_exact_shape_is_read():
    assert parse(GOOD, NOW) == Notice(datetime(2026, 11, 28, 11, 59, tzinfo=timezone.utc), "0.3.0", date(2027, 5, 20))


def test_a_notice_with_nothing_to_say_is_read():
    raw = '{"v":1,"at":"2026-11-28T11:59:00Z","update":null,"phone_expires":null}'
    assert parse(raw, NOW) == Notice(datetime(2026, 11, 28, 11, 59, tzinfo=timezone.utc), None, None)


BAD = ['', 'null', '[]', '{}', GOOD[:-1] + ',"x":1}', GOOD.replace('"v":1', '"v":true'), GOOD.replace('"v":1', '"v":2'),
       GOOD.replace('0.3.0', '0.3.0<b>'), GOOD.replace('0.3.0', '0.3'), GOOD.replace('0.3.0', '1' * 5 + '.0.0'),
       GOOD.replace('"0.3.0"', '3'), GOOD.replace('2026-11-28T11:59:00Z', '2027-11-28T11:59:00Z'),
       GOOD.replace('2026-11-28T11:59:00Z', '2026-11-28T11:59:00'), GOOD.replace('2027-05-20', 'tomorrow'),
       GOOD.replace('2027-05-20', '1999-01-01'), GOOD.replace('"v":1', '"v":1,"v":1'), GOOD + ' ' * 2000,
       # and: 1.0 is not the integer 1, a version in another script's digits, a version with a newline after it, a time
       # that is only a date, a time that isn't text, a date in another of ISO's forms, one past ten years, a key
       # missing, a number that isn't one, nesting deeper than a parser goes, and a zone that isn't ASCII
       GOOD.replace('"v":1', '"v":1.0'), GOOD.replace('0.3.0', '0.٣.0'), GOOD.replace('0.3.0', '0.3.0\\n'),
       GOOD.replace('2026-11-28T11:59:00Z', '2026-11-28'), GOOD.replace('"2026-11-28T11:59:00Z"', '1764331140'),
       GOOD.replace('2027-05-20', '20270520'), GOOD.replace('2027-05-20', '2027-W20-4'),
       GOOD.replace('2027-05-20', '2036-11-29'), GOOD.replace(',"phone_expires":"2027-05-20"', ''),
       GOOD.replace('"v":1', '"v":NaN'), '[' * 1000, GOOD.replace('"0.3.0"', '{"a":' * 150 + '1' + '}' * 150),
       GOOD.replace('11:59:00Z', '11:59:00＋00:00'), GOOD.replace('"0.3.0"', '"0.3.0\ud800"')]


@pytest.mark.parametrize("raw", BAD)
def test_a_notice_of_another_shape_is_refused_without_echo(raw):
    with pytest.raises(BadNotice) as e:
        parse(raw, NOW)
    assert raw == '' or raw not in str(e.value)
    assert not any(part in str(e.value) for part in ("0.3", "2026", "2027", "<b>", "tomorrow"))
    assert e.value.__cause__ is None and e.value.__suppress_context__      # nor does a cause carry it


def test_the_last_day_a_date_may_be_is_ten_years_on_and_the_first_is_2020():
    assert parse(GOOD.replace('2027-05-20', '2036-11-28'), NOW).phone_expires == date(2036, 11, 28)
    assert parse(GOOD.replace('2027-05-20', '2020-01-01'), NOW).phone_expires == date(2020, 1, 1)
    with pytest.raises(BadNotice):
        parse(GOOD.replace('2027-05-20', '2019-12-31'), NOW)
    leap = datetime(2028, 2, 29, 12, tzinfo=timezone.utc)      # ten years after a leap day is the 28th
    at = '2028-02-29T11:00:00Z'
    assert parse(GOOD.replace('2026-11-28T11:59:00Z', at).replace('2027-05-20', '2038-02-28'), leap)
    with pytest.raises(BadNotice):
        parse(GOOD.replace('2026-11-28T11:59:00Z', at).replace('2027-05-20', '2038-03-01'), leap)


def test_a_time_up_to_a_day_ahead_is_taken_and_any_zone_is_read():
    assert parse(GOOD.replace('2026-11-28T11:59:00Z', '2026-11-29T12:00:00Z'), NOW).at == NOW + timedelta(days=1)
    assert parse(GOOD.replace('11:59:00Z', '03:59:00-08:00'), NOW).at == datetime(2026, 11, 28, 11, 59,
                                                                                tzinfo=timezone.utc)
    with pytest.raises(BadNotice):
        parse(GOOD.replace('2026-11-28T11:59:00Z', '2026-11-29T12:00:01Z'), NOW)


def test_exactly_the_limit_is_read_and_a_byte_more_is_not():
    pad = MAX_BYTES - len(GOOD.encode())
    assert parse(GOOD + ' ' * pad, NOW).update == "0.3.0"
    with pytest.raises(BadNotice):
        parse(GOOD + ' ' * (pad + 1), NOW)
    with pytest.raises(BadNotice):          # the limit counts bytes, not characters
        parse(GOOD + ' ' * (pad // 3 + 1), NOW)


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(raw=st.one_of(st.text(max_size=1500), st.dictionaries(st.sampled_from(["v", "at", "update", "phone_expires", "x"]),
       st.one_of(st.none(), st.integers(), st.booleans(), st.text(max_size=40))).map(json.dumps)))
def test_only_a_notice_of_the_exact_shape_is_stored(ddb, raw):
    """Whatever arrives, either it parses to a Notice whose every field is in its shape, or nothing changes."""
    before = read(ddb, NOW)
    try:
        n = parse(raw, NOW)
    except BadNotice:
        assert read(ddb, NOW) == before
    else:
        assert (n.update is None or VERSION_RE.fullmatch(n.update)) and n.at <= NOW + timedelta(days=1)
        assert n.at.utcoffset() is not None
        assert n.phone_expires is None or date(2020, 1, 1) <= n.phone_expires <= date(2036, 11, 28)
        assert len(raw.encode()) <= MAX_BYTES


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(at=st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2026, 11, 28),
                       timezones=st.integers(-14 * 60, 14 * 60).map(lambda m: timezone(timedelta(minutes=m)))),
       update=st.one_of(st.none(), st.from_regex(VERSION_RE, fullmatch=True)),
       expires=st.one_of(st.none(), st.dates(min_value=date(2020, 1, 1), max_value=date(2036, 11, 28))))
def test_what_is_stored_is_what_is_read_back(ddb, at, update, expires):
    notice = Notice(at, update, expires)
    store(ddb, notice)
    assert read(ddb, NOW) == notice
    assert len(ddb.get(DirectoryMeta, KEY).value.encode()) <= MAX_BYTES


def test_a_later_notice_takes_the_place_of_the_one_before(ddb):
    assert read(ddb, NOW) is None
    store(ddb, parse(GOOD, NOW))
    store(ddb, Notice(NOW, None, None))
    assert read(ddb, NOW) == Notice(NOW, None, None)
    assert ddb.query(DirectoryMeta).filter_by(key=KEY).count() == 1


def test_a_stored_notice_that_no_longer_parses_reads_as_none(ddb):
    store(ddb, parse(GOOD, NOW))
    row = ddb.get(DirectoryMeta, KEY)
    for value in ("", "not json", "[]", row.value.replace("0.3.0", "<script>"), row.value.replace('"v":1', '"v":2')):
        row.value = value
        ddb.commit()
        assert read(ddb, NOW) is None
