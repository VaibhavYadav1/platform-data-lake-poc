#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cloud Run Job Cost Estimator

Estimates monthly costs for Cloud Run jobs using the Google Cloud Billing Catalog API.
"""

import argparse
import json
import sys
import os
from pathlib import Path
from typing import List, Dict

import yaml
from tabulate import tabulate

from billing_catalog import get_pricing
from terraform_values import (read_terraform_jobs, find_job, read_variable, read_scheduler_cron,
                              cron_runs_per_hour, active_window)
from usage_estimator import CostEstimator, JobConfig, CostBreakdown, format_cost, format_number

# Set UTF-8 encoding for stdout on Windows
if sys.platform == 'win32':
    import codecs
    if sys.stdout.encoding != 'utf-8':
        sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')


OVERRIDABLE = {
    'cpu': float, 'memory_gib': float, 'avg_duration_seconds': float,
    'runs_per_hour': float, 'hours_per_day': float, 'days_per_week': float,
    'weeks_per_month': float, 'runs_per_month': float,
}


def parse_overrides(items: List[str]) -> Dict[str, Dict[str, float]]:
    """['poc-dbt-runner-dev.cpu=4', ...] -> {'poc-dbt-runner-dev': {'cpu': 4.0}}"""
    result: Dict[str, Dict[str, float]] = {}
    for item in items or []:
        try:
            target, value = item.split('=', 1)
            job, field = target.rsplit('.', 1)
            if field not in OVERRIDABLE:
                raise ValueError(f"field must be one of: {', '.join(sorted(OVERRIDABLE))}")
            result.setdefault(job, {})[field] = OVERRIDABLE[field](value)
        except ValueError as e:
            print(f"Error: bad --set '{item}' (use JOB.FIELD=VALUE): {e}", file=sys.stderr)
            sys.exit(1)
    return result


TERRAFORM_FIELDS = ('cpu', 'memory_gib', 'timeout_seconds')


def _required_var(tf_paths: List[Path], name: str) -> str:
    value = read_variable(tf_paths, name)
    if value is None:
        raise ValueError(f"Terraform variable '{name}' not found in terraform_files")
    return value


def load_job_configs(config_path: Path, overrides: Dict[str, Dict[str, float]] = None,
                     use_terraform: bool = True) -> List[JobConfig]:
    """Load job configurations from YAML, fill cpu/memory/timeout from Terraform, apply --set overrides,
    derive runs per month. Precedence: --set > Terraform > YAML."""
    overrides = overrides or {}
    try:
        with open(config_path, 'r') as f:
            data = yaml.safe_load(f)

        if 'jobs' not in data:
            raise ValueError("Configuration file must contain 'jobs' key")

        tf_jobs, tf_paths, window = [], [], {}
        if use_terraform and data.get('terraform_files'):
            tf_paths = [(Path(config_path).resolve().parent / p) for p in data['terraform_files']]
            missing = [str(p) for p in tf_paths if not p.is_file()]
            if missing:
                raise ValueError(f"terraform_files not found: {', '.join(missing)}")
            tf_jobs = read_terraform_jobs([p for p in tf_paths if p.suffix == '.tf'])
            win = data.get('active_window')
            if win:
                window = active_window(_required_var(tf_paths, win['off_variable']),
                                       _required_var(tf_paths, win['on_variable']))

        unknown = set(overrides) - {j['name'] for j in data['jobs']}
        if unknown:
            raise ValueError(f"--set names jobs that are not in the config: {', '.join(sorted(unknown))}")

        jobs = []
        for job_data in data['jobs']:
            tf = find_job(tf_jobs, job_data['name'])
            if tf:
                job_data = {**job_data, **{k: tf[k] for k in TERRAFORM_FIELDS if k in tf}}
            elif tf_jobs:
                print(f"[NOTE] {job_data['name']}: not found in terraform_files; using YAML values "
                      f"for {', '.join(TERRAFORM_FIELDS)}", file=sys.stderr)
            if tf_paths:
                job_data.update(window)
                cron = None
                if 'schedule_variable' in job_data:
                    cron = _required_var(tf_paths, job_data['schedule_variable'])
                elif 'scheduler_job' in job_data:
                    cron = read_scheduler_cron(tf_paths, job_data['scheduler_job'])
                    if cron is None:
                        raise ValueError(f"scheduler job '{job_data['scheduler_job']}' not found in terraform_files")
                if cron:
                    job_data['runs_per_hour'] = cron_runs_per_hour(cron)
            job_data = {**job_data, **overrides.get(job_data['name'], {})}

            per_hour = float(job_data.get('runs_per_hour', 0))
            hours = float(job_data.get('hours_per_day', 0))
            days = float(job_data.get('days_per_week', 0))
            weeks = float(job_data.get('weeks_per_month', 0))
            if 'runs_per_month' in job_data:
                runs_per_month = int(round(float(job_data['runs_per_month'])))
            else:
                runs_per_month = int(round(per_hour * hours * days * weeks))

            jobs.append(JobConfig(
                name=job_data['name'],
                description=job_data.get('description', ''),
                cpu=float(job_data['cpu']),
                memory_gib=float(job_data['memory_gib']),
                timeout_seconds=int(job_data['timeout_seconds']),
                avg_duration_seconds=float(job_data['avg_duration_seconds']),
                runs_per_month=runs_per_month,
                notes=job_data.get('notes', ''),
                runs_per_hour=per_hour, hours_per_day=hours,
                days_per_week=days, weeks_per_month=weeks,
            ))

        return jobs

    except FileNotFoundError:
        print(f"Error: Configuration file not found: {config_path}", file=sys.stderr)
        sys.exit(1)
    except (yaml.YAMLError, KeyError, ValueError) as e:
        print(f"Error parsing configuration file: {e}", file=sys.stderr)
        sys.exit(1)


def apply_live_durations(jobs: List[JobConfig], overrides: Dict[str, Dict[str, float]],
                         project: str, region: str, last_n: int) -> None:
    """Replace each job's average duration with the mean of its last `last_n` executions."""
    from executions import recent_durations
    for job in jobs:
        if 'avg_duration_seconds' in overrides.get(job.name, {}):
            job.duration_source = 'override'
            continue
        try:
            durations = recent_durations(project, region, job.name, last_n)
        except Exception as e:
            print(f"[WARNING] {job.name}: could not read executions ({e}); using config duration",
                  file=sys.stderr)
            continue
        if durations:
            job.avg_duration_seconds = sum(durations) / len(durations)
            job.duration_source = f"executions:{len(durations)}"
        else:
            print(f"[WARNING] {job.name}: no finished executions found; using config duration "
                  f"({job.avg_duration_seconds:g}s)", file=sys.stderr)


