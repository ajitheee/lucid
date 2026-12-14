"""python -m mock_target: serve the test target on 127.0.0.1 (port MOCK_TARGET_PORT, default 8700).

It listens on this machine only. A cloud browser (such as a Notte session) cannot reach it
until it is exposed through a tunnel or deployed; local Playwright browsers can.
"""
import os

from mock_target.app import create_app


def main() -> None:
    port = int(os.environ.get("MOCK_TARGET_PORT", "8700"))
    create_app().run(host="127.0.0.1", port=port, threaded=True)


if __name__ == "__main__":
    main()
