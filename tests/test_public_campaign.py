"""Offline checks for the public corpus objective-campaign tool."""
import copy
import csv
import importlib.util
from pathlib import Path
import sys
import types

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mule_public_campaign", ROOT / "corpus-public" / "run_campaign.py")
campaign = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(campaign)
REPORT_SPEC = importlib.util.spec_from_file_location("mule_campaign_report", ROOT / "eval" / "campaign_report.py")
campaign_report = importlib.util.module_from_spec(REPORT_SPEC)
REPORT_SPEC.loader.exec_module(campaign_report)


def test_raw_template_matches_runner_columns():
    with open(ROOT / "corpus-public" / "results" / "raw-template.csv", newline="") as f:
        assert next(csv.reader(f)) == campaign.FIELDS


def test_rate_bracket_interpolates_and_rejects_extrapolation():
    assert campaign.bracket([(88.0, "low"), (128.0, "high")], 96.0) == ("low", "high", 0.2)
    assert campaign.bracket([(88.0, "low"), (128.0, "high")], 160.0) is None


def test_matched_uses_one_weight_and_preserves_item_rates():
    res = {
        "low": {
            "a": {"kbps": 80.0, "nmr_db": 10.0},
            "b": {"kbps": 100.0, "nmr_db": 20.0},
        },
        "high": {
            "a": {"kbps": 120.0, "nmr_db": 4.0},
            "b": {"kbps": 140.0, "nmr_db": 12.0},
        },
    }
    values, how = campaign.matched(res, ["low", "high"], 110.0, ["a", "b"])
    assert how == ("low", "high", 0.5)
    assert values["a"] == {"kbps": 100.0, "nmr_db": 7.0}
    assert values["b"] == {"kbps": 120.0, "nmr_db": 16.0}
    assert sum(values[item]["kbps"] for item in values) / 2 == 110.0


def test_failed_and_missing_measurements_stay_out_of_numeric_analysis():
    rows = [
        {"config": "mule_-6", "item": "a", "status": "ok", "kbps": "128", "nmr_db": "4.5"},
        {"config": "mule_-6", "item": "b", "status": "error", "kbps": "", "nmr_db": "", "error": "boom"},
        {"config": "mule_-6", "item": "c", "status": "ok", "kbps": "130", "nmr_db": ""},
    ]
    res = campaign.numeric_results(rows)
    assert res["mule_-6"]["a"] == {"kbps": 128.0, "nmr_db": 4.5}
    assert res["mule_-6"]["c"] == {"kbps": 130.0}
    assert "b" not in res["mule_-6"]


def test_existing_report_loader_accepts_status_and_error_columns(tmp_path):
    path = tmp_path / "raw.csv"
    row = {key: "" for key in campaign.FIELDS}
    row.update(config="mule_0", item="pilot-003", kbps="128", status="ok")
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=campaign.FIELDS)
        writer.writeheader()
        writer.writerow(row)
    assert campaign_report.load(path) == {"mule_0": {"pilot-003": {"kbps": 128.0}}}


def test_split_membership_and_artist_separation_are_pinned():
    manifest = campaign.load_json(campaign.CORPUS / "MANIFEST.json")
    built = campaign.load_json(campaign.CORPUS / "BUILD-MANIFEST.json")
    campaign.validate_split_membership(manifest, built)
    moved = copy.deepcopy(manifest)
    moved["items"][0]["split"] = "dev"
    with pytest.raises(RuntimeError, match="Split train"):
        campaign.validate_split_membership(moved, built)
    shared_artist = copy.deepcopy(manifest)
    shared_artist["items"][0]["artist"] = shared_artist["items"][2]["artist"]
    with pytest.raises(RuntimeError, match="not disjoint"):
        campaign.validate_split_membership(shared_artist, built)


def test_alternate_mule_build_is_rejected(monkeypatch):
    monkeypatch.setenv("MULE_BUILD", "build_dev")
    with pytest.raises(RuntimeError, match="MULE_BUILD=build"):
        campaign.configure_tools()


def test_alternate_make_build_is_rejected(monkeypatch):
    monkeypatch.delenv("MULE_BUILD", raising=False)
    monkeypatch.setenv("BUILD", "other")
    with pytest.raises(RuntimeError, match="BUILD=build"):
        campaign.configure_tools()


def test_make_freshness_checks_explicit_binary_targets(monkeypatch):
    calls = []
    def success(cmd, **_kwargs):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(campaign.subprocess, "run", success)
    campaign.require_mule_current()
    cmd = calls[0]
    assert "BUILD=build" in cmd
    assert cmd[-2:] == ["build/libmule.so", "build/mule-dec"]
    assert "all" not in cmd