def format_table_output(jobs: List[JobConfig], breakdowns: List[CostBreakdown], 
                       pricing: Dict[str, float]) -> str:
    """Format output as a readable table."""
    output = []
    
    # Header
    output.append("=" * 80)
    output.append("Cloud Run Job Cost Estimate")
    output.append("=" * 80)
    output.append("")
    
    # Pricing information
    output.append(f"Region: us-central1")
    output.append(f"Currency: {pricing.get('currency', 'USD')}")
    
    pricing_source = pricing.get('source', 'unknown')
    if pricing_source == 'api':
        output.append(f"Pricing Source: Google Cloud Billing Catalog API (live)")
    elif pricing_source == 'fallback':
        output.append(f"Pricing Source: Fallback (approximate 2024 list prices)")
        output.append(f"[WARNING] Enable Billing Catalog API for live pricing")
    
    output.append("")
    output.append("Current Pricing:")
    output.append(f"  CPU:      ${pricing['cpu_per_vcpu_second']:.8f} per vCPU-second")
    output.append(f"  Memory:   ${pricing['memory_per_gib_second']:.8f} per GiB-second")
    output.append(f"  Requests: ${pricing['requests_per_million']:.2f} per million requests")
    output.append(f"  Free Tier: First 2,000,000 requests/month")
    output.append("")
    output.append("=" * 80)
    output.append("")
    
    # Per-job breakdown
    for job, breakdown in zip(jobs, breakdowns):
        output.append(f"Job: {job.name}")
        output.append("-" * 80)
        output.append(f"  Description: {job.description}")
        output.append(f"  Configuration:")
        output.append(f"    CPU:            {job.cpu} vCPU")
        output.append(f"    Memory:         {job.memory_gib} GiB")
        output.append(f"    Timeout:        {job.timeout_seconds}s")
        output.append(f"  Usage Pattern:")
        output.append(f"    Avg Duration:   {job.avg_duration_seconds}s")
        output.append(f"    Runs/Month:     {format_number(job.runs_per_month)}")
        output.append(f"  Monthly Usage:")
        output.append(f"    CPU-seconds:    {format_number(breakdown.cpu_seconds)}")
        output.append(f"    GiB-seconds:    {format_number(breakdown.memory_gib_seconds)}")
        output.append(f"  Monthly Cost:")
        output.append(f"    CPU:            {format_cost(breakdown.cpu_cost)}")
        output.append(f"    Memory:         {format_cost(breakdown.memory_cost)}")
        output.append(f"    Requests:       {format_cost(breakdown.request_cost)}")
        output.append(f"    SUBTOTAL:       {format_cost(breakdown.total_cost)}")
        
        if job.notes:
            output.append(f"  Notes: {job.notes}")
        
        output.append("")
    
    # Summary table
    output.append("=" * 80)
    output.append("Cost Summary")
    output.append("=" * 80)
    output.append("")
    
    table_data = []
    for breakdown in breakdowns:
        table_data.append([
            breakdown.job_name,
            format_cost(breakdown.cpu_cost),
            format_cost(breakdown.memory_cost),
            format_cost(breakdown.request_cost),
            format_cost(breakdown.total_cost)
        ])
    
    # Add totals
    total_cpu = sum(b.cpu_cost for b in breakdowns)
    total_memory = sum(b.memory_cost for b in breakdowns)
    total_requests = sum(b.request_cost for b in breakdowns)
    total_cost = sum(b.total_cost for b in breakdowns)
    
    table_data.append([
        "TOTAL",
        format_cost(total_cpu),
        format_cost(total_memory),
        format_cost(total_requests),
        format_cost(total_cost)
    ])
    
    headers = ["Job", "CPU Cost", "Memory Cost", "Request Cost", "Total Cost"]
    output.append(tabulate(table_data, headers=headers, tablefmt="simple"))
    output.append("")
    
    # Cost drivers
    output.append("=" * 80)
    output.append("Cost Drivers")
    output.append("=" * 80)
    output.append("")
    output.append(f"Total CPU Cost:     {format_cost(total_cpu)} ({total_cpu/total_cost*100:.1f}%)")
    output.append(f"Total Memory Cost:  {format_cost(total_memory)} ({total_memory/total_cost*100:.1f}%)")
    output.append(f"Total Request Cost: {format_cost(total_requests)} ({total_requests/total_cost*100:.1f}%)")
    output.append("")
    output.append(f"TOTAL MONTHLY COST: {format_cost(total_cost)}")
    output.append("")
    
    # Recommendations
    total_requests_all = sum(job.runs_per_month for job in jobs)
    output.append("=" * 80)
    output.append("Recommendations")
    output.append("=" * 80)
    output.append("")
    
    if total_requests_all < 2_000_000:
        output.append("[OK] Your total request count is within the free tier (2M/month)")
    else:
        output.append(f"[WARNING] Your total requests ({format_number(total_requests_all)}) exceed the free tier")
    
    # Find most expensive job
    most_expensive = max(breakdowns, key=lambda b: b.total_cost)
    output.append(f"[NOTE] Highest cost job: {most_expensive.job_name} ({format_cost(most_expensive.total_cost)}/month)")
    
    # CPU vs Memory
    if total_cpu > total_memory * 2:
        output.append("[TIP] CPU costs dominate - consider optimizing CPU-intensive operations")
    elif total_memory > total_cpu * 2:
        output.append("[TIP] Memory costs dominate - consider optimizing memory usage")
    
    output.append("")
    output.append("Ideas to reduce costs:")
    output.append("  - Optimize job execution time (avg_duration_seconds)")
    output.append("  - Reduce execution frequency if possible")
    output.append("  - Right-size CPU/memory allocations based on actual usage")
    output.append("")
    
    return "\n".join(output)


