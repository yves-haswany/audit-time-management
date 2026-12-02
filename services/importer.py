"""Disabled legacy tenant-wide Excel importer.

The old importer writes to the legacy database and hard-codes TenantID=1.
It is incompatible with the company-scoped tenant architecture. Use an
explicitly tenant- and company-scoped import workflow instead.
"""

_DISABLED_MESSAGE = "legacy tenant-wide Excel importer is disabled"

def _disabled(*args, **kwargs):
    raise RuntimeError(_DISABLED_MESSAGE)

def load_data(report=None):
    return _disabled(report)

def seed_industries_from_excel(*args, **kwargs):
    return _disabled(*args, **kwargs)

def seed_clients_from_missions(*args, **kwargs):
    return _disabled(*args, **kwargs)

def seed_industries_unclassified_fallback(*args, **kwargs):
    return _disabled(*args, **kwargs)

def link_clients_to_industries(*args, **kwargs):
    return _disabled(*args, **kwargs)

def seed_services_from_excel(*args, **kwargs):
    return _disabled(*args, **kwargs)

def seed_sections_from_excel(*args, **kwargs):
    return _disabled(*args, **kwargs)

def seed_customers_from_excel(*args, **kwargs):
    return _disabled(*args, **kwargs)
