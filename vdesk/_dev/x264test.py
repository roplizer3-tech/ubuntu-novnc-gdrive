#!/usr/bin/env python3
"""Throwaway dev probe for x264 ctypes layout / options / speed."""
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


print("sizeof Pic", c.sizeof(Pic), "offset img", Pic.img.offset, "Nal", c.sizeof(Nal))
lib.x264_param_default_preset.argtypes = [c.c_void_p, c.c_char_p, c.c_char_p]
lib.x264_param_default_preset.restype = c.c_int
lib.x264_param_parse.argtypes = [c.c_void_p, c.c_char_p, c.c_char_p]
lib.x264_param_parse.restype = c.c_int
lib.x264_param_apply_profile.argtypes = [c.c_void_p, c.c_char_p]
lib.x264_param_apply_profile.restype = c.c_int
open_name = None
for build in (165, 164, 163, 162, 161, 160, 158, 157, 155):
    if hasattr(lib, f"x264_encoder_open_{build}"):
        open_name = f"x264_encoder_open_{build}"
        break
print("open symbol", open_name)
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

param = (c.c_uint64 * 512)()
print("preset rc", lib.x264_param_default_preset(param, b"superfast", b"zerolatency"))
c.c_int.from_address(c.addressof(param) + 28).value = 1280
c.c_int.from_address(c.addressof(param) + 32).value = 720
print("quiet rc", lib.x264_param_parse(param, b"quiet", None))
keys = [("fps", "30"), ("annexb", "0"), ("repeat-headers", "0"), ("keyint", "60"),
        ("min-keyint", "30"), ("scenecut", "0"), ("bframes", "0"), ("ref", "1"),
        ("threads", "2"), ("sliced-threads", "1"), ("crf", "21.0"),
        ("vbv-maxrate", "4000"), ("vbv-bufsize", "4000"),
        ("colorprim", "bt709"), ("transfer", "bt709"), ("colormatrix", "bt709"),
        ("sps-id", "0"), ("force-cfr", "1"), ("crf-max", "30.0")]
for k, v in keys:
    rc = lib.x264_param_parse(param, k.encode(), v.encode())
    print("param", k, v, "->", rc)
print("profile rc", lib.x264_param_apply_profile(param, b"baseline"))
enc = x264_open(param)
print("enc", hex(enc or 0))
if enc:
    np_ = c.POINTER(Nal)()
    nn = c.c_int()
    hs = lib.x264_encoder_headers(enc, c.byref(np_), c.byref(nn))
    print("headers bytes", hs, "nals", nn.value)
    for i in range(nn.value):
        n = np_[i]
        data = c.string_at(n.p_payload, n.i_payload)
        print(" hdr nal type", n.i_type, "len", n.i_payload, "hex", data[:16].hex())
    pic = Pic()
    print("alloc rc", lib.x264_picture_alloc(c.byref(pic), 2, 1280, 720))
    print("stride", list(pic.img.i_stride), "planes", [bool(pic.img.plane[i]) for i in range(4)])
    outp = Pic()
    rng = np.random.default_rng(1)
    base = rng.integers(0, 255, size=(720, 1280), dtype=np.uint8)
    for p in range(3):
        stride = pic.img.i_stride[p]
        h = 720 if p == 0 else 360
        w = 1280 if p == 0 else 640
        arr = np.ctypeslib.as_array((c.c_uint8 * (stride * h)).from_address(
            c.cast(pic.img.plane[p], c.c_void_p).value)).reshape(h, stride)
        arr[:, :w] = base if p == 0 else 128
    times = []
    for f in range(12):
        pic.i_type = 6 if f in (0, 6) else 0
        pic.i_pts = f
        np_ = c.POINTER(Nal)()
        nn = c.c_int()
        t0 = time.perf_counter()
        sz = lib.x264_encoder_encode(enc, c.byref(np_), c.byref(nn), c.byref(pic), c.byref(outp))
        dt = (time.perf_counter() - t0) * 1000
        times.append(dt)
        if f < 4 or f == 11:
            print("frame", f, "sz", sz, "nals", nn.value, "outkey", outp.b_keyframe,
                  "outtype", outp.i_type, "ms", round(dt, 2))
    print("avg ms", round(sum(times[1:]) / len(times[1:]), 2), "key ms", round(times[0], 2))
    # NAL payload layout for a frame
    n = np_[0]
    raw = c.string_at(n.p_payload, min(n.i_payload, 12))
    print("frame nal raw head", raw.hex())
    lib.x264_picture_clean(c.byref(pic))
    lib.x264_encoder_close(enc)
