"""Compare account quota snapshots; never infer exact per-task usage from shared quota."""
def quota_delta(before, after):
    keys = ("provider", "account", "pool", "window_minutes", "reset_at", "metric")
    if any(before.get(k) is None or before.get(k) != after.get(k) for k in keys):
        return {"status": "incomparable", "delta": None}
    a, b = before.get("used"), after.get("used")
    if not all(isinstance(v, (int,float)) and not isinstance(v,bool) for v in (a,b)):
        return {"status": "unknown", "delta": None}
    if before["metric"] == "percent" and not (0 <= a <= 100 and 0 <= b <= 100):
        return {"status": "unknown", "delta": None}
    if a < 0 or b < a:
        return {"status": "incomparable", "delta": None}
    return {"status": "observed_account_delta", "delta": round(b-a, 6), "unit": "percentage_points" if before["metric"] == "percent" else before["metric"], "exact_task_attribution": False}
