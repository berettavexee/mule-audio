"""Offline validation of the license-pinned public corpus pilot."""
import collections
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import types

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "corpus-public"
SPEC = importlib.util.spec_from_file_location("mule_corpus_prepare", CORPUS / "prepare.py")
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_manifest_and_provenance_are_valid():
    prepare.validate_manifest(load(CORPUS / "MANIFEST.json"))


def test_pilot_splits_and_listening_are_predeclared():
    manifest = load(CORPUS / "MANIFEST.json")
    counts = collections.Counter(item["split"] for item in manifest["items"])
    assert counts == {"train": 3, "dev": 3, "test": 6}
    listening = [item for item in manifest["items"] if item["listening"]]
    assert len(listening) == 6
    assert all(item["split"] == "test" for item in listening)
    assert len({item["artist"].casefold() for item in manifest["items"]}) == len(manifest["items"])


def test_only_explicit_cc_licenses_and_lossless_sources():
    manifest = load(CORPUS / "MANIFEST.json")
    assert all(item["license"].startswith(("CC0-", "CC-BY-")) for item in manifest["items"])
    assert manifest["source_policy"]["require_lossless"] is True
    assert all(item["source_codec_lossless"] for item in manifest["items"])
    assert all(item["source_codec"] in {"FLAC", "WAV", "ALAC"} for item in manifest["items"])


def test_lossless_policy_rejects_a_lossy_source():
    manifest = copy.deepcopy(load(CORPUS / "MANIFEST.json"))
    manifest["items"][0]["source_codec_lossless"] = False
    with pytest.raises(prepare.CorpusError, match="lossy sources are forbidden"):
        prepare.validate_manifest(manifest)


def test_build_manifest_matches_source_and_hashes_are_well_formed():
    manifest_path = CORPUS / "MANIFEST.json"
    manifest = load(manifest_path)
    built = load(CORPUS / "BUILD-MANIFEST.json")
    assert built["source_manifest_sha256"] == hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert [item["id"] for item in built["items"]] == [item["id"] for item in manifest["items"]]
    for item in built["items"]:
        output = item["output"]
        assert len(output["sha256"]) == 64 and len(output["sha1"]) == 40
        assert output["frames"] == 1_323_000
        assert output["sample_rate"] == 44100 and output["channels"] == 2
        assert output["subtype"] == "PCM_16"
        assert not Path(output["path"]).is_absolute() and ".." not in Path(output["path"]).parts


def test_middle_excerpt_resamples_and_duplicates_mono():
    rate = 48000
    t = np.arange(rate) / rate
    mono = (0.25 * np.sin(2 * np.pi * 997 * t))[:, None]
    excerpt, info = prepare.make_excerpt(
        mono, rate, {"placement": "middle", "start_s": None}, duration_s=0.1)
    assert excerpt.shape == (4410, 2)
    assert np.array_equal(excerpt[:, 0], excerpt[:, 1])
    assert info["frames"] == 4410
    assert 0 < info["start_s"] < 0.9
    assert 0 < info["peak"] <= 0.25


def test_explicit_excerpt_and_input_guards():
    samples = np.zeros((88200, 2))
    excerpt, info = prepare.make_excerpt(
        samples, 44100, {"placement": "explicit", "start_s": 0.25}, duration_s=0.5)
    assert excerpt.shape == (22050, 2)
    assert info["start_s"] == 0.25 and info["peak"] == 0
    with pytest.raises(prepare.CorpusError, match="downmix"):
        prepare.to_stereo(np.zeros((100, 3)))
    with pytest.raises(prepare.CorpusError, match="shorter"):
        prepare.make_excerpt(np.zeros((100, 2)), 44100, {"start_s": None})
    with pytest.raises(prepare.CorpusError, match="full scale"):
        prepare.make_excerpt(np.full((44100, 2), 1.01), 44100, {"start_s": None}, duration_s=0.1)


