"""Command-line entry point. See README for the modes."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import threading
import webbrowser

from app.config import get_settings
from app.logging_setup import configure_logging


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run.py", description="Voice agent that creates contacts in EspoCRM.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true",
                      help="Visible browser + voice agent + web UI, opened in your browser (default).")
    mode.add_argument("--voice", action="store_true", help="Voice agent + web UI, without opening a tab.")
    mode.add_argument("--text", action="store_true", help="Type instead of talk. Same agent, tools and state.")
    mode.add_argument("--console", action="store_true",
                      help="Talk through this terminal's mic and speakers (LiveKit console).")
    mode.add_argument("--web-only", action="store_true", help="Serve only the web UI (UI development / preview).")
    parser.add_argument("--headless", action="store_true", help="Hide the automated browser.")
    mode.add_argument("--grant", nargs=2, metavar=("EMAIL", "MINUTES"),
                      help="Give a user extra minutes (e.g. after an upgrade request), then exit.")
    mode.add_argument("--usage", action="store_true", help="Show each user's minutes used, then exit.")
    args = parser.parse_args(argv)

    if args.grant or args.usage:
        from app.storage import store

        if args.grant:
            email, minutes = args.grant[0].strip().lower(), float(args.grant[1])
            store().grant_minutes(email, minutes)
            q = store().quota(email)
            print(f"Granted {minutes:g} min to {email}. Now: {q['used_s'] // 60} of {q['limit_s'] // 60} min used.")
        else:
            rows = store().usage_report()
            print(f"{'user':<36} {'used':>8} {'limit':>8} conversations")
            for r in rows:
                q = store().quota(r["email"])
                limit = "unlimited" if q["unlimited"] else f"{q['limit_s'] / 60:.0f} min"
                print(f"{r['email']:<36} {r['used'] / 60:>6.1f}m {limit:>9} {r['convs']}")
        return 0

    # CLI overrides go through the environment *before* settings are first read,
    # so agent jobs (threads or processes) see the same values.
    if args.headless:
        os.environ["HEADLESS"] = "true"
    elif args.demo:
        os.environ["HEADLESS"] = "false"
    settings = get_settings()
    configure_logging(settings.log_level)
    # Cloud Run: restore the database from Cloud Storage before anything opens it, and keep
    # backing it up (no-op unless DATA_BACKUP_BUCKET is set). SIGTERM -> normal exit, so the
    # final backup in atexit runs when the platform stops the container.
    from app.backup import setup_from_env

    setup_from_env(settings.data_dir)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # Registers the LiveKit plugins on the main thread (required by LiveKit); the web
    # server thread and agent jobs then reuse the already-imported modules.
    import app.agent.voice_agent  # noqa: F401

    if args.text:
        missing = settings.missing_llm_settings()
        if missing:
            print(f"Text mode needs: {', '.join(missing)} (set it in .env).")
            return 2
        from app.text_mode import run_text_mode

        asyncio.run(run_text_mode(settings))
        return 0

    from app.web.server import start_in_thread

    url = f"http://{settings.web_host}:{settings.web_port}"
    if args.web_only:
        start_in_thread(settings)
        print(f"UI: {url}   (add ?preview to replay a sample run; Ctrl+C to stop)")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        return 0

    missing = settings.missing_voice_settings()
    if missing:
        if settings.missing_llm_settings():
            print("Voice mode needs these values in .env: " + ", ".join(missing))
            return 2
        # Degrade gracefully: serve the app with browser-voice fallback only.
        print("Realtime voice not configured (missing: " + ", ".join(missing) + ").")
        print(f"Serving the app in browser-voice fallback mode at {url}  (Ctrl+C to stop)")
        start_in_thread(settings)
        if not args.voice:
            webbrowser.open(url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        return 0

    from livekit.agents import cli

    from app.agent.voice_agent import server

    if args.console:
        sys.argv = [sys.argv[0], "console"]
    else:
        start_in_thread(settings)
        print(f"\n  Open {url} and press 'Start talking'.\n")
        if not args.voice:
            webbrowser.open(url)
        sys.argv = [sys.argv[0], "start"]
    cli.run_app(server)
    return 0
