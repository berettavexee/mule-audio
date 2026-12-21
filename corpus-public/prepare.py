#!/usr/bin/env python3
"""Build and verify the license-pinned MULE public audio corpus.

The static MANIFEST.json is the source of truth. Generated audio lives in the
ignored build/ directory; BUILD-MANIFEST.json records its hashes for publication
and offline verification. No network access is needed for ``verify``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import numpy as np
import soundfile as sf
import soxr

ROOT = Path(__file__).resolve().parent
DEFAULT_MANIFEST = ROOT / "MANIFEST.json"
DEFAULT_BUILD_MANIFEST = ROOT / "BUILD-MANIFEST.json"
DEFAULT_CACHE = ROOT / "cache"
DEFAULT_BUILD = ROOT / "build"
USER_AGENT = "MULE-public-corpus/0.1 (https://github.com/berettavexee/mule-audio)"
HEX256 = re.compile(r"^[0-9a-f]{64}$")
HEX1 = re.compile(r"^[0-9a-f]{40}$")
ITEM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
DOWNLOAD_DEADLINE_S = 3600
LICENSE_URLS = {
    "CC0-1.0": "creativecommons.org/publicdomain/zero/1.0",
    "CC-BY-3.0": "creativecommons.org/licenses/by/3.0",
    "CC-BY-4.0": "creativecommons.org/licenses/by/4.0",
    "CC-BY-SA-3.0": "creativecommons.org/licenses/by-sa/3.0",
    "CC-BY-SA-4.0": "creativecommons.org/licenses/by-sa/4.0",
}


class CorpusError(RuntimeError):
    """A manifest, provenance, download or audio validation error."""


def load_json(path: Path):
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def contained_path(root: Path, relative: str) -> Path:
    """Resolve a relative output beneath root, rejecting traversal and symlink escapes."""
    if not isinstance(relative, str) or not relative:
        raise CorpusError("output path must be a non-empty string")
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        raise CorpusError(f"unsafe output path: {relative!r}")
    root = root.resolve()
    resolved = (root / rel).resolve()
    if resolved == root or root not in resolved.parents:
        raise CorpusError(f"output path escapes {root}: {relative!r}")
    return resolved


def file_hashes(path: Path) -> tuple[str, str, int]:
    sha256, sha1, size = hashlib.sha256(), hashlib.sha1(), 0
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha256.update(block)
            sha1.update(block)
            size += len(block)
    return sha256.hexdigest(), sha1.hexdigest(), size


def normalized_license_url(url: str) -> str:
    if not isinstance(url, str):
        return ""
    parts = urllib.parse.urlsplit(url)
    path = re.sub(r"/+", "/", parts.path).rstrip("/")
    path = re.sub(r"/deed(?:\.[a-z-]+)?$", "", path, flags=re.I)
    return parts.hostname.lower() + path if parts.hostname else ""


def records_with_sha1(value, sha1: str) -> list[dict]:
    """Records carrying this source's SHA-1, not unrelated records in the same response."""
    found = []
    if isinstance(value, dict):
        if value.get("sha1") == sha1:
            found.append(value)
        for child in value.values():
            found.extend(records_with_sha1(child, sha1))
    elif isinstance(value, list):
        for child in value:
            found.extend(records_with_sha1(child, sha1))
    return found


def evidence_value(record: dict, key: str):
    if key in record and not isinstance(record[key], (dict, list)):
        return record[key]
    metadata = record.get("extmetadata", {})
    if isinstance(metadata, dict) and key in metadata:
        value = metadata[key]
        return value.get("value") if isinstance(value, dict) else value
    return None


def evidence_matches(raw: dict, records: list[dict], item: dict) -> bool:
    evidence = item.get("license_evidence", {})
    if not isinstance(evidence, dict) or not evidence:
        return False
    if any(isinstance(record, dict) and
           all(evidence_value(record, key) == expected for key, expected in evidence.items())
           for record in records):
        return True
    # Internet Archive stores the license once at collection level, beside the file list.
    metadata = raw.get("metadata", {}) if item.get("source") == "internet-archive" else {}
    return isinstance(metadata, dict) and bool(records) and all(
        evidence_value(metadata, key) == expected for key, expected in evidence.items())


