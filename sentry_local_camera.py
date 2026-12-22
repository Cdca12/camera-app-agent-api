"""Loopback-only ONVIF camera setup for the Sentry Mac test agent."""

from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape
from urllib.parse import quote, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field
from PIL import Image
from requests.auth import HTTPDigestAuth

from credential_store import decrypt_local_secret, encrypt_local_secret
from database import database_connection, get_central_sync_state, get_store_by_code
from sentry_sync import SentryInventorySync


def _element(root: ET.Element, name: str) -> ET.Element | None:
    return next((item for item in root.iter() if item.tag.rsplit('}', 1)[-1] == name), None)


def _onvif_call(url: str, action: str, body: str, username: str, password: str,
                *, authenticated: bool = True) -> ET.Element:
    step = action.rsplit('/', 1)[-1]
    created = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    nonce = os.urandom(16)
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    header = f'''<wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"><wsse:UsernameToken><wsse:Username>{escape(username)}</wsse:Username><wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</wsse:Password><wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</wsse:Nonce><wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>'''
    security = f'<s:Header>{header}</s:Header>' if authenticated else ''
    payload = f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">{security}<s:Body>{body}</s:Body></s:Envelope>'
    try:
        response = requests.post(url, data=payload.encode(), timeout=5,
                                 headers={'Content-Type': f'application/soap+xml; charset=utf-8; action="{action}"'},
                                 auth=HTTPDigestAuth(username, password) if authenticated else None)
        root = ET.fromstring(response.content)
    except requests.Timeout as error:
        raise ValueError(f'La cámara no respondió a {step} a tiempo. Intenta de nuevo.') from error
    except requests.RequestException as error:
        if step == 'GetCapabilities':
            print(f'ONVIF local GetCapabilities: {type(error).__name__}: {error}', file=sys.stderr, flush=True)
        raise ValueError(f'No se pudo conectar con ONVIF durante {step}. Comprueba la dirección y el puerto.') from error
    except ET.ParseError as error:
        raise ValueError(f'La cámara devolvió una respuesta ONVIF inválida durante {step}.') from error
    if response.status_code >= 400 or _element(root, 'Fault') is not None:
        raise ValueError(f'ONVIF rechazó {step}. Comprueba el usuario y la contraseña de la cámara.')
    return root


def _stream_uri(host: str, port: int, username: str, password: str) -> str:
    address = ipaddress.ip_address(host)
    if not isinstance(address, ipaddress.IPv4Address) or not address.is_private or address.is_loopback or address.is_link_local:
        raise ValueError('Escribe una dirección IPv4 privada de tu red local.')
    device = f'http://{host}:{port}/onvif/device_service'
    capabilities = _onvif_call(device, 'http://www.onvif.org/ver10/device/wsdl/GetCapabilities',
                               '<tds:GetCapabilities xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><tds:Category>Media</tds:Category></tds:GetCapabilities>', username, password,
                               authenticated=False)
    media = _element(capabilities, 'Media')
    xaddr = _element(media, 'XAddr') if media is not None else None
    media_url = xaddr.text if xaddr is not None and xaddr.text else f'http://{host}:{port}/onvif/media_service'
    parts = urlsplit(media_url)
    media_url = urlunsplit((parts.scheme, f'{host}:{parts.port or port}', parts.path, '', ''))
    profiles = _onvif_call(media_url, 'http://www.onvif.org/ver10/media/wsdl/GetProfiles',
                           '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>', username, password)
    profile = _element(profiles, 'Profiles')
    if profile is None or not profile.attrib.get('token'):
        raise ValueError('La cámara no devolvió un perfil de video.')
    token = profile.attrib['token']
    stream = _onvif_call(media_url, 'http://www.onvif.org/ver10/media/wsdl/GetStreamUri',
                         f'<trt:GetStreamUri xmlns:trt="http://www.onvif.org/ver10/media/wsdl"><trt:StreamSetup><tt:Stream xmlns:tt="http://www.onvif.org/ver10/schema">RTP-Unicast</tt:Stream><tt:Transport xmlns:tt="http://www.onvif.org/ver10/schema"><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup><trt:ProfileToken>{escape(token)}</trt:ProfileToken></trt:GetStreamUri>', username, password)
    uri = _element(stream, 'Uri')
    if uri is None or not uri.text or urlsplit(uri.text).scheme != 'rtsp':
        raise ValueError('La cámara no devolvió una dirección RTSP.')
    parts = urlsplit(uri.text)
    netloc = f'{quote(username, safe="")}:{quote(password, safe="")}@{host}:{parts.port or 8554}'
    return urlunsplit(('rtsp', netloc, parts.path, parts.query, ''))


