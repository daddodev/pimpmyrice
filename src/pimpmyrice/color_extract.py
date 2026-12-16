import logging
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from pimpmyrice.colors import Color

log = logging.getLogger(__name__)


def kmeans(
    pixels: NDArray[np.uint8],
    num_clusters: int = 6,
    max_iter: int = 100,
    tol: float = 1e-4,
) -> list[tuple[tuple[int, int, int], int]]:
    """
    K-means over RGB pixels returning cluster centers and sizes.

    Args:
        pixels (NDArray[np.uint8]): Array of RGB pixels.
        num_clusters (int): Number of clusters. Defaults to 6.
        max_iter (int): Max iterations. Defaults to 100.
        tol (float): Convergence threshold. Defaults to 1e-4.

    Returns:
        list[tuple[tuple[int, int, int], int]]: (center RGB, count) pairs.
    """
    # uint8 subtraction wraps around, so compute distances in float
    points = pixels.astype(np.float64)
    np.random.seed(42)
    indices = np.random.choice(len(points), num_clusters, replace=False)
    cluster_centers = points[indices]

    for _ in range(max_iter):
        distances = np.linalg.norm(points[:, np.newaxis] - cluster_centers, axis=2)
        labels = np.argmin(distances, axis=1)

        new_cluster_centers: Any = []
        cluster_sizes = []

        for k in range(num_clusters):
            cluster_pixels = points[labels == k]
            if len(cluster_pixels) == 0:
                new_center = points[np.random.choice(len(points))]
            else:
                new_center = cluster_pixels.mean(axis=0)
            new_cluster_centers.append(new_center)
            cluster_sizes.append(len(cluster_pixels))

        new_cluster_centers = np.array(new_cluster_centers)

        if np.linalg.norm(new_cluster_centers - cluster_centers) < tol:
            break
        cluster_centers = new_cluster_centers

    sorted_clusters = sorted(
        zip(cluster_centers, cluster_sizes), key=lambda x: x[1], reverse=True
    )

    sorted_cluster_centers = [
        (tuple(center.astype(int)), size) for center, size in sorted_clusters
    ]

    return sorted_cluster_centers


@cache
def extract_colors(
    image_path: Path, num_colors: int = 6, resize_to_size: int = 300
) -> list[tuple[Color, int]]:
    """
    Extract dominant colors from an image using k-means.

    Args:
        image_path (Path): Path to the image.
        num_colors (int): Number of colors to extract. Defaults to 6.
        resize_to_size (int): Resize longest side to this many px. Defaults to 300.

    Returns:
        list[tuple[Color, int]]: Colors and their approximate counts.
    """
    img = Image.open(image_path).convert("RGB")

    width, height = img.size
    resize_factor = resize_to_size / max(width, height)
    # a side shorter than a pixel, as in a 1000x1 image, cannot resize
    new_width = max(1, int(width * resize_factor))
    new_height = max(1, int(height * resize_factor))
    img = img.resize((new_width, new_height))

    img_array: NDArray[np.uint8] = np.array(img)
    pixels: NDArray[np.uint8] = img_array.reshape(-1, 3)

    rgb_with_count = kmeans(pixels, num_clusters=num_colors)
    colors_with_count = [(Color(rgb), count) for rgb, count in rgb_with_count]

    return colors_with_count


# def are_hues_close(hue1: float, hue2: float, tolerance: int = 30) -> bool:
#     if abs(hue1 - hue2) < tolerance:
#         return True
#     elif hue1 - tolerance < 0 and hue1 + 360 - hue2 < tolerance:
#         return True
#     elif hue2 - tolerance < 0 and hue2 + 360 - hue1 < tolerance:
#         return True
#     return False
