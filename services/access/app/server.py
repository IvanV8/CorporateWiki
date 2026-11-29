"""TLS termination with verified certificate identity attached directly to ASGI scope."""
import os
import ssl

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from app.config import get_settings


class MutualTLSProtocol(H11Protocol):
    def connection_made(self, transport):
        super().connection_made(transport)
        ssl_object = transport.get_extra_info("ssl_object")
        certificate = ssl_object.getpeercert() if ssl_object else None
        identities = [value for kind, value in certificate.get("subjectAltName", ())
                      if kind in {"DNS", "URI"}] if certificate else []
        application = self.app

        async def with_identity(scope, receive, send):
            if certificate:
                settings = get_settings()
                identity = next((name for name in identities if name in settings.gateway_identities), None)
                if identity:
                    scope.setdefault("extensions", {})["tls"] = {"client_cert_name": identity}
            await application(scope, receive, send)

        self.app = with_identity


def main():
    settings = get_settings()
    cert = os.environ.get("TLS_CERT_FILE")
    key = os.environ.get("TLS_KEY_FILE")
    ca = os.environ.get("TLS_CA_FILE")
    if settings.env != "dev" and not all((cert, key, ca)):
        raise RuntimeError("TLS_CERT_FILE, TLS_KEY_FILE and TLS_CA_FILE are required outside dev")
    if any((cert, key, ca)) and not all((cert, key, ca)):
        raise RuntimeError("All three TLS files must be supplied together")
    # Container entrypoint must listen on every interface.
    uvicorn.run("app.main:app", host="0.0.0.0", port=8081, http=MutualTLSProtocol,  # noqa: S104
                ssl_certfile=cert, ssl_keyfile=key, ssl_ca_certs=ca,
                ssl_cert_reqs=ssl.CERT_REQUIRED if ca else ssl.CERT_NONE,
                access_log=False)


if __name__ == "__main__":
    main()
