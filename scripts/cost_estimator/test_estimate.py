#!/usr/bin/env python3
"""
Test script for the cost estimator.
Can be run without actual GCP API access by using mock pricing.
"""

from usage_estimator import CostEstimator, JobConfig


def test_with_mock_pricing():
    """Test the estimator with hardcoded pricing (no API call needed)."""
    
    # Mock pricing (approximate as of 2024)
    mock_pricing = {
        'cpu_per_vcpu_second': 0.00002400,      # $0.000024 per vCPU-second
        'memory_per_gib_second': 0.00000250,     # $0.0000025 per GiB-second
        'requests_per_million': 0.40,            # $0.40 per million requests
        'currency': 'USD'
    }
    
    # Define test jobs (matching your actual configuration)
    jobs = [
        JobConfig(
            name="poc-dbt-runner-dev",
            description="DBT runner with publish.py",
            cpu=2.0,
            memory_gib=2.0,
            timeout_seconds=900,
            avg_duration_seconds=120,
            runs_per_month=10800,
            notes="Runs every 4 minutes"
        ),
        JobConfig(
            name="poc-crm-loader",
            description="CRM loader",
            cpu=1.0,
            memory_gib=0.5,
            timeout_seconds=900,
            avg_duration_seconds=45,
            runs_per_month=10800,
            notes="Runs every 4 minutes in dev"
        ),
        JobConfig(
            name="poc-source-simulator",
            description="Source simulator",
            cpu=1.0,
            memory_gib=0.5,
            timeout_seconds=300,
            avg_duration_seconds=60,
            runs_per_month=8640,
            notes="Runs every 5 minutes"
        )
    ]
    
    # Create estimator
    estimator = CostEstimator(mock_pricing)
    
    # Calculate costs
    breakdowns = estimator.estimate_jobs(jobs, include_free_tier=True)
    
    # Print results
    print("=" * 80)
    print("Test Cost Estimate (Mock Pricing)")
    print("=" * 80)
    print()
    print(f"Pricing Used:")
    print(f"  CPU:      ${mock_pricing['cpu_per_vcpu_second']:.8f} per vCPU-second")
    print(f"  Memory:   ${mock_pricing['memory_per_gib_second']:.8f} per GiB-second")
    print(f"  Requests: ${mock_pricing['requests_per_million']:.2f} per million")
    print()
    print("=" * 80)
    print()
    
    total_cost = 0
    
    for job, breakdown in zip(jobs, breakdowns):
        print(f"Job: {job.name}")
        print("-" * 80)
        print(f"  Config: {job.cpu} vCPU, {job.memory_gib} GiB")
        print(f"  Usage:  {job.avg_duration_seconds}s × {job.runs_per_month:,} runs/month")
        print(f"  Costs:")
        print(f"    CPU:      ${breakdown.cpu_cost:>8.2f}  ({breakdown.cpu_seconds:>12,.0f} vCPU-seconds)")
        print(f"    Memory:   ${breakdown.memory_cost:>8.2f}  ({breakdown.memory_gib_seconds:>12,.0f} GiB-seconds)")
        print(f"    Requests: ${breakdown.request_cost:>8.4f}  ({breakdown.request_count:>12,} requests)")
        print(f"    SUBTOTAL: ${breakdown.total_cost:>8.2f}")
        print()
        
        total_cost += breakdown.total_cost
    
    print("=" * 80)
    print(f"TOTAL ESTIMATED MONTHLY COST: ${total_cost:.2f}")
    print("=" * 80)
    print()
    
    # Cost breakdown by component
    total_cpu = sum(b.cpu_cost for b in breakdowns)
    total_memory = sum(b.memory_cost for b in breakdowns)
    total_requests = sum(b.request_cost for b in breakdowns)
    
    print("Cost Breakdown:")
    print(f"  CPU:      ${total_cpu:>8.2f}  ({total_cpu/total_cost*100:>5.1f}%)")
    print(f"  Memory:   ${total_memory:>8.2f}  ({total_memory/total_cost*100:>5.1f}%)")
    print(f"  Requests: ${total_requests:>8.4f}  ({total_requests/total_cost*100:>5.1f}%)")
    print()
    
    # Validation checks
    print("Validation:")
    print(f"  ✓ All jobs processed: {len(breakdowns)} jobs")
    print(f"  ✓ Total requests: {sum(j.runs_per_month for j in jobs):,}")
    
    total_requests_count = sum(j.runs_per_month for j in jobs)
    if total_requests_count < 2_000_000:
        print(f"  ✓ Within free tier (2M/month)")
    else:
        print(f"  ⚠ Exceeds free tier by {total_requests_count - 2_000_000:,} requests")
    
    print()
    
    return breakdowns


