"""The data access layer: every read of Sunstone's data goes through here.

The first of four layers (data access, metric core, services, adapters). It owns the database
connection, opened read-only, and returns rows as pandas DataFrames. It contains no business
rules: what counts as AI spend, or how value is measured, belongs to the metric core.
"""
