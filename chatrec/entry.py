"""Single-process entrypoint: streamerREC + integrated Kick chat recorder.

Run with:  uvicorn chatrec.entry:app --host 0.0.0.0 --port 8080
"""
import main  # noqa: F401  — defines app, channels, RECORDINGS_DIR (imported for side effects)

from chatrec.app import mount

mount(main.app)

app = main.app
