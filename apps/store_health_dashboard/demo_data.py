"""Deterministic, schema-faithful demo dataset for offline/fallback preview.

Matches the exact column contracts of wh_<env> marts and facts:
mv_store_health, mv_current_issues, mv_downtime_interval, mv_incident_health,
fct_alert, mv_alert_trend_weekly, fct_work_order, and fct_case.
"""
from __future__ import annotations

import datetime as dt
import random
from typing import Any

from .queries import build_last_run_meta

BRANDS = [
    ("ALPHA FOODS", "ALPHA HOLDINGS"),
    ("ALPHA MARKET", "ALPHA HOLDINGS"),
    ("BETA FRESH", "BETA RETAIL GROUP"),
]
REGIONS = [
    ("Northeast", "North", "D-NE1"),
    ("Northeast", "Metro", "D-NE2"),
    ("Midwest", "Central", "D-MW1"),
    ("South", "Southeast", "D-SO1"),
    ("West", "Pacific", "D-WE1"),
]
TEAMS = [
    "Field Service",
    "Technical Service",
    "Customer Experience",
    "Field Service Provider (external)",
]
DOORS = [
    ("MAIN ENTRANCE", True, "MAIN_DOOR"),
    ("NORTH EXIT", True, "MAIN_DOOR"),
    ("PHARMACY EXIT", False, "OTHER"),
    ("GARDEN CENTER", False, "OTHER"),
    ("LOADING DOCK", False, "OTHER"),
]
RULES = [
    # (rule_id, alert_name, severity, customer_category, cause_type, color, reason, label, desc, action, system_type, priority)
    ("R01", "Protection Offline", "Critical", "Protection Offline", "Protection", "RED", "RED_CRITICAL",
     "Action required", "Protection is offline at a main door", "Dispatch field service to the main door", "Exit", "P1"),
    ("R03", "Device Offline", "Urgent", "Device Offline", "Hardware", "RED", "RED_CRITICAL",
     "Action required", "A critical alert is open at a main door", "Dispatch field service to the main door", "Exit", "P2"),
    ("R05", "Connectivity Offline", "Critical", "Connectivity Offline", "Network", "RED", "RED_CRITICAL",
     "Action required", "The system is down", "Escalate to support immediately", "Exit", "P1"),
    ("R06", "No A/C Power", "Urgent", "No A/C Power", "Power", "RED", "RED_CRITICAL",
     "Action required", "A priority 1 alert is open", "Escalate to support immediately", "Exit", "P1"),
    ("R13", "Device Disabled", "Store Action Needed", "Device Disabled", "Disabled", "RED", "RED_CRITICAL",
     "Action required", "A severe alert is open", "Escalate to support immediately", "Exit", "P1"),
    ("R02", "Protection Offline", "Critical", "Protection Offline", "Protection", "YELLOW", "YELLOW_DEGRADED",
     "Degraded", "Protection is offline at a secondary door", "Schedule a service visit", "Exit", "P2"),
    ("R07", "No A/C Power", "Urgent", "No A/C Power", "Power", "YELLOW", "YELLOW_DEGRADED",
     "Degraded", "A lower priority alert is open", "Review the alert", "Exit", "P3"),
    ("R10", "High Wheel Events", "Warning", "High Wheel Events", "Other", "YELLOW", "YELLOW_DEGRADED",
     "Degraded", "A maintenance alert is open", "Plan routine maintenance", "Containment", "P3"),
    ("R11", "No Video Events", "Warning", "No Video Events", "Other", "YELLOW", "YELLOW_DEGRADED",
     "Degraded", "A store activity alert is open", "Review store activity", "Exit", "P3"),
    (None, "Blocked Camera", "Warning", "Blocked Camera", "Other", "YELLOW", "YELLOW_UNCLASSIFIED",
     "Unclassified alert", "An open alert has no health rule", "Review the alert and add a health rule", "Exit", "P3"),
    ("R12", "Low Wheel Events", "Informational", "Low Wheel Events", "Other", "GREEN", "GREEN_INFO_ONLY",
     "Informational", "Only informational alerts are open", "No action needed", "Containment", "P4"),
]

TENANT_MAP = {"A": "ACC00001", "B": "ACC00005"}


