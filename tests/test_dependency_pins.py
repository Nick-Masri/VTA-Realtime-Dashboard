"""Guard the pins in requirements.txt that keep the Streamlit Cloud env importable.

History: pyarrow 26 refuses numpy 1.x at import without declaring it, and the
pickled consumption model needs scikit-learn 1.2.2 (built against numpy 1.x).
"""
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REQ = Path(__file__).resolve().parents[1] / 'requirements.txt'


def _specs():
    out = {}
    for line in REQ.read_text().splitlines():
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        m = re.match(r'([A-Za-z0-9_.\-]+)\s*(.*)$', line)
        out[m.group(1).lower()] = m.group(2).replace(' ', '')
    return out


def _clauses(name):
    return _specs()[name].split(',')


def test_numpy_stays_below_2():
    assert '<2' in _clauses('numpy')


def test_pyarrow_stays_below_26():
    assert '<26' in _clauses('pyarrow')


def test_pickled_model_pins():
    assert _specs()['scikit-learn'] == '==1.2.2'
    assert _specs()['mapie'] == '==0.7.0'


def test_app_env_resolved_numpy1_and_pyarrow_imports():
    # Only meaningful in the requirements.txt env (the package job has no Streamlit).
    # Runs in a subprocess so importing streamlit/pyarrow here cannot leak into
    # sys.modules (test_solve.test_no_streamlit_needed checks that in-process).
    if importlib.util.find_spec('streamlit') is None:
        pytest.skip('not the app environment')
    code = 'import numpy, pyarrow; assert numpy.__version__.startswith("1."), numpy.__version__'
    r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