def validate_manifest(manifest: dict, root: Path = ROOT) -> None:
    """Validate schema, licenses, lossless policy, splits and raw provenance."""
    root = root.resolve()
    if manifest.get("schema_version") != 1:
        raise CorpusError("unsupported manifest schema_version")
    audio = manifest.get("audio", {})
    expected_audio = {
        "sample_rate": 44100,
        "channels": 2,
        "subtype": "PCM_16",
        "container": "FLAC",
        "excerpt_duration_s": 30.0,
        "normalization": "none",
    }
    for key, expected in expected_audio.items():
        if audio.get(key) != expected:
            raise CorpusError(f"audio.{key} must be {expected!r}")
    allowed = set(manifest.get("allowed_licenses", []))
    source_policy = manifest.get("source_policy", {})
    allowed_codecs = set(source_policy.get("allowed_codecs", []))
    require_lossless = source_policy.get("require_lossless", False)
    items = manifest.get("items")
    if not isinstance(items, list) or not items:
        raise CorpusError("manifest items must be a non-empty list")
    ids, artists = set(), {}
    required = {
        "id", "title", "artist", "split", "listening", "license", "derivative_license",
        "attribution", "source_page", "download_url", "original_name", "original_bytes", "original_sha256",
        "original_sha1_from_metadata", "source_codec", "source_codec_lossless", "provenance", "excerpt",
    }
    for item in items:
        missing = required - item.keys()
        if missing:
            raise CorpusError(f"{item.get('id', '<unknown>')}: missing fields {sorted(missing)}")
        ident = item["id"]
        if not isinstance(ident, str) or not ITEM_ID.fullmatch(ident):
            raise CorpusError(f"unsafe item id: {ident!r}")
        if ident in ids:
            raise CorpusError(f"duplicate item id: {ident}")
        ids.add(ident)
        if item["split"] not in {"train", "dev", "test"}:
            raise CorpusError(f"{ident}: invalid split")
        if not isinstance(item["listening"], bool) or item["listening"] and item["split"] != "test":
            raise CorpusError(f"{ident}: listening items must be boolean and belong to test")
        if item["license"] not in allowed or item["derivative_license"] != item["license"]:
            raise CorpusError(f"{ident}: license is not allowed or derivative license differs")
        evidence = item.get("license_evidence")
        if not isinstance(evidence, dict):
            raise CorpusError(f"{ident}: license_evidence must be an object")
        evidence_url = evidence.get("LicenseUrl", evidence.get("licenseurl", ""))
        canonical = LICENSE_URLS.get(item["license"])
        if (canonical is None or normalized_license_url(item.get("license_url", "")) != canonical or
                normalized_license_url(evidence_url) != canonical):
            raise CorpusError(f"{ident}: license, license URL and evidence disagree")
        for key in ("source_page", "download_url", "license_url"):
            if not item.get(key, "").startswith("https://"):
                raise CorpusError(f"{ident}: {key} must use HTTPS")
        if not HEX256.fullmatch(item["original_sha256"]):
            raise CorpusError(f"{ident}: invalid original_sha256")
        if not HEX1.fullmatch(item["original_sha1_from_metadata"]):
            raise CorpusError(f"{ident}: invalid original_sha1_from_metadata")
        if not isinstance(item["original_bytes"], int) or item["original_bytes"] <= 0:
            raise CorpusError(f"{ident}: invalid original_bytes")
        if not isinstance(item["source_codec_lossless"], bool):
            raise CorpusError(f"{ident}: source_codec_lossless must be boolean")
        if allowed_codecs and item["source_codec"] not in allowed_codecs:
            raise CorpusError(f"{ident}: disallowed source codec {item['source_codec']}")
        if require_lossless and not item["source_codec_lossless"]:
            raise CorpusError(f"{ident}: lossy sources are forbidden by source_policy")
        artist = item["artist"].casefold()
        if artist in artists and artists[artist] != item["split"]:
            raise CorpusError(f"{ident}: artist appears in two splits: {item['artist']}")
        artists[artist] = item["split"]
        excerpt = item["excerpt"]
        if excerpt.get("duration_s") != audio["excerpt_duration_s"]:
            raise CorpusError(f"{ident}: excerpt duration differs from corpus duration")
        start = excerpt.get("start_s")
        if start is not None and (not isinstance(start, (int, float)) or start < 0):
            raise CorpusError(f"{ident}: invalid excerpt start_s")
        if start is None and excerpt.get("placement") != "middle":
            raise CorpusError(f"{ident}: null start_s requires middle placement")
        if start is not None and excerpt.get("placement") != "explicit":
            raise CorpusError(f"{ident}: explicit start_s requires explicit placement")
        provenance = contained_path(root, item["provenance"])
        if not provenance.is_file():
            raise CorpusError(f"{ident}: missing or invalid provenance file")
        raw = load_json(provenance)
        records = records_with_sha1(raw, item["original_sha1_from_metadata"])
        if not records:
            raise CorpusError(f"{ident}: provenance does not contain the source SHA-1")
        if not evidence_matches(raw, records, item):
            raise CorpusError(f"{ident}: license evidence is not bound to the source record")


