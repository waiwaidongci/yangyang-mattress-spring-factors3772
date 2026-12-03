"""Input contract for 床垫弹簧台架误差因子."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-mattress-spring-factors'
TITLE = '床垫弹簧台架误差因子'
METHOD = '极大似然因子分析'
TEAM = '宜岸寝具厂两套压缩台的抽测班'
WORKFLOW = '同一床垫在中心和侧沿做往复试压，打包前需区分弹簧整体回弹差、侧沿偏软和单表噪声。逐项设限会丢失多测点共有偏差，六种量纲也不方便人工同屏比较。'
DOWNSTREAM = '交接可读的因子载荷、唯一路测量噪声、得分与最大剩余误差测点。'
RESOURCE = 'spring-bench-loads'
SAMPLE_FILE = 'spring-load-bench-q14.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'factor_1'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    center_n: float = Field(ge=0, le=900)
    edge_n: float = Field(ge=0, le=900)
    return_mm: float = Field(ge=0, le=100)
    side_sag_mm: float = Field(ge=0, le=80)
    damping_s: float = Field(ge=0, le=20)
    twist_deg: float = Field(ge=-45, le=45)
    # Supplier report grouping axes. Both are required together; rows without
    # them still run through the factor model but cannot be mailed to suppliers.
    bench: str | None = Field(default=None, min_length=1, max_length=24)
    spec: str | None = Field(default=None, min_length=1, max_length=24)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    components: int = Field(2, ge=1, le=3)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    for row in rows:
        if (row.get("bench") is None) != (row.get("spec") is None):
            raise ValueError("Bench and specification must be provided together.")
    return rows
