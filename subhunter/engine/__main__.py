"""python -m subhunter.engine: serve the engine protocol on stdin/stdout."""
import io
import os
import sys


def main():
    # stdout is the protocol channel: keep a private handle to it and send
    # everything else that would print there (libraries, C code) to stderr.
    protocol_out = io.TextIOWrapper(os.fdopen(os.dup(sys.stdout.fileno()), "wb"), encoding="utf-8",
                                    newline="\n", write_through=True)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    protocol_in = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", newline=None)

    # Packaged builds cannot rely on the system's CA store (a Flatpak, a
    # PyInstaller folder): verify TLS against the bundled certifi set unless
    # the user points elsewhere.
    try:
        import certifi
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
        os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())
    except ImportError:
        pass

    # Test hook: deterministic offline providers (contract tests only).
    fake = os.environ.get("SUBHUNTER_ENGINE_FAKE") == "1"

    from .server import Engine
    Engine(protocol_in, protocol_out, fake=fake).run()


if __name__ == "__main__":
    main()