def test_scenario_optimization():
    """Test cost impact of optimization scenarios."""
    
    mock_pricing = {
        'cpu_per_vcpu_second': 0.00002400,
        'memory_per_gib_second': 0.00000250,
        'requests_per_million': 0.40,
        'currency': 'USD'
    }
    
    # Baseline: current configuration
    baseline_job = JobConfig(
        name="poc-dbt-runner-dev",
        description="DBT runner - baseline",
        cpu=2.0,
        memory_gib=2.0,
        timeout_seconds=900,
        avg_duration_seconds=120,
        runs_per_month=10800
    )
    
    # Scenario 1: Optimize duration by 25%
    optimized_duration_job = JobConfig(
        name="poc-dbt-runner-dev (optimized)",
        description="DBT runner - 25% faster execution",
        cpu=2.0,
        memory_gib=2.0,
        timeout_seconds=900,
        avg_duration_seconds=90,  # 120s → 90s
        runs_per_month=10800
    )
    
    # Scenario 2: Reduce frequency
    reduced_frequency_job = JobConfig(
        name="poc-dbt-runner-dev (less frequent)",
        description="DBT runner - every 5min instead of 4min",
        cpu=2.0,
        memory_gib=2.0,
        timeout_seconds=900,
        avg_duration_seconds=120,
        runs_per_month=8640  # 10,800 → 8,640
    )
    
    # Scenario 3: Reduce CPU (may increase duration)
    reduced_cpu_job = JobConfig(
        name="poc-dbt-runner-dev (less CPU)",
        description="DBT runner - 1 vCPU instead of 2",
        cpu=1.0,  # 2 → 1
        memory_gib=2.0,
        timeout_seconds=900,
        avg_duration_seconds=150,  # May take longer
        runs_per_month=10800
    )
    
    estimator = CostEstimator(mock_pricing)
    
    scenarios = [
        ("Baseline (Current)", baseline_job),
        ("Optimized Duration (-25%)", optimized_duration_job),
        ("Reduced Frequency (5min)", reduced_frequency_job),
        ("Reduced CPU (1 vCPU)", reduced_cpu_job)
    ]
    
    print()
    print("=" * 80)
    print("Optimization Scenarios - poc-dbt-runner-dev")
    print("=" * 80)
    print()
    
    baseline_cost = None
    
    for scenario_name, job in scenarios:
        breakdown = estimator.estimate_job(job, include_free_tier=True)
        
        if baseline_cost is None:
            baseline_cost = breakdown.total_cost
        
        savings = baseline_cost - breakdown.total_cost
        savings_pct = (savings / baseline_cost * 100) if baseline_cost > 0 else 0
        
        print(f"{scenario_name}:")
        print(f"  Duration: {job.avg_duration_seconds}s, Runs: {job.runs_per_month:,}/month")
        print(f"  Cost: ${breakdown.total_cost:.2f}/month", end="")
        
        if savings > 0:
            print(f" (saves ${savings:.2f}, {savings_pct:.1f}%)")
        elif savings < 0:
            print(f" (costs ${-savings:.2f} more, {-savings_pct:.1f}%)")
        else:
            print()
        
        print()
    
    print("=" * 80)
    print()


if __name__ == "__main__":
    print("Running cost estimator tests...")
    print()
    
    # Test 1: Basic estimation
    print("Test 1: Basic Cost Estimation")
    test_with_mock_pricing()
    
    # Test 2: Optimization scenarios
    print("\nTest 2: Optimization Scenarios")
    test_scenario_optimization()
    
    print("All tests completed!")