def test_original_hash_mismatch_is_rejected(tmp_path):
    path = tmp_path / "source.bin"
    path.write_bytes(b"not the pinned source")
    item = {
        "id": "example",
        "original_sha256": hashlib.sha256(b"different").hexdigest(),
        "original_sha1_from_metadata": hashlib.sha1(b"different").hexdigest(),
        "original_bytes": 9,
    }
    with pytest.raises(prepare.CorpusError, match="hash mismatch"):
        prepare.verify_original(path, item)


@pytest.mark.parametrize("ident", ["../escape", "/tmp/escape", "a/b", "..", ""])
def test_manifest_rejects_unsafe_item_ids(ident):
    manifest = copy.deepcopy(load(CORPUS / "MANIFEST.json"))
    manifest["items"][0]["id"] = ident
    with pytest.raises(prepare.CorpusError, match="unsafe item id"):
        prepare.validate_manifest(manifest)


def test_license_and_evidence_must_match_the_declaration_and_source_record():
    manifest = load(CORPUS / "MANIFEST.json")
    changed = copy.deepcopy(manifest)
    changed["items"][2]["license"] = changed["items"][2]["derivative_license"] = "CC0-1.0"
    with pytest.raises(prepare.CorpusError, match="disagree"):
        prepare.validate_manifest(changed)

    # These two values exist on another Commons record, but not on pilot-003's SHA-1 record.
    changed = copy.deepcopy(manifest)
    changed["items"][2]["license_evidence"]["LicenseShortName"] = "CC BY 4.0"
    changed["items"][2]["license_evidence"]["UsageTerms"] = "Creative Commons Attribution 4.0"
    with pytest.raises(prepare.CorpusError, match="bound to the source record"):
        prepare.validate_manifest(changed)


def test_output_paths_reject_traversal_and_symlink_escapes(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(prepare.CorpusError, match="unsafe|escapes"):
        prepare.contained_path(root, "../escape.flac")
    with pytest.raises(prepare.CorpusError, match="escapes"):
        prepare.contained_path(root, "link/escape.flac")

    built = load(CORPUS / "BUILD-MANIFEST.json")
    built["items"][0]["output"]["path"] = "../escape.flac"
    build_manifest = tmp_path / "BUILD-MANIFEST.json"
    build_manifest.write_text(json.dumps(built), encoding="utf-8")
    with pytest.raises(prepare.CorpusError, match="unexpected built audio path"):
        prepare.verify(CORPUS / "MANIFEST.json", build_manifest, CORPUS / "build", with_audio=False)


def test_source_probe_rejects_a_mislabeled_lossy_codec(monkeypatch):
    item = load(CORPUS / "MANIFEST.json")["items"][2]  # declared FLAC
    monkeypatch.setattr(prepare, "ffprobe_executable", lambda: "ffprobe")
    evidence = {"streams": [{"codec_name": "mp3"}], "format": {"format_name": "mp3"}}
    monkeypatch.setattr(prepare.subprocess, "run",
                        lambda *_args, **_kwargs: types.SimpleNamespace(
                            returncode=0, stdout=json.dumps(evidence), stderr=""))
    with pytest.raises(prepare.CorpusError, match="declared FLAC.*mp3"):
        prepare.probe_source(Path("mislabeled.flac"), item)
    evidence["streams"][0]["codec_name"] = "flac"
    assert prepare.probe_source(Path("actual.flac"), item)["codec_name"] == "flac"


def test_download_stops_at_expected_size_and_cleans_partial_files(tmp_path, monkeypatch):
    class EndlessResponse:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b"x" * size

    monkeypatch.setattr(prepare.urllib.request, "urlopen", lambda *_args, **_kwargs: EndlessResponse())
    monkeypatch.setattr(prepare.time, "sleep", lambda _seconds: None)
    item = copy.deepcopy(load(CORPUS / "MANIFEST.json")["items"][0])
    item["original_bytes"] = 4
    with pytest.raises(prepare.CorpusError, match="exceeds original_bytes"):
        prepare.download_original(item, tmp_path)
    assert not list(tmp_path.glob("*.part"))
