/* Unit test for vdesk palette packing (no X11 needed). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../src/palette.h"

static int failures = 0;

static void check(int cond, const char *msg)
{
    if (!cond) {
        fprintf(stderr, "FAIL: %s\n", msg);
        failures++;
    }
}

int main(void)
{
    /* 1) Four-colour image round-trips exactly. */
    const size_t n = 64;
    uint8_t *src = malloc(n * 4);
    uint8_t *dst = malloc(n * 4);
    const uint8_t cols[4][3] = { {0x11, 0x22, 0x33}, {0xff, 0x00, 0x00},
                                 {0x00, 0xff, 0x00}, {0x00, 0x00, 0xff} };
    for (size_t i = 0; i < n; i++) {
        memcpy(src + i * 4, cols[i % 4], 3);
        src[i * 4 + 3] = 255;
    }

    uint8_t pal[VDS_PALETTE_BYTES];
    uint8_t packed[64];
    int plen = vds_palette_pack(src, n, pal, packed, sizeof packed);
    check(plen == (int)((n + 1) / 2), "packed length is ceil(n/2)");
    check(vds_palette_unpack(pal, packed, (size_t)(plen < 0 ? 0 : plen), dst, n) == 0, "unpack succeeds");
    check(memcmp(src, dst, n * 4) == 0, "round-trip is lossless");
    check(pal[3] == 255 && pal[7] == 255, "palette alpha is opaque");

    /* 2) 17 colours must be rejected. */
    uint8_t *many = malloc(17 * 4);
    for (int i = 0; i < 17; i++) {
        many[i * 4 + 0] = (uint8_t)(i * 13);
        many[i * 4 + 1] = (uint8_t)(i * 7);
        many[i * 4 + 2] = (uint8_t)(i * 3);
        many[i * 4 + 3] = 255;
    }
    uint8_t pal2[VDS_PALETTE_BYTES];
    uint8_t packed2[32];
    check(vds_palette_pack(many, 17, pal2, packed2, sizeof packed2) == -1, "17 colours rejected");

    /* 3) Odd pixel count (nibble packing). */
    uint8_t odd[3 * 4] = { 1, 1, 1, 255, 2, 2, 2, 255, 1, 1, 1, 255 };
    uint8_t pal3[VDS_PALETTE_BYTES];
    uint8_t packed3[4];
    uint8_t out3[3 * 4];
    int plen3 = vds_palette_pack(odd, 3, pal3, packed3, sizeof packed3);
    check(plen3 == 2, "odd count packs to 2 bytes");
    check(vds_palette_unpack(pal3, packed3, 2, out3, 3) == 0, "odd unpack succeeds");
    check(memcmp(odd, out3, sizeof odd) == 0, "odd round-trip is lossless");

    free(src);
    free(dst);
    free(many);
    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("palette tests OK\n");
    return 0;
}
