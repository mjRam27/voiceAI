"""Entry point.

    python run.py            # demo: visible browser + voice agent + web UI
    python run.py --text     # type instead of talk (same agent and tools)
    python run.py --help     # all modes
"""

import sys

try:
    import livekit.agents  # noqa: F401
    import playwright  # noqa: F401
except ModuleNotFoundError as exc:
    sys.exit(
        f"Missing package: {exc.name}. You're probably not using the project's virtual environment.\n"
        "Run it with the venv's Python directly:\n"
        "  Git Bash:    .venv/Scripts/python.exe run.py\n"
        "  PowerShell:  .\\.venv\\Scripts\\python.exe run.py\n"
        "(If Anaconda is active, '(base)' in your prompt, `source .venv/Scripts/activate` in Git Bash\n"
        " may silently keep Anaconda's python first on PATH, so use the direct command above.)"
    )

from app.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
