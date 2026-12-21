# Agente Sentry Test en macOS

El proceso `scripts/run_sentry_mac.py` publica por HTTPS el inventario de cámaras y un latido de estado. No inicia FastAPI ni abre un puerto. La conexión sale de la Mac hacia `SENTRY_INVENTORY_URL`; no recibe video, credenciales RTSP ni solicitudes desde Sentry.

## Instalación de Depa Carlos

- Configuración privada: `~/Library/Application Support/Sentry Agent/test/agent.env` (permisos `600`).
- Base local: `~/Library/Application Support/Sentry Agent/test/agent.db`.
- Servicio del usuario: `~/Library/LaunchAgents/com.sentry.test.agent.plist`.
- La clave de este equipo se registra en Sentry Test sólo mediante su huella SHA-256, vinculada a una tienda. Nunca se guarda en Git.

Para comprobar una sincronización puntual:

```bash
.venv/bin/python scripts/run_sentry_mac.py --config "$HOME/Library/Application Support/Sentry Agent/test/agent.env" --once
```

Para consultar el servicio:

```bash
launchctl print gui/$(id -u)/com.sentry.test.agent
```

El servicio se inicia cuando el usuario entra a macOS y se reinicia si falla. Al apagar o poner en reposo la Mac deja de enviar latidos; Sentry marcará la conexión como demorada y luego desconectada. La captura de una cámara IP nueva aún no está implementada en este proceso.

## Raspberry de Corporativo 120

El servicio `cameraapp-agent` mantiene su API local protegida con `CAMERA_APP_LOCAL_API_KEY`. El sincronizador de Sentry corre en un hilo independiente de CameraApp Central y realiza sólo solicitudes salientes. La API local sigue escuchando en la red privada para las funciones actuales de CameraApp; no se configuró Tailscale Serve ni se abrió un puerto público. Antes de restringir sus interfaces o reglas de red hay que comprobar todos los clientes de CameraApp que acceden a ella.
