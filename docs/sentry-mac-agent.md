# Agente Sentry Test en macOS

El proceso `scripts/run_sentry_mac.py` publica por HTTPS el inventario de cámaras y un latido de estado. También abre la configuración de cámaras **sólo en `127.0.0.1:8765`**. No acepta conexiones desde la red ni desde Sentry. La sincronización hacia `SENTRY_INVENTORY_URL` es saliente; no envía video, rutas RTSP ni contraseñas.

## Instalación de Depa Carlos

- Configuración privada: `~/Library/Application Support/Sentry Agent/test/agent.env` (permisos `600`).
- Base local: `~/Library/Application Support/Sentry Agent/test/agent.db`.
- Aplicación local: `~/Applications/Sentry Test Agent.app` (fuente en `macos/SentryTestAgent`).
- Inicio de sesión: `~/Library/LaunchAgents/com.sentry.test.agent.plist` abre la aplicación mediante Launch Services. La app inicia el proceso Python y lo cierra cuando termina.
- La clave de este equipo se registra en Sentry Test sólo mediante su huella SHA-256, vinculada a una tienda. Nunca se guarda en Git.

Para comprobar una sincronización puntual:

```bash
.venv/bin/python scripts/run_sentry_mac.py --config "$HOME/Library/Application Support/Sentry Agent/test/agent.env" --once
```

Para consultar el servicio:

```bash
launchctl print gui/$(id -u)/com.sentry.test.agent
```

La aplicación se abre cuando el usuario entra a macOS. Si el proceso termina durante la sesión, es necesario volver a abrir `Sentry Test Agent.app`; el trabajo de reinicio automático queda pendiente. Al apagar o poner en reposo la Mac deja de enviar latidos; Sentry marcará la conexión como demorada y luego desconectada. En la propia Mac, `http://127.0.0.1:8765/` permite comprobar una imagen ONVIF antes de guardar la cámara. La contraseña se cifra en la base local con una llave privada junto a ella. La cámara queda en el inventario local con el análisis apagado; luego se añade desde el catálogo de Sentry.

En macOS 15 o posterior, los agentes de `launchd` no reciben automáticamente permiso de red local. Por eso el trabajo de inicio abre la aplicación mediante `/usr/bin/open`, con `NSLocalNetworkUsageDescription` en su `Info.plist`. El usuario debe permitir **Sentry Test Agent** en Configuración del Sistema → Privacidad y seguridad → Red local. Una ejecución directa de Python como LaunchAgent no puede llegar a la cámara en esta instalación.

## Raspberry de Corporativo 120

El servicio `cameraapp-agent` mantiene su API local protegida con `CAMERA_APP_LOCAL_API_KEY`. El sincronizador de Sentry corre en un hilo independiente de CameraApp Central y realiza sólo solicitudes salientes. La API local sigue escuchando en la red privada para las funciones actuales de CameraApp; no se configuró Tailscale Serve ni se abrió un puerto público. Antes de restringir sus interfaces o reglas de red hay que comprobar todos los clientes de CameraApp que acceden a ella.
