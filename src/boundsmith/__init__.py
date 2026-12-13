"""boundsmith: source-to-source memory-safety rewriter for C/C++.

Every transformation this package produces is a *candidate* until the
verification harness (:mod:`boundsmith.verify`) proves the rewritten
translation unit still compiles and the project's own test suite still
passes. Candidates that fail either gate are reported as rejected and are
never emitted.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
