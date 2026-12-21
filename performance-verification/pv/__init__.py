"""EMLO performance-verification harness.

Compares two deployments of the EMLO site (server A = reference, server B =
candidate) across every static page, browse page, profile page and search query,
reporting layout parity (structural fingerprint), classified content differences
(data vs. suspicious), and timing / request-count / bytes deltas.
"""

__version__ = "1.0.0"
