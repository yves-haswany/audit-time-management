"""Disabled destructive legacy database reset utility.

This script must not delete or recreate a database in the tenant-based
company architecture. It is retained only to provide a clear failure
message for any obsolete invocation.
"""

def main() -> None:
    raise RuntimeError("legacy database reset script is disabled")


if __name__ == "__main__":
    main()
