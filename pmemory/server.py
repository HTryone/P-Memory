from __future__ import annotations

import uvicorn

from pmemory.app import create_app
from pmemory.config import Settings


def main() -> None:
    settings = Settings.from_env()
    app = create_app(settings)
    options: dict[str, object] = {
        "host": settings.host,
        "port": settings.port,
        "log_level": "info",
    }
    if settings.tls_certfile and settings.tls_keyfile:
        options["ssl_certfile"] = settings.tls_certfile
        options["ssl_keyfile"] = settings.tls_keyfile
    elif settings.tls_certfile or settings.tls_keyfile:
        raise SystemExit("PMEMORY_TLS_CERTFILE and PMEMORY_TLS_KEYFILE must be set together.")
    uvicorn.run(app, **options)


if __name__ == "__main__":
    main()
