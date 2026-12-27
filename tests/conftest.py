"""Provision a disposable native pgvector server for Windows development."""

import os
import secrets
import socket
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
import pytest


@pytest.fixture
def vector_test_url(tmp_path):
    configured = os.getenv("VECTOR_TEST_URL")
    if configured:
        yield configured
        return

    pgserver = pytest.importorskip(
        "pgserver", reason="Set VECTOR_TEST_URL or install the Windows dev dependencies"
    )
    binaries = Path(pgserver.__file__).parent / "pginstall" / "bin"
    password = secrets.token_hex(24)
    with TemporaryDirectory(dir=tmp_path) as work:
        cluster = Path(work) / "data"
        pwfile = Path(work) / "init-password"
        pwfile.write_text(password, encoding="ascii")
        subprocess.run(
            [
                binaries / "initdb.exe",
                "-D",
                cluster,
                "-U",
                "postgres",
                "-A",
                "scram-sha-256",
                f"--pwfile={pwfile}",
                "--locale=C",
                "-E",
                "UTF8",
            ],
            check=True,
        )
        pwfile.unlink()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ctl = [binaries / "pg_ctl.exe", "-D", cluster, "-w"]
        subprocess.run(
            [
                *ctl,
                "-l",
                Path(work) / "postgres.log",
                "-o",
                f"-h 127.0.0.1 -p {port}",
                "start",
            ],
            check=True,
        )
        try:
            base = f"postgresql://postgres:{password}@127.0.0.1:{port}"
            with psycopg.connect(base + "/postgres", autocommit=True) as conn:
                conn.execute("CREATE DATABASE voxcart_vector_test")
            yield base + "/voxcart_vector_test"
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)
