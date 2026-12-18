from __future__ import annotations

import importlib.util
import sys
import time
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


def main() -> int:
    spec = importlib.util.spec_from_file_location("pmemory_test_system", ROOT / "tests" / "test_system.py")
    if spec is None or spec.loader is None:
        raise SystemExit("Cannot load tests/test_system.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    names = sorted(
        name for name in dir(module)
        if name.startswith("test_") and callable(getattr(module, name))
    )
    failed = 0
    started = time.time()
    for name in names:
        case_started = time.time()
        try:
            getattr(module, name)()
            print(f"PASS {name} ({time.time() - case_started:.2f}s)")
        except Exception:
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"TOTAL {len(names)} PASSED {len(names) - failed} FAILED {failed} ({time.time() - started:.2f}s)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
