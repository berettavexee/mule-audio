/* mule-dec: Ogg MULE file -> 16-bit WAV, with the reference decoder (core/dec.c, integers only:
 * the samples the player plays). Pre-skip trimmed at the start, the end at the last page's
 * granule (gapless).
 * Usage: mule-dec [-H] in.mule out.wav
 *   -H  the IMDCT's FFT as the firmware emulator's HIFIACC model computes it (the exact transform
 *       in double, rounded to the nearest, unscaled: fw/tools/emu_host.py), so that the output
 *       equals what the emulated device plays, bit for bit (the firmware's mule-exact test)
 *   -x  accepted, no effect (the fixed-point decoder is the only one; older callers pass it) */
#include <limits.h>
#include <math.h>
#include <stdio.h>
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#include <stdlib.h>
#include <string.h>
#include "mule.h"

/* The whole file at path, malloc'd (its size in len); NULL if it cannot be read. */
static uint8_t *slurp(const char *path, long *len)
{
    *len = -1;
    FILE *f = fopen(path, "rb");
    if (!f)
        return NULL;
    if (fseek(f, 0, SEEK_END)) {
        fclose(f);
        return NULL;
    }
    long n = ftell(f);
    if (n < 0 || (uint64_t)n > SIZE_MAX || fseek(f, 0, SEEK_SET)) {
        fclose(f);
        return NULL;
    }
    uint8_t *b = malloc(n ? (size_t)n : 1);
    if (b && n && fread(b, 1, (size_t)n, f) != (size_t)n) {
        free(b);
        b = NULL;
    }
    fclose(f);
    if (b)
        *len = n;
    return b;
}

/* Little-endian 16- and 32-bit values to f. */
static void le16(FILE *f, unsigned v) { fputc(v & 255, f); fputc(v >> 8 & 255, f); }
static void le32(FILE *f, unsigned long v) { le16(f, v & 0xffff); le16(f, v >> 16 & 0xffff); }

static uint32_t crc_tab[256];
static void crc_init(void)
{
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t r = i << 24;
        for (int k = 0; k < 8; k++)
            r = r & 0x80000000u ? (r << 1) ^ 0x04C11DB7u : r << 1;
        crc_tab[i] = r;
    }
}

/* Ogg CRC of one page, with its CRC field treated as zero. */
static uint32_t page_crc(const uint8_t *p, size_t n)
{
    uint32_t crc = 0;
    for (size_t i = 0; i < n; i++) {
        uint8_t b = i >= 22 && i < 26 ? 0 : p[i];
        crc = (crc << 8) ^ crc_tab[((crc >> 24) ^ b) & 0xff];
    }
    return crc;
}

static int tag_u32(const uint8_t *p, long n, long *offset, uint32_t *value)
{
    if (*offset > n - 4)                 /* valid_tags guarantees n >= 8 and 0 <= offset <= n */
        return 0;
    const uint8_t *q = p + *offset;
    *value = (uint32_t)q[0] | (uint32_t)q[1] << 8 | (uint32_t)q[2] << 16 | (uint32_t)q[3] << 24;
    *offset += 4;
    return 1;
}

static int valid_tags(const uint8_t *p, long n)
{
    if (n < 8 || memcmp(p, "MULETags", 8))
        return 0;
    long offset = 8;
    uint32_t length, count;
    if (!tag_u32(p, n, &offset, &length) || (uint64_t)length > (uint64_t)(n - offset))
        return 0;
    offset += length;
    if (!tag_u32(p, n, &offset, &count))
        return 0;
    for (uint32_t i = 0; i < count; i++) {
        if (!tag_u32(p, n, &offset, &length) || (uint64_t)length > (uint64_t)(n - offset))
            return 0;
        offset += length;
    }
    return offset == n;
}

