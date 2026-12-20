"""Masquage d'un raster satellite par le contour réel d'une parcelle.

Sentinel Hub renvoie l'image de la *bbox* de la parcelle. Pour une parcelle qui
n'est pas un rectangle (L, trapèze, contour irrégulier), tout ce qui est dans
la bbox mais hors du contour (route, parcelle voisine, bois) fausserait les
moyennes et les alertes. On invalide donc ces pixels (dataMask = 0) : ils
deviennent NaN dans les indices et sont ignorés par le zonage.
"""

import numpy as np

# Les pixels du bord d'une parcelle sont « mixtes » : un pixel Sentinel-2 de 10 m à cheval sur un chemin ou
# une parcelle voisine a un NDVI bas qui n'est pas celui de la culture, et déclenche de fausses alertes.
# On exclut donc une bande de EDGE_BUFFER_M mètres le long du contour (valeur prudente, À VALIDER).
EDGE_BUFFER_M = 10.0
MIN_PIXELS_AFTER_BUFFER = 30      # en dessous, la parcelle est trop petite pour se permettre une bordure
MIN_KEPT_FRACTION = 0.4           # ... ou si la bordure enlèverait plus de 60 % de la parcelle

# En dessous de cette part de pixels exploitables (hors nuages, dans la parcelle),
# l'analyse est refusée : la moyenne ne représenterait plus la parcelle.
MIN_VALID_PIXEL_RATIO = 0.2
# En dessous de celle-ci, l'analyse est produite mais signalée comme peu fiable.
LOW_QUALITY_PIXEL_RATIO = 0.6


def polygon_mask(
    polygon: list[tuple[float, float]] | list[list[float]],
    bbox: tuple[float, float, float, float],
    shape: tuple[int, int],
) -> np.ndarray:
    """Masque booléen (H, W) : True pour les pixels dont le centre est dans le polygone.

    polygon : [(lon, lat), ...] ; bbox : (min_lon, min_lat, max_lon, max_lat) ;
    shape   : (H, W) du raster. Convention d'un raster Sentinel Hub : la ligne 0
    est le nord (max_lat), la colonne 0 est l'ouest (min_lon).
    Règle pair-impair (ray casting), vectorisée sur les pixels.
    """
    height, width = shape
    min_lon, min_lat, max_lon, max_lat = bbox

    lons = min_lon + (np.arange(width) + 0.5) / width * (max_lon - min_lon)
    lats = max_lat - (np.arange(height) + 0.5) / height * (max_lat - min_lat)
    x, y = np.meshgrid(lons, lats)

    points = np.asarray(polygon, dtype=float)
    inside = np.zeros(shape, dtype=bool)
    previous = len(points) - 1
    for current in range(len(points)):
        xi, yi = points[current]
        xj, yj = points[previous]
        if yi != yj:
            crosses = ((yi > y) != (yj > y)) & (x < (xj - xi) * (y - yi) / (yj - yi) + xi)
            inside ^= crosses
        previous = current
    return inside


def erode_mask(mask: np.ndarray, iterations: int) -> np.ndarray:
    """Érosion d'un masque booléen : retire `iterations` pixels de bordure (voisinage à 4 côtés).
    Ce qui est hors de la trame compte comme « dehors » : le bord de la trame est donc rogné aussi."""
    eroded = mask.copy()
    for _ in range(iterations):
        padded = np.pad(eroded, 1, constant_values=False)
        eroded = padded[1:-1, 1:-1] & padded[:-2, 1:-1] & padded[2:, 1:-1] & padded[1:-1, :-2] & padded[1:-1, 2:]
    return eroded


def edge_buffer_pixels(bbox: tuple[float, float, float, float], shape: tuple[int, int], buffer_m: float = EDGE_BUFFER_M) -> int:
    """Largeur en pixels d'une bande de buffer_m mètres (0 si le pixel est plus grand que la bande)."""
    import math

    min_lon, min_lat, max_lon, max_lat = bbox
    height, width = shape
    pixel_x = (max_lon - min_lon) * 111_320 * math.cos(math.radians((min_lat + max_lat) / 2)) / width
    pixel_y = (max_lat - min_lat) * 111_320 / height
    return int(round(buffer_m / max(pixel_x, pixel_y, 1e-9)))


def prepare_bands(
    bands: np.ndarray,
    bbox: tuple[float, float, float, float],
    polygon: list | None = None,
) -> tuple[np.ndarray, float]:
    """Version à deux valeurs de prepare_bands_detailed (compatibilité)."""
    masked, valid_ratio, _info = prepare_bands_detailed(bands, bbox, polygon)
    return masked, valid_ratio


def prepare_bands_detailed(
    bands: np.ndarray,
    bbox: tuple[float, float, float, float],
    polygon: list | None = None,
) -> tuple[np.ndarray, float]:
    """Applique le contour de la parcelle et mesure la qualité des données.

    bands : (H, W, 4) = [B04, B05, B08, dataMask]. Retourne (bandes masquées,
    part des pixels de la parcelle réellement exploitables, informations sur la bordure) ;
    le tableau d'entrée n'est pas modifié. Lève ValueError si la parcelle ne couvre aucun
    pixel (trop petite pour cette résolution).
    """
    height, width = bands.shape[:2]
    inside = polygon_mask(polygon, bbox, (height, width)) if polygon else np.ones((height, width), dtype=bool)

    if not inside.any():
        raise ValueError("La parcelle est trop petite pour cette résolution : aucun pixel ne la recouvre.")

    # bordure mixte exclue, sauf si la parcelle est trop petite pour se le permettre
    buffer_px = edge_buffer_pixels(bbox, (height, width))
    buffer_info = {"edge_buffer_m": EDGE_BUFFER_M, "edge_buffer_px": buffer_px, "edge_buffer_applied": False}
    if buffer_px > 0:
        interior = erode_mask(inside, buffer_px)
        if interior.sum() >= max(MIN_PIXELS_AFTER_BUFFER, MIN_KEPT_FRACTION * inside.sum()):
            inside = interior
            buffer_info["edge_buffer_applied"] = True

    clear = bands[:, :, 3] > 0
    valid_ratio = float((clear & inside).sum() / inside.sum())

    masked = bands.copy()
    masked[:, :, 3] = np.where(inside, bands[:, :, 3], 0)
    return masked, valid_ratio, buffer_info
