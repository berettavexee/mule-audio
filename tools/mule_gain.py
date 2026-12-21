"""--add-replay-gain do: each file's track gain and peak, and with -a the album's (all the files
given, measured together), written into its comment header without re-encoding (the audio
pages are kept, renumbered). Loudness by ITU-R BS.1770-4 on the decoded output (the fixed-point
decoder, the player's), -18 LUFS reference.

Usage: mule-gain [-a] [-n] [-q] file.mule ..."""
import argparse
import hashlib
import os
import stat
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "py"), os.path.join(ROOT, "tools")]
from mule import oggfile, replaygain  # noqa: E402
from mule_enc import decoded  # noqa: E402


def read_stream(path):
    """One complete, regular Ogg MULE file, its packets and a content identity hash."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("not a regular file")
        data = f.read()
    pg, pk = oggfile.parse(data, strict=True)
    if (len(pk) < 3 or pk[0][0][:8] != b"MULEHead" or pk[1][0][:8] != b"MULETags" or
            not pg[-1]["flags"] & 4):
        raise ValueError("not a complete Ogg MULE file with audio and an EOS page")
    return data, pk, hashlib.sha256(data).digest()


def measure(path):
    """Validate the complete input, including comments and rewrite layout, before any output."""
    try:
        data, pk, identity = read_stream(path)
        comments = oggfile.parse_comments(pk[1][0], strict=True)
        oggfile.replace_comments(data, pk[1][0], strict=True)  # validate only; discard the bytes
        meter = replaygain.Meter(44100)
        meter.add(decoded(data))
        return meter, identity, comments
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: {e}") from e


def prepare_output(path, data):
    """Write and fsync a unique same-directory temporary without replacing the input."""
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{path}: not a regular file")
    directory = os.path.dirname(os.path.abspath(path))
    prefix = "." + os.path.basename(path) + "."
    fd, temporary = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if st.st_uid != os.geteuid() or st.st_gid != os.getegid():
                os.fchown(f.fileno(), st.st_uid, st.st_gid)
            os.fchmod(f.fileno(), stat.S_IMODE(st.st_mode))
            os.fsync(f.fileno())
        return temporary, st
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def commit_output(path, temporary, st):
    """Atomically rename one temporary whose data and metadata were already validated."""
    current = os.stat(path, follow_symlinks=False)
    if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != \
            (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns):
        raise ValueError(f"{path}: file changed while its output was being prepared")
    os.replace(temporary, path)


def main():
    """The command line: ReplayGain 2.0 tags, per track and, with -a, per album."""
    ap = argparse.ArgumentParser(prog="mule-gain", description="ReplayGain tags for Ogg MULE files.")
    ap.add_argument("files", nargs="+")
    ap.add_argument("-a", "--album", action="store_true", help="also the album gain: the files given are one album")
    ap.add_argument("-n", "--dry-run", action="store_true", help="measure and print, change nothing")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args()
    prepared = []
    try:
        measured = [measure(path) for path in a.files]
        album = replaygain.Meter.merge([m for m, _identity, _comments in measured]) if a.album else None
        for path, (meter, identity, (vendor, items)) in zip(a.files, measured, strict=True):
            rg = replaygain.tags(meter.loudness(), meter.peak, album)
            if not a.quiet:
                print(f"{path}: track {rg['REPLAYGAIN_TRACK_GAIN']} ({meter.loudness():.2f} LUFS), peak "
                      f"{rg['REPLAYGAIN_TRACK_PEAK']}"
                      + (f"; album {rg['REPLAYGAIN_ALBUM_GAIN']}, peak {rg['REPLAYGAIN_ALBUM_PEAK']}" if album else ""))
            if a.dry_run:
                continue
            data, _pk, current = read_stream(path)
            if current != identity:
                raise ValueError(f"{path}: file changed while it was being measured")
            replaced = set(rg) if a.album else {"REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_TRACK_PEAK"}
            items = [(k, v) for k, v in items if k not in replaced] + list(rg.items())
            out = oggfile.replace_comments(data, oggfile.build_comments(vendor, items), strict=True)
            temporary, st = prepare_output(path, out)
            prepared.append([path, temporary, st])

        # Every input, output and metadata update has passed validation before the first visible
        # replacement. POSIX has no multi-file atomic rename: an I/O error or crash during this
        # short commit loop can still leave an album partially updated.
        for entry in prepared:
            commit_output(entry[0], entry[1], entry[2])
            entry[1] = None
    except (OSError, ValueError) as e:
        sys.exit(f"mule-gain: {e}")
    finally:
        for _path, temporary, _st in prepared:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass


if __name__ == "__main__":
    main()
