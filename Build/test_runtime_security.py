"""Offline real TLS and Windows DPAPI checks, also run from the extracted release."""
from pathlib import Path
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading

from sota_folio.review.key_store import save_key, load_key, forget_key


def test_tls(cert, key):
    context = ssl.create_default_context()
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    errors = []
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        listener.settimeout(10)
        def serve():
            try:
                with listener.accept()[0] as conn:
                    conn.settimeout(10)
                    with server_context.wrap_socket(conn, server_side=True) as stream:
                        assert stream.recv(4) == b'ping'
                        stream.sendall(b'pong')
            except Exception as error:
                errors.append(type(error).__name__)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        context.load_verify_locations(cafile=str(cert))
        with socket.create_connection(listener.getsockname(), timeout=10) as conn:
            with context.wrap_socket(conn, server_hostname='localhost') as stream:
                assert stream.recv(0) == b''
                stream.sendall(b'ping')
                assert stream.recv(4) == b'pong'
        thread.join(12)
        assert not thread.is_alive() and not errors, errors


def openssl_command():
    binary = shutil.which('openssl')
    if binary:
        return binary
    git = shutil.which('git')
    if os.name == 'nt' and git:
        bundled = Path(git).resolve().parents[1] / 'usr/bin/openssl.exe'
        if bundled.is_file():
            return str(bundled)
    raise FileNotFoundError('Install OpenSSL or Git for Windows to run the offline TLS check.')


def main():
    with tempfile.TemporaryDirectory(prefix='converter-test-tls-') as tmp:
        folder = Path(tmp)
        cert, key, config = (folder / name for name in ('localhost.pem', 'test-key.pem', 'openssl.cnf'))
        config.write_text('[req]\ndistinguished_name = dn\n[dn]\n', encoding='ascii')
        subprocess.run([openssl_command(), 'req', '-x509', '-newkey', 'rsa:2048', '-sha256',
                        '-nodes', '-days', '2', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=DNS:localhost',
                        '-config', str(config),
                        '-out', str(cert), '-keyout', str(key)],
                       check=True, capture_output=True)
        test_tls(cert, key)
    if os.name == 'nt':
        # Synthetic fixture only; never read or modify the user's saved key.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'test-key.bin'
            fake = 'synthetic-not-an-api-credential-1234'
            save_key(fake, target)
            assert fake.encode() not in target.read_bytes()
            assert load_key(target) == fake
            code = "from sota_folio.review.key_store import load_key; import sys; assert load_key(sys.argv[1]) == 'synthetic-not-an-api-credential-1234'"
            subprocess.run([sys.executable, '-B', '-c', code, str(target)], check=True)
            target.write_bytes(b'invalid encrypted blob')
            assert load_key(target) is None
            save_key(fake, target)
            forget_key(target)
            assert load_key(target) is None and not list(Path(tmp).glob('.key-*'))
    print('Runtime security passed: real verified loopback TLS, default certificate checks, DPAPI encrypted save/reopen/forget and corrupt-blob handling.')


if __name__ == '__main__':
    main()
