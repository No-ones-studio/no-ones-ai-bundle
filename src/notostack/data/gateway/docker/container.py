"""The gateway inside its container: wait for the settings and keys from notostack, then run the launcher.

They come through a pipe in memory (gateway_docker.up), so they are neither in the image, nor in the environment that
`docker inspect` shows, nor in a file on a disk.
"""

import json
import os
import socket
import sys
from pathlib import Path

RUN = Path("/run/notostack")
PIPE = RUN / "start"


def main() -> None:
    os.umask(0o077)
    os.mkfifo(PIPE)
    given = json.loads(PIPE.read_text(encoding="utf-8"))
    PIPE.unlink()
    config = RUN / "config.yaml"
    config.write_text(json.dumps(given["config"]), encoding="utf-8")
    os.environ.update({**given["env"], "HOME": str(RUN), "CONFIG_FILE_PATH": str(config)})
    os.chdir(RUN)
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((given["host"], given["port"]))
    listener.listen(128)
    sys.path.insert(0, str(Path(__file__).parent))
    import gateway_launcher

    gateway_launcher.main(listener.detach(), given["host"])


if __name__ == "__main__":
    main()
