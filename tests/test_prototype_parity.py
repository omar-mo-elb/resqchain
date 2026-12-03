"""Parity checks: the reference prototypes must keep producing the verified numbers.

The app's own engine must pass the same checks (BUILD_SPEC.md section 17).
"""
import importlib.util
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXPECTED = ROOT / "prototypes" / "expected"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "prototypes" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses need the module registered
    spec.loader.exec_module(mod)
    return mod


def close(a, b, tol=0.01):
    return abs(a - b) <= tol * max(1.0, abs(b))


@pytest.fixture(scope="module")
def engine():
    return load("resqchain_engine_prototype")


def test_engine_base_plan(engine):
    exp = json.loads((EXPECTED / "engine_results.json").read_text())["base_plan"]
    got = engine.solve(engine.make_data())
    assert got["status"] == "Optimal"
    assert close(got["contribution_qar"], exp["contribution_qar"])
    assert close(got["fill_rate_pct"], exp["fill_rate_pct"])


def test_engine_people_first_hormuz(engine):
    exp = json.loads((EXPECTED / "engine_results.json").read_text())["supply_shock"]
    got = engine.supply_shock_study(engine.make_data())
    pf = got["engine_people_first"]
    assert close(pf["contribution_qar"], exp["engine_people_first"]["contribution_qar"])
    assert pf["essential_cases_at_plus8_price"] == 0                       # affordability rule
    assert close(pf["groceries_essentials_at_normal_price_fill_pct"],
                 exp["engine_people_first"]["groceries_essentials_at_normal_price_fill_pct"], tol=0.02)
    assert got["engine_profit_only"]["essential_cases_at_plus8_price"] > 0  # the trap still shows


def test_batch_layer():
    exp = json.loads((EXPECTED / "batch_results.json").read_text())
    got = load("batch_allocation_layer").run()
    assert got["baseline"]["cases_written_off"] == exp["baseline"]["cases_written_off"]
    assert close(got["optimised"]["recovered_value_qar"], exp["optimised"]["recovered_value_qar"])
    assert got["disruption"]["re_optimised"]["cases_rejected_at_dock"] == 0
