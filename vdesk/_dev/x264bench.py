#!/usr/bin/env python3
"""Throwaway benchmark: x264 presets on synthetic desktop-like frames (BGRX -> I420)."""
import ctypes as c
import glob
import time
import numpy as np

lib = None
for n in ["libx264.so.165", "libx264.so.164", "libx264.so"]:
    try:
        lib = c.CDLL(n)
        break
    except OSError:
        pass
if lib is None:
    lib = c.CDLL(glob.glob("/usr/lib/x86_64-linux-gnu/libx264.so.*")[0])


class Img(c.Structure):
    _fields_ = [("i_csp", c.c_int), ("i_plane", c.c_int), ("i_stride", c.c_int * 4),
                ("plane", c.POINTER(c.c_uint8) * 4)]


class ImgProps(c.Structure):
    _fields_ = [("quant_offsets", c.POINTER(c.c_float)), ("quant_offsets_free", c.c_void_p),
                ("mb_info", c.POINTER(c.c_uint8)), ("mb_info_free", c.c_void_p),
                ("f_ssim", c.c_double), ("f_psnr_avg", c.c_double), ("f_psnr", c.c_double * 3),
                ("f_crf_avg", c.c_double)]


class Hrd(c.Structure):
    _fields_ = [("a", c.c_double), ("b", c.c_double), ("cc", c.c_double), ("d", c.c_double)]


class SeiPayload(c.Structure):
    _fields_ = [("payload_size", c.c_int), ("payload_type", c.c_int), ("payload", c.POINTER(c.c_uint8))]


class Sei(c.Structure):
    _fields_ = [("num_payloads", c.c_int), ("payloads", c.POINTER(SeiPayload)), ("sei_free", c.c_void_p)]


class Pic(c.Structure):
    _fields_ = [
        ("i_type", c.c_int), ("i_qpplus1", c.c_int), ("i_pic_struct", c.c_int), ("b_keyframe", c.c_int),
        ("i_pts", c.c_int64), ("i_dts", c.c_int64), ("param", c.c_void_p),
        ("img", Img), ("prop", ImgProps), ("hrd_timing", Hrd), ("extra_sei", Sei), ("opaque", c.c_void_p),
    ]


class Nal(c.Structure):
    _fields_ = [("i_ref_idc", c.c_int), ("i_type", c.c_int), ("b_long_startcode", c.c_int),
                ("i_first_mb", c.c_int), ("i_last_mb", c.c_int), ("i_payload", c.c_int),
                ("p_payload", c.POINTER(c.c_uint8)), ("i_padding", c.c_int)]


open_name = None
for build in range(170, 140, -1):
    cand = f"x264_encoder_open_{build}"
    if hasattr(lib, cand):
        open_name = cand
        break
if open_name is None:
    raise SystemExit("no x264_encoder_open_* symbol found")
lib.x264_param_default_preset.argtypes = [c.c_void_p, c.c_char_p, c.c_char_p]
lib.x264_param_default_preset.restype = c.c_int
lib.x264_param_parse.argtypes = [c.c_void_p, c.c_char_p, c.c_char_p]
lib.x264_param_parse.restype = c.c_int
lib.x264_param_apply_profile.argtypes = [c.c_void_p, c.c_char_p]
lib.x264_param_apply_profile.restype = c.c_int
x264_open = getattr(lib, open_name)
x264_open.argtypes = [c.c_void_p]
x264_open.restype = c.c_void_p
lib.x264_encoder_headers.argtypes = [c.c_void_p, c.POINTER(c.POINTER(Nal)), c.POINTER(c.c_int)]
lib.x264_encoder_headers.restype = c.c_int
lib.x264_picture_alloc.argtypes = [c.POINTER(Pic), c.c_int, c.c_int, c.c_int]
lib.x264_picture_alloc.restype = c.c_int
lib.x264_picture_clean.argtypes = [c.POINTER(Pic)]
lib.x264_encoder_encode.argtypes = [c.c_void_p, c.POINTER(c.POINTER(Nal)), c.POINTER(c.c_int),
                                    c.POINTER(Pic), c.POINTER(Pic)]
lib.x264_encoder_encode.restype = c.c_int
lib.x264_encoder_close.argtypes = [c.c_void_p]

W, H = 1280, 720
rng = np.random.default_rng(7)
base = np.zeros((H, W, 3), dtype=np.uint8)
# gradient wallpaper
yy, xx = np.mgrid[0:H, 0:W]
base[..., 0] = (40 + 60 * xx / W).astype(np.uint8)
base[..., 1] = (30 + 50 * yy / H).astype(np.uint8)
base[..., 2] = 80
# top panel
base[0:28, :, :] = (24, 26, 30)
# window with "text"
base[100:560, 160:980, :] = (238, 238, 240)
base[100:132, 160:980, :] = (52, 101, 164)
for row in range(150, 540, 18):
    wlen = int(rng.integers(120, 560))
    base[row:row + 9, 180:180 + wlen, :] = rng.integers(20, 90, size=(1, wlen, 1), dtype=np.uint8)