def format_json_output(jobs: List[JobConfig], breakdowns: List[CostBreakdown], 
                      pricing: Dict[str, float]) -> str:
    """Format output as JSON."""
    result = {
        'pricing': pricing,
        'jobs': [
            {
                'name': job.name,
                'description': job.description,
                'configuration': {
                    'cpu': job.cpu,
                    'memory_gib': job.memory_gib,
                    'timeout_seconds': job.timeout_seconds,
                    'avg_duration_seconds': job.avg_duration_seconds,
                    'runs_per_month': job.runs_per_month
                },
                'cost_breakdown': breakdown.to_dict()
            }
            for job, breakdown in zip(jobs, breakdowns)
        ],
        'summary': {
            'total_cpu_cost': round(sum(b.cpu_cost for b in breakdowns), 2),
            'total_memory_cost': round(sum(b.memory_cost for b in breakdowns), 2),
            'total_request_cost': round(sum(b.request_cost for b in breakdowns), 4),
            'total_monthly_cost': round(sum(b.total_cost for b in breakdowns), 2),
            'currency': pricing.get('currency', 'USD')
        }
    }
    return json.dumps(result, indent=2)


CSV_COLUMNS = [
    'job', 'vcpu', 'memory_gib', 'runs_per_hour', 'hours_per_day', 'days_per_week', 'weeks_per_month',
    'runs_per_month', 'avg_duration_s', 'duration_source', 'vcpu_seconds', 'gib_seconds',
    'cpu_price_per_vcpu_s', 'memory_price_per_gib_s', 'cpu_cost_usd', 'memory_cost_usd',
    'request_cost_usd', 'total_cost_usd', 'pricing_source', 'pricing_date',
]


