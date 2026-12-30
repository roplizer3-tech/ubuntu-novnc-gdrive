/*
 * Palette packing for VDS PATCH payloads.
 *
 * Small UI regions (terminals, menus, panels) usually contain very few
 * distinct colours. Packing them as a 16-colour palette + 4-bit indices cuts
 * the payload from 4 bytes/pixel to 0.5 bytes/pixel before LZ4 runs.
 *
 * Wire layout when the PALETTE flag is set (after the 12-byte patch header):
 *   [64 bytes: 16 x RGBA entries]
 *   [ (w*h+1)/2 bytes: 4-bit indices, low nibble first ]
 * The index block is LZ4-compressed when the LZ4 flag is also set.
 */

#ifndef VDESK_PALETTE_H
#define VDESK_PALETTE_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#define VDS_PALETTE_COLORS 16
#define VDS_PALETTE_BYTES (VDS_PALETTE_COLORS * 4)

/* Pack `npix` RGBA pixels into a palette + 4-bit indices.
 * Returns the number of packed index bytes, or -1 when the image has more
 * than 16 distinct colours (or the output buffer is too small). */
static int vds_palette_pack(const uint8_t *rgba, size_t npix,
                            uint8_t pal_out[VDS_PALETTE_BYTES],
                            uint8_t *packed_out, size_t packed_cap)
{
    uint32_t colors[VDS_PALETTE_COLORS];
    int n = 0;

    for (size_t i = 0; i < npix; i++) {
        const uint8_t *p = rgba + i * 4;
        uint32_t c = ((uint32_t)p[0] << 16) | ((uint32_t)p[1] << 8) | p[2];
        int k = 0;
        for (; k < n; k++)
            if (colors[k] == c)
                break;
        if (k == n) {
            if (n == VDS_PALETTE_COLORS)
                return -1;
            colors[n++] = c;
        }
    }

    size_t need = (npix + 1) / 2;
    if (need > packed_cap)
        return -1;
    memset(packed_out, 0, need);

    for (size_t i = 0; i < npix; i++) {
        const uint8_t *p = rgba + i * 4;
        uint32_t c = ((uint32_t)p[0] << 16) | ((uint32_t)p[1] << 8) | p[2];
        int k = 0;
        for (; k < n; k++)
            if (colors[k] == c)
                break;
        if (i & 1)
            packed_out[i / 2] |= (uint8_t)(k << 4);
        else
            packed_out[i / 2] = (uint8_t)k;
    }

    for (int k = 0; k < VDS_PALETTE_COLORS; k++) {
        uint32_t c = k < n ? colors[k] : 0;
        pal_out[k * 4 + 0] = (uint8_t)((c >> 16) & 0xff);
        pal_out[k * 4 + 1] = (uint8_t)((c >> 8) & 0xff);
        pal_out[k * 4 + 2] = (uint8_t)(c & 0xff);
        pal_out[k * 4 + 3] = 255;
    }
    return (int)need;
}

/* Expand a palette + 4-bit indices back to RGBA. Used by the unit test. */
__attribute__((unused))
static int vds_palette_unpack(const uint8_t pal[VDS_PALETTE_BYTES],
                              const uint8_t *packed, size_t packed_len,
                              uint8_t *rgba_out, size_t npix)
{
    if (packed_len < (npix + 1) / 2)
        return -1;
    for (size_t i = 0; i < npix; i++) {
        uint8_t byte = packed[i / 2];
        uint8_t idx = (i & 1) ? (uint8_t)(byte >> 4) : (uint8_t)(byte & 0x0f);
        const uint8_t *p = pal + (size_t)idx * 4;
        rgba_out[i * 4 + 0] = p[0];
        rgba_out[i * 4 + 1] = p[1];
        rgba_out[i * 4 + 2] = p[2];
        rgba_out[i * 4 + 3] = p[3];
    }
    return 0;
}

#endif /* VDESK_PALETTE_H */