# dock
base[590:710, 20:64, :] = (50, 50, 60)
# random noise patch (worst case)
base[150:250, 700:900, :] = rng.integers(0, 255, size=(100, 200, 3), dtype=np.uint8)
bgrx = np.zeros((H, W, 4), dtype=np.uint8)
bgrx[..., 0] = base[..., 2]
bgrx[..., 1] = base[..., 1]
bgrx[..., 2] = base[..., 0]

# animated frames: scroll text region a bit / move a box
frames = []
for f in range(30):
    a = bgrx.copy()
    x0 = 400 + (f * 7) % 300
    a[400:440, x0:x0 + 60, :3] = (20, 220, 250)  # yellow moving box
    if 0 <= f < 15:
        a[200:350, 300:760, :3] = (base[200:350, 300:760] ^ (f * 3 % 40))  # subtle change
    frames.append(a)


def rgb_to_i420(bgrx_frame, pic):
    b = bgrx_frame[..., 0].astype(np.int16)
    g = bgrx_frame[..., 1].astype(np.int16)
    r = bgrx_frame[..., 2].astype(np.int16)
    y = np.clip(((66 * r + 129 * g + 25 * b + 128) >> 8) + 16, 0, 255).astype(np.uint8)
    u = np.clip(((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128, 0, 255).astype(np.uint8)
    v = np.clip(((112 * r - 94 * g - 18 * b + 128) >> 8) + 128, 0, 255).astype(np.uint8)
    y = y[::1, ::1]
    u = u.reshape(H // 2, 2, W // 2, 2).mean(axis=(1, 3)).astype(np.uint8)
    v = v.reshape(H // 2, 2, W // 2, 2).mean(axis=(1, 3)).astype(np.uint8)
    arrs = []
    for p, src in enumerate((y, u, v)):
        stride = pic.img.i_stride[p]
        h = H if p == 0 else H // 2
        w = W if p == 0 else W // 2
        arr = np.ctypeslib.as_array((c.c_uint8 * (stride * h)).from_address(
            c.cast(pic.img.plane[p], c.c_void_p).value)).reshape(h, stride)
        arr[:, :w] = src
        arrs.append(arr)


def bench(preset, tune, threads, extra=()):
    param = (c.c_uint64 * 512)()
    lib.x264_param_default_preset(param, preset.encode(), b"zerolatency" if tune is None else tune.encode())
    c.c_int.from_address(c.addressof(param) + 28).value = W
    c.c_int.from_address(c.addressof(param) + 32).value = H
    keys = [("fps", "30"), ("annexb", "0"), ("repeat-headers", "0"), ("keyint", "60"),
            ("min-keyint", "30"), ("scenecut", "0"), ("bframes", "0"), ("ref", "1"),
            ("threads", str(threads)), ("sliced-threads", "1"), ("crf", "22.0"),
            ("vbv-maxrate", "3000"), ("vbv-bufsize", "3000"),
            ("colorprim", "bt709"), ("transfer", "bt709"), ("colormatrix", "bt709"),
            ("sps-id", "0"), ("force-cfr", "1"), ("no-mbtree", "1") if preset == "ultrafast" else ("mbtree", "1")]
    keys.extend(extra)
    for k, v in keys:
        rc = lib.x264_param_parse(param, k.encode(), v.encode())
        if rc != 0:
            print("  param fail", k, v, rc)
    prc = lib.x264_param_apply_profile(param, b"baseline")
    enc = x264_open(param)
    if not enc:
        print(preset, "open failed", prc)
        return
    pic = Pic()
    lib.x264_picture_alloc(c.byref(pic), 2, W, H)
    outp = Pic()
    t_conv = 0.0
    t_enc = 0.0
    sizes = []
    ksize = 0
    for f, fr in enumerate(frames):
        t0 = time.perf_counter()
        rgb_to_i420(fr, pic)
        t_conv += time.perf_counter() - t0
        pic.i_type = 6 if f == 0 else 0
        pic.i_pts = f
        np_ = c.POINTER(Nal)()
        nn = c.c_int()
        t0 = time.perf_counter()
        sz = lib.x264_encoder_encode(enc, c.byref(np_), c.byref(nn), c.byref(pic), c.byref(outp))
        dt = time.perf_counter() - t0
        if f > 0:
            t_enc += dt
            sizes.append(sz)
        else:
            ksize = sz
    n = len(sizes)
    print(f"{preset:10s} threads={threads} tune={tune}: key={ksize/1024:.0f}KB avgP={np.mean(sizes)/1024:.1f}KB "
          f"maxP={max(sizes)/1024:.1f}KB totalMbps={sum(sizes)*8/ (n/30) /1e6:.2f} enc_avg={t_enc/n*1000:.1f}ms "
          f"enc_max={max(sizes and [0] or [0]) if False else ''} conv_avg={t_conv/len(frames)*1000:.1f}ms")
    lib.x264_picture_clean(c.byref(pic))
    lib.x264_encoder_close(enc)


for preset in ("ultrafast", "superfast", "veryfast"):
    bench(preset, "zerolatency", 2)
bench("superfast", "zerolatency", 1)
bench("ultrafast", "zerolatency", 1)
