import numpy as np
import pytest
from scipy import ndimage

from src import geometry
from src.demo_data import generate_synthetic_bands
from src.geometry import edge_buffer_pixels, erode_mask, prepare_bands_detailed
from src.main import run_pipeline
from src.zoning import MIN_ZONE_COVERAGE, annotate_zones, effective_grid_size, split_into_zones
from src.zoning_kmeans import MIN_CLUSTER_PIXELS, segment_zones_kmeans


def reflectance_raster(h, w, seed=1, ndvi_mean=0.6):
    """Trame Sentinel réaliste : [B04, B05, B08, dataMask] avec un NDVI contrôlé."""
    rng = np.random.default_rng(seed)
    ndvi = np.clip(rng.normal(ndvi_mean, 0.05, (h, w)), 0.05, 0.95)
    nir = np.clip(0.3 + 0.35 * ndvi, 0.05, 0.9)
    red = np.clip(nir * (1 - ndvi) / (1 + ndvi), 0.02, 0.5)
    return np.stack([red, (red + nir) / 2, nir, np.ones((h, w))], -1).astype(np.float32)


# ------------------------------------------------------------------ nombre de zones adapté à la parcelle

@pytest.mark.parametrize("side,max_zones", [(1, 1), (3, 1), (5, 2), (7, 4), (12, 6)])
def test_small_fields_get_fewer_zones_instead_of_one_zone_per_pixel(side, max_zones):
    """Avant : 6 zones sur une parcelle de 6 pixels (0,12 ha)."""
    _, zones = segment_zones_kmeans(np.random.default_rng(0).normal(0.6, 0.1, (side, side)), n_zones=6)
    assert 1 <= len(zones) <= max_zones
    assert sum(z["pixel_count"] for z in zones) == side * side
    if side * side >= 16:
        assert min(z["pixel_count"] for z in zones) >= MIN_CLUSTER_PIXELS


def test_a_tiny_outlier_cluster_is_not_kept_as_a_zone():
    raster = np.full((8, 8), 0.6) + np.random.default_rng(2).normal(0, 0.005, (8, 8))
    raster[0, 0] = 0.05                                       # un seul pixel aberrant
    _, zones = segment_zones_kmeans(raster, n_zones=5)
    assert min(z["pixel_count"] for z in zones) >= MIN_CLUSTER_PIXELS


def test_large_fields_still_get_the_requested_number_of_zones():
    bands = generate_synthetic_bands()
    result, _ = run_pipeline(bands, method="kmeans", n_zones=6)
    assert len(result["zones"]) == 6 and result["zoning_adjustment"] is None


def test_pipeline_reports_when_the_requested_zoning_was_reduced():
    result, _ = run_pipeline(reflectance_raster(5, 5), method="kmeans", n_zones=6)
    adjustment = result["zoning_adjustment"]
    assert adjustment["n_zones_requested"] == 6 and adjustment["n_zones"] == len(result["zones"]) < 6


# ------------------------------------------------------------------ grille adaptée

@pytest.mark.parametrize("shape,requested,expected", [
    ((12, 12), (8, 12), (4, 4)),        # 1,4 ha : 96 cases demandées, 16 possibles (3 x 3 pixels chacune)
    ((100, 120), (8, 12), (8, 12)),     # grande parcelle : inchangé
    ((2, 2), (8, 12), (1, 1)),
    ((30, 300), (8, 12), (8, 12)),
])
def test_grid_size_is_reduced_for_small_rasters(shape, requested, expected):
    assert effective_grid_size(shape, *requested) == expected


def test_small_field_grid_has_no_empty_cells_and_reports_the_adjustment():
    result, _ = run_pipeline(reflectance_raster(12, 12), method="grid", n_rows=8, n_cols=12)
    assert (result["grid"]["rows"], result["grid"]["cols"]) == (4, 4) and len(result["zones"]) == 16
    assert all(z["status"] != "no_data" for z in result["zones"])           # avant : la plupart « sans donnée »
    assert result["zoning_adjustment"] == {"rows_requested": 8, "cols_requested": 12, "rows": 4, "cols": 4}


# ------------------------------------------------------------------ couverture minimale d'une case

def test_a_cell_covered_by_a_few_border_pixels_cannot_raise_an_alert():
    raster = np.full((10, 10), 0.8)
    raster[:, 5:] = np.nan                                    # moitié droite hors parcelle
    raster[0, 5:8] = 0.1                                      # 3 pixels de bordure à NDVI très bas
    zones = annotate_zones(split_into_zones(raster, 1, 2))
    right = next(z for z in zones if z["col"] == 1)
    assert right["valid_pixel_ratio"] < MIN_ZONE_COVERAGE
    assert right["status"] == "no_data" and right["low_coverage"] is True      # avant : « critical » sur 3 pixels
    assert next(z for z in zones if z["col"] == 0)["status"] == "ok"


