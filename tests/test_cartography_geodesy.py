"""SCE jeodezi: ölçek çubuğu ve gerçek kuzey, motorun kullandığı PROJ/GeographicLib yolundan BAĞIMSIZ
başvurulara karşı sınanır (Vincenty 1975 ters çözümü; Enine Merkator meridyen yakınsaması).

THERMALIS V1 toleransları: ölçek çubuğu bağıl hatası ≤ 0,5 %, gerçek kuzey hatası ≤ 0,5°.
"""

from __future__ import annotations

import math

import pytest
from osgeo import osr

from thermalis.analysis.cartography import fixtures, geo, registry

osr.UseExceptions()

WGS84 = (6378137.0, 1 / 298.257223563)


def vincenty_inverse(lon1, lat1, lon2, lat2, a=WGS84[0], f=WGS84[1]):
    """Vincenty (1975) ters çözümü — bağımsız başvuru (iteratif, metre)."""
    b = a * (1 - f)
    L = math.radians(lon2 - lon1)
    U1 = math.atan((1 - f) * math.tan(math.radians(lat1)))
    U2 = math.atan((1 - f) * math.tan(math.radians(lat2)))
    sU1, cU1, sU2, cU2 = math.sin(U1), math.cos(U1), math.sin(U2), math.cos(U2)
    lam = L
    for _ in range(200):
        sl, cl = math.sin(lam), math.cos(lam)
        ss = math.hypot(cU2 * sl, cU1 * sU2 - sU1 * cU2 * cl)
        if ss == 0:
            return 0.0
        cs_ = sU1 * sU2 + cU1 * cU2 * cl
        sig = math.atan2(ss, cs_)
        sa = cU1 * cU2 * sl / ss
        c2a = 1 - sa * sa
        c2sm = cs_ - 2 * sU1 * sU2 / c2a if c2a else 0.0
        C = f / 16 * c2a * (4 + f * (4 - 3 * c2a))
        prev = lam
        lam = L + (1 - C) * f * sa * (sig + C * ss * (c2sm + C * cs_ * (-1 + 2 * c2sm * c2sm)))
        if abs(lam - prev) < 1e-13:
            break
    u2 = c2a * (a * a - b * b) / (b * b)
    A = 1 + u2 / 16384 * (4096 + u2 * (-768 + u2 * (320 - 175 * u2)))
    B = u2 / 1024 * (256 + u2 * (-128 + u2 * (74 - 47 * u2)))
    ds = B * ss * (c2sm + B / 4 * (cs_ * (-1 + 2 * c2sm * c2sm) - B / 6 * c2sm * (-3 + 4 * ss * ss)
                                   * (-3 + 4 * c2sm * c2sm)))
    return b * A * (sig - ds)


def _gf(defn: str) -> geo.GeoFrame:
    return geo.GeoFrame(fixtures._srs(defn))


@pytest.mark.parametrize("p,q", [((-40.2, 35.1), (-39.9, 35.3)), ((-41.5, 34.0), (-38.0, 36.5)),
                                 ((-40.0, 35.0), (-40.0, 35.2))])
def test_geodesic_distance_matches_vincenty(p, q):
    gf = _gf("EPSG:32624")
    a, b = gf.from_geo([p, q])
    assert gf.geodesic_m(a, b) == pytest.approx(vincenty_inverse(*p, *q), abs=1e-3)


@pytest.mark.parametrize("lon,lat", [(-40.5, 35.0), (-37.2, 36.0), (-39.0, 50.0), (-42.0, 10.0)])
def test_true_north_matches_tm_convergence(lon, lat):
    gf = _gf("EPSG:32624")  # merkez meridyen 39° B
    (x, y), = gf.from_geo([(lon, lat)])
    dlon = math.radians(lon - (-39.0))
    gamma = math.degrees(math.atan(math.tan(dlon) * math.sin(math.radians(lat))))  # ızgara yakınsaması
    # gerçek kuzeyin ızgara kuzeyinden saat yönünde açısı = −γ
    assert geo.north_angle_deg(gf, (x, y)) == pytest.approx(-gamma, abs=0.01)


def test_true_north_on_custom_southern_tm():
    gf = geo.GeoFrame(fixtures._srs(fixtures.ELONGATE_WKT))  # merkez 10° D, güney yarıküre
    (x, y), = gf.from_geo([(11.0, -48.0)])
    gamma = math.degrees(math.atan(math.tan(math.radians(1.0)) * math.sin(math.radians(-48.0))))
    assert geo.north_angle_deg(gf, (x, y)) == pytest.approx(-gamma, abs=0.01)


@pytest.mark.parametrize("area", ["coastal", "elongate"])
def test_scale_bar_within_v1_tolerance(area):
    rules, _ = registry.qa_rules()
    tol = rules["geodesy"]["scale_bar_max_relative_error"]["value"]
    assert tol == 0.005
    gf = geo.GeoFrame(fixtures._srs(fixtures.AREAS[area]["crs"]))
    x0, x1, y0, y1 = fixtures.study_area(area).GetEnvelope()
    frame = geo.expand_to_aspect([x0, y0, x1, y1], 1.5)
    ref = ((frame[0] + frame[2]) / 2, frame[1] + (frame[3] - frame[1]) * 0.1)
    sb = geo.scale_bar(gf, frame, 250.0, ref, nice_lengths=[1000, 2000, 2500, 5000, 10000, 20000, 25000, 50000],
                       target_fraction=[0.15, 0.3], segments=4)
    assert sb["relative_error"] <= tol
    # bağımsız denetim: çubuk uçlarının coğrafi konumu → Vincenty
    half = sb["display_length"] / 2
    (la, pa), (lb, pb) = gf.to_geo([(ref[0] - half, ref[1]), (ref[0] + half, ref[1])])
    a, f = (6378137.0, 1 / 298.257223563) if area == "coastal" else (6378388.0, 1 / 297.0)
    assert abs(vincenty_inverse(la, pa, lb, pb, a, f) - sb["length_m"]) / sb["length_m"] <= tol


def test_true_north_tolerance_registered():
    rules, _ = registry.qa_rules()
    assert rules["geodesy"]["true_north_max_angle_error_deg"]["value"] == 0.5


@pytest.mark.parametrize("defn,lonlat", [("EPSG:32624", (-41.0, 36.0)), (fixtures.ELONGATE_WKT, (8.5, -47.0)),
                                         ("EPSG:4326", (29.0, 41.0))])
def test_north_angle_independent_verification_agrees(defn, lonlat):
    gf = _gf(defn)
    (x, y), = gf.from_geo([lonlat])
    assert geo.north_angle_deg(gf, (x, y)) == pytest.approx(geo.north_angle_verification_deg(gf, (x, y)), abs=0.01)


def test_expand_to_aspect_never_shrinks():
    b = [0.0, 0.0, 100.0, 10.0]
    e = geo.expand_to_aspect(b, 1.0)
    assert e[0] <= 0 and e[1] <= 0 and e[2] >= 100 and e[3] >= 10
    assert (e[2] - e[0]) / (e[3] - e[1]) == pytest.approx(1.0)
