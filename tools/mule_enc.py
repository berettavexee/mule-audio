"""mule-enc: encode audio to Ogg MULE, with options modelled on opusenc's.

Usage: mule-enc [options] input_file output_file.mule

The input can be WAV, AIFF, FLAC, Ogg (FLAC or Vorbis), MP3... (what libsndfile reads), or "-"
for stdin; the output "-" for stdout. Any sample rate (resampled to 44.1 kHz, the format's), mono
(duplicated), stereo, 5.1 or 7.1 (downmixed to stereo; ambiguous layouts are rejected). Tags and pictures are copied from a
FLAC input (as opusenc does), the basic tags from the others. ReplayGain 2.0 track gain and peak
are measured on the decoded MULE output (what the player plays) and written; album gain:
mule-gain."""
import argparse
import io
import math
import os
import re
import sys

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py"))
from mule import native, oggfile, params, replaygain  # noqa: E402

with open(os.path.join(ROOT, "core", "mule.h")) as header:
    FORMAT_VERSION = re.search(r"^#define MULE_VERSION\s+(\d+)", header.read(), re.M).group(1)
VERSION = f"mule-enc 1.0 (mule-audio, stream format v{FORMAT_VERSION})"
Q_MIN, Q_MAX = -30.0, 6.0
SOURCE_TAGS = ["title", "artist", "album", "date", "tracknumber", "genre", "comment"]


def quality_for(kbps):
    """The quality setting (q_db) whose library-average rate is kbps (params.for_bitrate's curve;
    eval/archive/abx_kit_g3.py)."""
    return params.for_bitrate(kbps).q_db


def to_stereo(x):
    """x (n, channels) as stereo: mono doubled, standard 5.1/7.1 downmixed (BS.775)."""
    channels = x.shape[1]
    if channels == 1:
        return np.repeat(x, 2, axis=1)
    if channels == 2:
        return x
    if channels not in (6, 8):
        raise ValueError(f"unsupported or ambiguous {channels}-channel layout; expected mono, stereo, 5.1 or 7.1")
    # WAV order: L R C LFE BL BR (SL SR for 7.1): ITU-R BS.775 downmix, LFE dropped.
    c = 1 / np.sqrt(2)
    left, right = x[:, 0].copy(), x[:, 1].copy()
    left += c * x[:, 2]
    right += c * x[:, 2]
    left += c * x[:, 4]
    right += c * x[:, 5]
    if channels == 8:
        left += c * x[:, 6]
        right += c * x[:, 7]
    y = np.stack([left, right], 1)
    peak = np.abs(y).max() if len(y) else 0
    return y / peak if peak > 1 else y


def read_input(path):
    """Audio (float64, n x channels), its rate, its tags and its pictures from path ("-": stdin)."""
    data = sys.stdin.buffer.read() if path == "-" else None
    with sf.SoundFile(io.BytesIO(data) if data is not None else path) as f:
        x = f.read(dtype="float64", always_2d=True)
        fs = f.samplerate
        tags = [(k.upper(), getattr(f, k)) for k in SOURCE_TAGS if getattr(f, k, "")]
    pictures = []
    if path != "-":
        flac_tags, pictures = oggfile.flac_metadata(path)
        if flac_tags:
            tags = flac_tags
    return x, fs, tags, pictures


def decoded(data):
    """The fixed-point decoder's output for an encoded file (the device's), float, trimmed"""
    pg, pk = oggfile.parse(data, strict=True)
    if len(pk) < 2:
        raise ValueError("not an Ogg MULE stream with two header packets")
    d = native.Decoder(pk[0][0])
    out = [d.packet(p) for p, _ in pk[2:]]
    y = np.concatenate(out).astype(np.float64) / 32768 if out else np.zeros((0, 2))
    end = pg[-1]["granule"] if pg else len(y)
    return y[d.pre_skip:max(end, d.pre_skip)]


def picture_arg(spec):
    """opusenc's [TYPE]|[MIME]|[DESCRIPTION]|[WIDTHxHEIGHT[xDEPTH[/COLORS]]]|FILENAME, or a file"""
    parts = spec.split("|")
    kind = int(parts[0]) if len(parts) == 5 and parts[0] else 3
    desc = parts[2] if len(parts) == 5 else ""
    return oggfile.picture_block(parts[-1], kind, desc)


