"""Small shims the portal's pages import. New code should use chargeopt.inputs."""

from chargeopt.inputs import VTA_SUMMER, Tariff, clock_quarter

# Summer weekday time-of-use, $/kWh, that the portal's scenario controls edit.
TARIFF = dict(VTA_SUMMER)


def time_to_quarter(clock):
    """Quarter-hour index for '05:45 AM', rounded up."""
    return clock_quarter(clock)


def init_grid_pricing(num_days, rates=None):
    """The VTA summer weekday price for every quarter of num_days days."""
    return Tariff.vta_summer(rates=rates).prices * num_days
