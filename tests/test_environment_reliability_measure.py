from tools.environment_reliability_measure import _measurement_stop_reason


def test_battery_measurement_stops_at_twenty_percent():
    assert (
        _measurement_stop_reason(
            {'source': 'battery', 'battery_percent': 20, 'power_saver': False},
            'battery',
            False,
        )
        == 'battery_at_or_below_20_percent_or_power_unknown'
    )
    assert (
        _measurement_stop_reason(
            {'source': 'battery', 'battery_percent': 21, 'power_saver': False},
            'battery',
            False,
        )
        is None
    )


def test_ac_measurement_stops_if_power_source_changes():
    assert (
        _measurement_stop_reason(
            {'source': 'battery', 'battery_percent': 75, 'power_saver': False},
            'AC',
            False,
        )
        == 'power_source_changed'
    )
