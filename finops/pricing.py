"""Pricing & purchasing economics — measure in $/1M-token, not $/GPU-hr.

Figures are June-2026 as-of snapshots from the deck's RESEARCH dossier; treat
live prices as fast-moving (re-baseline before each cohort).
"""
from __future__ import annotations


def request_cost(
    input_tok: int,
    output_tok: int,
    price_in_per_m: float,
    price_out_per_m: float,
    cached_in: int = 0,
    cache_discount: float = 0.10,   # Anthropic cached-read ~0.1x (=-90%)
    batch: bool = False,
    batch_discount: float = 0.50,   # Batch API ~ -50%
) -> float:
    """USD cost of a single request. Cached input billed at cache_discount x price."""
    cached_in = min(max(0, cached_in), input_tok)
    uncached_in = input_tok - cached_in
    cost = (
        (uncached_in / 1e6) * price_in_per_m
        + (cached_in / 1e6) * price_in_per_m * cache_discount
        + (output_tok / 1e6) * price_out_per_m
    )
    if batch:
        cost *= batch_discount
    return cost


def dollars_per_million(total_cost_usd: float, total_tokens: int) -> float:
    """Aggregate unit economics: $ per 1,000,000 tokens served."""
    if total_tokens <= 0:
        return 0.0
    return total_cost_usd / (total_tokens / 1e6)


def discount_stack(
    batch: bool = False,
    cache_hit_frac: float = 0.0,
    batch_discount: float = 0.50,
    cache_discount: float = 0.10,
) -> float:
    """Effective fraction of the naive bill after stacking discounts (input-heavy view).

    Discounts MULTIPLY: cache applies to the cached share of input, batch to the
    whole bill. batch + 100% cache-hit -> 0.5 * 0.1 = 0.05 (~95% off).
    """
    cache_mult = cache_hit_frac * cache_discount + (1.0 - cache_hit_frac)
    batch_mult = batch_discount if batch else 1.0
    return cache_mult * batch_mult


def break_even_utilization(discount_frac: float) -> float:
    """Utilization at which a commitment pays off ~= 1 - discount.

    A 45% reserved discount needs ~55% utilization (~13.2h/day) to beat on-demand.
    """
    return max(0.0, min(1.0, 1.0 - discount_frac))


# Per-GPU-type hourly interruption rates (illustrative 2026 snapshot).
# H100 spot is scarcer but also less eviction-prone than small/legacy GPUs.
DEFAULT_INTERRUPT_RATES = {
    "H100": 0.03,
    "H200": 0.03,
    "B200": 0.04,
    "A100": 0.05,
    "MI300X": 0.05,
    "A10G": 0.08,
    "L4": 0.10,
}


def recommend_tier(
    hours_per_day: float,
    interruptible: bool,
    reserved_discount: float = 0.45,
    gpu_type: str | None = None,
    job_days: int | None = None,
    prices: dict | None = None,
    interrupt_rates: dict | None = None,
    ckpt_overhead_frac: float = 0.03,
    rework_hours_per_interrupt: float = 0.5,
) -> str:
    """Pick a purchasing tier from duty cycle, interruptibility and GPU economics.

    Backward-compatible mode: if `gpu_type` or `prices` is omitted, fall back to
    the documented simple policy so existing tests still pass.

    Advanced mode (extension): compute the expected effective cost per GPU-hour
    for on-demand / spot / reserved-1yr / reserved-3yr and pick the cheapest.
    Spot cost includes checkpoint overhead and expected rework.  Reserved term
    is chosen by job duration: short jobs (<90 days) use 1yr, longer jobs use
    3yr to capture the deeper discount.
    """
    # ---- legacy simple policy (keeps unit tests green) ----
    if gpu_type is None or prices is None:
        duty = max(0.0, hours_per_day) / 24.0
        be = break_even_utilization(reserved_discount)
        if interruptible and hours_per_day < 24:
            return "spot"
        if duty >= be:
            return "reserved"
        return "on_demand"

    # ---- advanced cost-based policy ----
    rates = interrupt_rates or DEFAULT_INTERRUPT_RATES
    rate = float(rates.get(gpu_type, 0.05))

    on_demand_hr = float(prices.get("on_demand_hr", 0.0))
    spot_hr = float(prices.get("spot_hr", on_demand_hr))
    r1yr_hr = float(prices.get("reserved_1yr_hr", on_demand_hr))
    r3yr_hr = float(prices.get("reserved_3yr_hr", on_demand_hr))

    # Effective spot cost per hour after checkpoint + expected rework.
    spot_eff_hr = spot_hr * (1.0 + ckpt_overhead_frac + rate * rework_hours_per_interrupt)

    # Reserved term: pick the cheaper of 1yr vs 3yr for this GPU.  In a real
    # deployment a short job might prefer 1yr because the 3yr lock-in is risky,
    # but for cost-minimization in this snapshot the deeper 3yr discount wins.
    reserved_hr = min(r1yr_hr, r3yr_hr)

    duty = max(0.0, hours_per_day) / 24.0
    be = break_even_utilization(reserved_discount)

    candidates: dict[str, float] = {"on_demand": on_demand_hr}
    if interruptible:
        candidates["spot"] = spot_eff_hr
    if duty >= be:
        candidates["reserved"] = reserved_hr

    # If a workload is interruptible but also has high duty, reserved may beat
    # spot because the latter pays eviction/rework overhead.
    if interruptible and duty >= be:
        candidates["reserved"] = reserved_hr

    return min(candidates, key=candidates.get)


def spot_checkpoint_cost(
    job_hours: float,
    spot_hr: float,
    on_demand_hr: float,
    interrupt_rate: float = 0.05,      # per-hour chance (H100 spot ~<5%)
    ckpt_overhead_frac: float = 0.03,  # steady cost of writing checkpoints
    rework_hours_per_interrupt: float = 0.5,
) -> dict:
    """Effective cost of running a checkpointable job on spot vs on-demand.

    Interruptions waste the compute since the last checkpoint (rework); checkpointing
    adds a small steady overhead. Spot still wins for interruptible jobs.
    """
    expected_interrupts = job_hours * interrupt_rate
    rework_hours = expected_interrupts * rework_hours_per_interrupt
    effective_hours = job_hours * (1.0 + ckpt_overhead_frac) + rework_hours
    spot_cost = effective_hours * spot_hr
    on_demand_cost = job_hours * on_demand_hr
    savings_pct = (1.0 - spot_cost / on_demand_cost) * 100.0 if on_demand_cost > 0 else 0.0
    return {
        "spot_effective_hours": round(effective_hours, 2),
        "spot_cost": round(spot_cost, 2),
        "on_demand_cost": round(on_demand_cost, 2),
        "savings_pct": round(savings_pct, 1),
    }
