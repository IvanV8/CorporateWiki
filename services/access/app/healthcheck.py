import os
import ssl
import urllib.request


def main():
    context = None
    scheme = "http"
    if os.environ.get("TLS_CERT_FILE"):
        scheme = "https"
        context = ssl.create_default_context(cafile=os.environ["TLS_CA_FILE"])
        context.load_cert_chain(os.environ.get("HEALTHCHECK_CERT_FILE", os.environ["TLS_CERT_FILE"]),
                                os.environ.get("HEALTHCHECK_KEY_FILE", os.environ["TLS_KEY_FILE"]))
    host = os.environ.get("HEALTHCHECK_HOST", "localhost")
    # The scheme is selected above from the fixed http/https values.
    with urllib.request.urlopen(f"{scheme}://{host}:8081/healthz", context=context, timeout=2) as response:  # noqa: S310
        if response.status != 200:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