/* The canonical 44-byte header of a 16-bit PCM WAV of `frames` samples per channel. */
static void wav_header(FILE *f, int ch, int rate, unsigned long frames)
{
    int bps = 2;
    unsigned long data = frames * (unsigned long)(ch * bps);
    fwrite("RIFF", 1, 4, f); le32(f, 36 + data); fwrite("WAVEfmt ", 1, 8, f);
    le32(f, 16); le16(f, 1); le16(f, (unsigned)ch); le32(f, (unsigned long)rate);
    le32(f, (unsigned long)(rate * ch * bps)); le16(f, (unsigned)(ch * bps)); le16(f, (unsigned)(8 * bps));
    fwrite("data", 1, 4, f); le32(f, data);
}

/* The firmware emulator's HIFIACC FFT (fw/tools/emu_host.py, Accel._fft), for -H: bit-reversed
 * input, radix-2 butterflies in double with twiddles t *= w, results rounded half to even,
 * unscaled. A model of the hardware, not part of the decoder. */
static int emu_fft(int32_t *re, int32_t *im, int bits)
{
    int n = 1 << bits;
    double xr[512], xi[512];
    for (int i = 0; i < n; i++) {
        xr[i] = re[i];
        xi[i] = im[i];
    }
    for (int m = 2; m <= n; m *= 2) {
        double wr = cos(-2 * M_PI / m), wi = sin(-2 * M_PI / m);
        for (int k = 0; k < n; k += m) {
            double tr = 1, ti = 0;
            for (int j = 0; j < m / 2; j++) {
                double br = tr * xr[k + j + m / 2] - ti * xi[k + j + m / 2];
                double bi = tr * xi[k + j + m / 2] + ti * xr[k + j + m / 2];
                double ar = xr[k + j], ai = xi[k + j];
                xr[k + j] = ar + br;
                xi[k + j] = ai + bi;
                xr[k + j + m / 2] = ar - br;
                xi[k + j + m / 2] = ai - bi;
                double t = tr * wr - ti * wi;
                ti = tr * wi + ti * wr;
                tr = t;
            }
        }
    }
    for (int i = 0; i < n; i++) {
        re[i] = (int32_t)(uint32_t)(int64_t)nearbyint(xr[i]);
        im[i] = (int32_t)(uint32_t)(int64_t)nearbyint(xi[i]);
    }
    return 1;
}

/* Reads the Ogg pages (one logical stream), reassembles the packets, decodes them after the two
 * headers, trims, writes the WAV. Returns 0, 1 on an error, 2 on bad arguments. */
