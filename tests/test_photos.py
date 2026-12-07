import numpy as np

from vinted import photos as ph


def _alpha(hole=None, speck=None):
    a = np.zeros((200, 160), np.float32)
    a[40:170, 30:130] = 1.0  # the garment
    if hole:
        y0, y1, x0, x1 = hole
        a[y0:y1, x0:x1] = 0.0  # the model dropped a stain/logo inside the garment
    if speck:
        y, x = speck
        a[y : y + 3, x : x + 3] = 1.0
    return a


def test_small_hole_inside_garment_is_restored():
    out, rep, _ = ph.clean_alpha(_alpha(hole=(100, 106, 70, 76)))
    assert out[100:106, 70:76].min() == 1.0
    assert rep.filled_holes_px == 36


def test_large_enclosed_gap_stays_transparent():
    # e.g. the gap between an arm and the body: real background, not garment
    out, rep, _ = ph.clean_alpha(_alpha(hole=(60, 150, 60, 100)))
    assert out[80:130, 70:90].max() == 0.0
    assert rep.filled_holes_px == 0


def test_specks_dropped_and_garment_body_fully_opaque():
    a = _alpha(speck=(5, 5))
    a[60:150, 50:110] *= 0.7  # model unsure inside the garment
    out, rep, _ = ph.clean_alpha(a)
    assert out[5:8, 5:8].max() == 0.0
    assert out[70:140, 60:100].min() == 1.0  # the backdrop can never shine through
    assert rep.removed_specks_px == 9


def test_garment_running_off_an_edge_is_anchored_not_rejected():
    a = np.zeros((200, 160), np.float32)
    a[40:170, 60:160] = 1.0
    _, rep, _ = ph.clean_alpha(a)
    assert rep.cut_edges == ["right"]
    assert rep.cutout_ok


def test_correction_is_the_same_for_every_pixel():
    rng = np.random.default_rng(1)
    img = rng.random((50, 60, 3), dtype=np.float32) * 0.8
    img[10, 10] = img[40, 50] = [0.3, 0.2, 0.1]
    out = ph.apply_correction(img, ph.Correction(gains=[1.05, 1.0, 0.95], exposure=1.2, contrast=0.1))
    assert np.allclose(out[10, 10], out[40, 50])


def test_white_balance_not_judged_on_coloured_backgrounds():
    img = np.zeros((100, 100, 3), np.float32)
    img[:] = [0.62, 0.52, 0.38]  # beige carpet
    img[30:70, 30:70] = [0.7, 0.1, 0.1]  # red garment
    alpha = np.zeros((100, 100), np.float32)
    alpha[30:70, 30:70] = 1
    assert ph.estimate_correction(img, alpha).gains == [1.0, 1.0, 1.0]


def test_composite_keeps_garment_pixels_including_flaws():
    g = np.full((100, 80, 3), 0.2, np.float32)
    g[40:50, 30:40] = [0.9, 0.85, 0.7]  # a stain
    img = ph.compose(g, np.ones((100, 80), np.float32), "studio", canvas=(150, 200))
    arr = np.asarray(img, np.float32) / 255
    x, y = (150 - 80) // 2, round(0.47 * 200 - 50)
    assert np.allclose(arr[y + 40 : y + 50, x + 30 : x + 40], [0.9, 0.85, 0.7], atol=1 / 255 + 1e-6)


def _scene(hole_rgb, hole=(60, 150, 60, 100)):
    rgb = np.zeros((200, 160, 3), np.float32)
    rgb[:] = [0.95, 0.88, 0.78]  # warm wall
    rgb[40:170, 30:130] = [0.08, 0.08, 0.1]  # dark garment
    y0, y1, x0, x1 = hole
    rgb[y0:y1, x0:x1] = hole_rgb
    return rgb, _alpha(hole=hole)


def test_large_print_the_model_dropped_is_filled_back_in():
    rgb, a = _scene([0.8, 0.1, 0.1])  # big red print, model thought it was background
    out, rep, _ = ph.clean_alpha(a, rgb=rgb)
    assert out[80:130, 70:90].min() == 1.0
    assert rep.gap_px == 0


def test_wall_seen_through_a_gap_stays_transparent_even_when_small():
    rgb, a = _scene([0.9, 0.83, 0.74], hole=(100, 106, 70, 76))  # wall in shade between arm and body
    out, rep, _ = ph.clean_alpha(a, rgb=rgb)
    assert out[101:105, 71:75].max() == 0.0
    assert rep.gap_px == 36 and rep.filled_holes_px == 0


def test_uncertain_model_means_garment_not_gap():
    rgb, a = _scene([0.9, 0.83, 0.74], hole=(100, 106, 70, 76))
    a[100:106, 70:76] = 0.3  # wall-coloured, but the model is unsure -> keep it
    out, rep, _ = ph.clean_alpha(a, rgb=rgb)
    assert out[100:106, 70:76].min() == 1.0


def test_shared_white_balance_ignores_close_ups():
    wall = ph.Correction(gains=[0.92, 1.0, 1.1], neutral_px_share=0.5)
    label = ph.Correction(gains=[1.0, 1.0, 1.0], neutral_px_share=0.02)
    g = ph.shared_gains([wall, label])
    assert g[0] < 1 < g[2]
    assert ph.shared_gains([label]) == [1.0, 1.0, 1.0]


def test_plain_fabric_loses_invented_texture_but_keeps_seams_and_floor():
    from PIL import Image

    from vinted import aiphotos

    yy, xx = np.mgrid[0:96, 0:96]
    floor = 180 + np.random.default_rng(1).normal(0, 6, (96, 96))
    swirl = 110 + 5 * np.sin(xx / 2.2) * np.cos(yy / 3.1)  # the faint pattern image models invent
    alpha = np.zeros((96, 96))
    alpha[16:80, 16:80] = 1.0
    g = np.where(alpha > 0, swirl, floor)
    g[16:80, 47:49] = 40  # a seam
    src = np.repeat(np.clip(g, 0, 255).round()[..., None], 3, axis=2).astype(np.uint8)
    out = np.asarray(aiphotos.smooth_plain(Image.fromarray(src), alpha, grain=0)).astype(float)
    assert (out[alpha == 0] == src[alpha == 0]).all()
    body = (slice(24, 72), slice(24, 40))
    assert out[body].std() < 0.4 * src[body].astype(float).std()
    assert out[30:66, 47:49].mean() < 60
