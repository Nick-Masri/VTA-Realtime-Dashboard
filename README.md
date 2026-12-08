# VTA-Realtime-Dashboard
Viewable at:
https://vtaebus.streamlit.app/

## Charge optimizer

The scheduler behind the Optimization tab is a standalone package. It runs on
any agency's buses, blocks, depot and tariff without Streamlit:

    uv run chargeopt run examples/demo --out results/

See [docs/chargeopt.md](docs/chargeopt.md) for the input format and
[docs/optimization.md](docs/optimization.md) for the model.