def verify_original(path: Path, item: dict) -> None:
    sha256, sha1, size = file_hashes(path)
    if sha256 != item["original_sha256"] or sha1 != item["original_sha1_from_metadata"]:
        raise CorpusError(f"{item['id']}: original hash mismatch: {path}")
    if size != item["original_bytes"]:
        raise CorpusError(f"{item['id']}: original size mismatch: {path}")


def download_original(item: dict, cache: Path) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    suffix = Path(urllib.parse.urlsplit(item["download_url"]).path).suffix
    if not suffix:
        suffix = Path(item["original_name"]).suffix
    destination = contained_path(cache, f"{item['id']}{suffix}")
    if destination.exists():
        verify_original(destination, item)
        return destination
    expected = item["original_bytes"]
    for attempt in range(4):
        partial = None
        try:
            request = urllib.request.Request(item["download_url"], headers={"User-Agent": USER_AGENT})
            deadline = time.monotonic() + DOWNLOAD_DEADLINE_S
            with urllib.request.urlopen(request, timeout=180) as response:
                length = response.headers.get("Content-Length")
                if length is not None and int(length) != expected:
                    raise CorpusError(f"{item['id']}: Content-Length does not match original_bytes")
                with tempfile.NamedTemporaryFile(dir=cache, prefix=item["id"] + ".",
                                                 suffix=".part", delete=False) as out:
                    partial = Path(out.name)
                    remaining = expected + 1
                    while remaining > 0:
                        block = response.read(min(1024 * 1024, remaining))
                        if not block:
                            break
                        out.write(block)
                        remaining -= len(block)
                        if time.monotonic() > deadline:
                            raise CorpusError(f"{item['id']}: download deadline exceeded")
                    if remaining <= 0:
                        raise CorpusError(f"{item['id']}: download exceeds original_bytes")
            verify_original(partial, item)
            os.replace(partial, destination)
            return destination
        except Exception:
            if partial is not None:
                partial.unlink(missing_ok=True)
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def ffmpeg_executable() -> str:
    configured = os.environ.get("FFMPEG")
    if configured:
        return configured
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg
    except ImportError as e:
        raise CorpusError("FFmpeg is required; install requirements-dev.txt or set FFMPEG") from e
    return imageio_ffmpeg.get_ffmpeg_exe()


def ffprobe_executable() -> str:
    configured = os.environ.get("FFPROBE")
    if configured:
        return configured
    system = shutil.which("ffprobe")
    if system:
        return system
    sibling = Path(ffmpeg_executable()).with_name("ffprobe")
    if sibling.is_file():
        return str(sibling)
    raise CorpusError("FFprobe is required to verify the source codec; set FFPROBE")


