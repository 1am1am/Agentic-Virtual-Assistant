"""Imports the google-genai SDK without its install-time SyntaxWarning.

Owner: M1 | Layer: L0 | Status: implemented (T1.6, CI fix)
Shared platform code (owner M1). Import the SDK through this module, never directly.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

The SDK's own ``google/genai/types.py`` contains a docstring with an invalid escape sequence (a backslash
before a slash). Python reports that as a ``SyntaxWarning`` while it COMPILES the file, which happens
the first time the SDK is imported in an environment without cached bytecode, e.g. every CI run and the
first start after ``uv sync``. The warning belongs to the SDK, so only that one module is silenced here;
warnings from our own code and from any other module stay visible.
"""

import warnings

# Matches the compile-time "module" of the SDK file on every OS (the file name without ``.py``).
SDK_WARNING_MODULE = r".*google.genai.types$"

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", category=SyntaxWarning, module=SDK_WARNING_MODULE)
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types as genai_types

__all__ = ["SDK_WARNING_MODULE", "genai", "genai_errors", "genai_types"]
