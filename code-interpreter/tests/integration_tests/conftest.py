from __future__ import annotations

import os

# Most tests build the app without an API key. tests/integration_tests/test_api_auth.py
# covers authentication.
os.environ.setdefault("CODE_INTERPRETER_ALLOW_UNAUTHENTICATED", "true")
