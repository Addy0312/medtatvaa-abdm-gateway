import os
import subprocess
import sys


def run_migrations_and_start_server() -> None:
    print("=" * 60)
    print("MEDTATVAA ABDM GATEWAY INITIALIZING")
    print("=" * 60)

    skip_migrations = os.environ.get("SKIP_MIGRATIONS", "").strip().lower() in {"1", "true", "yes"}
    if skip_migrations:
        print("\n[1/2] Skipping database migrations (SKIP_MIGRATIONS enabled).")
    else:
        print("\n[1/2] Running automated database migrations (Alembic)...")
        try:
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
            print("Database migrations applied successfully.")
        except subprocess.CalledProcessError as e:
            print(f"Migration failed with error code: {e.returncode}", file=sys.stderr)
            sys.exit(1)

    host = os.environ.get("HOST", "0.0.0.0")
    port = os.environ.get("PORT", "8000")
    uvicorn_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        host,
        "--port",
        port,
    ]
    if os.environ.get("PROXY_HEADERS", "").strip().lower() in {"1", "true", "yes"}:
        uvicorn_cmd.append("--proxy-headers")
        forwarded_ips = os.environ.get("FORWARDED_ALLOW_IPS", "").strip()
        if forwarded_ips:
            uvicorn_cmd.extend(["--forwarded-allow-ips", forwarded_ips])

    print(f"\n[2/2] Starting Uvicorn API server on {host}:{port}...")
    sys.stdout.flush()
    sys.stderr.flush()

    if os.name == "posix":
        # Replace PID 1 with uvicorn so SIGTERM/SIGINT are handled cleanly by the server.
        os.execvp(uvicorn_cmd[0], uvicorn_cmd)

    try:
        subprocess.run(uvicorn_cmd, check=True)
    except KeyboardInterrupt:
        print("\nGateway shutting down cleanly.")
    except subprocess.CalledProcessError as e:
        print(f"Server exited with error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run_migrations_and_start_server()
