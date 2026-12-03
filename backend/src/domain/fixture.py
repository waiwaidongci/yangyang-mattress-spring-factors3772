"""Sample observations for the documented workflow."""
import numpy as np


BENCHES = ("A", "B")
SPECS = ("std", "firm", "soft")


def observation(i, rng):
    spring, edge = rng.normal(size=2)
    noise = rng.normal(0, 1, size=6)
    return {
        "center_n": 380 + 43 * spring + 3 * edge + 3 * noise[0],
        "edge_n": 340 + 19 * spring + 38 * edge + 4 * noise[1],
        "return_mm": 43 + 9 * spring - 3 * edge + 0.7 * noise[2],
        "side_sag_mm": 30 - 2 * spring - 5 * edge + 0.6 * noise[3],
        "damping_s": 6 + 1.15 * spring + 0.30 * edge + 0.17 * noise[4],
        "twist_deg": 4 + 1.8 * spring - 4.5 * edge + 0.8 * noise[5],
        "bench": BENCHES[i % len(BENCHES)],
        "spec": SPECS[i % len(SPECS)],
    }


def sample_rows():
    rng = np.random.default_rng(753)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"mattress-s-{i + 1:03d}", **values})
    return rows