def main():
    """The command line (see the module's docstring and --help)."""
    ap = argparse.ArgumentParser(prog="mule-enc", usage="mule-enc [options] input_file output_file.mule",
                                 description="Encode audio using MULE.")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("-V", "--version", action="version", version=VERSION)
    ap.add_argument("--quiet", action="store_true", help="enable quiet mode")
    g = ap.add_argument_group("encoding options")
    g.add_argument("--bitrate", type=float, metavar="n.nnn",
                   help="target bitrate in kbit/s (VBR, as opusenc's: each track's rate drawn toward "
                        "it; default 128: transparent in our listening tests)")
    g.add_argument("-q", "--quality", type=float, metavar="dB",
                   help="noise target relative to the masking threshold, instead of --bitrate: "
                        "pure quality VBR, the rate follows the music (on average -2.5 ~ 90 kb/s, "
                        "-6 ~ 120, -9 ~ 150, -12.5 ~ 195)")
    t = ap.add_argument_group("experimental offline two-pass options")
    t.add_argument("--two-pass-worst-case", action="store_true",
                   help="analyze quality candidates, then choose per-frame offsets with a worst-case DP")
    t.add_argument("--two-pass-range-db", type=float, default=4.0, metavar="dB",
                   help="symmetric candidate range around the base quality (default 4)")
    t.add_argument("--two-pass-step-db", type=float, default=1.0, metavar="dB",
                   help="candidate spacing (default 1; range/step must be an integer from 1 to 8)")
    t.add_argument("--two-pass-margin-db", type=float, default=0.0, metavar="dB",
                   help="softplus exposure margin relative to the absolute mask (default 0)")
    t.add_argument("--two-pass-transition-weight", type=float, default=0.05, metavar="w",
                   help="penalty for squared quality-offset changes between frames (default 0.05)")
    t.add_argument("--two-pass-path-iterations", type=int, default=0, metavar="N",
                   help="exact full-path local-search rounds (default 0: path-independent DP)")
    t.add_argument("--two-pass-path-max-evaluations", type=int, default=24, metavar="N",
                   help="maximum new whole-signal analyses for path search (default 24)")
    t.add_argument("--two-pass-path-probe-frames", type=int, default=4, metavar="N",
                   help="highest-cost source frames probed per path-search round (default 4)")
    t.add_argument("--two-pass-report", metavar="JSON",
                   help="write offsets, candidate analyses and predicted/actual rates to JSON")
    s = ap.add_argument_group("experimental encoder-only stereo options")
    s.add_argument("--stereo-optimize", action="store_true",
                   help="optimize per-channel quality and per-frame auto/L-R/M-S with exact window search")
    s.add_argument("--stereo-range-db", type=float, default=2.0, metavar="dB")
    s.add_argument("--stereo-step-db", type=float, default=1.0, metavar="dB")
    s.add_argument("--stereo-rounds", type=int, default=2, metavar="N")
    s.add_argument("--stereo-max-evaluations", type=int, default=48, metavar="N")
    s.add_argument("--stereo-probe-windows", type=int, default=2, metavar="N")
    s.add_argument("--stereo-window", type=int, default=4, metavar="frames")
    s.add_argument("--stereo-report", metavar="JSON", help="write the stereo search report")
    m = ap.add_argument_group("metadata options")
    m.add_argument("--title")
    m.add_argument("--artist", action="append", default=[], help="may be used multiple times")
    m.add_argument("--album")
    m.add_argument("--tracknumber")
    m.add_argument("--genre", action="append", default=[], help="may be used multiple times")
    m.add_argument("--date", metavar="YYYY-MM-DD")
    m.add_argument("-t", "--comment", action="append", default=[], metavar="tag=val",
                   help="add an extra comment; may be used multiple times")
    m.add_argument("--picture", action="append", default=[], metavar="file",
                   help="attach album art (a JPEG or PNG file, or opusenc's "
                        "TYPE|MIME|DESCRIPTION|SIZE|FILE); may be used multiple times")
    m.add_argument("--discard-comments", action="store_true", help="don't keep metadata when transcoding")
    m.add_argument("--discard-pictures", action="store_true", help="don't keep pictures when transcoding")
    r = ap.add_argument_group("ReplayGain")
    r.add_argument("--no-replaygain", action="store_true",
                   help="don't write REPLAYGAIN_TRACK_GAIN/PEAK (measured on the decoded output, "
                        "ReplayGain 2.0: ITU-R BS.1770-4, -18 LUFS); album gain: mule-gain")
    a = ap.parse_args()
    say = (lambda *s: None) if a.quiet else (lambda *s: print(*s, file=sys.stderr))  # noqa: E731
    if a.bitrate is not None and (not math.isfinite(a.bitrate) or a.bitrate <= 0):
        ap.error("--bitrate must be positive and finite")
    if a.quality is not None and not math.isfinite(a.quality):
        ap.error("--quality must be finite")
    if a.quality is not None:
        settings = params.Params(q_db=float(min(max(a.quality, Q_MIN), Q_MAX)))
    else:
        try:
            settings = params.for_bitrate(128.0 if a.bitrate is None else a.bitrate)
        except (ValueError, OverflowError) as e:
            ap.error(f"invalid --bitrate: {e}")
        if not math.isfinite(settings.q_db) or not Q_MIN <= settings.q_db <= Q_MAX:
            ap.error(f"--bitrate is outside the supported quality range ({Q_MIN:g}..{Q_MAX:g} dB)")

    x, fs, tags, pictures = read_input(a.input)
    if a.discard_comments:
        tags = []
    if a.discard_pictures:
        pictures = []
    tags = [(k, v) for k, v in tags if not k.startswith("REPLAYGAIN_") and k != "ENCODER"
            and k != "METADATA_BLOCK_PICTURE"]
    for key, vals in (("TITLE", [a.title]), ("ARTIST", a.artist), ("ALBUM", [a.album]),
                      ("TRACKNUMBER", [a.tracknumber]), ("GENRE", a.genre), ("DATE", [a.date])):
        vals = [v for v in vals if v]
        if vals:
            tags = [(k, v) for k, v in tags if k != key] + [(key, v) for v in vals]
    for c in a.comment:
        if "=" not in c:
            sys.exit(f"mule-enc: --comment {c!r}: tag=val expected")
        k, v = c.split("=", 1)
        tags.append((k.upper(), v))
    pictures += [picture_arg(p) for p in a.picture]

    if x.shape[1] > 2:
        say(f"Downmixing {x.shape[1]} channels to stereo")
    try:
        x = to_stereo(x)
    except ValueError as e:
        ap.error(str(e))
    if fs != 44100:
        import soxr
        say(f"Resampling from {fs} Hz to 44100 Hz")
        x = soxr.resample(x, fs, 44100, quality="VHQ")
    q = settings.q_db
    body = [("ENCODER", VERSION)] + tags + [oggfile.picture_comment(p) for p in pictures]

    if a.stereo_report and not a.stereo_optimize:
        sys.exit("mule-enc: --stereo-report requires --stereo-optimize")
    if a.stereo_optimize and a.two_pass_worst_case:
        sys.exit("mule-enc: --stereo-optimize and --two-pass-worst-case are mutually exclusive")
    if a.two_pass_report and not a.two_pass_worst_case:
        sys.exit("mule-enc: --two-pass-report requires --two-pass-worst-case")
    if a.stereo_optimize:
        import json
        from mule import stereo
        config = stereo.StereoConfig(
            target_kbps=a.bitrate, range_db=a.stereo_range_db, step_db=a.stereo_step_db,
            rounds=a.stereo_rounds, max_evaluations=a.stereo_max_evaluations,
            probe_windows=a.stereo_probe_windows, window=a.stereo_window)
        data, nbytes, report = stereo.optimize(x, settings, body, config)
        if a.stereo_report:
            with open(a.stereo_report, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
                f.write("\n")
            say(f"Stereo report: {a.stereo_report}")
        if report["status"] == "empty":
            say("Stereo: empty input")
        else:
            say(f"Stereo: target {report['target_kbps']:.1f} kb/s, "
                f"predicted {report['predicted_kbps']:.1f}, actual {report['actual_kbps']:.1f} kb/s; "
                f"{report['analysis_calls']} analyses, stop {report['stop_reason']}")
    elif a.two_pass_worst_case:
        import json
        from mule import twopass
        config = twopass.TwoPassConfig(
            target_kbps=a.bitrate, range_db=a.two_pass_range_db, step_db=a.two_pass_step_db,
            margin_db=a.two_pass_margin_db, transition_weight=a.two_pass_transition_weight,
            path_iterations=a.two_pass_path_iterations,
            path_max_evaluations=a.two_pass_path_max_evaluations,
            path_probe_frames=a.two_pass_path_probe_frames)
        data, nbytes, report = twopass.encode(x, settings, body, config)
        if a.two_pass_report:
            with open(a.two_pass_report, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
                f.write("\n")
            say(f"Two-pass report: {a.two_pass_report}")
        if report["status"] == "empty":
            say("Two-pass: empty input")
        else:
            say(f"Two-pass: target {report['target_kbps']:.1f} kb/s, "
                f"predicted {report['predicted_kbps']:.1f}, actual {report['actual_kbps']:.1f} kb/s")
        if a.two_pass_path_iterations:
            say(f"Path search: {report['path_analysis_calls']} analyses, "
                f"converged {report['path_converged']}, stop {report['path_stop_reason']}")
    else:
        data, nbytes = native.c_encode(x, settings, body)
    if not a.no_replaygain:
        m = replaygain.Meter(44100)
        m.add(decoded(data))
        rg = replaygain.tags(m.loudness(), m.peak)
        data = oggfile.replace_comments(
            data, oggfile.build_comments(oggfile.parse_comments(oggfile.packets(data)[1][0])[0],
                                         body + list(rg.items())))
        say(f"ReplayGain: track {rg['REPLAYGAIN_TRACK_GAIN']}, peak {rg['REPLAYGAIN_TRACK_PEAK']}")
    if a.output == "-":
        sys.stdout.buffer.write(data)
    else:
        with open(a.output, "wb") as f:
            f.write(data)
    dur = len(x) / 44100
    if dur > 0:
        say(f"{a.output}: {dur:.1f} s, quality {q:+.1f} dB, {nbytes * 8 / dur / 1000:.1f} kb/s (audio), "
            f"{len(data) * 8 / dur / 1000:.1f} kb/s (file)")


if __name__ == "__main__":
    main()
