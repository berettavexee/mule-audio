"""Ogg MULE files: packets out, the comment packet (MULETags, the OpusTags layout) read and
rewritten; FLAC metadata (Vorbis comments, pictures) in, for the encoder's tag copy."""
import base64
import struct

_CRC = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7) if _r & 0x80000000 else _r << 1
    _CRC.append(_r & 0xFFFFFFFF)


def crc(b):
    """The Ogg CRC-32 of bytes b (polynomial 0x04C11DB7, no reflection, initial 0)."""
    c = 0
    for x in b:
        c = ((c << 8) ^ _CRC[((c >> 24) ^ x) & 0xFF]) & 0xFFFFFFFF
    return c


def pages(data, strict=False):
    """(offset, header fields, lacing, body offset) of each page.

    The default stops at the first damaged page for historical exploratory readers. Strict mode
    rejects truncation, trailing bytes, a non-zero stream version, CRC mismatches, multiple logical
    streams, and broken page sequences or packet continuations.
    """
    pos, out = 0, []
    serial, next_seq, continued, ended = None, 0, False, False
    while pos < len(data):
        if strict and ended:
            raise ValueError(f"Ogg page after EOS at byte {pos}")
        if pos + 27 > len(data) or data[pos:pos + 4] != b"OggS":
            if strict:
                raise ValueError(f"damaged Ogg page header at byte {pos}")
            break
        nseg = data[pos + 26]
        if pos + 27 + nseg > len(data):
            if strict:
                raise ValueError(f"truncated Ogg lacing at byte {pos}")
            break
        lace = data[pos + 27:pos + 27 + nseg]
        body = pos + 27 + nseg
        end = body + sum(lace)
        if end > len(data):
            if strict:
                raise ValueError(f"truncated Ogg page at byte {pos}")
            break
        if strict:
            if data[pos + 4] != 0:
                raise ValueError(f"unsupported Ogg version at byte {pos}")
            header = bytearray(data[pos:end])
            expected = int.from_bytes(header[22:26], "little")
            header[22:26] = b"\0\0\0\0"
            if crc(header) != expected:
                raise ValueError(f"Ogg CRC mismatch at byte {pos}")
            flags = data[pos + 5]
            current = data[pos + 14:pos + 18]
            seq = int.from_bytes(data[pos + 18:pos + 22], "little")
            if serial is None:
                if seq != 0 or not flags & 2 or flags & 1:
                    raise ValueError(f"invalid first Ogg page at byte {pos}")
                serial, next_seq = current, 1
            else:
                if current != serial:
                    raise ValueError(f"multiple logical Ogg streams at byte {pos}")
                if seq != next_seq:
                    raise ValueError(f"Ogg sequence mismatch at byte {pos}")
                if bool(flags & 1) != continued:
                    raise ValueError(f"Ogg continuation mismatch at byte {pos}")
                next_seq = (next_seq + 1) & 0xFFFFFFFF
            if flags & 4:
                ended = True
            if lace:
                continued = lace[-1] == 255
        out.append(dict(pos=pos, flags=data[pos + 5],
                        granule=struct.unpack_from("<q", data, pos + 6)[0],
                        serial=data[pos + 14:pos + 18], lace=bytes(lace), body=body, end=end))
        pos = end
    if strict and not out:
        raise ValueError("no complete Ogg page")
    return out


def _packets(data, page_list, strict):
    out, buf = [], []
    for k, p in enumerate(page_list):
        o = p["body"]
        for n in p["lace"]:
            buf.append(data[o:o + n])
            o += n
            if n < 255:
                out.append((b"".join(buf), k))
                buf = []
    if strict and buf:
        raise ValueError("truncated final Ogg packet")
    return out


def _packet_spans(page_list):
    """(first page, last page) of every complete packet, including continued packets."""
    spans, start, open_packet = [], 0, False
    for k, page in enumerate(page_list):
        for n in page["lace"]:
            if not open_packet:
                start, open_packet = k, True
            if n < 255:
                spans.append((start, k))
                open_packet = False
    return spans


def parse(data, strict=False):
    """Parse pages and complete packets together, optionally rejecting any damaged input."""
    page_list = pages(data, strict=strict)
    return page_list, _packets(data, page_list, strict)


def packets(data, strict=False):
    """The complete packets of the stream, and for each the index of the page it ends on."""
    return parse(data, strict=strict)[1]


def audio_bytes(path, n_headers=2):
    """Bytes of a file's audio packets (the n_headers first packets excluded), Ogg framing not
    counted: the rate measure of the evaluations, the same for every codec."""
    with open(path, "rb") as f:
        return sum(len(p) for p, _ in packets(f.read())[n_headers:])


def _comment_u32(pk, offset):
    if offset + 4 > len(pk):
        raise ValueError("truncated Vorbis comment header")
    return struct.unpack_from("<I", pk, offset)[0], offset + 4


