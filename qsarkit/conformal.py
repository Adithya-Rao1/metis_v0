"""Split-conformal prediction intervals: a fixed half-width from absolute errors on held-out calibration data."""

from __future__ import annotations

import math

import numpy as np


class SplitConformal:
    def __init__(self, model, alpha: float = 0.1) -> None:
        self.model, self.alpha = model, alpha
        self.half_width = float("nan")

    def calibrate(self, X_cal, y_cal) -> SplitConformal:
        res = np.sort(np.abs(np.asarray(y_cal, float) - self.model.predict(X_cal)))
        n = len(res)
        k = math.ceil((n + 1) * (1 - self.alpha))  # the k-th smallest residual (1-based) gives >= 1 - alpha coverage
        # With fewer than 1/alpha - 1 calibration points no finite interval has the guarantee; use the largest residual.
        self.half_width = float(res[min(k, n) - 1])
        return self

    def predict_interval(self, X):
        p = self.model.predict(X)
        return p, p - self.half_width, p + self.half_width

    @staticmethod
    def coverage(y, lo, hi) -> float:
        y = np.asarray(y, float)
        return float(np.mean((y >= lo) & (y <= hi)))
