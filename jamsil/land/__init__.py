"""Project the clipped WGS84 background onto the SUMO map."""

import gzip
import json
from pathlib import Path

DATA = Path(__file__).with_name("land.geojson.gz")


def polygons(net):
    def project(ring):
        points = []
        for lon, lat in ring:
            x, y = net.convertLonLat2XY(lon, lat)
            point = [round(x, 1), round(y, 1)]
            if not points or points[-1] != point:
                points.append(point)
        return points if len(points) >= 4 else []

    result = []
    for feature in json.loads(gzip.decompress(DATA.read_bytes()))["features"]:
        shell, *interiors = feature["geometry"]["coordinates"]
        points = project(shell)
        if points:
            item = dict(kind=feature["properties"]["kind"], points=points)
            if interiors:
                item["holes"] = [ring for ring in map(project, interiors) if ring]
            result.append(item)
    return result
