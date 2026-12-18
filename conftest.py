# pytest guard. The project's harness is test/run.py (unittest). If anyone runs
# pytest at the top level, never collect the on-site checks: their *_test.py
# names match pytest's defaults, and they use real hardware, the live YoLink
# account and the real siren.
collect_ignore = ["hw_test"]