int main(int argc, char **argv)
{
    int a = 1;
    for (; a < argc && argv[a][0] == '-' && argv[a][1]; a++) {
        if (!strcmp(argv[a], "-H"))
            mule_dec_set_fft(emu_fft);
        else if (strcmp(argv[a], "-x"))
            break;
    }
    if (argc - a != 2) {
        fprintf(stderr, "usage: mule-dec [-H] in.mule out.wav\n");
        return 2;
    }
    long len;
    uint8_t *data = slurp(argv[a], &len);
    if (!data) {
        fprintf(stderr, "cannot read %s\n", argv[a]);
        return 1;
    }
    /* first pass: packets (offsets into a reassembly buffer) and the last granule */
    crc_init();
    int rc = 1;
    mule_dec *d = NULL;
    FILE *out = NULL;
    uint8_t *pk = malloc(len ? (size_t)len : 1);
    long maxpk = 1024;
    long *pstart = malloc(sizeof(long) * (size_t)maxpk);
    if (!pk || !pstart) {
        fprintf(stderr, "out of memory\n");
        goto done;
    }
    long npk = 0, pl = 0, cur = 0;
    int64_t last_granule = -1;
    uint32_t serial = 0, next_seq = 0;
    int have_serial = 0, have_eos = 0;
    long page_pos = 0;
    while (page_pos < len) {
        if (have_eos) {
            fprintf(stderr, "Ogg page after EOS at %ld\n", page_pos);
            goto done;
        }
        if (len - page_pos < 27 || memcmp(data + page_pos, "OggS", 4)) {
            fprintf(stderr, "bad or truncated page at %ld\n", page_pos);
            goto done;
        }
        int nseg = data[page_pos + 26];
        long header = 27 + nseg;
        if (len - page_pos < header) {
            fprintf(stderr, "truncated page header at %ld\n", page_pos);
            goto done;
        }
        long body = 0;
        for (int i = 0; i < nseg; i++)
            body += data[page_pos + 27 + i];
        if (len - page_pos - header < body) {
            fprintf(stderr, "truncated page at %ld\n", page_pos);
            goto done;
        }
        if (data[page_pos + 4] != 0) {
            fprintf(stderr, "unsupported Ogg version at %ld\n", page_pos);
            goto done;
        }
        uint32_t expected_crc = (uint32_t)data[page_pos + 22] | (uint32_t)data[page_pos + 23] << 8 |
                                (uint32_t)data[page_pos + 24] << 16 | (uint32_t)data[page_pos + 25] << 24;
        if (page_crc(data + page_pos, (size_t)(header + body)) != expected_crc) {
            fprintf(stderr, "Ogg CRC mismatch at %ld\n", page_pos);
            goto done;
        }
        uint32_t ser = (uint32_t)data[page_pos + 14] | (uint32_t)data[page_pos + 15] << 8 |
                       (uint32_t)data[page_pos + 16] << 16 | (uint32_t)data[page_pos + 17] << 24;
        uint32_t seq = (uint32_t)data[page_pos + 18] | (uint32_t)data[page_pos + 19] << 8 |
                       (uint32_t)data[page_pos + 20] << 16 | (uint32_t)data[page_pos + 21] << 24;
        if (!have_serial) {
            if (seq != 0 || !(data[page_pos + 5] & 2) || (data[page_pos + 5] & 1)) {
                fprintf(stderr, "invalid first Ogg page at %ld\n", page_pos);
                goto done;
            }
            serial = ser;
            next_seq = 1;
            have_serial = 1;
        } else if (ser == serial) {
            if (seq != next_seq) {
                fprintf(stderr, "Ogg sequence mismatch at %ld: got %u, expected %u\n",
                        page_pos, seq, next_seq);
                goto done;
            }
            next_seq++;
            if (!!(data[page_pos + 5] & 1) != (cur != 0)) {
                fprintf(stderr, "Ogg continuation mismatch at %ld\n", page_pos);
                goto done;
            }
        }
        if (ser == serial && (data[page_pos + 5] & 4))
            have_eos = 1;
        uint64_t ugr = 0;
        for (int i = 7; i >= 0; i--)
            ugr = ugr << 8 | data[page_pos + 6 + i];
        if (ugr > INT64_MAX && ugr != UINT64_MAX) {  /* -1: no packet ends on this page */
            fprintf(stderr, "invalid Ogg granule at %ld\n", page_pos);
            goto done;
        }
        int64_t gr = ugr == UINT64_MAX ? -1 : (int64_t)ugr;
        long p = page_pos + header;
        for (int i = 0; i < nseg; i++) {
            int l = data[page_pos + 27 + i];
            if (ser == serial) {
                if (cur == 0) {
                    if (npk + 1 >= maxpk) {
                        if ((uint64_t)maxpk > (uint64_t)LONG_MAX / 2 ||
                            (uint64_t)maxpk > SIZE_MAX / (2 * sizeof *pstart)) {
                            fprintf(stderr, "too many Ogg packets\n");
                            goto done;
                        }
                        long *np = realloc(pstart, sizeof *pstart * (size_t)(2 * maxpk));
                        if (!np) {
                            fprintf(stderr, "out of memory\n");
                            goto done;
                        }
                        pstart = np;
                        maxpk *= 2;
                    }
                    pstart[npk] = pl;
                }
                memcpy(pk + pl, data + p, (size_t)l);
                pl += l;
                cur += l;
                if (l < 255) {
                    npk++;
                    cur = 0;
                }
            }
            p += l;
        }
        if (ser == serial && gr >= 0)
            last_granule = gr;
        page_pos = p;
    }
    if (!have_eos) {
        fprintf(stderr, "missing Ogg EOS page\n");
        goto done;
    }
    if (cur != 0) {
        fprintf(stderr, "truncated final Ogg packet\n");
        goto done;
    }
    pstart[npk] = pl;
    if (npk < 3) {
        fprintf(stderr, "no audio packets\n");
        goto done;
    }
    if (!valid_tags(pk + pstart[1], pstart[2] - pstart[1])) {
        fprintf(stderr, "invalid MULETags packet\n");
        goto done;
    }
    if (pstart[1] - pstart[0] > INT_MAX) {
        fprintf(stderr, "MULEHead packet is too large\n");
        goto done;
    }
    d = mule_dec_new(pk + pstart[0], (int)(pstart[1] - pstart[0]));
    if (!d) {
        fprintf(stderr, "not a MULE stream (MULEHead)\n");
        goto done;
    }
    int ch = mule_dec_channels(d), skip = mule_dec_pre_skip(d);
    int64_t total = last_granule - skip;
    if (total > 0 && (uint64_t)total > (UINT32_MAX - 36u) / (unsigned)(ch * 2)) {
        fprintf(stderr, "decoded WAV would exceed RIFF 32-bit sizes\n");
        goto done;
    }
    out = fopen(argv[a + 1], "wb");
    if (!out) {
        fprintf(stderr, "cannot write %s\n", argv[a + 1]);
        goto done;
    }
    wav_header(out, ch, MULE_RATE, (unsigned long)(total > 0 ? total : 0));
    int16_t pcm[8 * MULE_F * 2];
    int64_t pos = 0, written = 0;
    for (long i = 2; i < npk; i++) {
        if (pstart[i + 1] - pstart[i] > INT_MAX) {
            fprintf(stderr, "packet %ld is too large\n", i);
            goto done;
        }
        int n = mule_dec_packet(d, pk + pstart[i], (int)(pstart[i + 1] - pstart[i]), pcm, 8 * MULE_F);
        if (n < 0) {
            fprintf(stderr, "packet %ld: decoding error %d\n", i, n);
            goto done;
        }
        for (int k = 0; k < n; k++, pos++) {
            if (pos < skip || written >= total)
                continue;
            for (int c = 0; c < ch; c++)
                le16(out, (unsigned)(pcm[k * ch + c] & 0xffff));
            written++;
        }
    }
    if (written != total)
        fprintf(stderr, "warning: %lld samples decoded, %lld expected\n", (long long)written,
                (long long)total);
    else if (ferror(out))
        fprintf(stderr, "cannot write %s\n", argv[a + 1]);
    else
        rc = 0;
done:                                           /* one way out: everything freed */
    if (out && fclose(out) != 0) {
        fprintf(stderr, "cannot finish writing %s\n", argv[a + 1]);
        rc = 1;
    }
    if (d)
        mule_dec_free(d);
    free(pk);
    free(pstart);
    free(data);
#ifdef MULE_STATS                       /* measurement build: symbol statistics on stderr */
    {
        extern uint64_t mule_stat_calls[], mule_stat_search[], mule_stat_update[], mule_stat_raw;
        for (int st = 0; st < MULE_S_COUNT; st++)
            fprintf(stderr, "stat %d %llu %llu %llu\n", st, (unsigned long long)mule_stat_calls[st],
                    (unsigned long long)mule_stat_search[st], (unsigned long long)mule_stat_update[st]);
        fprintf(stderr, "stat raw %llu\n", (unsigned long long)mule_stat_raw);
    }
#endif
    return rc;
}
