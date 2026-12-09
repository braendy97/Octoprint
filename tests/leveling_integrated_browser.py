import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugin.leveling.local_server import create_server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--node", required=True)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as folder:
        journal = Path(folder) / "journal.json"

        with create_server(journal) as server:
            thread = Thread(
                target=server.serve_forever,
                daemon=True
            )

            thread.start()

            try:
                result = subprocess.run(
                    [
                        args.node,
                        str(
                            ROOT /
                            "tests/leveling_integrated_browser.mjs"
                        ),
                        args.chrome,
                        server.url
                    ],
                    timeout=150
                )

                if result.returncode:
                    raise SystemExit(result.returncode)

            finally:
                server.shutdown()
                thread.join(timeout=5)

    print("INTEGRATED_TEST_SERVER_STOPPED=YES")


if __name__ == "__main__":
    main()
