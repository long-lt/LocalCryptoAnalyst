"""Empirical win rates for labeled scores, with held-out validation."""
from pydantic import BaseModel, Field


class Observation(BaseModel):
    score: float = Field(ge=0, le=100, strict=True)
    outcome: int = Field(ge=0, le=1, strict=True)


class CalibrationRequest(BaseModel):
    samples: list[Observation] = Field(min_length=1, max_length=100000)
    validation_samples: list[Observation] = Field(default_factory=list, max_length=100000)
    bin_width: int = Field(default=10, ge=1, le=100, strict=True)
    min_samples: int = Field(default=30, ge=1, strict=True)


def fit_calibration(data: CalibrationRequest):
    if len(data.samples) < data.min_samples:
        raise ValueError("Không đủ mẫu huấn luyện cho ngưỡng đã chọn")
    last = (99 // data.bin_width) * data.bin_width

    def lower(score):
        return min(int(score // data.bin_width) * data.bin_width, last)

    groups = {}
    for sample in data.samples:
        counts = groups.setdefault(lower(sample.score), [0, 0])
        counts[sample.outcome] += 1
    bins = {}
    for start, (losses, wins) in sorted(groups.items()):
        count = wins + losses
        bins[start] = {"lower": start, "upper": min(start + data.bin_width, 100),
                       "upper_inclusive": start == last, "count": count, "win_rate": wins / count,
                       "calibrated": count >= data.min_samples}
    errors = []
    for sample in data.validation_samples:
        bucket = bins.get(lower(sample.score))
        if bucket and bucket["calibrated"]:
            errors.append((bucket["win_rate"] - sample.outcome) ** 2)
    return {"sample_count": len(data.samples), "bins": list(bins.values()),
            "metrics": {"n": len(errors), "total_validation": len(data.validation_samples),
                        "brier_score": sum(errors) / len(errors) if errors else None}}