def generate_demo_bundle(days: int = 30, tenant: str | None = None) -> dict[str, Any]:
    """Build a deterministic 41-store fleet snapshot + historical trends."""
    rng = random.Random(20261203)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    today = now.date()
    d_from = today - dt.timedelta(days=max(1, min(days, 365)))

    # 41 stores matching security-report distribution: 16 ACC00001, 8 ACC00005, 6 ACC00031, 11 internal/other
    tenant_assignments = (
        ["ACC00001"] * 16
        + ["ACC00005"] * 8
        + ["ACC00031"] * 6
        + ["ACC00008"] * 6
        + [None] * 5
    )

    store_health: list[dict[str, Any]] = []
    current_issues: list[dict[str, Any]] = []
    downtime_intervals: list[dict[str, Any]] = []
    work_orders: list[dict[str, Any]] = []
    loss_cases: list[dict[str, Any]] = []

    issue_seq = 1
    wo_seq = 1
    case_seq = 1

    for idx, t_id in enumerate(tenant_assignments, start=1):
        store_num = f"{100 + idx:03d}"
        store_id = f"S{store_num}"
        brand, parent = BRANDS[idx % len(BRANDS)]
        lvl1, lvl2, lvl3 = REGIONS[idx % len(REGIONS)]
        store_name = f"{brand.title()} #{store_num}"

        # Realistic mix: ~32% RED, ~34% YELLOW, ~34% GREEN
        bucket = rng.random()
        if bucket < 0.34:
            rule = rng.choice(RULES[:5])  # RED
        elif bucket < 0.68:
            rule = rng.choice(RULES[5:10])  # YELLOW
        elif bucket < 0.80:
            rule = RULES[10]  # GREEN_INFO_ONLY
        else:
            rule = None  # GREEN_NO_OPEN_ALERTS

        if rule is None:
            color = "GREEN"
            reason = "GREEN_NO_OPEN_ALERTS"
            label = "All clear"
            desc = "No open alerts"
            action = "No action needed"
            total_alerts = 0
            red_cnt = yellow_cnt = uncl_cnt = 0
            dur_mins = rng.randint(240, 14400)
            status_since = now - dt.timedelta(minutes=dur_mins)
            last_alert = now - dt.timedelta(days=rng.randint(2, 18))
            driving_id = driving_name = driving_sev = driving_cat = driving_door = driving_rule = next_step = team = None
            driving_main = None
        else:
            (rule_id, a_name, sev, cat, _cause, color, reason, label, desc, action, sys_type, prio) = rule
            door_name, is_main, _loc_cls = DOORS[0] if rule_id in ("R01", "R03") else rng.choice(DOORS)
            if rule_id == "R02":
                door_name, is_main, _loc_cls = rng.choice(DOORS[2:])
            red_cnt = rng.randint(1, 3) if color == "RED" else 0
            uncl_cnt = 1 if reason == "YELLOW_UNCLASSIFIED" else 0
            yellow_cnt = rng.randint(1, 2) if (color == "YELLOW" and not uncl_cnt) else (rng.randint(0, 2) if color == "RED" else 0)
            info_cnt = 1 if reason == "GREEN_INFO_ONLY" else 0
            total_alerts = red_cnt + yellow_cnt + uncl_cnt + info_cnt
            dur_mins = rng.randint(35, 4200) if color == "RED" else rng.randint(60, 5800)
            status_since = now - dt.timedelta(minutes=dur_mins)
            last_alert = status_since + dt.timedelta(minutes=rng.randint(0, min(30, dur_mins)))
            driving_id = f"INC-{store_num}-1" if color != "GREEN" else None
            driving_name = a_name if color != "GREEN" else None
            driving_sev = sev if color != "GREEN" else None
            driving_cat = cat if color != "GREEN" else None
            driving_door = door_name if color != "GREEN" else None
            driving_main = is_main if color != "GREEN" else None
            driving_rule = rule_id if color != "GREEN" else None
            next_step = action if color != "GREEN" else None
            team = rng.choice(TEAMS) if (color != "GREEN" and rng.random() > 0.12) else None

            # Populate mv_current_issues for open RED/YELLOW/INFO doors
            n_doors = 2 if (color == "RED" and rng.random() < 0.45) else (1 if color != "GREEN" else 0)
            for d_idx in range(n_doors):
                d_rule = rule if d_idx == 0 else rng.choice(RULES[5:9])
                d_door, d_main, _ = (door_name, is_main, None) if d_idx == 0 else rng.choice(DOORS[2:])
                opened_mins = dur_mins if d_idx == 0 else rng.randint(45, 2400)
                opened_at = now - dt.timedelta(minutes=opened_mins)
                current_issues.append({
                    "issue_id": f"{store_id}|{d_door}",
                    "tenant_id": t_id,
                    "open_alert_count": rng.randint(1, 3),
                    "primary_alert_id": f"INC-{store_num}-{d_idx + 1}",
                    "store_id": store_id,
                    "store_name": store_name,
                    "store_number": store_num,
                    "system_type": d_rule[10],
                    "main_door_indicator": d_main,
                    "installed_location_name": d_door,
                    "alert_name": d_rule[1],
                    "alert_description": d_rule[8],
                    "issue_type": d_rule[3],
                    "severity": d_rule[2],
                    "issue_color": d_rule[5],
                    "is_unclassified": d_rule[6] == "YELLOW_UNCLASSIFIED",
                    "owner_team": team if d_idx == 0 else rng.choice(TEAMS),
                    "next_step_action": d_rule[9],
                    "issue_opened_at": opened_at.isoformat(),
                    "age_minutes": opened_mins,
                    "brand": brand,
                    "country": "US",
                    "level_1": lvl1,
                    "level_2": lvl2,
                    "level_3": lvl3,
                })
                issue_seq += 1

        # 30-day downtime intervals
        iv_count = rng.randint(1, 5) if color == "RED" else rng.randint(0, 3)
        total_dt_min = 0
        longest_dt_min = 0
        for seq in range(1, iv_count + 1):
            is_ongoing = color == "RED" and seq == iv_count
            if is_ongoing:
                dt_start = status_since
                dt_end = now
                dt_mins = dur_mins
                causes = [rule[4]] if rule else ["Other"]
            else:
                dt_mins = rng.randint(25, 1800)
                end_offset_days = rng.uniform(0.5, 28.0)
                dt_end = now - dt.timedelta(days=end_offset_days)
                dt_start = dt_end - dt.timedelta(minutes=dt_mins)
                causes = rng.sample(["Protection", "Network", "Power", "Hardware", "Disabled"], k=rng.choice([1, 1, 2]))
            total_dt_min += dt_mins
            longest_dt_min = max(longest_dt_min, dt_mins)
            if dt_end.date() >= d_from:
                downtime_intervals.append({
                    "store_id": store_id,
                    "interval_seq": seq,
                    "tenant_id": t_id,
                    "store_name": store_name,
                    "downtime_start": dt_start.isoformat(),
                    "downtime_end": dt_end.isoformat(),
                    "is_ongoing": is_ongoing,
                    "downtime_minutes": dt_mins,
                    "incident_count": rng.randint(1, 3),
                    "downtime_cause_types": causes,
                    "brand": brand,
                    "level_1": lvl1,
                    "level_2": lvl2,
                    "level_3": lvl3,
                })

        total_dt_min = min(total_dt_min, 43200)
        uptime_pct = round(1.0 - total_dt_min / 43200.0, 6)

        store_health.append({
            "store_id": store_id,
            "tenant_id": t_id,
            "store_name": store_name,
            "status_color": color,
            "status_reason": reason,
            "status_label": label,
            "status_description": desc,
            "recommended_action": action,
            "status_since": status_since.isoformat(),
            "status_duration_minutes": dur_mins,
            "total_alert_count": total_alerts,
            "red_alert_count": red_cnt,
            "yellow_alert_count": yellow_cnt,
            "unclassified_alert_count": uncl_cnt,
            "last_alert_start": last_alert.isoformat(),
            "driving_incident_id": driving_id,
            "driving_alert_name": driving_name,
            "driving_severity": driving_sev,
            "driving_customer_category": driving_cat,
            "driving_installed_location_name": driving_door,
            "driving_main_door_indicator": driving_main,
            "driving_rule_id": driving_rule,
            "next_step_action": next_step,
            "owner_team": team,
            "total_downtime_minutes_30d": total_dt_min,
            "uptime_pct_30d": uptime_pct,
            "downtime_interval_count_30d": iv_count,
            "longest_downtime_minutes_30d": longest_dt_min,
            "snapshot_ts": now.isoformat(),
            "brand": brand,
            "ultimate_parent": parent,
            "country": "US",
            "level_1": lvl1,
            "level_2": lvl2,
            "level_3": lvl3,
        })

        # CRM Work orders for this store
        for _ in range(rng.randint(1, 3)):
            w_type = rng.choices(["REPAIR", "INSPECTION", "INSTALL", "REMOVAL"], weights=[55, 25, 15, 5])[0]
            w_status = rng.choices(["OPEN", "IN_PROGRESS", "CLOSED", "CANCELLED"], weights=[25, 20, 50, 5])[0]
            is_open_wo = w_status in ("OPEN", "IN_PROGRESS")
            open_dt = now - dt.timedelta(days=rng.randint(0, max(1, days - 1)), hours=rng.randint(0, 23))
            close_dt = None if is_open_wo else open_dt + dt.timedelta(hours=rng.randint(4, 96))
            age_h = round(((close_dt or now) - open_dt).total_seconds() / 3600.0, 1)
            work_orders.append({
                "work_order_id": f"WO-{wo_seq:05d}",
                "tenant_id": t_id,
                "store_id": store_id,
                "device_id": f"DEV-{store_num}-01",
                "work_type": w_type,
                "status": w_status,
                "opened_at": open_dt.isoformat(),
                "closed_at": close_dt.isoformat() if close_dt else None,
                "opened_date": open_dt.date().isoformat(),
                "is_open": is_open_wo,
                "age_hours": age_h,
            })
            wo_seq += 1

        # Loss prevention cases for this store
        for _ in range(rng.randint(0, 3)):
            c_status = rng.choices(["OPEN", "UNDER_REVIEW", "CLOSED"], weights=[22, 24, 54])[0]
            is_open_c = c_status != "CLOSED"
            c_open = now - dt.timedelta(days=rng.randint(0, max(1, days - 1)), hours=rng.randint(0, 23))
            c_close = None if is_open_c else c_open + dt.timedelta(days=rng.randint(1, 7))
            loss_amt = round(rng.uniform(48.0, 960.0), 2)
            items = rng.randint(1, 14)
            loss_cases.append({
                "case_id": f"CASE-{case_seq:05d}",
                "tenant_id": t_id,
                "store_id": store_id,
                "case_status": c_status,
                "opened_at": c_open.isoformat(),
                "closed_at": c_close.isoformat() if c_close else None,
                "case_date": c_open.date().isoformat(),
                "loss_amount": loss_amt,
                "items_count": items,
                "event_count": rng.randint(1, 4),
                "is_open": is_open_c,
            })
            case_seq += 1

    # Tenant isolation simulation if tenant param requested
    if tenant is not None:
        target_tid = TENANT_MAP.get(tenant)
        store_health = [r for r in store_health if r["tenant_id"] == target_tid]
        current_issues = [r for r in current_issues if r["tenant_id"] == target_tid]
        downtime_intervals = [r for r in downtime_intervals if r["tenant_id"] == target_tid]
        work_orders = [r for r in work_orders if r["tenant_id"] == target_tid]
        loss_cases = [r for r in loss_cases if r["tenant_id"] == target_tid]

    scale = max(0.2, len(store_health) / 41.0)

    # Incident cause breakdown matching mv_incident_health
    incident_causes: list[dict[str, Any]] = []
    cause_specs = [
        ("Protection", "RED", "MAIN_DOOR", "P1", True, True, 22, 310.0),
        ("Protection", "YELLOW", "OTHER", "P2", True, False, 14, 420.0),
        ("Network", "RED", "MAIN_DOOR", "P1", True, True, 16, 185.0),
        ("Power", "RED", "MAIN_DOOR", "P1", True, True, 12, 145.0),
        ("Power", "YELLOW", "OTHER", "P3", False, False, 24, 210.0),
        ("Hardware", "RED", "MAIN_DOOR", "P2", True, True, 19, 495.0),
        ("Disabled", "RED", "MAIN_DOOR", "P1", True, True, 9, 260.0),
        ("Other", "YELLOW", "OTHER", "P3", True, False, 31, 640.0),
        ("Other", "GREEN", "OTHER", "P4", False, False, 42, 95.0),
    ]
    for cause, col, loc, prio, is_op, dt_flag, cnt, avg_m in cause_specs:
        incident_causes.append({
            "downtime_cause_type": cause,
            "effective_color": col,
            "location_class": loc,
            "priority_name": prio,
            "is_open": is_op,
            "counts_as_downtime": dt_flag,
            "incident_count": max(1, int(round(cnt * scale))),
            "avg_duration_minutes": avg_m,
        })

    # Daily alert trend
    alert_trend_daily: list[dict[str, Any]] = []
    for offset in range(days + 1):
        d = d_from + dt.timedelta(days=offset)
        weekday_boost = 1.25 if d.weekday() in (4, 5) else 1.0
        base = rng.randint(18, 36)
        inc_cnt = max(2, int(round(base * weekday_boost * scale)))
        open_cnt = max(0, int(round(inc_cnt * (0.55 if offset >= days - 3 else 0.14))))
        alert_trend_daily.append({
            "alert_date": d.isoformat(),
            "incident_count": inc_cnt,
            "distinct_alert_count": max(1, int(round(inc_cnt * 0.78))),
            "open_count": open_cnt,
            "resolved_count": inc_cnt - open_cnt,
            "high_priority_count": max(1, int(round(inc_cnt * 0.44))),
        })

    # Weekly alert trend (mv_alert_trend_weekly)
    monday_this = today - dt.timedelta(days=today.weekday())
    alert_names = [
        ("Protection Offline", 38, 31),
        ("Device Offline", 29, 34),
        ("High Wheel Events", 44, 39),
        ("No A/C Power", 24, 19),
        ("Connectivity Offline", 19, 22),
        ("Device Disabled", 14, 10),
        ("No Video Events", 17, 18),
        ("Blocked Camera", 11, 8),
    ]
    alert_trend_weekly: list[dict[str, Any]] = []
    for w_idx in range(4):
        wk = monday_this - dt.timedelta(weeks=w_idx)
        for a_name, cur_base, prev_base in alert_names:
            c_val = max(1, int(round((cur_base + rng.randint(-4, 4)) * scale)))
            p_val = max(1, int(round((prev_base + rng.randint(-4, 4)) * scale)))
            alert_trend_weekly.append({
                "week_start": wk.isoformat(),
                "alert_name": a_name,
                "incident_count": c_val,
                "distinct_alert_count": max(1, int(round(c_val * 0.8))),
                "prev_week_incident_count": p_val,
                "week_over_week_change": c_val - p_val,
            })

    # Sort consistently with SQL queries
    color_rank = {"RED": 0, "YELLOW": 1, "GREEN": 2}
    store_health.sort(key=lambda r: (color_rank[r["status_color"]], r["uptime_pct_30d"], r["store_id"]))
    current_issues.sort(key=lambda r: (color_rank[r["issue_color"]], not bool(r["main_door_indicator"]), -r["age_minutes"]))
    downtime_intervals.sort(key=lambda r: (not r["is_ongoing"], -r["downtime_minutes"], r["downtime_start"]))

    # Simulated last micro-batch run warehouse ingestion metrics
    demo_inv = "demo-microbatch-001"
    run_loaded = now + dt.timedelta(seconds=42)
    run_src = now - dt.timedelta(seconds=18)
    run_published = now + dt.timedelta(seconds=68)
    feed_specs = [
        ("fct_wheel_event", "Wheel Events", "g2_datalake", "incremental", 1120, 4200, 18),
        ("fct_alert_history", "G2 Alert History", "g2", "incremental", 128, 6500, 14),
        ("fct_alert", "G2 Alerts", "g2", "incremental", 114, 2240, 14),
        ("fct_case", "LPOS Cases", "lpos", "incremental", 22, 250, 95),
        ("fct_work_order", "CRM Work Orders", "crm", "full_rebuild", len(work_orders), len(work_orders), 1800),
    ]
    last_run_ingestion: list[dict[str, Any]] = []
    for tbl, lbl, src_sys, mode_lbl, last_n, tot_n, lag_s in feed_specs:
        scaled_last = last_n if mode_lbl == "full_rebuild" else max(1, int(round(last_n * scale)))
        scaled_tot = max(scaled_last, int(round(tot_n * scale)) if mode_lbl != "full_rebuild" else tot_n)
        last_run_ingestion.append({
            "invocation_id": demo_inv,
            "snapshot_ts": now.isoformat(),
            "dbt_loaded_at": run_loaded.isoformat(),
            "source_updated_at": run_src.isoformat(),
            "table_name": tbl,
            "source_label": lbl,
            "source_system": src_sys,
            "load_mode": mode_lbl,
            "last_run_rows": scaled_last,
            "total_rows": scaled_tot,
            "last_loaded_at": run_loaded.isoformat(),
            "latest_source_at": (now - dt.timedelta(seconds=lag_s)).isoformat(),
        })

    recent_runs: list[dict[str, Any]] = []
    for idx in range(6):
        r_loaded = run_loaded - dt.timedelta(minutes=15 * idx)
        r_src = r_loaded - dt.timedelta(minutes=1 if idx == 0 else 28)
        a_n = max(1, int(round((114 if idx == 0 else rng.randint(24, 44)) * scale)))
        h_n = max(1, int(round((128 if idx == 0 else rng.randint(32, 54)) * scale)))
        w_n = max(1, int(round((1120 if idx == 0 else rng.randint(280, 650)) * scale)))
        c_n = max(1, int(round((22 if idx == 0 else rng.randint(6, 14)) * scale)))
        recent_runs.append({
            "invocation_id": demo_inv if idx == 0 else f"demo-microbatch-{idx + 1:03d}",
            "dbt_loaded_at": r_loaded.isoformat(),
            "source_updated_at": r_src.isoformat(),
            "alerts_rows": a_n,
            "history_rows": h_n,
            "wheel_rows": w_n,
            "case_rows": c_n,
            "total_rows": a_n + h_n + w_n + c_n,
        })

    sample_stores = store_health[: min(8, len(store_health))]
    last_run_events: list[dict[str, Any]] = []
    for idx, st in enumerate(sample_stores):
        ev_at = run_src - dt.timedelta(seconds=idx * 17)
        last_run_events.append({
            "source_system": "g2",
            "record_type": "Alert Incident",
            "record_id": f"INC-DEMO-{100 + idx}",
            "tenant_id": st["tenant_id"],
            "store_id": st["store_id"],
            "detail": f"{st['driving_alert_name'] or 'Low Wheel Events'} · In Review (P2)",
            "event_time": ev_at.isoformat(),
            "source_updated_at": ev_at.isoformat(),
            "dbt_loaded_at": run_loaded.isoformat(),
        })
        last_run_events.append({
            "source_system": "g2_datalake",
            "record_type": "Wheel Event",
            "record_id": f"WE-DEMO-{200 + idx}",
            "tenant_id": st["tenant_id"],
            "store_id": st["store_id"],
            "detail": f"{'EXIT_ATTEMPT' if idx % 3 == 0 else 'UNLOCK'} · W-{st['store_id']}-0{(idx % 5) + 1}",
            "event_time": (ev_at - dt.timedelta(seconds=5)).isoformat(),
            "source_updated_at": (ev_at - dt.timedelta(seconds=5)).isoformat(),
            "dbt_loaded_at": run_loaded.isoformat(),
        })
    for idx, c_row in enumerate(loss_cases[: min(4, len(loss_cases))]):
        c_at = run_src - dt.timedelta(minutes=2 + idx)
        last_run_events.append({
            "source_system": "lpos",
            "record_type": "LPOS Case",
            "record_id": c_row["case_id"],
            "tenant_id": c_row["tenant_id"],
            "store_id": c_row["store_id"],
            "detail": f"{c_row['case_status']} · CASE_UPDATED (${c_row['loss_amount']:.2f})",
            "event_time": c_at.isoformat(),
            "source_updated_at": c_at.isoformat(),
            "dbt_loaded_at": run_loaded.isoformat(),
        })
    last_run_events.sort(key=lambda r: r["source_updated_at"], reverse=True)
    last_run_meta = build_last_run_meta(
        last_run_ingestion,
        published_at=run_published.isoformat(),
        publish_run_id="demo-dbt-runner-run",
    )

    return {
        "mode": "demo",
        "project": "gks-datalake-poc2-dev",
        "dataset": "wh_dev (simulated snapshot)",
        "identity": f"Demo Tenant {tenant} ({TENANT_MAP[tenant]})" if tenant in TENANT_MAP else "Demo Internal Analyst (All 41 Stores)",
        "date_from": d_from.isoformat(),
        "date_to": today.isoformat(),
        "store_health": store_health,
        "current_issues": current_issues,
        "downtime_intervals": downtime_intervals,
        "incident_causes": incident_causes,
        "alert_trend_daily": alert_trend_daily,
        "alert_trend_weekly": alert_trend_weekly,
        "work_orders": work_orders,
        "loss_cases": loss_cases,
        "last_run_ingestion": last_run_ingestion,
        "recent_runs": recent_runs,
        "last_run_events": last_run_events,
        "last_run_meta": last_run_meta,
    }
