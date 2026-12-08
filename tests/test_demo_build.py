"""demo.build writes the cache format and it loads back (tmp only)."""
import json
import os

import pytest

from chargeopt import demo
from chargeopt.optimization import is_solved
from tests.test_demo_cache_contract import check_bundle_dir, check_consistency

AS_BUILT = demo.SCENARIOS[0]
# The pkg env has no MAPIE; flat basis keeps this test portable and fast.
FLAT = dict(AS_BUILT, scenario={**AS_BUILT['scenario'], 'consumption_mode': 'fixed'})


@pytest.fixture(scope='module')
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp('demo_root')
    status = demo.build(FLAT, root=str(root))
    return root, status


def test_build_writes_the_contract_format(built):
    root, status = built
    assert is_solved(status)
    meta = check_bundle_dir(os.path.join(root, 'as-built'))
    check_consistency(meta['summary'])
    assert meta['startTimeNum'] == 85
    assert meta['summary']['scenario']['basis'] == 'fixed'
    assert meta['summary']['scenario'].get('peak_priced') is True
    assert meta['results_row']['case_name'] == 'demo_as-built'


def test_build_round_trips_through_load(built, monkeypatch):
    root, _ = built
    monkeypatch.setattr(demo, 'CACHE_DIR', str(root))
    bundle = demo.load('as-built')
    assert bundle is not None and is_solved(bundle['results'])
    with open(os.path.join(root, 'as-built', 'meta.json')) as handle:
        meta = json.load(handle)
    assert bundle['summary'] == meta['summary']
    assert bundle['label'] == AS_BUILT['label'] and bundle['blurb'] == AS_BUILT['blurb']
    assert [s['slug'] for s in demo.available()] == ['as-built']
    assert len(bundle['artifacts']['schedule']) > 0


def test_build_does_not_touch_the_real_cache(built):
    root, _ = built
    assert os.path.realpath(root) != os.path.realpath(demo.CACHE_DIR)
    assert not os.path.exists(os.path.join(demo.CACHE_DIR, 'as-built', 'case_name'))


def test_load_of_missing_or_broken_bundle_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, 'CACHE_DIR', str(tmp_path))
    assert demo.load('as-built') is None
    folder = tmp_path / 'as-built'
    folder.mkdir()
    (folder / 'meta.json').write_text('{not json')
    assert demo.load('as-built') is None


@pytest.mark.slow
def test_rebuild_drift_with_mapie(tmp_path, monkeypatch):
    """Nightly: interval/MAPIE rebuilds stay within 3% of the committed bundles."""
    pytest.importorskip('sklearn')
    pytest.importorskip('streamlit')
    committed = {s['slug']: demo.load(s['slug'])['summary'] for s in demo.SCENARIOS}
    for spec in demo.SCENARIOS:
        assert is_solved(demo.build(spec, root=str(tmp_path))), spec['slug']
    monkeypatch.setattr(demo, 'CACHE_DIR', str(tmp_path))
    for spec in demo.SCENARIOS:
        new = demo.load(spec['slug'])['summary']
        old = committed[spec['slug']]
        assert new['optimized']['monthly'] == pytest.approx(
            old['optimized']['monthly'], rel=0.03), spec['slug']
        assert abs(new['monthly_saving_pct'] - old['monthly_saving_pct']) <= 3, spec['slug']
