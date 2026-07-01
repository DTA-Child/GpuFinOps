"""M1 — Efficiency Audit: MFU/MBU, the GPU-Util lie, and idle waste (deck §5).

Run: python missions/m1_efficiency_audit.py
"""
from __future__ import annotations
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
from collections import defaultdict
from missions._common import load_csv, num, catalog_by_type
from finops import metrics


def run(verbose: bool = True) -> dict:
    tel = load_csv("gpu_telemetry.csv")
    cat = catalog_by_type()

    # per-row MFU/MBU/memory, then aggregate per GPU
    agg = defaultdict(lambda: {"util": [], "mfu": [], "mbu": [], "mem_gb": [], "type": None, "idle_hours": 0})
    for r in tel:
        gtype = r["gpu_type"]
        peak_fp16 = num(cat[gtype]["peak_tflops_fp16"])
        peak_bw = num(cat[gtype]["peak_bw_tbs"])
        mfu = metrics.compute_mfu(num(r["achieved_tflops"]), peak_fp16)
        mbu = metrics.compute_mbu(num(r["achieved_bw_tbs"]), peak_bw)
        a = agg[r["gpu_id"]]
        a["type"] = gtype
        a["util"].append(num(r["gpu_util_pct"]))
        a["mfu"].append(mfu)
        a["mbu"].append(mbu)
        a["mem_gb"].append(num(r["mem_used_gb"]))
        if num(r["gpu_util_pct"]) < 10:  # effectively idle this interval (1h)
            a["idle_hours"] += 1

    summary = []
    for gid, a in agg.items():
        summary.append({
            "gpu_id": gid, "gpu_type": a["type"],
            "gpu_util_pct": round(sum(a["util"]) / len(a["util"]), 1),
            "mfu": round(sum(a["mfu"]) / len(a["mfu"]), 3),
            "mbu": round(sum(a["mbu"]) / len(a["mbu"]), 3),
            "avg_mem_used_gb": round(sum(a["mem_gb"]) / len(a["mem_gb"]), 1),
            "achieved_bw_tbs": round((sum(a["mbu"]) / len(a["mbu"])) * num(cat[a["type"]]["peak_bw_tbs"]), 3),
            "idle_hours": a["idle_hours"],
        })

    lies = metrics.flag_util_lies(summary)
    idle_waste = 0.0
    for s in summary:
        on_demand = num(catalog_by_type()[s["gpu_type"]]["on_demand_hr"])
        idle_waste += metrics.idle_waste_usd(s["idle_hours"], on_demand)

    # ---- MBU-aware right-size candidates (extension 2) ----
    # Treat low-MBU GPUs as memory-bound.  Find a cheaper GPU that still has
    # enough HBM bandwidth and capacity to carry the observed workload.
    MEMORY_BOUND_MBU_THRESHOLD = 0.35
    BW_SAFETY_FACTOR = 1.10
    MEM_SAFETY_FACTOR = 1.10
    rightsize_candidates = []
    for s in summary:
        if s["mbu"] >= MEMORY_BOUND_MBU_THRESHOLD:
            continue
        if s["idle_hours"] > 0:
            continue  # idle GPUs are handled by the "Kill idle" lever
        cur_type = s["gpu_type"]
        cur = cat[cur_type]
        cur_price = num(cur["on_demand_hr"])
        needed_bw = s["achieved_bw_tbs"] * BW_SAFETY_FACTOR
        needed_mem = s["avg_mem_used_gb"] * MEM_SAFETY_FACTOR
        best_target = None
        best_price = cur_price
        for t_type, t in cat.items():
            if t_type == cur_type:
                continue
            t_price = num(t["on_demand_hr"])
            if t_price >= best_price:
                continue
            if num(t["peak_bw_tbs"]) < needed_bw:
                continue
            if num(t["hbm_gb"]) < needed_mem:
                continue
            best_target = t_type
            best_price = t_price
        if best_target:
            rightsize_candidates.append({
                "gpu_id": s["gpu_id"],
                "current": cur_type,
                "target": best_target,
                "monthly_savings": round((cur_price - best_price) * 24 * 30, 2),
                "mbu": s["mbu"],
                "achieved_bw_tbs": s["achieved_bw_tbs"],
                "avg_mem_used_gb": s["avg_mem_used_gb"],
            })

    if verbose:
        print("== M1 Efficiency Audit ==")
        print(f"{'GPU':14}{'type':7}{'util%':>7}{'MFU':>7}{'MBU':>7}{'idle_h':>8}")
        for s in sorted(summary, key=lambda x: x["mfu"]):
            print(f"{s['gpu_id']:14}{s['gpu_type']:7}{s['gpu_util_pct']:>7}{s['mfu']:>7}{s['mbu']:>7}{s['idle_hours']:>8}")
        print(f"\nGPU-Util LIES (util>=90% but MFU<30%): {[l['gpu_id'] for l in lies]}")
        print(f"Idle waste (1 day): ${idle_waste:,.2f}  ->  ${idle_waste*30:,.0f}/month")
        if rightsize_candidates:
            print("\nMBU-aware right-size candidates:")
            for c in rightsize_candidates:
                print(f"  {c['gpu_id']} {c['current']}->{c['target']}: save ${c['monthly_savings']:.0f}/mo "
                      f"(MBU={c['mbu']}, mem={c['avg_mem_used_gb']}GB, bw={c['achieved_bw_tbs']}TB/s)")

    return {
        "summary": summary,
        "lies": lies,
        "idle_waste_daily": round(idle_waste, 2),
        "rightsize_candidates": rightsize_candidates,
    }


if __name__ == "__main__":
    run()
