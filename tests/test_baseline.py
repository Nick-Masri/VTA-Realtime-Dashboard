"""Charge-on-arrival, pinned with numbers worked out by hand.

Every saving chargeopt quotes is measured against this simulation, so its
figures are checked here against arithmetic written out in the comments, not
against a second run of the same code. The simulation is driven directly with
the solver's _Sizes; no MILP is solved in this file.

Conventions the hand sums rely on (chargeopt/baseline.py):
- placed[r] = (start, end) are window-relative quarters; the bus is busy over
  start..end inclusive and the block's energy leaves the pack at `end`.
- In a quarter where a bus may charge it receives min(rated, gap/dt) kW at the
  pack, and the meter sees that divided by eff.
- Chargers go to waiting buses sorted by (return quarter, index).
"""

import pytest

from chargeopt.baseline import charge_on_arrival
from chargeopt.solver import _Sizes

DT = 0.25
EFF = 0.94
KW = 49.0
DRAW = KW / EFF                   # 52.1277 kW at the meter per charger at rated output
DEMAND = 20.0 / 30                # $/kW per day of plan
WINDOW = 96


def sizes(cap, chargers=1, grid_kw=500.0):
    return _Sizes(B=len(cap), cap=list(cap), floor=[0.2 * c for c in cap],
                  charger_kw=KW, grid_kw=grid_kw, chargers=chargers, eff=EFF,
                  demand_rate=DEMAND)


def two_price_day(early=0.10, late=0.50, split=48):
    return [early] * split + [late] * (WINDOW - split)


def test_one_bus_one_block_hand_computed():
    # 440 kWh pack at 50% = 220 kWh. Block runs quarters 40..60, uses 100 kWh.
    # Before the block: 220 kWh to fill at 12.25 kWh per quarter
    #   = 17 full quarters (208.25 kWh) + one partial of 11.75 kWh (47 kW),
    #   quarters 0..17, all at the 0.10 price.
    # After it returns at 60: 100 kWh = 8 full quarters (98) + 2 kWh (8 kW),
    #   quarters 61..69, all at the 0.50 price.
    prices = two_price_day()
    out = charge_on_arrival({0: 0.5}, [(0, 0, {0: (40, 60)}, {0: [0]})],
                            {(0, 0): 100.0}, prices, sizes([440.0]), WINDOW)

    grid_kwh = (220 + 100) / EFF                       # 340.4255
    energy_cost = 0.10 * 220 / EFF + 0.50 * 100 / EFF  # 23.4043 + 53.1915
    assert out['energy_kwh'] == pytest.approx(grid_kwh, abs=1e-9)
    assert out['energy_cost'] == pytest.approx(energy_cost, abs=1e-9)
    assert out['peak_kw'] == pytest.approx(52.12765957, abs=1e-6)
    assert out['peak_kw'] == pytest.approx(DRAW, abs=1e-12)
    assert out['cost'] == pytest.approx(energy_cost + DEMAND * DRAW, abs=1e-9)
    assert out['end_soc'] == {0: pytest.approx(1.0)}


def test_partial_last_quarter_is_charged_at_partial_power():
    # 2 kWh short of full: one quarter at 8 kW to the pack, 8/0.94 at the meter.
    out = charge_on_arrival({0: 438 / 440}, [(0, 0, {}, {})], {}, [1.0] * WINDOW,
                            sizes([440.0]), WINDOW)
    assert out['peak_kw'] == pytest.approx(8 / EFF, abs=1e-9)
    assert out['energy_kwh'] == pytest.approx(2 / EFF, abs=1e-9)
    assert out['energy_cost'] == pytest.approx(2 / EFF * 1.0, abs=1e-9)


def test_one_charger_goes_to_the_earliest_return_not_the_lowest_index():
    # Both packs start full. Bus 1 returns first (quarter 30, 49 kWh used =
    # 4 quarters of charging); bus 0 returns at 32 (24.5 kWh = 2 quarters).
    # One charger, and the window is cut at 35 quarters (0..34), so only
    # quarters 31..34 are available for charging.
    #   Earliest-return-first: bus 1 charges 31..34 and is full; bus 0 never
    #   gets the charger.
    #   Lowest-index-first would hand quarters 33..34 to bus 0 instead.
    placed = {0: (10, 32), 1: (10, 30)}
    served = {0: [0], 1: [1]}
    energy = {(0, 0): 24.5, (1, 1): 49.0, (0, 1): 49.0, (1, 0): 24.5}
    out = charge_on_arrival({0: 1.0, 1: 1.0}, [(0, 0, placed, served)], energy,
                            [0.2] * WINDOW, sizes([440.0, 440.0], chargers=1), 35)

    assert out['end_soc'][1] == pytest.approx(1.0)
    assert out['end_soc'][0] == pytest.approx((440 - 24.5) / 440)
    # Never more than one charger's draw at once.
    assert out['peak_kw'] == pytest.approx(DRAW)
    assert out['energy_kwh'] == pytest.approx(49.0 / EFF)