def probe_source(path: Path, item: dict) -> dict:
    """Verify the downloaded bytes' codec against the lossless declaration."""
    command = [ffprobe_executable(), "-v", "error", "-select_streams", "a:0",
               "-show_entries", "stream=codec_name:format=format_name", "-of", "json", str(path)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise CorpusError(f"FFprobe failed for {path.name}: {result.stderr.strip()}")
    try:
        evidence = json.loads(result.stdout)
        codec = evidence["streams"][0]["codec_name"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
        raise CorpusError(f"{item['id']}: no audio codec in FFprobe evidence") from e
    declared = item["source_codec"]
    matches = ((declared == "FLAC" and codec == "flac") or
               (declared == "ALAC" and codec == "alac") or
               (declared == "WAV" and codec.startswith("pcm_")))
    if not matches:
        raise CorpusError(f"{item['id']}: declared {declared} source but FFprobe reports {codec}")
    return {"codec_name": codec, "format_name": evidence.get("format", {}).get("format_name")}


def decode_audio(path: Path) -> tuple[np.ndarray, int]:
    """Decode the first audio stream to floating-point WAV, then to float64."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            temporary = Path(f.name)
        command = [
            ffmpeg_executable(), "-nostdin", "-v", "error", "-y", "-i", str(path),
            "-map", "0:a:0", "-c:a", "pcm_f32le", str(temporary),
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            raise CorpusError(f"FFmpeg failed for {path.name}: {result.stderr.strip()}")
        samples, rate = sf.read(temporary, dtype="float64", always_2d=True)
        return samples, rate
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def to_stereo(samples: np.ndarray) -> np.ndarray:
    if samples.ndim != 2:
        raise CorpusError("decoded audio is not a sample matrix")
    if samples.shape[1] == 1:
        return np.repeat(samples, 2, axis=1)
    if samples.shape[1] == 2:
        return samples
    raise CorpusError(f"{samples.shape[1]} channels: an explicit downmix rule is required")


def make_excerpt(samples: np.ndarray, rate: int, excerpt: dict,
                 target_rate: int = 44100, duration_s: float = 30.0) -> tuple[np.ndarray, dict]:
    """Convert to stereo, resample and cut without normalization or dithering."""
    samples = to_stereo(samples)
    if rate != target_rate:
        samples = soxr.resample(samples, rate, target_rate, quality="VHQ")
    frames = round(duration_s * target_rate)
    if len(samples) < frames:
        raise CorpusError(f"source is shorter than {duration_s} seconds")
    start_s = excerpt.get("start_s")
    if start_s is None:
        start = (len(samples) - frames) // 2
    else:
        start = round(float(start_s) * target_rate)
    if start < 0 or start + frames > len(samples):
        raise CorpusError("requested excerpt lies outside the source")
    output = np.ascontiguousarray(samples[start:start + frames])
    if not np.isfinite(output).all():
        raise CorpusError("non-finite samples in excerpt")
    peak = float(np.max(np.abs(output))) if output.size else 0.0
    if peak > 1.0:
        raise CorpusError(f"excerpt peak {peak:.6f} exceeds full scale; no normalization is applied")
    return output, {"start_s": start / target_rate, "frames": frames, "peak": peak}


def write_flac(path: Path, samples: np.ndarray, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, samples, rate, format="FLAC", subtype="PCM_16")
    info = sf.info(path)
    if info.samplerate != rate or info.channels != 2 or info.frames != len(samples):
        raise CorpusError(f"FLAC validation failed: {path}")


def build(manifest_path: Path, cache: Path, build_dir: Path, build_manifest_path: Path) -> None:
    manifest = load_json(manifest_path)
    validate_manifest(manifest, manifest_path.resolve().parent)
    records = []
    for item in manifest["items"]:
        print(f"{item['id']}: verifying source", flush=True)
        source = download_original(item, cache)
        source_probe = probe_source(source, item)
        samples, rate = decode_audio(source)
        excerpt, info = make_excerpt(
            samples, rate, item["excerpt"], manifest["audio"]["sample_rate"],
            manifest["audio"]["excerpt_duration_s"],
        )
        output = contained_path(build_dir / "audio", f"{item['id']}.flac")
        write_flac(output, excerpt, manifest["audio"]["sample_rate"])
        sha256, sha1, size = file_hashes(output)
        records.append({
            "id": item["id"], "title": item["title"], "artist": item["artist"],
            "split": item["split"], "listening": item["listening"],
            "license": item["license"], "derivative_license": item["derivative_license"],
            "attribution": item["attribution"], "source_page": item["source_page"],
            "source_sha256": item["original_sha256"], "source_codec": item["source_codec"],
            "source_codec_lossless": item["source_codec_lossless"],
            "source_probe": source_probe,
            "excerpt": info,
            "output": {
                "path": f"audio/{item['id']}.flac", "bytes": size,
                "sha256": sha256, "sha1": sha1, "frames": info["frames"],
                "sample_rate": manifest["audio"]["sample_rate"], "channels": 2,
                "subtype": "PCM_16",
            },
        })
        print(f"{item['id']}: {info['frames']} frames, peak {info['peak']:.6f}, {sha256}", flush=True)
    document = {
        "schema_version": 1,
        "corpus": manifest["corpus"],
        "version": manifest["version"],
        "source_manifest_sha256": file_hashes(manifest_path)[0],
        "audio": manifest["audio"],
        "items": records,
    }
    write_json(build_manifest_path, document)
    print(f"Wrote {build_manifest_path}")


def verify(manifest_path: Path, build_manifest_path: Path, build_dir: Path,
           with_audio: bool) -> None:
    manifest = load_json(manifest_path)
    validate_manifest(manifest, manifest_path.resolve().parent)
    built = load_json(build_manifest_path)
    if built.get("source_manifest_sha256") != file_hashes(manifest_path)[0]:
        raise CorpusError("BUILD-MANIFEST.json belongs to a different MANIFEST.json")
    expected_ids = [item["id"] for item in manifest["items"]]
    if [item["id"] for item in built.get("items", [])] != expected_ids:
        raise CorpusError("built item IDs do not match the source manifest")
    for source, record in zip(manifest["items"], built["items"]):
        for key in ("split", "listening", "license", "derivative_license", "attribution", "source_page",
                    "source_codec", "source_codec_lossless"):
            if record.get(key) != source[key]:
                raise CorpusError(f"{source['id']}: built metadata mismatch for {key}")
        if record.get("source_sha256") != source["original_sha256"]:
            raise CorpusError(f"{source['id']}: built metadata mismatch for source_sha256")
        expected = record["output"]
        if expected.get("path") != f"audio/{source['id']}.flac":
            raise CorpusError(f"{source['id']}: unexpected built audio path")
        if not with_audio:
            continue
        output = contained_path(build_dir, expected["path"])
        sha256, sha1, size = file_hashes(output)
        if (sha256, sha1, size) != (expected["sha256"], expected["sha1"], expected["bytes"]):
            raise CorpusError(f"{source['id']}: built audio hash or size mismatch")
        info = sf.info(output)
        if (info.frames, info.samplerate, info.channels, info.subtype) != (
                expected["frames"], expected["sample_rate"], expected["channels"], expected["subtype"]):
            raise CorpusError(f"{source['id']}: built audio format mismatch")
    print(f"Verified {len(built['items'])} manifest records" + (" and audio files" if with_audio else ""))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "verify"):
        command = sub.add_parser(name)
        command.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
        command.add_argument("--build-manifest", type=Path, default=DEFAULT_BUILD_MANIFEST)
        command.add_argument("--build-dir", type=Path, default=DEFAULT_BUILD)
        if name == "build":
            command.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
        else:
            command.add_argument("--with-audio", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "build":
            build(args.manifest, args.cache, args.build_dir, args.build_manifest)
        else:
            verify(args.manifest, args.build_manifest, args.build_dir, args.with_audio)
    except (CorpusError, OSError, ValueError, subprocess.SubprocessError) as e:
        parser.exit(1, f"error: {e}\n")


if __name__ == "__main__":
    main()
