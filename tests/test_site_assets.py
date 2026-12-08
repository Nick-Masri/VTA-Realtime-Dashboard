"""Behind-the-meter solar and storage: inputs, physics, and the bill.

Every check reads Result.site / Result.schedule and recomputes with its own
arithmetic. The small case's buses are out 06:00-16:00, so midday solar can
only reach them through the stationary battery - which is what makes storage
worth testing on it.
"""

import dataclasses

import pytest

from chargeopt import Depot, InputError, solve
from chargeopt.inputs import solar_shape
from tests.conftest import make_small_case

DT = 0.25
TOL = 1e-5


def _solve(**site):
    fleet, blocks, depot, tariff, config = make_small_case()
    depot = Depot(**{**dataclasses.asdict(depot), **site})
    config = dataclasses.replace(config, mip_gap=1e-4)
    result = solve(fleet, blocks, depot, tariff, config)
    assert result.solved, result.status
    return result, depot


@pytest.fixture(scope='module')
def plain():
    return _solve()


@pytest.fixture(scope='module')
def solar_storage():
    return _solve(solar_peak_kw=150, storage_kwh=300, storage_kw=100)


# ----------------------------------------------------------------- inputs

def test_hourly_solar_expands_to_quarters():
    depot = Depot(chargers=1, charger_kw=60, grid_kw=100, solar_kw=list(range(24)))
    profile = depot.solar_profile
    assert len(profile) == 96 and profile[4:8] == [1.0] * 4


def test_solar_shape_is_zero_at_night_and_peaks_at_noon_ish():
    shape = solar_shape(100)
    assert shape[0] == 0 and shape[95] == 0
    assert max(shape) == pytest.approx(100, rel=0.01)
    assert 48 <= shape.index(max(shape)) <= 56


@pytest.mark.parametrize('site, message', [
    ({'solar_kw': [1] * 10}, 'solar_kw needs 24'),
    ({'solar_kw': [-1] * 24}, 'must not be negative'),
    ({'storage_kwh': -5}, 'storage_kwh must not be negative'),
    ({'storage_efficiency': 0}, 'storage_efficiency must be in'),
    ({'storage_soc': 0.05, 'storage_reserve': 0.1}, 'storage_soc must be at least'),
])
def test_bad_site_inputs_are_named(site, message):
    with pytest.raises(InputError, match=message):
        Depot(chargers=1, charger_kw=60, grid_kw=100, **site)


# ----------------------------------------------------------------- physics

def _bus_draw(result):
    return result.schedule.groupby('time')['gridPowToB'].sum()


def test_without_assets_the_meter_is_the_bus_draw(plain):
    result, _ = plain
    site = result.site.set_index('time')
    assert (site['grid_kw'] - _bus_draw(result)).abs().max() < TOL
    assert site[['solar_kw', 'storage_in_kw', 'storage_out_kw']].abs().max().max() < TOL


def test_meter_balances_every_quarter(solar_storage):
    result, _ = solar_storage
    site = result.site.set_index('time')
    supply = site['grid_kw'] + site['solar_kw'] + site['storage_out_kw']
    demand = _bus_draw(result) + site['storage_in_kw']
    assert (supply - demand).abs().max() < 1e-4


def test_solar_used_never_exceeds_the_sun(solar_storage):
    site = solar_storage[0].site
    assert (site['solar_kw'] <= site['solar_available_kw'] + TOL).all()


def test_storage_bookkeeping_and_end_state(solar_storage):
    result, depot = solar_storage
    site = result.site.sort_values('time').reset_index(drop=True)
    eta = depot.storage_efficiency ** 0.5
    e = site['storage_kwh'].to_numpy()
    flow = DT * (eta * site['storage_in_kw'] - site['storage_out_kw'] / eta).to_numpy()
    for i in range(1, len(site)):
        assert e[i] == pytest.approx(e[i - 1] + flow[i - 1], abs=1e-4)
    assert e[0] == pytest.approx(depot.storage_kwh * depot.storage_soc, abs=1e-4)
    # Ends the day holding at least what it started with: no free energy.
    assert e[-1] + flow[-1] >= e[0] - 1e-4
    assert e.min() >= depot.storage_kwh * depot.storage_reserve - 1e-4
    assert (site[['storage_in_kw', 'storage_out_kw']] <= depot.storage_kw + TOL).all().all()


# ----------------------------------------------------------------- the bill

def test_solar_and_storage_cut_the_optimized_bill(plain, solar_storage):
    before = plain[0].summary['optimized']['monthly']
    after = solar_storage[0].summary['optimized']['monthly']
    assert after < before


def test_storage_actually_moves_solar_to_the_buses(solar_storage):
    result, _ = solar_storage
    opt = result.summary['optimized']
    # Buses are away all day, so without the battery almost none would be used.
    assert opt['solar_kwh'] > 50
    assert result.site['storage_out_kw'].sum() * DT > 20


def test_baseline_gets_the_same_hardware(solar_storage):
    summary = solar_storage[0].summary
    assert summary['baseline']['solar_kwh'] >= 0
    assert summary['optimized']['monthly'] <= summary['baseline']['monthly']
    assert summary['scenario']['storage_kwh'] == 300
