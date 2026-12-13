"""Deterministic merge policy for pull requests into main (ADR-003, DRO-14).

A script, not a model, decides a PR's risk tier and which review statuses it needs, so PR text
cannot talk it into a lower tier. See policy/tiers.yml for the path map and the status contract.
"""