def parse_comments(pk, strict=False):
    """MULETags / OpusTags / a Vorbis comment block (no magic): (vendor, [(KEY, value)]).
    Strict mode also rejects bytes left after the declared comment items."""
    o = 8 if pk[:8] in (b"MULETags", b"OpusTags") else 0
    n, o = _comment_u32(pk, o)
    if o + n > len(pk):
        raise ValueError("truncated Vorbis vendor string")
    vendor = pk[o:o + n].decode("utf-8", "replace")
    o += n
    count, o = _comment_u32(pk, o)
    out = []
    for _ in range(count):
        n, o = _comment_u32(pk, o)
        if o + n > len(pk):
            raise ValueError("truncated Vorbis comment item")
        k, _, v = pk[o:o + n].decode("utf-8", "replace").partition("=")
        out.append((k.upper(), v))
        o += n
    if strict and o != len(pk):
        raise ValueError("trailing bytes after Vorbis comment items")
    return vendor, out


def build_comments(vendor, items):
    """The MULETags packet (OpusTags' layout): vendor string, then the (key, value) items."""
    v = vendor.encode()
    out = bytearray(b"MULETags" + struct.pack("<I", len(v)) + v + struct.pack("<I", len(items)))
    for k, val in items:
        b = f"{k}={val}".encode()
        out += struct.pack("<I", len(b)) + b
    return bytes(out)


def _page(flags, granule, serial, seq, lace, body):
    h = bytearray(b"OggS\0" + bytes([flags]) + struct.pack("<q", granule) + serial
                  + struct.pack("<I", seq) + b"\0\0\0\0" + bytes([len(lace)]) + bytes(lace))
    p = h + body
    p[22:26] = struct.pack("<I", crc(bytes(p)))
    return bytes(p)


def replace_comments(data, packet, strict=False):
    """The file with its second packet (the comment header) replaced by `packet`, over as many
    pages as needed; the audio pages renumbered and their CRC recomputed.

    Headers and audio sharing a page are rejected rather than silently dropping audio bytes.
    """
    pg, pk = parse(data, strict=strict)
    spans = _packet_spans(pg)
    if (len(pk) < 2 or len(spans) != len(pk) or spans[0] != (0, 0) or spans[1][0] != 1):
        raise ValueError("not an Ogg stream with separate, consecutive header packets")
    last = spans[1][1]                          # the page where the comment packet ends
    if any(start <= last for start, _end in spans[2:]):
        raise ValueError("comment and audio packets share a page; refusing to rewrite")
    serial = pg[0]["serial"]
    out, seq = [data[pg[0]["pos"]:pg[0]["end"]]], 1
    off, first = 0, True
    while True:
        rest = len(packet) - off
        chunk = min(rest, 255 * 255)
        done = chunk == rest and chunk < 255 * 255
        lace = [255] * (chunk // 255) + ([chunk % 255] if done else [])
        out.append(_page(0 if first else 1, 0 if done else -1, serial, seq, lace,
                         packet[off:off + chunk]))
        seq += 1
        off += chunk
        first = False
        if done:
            break
    for p in pg[last + 1:]:
        h = bytearray(data[p["pos"]:p["end"]])
        h[18:22] = struct.pack("<I", seq)
        h[22:26] = b"\0\0\0\0"
        h[22:26] = struct.pack("<I", crc(bytes(h)))
        out.append(bytes(h))
        seq += 1
    return b"".join(out)


# ---- FLAC metadata (for the encoder's tag and picture copy, as opusenc does) ----
def flac_metadata(path):
    """(comments [(KEY, value)], pictures [raw METADATA_BLOCK_PICTURE bytes]) of a FLAC file;
    ([], []) for anything else"""
    with open(path, "rb") as f:
        head = f.read(4)
        if head != b"fLaC":
            return [], []
        comments, pictures = [], []
        while True:
            h = f.read(4)
            if not h:
                break
            if len(h) < 4:
                raise ValueError(f"{path}: truncated FLAC metadata header")
            last, kind, n = h[0] >> 7, h[0] & 0x7F, int.from_bytes(h[1:4], "big")
            body = f.read(n)
            if len(body) != n:
                raise ValueError(f"{path}: truncated FLAC metadata block")
            if kind == 4:
                comments = parse_comments(body)[1]
            elif kind == 6:
                pictures.append(body)
            if last:
                break
    return comments, pictures


def picture_block(path, kind=3, description=""):
    """A METADATA_BLOCK_PICTURE for an image file (JPEG or PNG; width and height read from it)"""
    with open(path, "rb") as f:
        data = f.read()
    w = h = 0
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if len(data) < 24:
            raise ValueError(f"{path}: truncated PNG header")
        mime = "image/png"
        w, h = struct.unpack(">II", data[16:24])
    elif data[:2] == b"\xff\xd8":
        mime = "image/jpeg"
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                break
            m = data[i + 1]
            n = struct.unpack(">H", data[i + 2:i + 4])[0]
            if n < 2 or i + 2 + n > len(data):
                raise ValueError(f"{path}: truncated JPEG segment")
            if m in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                break
            i += 2 + n
    else:
        raise ValueError(f"{path}: not a JPEG or PNG picture")
    m, d = mime.encode(), description.encode()
    return (struct.pack(">II", kind, len(m)) + m + struct.pack(">I", len(d)) + d
            + struct.pack(">IIIII", w, h, 24, 0, len(data)) + data)


def picture_comment(block):
    """A METADATA_BLOCK_PICTURE comment (key, base64 value) from a FLAC picture block."""
    return ("METADATA_BLOCK_PICTURE", base64.b64encode(block).decode())