def test_feeder_below_one_charger_still_lets_one_bus_charge():
    # grid_kw 30 is below one charger's 52.13 kW draw, so int(30 // 52.13) = 0;
    # the simulation floors the concurrent count at 1 rather than charging
    # nobody. Three chargers do not raise that: still one bus at a time.
    # Pinned as current behaviour: the baseline's peak can exceed grid_kw.
    out = charge_on_arrival({0: 0.5, 1: 0.5}, [(0, 0, {}, {})], {}, [0.1] * WINDOW,
                            sizes([440.0, 440.0], chargers=3, grid_kw=30.0), WINDOW)
    assert out['peak_kw'] == pytest.approx(DRAW)
    # 2 x 220 kWh at one charger = 36 quarters, inside the 96-quarter window.
    assert out['energy_kwh'] == pytest.approx(440 / EFF)
    assert out['end_soc'] == {0: pytest.approx(1.0), 1: pytest.approx(1.0)}


def test_feeder_caps_concurrent_chargers():
    # 110 kW feeder carries int(110 // 52.13) = 2 chargers of the 3 installed.
    out = charge_on_arrival({0: 0.5, 1: 0.5, 2: 0.5}, [(0, 0, {}, {})], {},
                            [0.1] * WINDOW, sizes([440.0] * 3, chargers=3, grid_kw=110.0),
                            WINDOW)
    assert out['peak_kw'] == pytest.approx(2 * DRAW)


def test_frozen_quarters_accrue_nothing():
    # Quarters 0..19 are frozen and cost 1.00 $/kWh; nothing may be bought
    # there. The 220 kWh is bought from quarter 20 on, all at 0.10.
    prices = [1.0] * 20 + [0.1] * (WINDOW - 20)
    out = charge_on_arrival({0: 0.5}, [(0, 20, {}, {})], {}, prices,
                            sizes([440.0]), WINDOW)
    assert out['energy_cost'] == pytest.approx(0.1 * 220 / EFF, abs=1e-9)
    assert out['energy_kwh'] == pytest.approx(220 / EFF, abs=1e-9)


def test_frozen_window_too_short_to_finish_leaves_pack_partial():
    # 4 unfrozen quarters out of a 24-quarter window: 4 x 12.25 = 49 kWh.
    out = charge_on_arrival({0: 0.5}, [(0, 20, {}, {})], {}, [0.1] * WINDOW,
                            sizes([440.0]), 24)
    assert out['energy_kwh'] == pytest.approx(49 / EFF)
    assert out['end_soc'][0] == pytest.approx((220 + 49) / 440)


def test_differing_pack_sizes():
    # 440 kWh at 50% needs 220; 300 kWh at 50% needs 150. Two chargers, so
    # both start at once: peak is two rated draws.
    out = charge_on_arrival({0: 0.5, 1: 0.5}, [(0, 0, {}, {})], {}, [0.2] * WINDOW,
                            sizes([440.0, 300.0], chargers=2), WINDOW)
    assert out['energy_kwh'] == pytest.approx((220 + 150) / EFF)
    assert out['energy_cost'] == pytest.approx(0.2 * (220 + 150) / EFF)
    assert out['peak_kw'] == pytest.approx(2 * DRAW)
    assert out['end_soc'] == {0: pytest.approx(1.0), 1: pytest.approx(1.0)}


def test_charge_carries_across_windows_and_prices_use_absolute_quarter():
    # Window 2 starts at absolute quarter 96 with its own prices. One bus,
    # full, runs a 49 kWh block in each window: (10, 20) both days.
    # Day 1 recharge at window quarters 21..24 -> absolute 21..24, price 0.1.
    # Day 2 recharge at absolute 96+21..96+24, price 0.3.
    prices = [0.1] * 96 + [0.3] * 96
    windows = [(0, 0, {0: (10, 20)}, {0: [0]}), (96, 0, {0: (10, 20)}, {0: [0]})]
    out = charge_on_arrival({0: 1.0}, windows, {(0, 0): 49.0}, prices,
                            sizes([440.0]), WINDOW)
    assert out['energy_kwh'] == pytest.approx(98 / EFF)
    assert out['energy_cost'] == pytest.approx((0.1 + 0.3) * 49 / EFF)
    assert out['end_soc'][0] == pytest.approx(1.0)