@pytest.mark.parametrize("ratio,pixels,expected", [
    (0.9, 50, "critical"), (0.25, 50, "critical"), (0.24, 50, "no_data"), (0.9, 2, "no_data"), (0.9, 3, "critical"),
])
def test_coverage_rule_boundaries(ratio, pixels, expected):
    zone = {"mean_value": 0.1, "valid_pixel_ratio": ratio, "valid_pixels": pixels}
    assert annotate_zones([zone])[0]["status"] == expected


def test_records_without_coverage_information_are_unaffected():
    assert annotate_zones([{"mean_value": 0.1}])[0]["status"] == "critical"


# ------------------------------------------------------------------ bordure exclue

@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("iterations", [1, 2, 3])
def test_erosion_matches_scipy(seed, iterations):
    mask = np.random.default_rng(seed).random((23, 31)) > 0.25
    reference = ndimage.binary_erosion(mask, structure=ndimage.generate_binary_structure(2, 1), iterations=iterations, border_value=0)
    assert np.array_equal(erode_mask(mask, iterations), reference)


@pytest.mark.parametrize("bbox,shape,expected", [
    ((1.5, 48.3, 1.5 + 0.0135, 48.3 + 0.009), (100, 100), 1),    # pixel ~10 m (Sentinel-2) : 1 pixel
    ((1.5, 48.3, 1.5 + 0.0045, 48.3 + 0.003), (160, 160), 5),    # pixel ~2,1 m (démonstration, 333 m sur 160 px) : 5 pixels
    ((1.5, 48.3, 1.5 + 0.135, 48.3 + 0.09), (100, 100), 0),      # pixel ~100 m : la bande est plus petite que le pixel
])
def test_edge_buffer_width_depends_on_the_pixel_size(bbox, shape, expected):
    assert edge_buffer_pixels(bbox, shape) == expected


SENTINEL_BBOX = (1.5, 48.3, 1.5 + 0.0135, 48.3 + 0.009)         # ~ 1 km x 1 km  ->  pixels de 10 m sur 100 x 100


def test_rectangular_field_loses_one_pixel_ring_at_ten_metre_resolution():
    bands = reflectance_raster(100, 100)
    masked, ratio, info = prepare_bands_detailed(bands, SENTINEL_BBOX)
    assert info == {"edge_buffer_m": 10.0, "edge_buffer_px": 1, "edge_buffer_applied": True}
    assert int(masked[:, :, 3].sum()) == 98 * 98 and ratio == 1.0
    assert bands[:, :, 3].sum() == 100 * 100                    # l'entrée n'est pas modifiée


def test_small_fields_keep_their_border_because_they_cannot_afford_to_lose_it():
    masked, _, info = prepare_bands_detailed(reflectance_raster(6, 6), (1.5, 48.3, 1.5 + 0.0008, 48.3 + 0.0005))
    assert info["edge_buffer_px"] == 1 and info["edge_buffer_applied"] is False     # 16 pixels restants < 30
    assert int(masked[:, :, 3].sum()) == 36


def test_polygon_field_border_is_also_excluded():
    triangle = [(1.5, 48.3), (1.5 + 0.0135, 48.3), (1.5, 48.3 + 0.009)]
    bands = reflectance_raster(100, 100)
    plain, _, _ = prepare_bands_detailed(bands, SENTINEL_BBOX, triangle)
    geometry_mask = geometry.polygon_mask(triangle, SENTINEL_BBOX, (100, 100))
    assert plain[:, :, 3].sum() < geometry_mask.sum()           # plus petit que le triangle lui-même
    assert plain[:, :, 3].sum() > 0.9 * geometry_mask.sum()     # mais seule la bordure est perdue


def test_mixed_border_pixels_no_longer_create_a_false_critical_zone():
    """Une route le long du champ : le NDVI des pixels de bord est très bas, mais ce n'est pas la culture."""
    bands = reflectance_raster(100, 100, ndvi_mean=0.75)
    road = reflectance_raster(100, 100, ndvi_mean=0.08)
    ring = np.zeros((100, 100), dtype=bool); ring[0, :] = ring[-1, :] = ring[:, 0] = ring[:, -1] = True
    bands[ring] = road[ring]

    without_buffer, _ = run_pipeline(bands, method="kmeans", n_zones=4)
    assert without_buffer["alert_count"] >= 1                   # le défaut : une fausse alerte « critique »

    masked, _, info = prepare_bands_detailed(bands, SENTINEL_BBOX)
    with_buffer, _ = run_pipeline(masked, method="kmeans", n_zones=4)
    assert info["edge_buffer_applied"] and with_buffer["alert_count"] == 0
