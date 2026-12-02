"""Handoff criterion for 床垫弹簧台架误差因子."""


RULE = {"metric": 'holdout_rmse_z', "operator": '<=', "threshold": 0.7,
        "success_action": 'publish_spring_bench_factors', "fallback_action": 'repeat_spring_bench_calibration'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
