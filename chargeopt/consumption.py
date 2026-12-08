"""Energy each bus needs for each block.

Two sources, chosen by Config.consumption_mode:

'fixed' - miles times a flat kWh/mile, per bus where buses.csv gives one and
the config's kwh_per_mile otherwise. Needs nothing but the inputs, so it is
what an agency without a trained model runs on.

'point' / 'interval' - a consumption predictor, such as the MAPIE model in
chargeopt.mapie. Consumption is then per *(bus, block)*, not per block: the
model takes the coach as a feature. The energy term stays linear - still a
constant multiplying the assignment binary - so this costs the solver nothing.
The upper end of a (1 - alpha) conformal band is what makes the plan robust:
planning against the point prediction means roughly half of all days break it.

A predictor is any callable ``predictor(pairs, alpha) -> DataFrame`` taking a
list of (coach, miles) and returning columns ``pred`` and ``high`` as a
percentage of pack capacity, one row per pair in order.

If the predictor is missing or fails, the flat rate is used and the returned
note says so, rather than planning silently on a different basis.
"""

from __future__ import annotations

import numpy as np

FLAT_KWH_PER_MILE = 2.5


def _flat(fleet, blocks, kwh_per_mile):
    rates = [float(r) if r == r else float(kwh_per_mile)  # NaN -> default
             for r in fleet['kwh_per_mile']]
    miles = blocks['miles'].astype(float).tolist()
    energy = {(b, r): miles[r] * rates[b]
              for b in range(len(rates)) for r in range(len(miles))}
    if all(rate == float(kwh_per_mile) for rate in rates):
        note = f"{float(kwh_per_mile):g} kWh/mile, flat"
    else:
        note = f"per-bus kWh/mile ({float(kwh_per_mile):g} where not given)"
    return energy, note


def block_energy(fleet, blocks, mode='fixed', alpha=0.1, kwh_per_mile=FLAT_KWH_PER_MILE,
                 predictor=None):
    """Returns ({(bus_index, block_index): kWh}, note).

    fleet and blocks are the normalized frames from chargeopt.inputs.
    """
    flat, flat_note = _flat(fleet, blocks, kwh_per_mile)
    if mode == 'fixed':
        return flat, flat_note
    if predictor is None:
        return flat, f"{flat_note} - no consumption model was supplied"

    coaches = fleet['bus_id'].tolist()
    capacity = fleet['battery_kwh'].astype(float).tolist()
    miles = blocks['miles'].astype(float).tolist()
    try:
        pairs = [(coaches[b], miles[r])
                 for b in range(len(coaches)) for r in range(len(miles))]
        frame = predictor(pairs, alpha=alpha)
        column = 'pred' if mode == 'point' else 'high'
        percent = frame[column].to_numpy(dtype=float)
        if len(percent) != len(pairs) or not np.all(np.isfinite(percent)):
            raise ValueError('model returned a missing or non-finite prediction')
        energy = {}
        k = 0
        for b in range(len(coaches)):
            for r in range(len(miles)):
                # Predictions are a percentage of that bus's pack.
                energy[(b, r)] = float(percent[k] / 100.0 * capacity[b])
                k += 1
    except Exception as exc:
        return flat, (f"{flat_note} - the consumption model could not be scored "
                      f"({type(exc).__name__})")

    if mode == 'point':
        return energy, "consumption model, point prediction"
    return energy, (f"consumption model, upper {1 - alpha:.0%} interval "
                    f"(about the {1 - alpha / 2:.0%} consumption level)")
