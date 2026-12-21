/* Direct boundary test for enc.c's static nf_level(), in the same translation unit. */
#include <math.h>
#include <stdio.h>
#include "../core/enc.c"

int main(void)
{
    mule_enc_params p;
    mule_enc_defaults(&p);
    double acc[2] = {1.0, 1.0};
    p.nf_off_db = -19.5 + 20 * log10(0.5);  /* nf_level computes n = 7.5 exactly here. */
    int v = nf_level(&p, acc);
    if (v != 0) {
        fprintf(stderr, "NFLEV boundary returned %d instead of 0 (valid symbols are 0..7)\n", v);
        return 1;
    }
    return 0;
}
