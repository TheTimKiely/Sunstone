"""Compatibility entry point for the real GCP workload (same --execute flag)."""

if __package__:
    from .gcp_ai_workload import main
else:
    from gcp_ai_workload import main


if __name__ == "__main__":
    raise SystemExit(main())
