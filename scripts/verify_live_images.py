"""Default is an offline readiness check; --execute can incur two image API charges."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from ecommerce_agent.infrastructure.media.live_verification import check_environment, execute_live


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Offline configuration check (default)")
    mode.add_argument("--execute", action="store_true", help="Explicitly generate and edit once")
    parser.add_argument("--output-dir", help="Existing private directory, outside web static trees")
    arguments = parser.parse_args()
    checked = check_environment(
        os.environ,
        arguments.output_dir,
        Path.cwd(),
        project_directory=Path(__file__).resolve().parents[1],
    )
    if not arguments.execute or checked.configuration is None:
        print(json.dumps(checked.report))
        return 0 if checked.configuration is not None else 2
    try:
        outcome = asyncio.run(execute_live(checked.configuration))
    except KeyboardInterrupt:
        print('{"status":"interrupted","automatic_retry":false}')
        return 130
    except Exception:
        print('{"status":"local_failure","automatic_retry":false}')
        return 1
    print(json.dumps({"exit_code": outcome.exit_code, "manifest": str(outcome.manifest)}))
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
