"""
Calculate Cloud Run job costs based on usage patterns and pricing.
"""

from dataclasses import dataclass
from typing import Dict, List


@dataclass
class JobConfig:
    """Configuration for a Cloud Run job."""
    name: str
    description: str
    cpu: float                    # vCPUs
    memory_gib: float             # Memory in GiB
    timeout_seconds: int          # Maximum execution time
    avg_duration_seconds: float   # Average actual execution time
    runs_per_month: int           # Number of executions per month
    notes: str = ""
    # How runs_per_month was derived (informational; used in the CSV)
    runs_per_hour: float = 0.0
    hours_per_day: float = 0.0
    days_per_week: float = 0.0
    weeks_per_month: float = 0.0
    duration_source: str = "config"   # 'config' or 'executions:<n>'
    
    def __post_init__(self):
        """Validate configuration."""
        if self.cpu <= 0:
            raise ValueError(f"CPU must be positive: {self.cpu}")
        if self.memory_gib <= 0:
            raise ValueError(f"Memory must be positive: {self.memory_gib}")
        if self.avg_duration_seconds <= 0:
            raise ValueError(f"Duration must be positive: {self.avg_duration_seconds}")
        if self.runs_per_month <= 0:
            raise ValueError(f"Runs per month must be positive: {self.runs_per_month}")


@dataclass
class CostBreakdown:
    """Cost breakdown for a single job."""
    job_name: str
    cpu_cost: float
    memory_cost: float
    request_cost: float
    total_cost: float
    
    # Usage details
    cpu_seconds: float
    memory_gib_seconds: float
    request_count: int
    
    # Pricing used
    cpu_price: float
    memory_price: float
    request_price: float
    
    def to_dict(self) -> Dict:
        """Convert to dictionary for JSON output."""
        return {
            'job_name': self.job_name,
            'costs': {
                'cpu': round(self.cpu_cost, 2),
                'memory': round(self.memory_cost, 2),
                'requests': round(self.request_cost, 4),
                'total': round(self.total_cost, 2)
            },
            'usage': {
                'cpu_seconds': round(self.cpu_seconds, 0),
                'memory_gib_seconds': round(self.memory_gib_seconds, 0),
                'request_count': self.request_count
            },
            'pricing': {
                'cpu_per_vcpu_second': self.cpu_price,
                'memory_per_gib_second': self.memory_price,
                'requests_per_million': self.request_price
            }
        }


class CostEstimator:
    """Estimate costs for Cloud Run jobs."""
    
    # Free tier: 2 million requests per month
    FREE_TIER_REQUESTS = 2_000_000
    
    def __init__(self, pricing: Dict[str, float]):
        """
        Initialize estimator with pricing.
        
        Args:
            pricing: Dictionary with keys:
                - cpu_per_vcpu_second
                - memory_per_gib_second
                - requests_per_million
        """
        self.cpu_price = pricing['cpu_per_vcpu_second']
        self.memory_price = pricing['memory_per_gib_second']
        self.request_price = pricing['requests_per_million']
        self.currency = pricing.get('currency', 'USD')
    
    def estimate_job(self, job: JobConfig, include_free_tier: bool = True) -> CostBreakdown:
        """
        Estimate the monthly cost for a single job.
        
        Args:
            job: Job configuration
            include_free_tier: If True, apply free tier to request costs
            
        Returns:
            CostBreakdown object
        """
        # Calculate resource usage
        cpu_seconds = job.cpu * job.avg_duration_seconds * job.runs_per_month
        memory_gib_seconds = job.memory_gib * job.avg_duration_seconds * job.runs_per_month
        
        # Calculate costs
        cpu_cost = cpu_seconds * self.cpu_price
        memory_cost = memory_gib_seconds * self.memory_price
        
        # Request cost with free tier consideration
        billable_requests = job.runs_per_month
        if include_free_tier and job.runs_per_month <= self.FREE_TIER_REQUESTS:
            billable_requests = 0
        elif include_free_tier:
            billable_requests = job.runs_per_month - self.FREE_TIER_REQUESTS
        
        request_cost = (billable_requests / 1_000_000) * self.request_price
        
        total_cost = cpu_cost + memory_cost + request_cost
        
        return CostBreakdown(
            job_name=job.name,
            cpu_cost=cpu_cost,
            memory_cost=memory_cost,
            request_cost=request_cost,
            total_cost=total_cost,
            cpu_seconds=cpu_seconds,
            memory_gib_seconds=memory_gib_seconds,
            request_count=job.runs_per_month,
            cpu_price=self.cpu_price,
            memory_price=self.memory_price,
            request_price=self.request_price
        )
    
    def estimate_jobs(self, jobs: List[JobConfig], include_free_tier: bool = True) -> List[CostBreakdown]:
        """
        Estimate costs for multiple jobs.
        
        Args:
            jobs: List of job configurations
            include_free_tier: If True, apply free tier (once total across all jobs)
            
        Returns:
            List of CostBreakdown objects
        """
        results = []
        total_requests = sum(job.runs_per_month for job in jobs)
        
        # If considering free tier, we need to distribute it across jobs
        # For simplicity, apply it proportionally or to the first jobs
        remaining_free_tier = self.FREE_TIER_REQUESTS if include_free_tier else 0
        
        for job in jobs:
            # Calculate how much of this job's requests are covered by free tier
            if remaining_free_tier > 0:
                free_requests = min(job.runs_per_month, remaining_free_tier)
                remaining_free_tier -= free_requests
                billable_requests = job.runs_per_month - free_requests
            else:
                billable_requests = job.runs_per_month
            
            # Calculate usage
            cpu_seconds = job.cpu * job.avg_duration_seconds * job.runs_per_month
            memory_gib_seconds = job.memory_gib * job.avg_duration_seconds * job.runs_per_month
            
            # Calculate costs
            cpu_cost = cpu_seconds * self.cpu_price
            memory_cost = memory_gib_seconds * self.memory_price
            request_cost = (billable_requests / 1_000_000) * self.request_price
            
            total_cost = cpu_cost + memory_cost + request_cost
            
            results.append(CostBreakdown(
                job_name=job.name,
                cpu_cost=cpu_cost,
                memory_cost=memory_cost,
                request_cost=request_cost,
                total_cost=total_cost,
                cpu_seconds=cpu_seconds,
                memory_gib_seconds=memory_gib_seconds,
                request_count=job.runs_per_month,
                cpu_price=self.cpu_price,
                memory_price=self.memory_price,
                request_price=self.request_price
            ))
        
        return results
    
    def get_total_cost(self, breakdowns: List[CostBreakdown]) -> float:
        """Calculate total cost across all jobs."""
        return sum(b.total_cost for b in breakdowns)
    
    def get_cost_summary(self, breakdowns: List[CostBreakdown]) -> Dict[str, float]:
        """Get summary of costs by resource type."""
        return {
            'total_cpu_cost': sum(b.cpu_cost for b in breakdowns),
            'total_memory_cost': sum(b.memory_cost for b in breakdowns),
            'total_request_cost': sum(b.request_cost for b in breakdowns),
            'total_cost': sum(b.total_cost for b in breakdowns)
        }


def format_cost(amount: float, currency: str = "USD") -> str:
    """Format cost with currency symbol."""
    return f"${amount:.2f}" if currency == "USD" else f"{amount:.2f} {currency}"


def format_number(num: float) -> str:
    """Format large numbers with commas."""
    return f"{num:,.0f}"
