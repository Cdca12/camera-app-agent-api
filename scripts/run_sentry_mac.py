"""Run Sentry inventory sync on macOS without opening an inbound server."""

from __future__ import annotations

import argparse
import os
import re
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import database_connection, get_store_by_code, initialize_database
from sentry_sync import SentryInventorySync, run_sentry_inventory_monitor
from sentry_local_camera import build_app, probe_local_cameras
from sentry_alerts import SentryAlertClient
from sentry_pipeline import FaceCandidateBuffer, run_sentry_capture, run_sentry_matcher
import uvicorn


def load_config(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"No existe el archivo de configuración: {path}")
    if path.stat().st_mode & 0o077:
        raise ValueError("La configuración debe tener permisos 600")
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key.strip()):
            raise ValueError("Configuración inválida")
        os.environ[key.strip()] = value.strip().strip("\"'")

    url = urlparse(os.getenv("SENTRY_INVENTORY_URL", ""))
    if url.scheme != "https" or not url.hostname or url.path != "/api/cameras/edge-sync":
        raise ValueError("SENTRY_INVENTORY_URL debe ser una URL HTTPS de Sentry")
    if not re.fullmatch(r"[0-9a-f]{64}", os.getenv("SENTRY_EDGE_SYNC_KEY", "")):
        raise ValueError("Falta una clave válida para este equipo")
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,49}", os.getenv("CAMERA_APP_LOCAL_STORE_CODE", "")):
        raise ValueError("Falta el código de tienda local")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--once", action="store_true", help="Enviar un ciclo y salir")
    options = parser.parse_args()
    try:
        load_config(options.config.expanduser())
        database_path = Path(os.getenv("CAMERA_APP_DB_PATH", "")).expanduser()
        if not str(database_path) or str(database_path) == ".":
            raise ValueError("Falta CAMERA_APP_DB_PATH")
        initialize_database(database_path)
        code = os.environ["CAMERA_APP_LOCAL_STORE_CODE"]
        if not get_store_by_code(code, database_path):
            with database_connection(database_path) as connection:
                connection.execute("INSERT INTO stores(name,code) VALUES(?,?)",
                                   (os.getenv("SENTRY_STORE_NAME", code), code))
                connection.commit()
        service = SentryInventorySync(database_path)
        if options.once:
            success = service.sync_once()
            print("Sincronización correcta" if success else f"Sincronización pendiente: {service.status()['last_error']}")
            return 0 if success else 1
        local_app = build_app(database_path, code)
        threading.Thread(
            target=lambda: uvicorn.run(local_app, host='127.0.0.1', port=8765,
                                       log_level='warning', access_log=False),
            daemon=True,
            name='sentry-local-camera-setup',
        ).start()
        def monitor_signal():
            while True:
                probe_local_cameras(database_path, code)
                threading.Event().wait(60)
        threading.Thread(target=monitor_signal, daemon=True, name='sentry-camera-signal').start()
        candidates = FaceCandidateBuffer()
        threading.Thread(target=run_sentry_capture,
                         args=(threading.Event(), database_path, code, candidates),
                         daemon=True, name='sentry-camera-capture').start()
        threading.Thread(target=run_sentry_matcher,
                         args=(threading.Event(), database_path, candidates, SentryAlertClient()),
                         daemon=True, name='sentry-face-comparison').start()
        print(f"Sentry activo para {code}; configuración sólo en 127.0.0.1:8765 y sincronización saliente.", flush=True)
        run_sentry_inventory_monitor(threading.Event(), service)
    except (OSError, ValueError) as error:
        print(f"No se pudo iniciar el agente: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
