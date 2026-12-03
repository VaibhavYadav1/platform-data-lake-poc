"""Parameterized BigQuery query catalog and runner for Store Health Dashboard.

All table references target `<project>.wh_<env>` validated from config.yaml.
Every user/filter value is passed strictly via BigQuery query parameters.
All partitioned fact tables enforce mandatory partition date filters.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
SCOPES = ["https://www.googleapis.com/auth/bigquery"]
PROJECT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
SA_EMAIL_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]@[a-z0-9-]+\.iam\.gserviceaccount\.com$")


class DashboardConfigError(Exception):
    """Raised when config.yaml or query parameters are invalid."""


@dataclass(frozen=True)
class DashboardConfig:
    project: str
    env: str
    maximum_bytes_billed: int
    default_days: int
    tenants: dict[str, str]
    layer: str = "wh"

    @property
    def wh_dataset(self) -> str:
        if self.layer not in ("wh", "build"):
            raise DashboardConfigError(f"Invalid dataset layer: {self.layer!r}")
        return f"{self.project}.{self.layer}_{self.env}"


def load_config(path: Path = HERE / "config.yaml") -> DashboardConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    cfg = DashboardConfig(
        project=str(raw["project"]),
        env=str(raw["environment"]),
        maximum_bytes_billed=int(raw.get("maximum_bytes_billed", 1_000_000_000)),
        default_days=int(raw.get("default_days", 30)),
        tenants=dict(raw.get("tenants") or {}),
    )
    if not PROJECT_ID_RE.match(cfg.project):
        raise DashboardConfigError(f"Invalid project id: {cfg.project!r}")
    if cfg.env not in ("dev", "int"):
        raise DashboardConfigError(f"Environment must be dev or int, not {cfg.env!r}")
    for key, email in cfg.tenants.items():
        if not SA_EMAIL_RE.match(email):
            raise DashboardConfigError(f"Invalid tenant service account email for {key!r}: {email!r}")
    return cfg


# Parameterized query catalog. `{wh}` is strictly `<project>.wh_<env>`.
CATALOG: dict[str, tuple[str, tuple[str, ...]]] = {
    "store_health": (
        """
        SELECT
          store_id,
          tenant_id,
          store_name,
          status_color,
          status_reason,
          status_label,
          status_description,
          recommended_action,
          status_since,
          status_duration_minutes,
          total_alert_count,
          red_alert_count,
          yellow_alert_count,
          unclassified_alert_count,
          last_alert_start,
          driving_incident_id,
          driving_alert_name,
          driving_severity,
          driving_customer_category,
          driving_installed_location_name,
          driving_main_door_indicator,
          driving_rule_id,
          next_step_action,
          owner_team,
          total_downtime_minutes_30d,
          uptime_pct_30d,
          downtime_interval_count_30d,
          longest_downtime_minutes_30d,
          snapshot_ts,
          brand,
          ultimate_parent,
          country,
          level_1,
          level_2,
          level_3
        FROM `{wh}.mv_store_health`
        ORDER BY
          CASE status_color WHEN 'RED' THEN 1 WHEN 'YELLOW' THEN 2 ELSE 3 END,
          uptime_pct_30d ASC,
          store_id ASC
        """,
        (),
    ),
    "current_issues": (
        """
        SELECT
          issue_id,
          tenant_id,
          ARRAY_LENGTH(alert_ids) AS open_alert_count,
          primary_alert_id,
          store_id,
          store_name,
          store_number,
          system_type,
          main_door_indicator,
          installed_location_name,
          alert_name,
          alert_description,
          issue_type,
          severity,
          issue_color,
          is_unclassified,
          owner_team,
          next_step_action,
          issue_opened_at,
          TIMESTAMP_DIFF(snapshot_ts, issue_opened_at, MINUTE) AS age_minutes,
          brand,
          country,
          level_1,
          level_2,
          level_3
        FROM `{wh}.mv_current_issues`
        ORDER BY
          CASE issue_color WHEN 'RED' THEN 1 WHEN 'YELLOW' THEN 2 ELSE 3 END,
          COALESCE(main_door_indicator, FALSE) DESC,
          issue_opened_at ASC
        LIMIT 500
        """,
        (),
    ),
    "downtime_intervals": (
        """
        SELECT
          store_id,
          interval_seq,
          tenant_id,
          store_name,
          downtime_start,
          downtime_end,
          is_ongoing,
          downtime_minutes,
          incident_count,
          downtime_cause_types,
          brand,
          level_1,
          level_2,
          level_3
        FROM `{wh}.mv_downtime_interval`
        WHERE downtime_end >= TIMESTAMP(@date_from)
        ORDER BY is_ongoing DESC, downtime_minutes DESC, downtime_start DESC
        LIMIT 300
        """,
        ("date_from",),
    ),
    "incident_causes": (
        """
        SELECT
          downtime_cause_type,
          effective_color,
          location_class,
          priority_name,
          is_open,
          counts_as_downtime,
          COUNT(*) AS incident_count,
          ROUND(AVG(TIMESTAMP_DIFF(COALESCE(resolved_time, snapshot_ts), alert_time, MINUTE)), 1) AS avg_duration_minutes
        FROM `{wh}.mv_incident_health`
        WHERE DATE(alert_time) BETWEEN @date_from AND @date_to
        GROUP BY
          downtime_cause_type,
          effective_color,
          location_class,
          priority_name,
          is_open,
          counts_as_downtime
        """,
        ("date_from", "date_to"),
    ),
    "alert_trend_daily": (
        """
        SELECT
          alert_date,
          COUNT(*) AS incident_count,
          COUNT(DISTINCT alert_id) AS distinct_alert_count,
          COUNTIF(is_open) AS open_count,
          COUNTIF(NOT is_open) AS resolved_count,
          COUNTIF(priority_name IN ('P1', 'P2')) AS high_priority_count
        FROM `{wh}.fct_alert`
        WHERE alert_date BETWEEN @date_from AND @date_to
          AND NOT is_deleted
        GROUP BY alert_date
        ORDER BY alert_date ASC
        """,
        ("date_from", "date_to"),
    ),
    "alert_trend_weekly": (
        """
        SELECT
          week_start,
          alert_name,
          SUM(incident_count) AS incident_count,
          SUM(distinct_alert_count) AS distinct_alert_count,
          SUM(COALESCE(prev_week_incident_count, 0)) AS prev_week_incident_count,
          SUM(COALESCE(week_over_week_change, 0)) AS week_over_week_change
        FROM `{wh}.mv_alert_trend_weekly`
        WHERE week_start BETWEEN @week_from AND @date_to
        GROUP BY week_start, alert_name
        ORDER BY week_start DESC, incident_count DESC
        LIMIT 200
        """,
        ("week_from", "date_to"),
    ),
    "work_orders": (
        """
        SELECT
          work_order_id,
          tenant_id,
          store_id,
          device_id,
          work_type,
          status,
          opened_at,
          closed_at,
          opened_date,
          is_open,
          ROUND(TIMESTAMP_DIFF(COALESCE(closed_at, CURRENT_TIMESTAMP()), opened_at, MINUTE) / 60.0, 1) AS age_hours
        FROM `{wh}.fct_work_order`
        WHERE opened_date BETWEEN @date_from AND @date_to
        ORDER BY is_open DESC, opened_at DESC
        LIMIT 300
        """,
        ("date_from", "date_to"),
    ),
    "loss_cases": (
        """
        SELECT
          case_id,
          tenant_id,
          store_id,
          case_status,
          opened_at,
          closed_at,
          case_date,
          COALESCE(loss_amount, 0.0) AS loss_amount,
          COALESCE(items_count, 0) AS items_count,
          event_count,
          is_open
        FROM `{wh}.fct_case`
        WHERE case_date BETWEEN @date_from AND @date_to
        ORDER BY is_open DESC, loss_amount DESC, opened_at DESC
        LIMIT 300
        """,
        ("date_from", "date_to"),
    ),
    "last_run_ingestion": (
        """
        WITH latest_run AS (
          SELECT
            ANY_VALUE(_dbt_invocation_id) AS invocation_id,
            MAX(snapshot_ts) AS snapshot_ts,
            MAX(_dbt_loaded_at) AS dbt_loaded_at,
            MAX(_source_updated_at) AS source_updated_at
          FROM `{wh}.mv_store_health`
        ),
        feeds AS (
          SELECT
            'fct_alert' AS table_name,
            'G2 Alerts' AS source_label,
            'g2' AS source_system,
            'incremental' AS load_mode,
            COUNTIF(f._dbt_invocation_id = lr.invocation_id) AS last_run_rows,
            COUNT(*) AS total_rows,
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._dbt_loaded_at, NULL)) AS last_loaded_at,
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._source_updated_at, NULL)) AS latest_source_at
          FROM `{wh}.fct_alert` f
          CROSS JOIN latest_run lr
          WHERE f.alert_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          UNION ALL
          SELECT
            'fct_alert_history',
            'G2 Alert History',
            'g2',
            'incremental',
            COUNTIF(f._dbt_invocation_id = lr.invocation_id),
            COUNT(*),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._dbt_loaded_at, NULL)),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._source_updated_at, NULL))
          FROM `{wh}.fct_alert_history` f
          CROSS JOIN latest_run lr
          WHERE f.event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          UNION ALL
          SELECT
            'fct_wheel_event',
            'Wheel Events',
            'g2_datalake',
            'incremental',
            COUNTIF(f._dbt_invocation_id = lr.invocation_id),
            COUNT(*),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._dbt_loaded_at, NULL)),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._source_updated_at, NULL))
          FROM `{wh}.fct_wheel_event` f
          CROSS JOIN latest_run lr
          WHERE f.event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          UNION ALL
          SELECT
            'fct_case',
            'LPOS Cases',
            'lpos',
            'incremental',
            COUNTIF(f._dbt_invocation_id = lr.invocation_id),
            COUNT(*),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._dbt_loaded_at, NULL)),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._source_updated_at, NULL))
          FROM `{wh}.fct_case` f
          CROSS JOIN latest_run lr
          WHERE f.case_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          UNION ALL
          SELECT
            'fct_work_order',
            'CRM Work Orders',
            'crm',
            'full_rebuild',
            COUNTIF(f._dbt_invocation_id = lr.invocation_id),
            COUNT(*),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._dbt_loaded_at, NULL)),
            MAX(IF(f._dbt_invocation_id = lr.invocation_id, f._source_updated_at, NULL))
          FROM `{wh}.fct_work_order` f
          CROSS JOIN latest_run lr
          WHERE f.opened_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
        )
        SELECT
          lr.invocation_id,
          lr.snapshot_ts,
          lr.dbt_loaded_at,
          lr.source_updated_at,
          feeds.*
        FROM feeds
        CROSS JOIN latest_run lr
        ORDER BY CASE feeds.load_mode WHEN 'incremental' THEN 0 ELSE 1 END, feeds.last_run_rows DESC
        """,
        ("date_to",),
    ),
    "recent_runs": (
        """
        WITH by_inv AS (
          SELECT
            _dbt_invocation_id AS invocation_id,
            'fct_alert' AS tbl,
            COUNT(*) AS n,
            MAX(_dbt_loaded_at) AS loaded_at,
            MAX(_source_updated_at) AS src_at
          FROM `{wh}.fct_alert`
          WHERE alert_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          GROUP BY 1
          UNION ALL
          SELECT
            _dbt_invocation_id,
            'fct_alert_history',
            COUNT(*),
            MAX(_dbt_loaded_at),
            MAX(_source_updated_at)
          FROM `{wh}.fct_alert_history`
          WHERE event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          GROUP BY 1
          UNION ALL
          SELECT
            _dbt_invocation_id,
            'fct_wheel_event',
            COUNT(*),
            MAX(_dbt_loaded_at),
            MAX(_source_updated_at)
          FROM `{wh}.fct_wheel_event`
          WHERE event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          GROUP BY 1
          UNION ALL
          SELECT
            _dbt_invocation_id,
            'fct_case',
            COUNT(*),
            MAX(_dbt_loaded_at),
            MAX(_source_updated_at)
          FROM `{wh}.fct_case`
          WHERE case_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
          GROUP BY 1
        )
        SELECT
          invocation_id,
          MAX(loaded_at) AS dbt_loaded_at,
          MAX(src_at) AS source_updated_at,
          SUM(IF(tbl = 'fct_alert', n, 0)) AS alerts_rows,
          SUM(IF(tbl = 'fct_alert_history', n, 0)) AS history_rows,
          SUM(IF(tbl = 'fct_wheel_event', n, 0)) AS wheel_rows,
          SUM(IF(tbl = 'fct_case', n, 0)) AS case_rows,
          SUM(n) AS total_rows
        FROM by_inv
        WHERE invocation_id IS NOT NULL
        GROUP BY invocation_id
        ORDER BY dbt_loaded_at DESC
        LIMIT 8
        """,
        ("date_to",),
    ),
    "last_run_events": (
        """
        WITH latest_run AS (
          SELECT ANY_VALUE(_dbt_invocation_id) AS invocation_id
          FROM `{wh}.mv_store_health`
        ),
        alerts AS (
          SELECT
            'g2' AS source_system,
            'Alert Incident' AS record_type,
            a.incident_id AS record_id,
            a.tenant_id,
            a.store_id,
            CONCAT(COALESCE(a.alert_name, a.alert_type_id), ' · ', COALESCE(a.status_name, ''), ' (', COALESCE(a.priority_name, ''), ')') AS detail,
            a.alert_time AS event_time,
            a._source_updated_at AS source_updated_at,
            a._dbt_loaded_at AS dbt_loaded_at
          FROM `{wh}.fct_alert` a
          CROSS JOIN latest_run lr
          WHERE a.alert_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
            AND a._dbt_invocation_id = lr.invocation_id
          ORDER BY a._source_updated_at DESC
          LIMIT 15
        ),
        history AS (
          SELECT
            'g2' AS source_system,
            'Alert History' AS record_type,
            h.history_id AS record_id,
            h.tenant_id,
            h.store_id,
            CONCAT(COALESCE(h.incident_id, ''), ' · ', COALESCE(h.change, h.change_type, '')) AS detail,
            h.event_time AS event_time,
            h._source_updated_at AS source_updated_at,
            h._dbt_loaded_at AS dbt_loaded_at
          FROM `{wh}.fct_alert_history` h
          CROSS JOIN latest_run lr
          WHERE h.event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
            AND h._dbt_invocation_id = lr.invocation_id
          ORDER BY h._source_updated_at DESC
          LIMIT 15
        ),
        wheels AS (
          SELECT
            'g2_datalake' AS source_system,
            'Wheel Event' AS record_type,
            w.event_id AS record_id,
            w.tenant_id,
            w.store_id,
            CONCAT(COALESCE(w.event_type, ''), ' · ', COALESCE(w.wheel_id, '')) AS detail,
            w.event_ts AS event_time,
            w._source_updated_at AS source_updated_at,
            w._dbt_loaded_at AS dbt_loaded_at
          FROM `{wh}.fct_wheel_event` w
          CROSS JOIN latest_run lr
          WHERE w.event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
            AND w._dbt_invocation_id = lr.invocation_id
          ORDER BY w._source_updated_at DESC
          LIMIT 15
        ),
        cases AS (
          SELECT
            'lpos' AS source_system,
            'LPOS Case' AS record_type,
            cs.case_id AS record_id,
            cs.tenant_id,
            cs.store_id,
            CONCAT(COALESCE(cs.case_status, ''), ' · ', COALESCE(cs.last_event_type, ''), ' ($', CAST(ROUND(COALESCE(cs.loss_amount, 0), 2) AS STRING), ')') AS detail,
            cs.opened_at AS event_time,
            cs._source_updated_at AS source_updated_at,
            cs._dbt_loaded_at AS dbt_loaded_at
          FROM `{wh}.fct_case` cs
          CROSS JOIN latest_run lr
          WHERE cs.case_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)
            AND cs._dbt_invocation_id = lr.invocation_id
          ORDER BY cs._source_updated_at DESC
          LIMIT 15
        )
        SELECT * FROM alerts
        UNION ALL SELECT * FROM history
        UNION ALL SELECT * FROM wheels
        UNION ALL SELECT * FROM cases
        ORDER BY source_updated_at DESC
        """,
        ("date_to",),
    ),
}


def build_query(
    cfg: DashboardConfig,
    name: str,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> tuple[str, list[tuple[str, str, Any]]]:
    """Return (sql, typed_params) for a catalog query."""
    if name not in CATALOG:
        raise DashboardConfigError(f"Unknown query {name!r}; valid: {sorted(CATALOG)}")
    template, needs = CATALOG[name]
    sql = template.format(wh=cfg.wh_dataset).strip()
    today = dt.date.today()
    d_to = date_to or today
    d_from = date_from or (d_to - dt.timedelta(days=cfg.default_days))
    w_from = d_from - dt.timedelta(days=14)

    params: list[tuple[str, str, Any]] = []
    if "date_from" in needs:
        params.append(("date_from", "DATE", d_from))
    if "week_from" in needs:
        params.append(("week_from", "DATE", w_from))
    if "date_to" in needs:
        params.append(("date_to", "DATE", d_to))
    return sql, params


def get_credentials(tenant: str | None = None, cfg: DashboardConfig | None = None):
    """Return ADC credentials or impersonated tenant service account credentials."""
    import google.auth
    from google.auth import impersonated_credentials

    source, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if tenant is None:
        return source
    if cfg is None or tenant not in cfg.tenants:
        raise DashboardConfigError(f"Unknown tenant {tenant!r}")
    return impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=cfg.tenants[tenant],
        target_scopes=SCOPES,
        lifetime=300,
    )


def execute_query(
    cfg: DashboardConfig,
    credentials: Any,
    sql: str,
    params: list[tuple[str, str, Any]],
) -> list[dict[str, Any]]:
    from google.cloud import bigquery

    client = bigquery.Client(project=cfg.project, credentials=credentials)
    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter(n, t, v) for n, t, v in params],
        maximum_bytes_billed=cfg.maximum_bytes_billed,
    )
    job = client.query(sql, job_config=job_config)
    return [_serialize_row(dict(r)) for r in job.result()]


def _serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, (dt.datetime, dt.date)):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def build_last_run_meta(
    ingestion_rows: list[dict[str, Any]],
    published_at: str | None = None,
    publish_run_id: str | None = None,
) -> dict[str, Any]:
    """Summarize last-run timestamps and row counts from last_run_ingestion rows."""
    first = ingestion_rows[0] if ingestion_rows else {}
    inc_rows = sum(int(r.get("last_run_rows") or 0) for r in ingestion_rows if r.get("load_mode") == "incremental")
    tot_rows = sum(int(r.get("last_run_rows") or 0) for r in ingestion_rows)
    return {
        "invocation_id": first.get("invocation_id"),
        "snapshot_ts": first.get("snapshot_ts"),
        "dbt_loaded_at": first.get("dbt_loaded_at"),
        "source_updated_at": first.get("source_updated_at"),
        "published_at": published_at,
        "publish_run_id": publish_run_id,
        "incremental_rows": inc_rows,
        "total_rows_touched": tot_rows,
    }


def _fetch_publish_metadata(
    cfg: DashboardConfig,
    credentials: Any,
    invocation_id: str | None,
) -> tuple[str | None, str | None]:
    """Best-effort lookup of publish_log timestamp/run_id for internal wh viewers."""
    if not invocation_id or cfg.layer != "wh":
        return None, None
    sql = (
        f"SELECT run_id, published_at FROM `{cfg.project}.ops_{cfg.env}.publish_log` "
        "WHERE invocation_id = @inv ORDER BY published_at DESC LIMIT 1"
    )
    try:
        rows = execute_query(cfg, credentials, sql, [("inv", "STRING", invocation_id)])
        if rows:
            return rows[0].get("published_at"), rows[0].get("run_id")
    except Exception:  # noqa: BLE001
        pass
    return None, None


def fetch_live_bundle(
    cfg: DashboardConfig,
    days: int = 30,
    tenant: str | None = None,
) -> dict[str, Any]:
    """Fetch all dashboard datasets from BigQuery wh_<env>."""
    creds = get_credentials(tenant=tenant, cfg=cfg)
    d_to = dt.date.today()
    d_from = d_to - dt.timedelta(days=max(1, min(days, 365)))
    bundle: dict[str, Any] = {
        "mode": "live",
        "project": cfg.project,
        "dataset": f"{cfg.layer}_{cfg.env}",
        "identity": cfg.tenants[tenant] if tenant else "ADC (Internal / Viewer)",
        "date_from": d_from.isoformat(),
        "date_to": d_to.isoformat(),
    }
    for name in CATALOG:
        sql, params = build_query(cfg, name, date_from=d_from, date_to=d_to)
        bundle[name] = execute_query(cfg, creds, sql, params)

    inv_id = (bundle.get("last_run_ingestion") or [{}])[0].get("invocation_id")
    pub_at, pub_run = (None, None)
    if tenant is None:
        pub_at, pub_run = _fetch_publish_metadata(cfg, creds, inv_id)
    bundle["last_run_meta"] = build_last_run_meta(
        bundle.get("last_run_ingestion") or [],
        published_at=pub_at,
        publish_run_id=pub_run,
    )
    return bundle
