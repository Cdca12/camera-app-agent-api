# Captura compartida: estado y pendientes

## Estado del piloto en Mac

- La Security Camera mantiene una conexión RTSP y entrega una imagen por segundo. Antes, abrir RTSP para cada foto tardaba alrededor de cuatro segundos por captura.
- La captura y la comparación de Sentry corren en hilos independientes. Un detector ligero selecciona imágenes con rostro y las pone en una cola acotada. La comparación usa el método actual de Sentry.
- La cola expone `queued`, `accepted`, `processed`, `overflow` y `expired` en el estado local. Si se llena, registra el desbordamiento; no garantiza recuperar una persona cuya imagen no pudo entrar. Una imagen que esperó más de 15 segundos no genera una alerta tardía.
- La detección del piloto permanece apagada hasta la siguiente prueba con el usuario.

## Pendientes antes de usarlo en tiendas

1. Instalar y medir en la Raspberry el lector compartido ya integrado en la rama de pruebas. Mantiene una conexión por cámara para los monitores de CameraApp y Sentry, con colas y estados independientes. Las solicitudes manuales de imagen y miniaturas todavía pueden abrir conexiones adicionales.
2. Medir con la cámara 302 la captura de una imagen por segundo mientras CameraApp recolecta y Sentry compara, incluyendo CPU, memoria, temperatura, duración de comparación y longitud de ambas colas.
3. Sustituir la selección temporal de rostros por seguimiento de múltiples personas. El selector actual usa una huella visual simple; dos rostros parecidos o cambios fuertes de luz pueden confundirse.
4. Dimensionar la cola según la tasa real de entradas. Mostrar y alertar sobre `overflow`, `expired` y tiempo de espera; decidir una política explícita cuando la comparación no alcance el ritmo de entrada. No prometer procesamiento completo sin medirlo.
5. Reutilizar las representaciones de las fotos de referencia en lugar de recalcularlas en cada comparación; evaluar un modelo más rápido en la Raspberry sin perder precisión de coincidencia.
6. Probar varias personas entrando seguidas, varias cámaras y avisos repetidos. El límite de avisos por una cámara ya existe; falta deduplicar a la misma persona entre cámaras.
7. Definir retención y borrado de imágenes candidatas en memoria y evidencia de alertas; verificar el comportamiento al perder señal o conexión con la API.

La captura continua de Mac permite validar el ritmo y la separación de tareas. El lector compartido de Raspberry está implementado localmente, pero falta comprobarlo con la cámara 302 y CameraApp activo antes de activarlo en la tienda.