def format_csv_output(jobs: List[JobConfig], breakdowns: List[CostBreakdown], pricing: Dict) -> str:
    """Format output as CSV, one row per job plus a TOTAL row."""
    import csv
    import io
    from datetime import date

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(CSV_COLUMNS)
    src, today = pricing.get('source', ''), date.today().isoformat()

    for job, b in zip(jobs, breakdowns):
        w.writerow([
            job.name, job.cpu, job.memory_gib, job.runs_per_hour, job.hours_per_day, job.days_per_week,
            job.weeks_per_month, job.runs_per_month, round(job.avg_duration_seconds, 2), job.duration_source,
            round(b.cpu_seconds), round(b.memory_gib_seconds), b.cpu_price, b.memory_price,
            f"{b.cpu_cost:.2f}", f"{b.memory_cost:.2f}", f"{b.request_cost:.4f}", f"{b.total_cost:.2f}",
            src, today,
        ])

    total = [''] * len(CSV_COLUMNS)
    total[0] = 'TOTAL'
    total[CSV_COLUMNS.index('vcpu_seconds')] = round(sum(b.cpu_seconds for b in breakdowns))
    total[CSV_COLUMNS.index('gib_seconds')] = round(sum(b.memory_gib_seconds for b in breakdowns))
    total[CSV_COLUMNS.index('cpu_cost_usd')] = f"{sum(b.cpu_cost for b in breakdowns):.2f}"
    total[CSV_COLUMNS.index('memory_cost_usd')] = f"{sum(b.memory_cost for b in breakdowns):.2f}"
    total[CSV_COLUMNS.index('request_cost_usd')] = f"{sum(b.request_cost for b in breakdowns):.4f}"
    total[CSV_COLUMNS.index('total_cost_usd')] = f"{sum(b.total_cost for b in breakdowns):.2f}"
    total[CSV_COLUMNS.index('pricing_source')] = src
    total[CSV_COLUMNS.index('pricing_date')] = today
    w.writerow(total)
    return buf.getvalue().rstrip('\n')


