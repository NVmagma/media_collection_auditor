"""Run the dashboard and one audit at a time using saved application settings."""
import os
import threading

from integration_api import read_only_service_enabled

WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))


def start_web():
    from web import app  # Scan readiness is checked separately from UI availability.
    app.run(host="0.0.0.0", port=WEB_PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    from app.unraid_setup import prepare_installation
    os.environ.setdefault('AUDITOR_WORKER_MODE','json_serialized')
    if not read_only_service_enabled(): prepare_installation()
    if read_only_service_enabled():
        start_web()
    else:
        from app.json_worker_service import run_service
        threading.Thread(target=start_web,name='web-ui',daemon=True).start()
        try:
            run_service()
        except KeyboardInterrupt:
            pass