def test_incomplete_test_cannot_produce_inference():
    items = [{"id": "pilot-002"}]
    rows = [{"config": cfg, "item": "pilot-002", "status": "ok"}
            for cfg in sum(campaign.CONFIGS.values(), [])]
    rows.append({"config": rows[0]["config"], "item": "pilot-002", "status": "superseded"})
    campaign.require_complete(rows, items, "Split test")
    with pytest.raises(RuntimeError, match="no inference allowed"):
        campaign.require_complete(rows[1:], items, "Split test")


def test_provenance_mismatch_blocks_resume(tmp_path, monkeypatch):
    output = tmp_path / "raw.csv"
    campaign.write_rows(output, [])
    campaign.write_json(campaign.provenance_path(output), {"version": "old"})
    monkeypatch.setattr(campaign, "campaign_provenance", lambda _manifest: {"version": "new"})
    with pytest.raises(RuntimeError, match="Provenance changed"):
        campaign.run_jobs({}, [], output, 1)


def test_metrics_failure_keeps_measured_bitrate(monkeypatch):
    monkeypatch.setattr(campaign, "configure_tools", lambda: None)
    refcodecs = types.SimpleNamespace(run=lambda *_args: ("decoded", "encoded", 123.5))
    def fail_metric(_ref, _deg):
        raise ValueError("metric boom")
    metrics = types.SimpleNamespace(evaluate=fail_metric)
    monkeypatch.setitem(sys.modules, "refcodecs", refcodecs)
    monkeypatch.setitem(sys.modules, "metrics", metrics)
    row = campaign.job(("mule_0", "pilot-003", Path("unused.flac")))
    assert row["status"] == "error"
    assert row["kbps"] == 123.5
    assert "metric boom" in row["error"]


def test_bootstrap_resamples_whole_artist_clusters(monkeypatch):
    class OneDraw:
        def integers(self, _low, _high, size):
            return np.array([[0, 1]])
    monkeypatch.setattr(campaign, "BOOT", 1)
    ci = campaign.bootstrap_ci([0.0, 0.0, 100.0], ["a", "a", "b"], OneDraw())
    assert ci == pytest.approx([100.0 / 3.0, 100.0 / 3.0])


def test_runtime_evidence_records_external_metric_configuration(monkeypatch):
    metrics = types.SimpleNamespace(_PEAQ_DEFAULT="/default/peaq", _VISQOL_DEFAULT="/default/visqol",
                                    _VISQOL_MODEL_DEFAULT="/default/model")
    monkeypatch.setitem(sys.modules, "metrics", metrics)
    monkeypatch.setenv("PEAQ", "/missing/peaq")
    monkeypatch.setenv("VISQOL", "")
    monkeypatch.setenv("ZIMT", "0")
    runtime = campaign.runtime_evidence()
    assert runtime["metric_versions"]["PEAQ"]["available"] is False
    assert runtime["metric_versions"]["ViSQOL"]["binary"]["available"] is False
    assert runtime["metric_versions"]["Zimtohrli"]["enabled"] is False
    assert runtime["metric_versions"]["environment"]["PEAQ"] == "/missing/peaq"


def test_report_requires_every_rate_bracket():
    with pytest.raises(RuntimeError, match="no inference allowed"):
        campaign.require_report_coverage({}, ["pilot-002"], "Split test")


def test_preflight_cannot_be_rebaselined_onto_changed_assets(tmp_path, monkeypatch):
    preflight = tmp_path / "preflight.csv"
    monkeypatch.setattr(campaign, "PREFLIGHT", preflight)
    campaign.write_json(campaign.provenance_path(preflight), {"version": "old"})
    monkeypatch.setattr(campaign, "dev_provenance", lambda _manifest: {"version": "new"})
    with pytest.raises(RuntimeError, match="rerun dev"):
        campaign.verify_preflight_provenance({})


def test_shared_report_loader_excludes_failures_and_rejects_duplicates_and_nan(tmp_path):
    path = tmp_path / "raw.csv"
    fields = ["config", "item", "kbps", "status", "error"]
    rows = [
        {"config": "mule", "item": "a", "kbps": "128", "status": "error", "error": "boom"},
        {"config": "mule", "item": "b", "kbps": "130", "status": "ok", "error": ""},
    ]
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    assert campaign_report.load(path) == {"mule": {"b": {"kbps": 130.0}}}

    rows.append(dict(rows[1]))
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match="duplicate active"):
        campaign_report.load(path)

    rows[1]["kbps"] = "nan"
    rows.pop()
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match="non-finite"):
        campaign_report.load(path)


def test_public_numeric_results_reject_duplicates_and_non_finite_values():
    row = {"config": "mule", "item": "a", "status": "ok", "kbps": "128", "nmr_db": "4"}
    with pytest.raises(RuntimeError, match="Duplicate active"):
        campaign.numeric_results([row, dict(row)])
    with pytest.raises(RuntimeError, match="Non-finite"):
        campaign.numeric_results([dict(row, nmr_db="inf")])