def main():
    parser = argparse.ArgumentParser(
        description="Estimate monthly costs for Cloud Run jobs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python estimate.py --project gks-datalake-poc2-dev
  python estimate.py --project my-project --config custom_jobs.yaml
  python estimate.py --project my-project --output json > estimate.json
        """
    )
    
    parser.add_argument(
        '--project',
        required=True,
        help='GCP project ID'
    )
    parser.add_argument(
        '--config',
        default='job_configs.yaml',
        help='Path to job configuration YAML file (default: job_configs.yaml)'
    )
    parser.add_argument(
        '--region',
        default='us-central1',
        help='GCP region (default: us-central1)'
    )
    parser.add_argument(
        '--output',
        choices=['table', 'json', 'csv', 'html'],
        default='table',
        help='Output format (default: table)'
    )
    parser.add_argument(
        '--allow-fallback',
        action='store_true',
        help='If live Billing Catalog pricing fails, use built-in approximate prices instead of stopping'
    )
    parser.add_argument(
        '--live-durations',
        action='store_true',
        help='Use the average duration of the last N finished executions of each job (Cloud Run API)'
    )
    parser.add_argument(
        '--executions',
        type=int,
        default=20,
        help='How many recent executions to average with --live-durations (default: 20)'
    )
    parser.add_argument(
        '--set',
        dest='overrides',
        action='append',
        default=[],
        metavar='JOB.FIELD=VALUE',
        help='Override a config value, repeatable. Fields: ' + ', '.join(sorted(OVERRIDABLE)) +
             '. Example: --set poc-dbt-runner-dev.cpu=4 --set poc-dbt-runner-dev.memory_gib=8'
    )
    parser.add_argument(
        '--history',
        default=os.path.join('cost_report', 'cloud_run_history.json'),
        metavar='FILE',
        help='With --output html: JSON file that keeps every run, so the page can compare runs '
             '(default: cost_report/cloud_run_history.json)'
    )
    parser.add_argument(
        '--no-terraform',
        action='store_true',
        help='Ignore terraform_files and use only the cpu/memory_gib/timeout_seconds written in the YAML'
    )
    parser.add_argument(
        '--out',
        metavar='FILE',
        help='Write the result to FILE (UTF-8) instead of printing it'
    )
    parser.add_argument(
        '--no-free-tier',
        action='store_true',
        help='Exclude free tier from calculations'
    )
    
    args = parser.parse_args()
    
    # Load job configurations
    config_path = Path(args.config)
    overrides = parse_overrides(args.overrides)
    jobs = load_job_configs(config_path, overrides, use_terraform=not args.no_terraform)

    if not jobs:
        print("Error: No jobs found in configuration file", file=sys.stderr)
        sys.exit(1)
    
    # Bill API calls to --project unless the caller chose a quota project (ADC may point at another project and give a 403)
    os.environ.setdefault('GOOGLE_CLOUD_QUOTA_PROJECT', args.project)

    # Fetch live pricing from the Billing Catalog API
    try:
        pricing = get_pricing(args.region)
    except Exception as e:
        print(f"Error: could not read live pricing from the Billing Catalog API: {e}", file=sys.stderr)
        if not args.allow_fallback:
            print("Nothing was estimated. Fix the error above, or pass --allow-fallback "
                  "to use approximate built-in prices.", file=sys.stderr)
            sys.exit(1)
        print("[WARNING] --allow-fallback: using approximate built-in prices\n", file=sys.stderr)
        pricing = get_pricing(args.region, use_fallback=True)

    if args.live_durations:
        apply_live_durations(jobs, overrides, args.project, args.region, args.executions)

    # Calculate costs
    estimator = CostEstimator(pricing)
    breakdowns = estimator.estimate_jobs(jobs, include_free_tier=not args.no_free_tier)
    
    # Output results
    if args.output == 'table':
        text = format_table_output(jobs, breakdowns, pricing)
    elif args.output == 'json':
        text = format_json_output(jobs, breakdowns, pricing)
    elif args.output == 'html':
        import html_report
        run = html_report.build_run(jobs, breakdowns, pricing, args.region, args.project,
                                    live_durations=args.live_durations, include_free_tier=not args.no_free_tier)
        history = html_report.load_history(args.history)
        history.append(run)
        html_report.save_history(args.history, history)
        text = html_report.render(history)
        args.out = args.out or 'cloud_run_cost.html'      # a page is a file: never dump it to the terminal
        print(f"Saved run {len(history[-html_report.MAX_RUNS:])} to {args.history}", file=sys.stderr)
    else:
        text = format_csv_output(jobs, breakdowns, pricing)

    if args.out:
        with open(args.out, 'w', encoding='utf-8', newline='') as f:
            f.write(text + '\n')
        print(f"Wrote {args.output} to {args.out}", file=sys.stderr)
    else:
        print(text)


if __name__ == "__main__":
    main()