def _capture(uri: str) -> bytes:
    try:
        result = subprocess.run(['/opt/homebrew/bin/ffmpeg', '-hide_banner', '-loglevel', 'error',
                                 '-rtsp_transport', 'tcp', '-i', uri, '-frames:v', '1',
                                 '-f', 'image2pipe', '-vcodec', 'mjpeg', '-'],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=12, check=False)
        if result.returncode or not result.stdout:
            raise ValueError('La cámara respondió, pero no entregó una imagen. Revisa la contraseña y la señal.')
        image = Image.open(io.BytesIO(result.stdout))
        image.thumbnail((640, 480))
        output = io.BytesIO()
        image.convert('RGB').save(output, 'JPEG', quality=76)
        return output.getvalue()
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError('No se pudo obtener una imagen RTSP dentro del tiempo de espera.') from error


def probe_local_cameras(database_path: Path, store_code: str) -> None:
    """Check only locally configured streams; never send their URI or password."""
    store = get_store_by_code(store_code, database_path)
    if not store:
        return
    with database_connection(database_path) as connection:
        rows = connection.execute('''SELECT s.source_id,c.rtsp_uri,c.username,c.password_ciphertext
            FROM camera_sources s JOIN camera_source_connections c ON c.source_id=s.source_id
            WHERE s.store_id=?''', (store['id'],)).fetchall()
    for row in rows:
        image = None
        now = datetime.now(timezone.utc)
        try:
            password = decrypt_local_secret(row['password_ciphertext'], database_path)
            parts = urlsplit(row['rtsp_uri'])
            uri = urlunsplit((parts.scheme,
                f'{quote(row["username"], safe="")}:{quote(password, safe="")}@{parts.netloc}',
                parts.path, parts.query, ''))
            image = _capture(uri)
        except (ValueError, OSError):
            pass
        with database_connection(database_path) as connection:
            connection.execute('''UPDATE camera_sources SET reachable=?,checked_at=?,updated_at=CURRENT_TIMESTAMP
                WHERE source_id=?''', (int(image is not None), now.isoformat(), row['source_id']))
            connection.commit()


def saved_camera_uri(database_path: Path, store_code: str, source_id: str) -> str:
    if not re.fullmatch(r'[0-9a-f-]{36}', source_id, re.I):
        raise ValueError('Cámara no encontrada en este equipo.')
    store = get_store_by_code(store_code, database_path)
    if not store:
        raise ValueError('La tienda local no está configurada.')
    with database_connection(database_path) as connection:
        row = connection.execute('''SELECT c.rtsp_uri,c.username,c.password_ciphertext
            FROM camera_sources s JOIN camera_source_connections c ON c.source_id=s.source_id
            WHERE s.store_id=? AND s.source_id=?''', (store['id'], source_id)).fetchone()
    if not row:
        raise ValueError('Cámara no encontrada en este equipo.')
    password = decrypt_local_secret(row['password_ciphertext'], database_path)
    parts = urlsplit(row['rtsp_uri'])
    uri = urlunsplit((parts.scheme,
        f'{quote(row["username"], safe="")}:{quote(password, safe="")}@{parts.netloc}',
        parts.path, parts.query, ''))
    return uri


def capture_saved_camera(database_path: Path, store_code: str, source_id: str) -> bytes:
    return _capture(saved_camera_uri(database_path, store_code, source_id))


class CameraInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=7, max_length=15)
    onvif_port: int = Field(default=5000, ge=1, le=65535)
    username: str = Field(default='admin', min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


def build_app(database_path: Path, store_code: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    csrf = secrets.token_urlsafe(32)
    pending: dict[str, tuple[CameraInput, str, bytes]] = {}

    def check(request: Request) -> None:
        if request.headers.get('host') != '127.0.0.1:8765':
            raise HTTPException(403)
        if request.method != 'GET' and (request.headers.get('origin') != 'http://127.0.0.1:8765' or request.headers.get('x-sentry-local-token') != csrf):
            raise HTTPException(403)

    @app.get('/', response_class=HTMLResponse)
    def page(request: Request):
        check(request)
        return SETUP_HTML.replace('__TOKEN__', csrf)

    @app.get('/configured')
    def configured(request: Request):
        check(request)
        store = get_store_by_code(store_code, database_path)
        if not store:
            return {'items': []}
        with database_connection(database_path) as connection:
            rows = connection.execute(
                'SELECT source_id,name FROM camera_sources WHERE store_id=? ORDER BY updated_at DESC',
                (store['id'],),
            ).fetchall()
        return {'items': [{'id': row['source_id'], 'name': row['name']} for row in rows]}

    @app.get('/detection-status')
    def detection_status(request: Request):
        check(request)
        state = get_central_sync_state(database_path)
        try:
            enabled = json.loads(state.get('sentry_analysis_enabled') or '[]')
        except ValueError:
            enabled = []
        return {'enabled': enabled, 'cameras': {
            source_id: json.loads(state[f'sentry_detection_{source_id}'])
            for source_id in enabled if state.get(f'sentry_detection_{source_id}')
        }}

    @app.get('/view', response_class=HTMLResponse)
    def view_camera(id: str, request: Request):
        check(request)
        if not re.fullmatch(r'[0-9a-f-]{36}', id, re.I):
            raise HTTPException(404)
        store = get_store_by_code(store_code, database_path)
        if not store:
            raise HTTPException(404)
        with database_connection(database_path) as connection:
            row = connection.execute('SELECT name FROM camera_sources WHERE store_id=? AND source_id=?',
                                     (store['id'], id)).fetchone()
        if not row:
            raise HTTPException(404)
        return VIEW_HTML.replace('__TOKEN__', csrf).replace('__CAMERA_ID__', id).replace('__CAMERA_NAME__', escape(row['name']))

    @app.post('/snapshot')
    def snapshot(payload: dict, request: Request):
        check(request)
        try:
            image = capture_saved_camera(database_path, store_code, str(payload.get('sourceId', '')))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return Response(content=image, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    @app.post('/test')
    def test_camera(values: CameraInput, request: Request):
        check(request)
        try:
            uri = _stream_uri(values.host, values.onvif_port, values.username, values.password)
            image = _capture(uri)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        ticket = secrets.token_urlsafe(24)
        pending.clear()
        pending[ticket] = (values, uri, image)
        return {'ticket': ticket, 'preview': 'data:image/jpeg;base64,' + base64.b64encode(image).decode()}

    @app.post('/save')
    def save_camera(payload: dict, request: Request):
        check(request)
        record = pending.pop(str(payload.get('ticket', '')), None)
        if record is None:
            raise HTTPException(422, 'Primero comprueba la imagen de la cámara.')
        values, uri, image = record
        store = get_store_by_code(store_code, database_path)
        if not store:
            raise HTTPException(404, 'La tienda local no está configurada.')
        with database_connection(database_path) as connection:
            if connection.execute('SELECT 1 FROM camera_source_connections WHERE host=?', (values.host,)).fetchone():
                raise HTTPException(409, 'Esta cámara ya está configurada en este equipo.')
            channels = [int(row[0]) for row in connection.execute('SELECT channel FROM camera_sources WHERE store_id=?', (store['id'],)) if str(row[0]).isdigit()]
            channel = max(channels, default=0) + 1
            source_id = str(uuid.uuid4())
            connection.execute('INSERT INTO camera_sources(source_id,store_id,name,channel,thumbnail_jpeg,thumbnail_updated_at) VALUES(?,?,?,?,?,?)',
                               (source_id, store['id'], values.name.strip(), str(channel), image, datetime.now(timezone.utc).isoformat()))
            connection.execute('INSERT INTO camera_source_connections(source_id,host,onvif_port,rtsp_uri,username,password_ciphertext) VALUES(?,?,?,?,?,?)',
                               (source_id, values.host, values.onvif_port,
                                uri.replace(f'{quote(values.username, safe="")}:{quote(values.password, safe="")}@', ''),
                                values.username, encrypt_local_secret(values.password, database_path)))
            connection.commit()
        synced = SentryInventorySync(database_path).sync_once()
        return {'id': source_id, 'name': values.name.strip(), 'channel': channel, 'synced': synced}

    return app


SETUP_HTML = Path(__file__).with_name('sentry_local_camera.html').read_text(encoding='utf-8')
VIEW_HTML = Path(__file__).with_name('sentry_local_view.html').read_text(encoding='utf-8')
