"""Separate shared mattress-bench responses from individual channel noise."""
import numpy as np
from sklearn.decomposition import FactorAnalysis
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import matrix, number


CHANNELS = ("center_n", "edge_n", "return_mm", "side_sag_mm", "damping_s", "twist_deg")


def evaluate(rows, params):
    bench = matrix(rows, CHANNELS)
    test = np.arange(len(rows)) % 5 == 1
    if np.any(np.ptp(bench[~test], axis=0) < 1e-8):
        raise ValueError("Each spring bench channel needs variation in the calibration subset.")
    scale = StandardScaler().fit(bench[~test])
    standardized = scale.transform(bench)
    model = FactorAnalysis(
        n_components=params.components, svd_method="lapack", rotation="varimax", max_iter=1500,
    ).fit(standardized[~test])
    if model.n_iter_ >= model.max_iter:
        raise ValueError("Factor analysis did not converge on the bench calibration subset.")
    weights = model.components_
    anchors = np.argmax(np.abs(weights), axis=1)
    sign = np.where(weights[np.arange(len(weights)), anchors] < 0, -1, 1)
    loading = weights * sign[:, None]
    scores = model.transform(standardized) * sign
    residual = standardized - (scores @ loading + model.mean_)
    dominant = np.argmax(np.abs(residual), axis=1)
    unique_noise = np.sqrt(model.noise_variance_)
    # Avoid near-zero noise in a high-support channel dominating physical bench review.
    weighted = np.abs(residual) / np.maximum(unique_noise, 0.08)
    record = []
    for i in np.flatnonzero(test):
        channel = dominant[i]
        record.append({
            "id": rows[i]["id"], **{f"factor_{j + 1}": number(value) for j, value in enumerate(scores[i])},
            "worst_channel": CHANNELS[channel], "residual_z": number(residual[i, channel]),
            "noise_adjusted_residual": number(weighted[i].max()),
            "review": bool(weighted[i].max() > 2.6),
            # Full six-point residual plus grouping axes for supplier reports.
            **{f"residual_{name}": number(value) for name, value in zip(CHANNELS, residual[i])},
            "bench": rows[i].get("bench"), "spec": rows[i].get("spec"),
        })
    return {
        "metrics": {
            "holdout_rmse_z": number(np.sqrt(np.mean(residual[test] ** 2))),
            "mean_shared_variance": number(np.mean(np.sum(loading ** 2, axis=0))),
        },
        "diagnostics": {
            "fit_rows": int((~test).sum()), "holdout_rows": int(test.sum()),
            "factors": [{
                "name": f"factor_{j + 1}", "anchor": CHANNELS[anchors[j]],
                "loading_by_channel": dict(zip(CHANNELS, map(number, row))),
            } for j, row in enumerate(loading)],
            "instrument_noise_z": dict(zip(CHANNELS, map(number, unique_noise))),
            "fit_mean": dict(zip(CHANNELS, map(number, scale.mean_))),
            "fit_scale": dict(zip(CHANNELS, map(number, scale.scale_))),
        },
        "records": record,
    }
